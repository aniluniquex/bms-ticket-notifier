"""Core data models for BMS Ticket & Seat Notifier."""

from dataclasses import dataclass, field, asdict
from datetime import datetime, timezone


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


@dataclass
class CatInfo:
    name: str
    price: str
    status: str  # "0"=SOLD OUT, "1"=ALMOST FULL, "2"=FILLING FAST, "3"=AVAILABLE


@dataclass
class ShowInfo:
    venue_code: str
    venue_name: str
    session_id: str
    date_code: str
    time: str
    time_code: str
    screen_attr: str = ""
    categories: list[CatInfo] = field(default_factory=list)


@dataclass
class DateInfo:
    date_code: str
    status: str  # "BOOKABLE", "AVAILABLE", "NOT_OPEN", "UNKNOWN"


@dataclass
class SeatInfo:
    seat_id: str        # e.g. "G7"
    row: str            # e.g. "G"
    number: str         # e.g. "7"
    grid_num: int       # physical grid column index (used for adjacency / aisle gaps)
    category: str = ""  # e.g. "GOLD", "DIAMOND"
    price: str = ""
    status: str = "UNKNOWN"  # "AVAILABLE", "BOOKED", "BLOCKED", "LOCKED", "UNAVAILABLE", "UNKNOWN"


@dataclass
class SeatLayout:
    venue_code: str
    venue_name: str
    session_id: str
    date_code: str
    show_time: str
    rows: dict[str, list[SeatInfo]] = field(default_factory=dict)
    source: str = "api"
    error: str = ""

    def to_dict(self) -> dict:
        return {
            "venue_code": self.venue_code,
            "venue_name": self.venue_name,
            "session_id": self.session_id,
            "date_code": self.date_code,
            "show_time": self.show_time,
            "source": self.source,
            "error": self.error,
            "rows": {
                row_id: [asdict(s) for s in seats]
                for row_id, seats in self.rows.items()
            },
        }


@dataclass
class WatchConfig:
    id: str
    name: str
    bms_url: str
    enabled: bool = True
    dates: str = ""                 # comma-separated YYYYMMDD
    theatres: str = ""              # comma-separated theatre names or venue codes
    time_periods: str = ""          # comma-separated: morning,afternoon,evening,night
    show_times: str = ""            # comma-separated e.g. "07:20 PM, 10:30 PM"
    watch_rows: str = ""            # comma-separated rows/seats/ranges e.g. "G, H, J5-J10"
    min_adjacent_seats: int = 1     # >=1; require N adjacent seats in watched row
    notify_ticket_release: bool = True
    notify_new_show: bool = True
    notify_category_back: bool = True
    notify_seat_unblock: bool = True
    notify_initial_seats: bool = True
    created_at: str = field(default_factory=utc_now_iso)
    updated_at: str = field(default_factory=utc_now_iso)
    screens: str = ""

    def to_dict(self) -> dict:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict) -> "WatchConfig":
        now = utc_now_iso()
        return cls(
            id=str(data.get("id") or ""),
            name=str(data.get("name") or "Movie Watch"),
            bms_url=str(data.get("bms_url") or "").strip(),
            enabled=bool(data.get("enabled", True)),
            dates=str(data.get("dates") or "").strip(),
            theatres=str(data.get("theatres") or "").strip(),
            time_periods=str(data.get("time_periods") or "").strip(),
            show_times=str(data.get("show_times") or "").strip(),
            watch_rows=str(data.get("watch_rows") or "").strip(),
            min_adjacent_seats=max(1, int(data.get("min_adjacent_seats") or 1)),
            notify_ticket_release=bool(data.get("notify_ticket_release", True)),
            notify_new_show=bool(data.get("notify_new_show", True)),
            notify_category_back=bool(data.get("notify_category_back", True)),
            notify_seat_unblock=bool(data.get("notify_seat_unblock", True)),
            notify_initial_seats=bool(data.get("notify_initial_seats", True)),
            created_at=str(data.get("created_at") or now),
            updated_at=str(data.get("updated_at") or now),
            screens=str(data.get("screens") or "").strip(),
        )


@dataclass
class AppSettings:
    telegram_bot_token: str = ""
    telegram_chat_id: str = ""
    check_interval_sec: int = 60
    seat_fetch_mode: str = "auto"   # "auto" | "api" | "browser"
    bms_cookie: str = ""
    seat_api_url: str = ""
    resend_api_key: str = ""
    resend_to_email: str = ""
    resend_from_email: str = "onboarding@resend.dev"

    def to_dict(self, mask_secrets: bool = False) -> dict:
        data = asdict(self)
        if mask_secrets:
            if data["telegram_bot_token"]:
                tok = data["telegram_bot_token"]
                data["telegram_bot_token_masked"] = (
                    tok[:6] + "..." + tok[-4:] if len(tok) > 12 else "***"
                )
            else:
                data["telegram_bot_token_masked"] = ""
        return data

    @classmethod
    def from_dict(cls, data: dict) -> "AppSettings":
        mode = str(data.get("seat_fetch_mode") or "auto").lower().strip()
        if mode not in ("auto", "api", "browser"):
            mode = "auto"
        try:
            interval = int(data.get("check_interval_sec") or 60)
        except (TypeError, ValueError):
            interval = 60
        return cls(
            telegram_bot_token=str(data.get("telegram_bot_token") or "").strip(),
            telegram_chat_id=str(data.get("telegram_chat_id") or "").strip(),
            check_interval_sec=max(15, interval),
            seat_fetch_mode=mode,
            bms_cookie=str(data.get("bms_cookie") or "").strip(),
            seat_api_url=str(data.get("seat_api_url") or "").strip(),
            resend_api_key=str(data.get("resend_api_key") or "").strip(),
            resend_to_email=str(data.get("resend_to_email") or "").strip(),
            resend_from_email=str(
                data.get("resend_from_email") or "onboarding@resend.dev"
            ).strip(),
        )


@dataclass
class ChangeEvent:
    kind: str  # "TICKETS_RELEASED" | "DATE_OPENED" | "NEW_SHOW" | "CATEGORY_BACK" | "SEAT_UNBLOCKED"
    title: str
    detail: str
    venue_name: str = ""
    venue_code: str = ""
    date_code: str = ""
    show_time: str = ""
    session_id: str = ""
    booking_url: str = ""
    screen: str = ""
    seats: str = ""

    def to_dict(self) -> dict:
        return asdict(self)
