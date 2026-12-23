#!/usr/bin/env python3
"""
app.py - Disney Vacation Club Local Web Dashboard

Starts a local web server to display your DVC points, trips, and booking windows in your browser.
"""

import sys
import webbrowser
import threading
from pathlib import Path
from flask import Flask, render_template, jsonify, request
from rich.console import Console
from rich.panel import Panel

import auto_login
import dvc_service
import notifications

console = Console()
app = Flask(__name__, template_folder="templates")

@app.route("/")
def index():
    return render_template("index.html")

@app.route("/api/data")
def get_data():
    data = dvc_service.load_cached_data()
    if not data:
        try:
            data = dvc_service.fetch_live_data()
        except Exception as e:
            return jsonify({"error": str(e), "session_expired": True}), 500
    data["today_windows"] = dvc_service.calculate_windows()
    data["watchers"] = dvc_service.get_active_watchers()
    data["notification_settings"] = notifications.get_notification_settings()
    data["autologin_settings"] = auto_login.get_credentials_status()
    return jsonify(data)

@app.route("/api/refresh", methods=["POST"])
def refresh_data():
    try:
        data = dvc_service.fetch_live_data()
        data["today_windows"] = dvc_service.calculate_windows()
        data["watchers"] = dvc_service.get_active_watchers()
        data["notification_settings"] = notifications.get_notification_settings()
        data["autologin_settings"] = auto_login.get_credentials_status()
        return jsonify(data)
    except PermissionError as e:
        return jsonify({"error": str(e), "session_expired": True}), 401
    except Exception as e:
        return jsonify({"error": str(e)}), 500

@app.route("/api/login", methods=["POST"])
def login_disney():
    try:
        data = dvc_service.interactive_login_and_sync()
        data["today_windows"] = dvc_service.calculate_windows()
        data["woken_watchers"] = dvc_service.wake_errored_watchers()
        data["watchers"] = dvc_service.get_active_watchers()
        data["notification_settings"] = notifications.get_notification_settings()
        data["autologin_settings"] = auto_login.get_credentials_status()
        return jsonify(data)
    except Exception as e:
        return jsonify({"error": str(e)}), 400

@app.route("/api/autologin/settings", methods=["GET"])
def get_autologin_settings():
    return jsonify(auto_login.get_credentials_status())

@app.route("/api/autologin/settings", methods=["POST"])
def save_autologin_settings():
    payload = request.get_json(silent=True) or {}
    try:
        status = auto_login.save_credentials(
            dvc_email=payload.get("dvc_email"),
            dvc_password=payload.get("dvc_password"),
            gmail_email=payload.get("gmail_email"),
            gmail_app_password=payload.get("gmail_app_password"),
        )
        return jsonify(status)
    except Exception as e:
        return jsonify({"error": str(e)}), 400

@app.route("/api/autologin/settings", methods=["DELETE"])
def clear_autologin_settings():
    try:
        status = auto_login.clear_credentials()
        return jsonify(status)
    except Exception as e:
        return jsonify({"error": str(e)}), 400

@app.route("/api/autologin/test-imap", methods=["POST"])
def test_autologin_imap():
    payload = request.get_json(silent=True) or {}
    res = auto_login.test_gmail_imap(
        gmail_email=payload.get("gmail_email"),
        gmail_app_password=payload.get("gmail_app_password"),
    )
    if not res.get("ok"):
        return jsonify({"error": res.get("error", "Gmail IMAP test failed.")}), 400
    return jsonify(res)

@app.route("/api/autologin/test", methods=["POST"])
def test_autologin():
    payload = request.get_json(silent=True) or {}
    # Auto-save any credentials currently entered in the form before testing
    if any(payload.get(k) for k in ("dvc_email", "dvc_password", "gmail_email", "gmail_app_password")):
        try:
            auto_login.save_credentials(
                dvc_email=payload.get("dvc_email") or None,
                dvc_password=payload.get("dvc_password") or None,
                gmail_email=payload.get("gmail_email") or None,
                gmail_app_password=payload.get("gmail_app_password") or None,
            )
        except Exception as e:
            return jsonify({"error": str(e)}), 400
    try:
        res = auto_login.perform_auto_login(headed=False, force=True)
        woken = dvc_service.wake_errored_watchers()
        return jsonify({
            "status": "ok",
            "result": res,
            "woken_watchers": woken,
            "autologin_settings": auto_login.get_credentials_status(),
        })
    except Exception as e:
        return jsonify({
            "error": str(e),
            "autologin_settings": auto_login.get_credentials_status(),
        }), 400

@app.route("/api/notifications/settings", methods=["GET"])
def get_notification_settings():
    return jsonify(notifications.get_notification_settings())

@app.route("/api/notifications/settings", methods=["POST"])
def update_notification_settings():
    payload = request.get_json(silent=True) or {}
    try:
        recipient = payload.get("imessage_recipient", "")
        settings = notifications.save_imessage_recipient(recipient)
        return jsonify(settings)
    except Exception as e:
        return jsonify({"error": str(e)}), 400

@app.route("/api/notifications/test", methods=["POST"])
def test_notification():
    payload = request.get_json(silent=True) or {}
    recipient = payload.get("imessage_recipient")
    if recipient is not None:
        notifications.save_imessage_recipient(recipient)

    settings = notifications.get_notification_settings()
    if not settings.get("imessage_enabled"):
        return jsonify({"error": "Please enter your iPhone number or Apple ID email first."}), 400

    res = notifications.notify(
        title="DVC Tracker Test Alert",
        message="iMessage alerts are active! You will receive a text here the moment a watched DVC room opens up."
    )
    if not res.get("imessage"):
        err_list = res.get("imessage_errors") or ["Could not send iMessage via Messages.app."]
        return jsonify({"error": "; ".join(err_list), "results": res}), 500

    return jsonify({"status": "sent", "settings": settings, "results": res})

@app.route("/api/watchers", methods=["GET"])
def list_watchers():
    return jsonify({"watchers": dvc_service.get_active_watchers()})

@app.route("/api/watchers", methods=["POST"])
def create_watcher():
    payload = request.get_json(silent=True) or {}
    try:
        result = dvc_service.start_watcher(
            resorts=payload.get("resorts", "VWL"),
            room_type=payload.get("room_type", "studio"),
            check_in=payload.get("check_in", ""),
            check_out=payload.get("check_out", ""),
            interval=int(payload.get("interval", 15)),
            views=payload.get("views", ""),
            alert_partial=bool(payload.get("alert_partial", False))
        )
        return jsonify(result)
    except Exception as e:
        return jsonify({"error": str(e)}), 400

@app.route("/api/watchers/<watcher_id>/check", methods=["POST"])
def check_watcher_now(watcher_id):
    woken = dvc_service.wake_watcher(watcher_id)
    if not woken:
        return jsonify({"error": "Watcher is not running or could not be signaled."}), 404
    return jsonify({"status": "triggered", "id": watcher_id})

@app.route("/api/watchers/<watcher_id>", methods=["DELETE"])
def delete_watcher(watcher_id):
    try:
        dvc_service.stop_watcher(watcher_id)
        return jsonify({"status": "stopped", "id": watcher_id})
    except Exception as e:
        return jsonify({"error": str(e)}), 400

@app.route("/api/windows")
def get_windows():
    date_param = request.args.get("date")
    try:
        result = dvc_service.calculate_windows(date_param)
        return jsonify(result)
    except Exception as e:
        return jsonify({"error": str(e)}), 400

def open_browser(port):
    webbrowser.open(f"http://localhost:{port}")

def main():
    port = 5050
    url = f"http://localhost:{port}"

    console.print(Panel.fit(
        f"[bold cyan]Disney Vacation Club - Local Web Dashboard[/bold cyan]\n"
        f"Server running at: [bold green]{url}[/bold green]\n"
        f"Press [bold yellow]Ctrl+C[/bold yellow] in this terminal to stop the server.",
        border_style="cyan"
    ))

    # Auto-open browser after 1 second
    threading.Timer(1.2, open_browser, args=[port]).start()

    # Run Flask server
    app.run(host="127.0.0.1", port=port, debug=False)

if __name__ == "__main__":
    main()
