import unittest

from bms_notifier.bms_client import (
    filter_shows,
    parse_bms_url,
    parse_dates,
    parse_movie_info,
    parse_seat_layout_payload,
    parse_shows,
    resolve_region,
)


class TestBmsClient(unittest.TestCase):
    def test_parse_bms_url(self):
        res = parse_bms_url(
            "https://in.bookmyshow.com/movies/chennai/coolie/buytickets/ET00478890/20261215"
        )
        self.assertEqual(res["event_code"], "ET00478890")
        self.assertEqual(res["region_slug"], "chennai")
        self.assertEqual(res["movie_slug"], "coolie")
        self.assertEqual(res["date_code"], "20261215")

    def test_resolve_region_fallback(self):
        code, slug, *_ = resolve_region("hyderabad")
        self.assertEqual(code, "HYD")
        self.assertEqual(slug, "hyderabad")

    def test_parse_shows_dates_and_filter(self):
        sample = {
            "data": {
                "topStickyWidgets": [
                    {
                        "type": "horizontal-text-list",
                        "data": [
                            {
                                "leftText": {
                                    "data": [{"components": [{"text": "Tamil • 2D"}]}]
                                }
                            }
                        ],
                    },
                    {
                        "type": "horizontal-block-list",
                        "data": [
                            {"id": "20261215", "styleId": "date-selected", "data": ["TUE", "15", "DEC"]},
                            {"id": "20261216", "styleId": "date-disabled", "data": ["WED", "16", "DEC"]},
                        ],
                    },
                ],
                "bottomSheetData": {
                    "format-selector": {
                        "widgets": [
                            {
                                "type": "vertical-text-list",
                                "data": [{"styleId": "bottomsheet-subtitle", "text": "Coolie"}],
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
                                        "additionalData": {
                                            "venueName": "PVR: VR Chennai",
                                            "venueCode": "PVRV",
                                        },
                                        "showtimes": [
                                            {
                                                "title": "07:20 PM",
                                                "screenAttr": "IMAX",
                                                "additionalData": {
                                                    "sessionId": "101",
                                                    "showDateCode": "20261215",
                                                    "showTimeCode": "1920",
                                                    "categories": [
                                                        {"priceDesc": "GOLD", "curPrice": "350", "availStatus": "3"}
                                                    ],
                                                },
                                            },
                                            {
                                                "title": "10:30 AM",
                                                "additionalData": {
                                                    "sessionId": "102",
                                                    "showDateCode": "20261215",
                                                    "showTimeCode": "1030",
                                                    "categories": [
                                                        {"priceDesc": "GOLD", "curPrice": "250", "availStatus": "0"}
                                                    ],
                                                },
                                            },
                                        ],
                                    }
                                ],
                            }
                        ],
                    }
                ],
            }
        }

        info = parse_movie_info(sample)
        self.assertEqual(info["name"], "Coolie")
        self.assertEqual(info["language"], "Tamil • 2D")

        dates = parse_dates(sample)
        self.assertEqual(len(dates), 2)
        self.assertEqual(dates[0].status, "BOOKABLE")
        self.assertEqual(dates[1].status, "NOT_OPEN")

        shows = parse_shows(sample)
        self.assertEqual(len(shows), 2)

        night = filter_shows(shows, theatre_filter="PVR", time_periods="night", date_codes="20261215")
        self.assertEqual(len(night), 1)
        self.assertEqual(night[0].session_id, "101")

        exact = filter_shows(shows, show_times="10:30 AM")
        self.assertEqual(len(exact), 1)
        self.assertEqual(exact[0].session_id, "102")

    def test_parse_seat_layout_col_areas(self):
        payload = {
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
                                            {"GridSeatNum": 3, "seatNumber": 2, "displaySeatNumber": "G2", "SeatStatus": "0"},
                                            {"GridSeatNum": 1, "seatNumber": 1, "displaySeatNumber": "G1", "SeatStatus": "3"},
                                        ],
                                    }
                                ],
                            }
                        ]
                    }
                }
            }
        }
        layout = parse_seat_layout_payload(payload, venue_code="PVRV", session_id="101")
        self.assertIn("G", layout.rows)
        self.assertEqual([s.seat_id for s in layout.rows["G"]], ["G1", "G2"])
        self.assertEqual(layout.rows["G"][0].status, "UNAVAILABLE")
        self.assertEqual(layout.rows["G"][1].status, "AVAILABLE")

    def test_parse_seat_layout_sections_and_strdata(self):
        sections_payload = {
            "sections": [
                {
                    "name": "VIP",
                    "price": "400",
                    "rows": [
                        {
                            "rowName": "H",
                            "seats": [
                                {"seatId": "H1", "gridNum": 1, "status": "AVAILABLE"},
                                {"seatId": "H2", "gridNum": 2, "status": "BOOKED"},
                            ],
                        }
                    ],
                }
            ]
        }
        l1 = parse_seat_layout_payload(sections_payload)
        self.assertEqual(l1.rows["H"][0].status, "AVAILABLE")
        self.assertEqual(l1.rows["H"][1].status, "BOOKED")

        l2 = parse_seat_layout_payload("A:1|3|A1,2|0|A2;B:1|1|B1")
        self.assertEqual(l2.rows["A"][0].status, "UNAVAILABLE")
        self.assertEqual(l2.rows["A"][1].status, "AVAILABLE")
        self.assertEqual(l2.rows["B"][0].status, "BOOKED")


if __name__ == "__main__":
    unittest.main()
