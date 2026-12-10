"""Telegram Bot API notifier (primary) and optional Resend email fallback."""

from datetime import datetime, timedelta, timezone
from html import escape

from .bms_client import http_request
from .models import AppSettings, ChangeEvent, WatchConfig


IST = timezone(timedelta(hours=5, minutes=30), "IST")
DEFAULT_TELEGRAM_CHAT_ID = "1277852757"


def format_telegram_alert(
    watch: WatchConfig,
    movie_name: str,
    events: list[ChangeEvent],
) -> str:
    detected = datetime.now(IST).strftime("%I:%M:%S %p").lstrip("0") + " IST"
    blocks = []
    for event in events:
        lines = [f"\U0001f39f\ufe0f <b>{escape(event.title)}</b>",
                 f"\U0001f3ac Movie: {escape(movie_name or watch.name)}"]
        if event.venue_name:
            lines.append(f"\U0001f3e2 Theatre: {escape(event.venue_name)}")
        if event.screen:
            lines.append(f"\U0001f4fd\ufe0f Screen: {escape(event.screen)}")
        if event.date_code:
            try:
                date = datetime.strptime(event.date_code, "%Y%m%d").strftime("%d %B").lstrip("0")
            except ValueError:
                date = event.date_code
            lines.append(f"\U0001f4c5 Date: {escape(date)}")
        if event.show_time:
            lines.append(f"\U0001f552 Show: {escape(event.show_time)}")
        if event.seats:
            lines.append(f"\U0001f4ba Available seats: {escape(event.seats)}")
        elif event.detail:
            lines.append(escape(event.detail))
        lines.append(f"\U0001f514 Detected at: {detected}")
        if event.booking_url:
            url = event.booking_url.split("#", 1)[0]
            if url.startswith("https://in.bookmyshow.com/"):
                lines.extend(("", f'\U0001f517 <a href="{escape(url)}">BookMyShow booking link</a>'))
        blocks.append("\n".join(lines))
    return "\n\n".join(blocks)


def send_telegram_message(
    bot_token: str,
    chat_ids: str,
    html_text: str,
    disable_web_preview: bool = True,
) -> tuple[bool, str]:
    """Send an HTML message to one or more comma-separated Telegram chat IDs."""
    token = (bot_token or "").strip()
    ids = [cid.strip() for cid in (chat_ids or "").split(",") if cid.strip()]
    if not token or not ids:
        return False, "Telegram bot token or chat ID is not configured."
    if len(html_text) > 4096:
        return False, "Telegram message exceeds the size limit."

    url = f"https://api.telegram.org/bot{token}/sendMessage"
    errors: list[str] = []

    for cid in ids:
        payload = {
            "chat_id": cid,
            "text": html_text,
            "parse_mode": "HTML",
            "disable_web_page_preview": disable_web_preview,
        }
        try:
            resp = http_request("POST", url, json_body=payload, timeout=15)
            if resp.status_code == 200:
                try:
                    data = resp.json()
                    if not data.get("ok", False):
                        errors.append(f"chat {cid}: {data.get('description', 'API error')}")
                except ValueError:
                    errors.append(f"chat {cid}: invalid Telegram response")
            else:
                errors.append(f"chat {cid}: HTTP {resp.status_code}")
        except Exception:
            errors.append(f"chat {cid}: Telegram request failed")

    if errors:
        return False, "; ".join(errors)
    return True, f"Sent to {len(ids)} Telegram chat(s)."


def send_test_telegram(bot_token: str, chat_id: str) -> tuple[bool, str]:
    """Send a test notification to verify Telegram credentials."""
    now_str = datetime.now(IST).strftime("%d %b %Y, %I:%M:%S %p IST")
    msg = (
        "✅ <b>BMS Ticket &amp; Seat Notifier Connected!</b>\n\n"
        "You will receive instant alerts here when:\n"
        "• 🎉 Movie tickets get released\n"
        "• 🎬 Selected theatres add a new show\n"
        "• 🔓 Selected rows/seats are unblocked\n\n"
        f"<i>Test sent at {escape(now_str)}</i>"
    )
    return send_telegram_message(bot_token, chat_id, msg)


def send_resend_email(
    settings: AppSettings,
    subject: str,
    events: list[ChangeEvent],
    movie_name: str,
) -> tuple[bool, str]:
    """Optional secondary email notification via Resend."""
    api_key = settings.resend_api_key.strip()
    to = settings.resend_to_email.strip()
    frm = settings.resend_from_email.strip() or "onboarding@resend.dev"
    if not api_key or not to:
        return False, "Resend not configured."

    now_str = datetime.now().strftime("%d %b %Y, %I:%M %p")
    rows = "".join(
        f"<li><strong>{escape(ev.title)}</strong>: {escape(ev.detail)}</li>"
        for ev in events
    )
    html = (
        f"<h2>BMS Alert: {escape(movie_name)}</h2>"
        f"<p>{escape(now_str)}</p>"
        f"<ul>{rows}</ul>"
    )
    plain = "\n".join([subject, now_str, ""] + [f"- {e.title}: {e.detail}" for e in events])

    try:
        resp = http_request(
            "POST",
            "https://api.resend.com/emails",
            headers={"Authorization": f"Bearer {api_key}"},
            json_body={"from": frm, "to": [to], "subject": subject, "text": plain, "html": html},
            timeout=15,
        )
        if resp.status_code in (200, 201):
            return True, f"Email sent to {to}"
        return False, f"Resend HTTP {resp.status_code}: {resp.text[:160]}"
    except Exception as e:
        return False, f"Resend error: {e}"
