"""Unit tests for DVC booking windows, date arithmetic, resort lookup, and parsers."""

from __future__ import annotations

import unittest
from datetime import date, datetime
from zoneinfo import ZoneInfo

import availability
import booking_windows
import dvc_service
from date_utils import add_months, subtract_months

ET = ZoneInfo("America/New_York")


class DateUtilsTests(unittest.TestCase):
    def test_add_months_clamps_month_end_and_leap_years(self) -> None:
        self.assertEqual(add_months(date(2027, 1, 31), 1), date(2027, 2, 28))
        self.assertEqual(add_months(date(2028, 1, 31), 1), date(2028, 2, 29))
        self.assertEqual(add_months(date(2026, 5, 15), 11), date(2027, 4, 15))

    def test_subtract_months_clamps_month_end_and_crosses_year(self) -> None:
        self.assertEqual(subtract_months(date(2027, 3, 31), 1), date(2027, 2, 28))
        self.assertEqual(subtract_months(date(2028, 3, 31), 1), date(2028, 2, 29))
        self.assertEqual(subtract_months(date(2027, 10, 15), 11), date(2026, 11, 15))
        self.assertEqual(subtract_months(date(2027, 10, 15), 7), date(2027, 3, 15))


class BookingWindowsTests(unittest.TestCase):
    def test_parse_user_date_formats(self) -> None:
        self.assertEqual(booking_windows.parse_user_date("2027-10-15"), date(2027, 10, 15))
        self.assertEqual(booking_windows.parse_user_date("10/15/2027"), date(2027, 10, 15))
        self.assertEqual(booking_windows.parse_user_date("Oct 15, 2027"), date(2027, 10, 15))
        with self.assertRaises(ValueError):
            booking_windows.parse_user_date("not-a-date")

    def test_format_countdown(self) -> None:
        now = datetime(2027, 1, 1, 8, 0, tzinfo=ET)
        self.assertIn("OPEN NOW", booking_windows.format_countdown(now, now))
        later_same_day = datetime(2027, 1, 1, 10, 30, tzinfo=ET)
        self.assertIn("2h 30m", booking_windows.format_countdown(later_same_day, now))
        future = datetime(2027, 1, 4, 9, 15, tzinfo=ET)
        self.assertIn("3d 1h 15m", booking_windows.format_countdown(future, now))


class AvailabilityHelpersTests(unittest.TestCase):
    def test_resolve_resort_code(self) -> None:
        self.assertEqual(availability.resolve_resort_code("vwl"), "VWL")
        self.assertEqual(availability.resolve_resort_code("Riviera"), "RIV")
        self.assertEqual(availability.resolve_resort_code("BoardWalk"), "BWV")

    def test_friendly_room_name(self) -> None:
        self.assertEqual(availability.friendly_room_name("XA", "Deluxe Studio"), "Deluxe Studio (XA)")
        self.assertEqual(availability.friendly_room_name("1B", "1-Bedroom"), "1-Bedroom Villa (1B)")
        self.assertEqual(availability.friendly_room_name("", "Deluxe Studio"), "Deluxe Studio")


class DvcServiceTests(unittest.TestCase):
    def test_calculate_windows_for_target_trip(self) -> None:
        result = dvc_service.calculate_windows("2027-10-15")
        self.assertEqual(result["mode"], "trip")
        self.assertEqual(result["target_date_iso"], "2027-10-15")
        self.assertTrue(result["home_resort_11m"]["opens_at_iso"].startswith("2026-11-15T08:00:00"))
        self.assertTrue(result["other_resorts_7m"]["opens_at_iso"].startswith("2027-03-15T08:00:00"))

    def test_calculate_windows_today_mode(self) -> None:
        result = dvc_service.calculate_windows()
        self.assertEqual(result["mode"], "today")
        self.assertIn("farthest_11m_iso", result)
        self.assertIn("farthest_7m_iso", result)

    def test_format_trip_date(self) -> None:
        self.assertEqual(dvc_service._format_trip_date("2027-07-14"), "Jul 14, 2027")
        self.assertEqual(dvc_service._format_trip_date("N/A"), "N/A")
        self.assertEqual(dvc_service._format_trip_date(""), "N/A")

    def test_normalize_reservation_nested_stay_details(self) -> None:
        raw = {
            "reservationNumber": "491002345678",
            "stayDetails": {
                "resortCode": "VWL",
                "checkInDate": "2027-10-15",
                "checkOutDate": "2027-10-20",
                "roomType": "1B",
                "totalPoints": 145,
                "totalNights": 5,
            },
        }
        norm = dvc_service._normalize_reservation(raw)
        self.assertEqual(norm["resort_code"], "VWL")
        self.assertIn("Boulder Ridge", norm["resort"])
        self.assertEqual(norm["check_in"], "Oct 15, 2027")
        self.assertEqual(norm["check_out"], "Oct 20, 2027")
        self.assertEqual(norm["room_type"], "1-Bedroom Villa")
        self.assertEqual(norm["points"], 145)
        self.assertEqual(norm["nights"], 5)


if __name__ == "__main__":
    unittest.main()
