import io
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from bms_notifier.bms_client import HttpResponse
from bms_notifier.models import AppSettings, WatchConfig
from bms_notifier.monitor import MonitorService
from bms_notifier.storage import Storage
from bms_notifier.web.server import DashboardRequestHandler


class _FakeSocket:
    def __init__(self, raw_request: bytes):
        self._rfile = io.BytesIO(raw_request)
        self._wfile = io.BytesIO()

    def makefile(self, mode: str, *args, **kwargs):
        return self._rfile if "r" in mode else self._wfile

    def sendall(self, data: bytes) -> None:
        self._wfile.write(data)

    @property
    def raw_response(self) -> bytes:
        return self._wfile.getvalue()


def _call_handler(storage: Storage, monitor: MonitorService, method: str, path: str, body: dict | None = None):
    payload = json.dumps(body).encode("utf-8") if body is not None else b""
    headers = f"{method} {path} HTTP/1.1\r\nHost: localhost\r\n"
    if body is not None:
        headers += f"Content-Type: application/json\r\nContent-Length: {len(payload)}\r\n"
    headers += "\r\n"
    sock = _FakeSocket(headers.encode("utf-8") + payload)
    DashboardRequestHandler(sock, ("127.0.0.1", 0), None, storage=storage, monitor=monitor)
    raw = sock.raw_response
    head, _, resp_body = raw.partition(b"\r\n\r\n")
    status_line = head.split(b"\r\n")[0].decode("utf-8")
    status_code = int(status_line.split(" ")[1])
    return status_code, resp_body


class TestStorageMonitorAndWeb(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db_path = Path(self.tmp.name) / "test.db"
        self.storage = Storage(self.db_path)

    def tearDown(self):
        self.tmp.cleanup()

    def test_storage_crud(self):
        w = WatchConfig(
            id="",
            name="Test Movie",
            bms_url="https://in.bookmyshow.com/movies/chennai/x/buytickets/ET00112233",
            theatres="PVR",
            watch_rows="G, H",
        )
        saved = self.storage.upsert_watch(w)
        self.assertTrue(saved.id)
        self.assertEqual(len(self.storage.list_watches()), 1)

        s = AppSettings(telegram_bot_token="123456:ABCDEF123456", telegram_chat_id="999")
        self.storage.save_settings(s)
        loaded = self.storage.get_settings()
        self.assertEqual(loaded.telegram_chat_id, "999")

        self.assertTrue(self.storage.delete_watch(saved.id))
        self.assertEqual(len(self.storage.list_watches()), 0)

    def test_end_to_end_monitor_sends_telegram_on_show_and_seat_unblock(self):
        self.storage.save_settings(
            AppSettings(
                telegram_bot_token="123456:SECRET_TOKEN",
                telegram_chat_id="424242",
                seat_fetch_mode="api",
            )
        )
        watch = self.storage.upsert_watch(
            WatchConfig(
                id="w1",
                name="Dhurandhar",
                bms_url="https://in.bookmyshow.com/movies/chennai/dhurandhar/buytickets/ET00478890",
                theatres="PVR",
                watch_rows="G",
                notify_initial_seats=False,
            )
        )

        cycle = {"n": 0}
        sent_telegram_payloads = []

        def fake_http(method, url, headers=None, params=None, json_body=None, timeout=15):
            if "api.telegram.org" in url:
                sent_telegram_payloads.append(json_body)
                return HttpResponse(200, json.dumps({"ok": True}))

            if "showtimes-by-event" in url:
                if cycle["n"] == 1:
                    return HttpResponse(200, json.dumps({"data": {"topStickyWidgets": [], "showtimeWidgets": []}}))
                return HttpResponse(
                    200,
                    json.dumps(
                        {
                            "data": {
                                "topStickyWidgets": [],
                                "bottomSheetData": {
                                    "format-selector": {
                                        "widgets": [
                                            {
                                                "type": "vertical-text-list",
                                                "data": [{"styleId": "bottomsheet-subtitle", "text": "Dhurandhar"}],
                                            }
                                        ]
                                    }
                                },
                                "showtimeWidgets": [
                                    {
                                        "type": "groupList",
                                        "data": [
                                            {
                                                "type": "venueGroup",
                                                "data": [
                                                    {
                                                        "type": "venue-card",
                                                        "additionalData": {"venueName": "PVR: Grand Mall", "venueCode": "PVRG"},
                                                        "showtimes": [
                                                            {
                                                                "title": "07:30 PM",
                                                                "additionalData": {
                                                                    "sessionId": "555",
                                                                    "showDateCode": "20261215",
                                                                    "showTimeCode": "1930",
                                                                    "categories": [
                                                                        {"priceDesc": "GOLD", "curPrice": "250", "availStatus": "3"}
                                                                    ],
                                                                },
                                                            }
                                                        ],
                                                    }
                                                ],
                                            }
                                        ],
                                    }
                                ],
                            }
                        }
                    ),
                )

            if "seat-layout" in url:
                g5_status = "3" if cycle["n"] == 2 else "0"
                return HttpResponse(
                    200,
                    json.dumps(
                        {
                            "data": {
                                "seatLayout": {
                                    "colAreas": {
                                        "objArea": [
                                            {
                                                "AreaDesc": "GOLD",
                                                "AreaPrice": "250",
                                                "objRow": [
                                                    {
                                                        "PhyRowId": "G",
                                                        "objSeat": [
                                                            {
                                                                "GridSeatNum": 5,
                                                                "seatNumber": 5,
                                                                "displaySeatNumber": "G5",
                                                                "SeatStatus": g5_status,
                                                            }
                                                        ],
                                                    }
                                                ],
                                            }
                                        ]
                                    }
                                }
                            }
                        }
                    ),
                )
            return HttpResponse(404, "{}")

        monitor = MonitorService(self.storage)
        with patch("bms_notifier.bms_client.http_request", side_effect=fake_http), patch(
            "bms_notifier.telegram.http_request", side_effect=fake_http
        ):
            cycle["n"] = 1
            monitor.run_once(watch.id)
            self.assertEqual(len(sent_telegram_payloads), 0)

            cycle["n"] = 2
            monitor.run_once(watch.id)
            self.assertEqual(len(sent_telegram_payloads), 1)
            self.assertIn("New Show Added at PVR: Grand Mall", sent_telegram_payloads[0]["text"])

            cycle["n"] = 3
            monitor.run_once(watch.id)
            self.assertEqual(len(sent_telegram_payloads), 2)
            self.assertIn("G Row Seats Available!", sent_telegram_payloads[1]["text"])
            self.assertIn("G5", sent_telegram_payloads[1]["text"])

    def test_web_handler_api(self):
        monitor = MonitorService(self.storage)

        code, body = _call_handler(self.storage, monitor, "GET", "/")
        self.assertEqual(code, 200)
        self.assertIn(b"BMS Ticket", body)

        code, body = _call_handler(self.storage, monitor, "GET", "/api/status")
        self.assertEqual(code, 200)
        data = json.loads(body.decode("utf-8"))
        self.assertIn("monitor", data)
        self.assertEqual(data["watches"], [])

        code, body = _call_handler(
            self.storage,
            monitor,
            "POST",
            "/api/watches",
            {
                "name": "API Watch",
                "bms_url": "https://in.bookmyshow.com/movies/chennai/x/buytickets/ET00478890",
                "theatres": "IMAX",
                "watch_rows": "G, H",
            },
        )
        self.assertEqual(code, 200)
        created = json.loads(body.decode("utf-8"))["watch"]
        self.assertEqual(created["watch_rows"], "G, H")

        code, body = _call_handler(
            self.storage,
            monitor,
            "POST",
            f"/api/watches/{created['id']}/toggle",
            {},
        )
        self.assertEqual(code, 200)
        self.assertFalse(json.loads(body.decode("utf-8"))["watch"]["enabled"])

        code, body = _call_handler(
            self.storage,
            monitor,
            "POST",
            "/api/settings",
            {"telegram_bot_token": "tok1234567890", "telegram_chat_id": "111"},
        )
        self.assertEqual(code, 200)
        sres = json.loads(body.decode("utf-8"))["settings"]
        self.assertEqual(sres["telegram_bot_token"], "")
        self.assertTrue(sres["telegram_bot_token_masked"])

        code, body = _call_handler(
            self.storage, monitor, "DELETE", f"/api/watches/{created['id']}"
        )
        self.assertEqual(code, 200)
        self.assertTrue(json.loads(body.decode("utf-8"))["deleted"])


if __name__ == "__main__":
    unittest.main()
