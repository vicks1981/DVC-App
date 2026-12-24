#!/usr/bin/env python3
"""
availability.py - Disney Vacation Club Live Room Availability Checker

Searches real-time room availability across DVC resorts and room categories
using your authenticated Playwright session.
"""

import sys
import os
import json
import argparse
from datetime import datetime, date, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo
from playwright.sync_api import sync_playwright, TimeoutError as PlaywrightTimeoutError
from rich.console import Console
from rich.table import Table
from rich.panel import Panel

from date_utils import add_months, subtract_months
from dvc_constants import (
    AUTH_STATE_FILE,
    RESORT_NAMES as RESORT_MAP,
    ROOM_CODE_MAP,
    canonical_resort_code,
    get_resort_name,
    save_auth_state_locked,
)
import notifications

console = Console()
DIR = Path(__file__).parent
ET = ZoneInfo("America/New_York")

DVC_BOOKING_URL = "https://disneyvacationclub.disney.go.com/booking/"

ROOM_TYPES = {
    "studio": "Deluxe Studio",
    "deluxe studio": "Deluxe Studio",
    "1-bed": "1-Bedroom",
    "1-bedroom": "1-Bedroom",
    "2-bed": "2-Bedroom",
    "2-bedroom": "2-Bedroom",
    "3-bed": "3-Bedroom",
    "3-bedroom": "3-Bedroom",
    "grand villa": "3-Bedroom"
}

RESORT_KEYWORDS = {
    "VWL": ["Boulder Ridge"],
    "CCV": ["Copper Creek"],
    "BLT": ["Bay Lake"],
    "AKV": ["Animal Kingdom"],
    "BCV": ["Beach Club"],
    "BWV": ["BoardWalk"],
    "OKW": ["Old Key West"],
    "SSR": ["Saratoga Springs"],
    "PVB": ["Polynesian"],
    "RIV": ["Riviera"],
    "VGF": ["Grand Floridian"],
    "VGC": ["Grand Californian"],
    "VDH": ["Disneyland Hotel"],
    "HHI": ["Hilton Head"],
    "VB": ["Vero Beach"],
    "AUL": ["Aulani"],
    "CFW": ["Fort Wilderness", "Cabins"]
}

VIEW_CATEGORIES = [
    {
        "key": "resort",
        "label": "Resort View / Standard",
        "keywords": ["resort view", "standard view", "standard", "woods view"]
    },
    {
        "key": "preferred",
        "label": "Preferred View",
        "keywords": ["preferred view", "preferred"]
    },
    {
        "key": "theme-park",
        "label": "Theme Park View",
        "keywords": ["theme park", "magic kingdom"]
    },
    {
        "key": "lake",
        "label": "Lake / Pool / Garden View",
        "keywords": ["lake view", "water view", "pool/garden", "pool view", "garden view", "garden/pool", "garden or pool", "lagoon view"]
    },
    {
        "key": "savanna",
        "label": "Savanna View",
        "keywords": ["savanna"]
    },
    {
        "key": "boardwalk",
        "label": "BoardWalk View",
        "keywords": ["boardwalk view"]
    },
    {
        "key": "value",
        "label": "Value (AKV)",
        "keywords": ["value"]
    },
    {
        "key": "club",
        "label": "Club Level (AKV)",
        "keywords": ["club level", "kilimanjaro", "concierge"]
    },
    {
        "key": "hospitality",
        "label": "Near Hospitality House (OKW)",
        "keywords": ["hospitality house"]
    },
    {
        "key": "ocean",
        "label": "Ocean / Island View (Aulani / VB)",
        "keywords": ["ocean view", "oceanfront", "island gardens", "island view"]
    },
    {
        "key": "tower",
        "label": "Tower / Duo Studio",
        "keywords": ["tower studio", "duo studio"]
    },
    {
        "key": "lock-off",
        "label": "Lock-Off",
        "keywords": ["lock-off", "lock off"]
    },
    {
        "key": "dedicated",
        "label": "Dedicated",
        "keywords": ["dedicated"]
    }
]

VIEW_CATEGORY_MAP = {v["key"]: v for v in VIEW_CATEGORIES}


def normalize_views(views) -> list:
    """Normalize view filter input (list, comma-separated string, or None) into a list of clean keys/terms."""
    if not views:
        return []
    if isinstance(views, str):
        items = [v.strip() for v in views.split(",")]
    else:
        items = [str(v).strip() for v in views]

    cleaned = []
    for item in items:
        if not item:
            continue
        low = item.lower()
        if low in ("any", "all", "*"):
            return []
        if low not in cleaned:
            cleaned.append(low)
    return cleaned


def format_view_labels(views) -> list:
    """Return human-readable display labels for a list of normalized view filters."""
    normalized = normalize_views(views)
    labels = []
    for v in normalized:
        if v in VIEW_CATEGORY_MAP:
            labels.append(VIEW_CATEGORY_MAP[v]["label"])
        else:
            labels.append(v.replace("-", " ").title())
    return labels


def matches_view_filter(room_name: str, views=None) -> bool:
    """Return True if room_name matches any of the specified view filters (or if no filters are set)."""
    normalized = normalize_views(views)
    if not normalized:
        return True

    text = (room_name or "").lower()
    for vf in normalized:
        if vf in VIEW_CATEGORY_MAP:
            if any(kw in text for kw in VIEW_CATEGORY_MAP[vf]["keywords"]):
                return True
        # Direct substring match (supports custom view terms like 'boardwalk' or 'resort view')
        plain = vf.replace("-", " ")
        if vf in text or plain in text:
            return True
    return False


def friendly_room_name(code_or_name: str, fallback_category: str) -> str:
    if not code_or_name:
        return fallback_category
    upper = code_or_name.strip().upper()
    if upper in ROOM_CODE_MAP:
        return f"{ROOM_CODE_MAP[upper]} ({upper})"
    if len(code_or_name) <= 3 and code_or_name.isupper():
        return f"{fallback_category} ({code_or_name})"
    return code_or_name


def _is_generic_room_code(name: str) -> bool:
    """Check if a name is just a short room code like 'XA' rather than a descriptive room/view title."""
    if not name:
        return True
    s = name.strip()
    return len(s) <= 4 and s.isupper() and " " not in s


def _extract_room_label(room: dict, resort_code: str, status_key: str, points: int, room_category: str, dom_lookup: dict, api_lookup: dict) -> str:
    """Resolve the most descriptive room + view title from API fields, metadata lookup, or rendered DOM."""
    room_code = str(room.get("roomCode") or room.get("code") or room.get("roomTypeCode") or "").strip().upper()

    # Check direct descriptive fields on the room payload
    raw_name = (
        room.get("roomTypeName")
        or room.get("roomName")
        or room.get("name")
        or room.get("description")
        or room.get("roomDescription")
        or ""
    ).strip()

    view_part = (
        room.get("viewName")
        or room.get("viewType")
        or room.get("view")
        or room.get("roomCategory")
        or room.get("categoryName")
        or ""
    ).strip()

    # Prefer DOM / API metadata descriptive title if API room entry only has a short code
    if _is_generic_room_code(raw_name):
        candidates = [
            dom_lookup.get(("code", resort_code, room_code)),
            api_lookup.get((resort_code, room_code)),
            dom_lookup.get(("pts", resort_code, status_key, points)),
            dom_lookup.get(("code", "", room_code)),
            api_lookup.get(("", room_code)),
        ]
        for cand in candidates:
            if cand and not _is_generic_room_code(cand):
                raw_name = cand.strip()
                break

    if not raw_name:
        raw_name = friendly_room_name(room_code, room_category)
    elif _is_generic_room_code(raw_name):
        raw_name = friendly_room_name(raw_name, room_category)

    if view_part and view_part.lower() not in raw_name.lower():
        raw_name = f"{raw_name} - {view_part}"

    return raw_name


def _collect_room_metadata_from_json(payload, lookup: dict):
    """Recursively scan intercepted DVC JSON payloads for roomCode -> descriptive room/view name pairs."""
    if isinstance(payload, list):
        for item in payload:
            _collect_room_metadata_from_json(item, lookup)
    elif isinstance(payload, dict):
        r_code = str(payload.get("resortCode") or "").strip().upper()
        code = str(payload.get("roomCode") or payload.get("roomTypeCode") or "").strip().upper()
        name = (
            payload.get("roomTypeName")
            or payload.get("roomName")
            or payload.get("roomDescription")
            or payload.get("description")
            or payload.get("name")
            or ""
        )
        view = (
            payload.get("viewName")
            or payload.get("viewType")
            or payload.get("viewDescription")
            or ""
        )
        if code and isinstance(name, str) and name.strip() and not _is_generic_room_code(name):
            full_name = name.strip()
            if isinstance(view, str) and view.strip() and view.strip().lower() not in full_name.lower():
                full_name = f"{full_name} - {view.strip()}"
            if r_code:
                lookup[(r_code, code)] = full_name
            lookup.setdefault(("", code), full_name)
        for val in payload.values():
            if isinstance(val, (dict, list)):
                _collect_room_metadata_from_json(val, lookup)


def resolve_resort_code(query: str) -> str:
    """Normalize user input or Disney API alias (e.g., BWALK) to official 3-letter resort code."""
    canonical = canonical_resort_code(query)
    if canonical in RESORT_MAP:
        return canonical
    for code, name in RESORT_MAP.items():
        if query.lower() in name.lower():
            return code
    return canonical

def check_dvc_availability(
    resorts: list[str],
    check_in: str,
    check_out: str,
    room_type: str = "studio",
    adults: int = 2,
    children: int = 0,
    headed: bool = False,
    views: list = None
):
    """
    Search DVC availability via Playwright session.
    Returns dict with search parameters and availability list.
    """
    if not AUTH_STATE_FILE.exists():
        raise FileNotFoundError("auth_state.json not found. Run python dvc.py login first.")

    resort_codes = [resolve_resort_code(r) for r in resorts]
    room_category = ROOM_TYPES.get(room_type.lower(), "Deluxe Studio")
    normalized_views = normalize_views(views)

    try:
        ci_date = datetime.strptime(check_in, "%Y-%m-%d").date()
        co_date = datetime.strptime(check_out, "%Y-%m-%d").date()
    except ValueError:
        ci_date = datetime.strptime(check_in, "%m/%d/%Y").date()
        co_date = datetime.strptime(check_out, "%m/%d/%Y").date()

    if co_date <= ci_date:
        raise ValueError("Check-out date must be after check-in date.")

    # Pre-flight check: validate against DVC booking windows
    today_et = datetime.now(ET).date()
    if ci_date < today_et:
        raise ValueError(f"Check-in date {ci_date.strftime('%B %d, %Y')} is in the past.")

    farthest_11m = add_months(today_et, 11)
    if ci_date > farthest_11m:
        window_opens = subtract_months(ci_date, 11)
        raise ValueError(
            f"Check-in date {ci_date.strftime('%B %d, %Y')} is outside the 11-month booking window!\n\n"
            f"  • Farthest check-in bookable today: {farthest_11m.strftime('%A, %B %d, %Y')}\n"
            f"  • For Home Resort (VWL), bookings for {ci_date.strftime('%B %d, %Y')} open on: "
            f"{window_opens.strftime('%A, %B %d, %Y')} @ 8:00 AM ET.\n\n"
            f"Tip: Run 'python dvc.py windows --date {ci_date}' to see the live countdown to opening day."
        )

    nights = (co_date - ci_date).days
    availability_results = []
    captured_payload = None
    api_room_metadata = {}

    with sync_playwright() as p:
        browser = p.chromium.launch(
            headless=not headed,
            args=["--disable-blink-features=AutomationControlled", "--no-sandbox"]
        )
        context = browser.new_context(
            storage_state=str(AUTH_STATE_FILE),
            user_agent=(
                "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
                "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/128.0.0.0 Safari/537.36"
            ),
            viewport={"width": 1280, "height": 900}
        )
        page = context.new_page()

        # Intercept calendar availability & room metadata responses
        def handle_response(response):
            nonlocal captured_payload
            try:
                ct = response.headers.get("content-type", "")
                url = response.url.lower()
                if "json" not in ct.lower():
                    return
                if "calendar-availability" in url:
                    payload = response.json()
                    if isinstance(payload, dict) and ("availability" in payload or "isFullAvail" in payload):
                        captured_payload = payload
                        _collect_room_metadata_from_json(payload, api_room_metadata)
                elif any(k in url for k in ("room", "resort", "booking", "search", "inventory", "dvc-")):
                    payload = response.json()
                    if isinstance(payload, (dict, list)):
                        _collect_room_metadata_from_json(payload, api_room_metadata)
            except Exception:
                pass

        page.on("response", handle_response)

        def _is_login_redirect() -> bool:
            cur = (page.url or "").lower()
            if any(k in cur for k in ("login.disney.com", "sign-in", "registerdisney")):
                return True
            try:
                loc = page.locator("#lookupValue, #InputIdentityFlowValue")
                if loc.count() > 0 and loc.first.is_visible():
                    return True
            except Exception:
                pass
            return False

        # 1. Navigate to booking and wait specifically for the calendar (not the outer app-booking shell
        #    which mounts before Angular's auth guard redirects expired sessions to login.disney.com)
        page.goto(DVC_BOOKING_URL, wait_until="domcontentloaded", timeout=45000)
        try:
            page.wait_for_selector("app-datepicker-range, #lookupValue, #InputIdentityFlowValue", timeout=18000)
        except Exception:
            pass

        # Check if redirected to login
        if _is_login_redirect():
            browser.close()
            raise PermissionError(
                "Disney session expired or requires booking authorization. "
                "Please run 'python dvc.py login' to refresh your session."
            )

        # Dismiss survey modal if present
        try:
            survey_no = page.locator("button:has-text('No, thanks')")
            if survey_no.count() > 0 and survey_no.is_visible():
                survey_no.first.click()
                page.wait_for_timeout(500)
        except Exception:
            pass

        # 2. Select Dates on Calendar
        # Format: "Friday, October 16, 2026"
        ci_str = ci_date.strftime("%A, %B ") + str(ci_date.day) + ci_date.strftime(", %Y")
        co_str = co_date.strftime("%A, %B ") + str(co_date.day) + co_date.strftime(", %Y")

        # Navigate calendar months if needed
        ci_button = page.locator(f"a[aria-label*='{ci_date.strftime('%B')} {ci_date.day}, {ci_date.year}']")
        attempts = 0
        while ci_button.count() == 0 and attempts < 12:
            if _is_login_redirect():
                browser.close()
                raise PermissionError(
                    "Disney session expired during booking calendar load. "
                    "Please run 'python dvc.py login' to refresh your session."
                )
            next_month = page.locator("button[aria-label='Next Month']")
            if next_month.count() > 0 and next_month.is_visible():
                # Don't click disabled next month button
                is_disabled = (
                    next_month.get_attribute("disabled") is not None
                    or "disabled" in (next_month.get_attribute("class") or "")
                )
                if is_disabled:
                    break
                next_month.first.click()
                page.wait_for_timeout(400)
            else:
                break
            attempts += 1
            ci_button = page.locator(f"a[aria-label*='{ci_date.strftime('%B')} {ci_date.day}, {ci_date.year}']")

        if ci_button.count() > 0:
            ci_button.first.click()
            page.wait_for_timeout(500)
        else:
            was_login = _is_login_redirect()
            has_calendar = page.locator("app-datepicker-range").count() > 0
            browser.close()
            if was_login or not has_calendar:
                raise PermissionError(
                    "Disney booking calendar did not load (session expired or redirected to sign-in)."
                )
            raise ValueError(f"Could not locate check-in date ({ci_date.strftime('%B %d, %Y')}) on the booking calendar.")
        
        co_button = page.locator(f"a[aria-label*='{co_date.strftime('%B')} {co_date.day}, {co_date.year}']")
        attempts = 0
        while co_button.count() == 0 and attempts < 12:
            next_month = page.locator("button[aria-label='Next Month']")
            if next_month.count() > 0 and next_month.is_visible():
                is_disabled = (
                    next_month.get_attribute("disabled") is not None
                    or "disabled" in (next_month.get_attribute("class") or "")
                )
                if is_disabled:
                    break
                next_month.first.click()
                page.wait_for_timeout(400)
            else:
                break
            attempts += 1
            co_button = page.locator(f"a[aria-label*='{co_date.strftime('%B')} {co_date.day}, {co_date.year}']")

        if co_button.count() > 0:
            co_button.first.click()
            page.wait_for_timeout(500)
        else:
            browser.close()
            raise ValueError(f"Could not locate check-out date ({co_date.strftime('%B %d, %Y')}) on the booking calendar.")

        # 3. Select Room Type
        room_btn = page.locator("button").filter(has_text=room_category)
        if room_btn.count() > 0:
            room_btn.first.click()
            page.wait_for_timeout(500)

        # 4. Select Resorts
        # Check if Boulder Ridge (Home Resort) is pre-checked by default
        vwl_chk = page.locator("wdpr-checkbox").filter(has_text="Boulder Ridge")
        if vwl_chk.count() > 0:
            is_vwl_checked = (
                vwl_chk.first.get_attribute("checked") is not None
                or vwl_chk.first.get_attribute("aria-checked") == "true"
            )
            # If user explicitly asked for other resorts but not VWL, uncheck Boulder Ridge
            if "VWL" not in resort_codes and is_vwl_checked:
                vwl_chk.first.click()
                page.wait_for_timeout(300)

        notices = []
        for code in resort_codes:
            keywords = RESORT_KEYWORDS.get(code, [code])
            found_chk = None
            for kw in keywords:
                chk = page.locator("wdpr-checkbox").filter(has_text=kw)
                if chk.count() > 0:
                    found_chk = chk
                    break
            
            if found_chk and found_chk.count() > 0:
                is_checked = (
                    found_chk.first.get_attribute("checked") is not None
                    or found_chk.first.get_attribute("aria-checked") == "true"
                )
                if not is_checked:
                    found_chk.first.click()
                    page.wait_for_timeout(400)
            else:
                if code not in ("VWL",):
                    r_name = RESORT_MAP.get(code, code)
                    notices.append(f"{r_name} ({code}) is not selectable on this membership portal (may be resale restricted or outside 7-month window).")

        page.wait_for_timeout(1000)

        # 5. Click Check Availability
        avail_btn = page.locator("wdpr-button, button").filter(has_text="Check Availability")
        if avail_btn.count() > 0:
            is_disabled = (
                avail_btn.first.get_attribute("disabled") is not None
                or avail_btn.first.get_attribute("aria-disabled") == "true"
            )
            if is_disabled:
                # Try triggering via Angular component or click(force=True)
                try:
                    page.evaluate("""() => {
                        const el = document.querySelector('app-booking');
                        if (el && window.ng) {
                            const comp = window.ng.getComponent(el);
                            if (comp && comp.checkAvailibility) {
                                comp.checkAvailibility();
                            }
                        }
                    }""")
                except Exception:
                    pass
                try:
                    avail_btn.first.click(force=True, timeout=5000)
                except Exception:
                    pass
            else:
                avail_btn.first.click()

            # Wait for search results or search page
            try:
                page.wait_for_url("**/search**", timeout=15000)
            except Exception:
                pass
            try:
                page.wait_for_selector("app-collapsable-room-type, app-resort, .no-resort-found", timeout=12000)
            except Exception:
                page.wait_for_timeout(6000)

        # Always persist updated storage state atomically under lock to protect tokens from revoking
        save_auth_state_locked(context, AUTH_STATE_FILE)

        # Always extract rendered Angular room cards in DOM to get exact view/category titles
        dom_rooms = []
        dom_lookup = {}
        try:
            dom_rooms = page.evaluate("""() => {
                const cards = Array.from(document.querySelectorAll('app-collapsable-room-type'));
                return cards.map(el => {
                    let comp = null;
                    let parentComp = null;
                    if (window.ng) {
                        try { comp = window.ng.getComponent(el); } catch (e) {}
                        try {
                            const parentResort = el.closest('app-resort');
                            if (parentResort) parentComp = window.ng.getComponent(parentResort);
                        } catch (e) {}
                    }
                    const titleEl = el.querySelector('h3, h4, .title, .room-title, .room-type-name, [class*="room-name"]');
                    const viewEl = el.querySelector('.view, .room-view, .sub-title, [class*="view"]');
                    const pointsEl = el.querySelector('.points, [class*="points"]');
                    const hasWaitlist = el.querySelector('.waitlist-container, .waitlist-only') !== null;
                    const hasPartial = el.querySelector('.partial-container') !== null;

                    let compType = comp?.type || (hasWaitlist ? 'waitlist' : (hasPartial ? 'partial' : 'full'));
                    let roomName = (
                        comp?.roomName
                        || comp?.room?.roomTypeName
                        || comp?.room?.roomName
                        || comp?.room?.name
                        || titleEl?.innerText?.trim()
                        || ''
                    );
                    const viewText = (
                        comp?.viewName
                        || comp?.room?.viewName
                        || comp?.room?.viewType
                        || viewEl?.innerText?.trim()
                        || ''
                    );
                    if (viewText && roomName && !roomName.toLowerCase().includes(viewText.toLowerCase())) {
                        roomName = `${roomName} - ${viewText}`;
                    }
                    let roomCode = (
                        comp?.roomCode
                        || comp?.room?.roomCode
                        || comp?.room?.code
                        || comp?.roomType?.code
                        || ''
                    );
                    let points = comp?.selectedPoints || comp?.room?.points || comp?.room?.totalPoints || 0;
                    if (!points && pointsEl) {
                        const m = pointsEl.innerText.replace(/,/g, '').match(/\\d+/);
                        if (m) points = parseInt(m[0], 10);
                    }

                    let resortCode = (
                        comp?.resortCode
                        || comp?.room?.resortCode
                        || parentComp?.resortCode
                        || parentComp?.resort?.resortCode
                        || parentComp?.resort?.code
                        || ''
                    );
                    return {
                        resort_code: String(resortCode || '').toUpperCase(),
                        room_code: String(roomCode || '').toUpperCase(),
                        room_type: String(roomName || '').trim(),
                        type: String(compType || 'waitlist').toLowerCase(),
                        points_total: Number(points) || 0
                    };
                });
            }""")
            for d in dom_rooms:
                r_code = canonical_resort_code(d.get("resort_code")) or (resort_codes[0] if len(resort_codes) == 1 else "")
                rm_code = d.get("room_code") or ""
                rm_name = d.get("room_type") or ""
                rm_type_key = d.get("type") or ""
                pts = d.get("points_total") or 0
                if rm_name and not _is_generic_room_code(rm_name):
                    if rm_code:
                        if r_code:
                            dom_lookup[("code", r_code, rm_code)] = rm_name
                        dom_lookup.setdefault(("code", "", rm_code), rm_name)
                    if r_code and pts:
                        dom_lookup.setdefault(("pts", r_code, rm_type_key, pts), rm_name)
        except Exception:
            pass

        # Parse captured payload if intercepted
        if captured_payload:
            avail_list = captured_payload.get("availability", [])
            for res_item in avail_list:
                raw_resort_code = str(res_item.get("resortCode", "Unknown")).upper()
                resort_code = canonical_resort_code(raw_resort_code) or raw_resort_code
                resort_name = get_resort_name(resort_code)

                # 1. Fully available rooms (instant booking available!)
                for room in res_item.get("full", []):
                    points = room.get("points") or room.get("totalPoints") or 0
                    room_code = str(room.get("roomCode") or room.get("code") or "").strip().upper()
                    room_name = _extract_room_label(room, resort_code, "full", points, room_category, dom_lookup, api_room_metadata)
                    availability_results.append({
                        "resort_code": resort_code,
                        "resort_name": resort_name,
                        "room_code": room_code,
                        "room_type": room_name,
                        "is_available": True,
                        "is_partial": False,
                        "matches_view": matches_view_filter(room_name, normalized_views),
                        "status": "Available",
                        "points_total": points,
                        "points_per_night": round(points / nights, 1) if nights else 0,
                        "nights": nights,
                        "check_in": ci_date.strftime("%Y-%m-%d"),
                        "check_out": co_date.strftime("%Y-%m-%d")
                    })

                # 2. Partially available rooms
                for room in res_item.get("partial", []):
                    points = room.get("points") or room.get("totalPoints") or 0
                    room_code = str(room.get("roomCode") or room.get("code") or "").strip().upper()
                    room_name = _extract_room_label(room, resort_code, "partial", points, room_category, dom_lookup, api_room_metadata)
                    availability_results.append({
                        "resort_code": resort_code,
                        "resort_name": resort_name,
                        "room_code": room_code,
                        "room_type": room_name,
                        "is_available": False,
                        "is_partial": True,
                        "matches_view": matches_view_filter(room_name, normalized_views),
                        "status": "Partial Availability",
                        "points_total": points,
                        "points_per_night": round(points / nights, 1) if nights else 0,
                        "nights": nights,
                        "check_in": ci_date.strftime("%Y-%m-%d"),
                        "check_out": co_date.strftime("%Y-%m-%d")
                    })

                # 3. Waitlist rooms
                for room in res_item.get("waitlist", []):
                    points = room.get("points") or room.get("totalPoints") or 0
                    room_code = str(room.get("roomCode") or room.get("code") or "").strip().upper()
                    room_name = _extract_room_label(room, resort_code, "waitlist", points, room_category, dom_lookup, api_room_metadata)
                    availability_results.append({
                        "resort_code": resort_code,
                        "resort_name": resort_name,
                        "room_code": room_code,
                        "room_type": room_name,
                        "is_available": False,
                        "is_partial": False,
                        "matches_view": matches_view_filter(room_name, normalized_views),
                        "status": "Waitlist Only",
                        "points_total": points,
                        "points_per_night": round(points / nights, 1) if nights else 0,
                        "nights": nights,
                        "check_in": ci_date.strftime("%Y-%m-%d"),
                        "check_out": co_date.strftime("%Y-%m-%d")
                    })

                # 4. Backward compatibility with flat roomTypes list
                for room in res_item.get("roomTypes", []):
                    is_available = room.get("isFullAvailability", room.get("available", False))
                    points_total = room.get("totalPoints", room.get("points", 0))
                    room_code = str(room.get("roomCode") or room.get("code") or "").strip().upper()
                    status_key = "full" if is_available else "waitlist"
                    room_name = _extract_room_label(room, resort_code, status_key, points_total, room_category, dom_lookup, api_room_metadata)
                    availability_results.append({
                        "resort_code": resort_code,
                        "resort_name": resort_name,
                        "room_code": room_code,
                        "room_type": room_name,
                        "is_available": is_available,
                        "is_partial": False,
                        "matches_view": matches_view_filter(room_name, normalized_views),
                        "status": "Available" if is_available else "Waitlist Only",
                        "points_total": points_total,
                        "points_per_night": round(points_total / nights, 1) if nights else 0,
                        "nights": nights,
                        "check_in": ci_date.strftime("%Y-%m-%d"),
                        "check_out": co_date.strftime("%Y-%m-%d")
                    })

        # Fallback: Use rendered Angular room cards in DOM if network payload wasn't intercepted
        if not availability_results and dom_rooms:
            for d in dom_rooms:
                r_code = canonical_resort_code(d.get("resort_code")) or (resort_codes[0] if len(resort_codes) == 1 else "")
                r_name = get_resort_name(r_code)
                is_full = d.get("type") == "full"
                is_part = d.get("type") == "partial"
                status = "Available" if is_full else ("Partial Availability" if is_part else "Waitlist Only")
                pts = d.get("points_total", 0)
                rm_name = d.get("room_type") or room_category
                availability_results.append({
                    "resort_code": r_code,
                    "resort_name": r_name,
                    "room_code": d.get("room_code", ""),
                    "room_type": rm_name,
                    "is_available": is_full,
                    "is_partial": is_part,
                    "matches_view": matches_view_filter(rm_name, normalized_views),
                    "status": status,
                    "points_total": pts,
                    "points_per_night": round(pts / nights, 1) if nights else 0,
                    "nights": nights,
                    "check_in": ci_date.strftime("%Y-%m-%d"),
                    "check_out": co_date.strftime("%Y-%m-%d")
                })

        # If no results parsed from network payload or DOM, report requested resorts as Waitlist Only
        if not availability_results:
            for code in resort_codes:
                resort_name = get_resort_name(code)
                availability_results.append({
                    "resort_code": code,
                    "resort_name": resort_name,
                    "room_code": "",
                    "room_type": room_category,
                    "is_available": False,
                    "is_partial": False,
                    "matches_view": matches_view_filter(room_category, normalized_views),
                    "status": "Waitlist Only",
                    "points_total": 0,
                    "points_per_night": 0,
                    "nights": nights,
                    "check_in": ci_date.strftime("%Y-%m-%d"),
                    "check_out": co_date.strftime("%Y-%m-%d")
                })

        browser.close()

    return {
        "search": {
            "resorts": resort_codes,
            "room_type": room_category,
            "views": normalized_views,
            "view_labels": format_view_labels(normalized_views),
            "check_in": ci_date.strftime("%b %d, %Y"),
            "check_out": co_date.strftime("%b %d, %Y"),
            "nights": nights
        },
        "results": availability_results,
        "notices": notices
    }

def print_results(data: dict):
    search = data["search"]
    results = data["results"]
    view_labels = search.get("view_labels") or []
    view_line = f"\nView Filter: [bold magenta]{', '.join(view_labels)}[/bold magenta]" if view_labels else ""

    console.print(Panel.fit(
        f"[bold cyan]Disney Vacation Club - Availability Search[/bold cyan]\n"
        f"Dates: [bold white]{search['check_in']} -> {search['check_out']} ({search['nights']} nights)[/bold white]\n"
        f"Room Category: [bold yellow]{search['room_type']}[/bold yellow] | "
        f"Resorts: [bold green]{', '.join(search['resorts'])}[/bold green]{view_line}",
        border_style="cyan"
    ))

    filtered_results = [r for r in results if r.get("matches_view", True)]
    excluded_count = len(results) - len(filtered_results)

    table = Table(title="Inventory Search Results", border_style="cyan")
    table.add_column("Resort", style="bold cyan")
    table.add_column("Room Category", style="white")
    table.add_column("Status", justify="center")
    table.add_column("Points", justify="right")

    for r in filtered_results:
        if r.get("is_available"):
            status_str = "[bold green]AVAILABLE[/bold green]"
        elif "partial" in r.get("status", "").lower():
            status_str = "[cyan]Partial[/cyan]"
        else:
            status_str = "[yellow]Waitlist Only[/yellow]"
        pts_str = f"{r['points_total']} pts" if r.get("points_total") else "N/A"
        table.add_row(
            r["resort_name"],
            r["room_type"],
            status_str,
            pts_str
        )

    console.print(table)

    if excluded_count > 0:
        console.print(f"[dim]ℹ {excluded_count} room(s) hidden because they did not match the selected view filter.[/dim]")

    if data.get("notices"):
        for n in data["notices"]:
            console.print(f"[yellow]ℹ {n}[/yellow]")


def main():
    parser = argparse.ArgumentParser(description="Check DVC room availability")
    parser.add_argument("--resort", default="VWL", help="Resort code(s), comma-separated (e.g., VWL,RIV,BLT)")
    parser.add_argument("--room", default="studio", help="Room type: studio, 1-bed, 2-bed, 3-bed")
    parser.add_argument("--view", default="", help="Optional view filter(s), comma-separated (e.g., resort,preferred,theme-park,savanna)")
    parser.add_argument("--start", required=True, help="Check-in date (YYYY-MM-DD)")
    parser.add_argument("--end", required=True, help="Check-out date (YYYY-MM-DD)")
    parser.add_argument("--headed", action="store_true", help="Run browser visibly")
    parser.add_argument("--json", action="store_true", help="Output raw JSON")

    args = parser.parse_args()
    resorts = [r.strip() for r in args.resort.split(",")]
    views = availability.normalize_views(args.view) if "availability" in globals() else normalize_views(args.view)

    try:
        data = check_dvc_availability(
            resorts=resorts,
            check_in=args.start,
            check_out=args.end,
            room_type=args.room,
            headed=args.headed,
            views=views
        )
        if args.json:
            print(json.dumps(data, indent=2))
        else:
            print_results(data)
    except Exception as e:
        console.print(f"[bold red]Search Error:[/bold red] {e}")
        sys.exit(1)

if __name__ == "__main__":
    main()
