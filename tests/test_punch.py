"""Tests for punch.py against a fake server that mimics the timecard site."""

import json
import os
import shutil
import ssl
import subprocess
import sys
import tempfile
import threading
import unittest
from datetime import date, datetime
from http.server import BaseHTTPRequestHandler, HTTPServer
from urllib.parse import parse_qs

import requests

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

import punch  # noqa: E402

TZ = punch.TZ
GOOD_USER = "alice"
GOOD_PASS = "secret"


class FakeSite:
    """State shared by the fake HTTP handler."""

    def __init__(self):
        self.punch_in = None
        self.punch_out = None
        self.punch_calls = []
        self.fail_next_punch = 0  # number of punch requests to answer with 500
        self.sessions = set()
        self.cookie_name = "authjs.session-token"  # set to __Secure- for HTTPS tests


def make_handler(site):
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):  # keep test output quiet
            pass

        def _send(self, code, body, cookie=None):
            data = json.dumps(body).encode()
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            if cookie:
                self.send_header("Set-Cookie", cookie)
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def _redirect(self, location, cookie=None):
            self.send_response(302)
            self.send_header("Location", location)
            if cookie:
                self.send_header("Set-Cookie", cookie)
            self.send_header("Content-Length", "0")
            self.end_headers()

        def _session_ok(self):
            cookie = self.headers.get("Cookie", "")
            return any(f"{site.cookie_name}={s}" in cookie for s in site.sessions)

        def do_GET(self):
            if self.path == "/api/auth/csrf":
                return self._send(200, {"csrfToken": "tok123"})
            if self.path == "/api/punch/today":
                if not self._session_ok():
                    return self._send(401, {"error": "unauthorized"})
                return self._send(200, {"punchIn": site.punch_in, "punchOut": site.punch_out})
            return self._send(404, {"error": "not found"})

        def do_POST(self):
            length = int(self.headers.get("Content-Length", 0))
            raw = self.rfile.read(length).decode()
            if self.path == "/api/auth/callback/credentials":
                form = parse_qs(raw)
                ok = form.get("id") == [GOOD_USER] and form.get("password") == [GOOD_PASS]
                if not ok:
                    return self._redirect("http://localhost:3000/login?error=CredentialsSignin")
                token = "sess" + str(len(site.sessions) + 1)
                site.sessions.add(token)
                return self._redirect("http://localhost:3000",
                                      cookie=f"{site.cookie_name}={token}; Path=/; HttpOnly")
            if self.path == "/api/auth/signout":
                return self._redirect("http://localhost:3000/login",
                                      cookie="authjs.session-token=; Path=/; Max-Age=0")
            if self.path == "/api/punch":
                if not self._session_ok():
                    return self._send(401, {"error": "unauthorized"})
                body = json.loads(raw)
                site.punch_calls.append(body)
                if site.fail_next_punch > 0:
                    site.fail_next_punch -= 1
                    return self._send(500, {"error": "temporary"})
                if body["action"] == "in":
                    site.punch_in = "上午09:02"
                    return self._send(200, {"time": "上午09:02"})
                site.punch_out = "下午06:20"
                return self._send(200, {"time": "下午06:20"})
            return self._send(404, {"error": "not found"})

    return Handler


class FakeSiteTestCase(unittest.TestCase):
    def setUp(self):
        self.site = FakeSite()
        self.server = HTTPServer(("127.0.0.1", 0), make_handler(self.site))
        self.base = f"http://127.0.0.1:{self.server.server_port}"
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()

    def client(self, password=GOOD_PASS):
        return punch.TimecardClient(self.base, GOOD_USER, password)


def at(hour, minute, second=0, day=2):
    return datetime(2026, 12, day, hour, minute, second, tzinfo=TZ)


def fixed_clock(*times):
    """Return a clock that yields the given times in order, then the last one."""
    items = list(times)

    def clock():
        return items.pop(0) if len(items) > 1 else items[0]

    return clock


class ClientTests(FakeSiteTestCase):
    def test_login_status_punch_logout_round_trip(self):
        c = self.client()
        c.login()
        self.assertEqual(c.today_status(), {"punchIn": None, "punchOut": None})
        site_time = c.punch("in")
        self.assertEqual(site_time, "上午09:02")
        self.assertEqual(self.site.punch_calls, [{"action": "in", "confirmEarly": False}])
        c.logout()

    def test_login_does_not_follow_redirect_to_localhost(self):
        # The real site redirects to http://localhost:3000; following it fails on the Pi.
        c = self.client()
        c.login()  # would raise ConnectionError if the redirect were followed
        self.assertIn(punch.SESSION_COOKIE, c.http.cookies)
        c.logout()

    def test_user_agent_is_fixed_chrome(self):
        c = self.client()
        self.assertEqual(c.http.headers["User-Agent"], punch.CHROME_USER_AGENT)
        self.assertIn("Chrome/", c.http.headers["User-Agent"])
        self.assertNotIn("its-timecard-auto", c.http.headers["User-Agent"])

    def test_wrong_password_raises(self):
        with self.assertRaises(punch.TimecardError):
            self.client(password="wrong").login()

    def test_status_requires_login(self):
        with self.assertRaises(Exception):
            self.client().today_status()


class RunPunchTests(FakeSiteTestCase):
    def test_punch_in_inside_window_succeeds(self):
        c = self.client()
        code = punch.run_punch(c, "in", clock=fixed_clock(at(9, 1)), sleep=lambda s: None)
        self.assertEqual(code, punch.EXIT_OK)
        self.assertEqual(self.site.punch_in, "上午09:02")
        self.assertEqual(len(self.site.punch_calls), 1)

    def test_punch_in_before_0900_is_refused_and_never_sent(self):
        c = self.client()
        code = punch.run_punch(c, "in", clock=fixed_clock(at(8, 59, 59)), sleep=lambda s: None)
        self.assertEqual(code, punch.EXIT_REFUSED)
        self.assertEqual(self.site.punch_calls, [])

    def test_punch_out_before_1820_is_refused_and_never_sent(self):
        c = self.client()
        code = punch.run_punch(c, "out", clock=fixed_clock(at(11, 27)), sleep=lambda s: None)
        self.assertEqual(code, punch.EXIT_REFUSED)
        self.assertEqual(self.site.punch_calls, [])

    def test_punch_out_at_1819_is_refused_and_never_sent(self):
        c = self.client()
        code = punch.run_punch(c, "out", clock=fixed_clock(at(18, 19, 59)), sleep=lambda s: None)
        self.assertEqual(code, punch.EXIT_REFUSED)
        self.assertEqual(self.site.punch_calls, [])

    def test_punch_out_after_2000_is_refused_as_deadline(self):
        c = self.client()
        code = punch.run_punch(c, "out", clock=fixed_clock(at(20, 0, 1)), sleep=lambda s: None)
        self.assertEqual(code, punch.EXIT_FAILED)
        self.assertEqual(self.site.punch_calls, [])

    def test_random_pause_between_5_and_8_seconds_before_punch(self):
        pauses = []
        c = self.client()
        code = punch.run_punch(c, "in", clock=fixed_clock(at(9, 1)), sleep=pauses.append)
        self.assertEqual(code, punch.EXIT_OK)
        self.assertEqual(len(pauses), 1)
        self.assertTrue(punch.PRE_PUNCH_MIN <= pauses[0] <= punch.PRE_PUNCH_MAX)
        self.assertEqual(len(self.site.punch_calls), 1)

    def test_deadline_passed_during_pause_means_no_punch(self):
        c = self.client()
        clock = fixed_clock(at(9, 9, 58), at(9, 10, 1))
        code = punch.run_punch(c, "in", clock=clock, sleep=lambda s: None)
        self.assertEqual(code, punch.EXIT_FAILED)
        self.assertEqual(self.site.punch_calls, [])

    def test_already_punched_is_skipped(self):
        self.site.punch_in = "上午09:01"
        c = self.client()
        code = punch.run_punch(c, "in", clock=fixed_clock(at(9, 2)), sleep=lambda s: None)
        self.assertEqual(code, punch.EXIT_OK)
        self.assertEqual(self.site.punch_calls, [])

    def test_retry_after_temporary_failure_checks_status_again(self):
        self.site.fail_next_punch = 1
        c = self.client()
        clock = fixed_clock(at(9, 0), at(9, 1), at(9, 2))
        code = punch.run_punch(c, "in", clock=clock, sleep=lambda s: None)
        self.assertEqual(code, punch.EXIT_OK)
        self.assertEqual(len(self.site.punch_calls), 2)  # first failed, second succeeded

    def test_gives_up_when_retries_pass_the_deadline(self):
        self.site.fail_next_punch = 99
        c = self.client()
        clock = fixed_clock(at(9, 0), at(9, 4), at(9, 9, 30), at(9, 10, 30))
        code = punch.run_punch(c, "in", clock=clock, sleep=lambda s: None)
        self.assertEqual(code, punch.EXIT_FAILED)

    def test_punch_out_inside_window_succeeds(self):
        c = self.client()
        code = punch.run_punch(c, "out", clock=fixed_clock(at(18, 21)), sleep=lambda s: None)
        self.assertEqual(code, punch.EXIT_OK)
        self.assertEqual(self.site.punch_out, "下午06:20")

    def test_logout_runs_even_when_punch_fails(self):
        self.site.fail_next_punch = 1
        c = self.client()
        logouts = []
        original = c.logout

        def spy_logout():
            logouts.append(True)
            original()

        c.logout = spy_logout
        punch.run_punch(c, "in", clock=fixed_clock(at(9, 0), at(9, 10, 30)), sleep=lambda s: None)
        self.assertTrue(logouts)


class TimeParsingTests(unittest.TestCase):
    def test_parse_morning_and_afternoon(self):
        self.assertEqual(punch.parse_site_time("上午09:02").hour, 9)
        self.assertEqual(punch.parse_site_time("下午06:20").hour, 18)
        self.assertEqual(punch.parse_site_time("下午12:05").hour, 12)
        self.assertEqual(punch.parse_site_time("上午12:05").hour, 0)
        self.assertIsNone(punch.parse_site_time(""))


class TlsConfigTests(unittest.TestCase):
    """The TLS settings are applied to the session (no network needed)."""

    def test_ca_bundle_is_used_for_verification(self):
        c = punch.TimecardClient("https://192.168.1.13", "u", "p", ca_bundle="/etc/x/ca.pem")
        self.assertEqual(c.http.verify, "/etc/x/ca.pem")

    def test_tls_hostname_is_checked_instead_of_ip(self):
        c = punch.TimecardClient("https://192.168.1.13", "u", "p", tls_hostname="it-smart.tw")
        adapter = c.http.get_adapter("https://192.168.1.13")
        self.assertEqual(adapter.poolmanager.connection_pool_kw["assert_hostname"], "it-smart.tw")

    def test_without_tls_hostname_no_override_is_set(self):
        c = punch.TimecardClient("https://192.168.1.13", "u", "p")
        adapter = c.http.get_adapter("https://192.168.1.13")
        self.assertNotIn("assert_hostname", adapter.poolmanager.connection_pool_kw)

    def test_load_refuses_plain_http(self):
        env = {"ITC_BASE_URL": "http://192.168.1.13", "ITC_USER": "u", "ITC_PASSWORD": "p"}
        old = dict(os.environ)
        try:
            os.environ.update(env)
            with self.assertRaises(SystemExit):
                punch.load_client_from_env()
        finally:
            os.environ.clear()
            os.environ.update(old)


@unittest.skipUnless(shutil.which("openssl"), "openssl is needed to create a test certificate")
class TlsRoundTripTests(unittest.TestCase):
    """A real local HTTPS server with a self-signed certificate for it-smart.tw."""

    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.mkdtemp()
        cls.cert = os.path.join(cls.tmp, "cert.pem")
        key = os.path.join(cls.tmp, "key.pem")
        subprocess.run(
            [
                "openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes",
                "-keyout", key, "-out", cls.cert, "-days", "1",
                "-subj", "/CN=it-smart.tw",
                "-addext", "subjectAltName=DNS:it-smart.tw",
            ],
            check=True,
            capture_output=True,
        )
        cls.ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        cls.ctx.load_cert_chain(cls.cert, key)

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.tmp, ignore_errors=True)

    def setUp(self):
        self.site = FakeSite()
        self.site.cookie_name = "__Secure-authjs.session-token"
        self.server = HTTPServer(("127.0.0.1", 0), make_handler(self.site))
        self.server.socket = self.ctx.wrap_socket(self.server.socket, server_side=True)
        self.base = f"https://127.0.0.1:{self.server.server_port}"
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()

    def test_pinned_ca_and_name_login_status_logout(self):
        c = punch.TimecardClient(self.base, GOOD_USER, GOOD_PASS,
                                 ca_bundle=self.cert, tls_hostname="it-smart.tw")
        c.login()  # also checks the __Secure- cookie name
        self.assertEqual(c.today_status(), {"punchIn": None, "punchOut": None})
        c.logout()

    def test_wrong_name_is_rejected(self):
        c = punch.TimecardClient(self.base, GOOD_USER, GOOD_PASS,
                                 ca_bundle=self.cert, tls_hostname="evil.example")
        with self.assertRaises(requests.exceptions.SSLError):
            c.login()
        self.assertEqual(self.site.punch_calls, [])

    def test_untrusted_certificate_is_rejected_without_ca_bundle(self):
        c = punch.TimecardClient(self.base, GOOD_USER, GOOD_PASS, tls_hostname="it-smart.tw")
        with self.assertRaises(requests.exceptions.SSLError):
            c.login()


def _openssl(*args):
    subprocess.run(["openssl", *args], check=True, capture_output=True)


@unittest.skipUnless(shutil.which("openssl"), "openssl is needed to create a test certificate")
class PinnedLeafTests(unittest.TestCase):
    """Like the real site: a leaf certificate signed by an internal CA, pinned as a file.

    The server sends only the leaf, so the pinned file is the leaf certificate itself.
    """

    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.mkdtemp()
        t = cls.tmp
        ca_key, ca_cert = os.path.join(t, "ca.key"), os.path.join(t, "ca.pem")
        leaf_key, leaf_csr = os.path.join(t, "leaf.key"), os.path.join(t, "leaf.csr")
        cls.leaf_cert = os.path.join(t, "leaf.pem")
        ext = os.path.join(t, "ext.cnf")
        with open(ext, "w") as f:
            f.write("subjectAltName=DNS:it-smart.tw\n")
        _openssl("req", "-x509", "-newkey", "rsa:2048", "-nodes", "-keyout", ca_key,
                 "-out", ca_cert, "-days", "1", "-subj", "/CN=Test-Internal-CA")
        _openssl("req", "-newkey", "rsa:2048", "-nodes", "-keyout", leaf_key,
                 "-out", leaf_csr, "-subj", "/CN=it-smart.tw")
        _openssl("x509", "-req", "-in", leaf_csr, "-CA", ca_cert, "-CAkey", ca_key,
                 "-CAcreateserial", "-out", cls.leaf_cert, "-days", "1", "-extfile", ext)
        cls.ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        cls.ctx.load_cert_chain(cls.leaf_cert, leaf_key)

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.tmp, ignore_errors=True)

    def setUp(self):
        self.site = FakeSite()
        self.server = HTTPServer(("127.0.0.1", 0), make_handler(self.site))
        self.server.socket = self.ctx.wrap_socket(self.server.socket, server_side=True)
        self.base = f"https://127.0.0.1:{self.server.server_port}"
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()

    def test_pinned_leaf_file_is_enough(self):
        c = punch.TimecardClient(self.base, GOOD_USER, GOOD_PASS,
                                 ca_bundle=self.leaf_cert, tls_hostname="it-smart.tw")
        c.login()
        c.logout()


if __name__ == "__main__":
    unittest.main()
