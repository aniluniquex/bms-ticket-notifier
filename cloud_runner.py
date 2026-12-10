"""Run the existing checker against the private cloud checkpoint."""

import base64
import gzip
import json
import os
import sqlite3
import sys
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Thread
from urllib.error import HTTPError
from urllib.parse import urlsplit
from urllib.request import Request, urlopen

from bms_notifier.models import AppSettings
from bms_notifier.monitor import MonitorService
from bms_notifier.storage import Storage
from bms_notifier.telegram import DEFAULT_TELEGRAM_CHAT_ID
from bms_notifier.web.server import create_server


def request_json(url, method="GET", body=None, key=""):
    headers = {"Accept": "application/json", "User-Agent": "BMS-Ticket-Notifier/1.0"}
    if key:
        headers["Authorization"] = f"Bearer {key}"
    if body is not None:
        headers["Content-Type"] = "application/json"
    request = Request(url, json.dumps(body).encode() if body is not None else None, headers, method=method)
    try:
        with urlopen(request, timeout=150) as response:
            return response.status, json.load(response)
    except HTTPError as error:
        try:
            result = json.load(error)
        except ValueError:
            result = {}
        if error.headers.get("cf-mitigated") == "challenge":
            result = {"edge_challenge": True}
        return error.code, result


def snapshot_database(db_path):
    checkpoint_path = db_path.with_suffix(".checkpoint")
    checkpoint_path.unlink(missing_ok=True)
    with closing(sqlite3.connect(db_path)) as source:
        source.execute("DELETE FROM seat_states WHERE julianday(updated_at) < julianday('now', '-14 days')")
        source.execute("DELETE FROM notifications WHERE id NOT IN (SELECT id FROM notifications ORDER BY id DESC LIMIT 300)")
        source.commit()
        source.execute("VACUUM INTO ?", (str(checkpoint_path),))
    return base64.b64encode(gzip.compress(checkpoint_path.read_bytes(), compresslevel=6)).decode("ascii")


def due(dashboard, interval):
    last = dashboard.get("monitor", {}).get("last_check_at")
    if not last:
        return True
    delta = datetime.now(timezone.utc) - datetime.fromisoformat(last)
    return delta.total_seconds() >= max(240, interval - 60)


def run_cycle(endpoint, key, token, manual=False):
    status, checkpoint = request_json(endpoint, key=key)
    if status != 200:
        hint = " Edge challenge received." if checkpoint.get("edge_challenge") else ""
        raise RuntimeError(f"Could not load cloud state (HTTP {status}).{hint}")

    with TemporaryDirectory() as temp:
        db_path = Path(temp) / "cloud.db"
        if checkpoint["snapshot"]:
            db_path.write_bytes(gzip.decompress(base64.b64decode(checkpoint["snapshot"])))
        settings = AppSettings(
            telegram_bot_token=token,
            telegram_chat_id=DEFAULT_TELEGRAM_CHAT_ID,
            check_interval_sec=300,
            seat_fetch_mode="api",
            seat_api_url=os.getenv("BMS_SEAT_API_URL", ""),
        )
        storage = Storage(db_path, runtime_settings=settings)
        monitor = MonitorService(storage, defer_delivery=True)
        server = create_server("127.0.0.1", 0, storage, monitor)
        thread = Thread(target=server.serve_forever, daemon=True)
        thread.start()
        local = f"http://127.0.0.1:{server.server_port}"
        running = checkpoint["running"]
        completed = []
        previous = checkpoint["dashboard"]
        try:
            for job in checkpoint["jobs"]:
                path = job["path"]
                if path in ("/api/monitor/start", "/api/monitor/stop"):
                    running = path.endswith("/start")
                    code, result = 200, {"ok": True}
                else:
                    body = json.loads(job["body"]) if job["method"] == "POST" else None
                    if path == "/api/settings":
                        body = {"check_interval_sec": body.get("check_interval_sec")}
                    if path == "/api/telegram/test":
                        body = {}
                    try:
                        code, result = request_json(local + path, job["method"], body)
                    except (OSError, ValueError):
                        code, result = 503, {"error": "The checker could not complete this request."}
                completed.append({"id": job["id"], "status": code, "result": result})

            if running and not monitor.get_status()["last_check_at"] and (
                manual or due(previous, storage.get_settings().check_interval_sec)
            ):
                monitor.run_once()

            def save():
                _, dashboard = request_json(local + "/api/status")
                dashboard["settings"].pop("telegram_bot_token_masked", None)
                dashboard["settings"]["seat_api_url"] = ""
                dashboard["monitor"]["running"] = running
                if not dashboard["monitor"]["last_check_at"]:
                    dashboard["monitor"]["last_check_at"] = previous.get("monitor", {}).get("last_check_at", "")
                    dashboard["monitor"]["last_error"] = previous.get("monitor", {}).get("last_error", "")
                latest = {**previous.get("latest_shows", {}), **dashboard["latest_shows"]}
                dashboard["latest_shows"] = {watch["id"]: latest[watch["id"]]
                                              for watch in dashboard["watches"] if watch["id"] in latest}
                status, _ = request_json(endpoint, "PUT", {
                    "snapshot": snapshot_database(db_path),
                    "dashboard": dashboard,
                    "running": running,
                    "completed": completed,
                }, key)
                if status != 200:
                    raise RuntimeError(f"Could not save cloud state (HTTP {status}).")

            save()
            if storage.pending_alerts():
                monitor.deliver_pending_alerts()
                completed.clear()
                save()
        finally:
            server.shutdown()
            thread.join()
            server.server_close()


def main():
    base = os.getenv("CLOUD_DASHBOARD_URL", "").rstrip("/")
    key = os.getenv("CLOUD_RUNNER_KEY", "")
    token = os.getenv("TELEGRAM_BOT_TOKEN", "")
    parsed = urlsplit(base)
    if not key or parsed.scheme != "https" or not (parsed.hostname or "").endswith(".workers.dev") or (
        parsed.path or parsed.query or parsed.fragment or parsed.username or parsed.password
    ):
        print("Configure CLOUD_DASHBOARD_URL and CLOUD_RUNNER_KEY for the free deployment.", file=sys.stderr)
        return 1
    try:
        run_cycle(base + "/internal/checkpoint", key, token, manual=os.getenv("GITHUB_EVENT_NAME") == "workflow_dispatch")
    except RuntimeError as error:
        print(error, file=sys.stderr)
        return 1
    except Exception as error:
        print(f"Cloud cycle failed ({type(error).__name__}). The next run will retry.", file=sys.stderr)
        return 1
    print("Cloud cycle complete.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
