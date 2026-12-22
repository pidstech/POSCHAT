# SPDX-FileCopyrightText: 2026 Beomjoon Kim
# SPDX-License-Identifier: AGPL-3.0-only
"""2.9.1 회원 서버(server/accounts): 로그인 키 저장(2.9.7: 비밀번호는 서버에 오지 않음), 토큰, 잠금, 속도 제한, HTTP 경계."""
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


def A(password, email="x"):
    """앱이 만드는 로그인 키 모양(pa1_ + 43자). 서버는 만드는 방법을 모른다."""
    import base64
    import hashlib
    return "pa1_" + base64.urlsafe_b64encode(hashlib.sha256(f"{email}|{password}".encode()).digest()).decode().rstrip("=")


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

    def test_password_never_reaches_server_and_token_stored_as_hash(self):
        status, s = self.acc.signup("1.1.1.1", {"email": "A@Example.COM", "auth": A("correct horse 1")})
        self.assertEqual(status, 201)
        self.assertEqual(s["email"], "a@example.com")
        self.assertEqual(s["features"], acc.FEATURES)
        raw = sqlite3.connect(os.path.join(self.tmp.name, "a.sqlite3"))
        pw = raw.execute("SELECT pw FROM users").fetchone()[0]
        self.assertTrue(pw.startswith("a1$"))
        self.assertNotIn(A("correct horse 1"), pw)
        hashes = [r[0] for r in raw.execute("SELECT hash FROM tokens")]
        self.assertNotIn(s["token"], hashes)
        self.assertIn(acc.token_hash(s["token"]), hashes)
        self.assertEqual(oct(os.stat(os.path.join(self.tmp.name, "a.sqlite3")).st_mode & 0o777), "0o600")
        # 2.9.6 이하 앱(비밀번호를 그대로 보냄)은 가입·로그인 대신 업데이트 안내
        with self.assertRaises(acc.ApiError) as e:
            self.acc.signup("1.1.1.1", {"email": "b@example.com", "password": "pass-word-123"})
        self.assertEqual(e.exception.status, 426)
        with self.assertRaises(acc.ApiError) as e:
            self.acc.login("1.1.1.1", {"email": "a@example.com", "password": "correct horse 1"})
        self.assertEqual(e.exception.status, 426)

    def test_old_password_account_upgrades_once(self):
        """2.9.6 이하에서 가입한 계정(scrypt 비밀번호): 첫 로그인 때 한 번만 비밀번호를 받아 로그인 키로 바꾼다."""
        self.store.q("INSERT INTO users(email, pw, created) VALUES(?,?,0)", ("o@example.com", acc.hash_password("old-pass-123")))
        with self.assertRaises(acc.ApiError) as e:       # 로그인 키만: 바꾸자고 알려 준다
            self.acc.login("1.1.1.1", {"email": "o@example.com", "auth": A("old-pass-123")})
        self.assertEqual((e.exception.status, e.exception.extra), (409, {"upgrade": True}))
        with self.assertRaises(acc.ApiError) as e:       # 비밀번호가 틀리면 바꾸지 않는다
            self.acc.login("1.1.1.1", {"email": "o@example.com", "auth": A("x"), "password": "wrong-pass-1"})
        self.assertEqual(e.exception.status, 401)
        _, s = self.acc.login("1.1.1.1", {"email": "o@example.com", "auth": A("old-pass-123"), "password": "old-pass-123"})
        self.assertTrue(self.store.q("SELECT pw FROM users WHERE email='o@example.com'")[0]["pw"].startswith("a1$"))
        _, s = self.acc.login("1.1.1.1", {"email": "o@example.com", "auth": A("old-pass-123")})   # 그 뒤로는 로그인 키만
        self.assertTrue(s["token"])
        # 옛 앱(아직 2.9.6)으로 비밀번호를 보내면 업데이트 안내
        with self.assertRaises(acc.ApiError) as e:
            self.acc.login("1.1.1.1", {"email": "o@example.com", "password": "old-pass-123"})
        self.assertEqual(e.exception.status, 426)

    def test_login_me_logout(self):
        self.acc.signup("1.1.1.1", {"email": "u@example.com", "auth": A("pass-word-123")})
        _, s = self.acc.login("1.1.1.1", {"email": "U@example.com", "auth": A("pass-word-123")})
        self.assertEqual(self.acc.me(s["token"])[1]["email"], "u@example.com")
        self.acc.logout(s["token"])
        with self.assertRaises(acc.ApiError) as e:
            self.acc.me(s["token"])
        self.assertEqual(e.exception.status, 401)

    def test_same_error_for_unknown_email_and_wrong_password(self):
        self.acc.signup("1.1.1.1", {"email": "u@example.com", "auth": A("pass-word-123")})
        msgs = []
        for body in ({"email": "u@example.com", "auth": A("wrong-pass-1")},
                     {"email": "nobody@example.com", "auth": A("wrong-pass-1")}):
            with self.assertRaises(acc.ApiError) as e:
                self.acc.login("2.2.2.2", body)
            msgs.append((e.exception.status, e.exception.message))
        self.assertEqual(msgs[0], msgs[1])

    def test_lockout_per_address_and_account(self):
        self.acc.signup("1.1.1.1", {"email": "u@example.com", "auth": A("pass-word-123")})
        # 같은 IP에서는 10번에서 막힌다(속도 제한)
        with self.assertRaises(acc.ApiError) as e:
            for _ in range(acc.PAIR_LIMIT[0] + 1):
                try:
                    self.acc.login("7.7.7.7", {"email": "u@example.com", "auth": A("nope-nope-1")})
                except acc.ApiError as err:
                    if err.status == 429:
                        raise
        self.assertEqual(e.exception.status, 429)
        # 다른 IP의 진짜 주인은 아직 들어온다(남의 계정을 쉽게 잠그지 못한다)
        _, s = self.acc.login("1.1.1.1", {"email": "u@example.com", "auth": A("pass-word-123")})
        # 여러 IP에서 계정 전체로 LOCK_AFTER번 틀리면 잠긴다(동시에 보내도 횟수를 빠짐없이 센다)
        threads = [threading.Thread(target=lambda i=i: self._try(f"9.9.{i // 200}.{i % 200}"))
                   for i in range(acc.LOCK_AFTER)]
        [t.start() for t in threads]
        [t.join() for t in threads]
        with self.assertRaises(acc.ApiError) as e:
            self.acc.login("8.8.8.8", {"email": "u@example.com", "auth": A("pass-word-123")})
        self.assertEqual(e.exception.status, 429)

    def _try(self, ip):
        try:
            self.acc.login(ip, {"email": "u@example.com", "auth": A("nope-nope-1")})
        except acc.ApiError:
            pass

    def test_rate_limit_and_bad_auth(self):
        for bad in ("short", "pa1_" + "x" * 10, None):
            with self.assertRaises(acc.ApiError):
                self.acc.signup("3.3.3.3", {"email": "u@example.com", "auth": bad})
        with self.assertRaises(acc.ApiError) as e:
            for i in range(10):
                self.acc.signup("4.4.4.4", {"email": f"n{i}@example.com", "auth": A("pass-word-123")})
        self.assertEqual(e.exception.status, 429)

    def test_expired_token_and_delete(self):
        clock = [1_000_000]
        a = acc.Accounts(self.store, now=lambda: clock[0])
        _, s = a.signup("1.1.1.1", {"email": "u@example.com", "auth": A("pass-word-123")})
        clock[0] += acc.TOKEN_DAYS * 86400 + 1
        with self.assertRaises(acc.ApiError):
            a.me(s["token"])
        _, s = a.login("1.1.1.1", {"email": "u@example.com", "auth": A("pass-word-123")})
        with self.assertRaises(acc.ApiError):
            a.delete("1.1.1.1", s["token"], {"auth": A("wrong-pass-1")})
        self.assertEqual(self.store.q("SELECT failed FROM users")[0]["failed"], 1)    # 지우기 실패도 잠금 횟수에
        a.delete("1.1.1.1", s["token"], {"auth": A("pass-word-123")})
        self.assertEqual(self.store.q("SELECT COUNT(*) AS n FROM users")[0]["n"], 0)
        self.assertEqual(self.store.q("SELECT COUNT(*) AS n FROM tokens")[0]["n"], 0)

    def test_keys_cannot_be_replaced_with_only_a_token(self):
        _, s = self.acc.signup("1.1.1.1", {"email": "u@example.com", "auth": A("pass-word-123")})
        keys = {"public": "A" * 43 + "=", "wrapped": "w" * 80, "salt": "s" * 24}
        self.acc.set_keys(s["token"], keys)                       # 처음 만들 때는 토큰으로
        other = {**keys, "public": "B" * 43 + "="}
        with self.assertRaises(acc.ApiError) as e:                # 바꿀 때는 로그인 키가 있어야 한다
            self.acc.set_keys(s["token"], other)
        self.assertEqual(e.exception.status, 426)
        with self.assertRaises(acc.ApiError):
            self.acc.set_keys(s["token"], {**other, "auth": A("wrong-pass-1")})
        self.acc.set_keys(s["token"], {**other, "auth": A("pass-word-123")})
        self.assertEqual(self.acc.my_keys(s["token"])[1]["public"], "B" * 43 + "=")

    def test_scrypt_is_bounded(self):
        """옛 비밀번호 확인(scrypt)은 동시에 몇 개만: 많은 로그인을 한꺼번에 보내 메모리를 고갈시키지 못한다."""
        sem = acc.SCRYPT_SLOTS
        held = [sem.acquire(timeout=1) for _ in range(3)]
        try:
            with patch.object(sem, "acquire", lambda timeout=None: False):
                with self.assertRaises(acc.ApiError) as e:
                    acc.hash_password("pass-word-123")
                self.assertEqual(e.exception.status, 503)
        finally:
            for h in held:
                if h:
                    sem.release()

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
            body = json.dumps({"email": "h@example.com", "auth": A("pass-word-123")}).encode()
            status, data, headers = call("signup", body)
            self.assertEqual(status, 201)
            self.assertEqual(headers["Cache-Control"], "no-store")
            self.assertEqual(call("me", token=data["token"])[1]["features"], acc.FEATURES)
            self.assertEqual(call("signup", body, ctype="text/plain")[0], 415)
            self.assertEqual(call("signup", b"x" * 5000)[0], 413)
            self.assertEqual(call("me")[0], 401)
            self.assertEqual(call("nope")[0], 404)
        finally:
            server.shutdown()
            server.server_close()


if __name__ == "__main__":
    unittest.main()
