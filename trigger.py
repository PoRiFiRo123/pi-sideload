#!/usr/bin/env python3
"""Lets the iPhone app ask the Pi to install right now ("Install Now" in Paisa Pulse › Settings).

A tiny HTTP server on the home network (port 8787 by default). Every request needs the secret key from
~/.pi-sideload/config.json ("trigger_token"), sent as "Authorization: Bearer <key>"; setup.sh makes the key
and prints a paisapulse://pi?… link that hands it to the app.

  GET  /status   what's installed, when it was signed, the last error, whether a run is going on
  POST /install  starts `auto.py --now` (install the latest build, or re-sign) in the background

The phone was just unlocked to tap the button, which is when Wi-Fi installs work.
Runs as the systemd service pi-sideload-trigger (setup.sh installs it).
"""
import fcntl
import hmac
import json
import os
import subprocess
import sys
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

DIR = os.path.expanduser(os.environ.get("PI_SIDELOAD_DIR", "~/.pi-sideload"))
DAY = 86400


def load(name, default):
    try:
        with open(os.path.join(DIR, name)) as f:
            return json.load(f)
    except (OSError, ValueError):
        return default


def running():
    """True while auto.py holds its lock (an install or check is going on)."""
    try:
        with open(os.path.join(DIR, ".lock"), "w") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            fcntl.flock(lock, fcntl.LOCK_UN)
            return False
    except OSError:
        return True


def status():
    s = load("state.json", {})
    cfg = load("config.json", {})
    last = s.get("last_install", 0)
    return {
        "build": s.get("build", 0), "tag": s.get("tag"),
        "lastInstall": int(last) or None,
        "expires": int(last + 7 * DAY) if last else None,
        "nextResign": int(last + cfg.get("refresh_days", 5) * DAY) if last else None,
        "lastError": s.get("last_error"), "running": running(),
    }


class Handler(BaseHTTPRequestHandler):
    server_version = "pi-sideload"

    def _send(self, code, body):
        data = json.dumps(body).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def _authorized(self):
        token = load("config.json", {}).get("trigger_token", "")
        got = self.headers.get("Authorization", "").removeprefix("Bearer ").strip()
        return bool(token) and hmac.compare_digest(got.encode(), token.encode())

    def do_GET(self):
        if not self._authorized():
            return self._send(401, {"error": "wrong key"})
        if self.path.split("?")[0] == "/status":
            return self._send(200, status())
        self._send(404, {"error": "not found"})

    def do_POST(self):
        if not self._authorized():
            return self._send(401, {"error": "wrong key"})
        if self.path.split("?")[0] != "/install":
            return self._send(404, {"error": "not found"})
        if running():
            return self._send(200, {"started": False, "running": True})
        log = open(os.path.join(DIR, "auto.log"), "a")
        subprocess.Popen([sys.executable, os.path.join(DIR, "auto.py"), "--now", "--from-app"],
                         stdout=log, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL, start_new_session=True)
        self._send(202, {"started": True})

    def log_message(self, fmt, *args):
        sys.stderr.write(time.strftime("%Y-%m-%d %H:%M:%S ") + (fmt % args) + "\n")


def main():
    port = int(load("config.json", {}).get("trigger_port", 8787))
    ThreadingHTTPServer(("0.0.0.0", port), Handler).serve_forever()


if __name__ == "__main__":
    main()
