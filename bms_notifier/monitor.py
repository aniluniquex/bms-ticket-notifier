"""Background monitoring scheduler and check orchestrator."""

import threading
import time
from datetime import datetime, timedelta, timezone

from .bms_client import (
    AVAIL_STATUS_MAP,
    discover_movie_shows,
    fetch_seat_layout,
    filter_shows,
    parse_bms_url,
)
from .detector import (
    build_seat_state,
    build_show_state,
    detect_seat_changes,
    detect_show_changes,
)
from .models import ChangeEvent, DateInfo, SeatLayout, ShowInfo, WatchConfig, utc_now_iso
from .storage import Storage
from .telegram import (
    format_telegram_alert,
    send_resend_email,
    send_telegram_message,
)


MAX_SEAT_CHECKS_PER_WATCH = 8


class MonitorService:
    """Runs periodic and on-demand checks across configured watches."""

    def __init__(self, storage: Storage, *, defer_delivery: bool = False):
        self.storage = storage
        self.defer_delivery = defer_delivery
        self._stop_event = threading.Event()
        self._wake_event = threading.Event()
        self._check_lock = threading.Lock()
        self._state_lock = threading.RLock()
        self._thread: threading.Thread | None = None

        self._running = False
        self._checking = False
        self._last_check_at = ""
        self._next_check_at = ""
        self._last_error = ""
        self._latest_shows: dict[str, dict] = {}
        self._seen_alerts: set[tuple] = set()
        self._seat_cache: dict[tuple[str, str, str], SeatLayout] = {}
        self._seat_requests_paused = False

    def get_status(self) -> dict:
        settings = self.storage.get_settings()
        with self._state_lock:
            return {
                "running": self._running,
                "checking": self._checking,
                "last_check_at": self._last_check_at,
                "next_check_at": self._next_check_at,
                "last_error": self._last_error,
                "check_interval_sec": settings.check_interval_sec,
                "telegram_configured": bool(
                    settings.telegram_bot_token and settings.telegram_chat_id
                ),
                "watch_count": len(self.storage.list_watches()),
                "enabled_watch_count": len(self.storage.list_watches(enabled_only=True)),
            }

    def get_latest_shows(self, watch_id: str | None = None) -> dict:
        with self._state_lock:
            if watch_id:
                return self._latest_shows.get(watch_id, {})
            return dict(self._latest_shows)

    def start(self) -> None:
        with self._state_lock:
            if self._thread and self._thread.is_alive():
                return
            self._stop_event.clear()
            self._wake_event.clear()
            self._running = True
            self._thread = threading.Thread(
                target=self._run_loop, name="bms-monitor", daemon=True
            )
            self._thread.start()

    def stop(self) -> None:
        with self._state_lock:
            self._running = False
            self._next_check_at = ""
            self._stop_event.set()
            self._wake_event.set()
        if self._thread and self._thread.is_alive():
            self._thread.join(timeout=3)

    def trigger_now(self) -> None:
        """Wake background loop to run a check immediately."""
        self._wake_event.set()

    def _run_loop(self) -> None:
        while not self._stop_event.is_set():
            try:
                self.run_once()
            except Exception as e:  # pragma: no cover
                with self._state_lock:
                    self._last_error = str(e)
                self.storage.add_check_log("error", f"Monitor cycle error: {e}")

            interval = self.storage.get_settings().check_interval_sec
            next_dt = datetime.now(timezone.utc) + timedelta(seconds=interval)
            with self._state_lock:
                self._next_check_at = next_dt.isoformat(timespec="seconds")

            self._wake_event.wait(timeout=interval)
            self._wake_event.clear()

        with self._state_lock:
            self._running = False
            self._next_check_at = ""

    def run_once(self, watch_id: str | None = None) -> list[dict]:
        """Run a single check pass for one watch or all enabled watches."""
        with self._check_lock:
            self._seen_alerts.clear()
            self._seat_cache.clear()
            self._seat_requests_paused = False
            with self._state_lock:
                self._checking = True
                self._last_error = ""
            try:
                if watch_id:
                    w = self.storage.get_watch(watch_id)
                    watches = [w] if w else []
                else:
                    watches = self.storage.list_watches(enabled_only=True)

                results = []
                for w in watches:
                    try:
                        results.append(self.check_watch(w))
                    except Exception as error:
                        message = f"Watch check failed: {type(error).__name__}."
                        with self._state_lock:
                            self._last_error = message
                        self.storage.add_check_log("error", message, watch_id=w.id, watch_name=w.name)
                        results.append({"watch_id": w.id, "ok": False, "error": message})

                with self._state_lock:
                    self._last_check_at = utc_now_iso()
                if not self.defer_delivery:
                    self.deliver_pending_alerts()
                return results
            finally:
                with self._state_lock:
                    self._checking = False

    def _serialize_shows(self, shows: list[ShowInfo]) -> list[dict]:
        out = []
        for s in shows:
            out.append(
                {
                    "venue_code": s.venue_code,
                    "venue_name": s.venue_name,
                    "session_id": s.session_id,
                    "date_code": s.date_code,
                    "time": s.time,
                    "time_code": s.time_code,
                    "screen_attr": s.screen_attr,
                    "categories": [
                        {
                            "name": c.name,
                            "price": c.price,
                            "status": c.status,
                            "label": AVAIL_STATUS_MAP.get(c.status, ("UNKNOWN", "⚪"))[0],
                            "icon": AVAIL_STATUS_MAP.get(c.status, ("UNKNOWN", "⚪"))[1],
                        }
                        for c in s.categories
                    ],
                }
            )
        return out

    def check_watch(self, watch: WatchConfig) -> dict:
        """Fetch BMS showtimes & seat layouts for one watch, detect changes, notify."""
        settings = self.storage.get_settings()
        discovery = discover_movie_shows(
            watch.bms_url, dates_csv=watch.dates, cookie=settings.bms_cookie
        )

        if (not discovery["ok"] and discovery["error"]) or discovery.get("warnings"):
            msg = discovery["error"] or "Incomplete show data: " + discovery["warnings"][0]
            self.storage.add_check_log(
                "error", msg, watch_id=watch.id, watch_name=watch.name
            )
            with self._state_lock:
                self._last_error = msg
            return {"watch_id": watch.id, "ok": False, "error": msg, "changes": []}

        movie_info = discovery["movie"]
        date_objs = [
            DateInfo(date_code=d["date_code"], status=d["status"])
            for d in discovery["dates"]
        ]
        all_shows: list[ShowInfo] = discovery["shows"]
        filtered = filter_shows(
            all_shows,
            theatre_filter=watch.theatres,
            time_periods=watch.time_periods,
            date_codes=watch.dates,
            show_times=watch.show_times,
            screens=watch.screens,
        )
        link = parse_bms_url(watch.bms_url)
        pinned = all(link.get(key) for key in ("venue_code", "session_id", "date_code"))
        direct_seat_show = None
        link_note = ""
        if pinned:
            identity = link["venue_code"], link["session_id"], link["date_code"]
            linked_shows = [
                show for show in all_shows
                if (show.venue_code.upper(), show.session_id, show.date_code) == identity
            ]
            filtered = filter_shows(linked_shows, show_times=watch.show_times)
            if linked_shows and not filtered:
                link_note = "Linked booking session has a different showtime. Seat check skipped."
            if not linked_shows:
                venue_name = next(
                    (show.venue_name for show in all_shows if show.venue_code.upper() == identity[0]),
                    identity[0],
                )
                direct_seat_show = ShowInfo(
                    venue_code=identity[0],
                    session_id=identity[1],
                    date_code=identity[2],
                    venue_name=venue_name,
                    time=watch.show_times.strip(),
                    time_code="",
                )

        with self._state_lock:
            self._latest_shows[watch.id] = {
                "watch_id": watch.id,
                "movie": movie_info,
                "dates": discovery["dates"],
                "venues": discovery["venues"],
                "shows": self._serialize_shows(filtered),
                "total_unfiltered": len(all_shows),
                "checked_at": utc_now_iso(),
            }

        # Showtime & date change detection
        if any((watch.theatres, watch.screens, watch.show_times, watch.time_periods)):
            date_objs = []
        elif watch.dates:
            dates = {date.strip() for date in watch.dates.split(",")}
            date_objs = [date for date in date_objs if date.date_code in dates]
        new_state = build_show_state(filtered, date_objs)
        old_state = self.storage.get_watch_state(watch.id)
        events: list[ChangeEvent] = detect_show_changes(old_state, new_state, watch)

        # Seat-row unblock detection
        seat_errors: list[str] = [link_note] if link_note else []
        eligible = [show for show in filtered if show.session_id and show.venue_code]
        if direct_seat_show is not None:
            eligible.append(direct_seat_show)
            seat_errors.append("Linked show is absent from the listings. Using its booking session for seat checks.")
        if watch.notify_seat_unblock and watch.watch_rows.strip() and eligible:
            cursor = (old_state or {}).get("seat_cursor", 0) % len(eligible)
            for offset in range(min(len(eligible), MAX_SEAT_CHECKS_PER_WATCH)):
                if self._seat_requests_paused or len(self._seat_cache) >= 20:
                    seat_errors.append("Remaining seat checks deferred to a later run.")
                    break
                index = (cursor + offset) % len(eligible)
                s = eligible[index]
                key = (s.venue_code, s.session_id, s.date_code)
                layout = self._seat_cache.get(key)
                if layout is None:
                    layout = fetch_seat_layout(
                        watch.bms_url,
                        venue_code=s.venue_code,
                        session_id=s.session_id,
                        venue_name=s.venue_name,
                        date_code=s.date_code,
                        show_time=s.time,
                        mode=settings.seat_fetch_mode,
                        cookie=settings.bms_cookie,
                        seat_api_url=settings.seat_api_url,
                    )
                    self._seat_cache[key] = layout
                new_state["seat_cursor"] = (index + 1) % len(eligible)
                if layout.error or not layout.rows:
                    if layout.error and layout.error not in seat_errors:
                        seat_errors.append(layout.error)
                        if any(text in layout.error.lower() for text in ("http 403", "http 429", "challenge")):
                            self._seat_requests_paused = True
                    continue

                state_session = f"{s.session_id}:{s.date_code}"
                old_seat_state = self.storage.get_seat_state(watch.id, s.venue_code, state_session)
                if old_seat_state is None:
                    old_seat_state = self.storage.get_seat_state(watch.id, s.venue_code, s.session_id)
                seat_events = detect_seat_changes(old_seat_state, layout, watch)
                for event in seat_events:
                    event.screen = s.screen_attr
                events.extend(seat_events)
                self.storage.save_seat_state(
                    watch.id, s.venue_code, state_session, build_seat_state(layout, old_seat_state)
                )

        self.storage.save_watch_state(watch.id, new_state)
        # Dispatch notifications
        if events:
            movie_name = (
                movie_info.get("name")
                if movie_info.get("name") not in ("", "Unknown Movie")
                else watch.name
            )
            messages = []
            for event in events:
                identity = (event.kind, event.booking_url, event.seats, event.show_time, event.date_code)
                if identity in self._seen_alerts:
                    continue
                self._seen_alerts.add(identity)
                message = format_telegram_alert(watch, movie_name, [event])
                if messages and len(messages[-1][1]) + len(message) + 2 <= 4000:
                    summary, previous = messages[-1]
                    messages[-1] = (summary, previous + "\n\n" + message)
                else:
                    messages.append((event.title, message))
            for summary, message in messages:
                self.storage.queue_alert(watch, summary, message)

            if settings.resend_api_key and settings.resend_to_email:
                ok_em, em_msg = send_resend_email(
                    settings,
                    f"BMS Alert: {movie_name} ({len(events)} update(s))",
                    events,
                    movie_name,
                )
                self.storage.add_notification(
                    channel="email",
                    status="sent" if ok_em else "failed",
                    summary=summary,
                    details=em_msg,
                    watch_id=watch.id,
                    watch_name=watch.name,
                )

        log_level = "warning" if seat_errors else "info"
        log_msg = (
            f"Checked {len(filtered)} filtered show(s) "
            f"(of {len(all_shows)} total), {len(events)} change(s)."
        )
        if seat_errors:
            log_msg += " Seat layout note: " + " ".join(seat_errors[:2])

        self.storage.add_check_log(
            level=log_level,
            message=log_msg,
            watch_id=watch.id,
            watch_name=watch.name,
            shows_count=len(filtered),
            changes_count=len(events),
        )

        return {
            "watch_id": watch.id,
            "ok": True,
            "shows_count": len(filtered),
            "changes": [e.to_dict() for e in events],
            "seat_errors": seat_errors,
        }

    def deliver_pending_alerts(self) -> None:
        settings = self.storage.get_settings()
        if not settings.telegram_bot_token or not settings.telegram_chat_id:
            return
        for alert in self.storage.pending_alerts():
            watch = self.storage.get_watch(alert["watch_id"])
            if watch is None or not watch.enabled:
                self.storage.remove_alert(alert["id"])
                continue
            sent, result = send_telegram_message(
                settings.telegram_bot_token, settings.telegram_chat_id, alert["message"]
            )
            self.storage.add_notification(
                "telegram", "sent" if sent else "failed", alert["summary"], result,
                alert["watch_id"], alert["watch_name"],
            )
            if not sent:
                break
            self.storage.remove_alert(alert["id"])
