# Disney Vacation Club (DVC) CLI & Automation Suite

[![CI Quality Gates](https://github.com/vicks1981/DVC-App/actions/workflows/ci.yml/badge.svg)](https://github.com/vicks1981/DVC-App/actions/workflows/ci.yml)
[![Python 3.12](https://img.shields.io/badge/Python-3.11%2B-3776AB?style=flat-square&logo=python&logoColor=white)](requirements.txt)
[![Playwright](https://img.shields.io/badge/Playwright-Headless-2EAD33?style=flat-square&logo=playwright&logoColor=white)](requirements.txt)
[![License: MIT](https://img.shields.io/badge/License-MIT-blue.svg?style=flat-square)](LICENSE)

A local-first Python & Playwright automation toolkit, CLI, background watcher, and Flask web dashboard for tracking Disney Vacation Club points, reservations, 11/7-month booking windows, and live multi-resort room availability.

---

## Architecture & Session Flow

```mermaid
flowchart LR
    A["Interactive Login + 2FA<br/>(login.py)"] --> B["Local Session Cookies<br/>(auth_state.json, gitignored)"]
    B --> C["Headless Playwright Engine<br/>(dvc_service.py / availability.py)"]
    C --> D["Unified CLI<br/>(dvc.py + Rich UI)"]
    C --> E["Local Flask Dashboard<br/>(app.py :5050)"]
    C --> F["Interval Room Watcher<br/>(watcher.py -> macOS / iMessage / Discord / Telegram)"]
```

---

## Features

- **Points & Contract Tracking:** Captures points balances across Use Years, contracts, and resorts (banked, borrowed, available) with Member ID privacy toggle in the web UI.
- **Trip History & Normalization:** Parses upcoming and past 12-month reservations across nested API payloads and DOM fallbacks.
- **11-Month & 7-Month Booking Window Calculator (`booking_windows.py`):** Exact Eastern Time 8:00 AM window calculations with month-end/leap-year clamping and live countdowns.
- **Live Room Availability & Background Watcher (`availability.py`, `watcher.py`):** Monitors target resorts, room sizes, and specific room views (Resort View, Preferred View, Theme Park View, Savanna View, etc.) with optional partial-availability alerts, instant Check Now triggers, and native macOS, iMessage, Discord, or Telegram alerts.
- **Persistent 2FA Sessions & Automatic Keychain Re-Login (`auto_login.py`):** Optionally store Disney credentials and a Gmail App Password encrypted inside **macOS Keychain** so background watchers automatically refresh expired ~24-hour sessions and read 6-digit MyDisney email passcodes via Gmail IMAP unattended.

---

## Engineering Decisions & Tradeoffs

- **Local-First Security:** Passwords are never stored. Session tokens (`auth_state.json`) and cached account payloads (`data_cache.json`) remain strictly on your local machine and are excluded via `.gitignore`.
- **Shared Core Utilities + Unit-Tested Logic:** Date clamping (`date_utils.py`), resort/room code resolution, booking-window math, and reservation payload normalizers are decoupled from Playwright browser execution so core rules run deterministically in CI (`unittest`).
- **Multiple Output Modes:** Supports Rich terminal tables, `--json` for scripting/`jq`, `--headed` for live visual inspection, and `--debug` snapshots when diagnosing upstream DOM changes.

---

## Quick Start

```bash
git clone https://github.com/vicks1981/DVC-App.git
cd DVC-App
python3 -m venv venv
source venv/bin/activate
pip install -r requirements.txt
playwright install chromium
```

### 1. Authenticate Once (Interactive 2FA)
```bash
python dvc.py login
```
Sign in in the opened browser window, complete any 2FA/SMS prompt, and press `[Enter]` in your terminal to store local session state in `auth_state.json`.

### 2. Core CLI Commands
```bash
# Vacation points & upcoming/past trips
python dvc.py points
python dvc.py trips
python dvc.py all

# 11-month & 7-month booking windows
python dvc.py windows
python dvc.py windows --date 2027-10-15

# Search live room availability & start background alert watcher (with optional view & partial filters)
python dvc.py search --resort VWL,RIV --room studio --view resort,preferred --start 2027-10-15 --end 2027-10-20
python dvc.py watch --resort BWV --room studio --view resort --partial --start 2027-10-15 --end 2027-10-20 --interval 15

# Launch local Flask dashboard (http://localhost:5050)
python dvc.py web
```

### Optional Flags
- `--headed` — Run Playwright in a visible browser window for troubleshooting.
- `--json` — Emit raw JSON for piping into `jq` or custom automations.
- `--debug` — Save rendered HTML and screenshot artifacts locally.

---

## Running Tests

```bash
python -m unittest discover -s tests -v
```

---

## License

MIT — see [LICENSE](LICENSE).
