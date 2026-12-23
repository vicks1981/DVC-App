#!/usr/bin/env python3
"""
auto_login.py - Automated Disney Vacation Club Re-Login with macOS Keychain & Gmail 2FA

Stores credentials securely in macOS Keychain (never plaintext on disk) and
automatically re-authenticates Playwright sessions when Disney's ~24-hour
booking token expires — including fetching 6-digit MyDisney email passcodes
automatically via Gmail IMAP when configured.
"""

import os
import re
import sys
import time
import email
import fcntl
import getpass
import imaplib
import argparse
import platform
import subprocess
from email.utils import parsedate_to_datetime
from datetime import datetime, timezone
from pathlib import Path
from html import unescape

from playwright.sync_api import sync_playwright
from rich.console import Console
from rich.panel import Panel

from dvc_constants import AUTH_STATE_FILE, save_auth_state_locked

console = Console()

DIR = Path(__file__).parent
RELOGIN_LOCK_FILE = DIR / ".relogin.lock"
KEYCHAIN_SERVICE = "dvc-points-tracker"

ACCT_DVC_EMAIL = "dvc_email"
ACCT_DVC_PASSWORD = "dvc_password"
ACCT_GMAIL_EMAIL = "gmail_email"
ACCT_GMAIL_APP_PASSWORD = "gmail_app_password"

DVC_BOOKING_URL = "https://disneyvacationclub.disney.go.com/booking/"
DVC_SIGNIN_URL = "https://disneyvacationclub.disney.go.com/sign-in/"

# Reuse auth_state.json if another watcher just refreshed it within this many seconds
RELOGIN_FRESH_WINDOW_SECS = 120


# ---------------------------------------------------------------------------
# macOS Keychain Credential Storage (with env var fallback for non-macOS/CI)
# ---------------------------------------------------------------------------

def _is_macos() -> bool:
    return platform.system() == "Darwin"


def _keychain_get(account: str) -> str:
    """Read a secret from macOS Keychain (returns empty string if not found)."""
    if not _is_macos():
        return ""
    try:
        proc = subprocess.run(
            ["security", "find-generic-password", "-s", KEYCHAIN_SERVICE, "-a", account, "-w"],
            text=True,
            capture_output=True,
            timeout=5,
        )
        if proc.returncode == 0:
            return proc.stdout.strip()
    except Exception:
        pass
    return ""


def _keychain_set(account: str, value: str) -> bool:
    """Add or update a secret in macOS Keychain."""
    if not _is_macos():
        raise RuntimeError("macOS Keychain storage is only available on macOS.")
    cleaned = (value or "").strip()
    if not cleaned:
        return _keychain_delete(account)
    proc = subprocess.run(
        [
            "security", "add-generic-password",
            "-U",
            "-s", KEYCHAIN_SERVICE,
            "-a", account,
            "-w", cleaned,
        ],
        text=True,
        capture_output=True,
        timeout=5,
    )
    if proc.returncode != 0:
        err = (proc.stderr or proc.stdout or "security command failed").strip()
        raise RuntimeError(f"Failed to save '{account}' to macOS Keychain: {err}")
    return True


def _keychain_delete(account: str) -> bool:
    """Delete an entry from macOS Keychain if it exists."""
    if not _is_macos():
        return False
    try:
        subprocess.run(
            ["security", "delete-generic-password", "-s", KEYCHAIN_SERVICE, "-a", account],
            text=True,
            capture_output=True,
            timeout=5,
        )
    except Exception:
        pass
    return True


def _get_secret(account: str, env_var: str) -> str:
    """Fetch a credential from macOS Keychain first, then environment variables."""
    val = _keychain_get(account)
    if val:
        return val
    return os.getenv(env_var, "").strip()


def get_credentials() -> dict:
    """Return raw credentials (internal use only — never expose passwords to UI)."""
    dvc_email = _get_secret(ACCT_DVC_EMAIL, "DVC_EMAIL")
    dvc_password = _get_secret(ACCT_DVC_PASSWORD, "DVC_PASSWORD")
    gmail_email = _get_secret(ACCT_GMAIL_EMAIL, "GMAIL_EMAIL") or dvc_email
    gmail_app_password = _get_secret(ACCT_GMAIL_APP_PASSWORD, "GMAIL_APP_PASSWORD")
    return {
        "dvc_email": dvc_email,
        "dvc_password": dvc_password,
        "gmail_email": gmail_email,
        "gmail_app_password": gmail_app_password,
    }


def has_disney_credentials() -> bool:
    """Return True if both Disney email and password are saved."""
    creds = get_credentials()
    return bool(creds["dvc_email"] and creds["dvc_password"])


def get_credentials_status() -> dict:
    """Return safe, password-free status for dashboard UI & CLI."""
    creds = get_credentials()
    return {
        "storage": "macOS Keychain" if _is_macos() else "Environment Variables",
        "dvc_email": creds["dvc_email"],
        "has_dvc_password": bool(creds["dvc_password"]),
        "has_disney_creds": bool(creds["dvc_email"] and creds["dvc_password"]),
        "gmail_email": creds["gmail_email"] if creds["gmail_app_password"] else _get_secret(ACCT_GMAIL_EMAIL, "GMAIL_EMAIL"),
        "has_gmail_app_password": bool(creds["gmail_app_password"]),
        "has_gmail_imap": bool(creds["gmail_email"] and creds["gmail_app_password"]),
    }


def save_credentials(
    dvc_email: str = None,
    dvc_password: str = None,
    gmail_email: str = None,
    gmail_app_password: str = None,
) -> dict:
    """Save provided credentials to macOS Keychain. Pass None to keep an existing secret unchanged."""
    if dvc_email is not None:
        _keychain_set(ACCT_DVC_EMAIL, dvc_email)
    if dvc_password is not None and dvc_password != "":
        _keychain_set(ACCT_DVC_PASSWORD, dvc_password)
    if gmail_email is not None:
        _keychain_set(ACCT_GMAIL_EMAIL, gmail_email)
    if gmail_app_password is not None and gmail_app_password != "":
        # Strip spaces from Google's 16-char grouped format (e.g. 'abcd efgh ijkl mnop')
        compact_app_pw = re.sub(r"\s+", "", gmail_app_password)
        _keychain_set(ACCT_GMAIL_APP_PASSWORD, compact_app_pw)
    return get_credentials_status()


def clear_credentials() -> dict:
    """Remove all saved DVC auto-login credentials from macOS Keychain."""
    for acct in (ACCT_DVC_EMAIL, ACCT_DVC_PASSWORD, ACCT_GMAIL_EMAIL, ACCT_GMAIL_APP_PASSWORD):
        _keychain_delete(acct)
    return get_credentials_status()


# ---------------------------------------------------------------------------
# Gmail IMAP 6-Digit Disney 2FA Passcode Reader
# ---------------------------------------------------------------------------

def _strip_html(raw_html: str) -> str:
    """Strip style/script blocks and HTML tags to avoid matching CSS hex codes as 6-digit OTPs."""
    text = re.sub(r"<(style|script)[^>]*>.*?</\1>", " ", raw_html, flags=re.IGNORECASE | re.DOTALL)
    text = re.sub(r"<[^>]+>", " ", text)
    text = unescape(text)
    return re.sub(r"\s+", " ", text).strip()


def extract_otp_code(text: str) -> str:
    """Extract a 6-digit Disney one-time verification code from an email body or subject."""
    if not text:
        return ""
    cleaned = _strip_html(text) if "<" in text and ">" in text else text

    # 1. High-confidence contextual patterns first (e.g., "passcode is 123456", "code: 123456")
    contextual = [
        r"(?:one[-\s]?time\s+)?(?:passcode|verification\s+code|security\s+code|code)\s*(?:is|:|\-)?\s*\b(\d{6})\b",
        r"\b(\d{6})\b\s+is\s+your\s+(?:MyDisney|Disney|one[-\s]?time|verification)",
    ]
    for pat in contextual:
        m = re.search(pat, cleaned, flags=re.IGNORECASE)
        if m:
            return m.group(1)

    # 2. Fallback: standalone 6-digit number (excluding years/zip-like patterns if clearly preceded by #)
    for m in re.finditer(r"(?<![#\w])(\d{6})(?!\w)", cleaned):
        return m.group(1)

    return ""


def _extract_email_text(msg) -> str:
    """Extract readable text from an email.message.Message (prefers text/plain, falls back to HTML)."""
    plain_parts = []
    html_parts = []
    if msg.is_multipart():
        for part in msg.walk():
            ctype = (part.get_content_type() or "").lower()
            disp = str(part.get("Content-Disposition") or "").lower()
            if "attachment" in disp:
                continue
            payload = part.get_payload(decode=True)
            if not payload:
                continue
            charset = part.get_content_charset() or "utf-8"
            decoded = payload.decode(charset, errors="replace")
            if ctype == "text/plain":
                plain_parts.append(decoded)
            elif ctype == "text/html":
                html_parts.append(decoded)
    else:
        payload = msg.get_payload(decode=True)
        if payload:
            charset = msg.get_content_charset() or "utf-8"
            decoded = payload.decode(charset, errors="replace")
            if (msg.get_content_type() or "").lower() == "text/html":
                html_parts.append(decoded)
            else:
                plain_parts.append(decoded)

    if plain_parts:
        return "\n".join(plain_parts)
    if html_parts:
        return _strip_html("\n".join(html_parts))
    return ""


def test_gmail_imap(gmail_email: str = None, gmail_app_password: str = None) -> dict:
    """Verify Gmail IMAP credentials connect cleanly to imap.gmail.com."""
    creds = get_credentials()
    addr = (gmail_email or creds["gmail_email"] or "").strip()
    pw = re.sub(r"\s+", "", (gmail_app_password or creds["gmail_app_password"] or "").strip())
    if not addr or not pw:
        return {"ok": False, "error": "Gmail address and Gmail App Password are required."}

    mail = None
    try:
        mail = imaplib.IMAP4_SSL("imap.gmail.com", 993, timeout=12)
        mail.login(addr, pw)
        status, _ = mail.select("INBOX", readonly=True)
        mail.logout()
        if status == "OK":
            return {"ok": True, "email": addr}
        return {"ok": False, "error": f"Could not select INBOX (status={status})."}
    except imaplib.IMAP4.error as e:
        return {"ok": False, "error": f"Gmail IMAP login failed: {e}. Make sure IMAP is enabled and you are using a 16-character Google App Password."}
    except Exception as e:
        return {"ok": False, "error": f"Gmail IMAP connection error: {e}"}
    finally:
        if mail:
            try:
                mail.logout()
            except Exception:
                pass


def fetch_disney_2fa_code(
    gmail_email: str,
    gmail_app_password: str,
    since_ts: float,
    timeout_secs: int = 90,
    poll_interval: int = 4,
) -> str:
    """
    Poll Gmail INBOX via IMAP for a fresh 6-digit Disney / MyDisney verification code
    received after (since_ts - 30 seconds).
    """
    if not gmail_email or not gmail_app_password:
        return ""

    deadline = time.time() + timeout_secs
    cutoff_ts = since_ts - 30.0
    checked_uids = set()

    while time.time() < deadline:
        mail = None
        try:
            mail = imaplib.IMAP4_SSL("imap.gmail.com", 993, timeout=15)
            mail.login(gmail_email, gmail_app_password)
            mail.select("INBOX", readonly=True)

            # Search recent messages (last 1 day) from Disney or containing passcode/code
            today_imap = datetime.now(timezone.utc).strftime("%d-%b-%Y")
            status, data = mail.uid("search", None, f'(SINCE "{today_imap}")')
            if status == "OK" and data and data[0]:
                uids = data[0].split()
                # Inspect newest messages first (up to last 20)
                for uid in reversed(uids[-20:]):
                    if uid in checked_uids:
                        continue
                    f_status, msg_data = mail.uid("fetch", uid, "(RFC822)")
                    if f_status != "OK" or not msg_data or not isinstance(msg_data[0], tuple):
                        continue

                    raw_bytes = msg_data[0][1]
                    msg = email.message_from_bytes(raw_bytes)
                    sender = str(msg.get("From", "")).lower()
                    subject = str(msg.get("Subject", "")).lower()
                    date_hdr = msg.get("Date", "")

                    msg_ts = 0.0
                    if date_hdr:
                        try:
                            dt = parsedate_to_datetime(date_hdr)
                            if dt.tzinfo is None:
                                dt = dt.replace(tzinfo=timezone.utc)
                            msg_ts = dt.timestamp()
                        except Exception:
                            msg_ts = time.time()

                    # Ignore messages older than when login started
                    if msg_ts and msg_ts < cutoff_ts:
                        checked_uids.add(uid)
                        continue

                    is_disney = any(k in sender for k in ("disney", "mydisney", "go.com")) or any(
                        k in subject for k in ("disney", "passcode", "one-time", "verification code")
                    )
                    if not is_disney:
                        checked_uids.add(uid)
                        continue

                    body_text = _extract_email_text(msg)
                    code = extract_otp_code(f"{msg.get('Subject', '')}\n{body_text}")
                    if code:
                        try:
                            mail.logout()
                        except Exception:
                            pass
                        return code

                    checked_uids.add(uid)
            mail.logout()
        except Exception:
            if mail:
                try:
                    mail.logout()
                except Exception:
                    pass

        time.sleep(poll_interval)

    return ""


# ---------------------------------------------------------------------------
# Playwright Automated Disney OneID / MyDisney Re-Login
# ---------------------------------------------------------------------------

def _get_oneid_frame(page):
    """Locate the active Disney OneID login iframe (preferring frames with visible inputs)."""
    oneid_frames = []
    for frame in page.frames:
        url = (frame.url or "").lower()
        name = (frame.name or "").lower()
        if any(k in url for k in ("registerdisney", "oneid", "login.disney", "my.disney")) or "oneid" in name:
            oneid_frames.append(frame)

    for frame in oneid_frames:
        try:
            if frame.locator("input:visible").count() > 0:
                return frame
        except Exception:
            continue

    if oneid_frames:
        return oneid_frames[0]
    return page


def _find_visible_locator(scope, selectors: list):
    """Return the first visible locator matching any selector in selectors, or None."""
    for sel in selectors:
        try:
            loc = scope.locator(sel)
            if loc.count() > 0 and loc.first.is_visible():
                return loc.first
        except Exception:
            continue
    return None


def _click_submit(scope) -> bool:
    """Click the primary Continue / Log In / Submit button inside Disney login (never the Close X button)."""
    btn = _find_visible_locator(scope, [
        "#id-flow",
        "button[data-testid='id-flow-submit']",
        "button[data-testid$='-submit']",
        "#BtnSubmit",
        "button[data-testid='BtnSubmit']",
        "button:has-text('Continue')",
        "button:has-text('Log In')",
        "button:has-text('Sign In')",
        "button:has-text('Verify')",
        "button:has-text('Submit')",
        "button[type='submit']:not(#close):not([data-testid*='close'])",
    ])
    if btn:
        btn.click()
        return True
    return False


def _fill_otp_code(scope, code: str) -> bool:
    """Fill a 6-digit OTP code into either 6 split inputs or a single code input."""
    # Case A: 6 individual digit boxes
    try:
        single_char_inputs = scope.locator("input[maxlength='1']:visible")
        if single_char_inputs.count() >= 6:
            for idx, digit in enumerate(code[:6]):
                single_char_inputs.nth(idx).fill(digit)
            return True
    except Exception:
        pass

    # Case B: Single OTP text/tel/number input
    otp_input = _find_visible_locator(scope, [
        "#InputOtp",
        "input[autocomplete='one-time-code']",
        "input[name*='otp' i]",
        "input[name*='code' i]",
        "input[id*='otp' i]",
        "input[id*='code' i]",
        "input[placeholder*='code' i]",
        "input[type='tel']",
        "input[inputmode='numeric']",
    ])
    if otp_input:
        otp_input.fill(code)
        return True
    return False


def _is_on_otp_screen(scope) -> bool:
    """Detect whether Disney OneID is asking for an email/SMS verification passcode."""
    try:
        if scope.locator("input[maxlength='1']:visible").count() >= 4:
            return True
        if _find_visible_locator(scope, [
            "#InputOtp",
            "input[autocomplete='one-time-code']",
            "input[name*='otp' i]",
            "input[id*='otp' i]",
            "input[placeholder*='code' i]",
        ]):
            return True
        body_txt = (scope.locator("body").inner_text(timeout=1500) or "").lower()
        if any(p in body_txt for p in ("enter the 6-digit", "one-time passcode", "check your email", "verification code")):
            return True
    except Exception:
        pass
    return False


def _is_booking_authorized(page) -> bool:
    """Return True if Playwright is currently on the authorized DVC booking page."""
    cur = (page.url or "").lower()
    if "sign-in" in cur or "login.disney" in cur or "registerdisney" in cur:
        return False
    if "disneyvacationclub.disney.go.com/booking" not in cur:
        return False
    try:
        if page.locator("app-booking, app-datepicker-range").count() > 0:
            return True
    except Exception:
        pass
    return False


def perform_auto_login(headed: bool = False, force: bool = False) -> dict:
    """
    Attempt automated headless re-login to Disney Vacation Club (/booking/)
    using credentials stored in macOS Keychain (and Gmail IMAP for 2FA if needed).

    Uses an exclusive file lock so concurrent watchers don't fight over OneID.
    """
    creds = get_credentials()
    if not creds["dvc_email"] or not creds["dvc_password"]:
        raise PermissionError(
            "Auto-login credentials not configured. Open Auto-Login settings on the web dashboard "
            "or run 'python dvc.py auto-login --setup'."
        )

    with open(RELOGIN_LOCK_FILE, "w") as lock_file:
        fcntl.flock(lock_file, fcntl.LOCK_EX)
        try:
            # If another watcher just refreshed auth_state.json moments ago, reuse it!
            if not force and AUTH_STATE_FILE.exists():
                age = time.time() - AUTH_STATE_FILE.stat().st_mtime
                if age < RELOGIN_FRESH_WINDOW_SECS:
                    return {"status": "reused", "used_2fa": False, "age_secs": int(age)}

            used_2fa = False
            login_start_ts = time.time()

            with sync_playwright() as p:
                browser = p.chromium.launch(
                    headless=not headed,
                    args=["--disable-blink-features=AutomationControlled", "--no-sandbox"],
                )
                ctx_kwargs = {
                    "user_agent": (
                        "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
                        "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/128.0.0.0 Safari/537.36"
                    ),
                    "viewport": {"width": 1280, "height": 900},
                }
                if AUTH_STATE_FILE.exists():
                    ctx_kwargs["storage_state"] = str(AUTH_STATE_FILE)

                context = browser.new_context(**ctx_kwargs)
                page = context.new_page()

                try:
                    page.goto(DVC_BOOKING_URL, wait_until="domcontentloaded", timeout=45000)
                except Exception:
                    pass
                page.wait_for_timeout(3500)

                if _is_booking_authorized(page):
                    save_auth_state_locked(context, AUTH_STATE_FILE)
                    browser.close()
                    return {"status": "already_valid", "used_2fa": False}

                # Drive the OneID / MyDisney multi-step login flow (handles email -> password -> optional 2FA, or email -> 2FA directly)
                email_submitted = False
                password_submitted = False
                otp_attempts = 0

                for _step in range(20):
                    if _is_booking_authorized(page):
                        break

                    # If landed on DVC home/points without booking, jump to /booking/ to ensure booking auth!
                    cur_url = (page.url or "").lower()
                    if (
                        "disneyvacationclub.disney.go.com" in cur_url
                        and "sign-in" not in cur_url
                        and "login" not in cur_url
                        and "/booking" not in cur_url
                        and (email_submitted or password_submitted)
                    ):
                        try:
                            page.goto(DVC_BOOKING_URL, wait_until="domcontentloaded", timeout=30000)
                            page.wait_for_timeout(3000)
                        except Exception:
                            pass
                        if _is_booking_authorized(page):
                            break

                    scope = _get_oneid_frame(page)

                    # Check for explicit OneID error messages (wrong password / locked / captcha)
                    try:
                        err_loc = _find_visible_locator(scope, [
                            "#InputPassword-error",
                            "#InputIdentityFlowValue-error",
                            "[data-testid='banner-error']",
                            ".field-error",
                        ])
                        if err_loc:
                            err_txt = (err_loc.inner_text() or "").strip()
                            if err_txt and any(k in err_txt.lower() for k in ("incorrect", "wrong", "invalid", "locked", "doesn't match")):
                                browser.close()
                                raise PermissionError(f"Disney sign-in rejected credentials: {err_txt}")
                    except PermissionError:
                        raise
                    except Exception:
                        pass

                    # 1. Check for Password field
                    pw_input = _find_visible_locator(scope, [
                        "#InputPassword",
                        "input[type='password']",
                        "input[name='password']",
                    ])
                    if pw_input and not password_submitted:
                        pw_input.fill(creds["dvc_password"])
                        page.wait_for_timeout(400)
                        login_start_ts = time.time()
                        _click_submit(scope)
                        password_submitted = True
                        page.wait_for_timeout(3500)
                        continue

                    # 2. Check for 6-digit 2FA / Email OTP screen
                    if _is_on_otp_screen(scope):
                        if otp_attempts >= 2:
                            browser.close()
                            raise PermissionError("Disney rejected the 6-digit verification code after 2 attempts.")
                        if not creds["gmail_app_password"]:
                            browser.close()
                            raise PermissionError(
                                "Disney requested a 6-digit email verification code, but Gmail IMAP is not configured. "
                                "Add a Gmail App Password in Auto-Login settings (or run 'python dvc.py login')."
                            )

                        otp_attempts += 1
                        code = fetch_disney_2fa_code(
                            gmail_email=creds["gmail_email"],
                            gmail_app_password=creds["gmail_app_password"],
                            since_ts=login_start_ts,
                            timeout_secs=90,
                        )
                        if not code:
                            browser.close()
                            raise PermissionError(
                                "Timed out waiting for Disney's 6-digit email verification code in Gmail INBOX."
                            )

                        _fill_otp_code(scope, code)
                        used_2fa = True
                        page.wait_for_timeout(600)
                        _click_submit(scope)
                        page.wait_for_timeout(4500)
                        continue

                    # 3. Check for Email / Username field
                    email_input = _find_visible_locator(scope, [
                        "#lookupValue",
                        "input[name='lookupValue']",
                        "input[data-testid='lookupValue']",
                        "#InputIdentityFlowValue",
                        "input[type='email']",
                        "input[name='email']",
                        "input[placeholder*='Email' i]",
                    ])
                    if email_input and not email_submitted:
                        email_input.fill(creds["dvc_email"])
                        page.wait_for_timeout(400)
                        login_start_ts = time.time()
                        _click_submit(scope)
                        email_submitted = True
                        page.wait_for_timeout(3500)
                        continue

                    # Wait briefly for transitions/redirects
                    page.wait_for_timeout(2000)

                if not _is_booking_authorized(page):
                    # One final direct navigation to /booking/ in case redirect finished late
                    try:
                        page.goto(DVC_BOOKING_URL, wait_until="domcontentloaded", timeout=30000)
                        page.wait_for_selector("app-booking, app-datepicker-range", timeout=10000)
                    except Exception:
                        pass

                if not _is_booking_authorized(page):
                    final_url = page.url
                    browser.close()
                    raise PermissionError(
                        f"Automated Disney login did not reach the booking portal (stopped at {final_url}). "
                        "Run 'python dvc.py auto-login --test --headed' to inspect, or 'python dvc.py login'."
                    )

                save_auth_state_locked(context, AUTH_STATE_FILE)
                browser.close()

            return {"status": "ok", "used_2fa": used_2fa}
        finally:
            fcntl.flock(lock_file, fcntl.LOCK_UN)


# ---------------------------------------------------------------------------
# CLI Setup & Testing Helper
# ---------------------------------------------------------------------------

def interactive_setup():
    """Prompt for Disney + optional Gmail IMAP App Password and save to macOS Keychain."""
    console.print(Panel.fit(
        "[bold cyan]Disney Vacation Club - Auto-Login Setup (macOS Keychain)[/bold cyan]\n"
        "Credentials are encrypted inside your macOS Login Keychain.\n"
        "Nothing is saved in plaintext or tracked by git.",
        border_style="cyan",
    ))

    status = get_credentials_status()
    default_email = status["dvc_email"] or ""
    dvc_email = input(f"Disney Login Email [{default_email}]: ").strip() or default_email
    dvc_pw = getpass.getpass("Disney Password (leave blank to keep existing): ").strip()

    console.print(
        "\n[dim]Optional (recommended): Enter a 16-char Google App Password so the watcher can "
        "automatically read Disney's 6-digit email verification codes via Gmail IMAP.\n"
        "Create one at: https://myaccount.google.com/apppasswords[/dim]"
    )
    default_gmail = status["gmail_email"] or dvc_email
    gmail_email = input(f"Gmail Address for 2FA codes [{default_gmail}]: ").strip() or default_gmail
    gmail_app_pw = getpass.getpass("Gmail App Password (leave blank to skip/keep existing): ").strip()

    save_credentials(
        dvc_email=dvc_email,
        dvc_password=dvc_pw if dvc_pw else None,
        gmail_email=gmail_email,
        gmail_app_password=gmail_app_pw if gmail_app_pw else None,
    )
    console.print("\n[bold green]✓ Saved securely to macOS Keychain![/bold green]")

    if gmail_app_pw:
        console.print("[yellow]Testing Gmail IMAP connection...[/yellow]")
        imap_res = test_gmail_imap()
        if imap_res["ok"]:
            console.print(f"[bold green]✓ Gmail IMAP connected ({imap_res['email']})![/bold green]")
        else:
            console.print(f"[bold red]✗ Gmail IMAP test failed:[/bold red] {imap_res['error']}")


def main():
    parser = argparse.ArgumentParser(description="Configure and test DVC Keychain Auto-Login")
    parser.add_argument("--setup", action="store_true", help="Interactively save credentials to macOS Keychain")
    parser.add_argument("--test", action="store_true", help="Test automated Disney login now")
    parser.add_argument("--test-imap", action="store_true", help="Test Gmail IMAP connection for 2FA codes")
    parser.add_argument("--status", action="store_true", help="Show credential status (no passwords printed)")
    parser.add_argument("--clear", action="store_true", help="Delete all saved credentials from macOS Keychain")
    parser.add_argument("--headed", action="store_true", help="Run test browser visibly")

    args = parser.parse_args()

    if args.clear:
        clear_credentials()
        console.print("[yellow]Cleared all saved DVC auto-login credentials from macOS Keychain.[/yellow]")
        return

    if args.setup:
        interactive_setup()
        return

    if args.test_imap:
        res = test_gmail_imap()
        if res["ok"]:
            console.print(f"[bold green]✓ Gmail IMAP connected ({res['email']})![/bold green]")
        else:
            console.print(f"[bold red]✗ Gmail IMAP error:[/bold red] {res['error']}")
            sys.exit(1)
        return

    if args.test:
        console.print("[yellow]Running automated Disney login test...[/yellow]")
        try:
            res = perform_auto_login(headed=args.headed, force=True)
            console.print(f"[bold green]✓ Auto-login succeeded![/bold green] ({res})")
        except Exception as e:
            console.print(f"[bold red]✗ Auto-login failed:[/bold red] {e}")
            sys.exit(1)
        return

    # Default: show status
    st = get_credentials_status()
    console.print(Panel.fit(
        f"[bold cyan]DVC Auto-Login Status[/bold cyan]\n"
        f"Storage: [bold white]{st['storage']}[/bold white]\n"
        f"Disney Email: [bold green]{st['dvc_email'] or 'Not set'}[/bold green]\n"
        f"Disney Password: {'[bold green]Saved in Keychain[/bold green]' if st['has_dvc_password'] else '[yellow]Not set[/yellow]'}\n"
        f"Gmail 2FA IMAP: {'[bold green]Configured (' + st['gmail_email'] + ')[/bold green]' if st['has_gmail_imap'] else '[dim]Not configured[/dim]'}\n\n"
        f"[dim]Run 'python dvc.py auto-login --setup' to configure or '--test' to verify.[/dim]",
        border_style="cyan",
    ))


if __name__ == "__main__":
    main()
