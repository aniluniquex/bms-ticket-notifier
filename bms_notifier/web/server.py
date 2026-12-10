"""Lightweight stdlib HTTP server powering the BMS Ticket & Seat Notifier UI."""

import json
import re
from functools import partial
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

from ..bms_client import AVAIL_STATUS_MAP, discover_movie_shows, fetch_seat_layout, parse_bms_url
from ..models import AppSettings, WatchConfig
from ..monitor import MonitorService
from ..storage import Storage
from ..telegram import send_test_telegram


STATIC_INDEX = Path(__file__).parent / "index.html"
HYDERABAD_CINEMAS = Path(__file__).parents[1] / "data" / "hyderabad_cinemas.json"


class DashboardRequestHandler(BaseHTTPRequestHandler):
    """REST API & single-page dashboard handler."""

    def __init__(self, *args, storage: Storage, monitor: MonitorService, **kwargs):
        self.storage = storage
        self.monitor = monitor
        super().__init__(*args, **kwargs)

    def log_message(self, format: str, *args) -> None:  # noqa: A002
        # Keep stdout clean; monitor logs go to SQLite + console
        return

    def _send_json(self, status: int, payload: dict | list) -> None:
        body = json.dumps(payload).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def _send_html(self, html_bytes: bytes) -> None:
        self.send_response(HTTPStatus.OK)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(html_bytes)))
        self.end_headers()
        self.wfile.write(html_bytes)

    def _read_json_body(self) -> dict:
        try:
            length = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            length = 0
        if length <= 0:
            return {}
        raw = self.rfile.read(length)
        try:
            data = json.loads(raw.decode("utf-8"))
            return data if isinstance(data, dict) else {}
        except json.JSONDecodeError:
            return {}

    def do_GET(self) -> None:  # noqa: N802
        parsed = urlparse(self.path)
        path = parsed.path

        if path in ("/", "/index.html"):
            if STATIC_INDEX.exists():
                self._send_html(STATIC_INDEX.read_bytes())
            else:
                self._send_json(HTTPStatus.NOT_FOUND, {"error": "UI file missing."})
            return

        if path == "/api/status":
            settings = self.storage.get_settings().to_dict(mask_secrets=True)
            # Never echo raw secrets back to the browser
            settings["telegram_bot_token"] = ""
            settings["bms_cookie"] = ""
            settings["resend_api_key"] = ""
            self._send_json(
                HTTPStatus.OK,
                {
                    "monitor": self.monitor.get_status(),
                    "watches": [w.to_dict() for w in self.storage.list_watches()],
                    "settings": settings,
                    "notifications": self.storage.list_notifications(limit=30),
                    "logs": self.storage.list_check_logs(limit=40),
                    "latest_shows": self.monitor.get_latest_shows(),
                },
            )
            return

        if path == "/api/cinemas/hyderabad":
            try:
                catalog = json.loads(HYDERABAD_CINEMAS.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                self._send_json(
                    HTTPStatus.SERVICE_UNAVAILABLE,
                    {"error": "Hyderabad cinema catalog is unavailable."},
                )
            else:
                self._send_json(HTTPStatus.OK, catalog)
            return

        if path == "/api/movies/search":
            query = parse_qs(parsed.query).get("q", [""])[0].strip().casefold()
            links_path = HYDERABAD_CINEMAS.with_name("hyderabad_movies.json")
            try:
                movies = json.loads(links_path.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                self._send_json(HTTPStatus.SERVICE_UNAVAILABLE, {"error": "Movie catalog is unavailable."})
                return
            self._send_json(HTTPStatus.OK, {
                "movies": [movie for movie in movies if len(query) >= 2 and query in movie["title"].casefold()],
                "tmdb": False,
            })
            return

        if path == "/api/watches":
            self._send_json(
                HTTPStatus.OK,
                {"watches": [w.to_dict() for w in self.storage.list_watches()]},
            )
            return

        if path == "/api/shows":
            qs = parse_qs(parsed.query)
            wid = qs.get("watch_id", [""])[0] or None
            self._send_json(
                HTTPStatus.OK, {"latest_shows": self.monitor.get_latest_shows(wid)}
            )
            return

        if path == "/api/settings":
            settings = self.storage.get_settings().to_dict(mask_secrets=True)
            settings["telegram_bot_token"] = ""
            settings["bms_cookie"] = ""
            settings["resend_api_key"] = ""
            self._send_json(HTTPStatus.OK, {"settings": settings})
            return

        self._send_json(HTTPStatus.NOT_FOUND, {"error": "Endpoint not found."})

    def do_POST(self) -> None:  # noqa: N802
        parsed = urlparse(self.path)
        path = parsed.path
        body = self._read_json_body()

        if path == "/api/watches":
            bms_url = str(body.get("bms_url") or "").strip()
            if not bms_url:
                self._send_json(
                    HTTPStatus.BAD_REQUEST, {"error": "bms_url is required."}
                )
                return
            watch = WatchConfig.from_dict(body)
            saved = self.storage.upsert_watch(watch)
            self._send_json(HTTPStatus.OK, {"watch": saved.to_dict()})
            return

        m_toggle = re.match(r"^/api/watches/([^/]+)/toggle$", path)
        if m_toggle:
            wid = m_toggle.group(1)
            w = self.storage.get_watch(wid)
            if not w:
                self._send_json(HTTPStatus.NOT_FOUND, {"error": "Watch not found."})
                return
            w.enabled = not w.enabled
            saved = self.storage.upsert_watch(w)
            self._send_json(HTTPStatus.OK, {"watch": saved.to_dict()})
            return

        m_check = re.match(r"^/api/watches/([^/]+)/check$", path)
        if m_check:
            wid = m_check.group(1)
            results = self.monitor.run_once(watch_id=wid)
            self._send_json(HTTPStatus.OK, {"results": results})
            return

        if path == "/api/discover":
            bms_url = str(body.get("bms_url") or "").strip()
            dates = str(body.get("dates") or "").strip()
            parsed_url = parse_bms_url(bms_url)
            if not parsed_url["event_code"] or not parsed_url["region_slug"]:
                self._send_json(
                    HTTPStatus.BAD_REQUEST,
                    {"error": "Paste a BookMyShow movie or show link with a city and a movie code (ET…)."},
                )
                return
            settings = self.storage.get_settings()
            res = discover_movie_shows(
                bms_url, dates_csv=dates, cookie=settings.bms_cookie, focus_link=True
            )
            serialized_shows = [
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
                for s in res["shows"]
            ]
            res["shows"] = serialized_shows
            self._send_json(HTTPStatus.OK, res)
            return

        if path == "/api/seat-layout":
            bms_url = str(body.get("bms_url") or "").strip()
            venue_code = str(body.get("venue_code") or "").strip()
            session_id = str(body.get("session_id") or "").strip()
            if not bms_url or not venue_code or not session_id:
                self._send_json(
                    HTTPStatus.BAD_REQUEST,
                    {"error": "bms_url, venue_code, and session_id are required."},
                )
                return
            settings = self.storage.get_settings()
            layout = fetch_seat_layout(
                bms_url=bms_url,
                venue_code=venue_code,
                session_id=session_id,
                venue_name=str(body.get("venue_name") or ""),
                date_code=str(body.get("date_code") or ""),
                show_time=str(body.get("show_time") or ""),
                mode="api" if body.get("api_only") is True else settings.seat_fetch_mode,
                cookie=settings.bms_cookie,
                seat_api_url=settings.seat_api_url,
            )
            self._send_json(HTTPStatus.OK, {"layout": layout.to_dict()})
            return

        if path == "/api/settings":
            cur = self.storage.get_settings()
            merged = cur.to_dict()
            for key in (
                "telegram_chat_id",
                "check_interval_sec",
                "seat_fetch_mode",
                "seat_api_url",
                "resend_to_email",
                "resend_from_email",
            ):
                if key in body:
                    merged[key] = body[key]
            # Only overwrite secrets if non-empty value was explicitly provided
            for secret_key in ("telegram_bot_token", "bms_cookie", "resend_api_key"):
                val = str(body.get(secret_key) or "").strip()
                if val:
                    merged[secret_key] = val
            if body.get("clear_bms_cookie"):
                merged["bms_cookie"] = ""

            saved = self.storage.save_settings(AppSettings.from_dict(merged))
            masked = saved.to_dict(mask_secrets=True)
            masked["telegram_bot_token"] = ""
            masked["bms_cookie"] = ""
            masked["resend_api_key"] = ""
            self._send_json(HTTPStatus.OK, {"settings": masked})
            return

        if path == "/api/telegram/test":
            cur = self.storage.get_settings()
            tok = str(body.get("telegram_bot_token") or "").strip() or cur.telegram_bot_token
            cid = str(body.get("telegram_chat_id") or "").strip() or cur.telegram_chat_id
            ok, msg = send_test_telegram(tok, cid)
            self.storage.add_notification(
                channel="telegram",
                status="sent" if ok else "failed",
                summary="Test Telegram notification",
                details=msg,
            )
            self._send_json(
                HTTPStatus.OK if ok else HTTPStatus.BAD_REQUEST,
                {"ok": ok, "message": msg},
            )
            return

        if path == "/api/monitor/start":
            self.monitor.start()
            self._send_json(HTTPStatus.OK, {"monitor": self.monitor.get_status()})
            return

        if path == "/api/monitor/stop":
            self.monitor.stop()
            self._send_json(HTTPStatus.OK, {"monitor": self.monitor.get_status()})
            return

        if path == "/api/monitor/check-now":
            results = self.monitor.run_once()
            self._send_json(
                HTTPStatus.OK,
                {"results": results, "monitor": self.monitor.get_status()},
            )
            return

        self._send_json(HTTPStatus.NOT_FOUND, {"error": "Endpoint not found."})

    def do_DELETE(self) -> None:  # noqa: N802
        parsed = urlparse(self.path)
        m_del = re.match(r"^/api/watches/([^/]+)$", parsed.path)
        if m_del:
            wid = m_del.group(1)
            deleted = self.storage.delete_watch(wid)
            self._send_json(
                HTTPStatus.OK if deleted else HTTPStatus.NOT_FOUND,
                {"deleted": deleted},
            )
            return
        self._send_json(HTTPStatus.NOT_FOUND, {"error": "Endpoint not found."})


def create_server(
    host: str, port: int, storage: Storage, monitor: MonitorService
) -> ThreadingHTTPServer:
    handler_cls = partial(
        DashboardRequestHandler, storage=storage, monitor=monitor
    )
    return ThreadingHTTPServer((host, port), handler_cls)
