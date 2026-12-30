#!/usr/bin/env python3
"""Keep an app on the iPhone fresh: install each new GitHub release, and re-sign before the 7-day free certificate runs out.

Run from cron every 10 minutes (setup.sh adds the line), and by trigger.py when you tap Install Now in the app.
It does nothing unless:
  - the repo has a newer release than the one installed, or
  - the last install is older than REFRESH_DAYS.
When the iPhone isn't on the Wi-Fi (or is locked) it just tries again next time, and only messages you about it once a day
(or when the app is about to expire).

Config: ~/.pi-sideload/config.json   State: ~/.pi-sideload/state.json   Log: ~/.pi-sideload/auto.log

More apps: ~/.pi-sideload/apps.json, {"motoplay": {"app_name": "MotoPlay", "repo": "owner/repo", "asset": "MotoPlay.ipa",
"prerelease": true}}. Each has its own state-<id>.json and takes everything else from config.json. The first install is
asked for (`auto.py --now --app motoplay`, which the Frame website does); after that the cron run keeps it fresh like the
main app. Take it out of apps.json to stop.
"""
import fcntl
import json
import os
import re
import subprocess
import sys
import time
import urllib.parse
import urllib.request

VERSION = 2  # 2: more apps (apps.json, --app). The Frame server updates this file when it needs a newer one.

DIR = os.path.expanduser(os.environ.get("PI_SIDELOAD_DIR", "~/.pi-sideload"))
CONFIG = os.path.join(DIR, "config.json")
STATE = os.path.join(DIR, "state.json")
APPS = os.path.join(DIR, "apps.json")
RUNNING = os.path.join(DIR, "running.json")   # which app a run is busy with
BIN = os.path.join(DIR, "bin", "pi-sideload")

DEFAULTS = {
    "repo": "PoRiFiRo123/paisa-pulse",   # GitHub repo with the releases
    "asset": "PaisaPulse.ipa",           # file name in each release
    "app_name": "Paisa Pulse",
    "iphone_host": "",                   # the iPhone's IP; empty = find it on the network (avahi)
    "iphone_rp_port": 0,                 # its _remotepairing._tcp port; 0 = find it (it can change)
    "refresh_days": 5,                   # re-sign when the last install is this old (free certs last 7 days)
    "extensions": "register",            # register: widget + share extension get their own App IDs
    "telegram_bot_token": "", "telegram_chat_id": "", "discord_webhook": "",
}

DAY = 86400


def log(msg):
    # Quiet checks every 10 minutes would fill the log: they're skipped unless something happens.
    if msg.startswith("nothing to do") and "--now" not in sys.argv and "--verbose" not in sys.argv:
        return
    print(time.strftime("%Y-%m-%d %H:%M:%S"), msg, flush=True)


def trim_log(path, keep=3000):
    """Keep the last `keep` lines of auto.log."""
    try:
        with open(path) as f:
            lines = f.readlines()
        if len(lines) > keep * 1.2:
            with open(path, "w") as f:
                f.writelines(lines[-keep:])
    except OSError:
        pass


def load(path, default):
    try:
        with open(path) as f:
            return {**default, **json.load(f)}
    except (OSError, ValueError):
        return dict(default)


def save(path, data):
    tmp = path + ".tmp"
    with open(tmp, "w") as f:
        json.dump(data, f, indent=2)
    os.replace(tmp, path)


def notify(cfg, text):
    sent = []
    if cfg.get("telegram_bot_token") and cfg.get("telegram_chat_id"):
        try:
            body = urllib.parse.urlencode({"chat_id": cfg["telegram_chat_id"], "text": text}).encode()
            urllib.request.urlopen(f"https://api.telegram.org/bot{cfg['telegram_bot_token']}/sendMessage", body, timeout=20)
            sent.append("telegram")
        except Exception as e:  # noqa: BLE001 - a failed message mustn't stop the install
            log(f"telegram failed: {e}")
    if cfg.get("discord_webhook"):
        try:
            req = urllib.request.Request(cfg["discord_webhook"].strip(), json.dumps({"content": text}).encode(),
                                         {"Content-Type": "application/json", "User-Agent": "pi-sideload"})
            urllib.request.urlopen(req, timeout=20)
            sent.append("discord")
        except Exception as e:  # noqa: BLE001
            log(f"discord failed: {e}")
    log(f"message ({', '.join(sent) or 'not sent'}): {text}")


def latest_release(cfg):
    # "prerelease": test versions count too, so look through the list for the highest build with the file.
    path = "releases?per_page=30" if cfg.get("prerelease") else "releases/latest"
    req = urllib.request.Request(f"https://api.github.com/repos/{cfg['repo']}/{path}",
                                 headers={"Accept": "application/vnd.github+json", "User-Agent": "pi-sideload"})
    with urllib.request.urlopen(req, timeout=30) as r:
        rel = json.load(r)
    if isinstance(rel, list):
        usable = [x for x in rel if not x.get("draft") and any(a["name"] == cfg["asset"] for a in x.get("assets", []))]
        if not usable:
            raise RuntimeError(f"no release has {cfg['asset']}")
        rel = max(usable, key=lambda x: int((re.search(r"(\d+)", x.get("tag_name", "")) or [0, 0])[1]))
    asset = next((a for a in rel.get("assets", []) if a["name"] == cfg["asset"]), None)
    if not asset:
        raise RuntimeError(f"release {rel.get('tag_name')} has no {cfg['asset']}")
    m = re.search(r"(\d+)", rel.get("tag_name", ""))
    return {"tag": rel["tag_name"], "number": int(m.group(1)) if m else 0, "url": asset["browser_download_url"]}


def summarize(stderr):
    """isideload errors are a tree of "● message" lines with source paths under them: keep the messages."""
    msgs = [l.strip(" │├╰●").strip() for l in stderr.splitlines() if "●" in l or l.startswith("error:")]
    msgs = [m.removeprefix("error:").strip().rstrip(":") for m in msgs]
    return ": ".join(m for m in msgs if m) or "unknown error"


def browse(service):
    """[(ip, port)] for an mDNS service (avahi-utils), IPv4 only."""
    try:
        out = subprocess.run(["avahi-browse", "-rpt", service], capture_output=True, text=True, timeout=20).stdout
    except (OSError, subprocess.TimeoutExpired):
        return []
    found = []
    for line in out.splitlines():
        parts = line.split(";")
        if parts[0] == "=" and len(parts) > 8 and parts[2] == "IPv4":
            found.append((parts[7], int(parts[8])))
    return found


def find_iphone(cfg):
    """(ip, remote-pairing port) or (None, None). iOS 17+ copies apps over Wi-Fi only through the remote-pairing tunnel."""
    rp = browse("_remotepairing._tcp")
    host = cfg.get("iphone_host") or next((ip for ip, _ in browse("_apple-mobdev2._tcp")), None) or (rp[0][0] if rp else None)
    port = cfg.get("iphone_rp_port") or next((p for ip, p in rp if ip == host), None)
    return host, port


def run(cfg, state, force=False, keeps_trying=True):
    now = time.time()
    rel = latest_release(cfg)
    last_install = state.get("last_install", 0)
    newer = rel["number"] > state.get("build", 0)
    due = now - last_install > cfg["refresh_days"] * DAY
    if not (force or newer or due):
        log(f"nothing to do (installed {state.get('tag', '?')}, {int((now - last_install) / 3600)} h ago)")
        return
    reason = "new build" if newer else "re-signing before it expires" if due else "asked to"
    expires_in = last_install + 7 * DAY - now if last_install else None

    def failed(msg):
        state["last_error"] = msg
        # A tap on Install Now always gets an answer; scheduled runs message at most once a day.
        quiet = now - state.get("last_failure_message", 0) < DAY and "--from-app" not in sys.argv
        urgent = expires_in is not None and expires_in < DAY
        if not quiet or urgent:
            hint = f" It expires in {max(0, int(expires_in / 3600))} h." if expires_in is not None else ""
            notify(cfg, f"⚠️ {cfg['app_name']}: couldn't install {rel['tag']} ({msg}).{hint}{' Will keep trying.' if keeps_trying else ''}")
            state["last_failure_message"] = now
        log(f"failed: {msg}")

    host, rp_port = find_iphone(cfg)
    if not host:
        return failed("iPhone not found on the Wi-Fi")
    if not rp_port:
        return failed("found the iPhone but not its pairing port (_remotepairing._tcp); is it unlocked with Developer Mode on?")
    log(f"iPhone at {host}, pairing port {rp_port}")
    ipa = os.path.join(DIR, cfg["asset"])
    log(f"{reason}: downloading {rel['tag']}")
    urllib.request.urlretrieve(rel["url"], ipa)
    env = {**os.environ, **({"PI_SIDELOAD_DEBUG": "1"} if "--debug" in sys.argv else {})}
    p = subprocess.run([BIN, "install", ipa, "--host", host, "--rp-port", str(rp_port), "--dir", DIR, "--extensions", cfg["extensions"]],
                       capture_output=True, text=True, stdin=subprocess.DEVNULL, timeout=900, env=env)
    log(p.stdout.strip() + ("\n" + p.stderr.strip() if p.stderr.strip() else ""))
    if p.returncode != 0:
        return failed(summarize(p.stderr)[:300])
    state.update(build=rel["number"], tag=rel["tag"], last_install=now, last_error=None, last_failure_message=0)
    what = f"{rel['tag']} installed" if newer else f"re-signed ({rel['tag']})"
    notify(cfg, f"✅ {cfg['app_name']} {what}. Good until {time.strftime('%a %d %b', time.localtime(now + 7 * DAY))}.")


def extra_apps(cfg):
    """{id: config} for apps.json. An app's own keys win over the shared ones."""
    apps = load(APPS, {})
    return {i: {**cfg, "prerelease": False, **a} for i, a in apps.items()
            if re.fullmatch(r"[a-z0-9-]{1,40}", i) and isinstance(a, dict) and a.get("repo") and a.get("asset") and a.get("app_name")}


def one(cfg, app, path, force):
    """Run one app and save its state, whatever happens: a problem with one app mustn't stop the next."""
    state = load(path, {})
    save(RUNNING, {"app": app})
    try:
        run(cfg, state, force=force, keeps_trying=not app or bool(state.get("last_install")))
    except Exception as e:  # noqa: BLE001 - log and try again next time
        log(f"error: {cfg['app_name']}: {e}")
        state["last_error"] = str(e)
    finally:
        try:
            os.remove(RUNNING)
        except OSError:
            pass
    save(path, state)


def main():
    os.makedirs(DIR, exist_ok=True)
    force = "--now" in sys.argv
    only = sys.argv[sys.argv.index("--app") + 1] if "--app" in sys.argv[:-1] else None
    with open(os.path.join(DIR, ".lock"), "w") as lock:
        # Someone tapped Install for one app: wait for a run that's busy with another (at most 15 minutes).
        give_up = time.time() + (900 if only and force else 0)
        while True:
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except OSError:
                if time.time() >= give_up:
                    log("another run is in progress")
                    return
                time.sleep(2)
        trim_log(os.path.join(DIR, "auto.log"))
        cfg = load(CONFIG, DEFAULTS)
        apps = extra_apps(cfg)
        if only:
            if only not in apps:
                log(f"error: {only} isn't in apps.json")
                return
            return one(apps[only], only, os.path.join(DIR, f"state-{only}.json"), force)
        one(cfg, "", STATE, force)
        if force:
            return
        for app, c in apps.items():
            path = os.path.join(DIR, f"state-{app}.json")
            # Never installed: only a tap starts it (the phone may have no free app slot).
            if load(path, {}).get("last_install"):
                one(c, app, path, False)


if __name__ == "__main__":
    main()
