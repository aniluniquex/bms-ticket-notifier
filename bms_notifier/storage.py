"""SQLite persistence layer for watches, settings, state snapshots, and logs."""

import json
import os
import sqlite3
import threading
import uuid
from contextlib import contextmanager
from pathlib import Path

from .models import AppSettings, WatchConfig, utc_now_iso


DEFAULT_DB_PATH = "bms_notifier.db"


class Storage:
    """Thread-safe SQLite store for BMS Ticket & Seat Notifier."""

    def __init__(self, db_path: str | Path = DEFAULT_DB_PATH, *, runtime_settings: AppSettings | None = None):
        self.db_path = str(db_path)
        self.runtime_settings = runtime_settings
        self._lock = threading.RLock()
        self._init_db()

    @contextmanager
    def _connect(self):
        conn = sqlite3.connect(self.db_path, timeout=15, check_same_thread=False)
        conn.row_factory = sqlite3.Row
        try:
            conn.execute("PRAGMA journal_mode=WAL;")
            conn.execute("PRAGMA foreign_keys=ON;")
            with conn:
                yield conn
        finally:
            conn.close()

    def _init_db(self) -> None:
        with self._lock, self._connect() as conn:
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS settings (
                    key TEXT PRIMARY KEY,
                    value TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS watches (
                    id TEXT PRIMARY KEY,
                    name TEXT NOT NULL,
                    bms_url TEXT NOT NULL,
                    enabled INTEGER NOT NULL DEFAULT 1,
                    dates TEXT NOT NULL DEFAULT '',
                    theatres TEXT NOT NULL DEFAULT '',
                    time_periods TEXT NOT NULL DEFAULT '',
                    show_times TEXT NOT NULL DEFAULT '',
                    watch_rows TEXT NOT NULL DEFAULT '',
                    min_adjacent_seats INTEGER NOT NULL DEFAULT 1,
                    notify_ticket_release INTEGER NOT NULL DEFAULT 1,
                    notify_new_show INTEGER NOT NULL DEFAULT 1,
                    notify_category_back INTEGER NOT NULL DEFAULT 1,
                    notify_seat_unblock INTEGER NOT NULL DEFAULT 1,
                    notify_initial_seats INTEGER NOT NULL DEFAULT 1,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS watch_states (
                    watch_id TEXT PRIMARY KEY,
                    state_json TEXT NOT NULL,
                    updated_at TEXT NOT NULL,
                    FOREIGN KEY (watch_id) REFERENCES watches(id) ON DELETE CASCADE
                );

                CREATE TABLE IF NOT EXISTS seat_states (
                    state_key TEXT PRIMARY KEY,
                    watch_id TEXT NOT NULL,
                    venue_code TEXT NOT NULL,
                    session_id TEXT NOT NULL,
                    state_json TEXT NOT NULL,
                    updated_at TEXT NOT NULL,
                    FOREIGN KEY (watch_id) REFERENCES watches(id) ON DELETE CASCADE
                );

                CREATE TABLE IF NOT EXISTS notifications (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    watch_id TEXT NOT NULL DEFAULT '',
                    watch_name TEXT NOT NULL DEFAULT '',
                    channel TEXT NOT NULL,
                    status TEXT NOT NULL,
                    summary TEXT NOT NULL,
                    details TEXT NOT NULL DEFAULT '',
                    created_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS check_logs (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    watch_id TEXT NOT NULL DEFAULT '',
                    watch_name TEXT NOT NULL DEFAULT '',
                    level TEXT NOT NULL,
                    message TEXT NOT NULL,
                    shows_count INTEGER NOT NULL DEFAULT 0,
                    changes_count INTEGER NOT NULL DEFAULT 0,
                    created_at TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS alert_outbox (
                    id INTEGER PRIMARY KEY,
                    watch_id TEXT NOT NULL,
                    watch_name TEXT NOT NULL,
                    summary TEXT NOT NULL,
                    message TEXT NOT NULL
                );
                """
            )
            if "screens" not in {row["name"] for row in conn.execute("PRAGMA table_info(watches)")}:
                conn.execute("ALTER TABLE watches ADD COLUMN screens TEXT NOT NULL DEFAULT ''")
            self._seed_env_settings_if_empty(conn)

    def _seed_env_settings_if_empty(self, conn: sqlite3.Connection) -> None:
        row = conn.execute(
            "SELECT value FROM settings WHERE key = 'app_settings'"
        ).fetchone()
        if row is not None:
            return
        settings = AppSettings(check_interval_sec=300) if self.runtime_settings else AppSettings(
            telegram_bot_token=os.getenv("TELEGRAM_BOT_TOKEN", ""),
            telegram_chat_id=os.getenv("TELEGRAM_CHAT_ID", ""),
            check_interval_sec=int(os.getenv("CHECK_INTERVAL_SEC", "60") or 60),
            seat_fetch_mode=os.getenv("BMS_SEAT_MODE", "auto"),
            bms_cookie=os.getenv("BMS_COOKIE", ""),
            seat_api_url=os.getenv("BMS_SEAT_API_URL", ""),
            resend_api_key=os.getenv("RESEND_API_KEY", ""),
            resend_to_email=os.getenv("RESEND_TO_EMAIL", ""),
            resend_from_email=os.getenv("RESEND_FROM_EMAIL", "onboarding@resend.dev"),
        )
        conn.execute(
            "INSERT INTO settings (key, value) VALUES ('app_settings', ?)",
            (json.dumps(settings.to_dict()),),
        )

    # ── Settings ──────────────────────────────────────────────────────
    def get_settings(self) -> AppSettings:
        with self._lock, self._connect() as conn:
            row = conn.execute(
                "SELECT value FROM settings WHERE key = 'app_settings'"
            ).fetchone()
            if not row:
                return AppSettings()
            try:
                saved = AppSettings.from_dict(json.loads(row["value"]))
            except (json.JSONDecodeError, TypeError):
                return AppSettings()
            if self.runtime_settings is not None:
                values = self.runtime_settings.to_dict()
                values["check_interval_sec"] = saved.check_interval_sec
                return AppSettings.from_dict(values)
            return saved

    def save_settings(self, settings: AppSettings) -> AppSettings:
        if self.runtime_settings is not None:
            settings = AppSettings(check_interval_sec=max(300, settings.check_interval_sec))
        with self._lock, self._connect() as conn:
            conn.execute(
                "INSERT OR REPLACE INTO settings (key, value) VALUES ('app_settings', ?)",
                (json.dumps(settings.to_dict()),),
            )
        return settings

    # ── Watches ───────────────────────────────────────────────────────
    def _row_to_watch(self, row: sqlite3.Row) -> WatchConfig:
        return WatchConfig(
            id=row["id"],
            name=row["name"],
            bms_url=row["bms_url"],
            enabled=bool(row["enabled"]),
            dates=row["dates"],
            theatres=row["theatres"],
            time_periods=row["time_periods"],
            show_times=row["show_times"],
            watch_rows=row["watch_rows"],
            min_adjacent_seats=row["min_adjacent_seats"],
            notify_ticket_release=bool(row["notify_ticket_release"]),
            notify_new_show=bool(row["notify_new_show"]),
            notify_category_back=bool(row["notify_category_back"]),
            notify_seat_unblock=bool(row["notify_seat_unblock"]),
            notify_initial_seats=bool(row["notify_initial_seats"]),
            created_at=row["created_at"],
            updated_at=row["updated_at"],
            screens=row["screens"],
        )

    def list_watches(self, enabled_only: bool = False) -> list[WatchConfig]:
        with self._lock, self._connect() as conn:
            q = "SELECT * FROM watches"
            if enabled_only:
                q += " WHERE enabled = 1"
            q += " ORDER BY created_at DESC"
            rows = conn.execute(q).fetchall()
            return [self._row_to_watch(r) for r in rows]

    def get_watch(self, watch_id: str) -> WatchConfig | None:
        with self._lock, self._connect() as conn:
            row = conn.execute(
                "SELECT * FROM watches WHERE id = ?", (watch_id,)
            ).fetchone()
            return self._row_to_watch(row) if row else None

    def upsert_watch(self, watch: WatchConfig) -> WatchConfig:
        now = utc_now_iso()
        if not watch.id:
            watch.id = uuid.uuid4().hex[:10]
        if not watch.created_at:
            watch.created_at = now
        watch.updated_at = now

        with self._lock, self._connect() as conn:
            previous = conn.execute("SELECT * FROM watches WHERE id = ?", (watch.id,)).fetchone()
            conn.execute(
                """
                INSERT INTO watches (
                    id, name, bms_url, enabled, dates, theatres, time_periods,
                    show_times, watch_rows, min_adjacent_seats,
                    notify_ticket_release, notify_new_show,
                    notify_category_back, notify_seat_unblock,
                    notify_initial_seats, created_at, updated_at, screens
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(id) DO UPDATE SET
                    name = excluded.name,
                    bms_url = excluded.bms_url,
                    enabled = excluded.enabled,
                    dates = excluded.dates,
                    theatres = excluded.theatres,
                    time_periods = excluded.time_periods,
                    show_times = excluded.show_times,
                    watch_rows = excluded.watch_rows,
                    min_adjacent_seats = excluded.min_adjacent_seats,
                    notify_ticket_release = excluded.notify_ticket_release,
                    notify_new_show = excluded.notify_new_show,
                    notify_category_back = excluded.notify_category_back,
                    notify_seat_unblock = excluded.notify_seat_unblock,
                    notify_initial_seats = excluded.notify_initial_seats,
                    updated_at = excluded.updated_at,
                    screens = excluded.screens
                """,
                (
                    watch.id,
                    watch.name,
                    watch.bms_url,
                    int(watch.enabled),
                    watch.dates,
                    watch.theatres,
                    watch.time_periods,
                    watch.show_times,
                    watch.watch_rows,
                    int(watch.min_adjacent_seats),
                    int(watch.notify_ticket_release),
                    int(watch.notify_new_show),
                    int(watch.notify_category_back),
                    int(watch.notify_seat_unblock),
                    int(watch.notify_initial_seats),
                    watch.created_at,
                    watch.updated_at,
                    watch.screens,
                ),
            )
            if previous and any(previous[key] != getattr(watch, key) for key in (
                "bms_url", "theatres", "screens", "dates", "show_times", "time_periods"
            )):
                conn.execute("DELETE FROM watch_states WHERE watch_id = ?", (watch.id,))
                conn.execute("DELETE FROM seat_states WHERE watch_id = ?", (watch.id,))
        return watch

    def delete_watch(self, watch_id: str) -> bool:
        with self._lock, self._connect() as conn:
            cur = conn.execute("DELETE FROM watches WHERE id = ?", (watch_id,))
            conn.execute("DELETE FROM alert_outbox WHERE watch_id = ?", (watch_id,))
            return cur.rowcount > 0

    def queue_alert(self, watch: WatchConfig, summary: str, message: str) -> None:
        with self._lock, self._connect() as conn:
            conn.execute(
                "INSERT INTO alert_outbox (watch_id, watch_name, summary, message) VALUES (?, ?, ?, ?)",
                (watch.id, watch.name, summary, message),
            )

    def pending_alerts(self) -> list[dict]:
        with self._lock, self._connect() as conn:
            return [dict(row) for row in conn.execute("SELECT * FROM alert_outbox ORDER BY id LIMIT 20")]

    def remove_alert(self, alert_id: int) -> None:
        with self._lock, self._connect() as conn:
            conn.execute("DELETE FROM alert_outbox WHERE id = ?", (alert_id,))

    # ── State Snapshots ───────────────────────────────────────────────
    def get_watch_state(self, watch_id: str) -> dict | None:
        with self._lock, self._connect() as conn:
            row = conn.execute(
                "SELECT state_json FROM watch_states WHERE watch_id = ?", (watch_id,)
            ).fetchone()
            if not row:
                return None
            try:
                return json.loads(row["state_json"])
            except json.JSONDecodeError:
                return None

    def save_watch_state(self, watch_id: str, state: dict) -> None:
        with self._lock, self._connect() as conn:
            conn.execute(
                """
                INSERT OR REPLACE INTO watch_states (watch_id, state_json, updated_at)
                VALUES (?, ?, ?)
                """,
                (watch_id, json.dumps(state), utc_now_iso()),
            )

    def get_seat_state(
        self, watch_id: str, venue_code: str, session_id: str
    ) -> dict | None:
        key = f"{watch_id}|{venue_code}|{session_id}"
        with self._lock, self._connect() as conn:
            row = conn.execute(
                "SELECT state_json FROM seat_states WHERE state_key = ?", (key,)
            ).fetchone()
            if not row:
                return None
            try:
                return json.loads(row["state_json"])
            except json.JSONDecodeError:
                return None

    def save_seat_state(
        self, watch_id: str, venue_code: str, session_id: str, state: dict
    ) -> None:
        key = f"{watch_id}|{venue_code}|{session_id}"
        with self._lock, self._connect() as conn:
            conn.execute(
                """
                INSERT OR REPLACE INTO seat_states
                (state_key, watch_id, venue_code, session_id, state_json, updated_at)
                VALUES (?, ?, ?, ?, ?, ?)
                """,
                (key, watch_id, venue_code, session_id, json.dumps(state), utc_now_iso()),
            )

    # ── Logs & Notifications ──────────────────────────────────────────
    def add_notification(
        self,
        channel: str,
        status: str,
        summary: str,
        details: str = "",
        watch_id: str = "",
        watch_name: str = "",
    ) -> None:
        with self._lock, self._connect() as conn:
            conn.execute(
                """
                INSERT INTO notifications
                (watch_id, watch_name, channel, status, summary, details, created_at)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (watch_id, watch_name, channel, status, summary, details, utc_now_iso()),
            )

    def list_notifications(self, limit: int = 50) -> list[dict]:
        with self._lock, self._connect() as conn:
            rows = conn.execute(
                "SELECT * FROM notifications ORDER BY id DESC LIMIT ?", (limit,)
            ).fetchall()
            return [dict(r) for r in rows]

    def add_check_log(
        self,
        level: str,
        message: str,
        watch_id: str = "",
        watch_name: str = "",
        shows_count: int = 0,
        changes_count: int = 0,
    ) -> None:
        with self._lock, self._connect() as conn:
            conn.execute(
                """
                INSERT INTO check_logs
                (watch_id, watch_name, level, message, shows_count, changes_count, created_at)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    watch_id,
                    watch_name,
                    level,
                    message,
                    shows_count,
                    changes_count,
                    utc_now_iso(),
                ),
            )
            # Keep table bounded to last 500 entries
            conn.execute(
                """
                DELETE FROM check_logs WHERE id NOT IN (
                    SELECT id FROM check_logs ORDER BY id DESC LIMIT 500
                )
                """
            )

    def list_check_logs(self, limit: int = 80) -> list[dict]:
        with self._lock, self._connect() as conn:
            rows = conn.execute(
                "SELECT * FROM check_logs ORDER BY id DESC LIMIT ?", (limit,)
            ).fetchall()
            return [dict(r) for r in rows]
