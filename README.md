# its-timecard-auto

Automatic punch in / punch out for the it-smart-timecard site, run on a Raspberry Pi
(Debian 13) with systemd timers.

| Job | When (Mon-Fri, Asia/Taipei) | Random delay | Rules |
|---|---|---|---|
| `timecard-in` | 09:00 | 0-180 s | Never sent before 09:00. Retries stop at 09:10. |
| `timecard-out` | 18:20 | 0-300 s | Must be sent before 20:00. |

Each run logs in, checks today's status (skips if already punched), punches, then logs out.

National holidays are skipped before any login. The dates come from `holidays.txt`
(copy it to `/etc/its-timecard-auto/holidays.txt` and set `ITC_HOLIDAYS_FILE`).
2026 is filled in from news reports and must be checked against the official DGPA
calendar. Add each new year from the CSV with
`python3 scripts/holidays/dgpa_csv_to_holidays.py <csv> >> holidays.txt`.

## Commands

    python punch.py check   # login, read today's status, logout. Never punches.
    python punch.py in      # punch in (only inside the allowed window)
    python punch.py out     # punch out (only before 20:00)

## Tests

    python3 -m unittest discover -s tests -v

## Install on the Pi (summary)

1. `sudo useradd --system --home /opt/its-timecard-auto --shell /usr/sbin/nologin its-timecard`
2. Clone to `/opt/its-timecard-auto`, create the venv, `pip install -r requirements.txt`.
3. Create `/etc/its-timecard-auto/env` from `config.example.env` (root:its-timecard, mode 640).
4. Copy `systemd/*` to `/etc/systemd/system/`, then `sudo systemctl daemon-reload`.
5. Set the timezone: `sudo timedatectl set-timezone Asia/Taipei`.
6. Test with `check` before enabling the timers, then enable them:
   `sudo systemctl enable --now timecard-in.timer timecard-out.timer`

Logs: `journalctl -u timecard-in.service -u timecard-out.service`

## Security

- Credentials are only in `/etc/its-timecard-auto/env`, never in git.
- The site uses HTTPS with a certificate issued by an internal CA. The server sends only
  its own certificate, so the Pi pins that certificate in `ITC_CA_BUNDLE`
  (`/etc/its-timecard-auto/itc-site.pem`). The name is checked against `ITC_TLS_HOSTNAME`.
- The program refuses plain `http://` URLs and never disables certificate verification.
- Trust-on-first-use: the pinned certificate was not confirmed out of band, so check
  its SHA-256 fingerprint against the browser before relying on it. When the site
  renews its certificate, `check` will fail until the pinned file is replaced.

### Pinning the site certificate (on the Pi)

    echo | openssl s_client -connect 192.168.1.13:443 -servername it-smart.tw 2>/dev/null \
      | openssl x509 -outform PEM | sudo tee /etc/its-timecard-auto/itc-site.pem >/dev/null
    sudo chown root:its-timecard /etc/its-timecard-auto/itc-site.pem
    sudo chmod 644 /etc/its-timecard-auto/itc-site.pem
    openssl x509 -in /etc/its-timecard-auto/itc-site.pem -noout -fingerprint -sha256
