#!/usr/bin/env python3
"""
watcher.py - Disney Vacation Club Room Availability Watcher & Alert Daemon

Monitors specified DVC resorts, room categories, and date ranges at regular intervals.
Sends instant macOS desktop notifications (and optional mobile push) the moment 
a room becomes available to book.
"""

import sys
import os
import json
import time
import random
import signal
import fcntl
import argparse
import threading
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo
from rich.console import Console
from rich.panel import Panel
from rich.table import Table

import availability
import auto_login
import notifications

console = Console()
ET = ZoneInfo("America/New_York")
DIR = Path(__file__).parent
WATCHER_STATE_FILE = DIR / "watcher_state.json"


def _update_watcher_state(watcher_id: str, entry: dict = None):
    """Safely update or remove a watcher entry in watcher_state.json."""
    lock_path = DIR / ".watcher_state.lock"
    try:
        with open(lock_path, "w") as lock_file:
            fcntl.flock(lock_file, fcntl.LOCK_EX)
            state = {}
            if WATCHER_STATE_FILE.exists():
                try:
                    with open(WATCHER_STATE_FILE, "r") as f:
                        state = json.load(f)
                        if not isinstance(state, dict):
                            state = {}
                except Exception:
                    state = {}

            if entry is None:
                state.pop(watcher_id, None)
            else:
                state[watcher_id] = entry

            tmp_file = WATCHER_STATE_FILE.with_suffix(".tmp")
            with open(tmp_file, "w") as f:
                json.dump(state, f, indent=2)
            tmp_file.replace(WATCHER_STATE_FILE)
            fcntl.flock(lock_file, fcntl.LOCK_UN)
    except Exception:
        pass


def run_watcher(
    resorts: list[str],
    room_type: str,
    check_in: str,
    check_out: str,
    interval_minutes: int = 15,
    run_once: bool = False,
    views: list = None,
    alert_partial: bool = False
):
    """
    Main watcher loop. Checks availability periodically and fires notifications.
    """
    # Track which rooms were already alerted to avoid notification spam
    previously_alerted = set()
    session_alert_sent = False
    wake_event = threading.Event()

    pid = os.getpid()
    watcher_id = f"watcher_{pid}"
    normalized_resorts = [availability.resolve_resort_code(r) for r in resorts]
    resort_names = [availability.RESORT_MAP.get(c, c) for c in normalized_resorts]
    friendly_room = availability.ROOM_TYPES.get(room_type.lower(), room_type.title())
    normalized_views = availability.normalize_views(views)
    view_labels = availability.format_view_labels(normalized_views)
    started_at = datetime.now(ET).strftime("%b %d, %Y %I:%M %p %Z")

    state_entry = {
        "id": watcher_id,
        "pid": pid,
        "resorts": normalized_resorts,
        "resort_names": resort_names,
        "room_type": friendly_room,
        "room_arg": room_type,
        "views": normalized_views,
        "view_labels": view_labels,
        "alert_partial": bool(alert_partial),
        "check_in": check_in,
        "check_out": check_out,
        "interval_minutes": interval_minutes,
        "started_at": started_at,
        "status": "checking",
        "status_text": "Starting initial DVC availability check...",
        "check_count": 0,
        "last_checked": None,
        "next_check": None,
        "latest_results": [],
        "open_rooms_count": 0,
        "partial_rooms_count": 0
    }

    def handle_stop(signum, frame):
        _update_watcher_state(watcher_id, None)
        console.print("\n[yellow]Watcher stopped.[/yellow]")
        sys.exit(0)

    def handle_wake(signum, frame):
        wake_event.set()

    signal.signal(signal.SIGTERM, handle_stop)
    signal.signal(signal.SIGINT, handle_stop)
    if hasattr(signal, "SIGUSR1"):
        signal.signal(signal.SIGUSR1, handle_wake)

    view_banner_line = (
        f"View Filter: [bold magenta]{', '.join(view_labels)}[/bold magenta]\n"
        if view_labels
        else "View Filter: [dim]Any View[/dim]\n"
    )
    partial_banner_line = (
        "Alert Mode: [bold cyan]Full + Partial Availability[/bold cyan]\n"
        if alert_partial
        else "Alert Mode: [dim]Full Stay Availability Only[/dim]\n"
    )
    banner = (
        f"[bold cyan]Disney Vacation Club - Availability Watcher[/bold cyan]\n"
        f"Watching: [bold green]{', '.join(normalized_resorts)}[/bold green]\n"
        f"Room Type: [bold yellow]{friendly_room}[/bold yellow]\n"
        f"{view_banner_line}"
        f"{partial_banner_line}"
        f"Dates: [bold white]{check_in} -> {check_out}[/bold white]\n"
        f"Check Interval: [bold cyan]Every ~{interval_minutes} minutes[/bold cyan]\n"
        f"Alert Channel: [bold magenta]{notifications.get_active_channel_summary()}[/bold magenta]"
    )
    console.print(Panel.fit(banner, border_style="cyan"))

    check_count = 0

    try:
        while True:
            wake_event.clear()
            check_count += 1
            now_str = datetime.now(ET).strftime("%I:%M:%S %p %Z")
            console.print(f"\n[cyan][#{check_count} @ {now_str}][/cyan] Checking DVC availability...")

            state_entry["check_count"] = check_count
            state_entry["status"] = "checking"
            state_entry["status_text"] = f"Checking DVC availability (Check #{check_count})..."
            _update_watcher_state(watcher_id, state_entry)

            try:
                try:
                    data = availability.check_dvc_availability(
                        resorts=normalized_resorts,
                        check_in=check_in,
                        check_out=check_out,
                        room_type=room_type,
                        headed=False,
                        views=normalized_views
                    )
                except PermissionError:
                    # Attempt automatic headless re-login if Keychain credentials are saved
                    if not auto_login.has_disney_credentials():
                        raise
                    console.print("[yellow]Disney session expired — attempting automatic Keychain re-login...[/yellow]")
                    state_entry["status"] = "checking"
                    state_entry["status_text"] = "Session expired — running automatic Disney re-login..."
                    _update_watcher_state(watcher_id, state_entry)

                    login_res = auto_login.perform_auto_login(headed=False)
                    console.print(f"[green]✓ Auto-login succeeded ({login_res.get('status')})! Retrying check...[/green]")
                    state_entry["status_text"] = "Auto-login succeeded — checking DVC availability..."
                    _update_watcher_state(watcher_id, state_entry)

                    data = availability.check_dvc_availability(
                        resorts=normalized_resorts,
                        check_in=check_in,
                        check_out=check_out,
                        room_type=room_type,
                        headed=False,
                        views=normalized_views
                    )
                session_alert_sent = False  # Reset session alert if successful

                results = data.get("results", [])
                open_rooms = [
                    r for r in results
                    if r.get("is_available") and r.get("matches_view", True)
                ]
                partial_rooms = [
                    r for r in results
                    if (r.get("is_partial") or "partial" in str(r.get("status", "")).lower())
                    and not r.get("is_available")
                    and r.get("matches_view", True)
                ]
                other_open_rooms = [
                    r for r in results
                    if r.get("is_available") and not r.get("matches_view", True)
                ]
                checked_str = datetime.now(ET).strftime("%I:%M:%S %p %Z")
                state_entry["last_checked"] = checked_str
                state_entry["latest_results"] = results
                state_entry["open_rooms_count"] = len(open_rooms)
                state_entry["partial_rooms_count"] = len(partial_rooms)

                current_alert_keys = set()

                if open_rooms:
                    console.print(f"[bold green]🎉 FOUND {len(open_rooms)} AVAILABLE ROOM(S)![/bold green]")
                    state_entry["status"] = "available"
                    state_entry["status_text"] = f"Found {len(open_rooms)} available room(s)!"
                    for r in open_rooms:
                        room_key = f"full_{r['resort_code']}_{r['room_type']}_{check_in}_{check_out}"
                        current_alert_keys.add(room_key)
                        console.print(
                            f"  👉 [bold green]{r['resort_name']}[/bold green] - "
                            f"{r['room_type']} ({r['points_total']} pts)"
                        )

                        # Only notify if not already notified during this availability window
                        if room_key not in previously_alerted:
                            title = f"DVC Room Available: {r['resort_code']}!"
                            msg = (
                                f"{r['resort_name']} ({r['room_type']}) is OPEN for "
                                f"{check_in} to {check_out} ({r['points_total']} pts)! Click to book."
                            )
                            notifications.notify(
                                title=title,
                                message=msg,
                                url="https://disneyvacationclub.disney.go.com/booking/"
                            )
                            previously_alerted.add(room_key)

                if alert_partial and partial_rooms:
                    if not open_rooms:
                        console.print(f"[bold cyan]✨ FOUND {len(partial_rooms)} PARTIALLY AVAILABLE ROOM(S)![/bold cyan]")
                        state_entry["status"] = "partial"
                        state_entry["status_text"] = f"Found {len(partial_rooms)} partially available room(s)!"
                    for r in partial_rooms:
                        room_key = f"partial_{r['resort_code']}_{r['room_type']}_{check_in}_{check_out}"
                        current_alert_keys.add(room_key)
                        console.print(
                            f"  👉 [bold cyan]{r['resort_name']}[/bold cyan] - "
                            f"{r['room_type']} (Partial, {r['points_total']} pts)"
                        )
                        if room_key not in previously_alerted:
                            title = f"DVC Partial Availability: {r['resort_code']}"
                            msg = (
                                f"{r['resort_name']} ({r['room_type']}) has PARTIAL nights open for "
                                f"{check_in} to {check_out} ({r['points_total']} pts shown). Click to check nights."
                            )
                            notifications.notify(
                                title=title,
                                message=msg,
                                url="https://disneyvacationclub.disney.go.com/booking/"
                            )
                            previously_alerted.add(room_key)

                if not open_rooms and not (alert_partial and partial_rooms):
                    if other_open_rooms:
                        console.print(
                            f"[dim]No openings matching view filter ({len(other_open_rooms)} other view(s) open but excluded).[/dim]"
                        )
                        state_entry["status_text"] = (
                            f"No matching views open ({len(other_open_rooms)} other view(s) excluded)"
                        )
                    elif partial_rooms:
                        console.print(
                            f"[dim]{len(partial_rooms)} partial opening(s) found (partial alerts disabled).[/dim]"
                        )
                        state_entry["status_text"] = f"{len(partial_rooms)} partial opening(s) (waiting for full stay)"
                    else:
                        console.print("[dim]No openings found yet (all waitlist/unavailable).[/dim]")
                        state_entry["status_text"] = "No openings found yet (Waitlist Only)"
                    state_entry["status"] = "sleeping"

                # Prune keys for rooms that are no longer available so future re-openings notify again
                previously_alerted.intersection_update(current_alert_keys)

            except PermissionError as e:
                console.print(f"[bold red]Session Error:[/bold red] {e}")
                state_entry["last_checked"] = datetime.now(ET).strftime("%I:%M:%S %p %Z")
                state_entry["status"] = "error"
                state_entry["status_text"] = "Disney session expired. Click 'Sign In to Disney' or run 'python dvc.py login'."
                if not session_alert_sent:
                    notifications.notify(
                        title="DVC Watcher Alert",
                        message="Your Disney session has expired. Please sign in on the dashboard or run 'python dvc.py login' to resume tracking."
                    )
                    session_alert_sent = True

            except Exception as e:
                console.print(f"[red]Check encountered an error: {e}[/red]")
                state_entry["last_checked"] = datetime.now(ET).strftime("%I:%M:%S %p %Z")
                state_entry["status"] = "error"
                state_entry["status_text"] = str(e)

            if run_once:
                break

            # Calculate sleep with random jitter (e.g., ±90 seconds)
            jitter = random.uniform(-90, 90)
            sleep_secs = max(180, int((interval_minutes * 60) + jitter))
            next_check = datetime.now(ET).timestamp() + sleep_secs
            next_str = datetime.fromtimestamp(next_check, ET).strftime("%I:%M:%S %p %Z")
            state_entry["next_check"] = next_str
            _update_watcher_state(watcher_id, state_entry)

            console.print(f"[dim]Sleeping for {sleep_secs // 60}m {sleep_secs % 60}s... Next check at {next_str}. Press Ctrl+C to stop.[/dim]")

            try:
                if wake_event.wait(timeout=sleep_secs):
                    console.print("[cyan]⚡ Immediate re-check triggered![/cyan]")
            except KeyboardInterrupt:
                console.print("\n[yellow]Watcher stopped by user.[/yellow]")
                break
    finally:
        _update_watcher_state(watcher_id, None)

def main():
    parser = argparse.ArgumentParser(description="Watch DVC room availability and send alerts")
    parser.add_argument("--resort", default="VWL", help="Resort code(s), comma-separated (e.g., VWL,RIV,BLT)")
    parser.add_argument("--room", default="studio", help="Room type: studio, 1-bed, 2-bed, 3-bed")
    parser.add_argument("--view", default="", help="Optional view filter(s), comma-separated (e.g., resort,preferred,theme-park,savanna)")
    parser.add_argument("--partial", action="store_true", help="Also alert when partial-stay availability opens up")
    parser.add_argument("--start", required=True, help="Check-in date (YYYY-MM-DD)")
    parser.add_argument("--end", required=True, help="Check-out date (YYYY-MM-DD)")
    parser.add_argument("--interval", type=int, default=15, help="Check interval in minutes (default: 15)")
    parser.add_argument("--once", action="store_true", help="Run once and exit without looping")

    args = parser.parse_args()
    resorts = [r.strip() for r in args.resort.split(",")]
    views = availability.normalize_views(args.view)

    run_watcher(
        resorts=resorts,
        room_type=args.room,
        check_in=args.start,
        check_out=args.end,
        interval_minutes=args.interval,
        run_once=args.once,
        views=views,
        alert_partial=args.partial
    )

if __name__ == "__main__":
    main()
