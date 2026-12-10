import base64
import gzip
import json
import sqlite3
import unittest
from unittest.mock import patch

from bms_notifier.models import ChangeEvent, WatchConfig
from bms_notifier.telegram import format_telegram_alert
from cloud_runner import request_json, run_cycle


class TestCloudRunner(unittest.TestCase):
    def test_checkpoint_reuses_watch_and_never_stores_telegram_token(self):
        endpoint = "https://bms.example.workers.dev/internal/checkpoint"
        token = "sentinel-value"
        checkpoint = {
            "snapshot": "", "dashboard": {}, "running": False,
            "jobs": [{
                "id": "new-watch", "path": "/api/watches", "method": "POST",
                "body": json.dumps({
                    "name": "Dune: Part Three",
                    "bms_url": "https://in.bookmyshow.com/movies/hyderabad/dune-part-three/ET00491771",
                    "screens": "Dolby Cinema",
                    "watch_rows": "C,D",
                }),
            }],
        }
        completed = []

        def worker(url, method="GET", body=None, key=""):
            if url != endpoint:
                return request_json(url, method, body, key)
            self.assertEqual(key, "runner-key")
            if method == "GET":
                return 200, checkpoint
            completed.extend(body["completed"])
            checkpoint.update(body, jobs=[])
            return 200, {"ok": True}

        with patch("cloud_runner.request_json", side_effect=worker):
            run_cycle(endpoint, "runner-key", token)
            run_cycle(endpoint, "runner-key", token)

        self.assertEqual(len(completed), 1)
        dashboard = checkpoint["dashboard"]
        self.assertEqual(dashboard["watches"][0]["screens"], "Dolby Cinema")
        self.assertFalse(dashboard["monitor"]["running"])
        self.assertNotIn(token, json.dumps(dashboard))
        data = gzip.decompress(base64.b64decode(checkpoint["snapshot"]))
        self.assertNotIn(token.encode(), data)
        with sqlite3.connect(":memory:") as db:
            db.deserialize(data)
            self.assertEqual(db.execute("SELECT watch_rows FROM watches").fetchone()[0], "C,D")

    def test_alert_uses_ist_and_escapes_supplied_values(self):
        watch = WatchConfig("id", "Film", "https://in.bookmyshow.com/")
        event = ChangeEvent(
            "SEAT_UNBLOCKED", "C Row Unblocked!", "", venue_name="AMB & Co.",
            screen="HDR by Barco", date_code="20261217", show_time="4:35 PM",
            seats="C10, C11", booking_url="https://in.bookmyshow.com/movies/hyderabad/test/ET00439706",
        )
        alert = format_telegram_alert(watch, "Film <HD>", [event])
        for expected in ("C Row Unblocked!", "AMB &amp; Co.", "Film &lt;HD&gt;",
                         "17 December", "4:35 PM", "C10, C11", " IST", "BookMyShow booking link"):
            self.assertIn(expected, alert)
