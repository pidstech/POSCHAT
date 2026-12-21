# SPDX-FileCopyrightText: 2026 Beomjoon Kim
# SPDX-License-Identifier: AGPL-3.0-only
"""2.9.1 회원 서버(server/accounts): 비밀번호 저장, 토큰, 잠금, 속도 제한, HTTP 경계."""
import json
import os
import sqlite3
import sys
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer
from unittest.mock import patch

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "server", "accounts"))
import accounts_server as acc  # noqa: E402

FAST = {"n": 2 ** 10, "r": 8, "p": 1}


class AccountsTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.p = patch.dict(acc.SCRYPT, FAST)
        self.p.start()
        acc._DUMMY = None
        self.store = acc.Store(os.path.join(self.tmp.name, "a.sqlite3"))
        self.acc = acc.Accounts(self.store)

    def tearDown(self):
        self.p.stop()
        self.store.con.close()
        self.tmp.cleanup()

    def test_password_is_hashed_and_token_stored_as_hash(self):
        status, s = self.acc.signup("1.1.1.1", {"email": "A@Example.COM", "password": "correct horse 1"})
        self.assertEqual(status, 201)
        self.assertEqual(s["email"], "a@example.com")
        self.assertEqual(s["features"], ["reasoning"])
        raw = sqlite3.connect(os.path.join(self.tmp.name, "a.sqlite3"))
        pw = raw.execute("SELECT pw FROM users").fetchone()[0]
        self.assertTrue(pw.startswith("scrypt$"))
        self.assertNotIn("correct horse", pw)
        hashes = [r[0] for r in raw.execute("SELECT hash FROM tokens")]
        self.assertNotIn(s["token"], hashes)
        self.assertIn(acc.token_hash(s["token"]), hashes)
        self.assertEqual(oct(os.stat(os.path.join(self.tmp.name, "a.sqlite3")).st_mode & 0o777), "0o600")

    def test_login_me_logout(self):
        self.acc.signup("1.1.1.1", {"email": "u@example.com", "password": "pass-word-123"})
        _, s = self.acc.login("1.1.1.1", {"email": "U@example.com", "password": "pass-word-123"})
        self.assertEqual(self.acc.me(s["token"])[1]["email"], "u@example.com")
        self.acc.logout(s["token"])
        with self.assertRaises(acc.ApiError) as e:
            self.acc.me(s["token"])
        self.assertEqual(e.exception.status, 401)

    def test_same_error_for_unknown_email_and_wrong_password(self):
        self.acc.signup("1.1.1.1", {"email": "u@example.com", "password": "pass-word-123"})
        msgs = []
        for body in ({"email": "u@example.com", "password": "wrong-pass-1"},
                     {"email": "nobody@example.com", "password": "wrong-pass-1"}):
            with self.assertRaises(acc.ApiError) as e:
                self.acc.login("2.2.2.2", body)
            msgs.append((e.exception.status, e.exception.message))
        self.assertEqual(msgs[0], msgs[1])

    def test_lockout_after_failures(self):
        self.acc.signup("1.1.1.1", {"email": "u@example.com", "password": "pass-word-123"})
        for i in range(acc.LOCK_AFTER):
            with self.assertRaises(acc.ApiError):
                self.acc.login(f"9.9.9.{i}", {"email": "u@example.com", "password": "nope-nope-1"})
        with self.assertRaises(acc.ApiError) as e:
            self.acc.login("8.8.8.8", {"email": "u@example.com", "password": "pass-word-123"})
        self.assertEqual(e.exception.status, 429)

    def test_rate_limit_and_password_rules(self):
        for bad in ("short", "aaaaaaaaaaaa", "u@example.com"):
            with self.assertRaises(acc.ApiError):
                self.acc.signup("3.3.3.3", {"email": "u@example.com", "password": bad})
        with self.assertRaises(acc.ApiError) as e:
            for i in range(10):
                self.acc.signup("4.4.4.4", {"email": f"n{i}@example.com", "password": "pass-word-123"})
        self.assertEqual(e.exception.status, 429)

    def test_expired_token_and_delete(self):
        clock = [1_000_000]
        a = acc.Accounts(self.store, now=lambda: clock[0])
        _, s = a.signup("1.1.1.1", {"email": "u@example.com", "password": "pass-word-123"})
        clock[0] += acc.TOKEN_DAYS * 86400 + 1
        with self.assertRaises(acc.ApiError):
            a.me(s["token"])
        _, s = a.login("1.1.1.1", {"email": "u@example.com", "password": "pass-word-123"})
        with self.assertRaises(acc.ApiError):
            a.delete("1.1.1.1", s["token"], {"password": "wrong-pass-1"})
        a.delete("1.1.1.1", s["token"], {"password": "pass-word-123"})
        self.assertEqual(self.store.q("SELECT COUNT(*) AS n FROM users")[0]["n"], 0)
        self.assertEqual(self.store.q("SELECT COUNT(*) AS n FROM tokens")[0]["n"], 0)

    def test_http_boundary(self):
        server = ThreadingHTTPServer(("127.0.0.1", 0), acc.make_handler(self.acc))
        threading.Thread(target=server.serve_forever, daemon=True).start()
        base = f"http://127.0.0.1:{server.server_address[1]}/api/account/"

        def call(path, data=None, token=None, ctype="application/json"):
            req = urllib.request.Request(base + path, data=data, method="POST" if data is not None else "GET")
            if data is not None:
                req.add_header("Content-Type", ctype)
            if token:
                req.add_header("Authorization", "Bearer " + token)
            try:
                with urllib.request.urlopen(req) as r:
                    return r.status, json.loads(r.read()), r.headers
            except urllib.error.HTTPError as e:
                return e.code, json.loads(e.read()), e.headers
        try:
            body = json.dumps({"email": "h@example.com", "password": "pass-word-123"}).encode()
            status, data, headers = call("signup", body)
            self.assertEqual(status, 201)
            self.assertEqual(headers["Cache-Control"], "no-store")
            self.assertEqual(call("me", token=data["token"])[1]["features"], ["reasoning"])
            self.assertEqual(call("signup", body, ctype="text/plain")[0], 415)
            self.assertEqual(call("signup", b"x" * 5000)[0], 413)
            self.assertEqual(call("me")[0], 401)
            self.assertEqual(call("nope")[0], 404)
        finally:
            server.shutdown()
            server.server_close()


if __name__ == "__main__":
    unittest.main()
