import unittest

from bms_notifier.detector import (
    build_seat_state,
    build_show_state,
    detect_seat_changes,
    detect_show_changes,
    parse_watch_rows_spec,
)
from bms_notifier.models import CatInfo, DateInfo, SeatInfo, SeatLayout, ShowInfo, WatchConfig


class TestDetector(unittest.TestCase):
    def _make_watch(self, **overrides) -> WatchConfig:
        base = dict(
            id="w1",
            name="Coolie",
            bms_url="https://in.bookmyshow.com/movies/chennai/coolie/buytickets/ET00478890",
            watch_rows="G, H5-H8",
            min_adjacent_seats=1,
        )
        base.update(overrides)
        return WatchConfig(**base)

    def test_ticket_release_and_new_theatre_show(self):
        watch = self._make_watch()
        empty_old = build_show_state([], [DateInfo("20261215", "NOT_OPEN")])
        show1 = ShowInfo(
            venue_code="PVRV",
            venue_name="PVR: VR Chennai",
            session_id="101",
            date_code="20261215",
            time="07:20 PM",
            time_code="1920",
            screen_attr="IMAX",
            categories=[CatInfo("GOLD", "350", "3")],
        )
        new_state = build_show_state([show1], [DateInfo("20261215", "BOOKABLE")])

        events = detect_show_changes(empty_old, new_state, watch)
        kinds = [e.kind for e in events]
        self.assertIn("TICKETS_RELEASED", kinds)
        self.assertIn("DATE_OPENED", kinds)
        self.assertIn("NEW_SHOW", kinds)

        # Now same theatre adds a second showtime, and existing category goes 0 -> 3
        show1_sold = ShowInfo(
            venue_code="PVRV",
            venue_name="PVR: VR Chennai",
            session_id="101",
            date_code="20261215",
            time="07:20 PM",
            time_code="1920",
            categories=[CatInfo("GOLD", "350", "0")],
        )
        prev = build_show_state([show1_sold], [DateInfo("20261215", "BOOKABLE")])
        show2 = ShowInfo(
            venue_code="PVRV",
            venue_name="PVR: VR Chennai",
            session_id="102",
            date_code="20261215",
            time="10:30 PM",
            time_code="2230",
            categories=[CatInfo("GOLD", "350", "3")],
        )
        nxt = build_show_state([show1, show2], [DateInfo("20261215", "BOOKABLE")])
        events2 = detect_show_changes(prev, nxt, watch)
        self.assertEqual({e.kind for e in events2}, {"NEW_SHOW", "CATEGORY_BACK"})

    def test_parse_watch_rows_spec(self):
        spec = parse_watch_rows_spec("G, H5-H7, J10")
        self.assertFalse(spec["all_rows"])
        self.assertEqual(spec["rows"], {"G"})
        self.assertEqual(spec["seats"], {"H5", "H6", "H7", "J10"})

    def test_seat_unblock_and_adjacent_gap_handling(self):
        watch = self._make_watch(watch_rows="G", min_adjacent_seats=2, notify_initial_seats=False)

        # Layout 1: G1 available, G2 blocked, G3 available (aisle gap or blocked middle -> not 2 adjacent)
        l1 = SeatLayout(
            venue_code="PVRV",
            venue_name="PVR: VR Chennai",
            session_id="101",
            date_code="20261215",
            show_time="07:20 PM",
            rows={
                "G": [
                    SeatInfo("G1", "G", "1", 1, "GOLD", "350", "AVAILABLE"),
                    SeatInfo("G2", "G", "2", 2, "GOLD", "350", "BLOCKED"),
                    SeatInfo("G3", "G", "3", 3, "GOLD", "350", "AVAILABLE"),
                ]
            },
        )
        # Initial check with notify_initial_seats=False emits nothing
        self.assertEqual(detect_seat_changes(None, l1, watch), [])
        s1 = build_seat_state(l1)

        # Layout 2: G2 becomes unblocked -> creates G1-G3 (3 adj)
        l2 = SeatLayout(
            venue_code="PVRV",
            venue_name="PVR: VR Chennai",
            session_id="101",
            date_code="20261215",
            show_time="07:20 PM",
            rows={
                "G": [
                    SeatInfo("G1", "G", "1", 1, "GOLD", "350", "AVAILABLE"),
                    SeatInfo("G2", "G", "2", 2, "GOLD", "350", "AVAILABLE"),
                    SeatInfo("G3", "G", "3", 3, "GOLD", "350", "AVAILABLE"),
                ]
            },
        )
        ev = detect_seat_changes(s1, l2, watch)
        self.assertEqual(len(ev), 1)
        self.assertEqual(ev[0].kind, "SEAT_UNBLOCKED")
        self.assertIn("G1-G3 (3 adj)", ev[0].detail)

        # Layout 3: aisle gap (grid_num 1 and 4) should NOT count as adjacent!
        l3 = SeatLayout(
            venue_code="PVRV",
            venue_name="PVR: VR Chennai",
            session_id="101",
            date_code="20261215",
            show_time="07:20 PM",
            rows={
                "G": [
                    SeatInfo("G1", "G", "1", 1, "GOLD", "350", "AVAILABLE"),
                    SeatInfo("G2", "G", "2", 4, "GOLD", "350", "AVAILABLE"),
                ]
            },
        )
        prev_blocked = {"rows": {"G": {"G1": "BLOCKED", "G2": "BLOCKED"}}}
        self.assertEqual(detect_seat_changes(prev_blocked, l3, watch), [])


if __name__ == "__main__":
    unittest.main()
