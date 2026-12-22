#!/usr/bin/env python3
"""
dvc_constants.py - Shared DVC Resort/Room Mappings & Safe Session Persistence

Centralizes resort codes (including Disney API alternate codes like BWALK),
room code mappings, and file-locked atomic writes for auth_state.json.
"""

import fcntl
from pathlib import Path

DIR = Path(__file__).parent
AUTH_STATE_FILE = DIR / "auth_state.json"
AUTH_LOCK_FILE = DIR / ".auth_state.lock"

RESORT_NAMES = {
    "VWL": "Boulder Ridge Villas at Disney's Wilderness Lodge",
    "CCV": "Copper Creek Villas & Cabins at Disney's Wilderness Lodge",
    "BLT": "Bay Lake Tower at Disney's Contemporary Resort",
    "AKV": "Disney's Animal Kingdom Villas",
    "BCV": "Disney's Beach Club Villas",
    "BWV": "Disney's BoardWalk Villas",
    "OKW": "Disney's Old Key West Resort",
    "SSR": "Disney's Saratoga Springs Resort & Spa",
    "PVB": "Disney's Polynesian Villas & Bungalows",
    "RIV": "Disney's Riviera Resort",
    "VGF": "The Villas at Disney's Grand Floridian Resort & Spa",
    "VGC": "The Villas at Disney's Grand Californian Hotel & Spa",
    "VDH": "The Villas at Disneyland Hotel",
    "HHI": "Disney's Hilton Head Island Resort",
    "VB": "Disney's Vero Beach Resort",
    "AUL": "Aulani, Disney Vacation Club Villas",
    "CFW": "The Cabins at Disney's Fort Wilderness Resort",
}

# Alternate internal resort codes sometimes returned by Disney's availability API
RESORT_CODE_ALIASES = {
    "BWALK": "BWV",
    "BRV": "VWL",
    "WLV": "VWL",
    "POLY": "PVB",
    "POLYV": "PVB",
    "POLY2": "PVB",
    "BEACH": "BCV",
    "KIDANI": "AKV",
    "JAMBO": "AKV",
    "AKV2": "AKV",
    "AKL": "AKV",
    "AKV-J": "AKV",
    "AKV-K": "AKV",
    "GFV": "VGF",
    "VGF2": "VGF",
    "AULANI": "AUL",
    "VBR": "VB",
    "HHIR": "HHI",
    "DLH": "VDH",
    "GCV": "VGC",
    "FW": "CFW",
}

ROOM_CODE_MAP = {
    "XA": "Deluxe Studio",
    "ST": "Deluxe Studio",
    "DS": "Deluxe Studio",
    "1B": "1-Bedroom Villa",
    "2B": "2-Bedroom Villa",
    "3B": "3-Bedroom Grand Villa",
    "GV": "3-Bedroom Grand Villa",
    "TOW": "Tower Studio",
    "CAB": "Cabin",
}

MONTH_NAMES = {
    1: "January", 2: "February", 3: "March", 4: "April",
    5: "May", 6: "June", 7: "July", 8: "August",
    9: "September", 10: "October", 11: "November", 12: "December",
}


def canonical_resort_code(code: str) -> str:
    """Normalize a resort code or Disney API alias (e.g., BWALK -> BWV)."""
    if not code:
        return ""
    upper = str(code).strip().upper()
    if upper in RESORT_NAMES:
        return upper
    if upper in RESORT_CODE_ALIASES:
        return RESORT_CODE_ALIASES[upper]
    return upper


def get_resort_name(code: str, fallback: str = None) -> str:
    """Resolve resort display name for any canonical code or Disney API alias."""
    canonical = canonical_resort_code(code)
    if canonical in RESORT_NAMES:
        return RESORT_NAMES[canonical]
    return fallback if fallback is not None else (canonical or "Unknown Resort")


def save_auth_state_locked(context, auth_file: Path = AUTH_STATE_FILE) -> bool:
    """Atomically persist Playwright storage_state to auth_state.json under an exclusive file lock."""
    tmp_file = auth_file.with_suffix(".tmp")
    try:
        with open(AUTH_LOCK_FILE, "w") as lock_file:
            fcntl.flock(lock_file, fcntl.LOCK_EX)
            try:
                context.storage_state(path=str(tmp_file))
                tmp_file.replace(auth_file)
            finally:
                if tmp_file.exists():
                    try:
                        tmp_file.unlink()
                    except Exception:
                        pass
                fcntl.flock(lock_file, fcntl.LOCK_UN)
        return True
    except Exception:
        return False
