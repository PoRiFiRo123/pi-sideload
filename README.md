# pi-sideload

Keeps a sideloaded app on your iPhone up to date from a Raspberry Pi, with a free Apple ID and no cable:

- installs every new GitHub release of the app (default: [Paisa Pulse](https://github.com/PoRiFiRo123/paisa-pulse) `PaisaPulse.ipa`),
- re-signs it every 5 days, before the free 7-day certificate expires,
- installs over Wi-Fi, using a pairing file made once over USB,
- messages you on Telegram and/or Discord,
- installs on demand: **Install Now** in Paisa Pulse › Settings asks the Pi to install straight away (the phone is
  unlocked right then, which is when Wi-Fi installs work).

It takes no app slot on the phone: the signing happens on the Pi. Built on [isideload](https://github.com/nab138/isideload)
(the library [iloader](https://iloader.app) uses) and [idevice](https://github.com/jkcoxson/idevice).

## Setup

1. **On the computer the iPhone is plugged into** (unlocked, trusted, Developer Mode on):
   ```bash
   curl -fsSL https://raw.githubusercontent.com/PoRiFiRo123/pi-sideload/main/setup.sh | bash -s pair
   ssh admin@frame.local 'mkdir -p ~/.pi-sideload' && scp ~/.pi-sideload/pairing.plist ~/.pi-sideload/rppairing.plist admin@frame.local:~/.pi-sideload/
   ```
2. **On the always-on Pi** (64-bit Raspberry Pi OS):
   ```bash
   curl -fsSL https://raw.githubusercontent.com/PoRiFiRo123/pi-sideload/main/setup.sh -o setup.sh && bash setup.sh
   python3 ~/.pi-sideload/auto.py --now && tail -20 ~/.pi-sideload/auto.log
   ```
   Setup signs in to your Apple ID once (2FA), copies Telegram/Discord settings from `~/trader/notify.json` if present,
   adds a cron job that checks every 10 minutes, and starts the **Install Now** service. It prints a
   `paisapulse://pi?…` link and QR code: open it on the iPhone once to connect the app.

## Files (`~/.pi-sideload`, readable only by you)

| File | What |
|---|---|
| `config.json` | repo, asset, `iphone_host` (blank = find it with avahi), `refresh_days`, Telegram/Discord |
| `account.json` | Apple ID and password, for unattended sign-in |
| `storage/` | the Pi's Apple "device" identity (so 2FA isn't asked again) and the signing certificate |
| `pairing.plist`, `rppairing.plist` | let the Pi talk to the iPhone over Wi-Fi (lockdown, and the iOS 17+ remote-pairing tunnel that app installs need). Re-make them after resetting or restoring the phone |
| `state.json`, `auto.log` | what's installed, and what happened |
| `apps.json`, `state-<id>.json` | more apps beside the main one, and what's installed of each (below) |
| `trigger.py` | the Install Now service (systemd `pi-sideload-trigger`, port 8787, home network). Needs `trigger_token` from `config.json` as `Authorization: Bearer …`: `GET /status`, `POST /install` |

## Commands

```
pi-sideload login
pi-sideload pair
pi-sideload check --host <iphone-ip>
pi-sideload install app.ipa --host <iphone-ip> [--usb] [--extensions register|reuse]
```

## More than one app

`config.json` names the main app. More go in `apps.json`; Frame's website (Settings › Updates) adds and removes them for you:

```json
{"motoplay": {"app_name": "MotoPlay", "repo": "PoRiFiRo123/RTXButtons", "asset": "MotoPlay.ipa", "prerelease": true}}
```

`python3 ~/.pi-sideload/auto.py --now --app motoplay` installs it the first time; from then on the cron job updates and re-signs
it like the main app. A free Apple ID allows 3 sideloaded apps on the phone. `prerelease` counts test versions too.

## Notes

- The iPhone has to be on the same Wi-Fi when a run happens; otherwise it retries every 10 minutes and only tells you once a
  day (or when the app is about to expire). A DHCP reservation for the phone + `iphone_host` is the most reliable.
- A free Apple ID allows 2 signing certificates. If both are taken (say by iloader and another computer), run
  `~/.pi-sideload/bin/pi-sideload install <ipa> --host <ip>` once in a terminal to choose which to revoke.
  Revoking a certificate stops the apps signed with it.
- **"Auth error -20970: Your account information was entered incorrectly"** with the right password: Apple changed its sign-in in
  December 2026 and versions before 31 Dec 2026 don't know it. On the Pi:
  `curl -fsSL https://raw.githubusercontent.com/PoRiFiRo123/pi-sideload/main/setup.sh | bash -s update`
- If Apple asks for 2FA again, the cron run stops and tells you; run `pi-sideload login` once.
