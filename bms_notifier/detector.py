"""Change detection engine for ticket releases, theatre shows, and seat-row unblocking."""

import re

from .bms_client import AVAIL_STATUS_MAP, build_booking_url
from .models import ChangeEvent, DateInfo, SeatInfo, SeatLayout, ShowInfo, WatchConfig


def build_show_state(shows: list[ShowInfo], dates: list[DateInfo]) -> dict:
    """Build a serializable snapshot of showtimes, categories, and dates."""
    show_state: dict[str, dict] = {}
    for s in shows:
        session = s.session_id or f"{s.time_code or s.time}|{s.screen_attr}"
        show_key = f"{s.venue_code}|{session}|{s.date_code}"
        show_state[show_key] = {
            "venue_code": s.venue_code,
            "venue": s.venue_name,
            "session_id": s.session_id,
            "time": s.time,
            "date": s.date_code,
            "screen_attr": s.screen_attr,
            "categories": {
                c.name: {"price": c.price, "status": c.status}
                for c in s.categories
            },
        }

    date_state = {d.date_code: d.status for d in dates if d.date_code}
    return {"initialized": True, "shows": show_state, "dates": date_state}


def _format_categories(categories: dict[str, dict]) -> str:
    parts = []
    for name, info in categories.items():
        lbl, ico = AVAIL_STATUS_MAP.get(str(info.get("status", "")), ("?", "⚪"))
        parts.append(f"{ico} {name} ₹{info.get('price', '0')} ({lbl})")
    return " | ".join(parts)


def detect_show_changes(
    old_state: dict | None,
    new_state: dict,
    watch: WatchConfig,
) -> list[ChangeEvent]:
    """Detect ticket releases, new dates, new theatre shows, and reopened categories."""
    if old_state is None:
        return []

    events: list[ChangeEvent] = []
    old_dates = old_state.get("dates", {})
    new_dates = new_state.get("dates", {})
    old_shows = old_state.get("shows", {})
    new_shows = new_state.get("shows", {})

    # 1. Ticket release: previously 0 shows, now >=1 shows
    if watch.notify_ticket_release and not old_shows and new_shows:
        venues = sorted({s["venue"] for s in new_shows.values()})
        sample = ", ".join(venues[:4])
        if len(venues) > 4:
            sample += f" (+{len(venues) - 4} more)"
        events.append(
            ChangeEvent(
                kind="TICKETS_RELEASED",
                title=f"Tickets Released for {watch.name}",
                detail=(
                    f"{len(new_shows)} show(s) now open across {len(venues)} theatre(s): "
                    f"{sample}"
                ),
                booking_url=build_booking_url(watch.bms_url),
            )
        )

    # 2. New booking dates opened
    if watch.notify_ticket_release:
        for dc, status in sorted(new_dates.items()):
            old_status = old_dates.get(dc)
            if (
                old_status == "NOT_OPEN"
                or (old_dates and old_status is None)
            ) and status in ("BOOKABLE", "AVAILABLE"):
                events.append(
                    ChangeEvent(
                        kind="DATE_OPENED",
                        title=f"New Date Opened: {dc}",
                        detail=f"Bookings opened for {watch.name} on {dc}.",
                        date_code=dc,
                        booking_url=build_booking_url(watch.bms_url, date_code=dc),
                    )
                )

    # 3. Selected theatre added a movie show (new showtime)
    if watch.notify_new_show:
        for key in sorted(set(new_shows) - set(old_shows)):
            s = new_shows[key]
            cats_txt = _format_categories(s.get("categories", {}))
            fmt = f" [{s['screen_attr']}]" if s.get("screen_attr") else ""
            events.append(
                ChangeEvent(
                    kind="NEW_SHOW",
                    title=f"New Show Added at {s['venue']}",
                    detail=(
                        f"{s['time']}{fmt} on {s['date']}"
                        + (f" — {cats_txt}" if cats_txt else "")
                    ),
                    venue_name=s["venue"],
                    screen=s.get("screen_attr", ""),
                    venue_code=s.get("venue_code", ""),
                    date_code=s.get("date", ""),
                    show_time=s.get("time", ""),
                    session_id=s.get("session_id", ""),
                    booking_url=build_booking_url(
                        watch.bms_url,
                        date_code=s.get("date", ""),
                        venue_code=s.get("venue_code", ""),
                        session_id=s.get("session_id", ""),
                    ),
                )
            )

    # 4. Sold-out category became available again
    if watch.notify_category_back:
        for key, new_s in sorted(new_shows.items()):
            old_s = old_shows.get(key)
            if not old_s:
                continue
            old_cats = old_s.get("categories", {})
            new_cats = new_s.get("categories", {})
            reopened = []
            for cname, new_c in new_cats.items():
                old_c = old_cats.get(cname)
                if old_c and str(old_c.get("status")) == "0" and str(new_c.get("status")) in {"1", "2", "3"}:
                    lbl, ico = AVAIL_STATUS_MAP.get(
                        str(new_c.get("status")), ("AVAILABLE", "🟢")
                    )
                    reopened.append(f"{ico} {cname} ₹{new_c.get('price', '0')} → {lbl}")
            if reopened:
                events.append(
                    ChangeEvent(
                        kind="CATEGORY_BACK",
                        title=f"Tickets Back at {new_s['venue']}",
                        detail=(
                            f"{new_s['time']} [{new_s['date']}]: "
                            + ", ".join(reopened)
                        ),
                        venue_name=new_s["venue"],
                        screen=new_s.get("screen_attr", ""),
                        venue_code=new_s.get("venue_code", ""),
                        date_code=new_s.get("date", ""),
                        show_time=new_s.get("time", ""),
                        session_id=new_s.get("session_id", ""),
                        booking_url=build_booking_url(
                            watch.bms_url,
                            date_code=new_s.get("date", ""),
                            venue_code=new_s.get("venue_code", ""),
                            session_id=new_s.get("session_id", ""),
                        ),
                    )
                )

    return events


# ── Seat-Row Spec Parser & Seat Unblock Detection ─────────────────────
def parse_watch_rows_spec(spec: str) -> dict:
    """
    Parse watch_rows string into structured target rules.

    Supports:
      - Row letters: "G, H, J" -> watches entire rows G, H, J
      - Specific seats: "G7, G8" -> watches only G7, G8
      - Seat ranges: "G5-G12" or "G5-12" -> watches G5..G12
      - Wildcard: "*" or "ALL" -> watches all rows
    """
    raw = (spec or "").strip()
    if not raw:
        return {"all_rows": False, "rows": set(), "seats": set()}

    rows: set[str] = set()
    seats: set[str] = set()
    all_rows = False

    for token in re.split(r"[,;\s]+", raw):
        t = token.strip().upper()
        if not t:
            continue
        if t in ("*", "ALL"):
            all_rows = True
            continue

        # Range like G5-G12 or G5-12
        m_range = re.match(r"^([A-Z]{1,3})(\d+)-(?:([A-Z]{1,3}))?(\d+)$", t)
        if m_range:
            r1, n1_s, r2, n2_s = m_range.groups()
            if not r2 or r2 == r1:
                n1, n2 = int(n1_s), int(n2_s)
                lo, hi = min(n1, n2), max(n1, n2)
                for n in range(lo, hi + 1):
                    seats.add(f"{r1}{n}")
                continue

        # Single seat like G7 or AA12
        m_seat = re.match(r"^([A-Z]{1,3})(\d+)$", t)
        if m_seat:
            seats.add(t)
            continue

        # Whole row label like G, H, AA, VIP
        if re.match(r"^[A-Z0-9]{1,5}$", t):
            rows.add(t)

    return {"all_rows": all_rows, "rows": rows, "seats": seats}


def filter_watched_seats(layout: SeatLayout, spec: str) -> dict[str, list[SeatInfo]]:
    """Return {row_id: [SeatInfo, ...]} matching the watch_rows specification."""
    parsed = parse_watch_rows_spec(spec)
    if not parsed["all_rows"] and not parsed["rows"] and not parsed["seats"]:
        return {}

    matched: dict[str, list[SeatInfo]] = {}
    for row_id, seats in layout.rows.items():
        row_upper = row_id.upper()
        if parsed["all_rows"] or row_upper in parsed["rows"]:
            matched[row_upper] = list(seats)
            continue

        selected = [s for s in seats if s.seat_id.upper() in parsed["seats"]]
        if selected:
            matched[row_upper] = selected
    return matched


def find_adjacent_available_groups(
    seats: list[SeatInfo], min_adjacent: int = 1
) -> list[list[SeatInfo]]:
    """Find contiguous available seat runs of length >= min_adjacent based on grid_num."""
    ordered = sorted(seats, key=lambda s: s.grid_num)
    groups: list[list[SeatInfo]] = []
    current: list[SeatInfo] = []

    for s in ordered:
        if s.status != "AVAILABLE":
            if len(current) >= min_adjacent:
                groups.append(current)
            current = []
            continue

        if not current:
            current = [s]
        elif s.grid_num - current[-1].grid_num <= 1:
            current.append(s)
        else:
            if len(current) >= min_adjacent:
                groups.append(current)
            current = [s]

    if len(current) >= min_adjacent:
        groups.append(current)
    return groups


def build_seat_state(layout: SeatLayout, previous: dict | None = None) -> dict:
    """Serialize seat status map {row_id: {seat_id: status}}."""
    prior = previous or {}
    rows_state = {
        row: {
            seat: "UNAVAILABLE" if status == "BLOCKED" and prior.get("status_schema") != 2 else status
            for seat, status in seats.items()
        }
        for row, seats in prior.get("rows", {}).items()
    }
    for row_id, seats in layout.rows.items():
        row = rows_state.setdefault(row_id.upper(), {})
        for seat in seats:
            if seat.status != "UNKNOWN":
                row[seat.seat_id.upper()] = seat.status
    return {"rows": rows_state, "status_schema": 2}


def detect_seat_changes(
    old_seat_state: dict | None,
    layout: SeatLayout,
    watch: WatchConfig,
) -> list[ChangeEvent]:
    """Classify seat transitions using the last observed state."""
    if not watch.notify_seat_unblock or not watch.watch_rows.strip():
        return []
    if layout.error or not layout.rows:
        return []
    if old_seat_state is None and not watch.notify_initial_seats:
        return []

    old_rows = (old_seat_state or {}).get("rows", {})
    confirmed_blocks = (old_seat_state or {}).get("status_schema") == 2
    events = []
    for row_id, seats in sorted(filter_watched_seats(layout, watch.watch_rows).items()):
        previous = old_rows.get(row_id, {})
        threshold = max(1, int(watch.min_adjacent_seats or 1))
        groups = find_adjacent_available_groups(seats, threshold) if threshold > 1 else [
            [seat for seat in seats if seat.status == "AVAILABLE"]
        ]
        for group in groups:
            changed = [s for s in group if previous.get(s.seat_id.upper()) != "AVAILABLE"]
            blocked = [
                s for s in changed
                if confirmed_blocks and previous.get(s.seat_id.upper()) == "BLOCKED"
            ]
            other = [s for s in changed if s not in blocked]
            for kind, new_seats in (("SEAT_UNBLOCKED", blocked), ("SEATS_AVAILABLE", other)):
                if not new_seats:
                    continue
                seat_ids = ", ".join(s.seat_id for s in new_seats[:50])
                if len(new_seats) > 50:
                    seat_ids += f" (+{len(new_seats) - 50} more)"
                group_note = ""
                if threshold > 1:
                    group_note = f" in {group[0].seat_id}-{group[-1].seat_id} ({len(group)} adj)"
                action = "Unblocked" if kind == "SEAT_UNBLOCKED" else "Seats Available"
                events.append(ChangeEvent(
                    kind=kind,
                    title=f"{row_id} Row {action}!",
                    detail=f"Row {row_id}: {seat_ids}{group_note}",
                    seats=seat_ids,
                    venue_name=layout.venue_name,
                    venue_code=layout.venue_code,
                    date_code=layout.date_code,
                    show_time=layout.show_time,
                    session_id=layout.session_id,
                    booking_url=build_booking_url(
                        watch.bms_url, layout.date_code, layout.venue_code, layout.session_id
                    ),
                ))
    return events
