#!/usr/bin/env python3
"""Punch in / out on the it-smart-timecard site.

Usage:
    punch.py in      # punch in (allowed 09:00 to 09:10, Asia/Taipei)
    punch.py out     # punch out (must happen before 20:00, Asia/Taipei)
    punch.py check   # login, read today's status, logout. Never punches.

Settings come from environment variables (see config.example.env):
    ITC_BASE_URL       https://<ip-or-host> (plain http is refused)
    ITC_CA_BUNDLE      PEM file that trusts the site's certificate (optional)
    ITC_TLS_HOSTNAME   name the certificate must match, e.g. it-smart.tw (optional)
    ITC_HOLIDAYS_FILE  file with national-holiday dates, one YYYY-MM-DD per line (optional)
    ITC_USER, ITC_PASSWORD
"""

from __future__ import annotations

import argparse
import logging
import os
import random
import re
import ssl
import sys
import time
from datetime import date, datetime, time as dtime, timedelta
from zoneinfo import ZoneInfo

import requests
from requests.adapters import HTTPAdapter

TZ = ZoneInfo("Asia/Taipei")

IN_EARLIEST = dtime(9, 0)    # punch-in is never sent before this time
IN_DEADLINE = dtime(9, 10)   # punch-in retries stop at this time
OUT_EARLIEST = dtime(18, 20)  # punch-out is never sent before this time
OUT_DEADLINE = dtime(20, 0)  # punch-out must be sent before this time
RETRY_INTERVAL = 60          # seconds between attempts
PRE_PUNCH_MIN = 5.0          # random pause before sending the punch (seconds)
PRE_PUNCH_MAX = 8.0

EXIT_OK = 0
EXIT_FAILED = 1
EXIT_REFUSED = 2             # outside the allowed time window

# NextAuth uses the __Secure- prefix when the site is served over HTTPS.
SESSION_COOKIES = ("authjs.session-token", "__Secure-authjs.session-token")
SESSION_COOKIE = SESSION_COOKIES[0]  # kept for backwards compatibility

# Fixed browser User-Agent, copied from the Chrome session that recorded the HAR files.
CHROME_USER_AGENT = (
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/158.0.0.0 Safari/537.36"
)

log = logging.getLogger("punch")


class TimecardError(Exception):
    """Raised when the site does not behave as expected."""


class _PinnedHostAdapter(HTTPAdapter):
    """Verify the site certificate against a pinned file and a fixed name.

    - The Pi connects to the address in ITC_BASE_URL, but the certificate is issued
      for it-smart.tw, so the name check uses hostname instead of the IP.
    - The pinned file is the site's own (leaf) certificate, which is not a root CA.
      VERIFY_X509_PARTIAL_CHAIN lets OpenSSL accept it as the trust anchor, so only
      that exact certificate is trusted.
    """

    def __init__(self, hostname: str, ca_bundle: str | None = None, **kwargs):
        self.hostname = hostname
        self.ca_bundle = ca_bundle
        super().__init__(**kwargs)

    def init_poolmanager(self, connections, maxsize, block=False, **pool_kwargs):
        pool_kwargs["assert_hostname"] = self.hostname
        if self.ca_bundle:
            ctx = ssl.create_default_context(cafile=self.ca_bundle)
            ctx.verify_flags |= ssl.VERIFY_X509_PARTIAL_CHAIN
            pool_kwargs["ssl_context"] = ctx
        return super().init_poolmanager(connections, maxsize, block=block, **pool_kwargs)


class TimecardClient:
    """Talks to the timecard site with the same calls the web page makes."""

    def __init__(
        self,
        base_url: str,
        user: str,
        password: str,
        timeout: float = 15.0,
        ca_bundle: str | None = None,
        tls_hostname: str | None = None,
    ):
        self.base_url = base_url.rstrip("/")
        self.user = user
        self.password = password
        self.timeout = timeout
        self.http = requests.Session()
        self.http.headers["User-Agent"] = CHROME_USER_AGENT
        if ca_bundle:
            # Trust only this file (never disable verification).
            self.http.verify = ca_bundle
        if tls_hostname:
            self.http.mount("https://", _PinnedHostAdapter(tls_hostname, ca_bundle=ca_bundle))
        self.referer = f"{self.base_url}/dashboard"

    def _url(self, path: str) -> str:
        return f"{self.base_url}{path}"

    def _csrf_token(self) -> str:
        r = self.http.get(self._url("/api/auth/csrf"), timeout=self.timeout)
        r.raise_for_status()
        token = r.json().get("csrfToken")
        if not token:
            raise TimecardError("csrf token missing from /api/auth/csrf")
        return token

    def login(self) -> None:
        csrf = self._csrf_token()
        # Do not follow redirects: the site answers with a Location header
        # pointing at http://localhost:3000, which is not reachable from the Pi.
        r = self.http.post(
            self._url("/api/auth/callback/credentials"),
            data={
                "id": self.user,
                "password": self.password,
                "csrfToken": csrf,
                "callbackUrl": self.referer,
            },
            timeout=self.timeout,
            allow_redirects=False,
        )
        if r.status_code >= 400:
            raise TimecardError(f"login request failed: HTTP {r.status_code}")
        location = r.headers.get("Location", "")
        has_session = any(name in self.http.cookies for name in SESSION_COOKIES)
        if "error=" in location or not has_session:
            raise TimecardError("login failed (check ITC_USER / ITC_PASSWORD)")
        log.info("login ok")

    def logout(self) -> None:
        csrf = self._csrf_token()
        r = self.http.post(
            self._url("/api/auth/signout"),
            data={"csrfToken": csrf, "callbackUrl": self.referer},
            headers={"X-Auth-Return-Redirect": "1"},
            timeout=self.timeout,
            allow_redirects=False,
        )
        if r.status_code >= 400:
            raise TimecardError(f"logout request failed: HTTP {r.status_code}")
        log.info("logout ok")

    def today_status(self) -> dict:
        r = self.http.get(self._url("/api/punch/today"), timeout=self.timeout)
        r.raise_for_status()
        return r.json()

    def punch(self, action: str) -> str:
        r = self.http.post(
            self._url("/api/punch"),
            json={"action": action, "confirmEarly": False},
            headers={"Referer": self.referer, "Origin": self.base_url},
            timeout=self.timeout,
        )
        r.raise_for_status()
        return r.json().get("time", "")


def parse_site_time(text: str) -> dtime | None:
    """Parse the site's time string such as '上午09:02' or '下午06:20'."""
    m = re.search(r"(\d{1,2}):(\d{2})", text or "")
    if not m:
        return None
    hour, minute = int(m.group(1)), int(m.group(2))
    if "下午" in text and hour < 12:
        hour += 12
    if "上午" in text and hour == 12:
        hour = 0
    return dtime(hour, minute)


def site_time_ok(action: str, t: dtime) -> bool:
    if action == "in":
        return IN_EARLIEST <= t <= IN_DEADLINE
    return t <= OUT_DEADLINE


def already_done(status: dict, action: str) -> bool:
    key = "punchIn" if action == "in" else "punchOut"
    return bool(status.get(key))


def load_holidays(path: str | None) -> frozenset[date]:
    """Read national-holiday dates (one YYYY-MM-DD per line, '#' starts a comment).

    A missing file is logged as a warning and treated as "no holidays", so a bad
    file path never silently stops punching without a message in the journal.
    """
    if not path:
        return frozenset()
    if not os.path.isfile(path):
        log.warning("holiday file not found (%s); punching without holiday checks", path)
        return frozenset()
    days = set()
    with open(path, encoding="utf-8") as f:
        for line in f:
            token = line.split("#", 1)[0].strip()
            if not token:
                continue
            try:
                days.add(date.fromisoformat(token))
            except ValueError:
                log.warning("ignored invalid holiday line in %s: %r", path, line.strip())
    return frozenset(days)


def run_punch(
    client: TimecardClient,
    action: str,
    clock=None,
    sleep=time.sleep,
    holidays: frozenset[date] = frozenset(),
) -> int:
    """Punch once, retrying inside the allowed window. Returns an exit code."""
    clock = clock or (lambda: datetime.now(TZ))
    deadline = IN_DEADLINE if action == "in" else OUT_DEADLINE

    while True:
        now = clock()
        if now.date() in holidays:
            # Skipped on purpose: exit 0 so systemd does not mark the timer as failed.
            log.info("skipped: %s is a national holiday, no punch sent", now.date().isoformat())
            return EXIT_OK
        if action == "in" and now.time() < IN_EARLIEST:
            log.error("refused: punch-in before 09:00 (now %s)", now.strftime("%H:%M:%S"))
            return EXIT_REFUSED
        if action == "out" and now.time() < OUT_EARLIEST:
            log.error("refused: punch-out before 18:20 (now %s)", now.strftime("%H:%M:%S"))
            return EXIT_REFUSED
        if now.time() > deadline:
            log.error("gave up: past the %s deadline without punching", deadline.strftime("%H:%M"))
            return EXIT_FAILED

        try:
            client.login()
            try:
                status = client.today_status()
                if already_done(status, action):
                    log.info("already punched %s today (%s), skipping", action, status)
                    return EXIT_OK
                delay = random.uniform(PRE_PUNCH_MIN, PRE_PUNCH_MAX)
                log.info("waiting %.1f s before punching", delay)
                sleep(delay)
                if clock().time() > deadline:
                    log.error("gave up: the %s deadline passed during the pause", deadline.strftime("%H:%M"))
                    return EXIT_FAILED
                site_time = client.punch(action)
                parsed = parse_site_time(site_time)
                log.info("punched %s, site time %s", action, site_time)
                if parsed is not None and not site_time_ok(action, parsed):
                    log.warning("site time %s is outside the expected window", site_time)
                return EXIT_OK
            finally:
                try:
                    client.logout()
                except Exception as exc:  # logout failure must not hide the result
                    log.warning("logout failed: %s", exc)
        except Exception as exc:
            log.warning("attempt failed: %s", exc)

        next_try = clock() + timedelta(seconds=RETRY_INTERVAL)
        if next_try.time() > deadline:
            log.error("gave up: no successful punch before the %s deadline", deadline.strftime("%H:%M"))
            return EXIT_FAILED
        sleep(RETRY_INTERVAL)


def run_check(client: TimecardClient) -> int:
    """Login, read today's status, logout. Never sends a punch."""
    client.login()
    try:
        status = client.today_status()
        log.info("today status: %s", status)
    finally:
        try:
            client.logout()
        except Exception as exc:
            log.warning("logout failed: %s", exc)
    return EXIT_OK


def load_client_from_env() -> TimecardClient:
    base = os.environ.get("ITC_BASE_URL", "https://192.168.1.13")
    user = os.environ.get("ITC_USER", "")
    password = os.environ.get("ITC_PASSWORD", "")
    ca_bundle = os.environ.get("ITC_CA_BUNDLE") or None
    tls_hostname = os.environ.get("ITC_TLS_HOSTNAME") or None
    if not user or not password:
        raise SystemExit("ITC_USER and ITC_PASSWORD must be set (see config.example.env)")
    # The password must never be sent over plain HTTP.
    if not base.startswith("https://"):
        raise SystemExit("ITC_BASE_URL must start with https:// (plain HTTP is refused)")
    if ca_bundle and not os.path.isfile(ca_bundle):
        raise SystemExit(f"ITC_CA_BUNDLE file not found: {ca_bundle}")
    return TimecardClient(base, user, password, ca_bundle=ca_bundle, tls_hostname=tls_hostname)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("command", choices=["in", "out", "check"])
    args = parser.parse_args(argv)

    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(message)s",
        stream=sys.stdout,
    )

    client = load_client_from_env()
    if args.command == "check":
        try:
            return run_check(client)
        except Exception as exc:
            log.error("check failed: %s", exc)
            return EXIT_FAILED
    holidays = load_holidays(os.environ.get("ITC_HOLIDAYS_FILE") or None)
    return run_punch(client, args.command, holidays=holidays)


if __name__ == "__main__":
    sys.exit(main())
