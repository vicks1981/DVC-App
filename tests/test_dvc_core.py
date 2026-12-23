"""Unit tests for DVC booking windows, date arithmetic, resort lookup, and parsers."""

from __future__ import annotations

import unittest
from datetime import date, datetime
from zoneinfo import ZoneInfo

import auto_login
import availability
import booking_windows
import dvc_constants
import dvc_service
import notifications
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
        self.assertEqual(availability.resolve_resort_code("BWALK"), "BWV")
        self.assertEqual(dvc_constants.get_resort_name("BWALK"), "Disney's BoardWalk Villas")

    def test_friendly_room_name(self) -> None:
        self.assertEqual(availability.friendly_room_name("XA", "Deluxe Studio"), "Deluxe Studio (XA)")
        self.assertEqual(availability.friendly_room_name("1B", "1-Bedroom"), "1-Bedroom Villa (1B)")
        self.assertEqual(availability.friendly_room_name("", "Deluxe Studio"), "Deluxe Studio")

    def test_view_filtering(self) -> None:
        self.assertTrue(availability.matches_view_filter("Deluxe Studio - Resort View", ["resort"]))
        self.assertTrue(availability.matches_view_filter("Deluxe Studio - Standard View", ["resort"]))
        self.assertFalse(availability.matches_view_filter("Deluxe Studio - Preferred View", ["resort"]))
        self.assertTrue(availability.matches_view_filter("Deluxe Studio - Preferred View", ["preferred"]))
        self.assertTrue(availability.matches_view_filter("Deluxe Studio - Garden or Pool View", ["lake"]))
        self.assertFalse(availability.matches_view_filter("Deluxe Studio - Garden or Pool View", ["resort"]))
        self.assertTrue(availability.matches_view_filter("Deluxe Studio - Boardwalk View", ["boardwalk"]))
        self.assertTrue(availability.matches_view_filter("Deluxe Studio - Savanna View", []))

    def test_extract_room_label_enrichment(self) -> None:
        dom_lookup = {
            ("code", "BLT", "XB"): "Deluxe Studio - Preferred View",
            ("pts", "BWV", "partial", 11): "Deluxe Studio - Resort View",
        }
        api_lookup = {("AKV", "SV"): "Deluxe Studio - Savanna View"}
        self.assertEqual(
            availability._extract_room_label({"roomCode": "XB"}, "BLT", "waitlist", 60, "Deluxe Studio", dom_lookup, api_lookup),
            "Deluxe Studio - Preferred View",
        )
        self.assertEqual(
            availability._extract_room_label({"roomCode": "ZA"}, "BWV", "partial", 11, "Deluxe Studio", dom_lookup, api_lookup),
            "Deluxe Studio - Resort View",
        )
        self.assertEqual(
            availability._extract_room_label({"roomCode": "SV"}, "AKV", "full", 55, "Deluxe Studio", dom_lookup, api_lookup),
            "Deluxe Studio - Savanna View",
        )


class DvcServiceTests(unittest.TestCase):
    def test_calculate_windows_for_target_trip(self) -> None:
        result = dvc_service.calculate_windows("2027-10-15")
        self.assertEqual(result["mode"], "trip")
        self.assertEqual(result["target_date_iso"], "2027-10-15")
        self.assertTrue(result["home_resort_11m"]["opens_at_iso"].startswith("2026-11-15T08:00:00"))
        self.assertTrue(result["other_resorts_7m"]["opens_at_iso"].startswith("2027-03-15T08:00:00"))

    def test_calculate_windows_today_mode_before_and_after_8am(self) -> None:
        before_8am = datetime(2026, 12, 22, 7, 30, tzinfo=ET)
        after_8am = datetime(2026, 12, 22, 8, 5, tzinfo=ET)

        res_before = dvc_service.calculate_windows(now_et=before_8am)
        res_after = dvc_service.calculate_windows(now_et=after_8am)

        self.assertTrue(res_before["before_8am_et"])
        self.assertEqual(res_before["farthest_11m_iso"], "2027-11-21")
        self.assertEqual(res_before["farthest_7m_iso"], "2027-07-21")

        self.assertFalse(res_after["before_8am_et"])
        self.assertEqual(res_after["farthest_11m_iso"], "2027-11-22")
        self.assertEqual(res_after["farthest_7m_iso"], "2027-07-22")

    def test_format_trip_date(self) -> None:
        self.assertEqual(dvc_service._format_trip_date("2027-07-14"), "Jul 14, 2027")
        self.assertEqual(dvc_service._format_trip_date("N/A"), "N/A")
        self.assertEqual(dvc_service._format_trip_date(""), "N/A")

    def test_normalize_reservation_nested_stay_details(self) -> None:
        raw = {
            "reservationNumber": "491002345678",
            "stayDetails": {
                "resortCode": "BWALK",
                "checkInDate": "2027-10-15",
                "checkOutDate": "2027-10-20",
                "roomType": "1B",
                "totalPoints": 145,
                "totalNights": 5,
            },
        }
        norm = dvc_service._normalize_reservation(raw)
        self.assertEqual(norm["resort_code"], "BWV")
        self.assertIn("BoardWalk", norm["resort"])
        self.assertEqual(norm["check_in"], "Oct 15, 2027")
        self.assertEqual(norm["check_out"], "Oct 20, 2027")
        self.assertEqual(norm["room_type"], "1-Bedroom Villa")
        self.assertEqual(norm["points"], 145)
        self.assertEqual(norm["nights"], 5)

    def test_notification_recipient_parsing(self) -> None:
        self.assertEqual(
            notifications.get_imessage_recipients("+15551234567, user@icloud.com "),
            ["+15551234567", "user@icloud.com"],
        )
        self.assertEqual(notifications.get_imessage_recipients(""), [])

    def test_extract_otp_code_from_disney_emails(self) -> None:
        self.assertEqual(
            auto_login.extract_otp_code("Your MyDisney one-time passcode is 482913. It expires in 15 minutes."),
            "482913",
        )
        html_body = (
            '<html><head><style>.btn { color: #123456; background: #654321; }</style></head>'
            '<body><p>Enter this verification code to sign in:</p><h1>907341</h1></body></html>'
        )
        self.assertEqual(auto_login.extract_otp_code(html_body), "907341")
        self.assertEqual(auto_login.extract_otp_code("No code in this message"), "")


if __name__ == "__main__":
    unittest.main()
