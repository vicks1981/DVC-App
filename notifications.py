#!/usr/bin/env python3
"""
notifications.py - Multi-channel Notification System for DVC Tracker

Supports:
1. Native macOS Notifications (Default, zero setup, audio chime)
2. iMessage via macOS Messages app (Direct to your iPhone / Apple Watch)
3. Discord Webhook (Mobile push to iOS/Android via Discord app)
4. Telegram Bot (Free mobile push)
"""

import os
import sys
import json
import subprocess
import urllib.request
import urllib.parse
from pathlib import Path
from dotenv import load_dotenv

# Load optional .env file from project root
ENV_FILE = Path(__file__).parent / ".env"
if ENV_FILE.exists():
    load_dotenv(ENV_FILE)

DVC_BOOKING_URL = "https://disneyvacationclub.disney.go.com/booking/"


def _reload_env():
    """Reload .env so running watchers immediately pick up saved notification changes."""
    if ENV_FILE.exists():
        load_dotenv(ENV_FILE, override=True)


def get_imessage_recipients(recipient: str = None) -> list:
    """Return list of configured iMessage phone numbers / Apple ID emails."""
    _reload_env()
    raw = recipient if recipient is not None else os.getenv("IMESSAGE_RECIPIENT", "")
    return [r.strip() for r in str(raw).split(",") if r.strip()]


def save_imessage_recipient(recipient: str) -> dict:
    """Persist IMESSAGE_RECIPIENT to local .env file (excluded from git)."""
    cleaned = ", ".join([r.strip() for r in str(recipient or "").split(",") if r.strip()])
    lines = []
    found = False

    if ENV_FILE.exists():
        with open(ENV_FILE, "r") as f:
            for line in f:
                stripped = line.strip()
                if stripped.startswith("IMESSAGE_RECIPIENT="):
                    if cleaned:
                        lines.append(f'IMESSAGE_RECIPIENT="{cleaned}"\n')
                    found = True
                else:
                    lines.append(line)

    if not found and cleaned:
        if lines and not lines[-1].endswith("\n"):
            lines[-1] += "\n"
        lines.append(f'IMESSAGE_RECIPIENT="{cleaned}"\n')

    with open(ENV_FILE, "w") as f:
        f.writelines(lines)

    if cleaned:
        os.environ["IMESSAGE_RECIPIENT"] = cleaned
    else:
        os.environ.pop("IMESSAGE_RECIPIENT", None)

    return get_notification_settings()


def get_notification_settings() -> dict:
    """Return current notification channel configuration for UI and CLI."""
    _reload_env()
    recipients = get_imessage_recipients()
    return {
        "macos_enabled": True,
        "imessage_enabled": len(recipients) > 0,
        "imessage_recipient": ", ".join(recipients),
        "discord_enabled": bool(os.getenv("DISCORD_WEBHOOK_URL")),
        "telegram_enabled": bool(os.getenv("TELEGRAM_BOT_TOKEN") and os.getenv("TELEGRAM_CHAT_ID")),
    }


def get_active_channel_summary() -> str:
    """Human-readable summary of enabled alert channels."""
    cfg = get_notification_settings()
    channels = ["macOS Native Notifications"]
    if cfg["imessage_enabled"]:
        channels.append(f"iMessage ({cfg['imessage_recipient']})")
    if cfg["discord_enabled"]:
        channels.append("Discord")
    if cfg["telegram_enabled"]:
        channels.append("Telegram")
    return " + ".join(channels)


def send_macos_notification(title: str, message: str, sound: str = "Glass"):
    """Display native macOS banner notification with sound."""
    try:
        # Sanitize quotes
        safe_title = title.replace('"', '\\"')
        safe_msg = message.replace('"', '\\"')
        cmd = f'display notification "{safe_msg}" with title "{safe_title}" sound name "{sound}"'
        subprocess.run(["osascript", "-e", cmd], check=True)
        return True
    except Exception as e:
        print(f"[Notifications] macOS alert error: {e}", file=sys.stderr)
        return False


def send_imessage(title: str, message: str, url: str = None, recipient: str = None) -> dict:
    """Send an iMessage via macOS Messages.app to one or more phone numbers / Apple IDs."""
    recipients = get_imessage_recipients(recipient)
    if not recipients:
        return {"sent": False, "error": "No iMessage recipient configured."}

    target_url = url or DVC_BOOKING_URL
    body = f"🏰 {title}\n{message}\n{target_url}"

    applescript = """
on run {targetHandle, targetMessage}
    tell application "Messages"
        set targetService to 1st account whose service type = iMessage
        set targetBuddy to participant targetHandle of targetService
        send targetMessage to targetBuddy
    end tell
end run
"""
    sent_to = []
    errors = []
    for handle in recipients:
        try:
            proc = subprocess.run(
                ["osascript", "-", handle, body],
                input=applescript,
                text=True,
                capture_output=True,
                timeout=15
            )
            if proc.returncode == 0:
                sent_to.append(handle)
            else:
                err_txt = (proc.stderr or proc.stdout or "osascript failed").strip()
                print(f"[Notifications] iMessage error ({handle}): {err_txt}", file=sys.stderr)
                errors.append(f"{handle}: {err_txt}")
        except Exception as e:
            print(f"[Notifications] iMessage error ({handle}): {e}", file=sys.stderr)
            errors.append(f"{handle}: {e}")

    return {
        "sent": len(sent_to) > 0 and len(errors) == 0,
        "sent_to": sent_to,
        "errors": errors,
    }

def send_discord_webhook(title: str, message: str, url: str = None, webhook_url: str = None):
    """Send push notification to Discord channel via webhook."""
    webhook = webhook_url or os.getenv("DISCORD_WEBHOOK_URL")
    if not webhook:
        return False

    target_url = url or DVC_BOOKING_URL
    payload = {
        "embeds": [
            {
                "title": f"🏰 {title}",
                "description": message,
                "url": target_url,
                "color": 3447003,  # Disney Royal Blue
                "fields": [
                    {
                        "name": "Action",
                        "value": f"[Click here to Book on Disney Vacation Club]({target_url})",
                        "inline": False
                    }
                ],
                "footer": {
                    "text": "DVC Availability Tracker"
                }
            }
        ]
    }

    try:
        data = json.dumps(payload).encode("utf-8")
        req = urllib.request.Request(
            webhook,
            data=data,
            headers={
                "Content-Type": "application/json",
                "User-Agent": "DVC-Availability-Tracker/1.0"
            }
        )
        with urllib.request.urlopen(req, timeout=10) as response:
            return response.status in (200, 204)
    except Exception as e:
        print(f"[Notifications] Discord webhook error: {e}", file=sys.stderr)
        return False

def send_telegram(title: str, message: str, url: str = None):
    """Send message via Telegram Bot if token and chat ID are configured."""
    bot_token = os.getenv("TELEGRAM_BOT_TOKEN")
    chat_id = os.getenv("TELEGRAM_CHAT_ID")
    if not bot_token or not chat_id:
        return False

    target_url = url or DVC_BOOKING_URL
    text = f"🏰 *{title}*\n\n{message}\n\n👉 [Book on DVC Website]({target_url})"
    api_url = f"https://api.telegram.org/bot{bot_token}/sendMessage"

    try:
        data = urllib.parse.urlencode({
            "chat_id": chat_id,
            "text": text,
            "parse_mode": "Markdown"
        }).encode("utf-8")
        req = urllib.request.Request(api_url, data=data)
        with urllib.request.urlopen(req, timeout=10) as response:
            return response.status == 200
    except Exception as e:
        print(f"[Notifications] Telegram error: {e}", file=sys.stderr)
        return False

def notify(title: str, message: str, url: str = None, sound: str = "Glass"):
    """
    Dispatch notification across all configured channels:
    - Native macOS banner (always)
    - iMessage (if IMESSAGE_RECIPIENT set)
    - Discord (if DISCORD_WEBHOOK_URL set)
    - Telegram (if TELEGRAM_BOT_TOKEN & TELEGRAM_CHAT_ID set)
    """
    _reload_env()
    results = {}
    
    # 1. Native macOS alert
    results["macos"] = send_macos_notification(title, message, sound=sound)

    # 2. iMessage (iPhone / Apple Watch via macOS Messages)
    if get_imessage_recipients():
        imsg_res = send_imessage(title, message, url)
        results["imessage"] = imsg_res["sent"]
        if imsg_res.get("errors"):
            results["imessage_errors"] = imsg_res["errors"]
    
    # 3. Discord Webhook
    if os.getenv("DISCORD_WEBHOOK_URL"):
        results["discord"] = send_discord_webhook(title, message, url)
        
    # 4. Telegram Bot
    if os.getenv("TELEGRAM_BOT_TOKEN") and os.getenv("TELEGRAM_CHAT_ID"):
        results["telegram"] = send_telegram(title, message, url)
        
    return results

if __name__ == "__main__":
    print("Testing DVC notification dispatcher...")
    res = notify(
        title="DVC Room Available!",
        message="Boulder Ridge Villas - Deluxe Studio is OPEN for Oct 12, 2027 to Oct 17, 2027 (82 pts total)."
    )
    print("Dispatch result:", res)
