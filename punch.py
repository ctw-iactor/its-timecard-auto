#!/usr/bin/env python3
"""Punch in / out on the it-smart-timecard site.

Usage:
    punch.py in      # punch in (allowed 09:00 to 09:10, Asia/Taipei)
    punch.py out     # punch out (must happen before 20:00, Asia/Taipei)
    punch.py check   # login, read today's status, logout. Never punches.

Settings come from environment variables (see config.example.env):
    ITC_BASE_URL, ITC_USER, ITC_PASSWORD
"""

from __future__ import annotations

import argparse
import logging
import os
import random
import re
import sys
import time
from datetime import datetime, time as dtime, timedelta
from zoneinfo import ZoneInfo

import requests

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

SESSION_COOKIE = "authjs.session-token"

# Fixed browser User-Agent, copied from the Chrome session that recorded the HAR files.
CHROME_USER_AGENT = (
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/158.0.0.0 Safari/537.36"
)

log = logging.getLogger("punch")


class TimecardError(Exception):
    """Raised when the site does not behave as expected."""


class TimecardClient:
    """Talks to the timecard site with the same calls the web page makes."""

    def __init__(self, base_url: str, user: str, password: str, timeout: float = 15.0):
        self.base_url = base_url.rstrip("/")
        self.user = user
        self.password = password
        self.timeout = timeout
        self.http = requests.Session()
        self.http.headers["User-Agent"] = CHROME_USER_AGENT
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
        if "error=" in location or SESSION_COOKIE not in self.http.cookies:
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


def run_punch(client: TimecardClient, action: str, clock=None, sleep=time.sleep) -> int:
    """Punch once, retrying inside the allowed window. Returns an exit code."""
    clock = clock or (lambda: datetime.now(TZ))
    deadline = IN_DEADLINE if action == "in" else OUT_DEADLINE

    while True:
        now = clock()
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
    base = os.environ.get("ITC_BASE_URL", "http://192.168.1.13")
    user = os.environ.get("ITC_USER", "")
    password = os.environ.get("ITC_PASSWORD", "")
    if not user or not password:
        raise SystemExit("ITC_USER and ITC_PASSWORD must be set (see config.example.env)")
    return TimecardClient(base, user, password)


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
    return run_punch(client, args.command)


if __name__ == "__main__":
    sys.exit(main())
