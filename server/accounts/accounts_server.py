#!/usr/bin/env python3
# SPDX-FileCopyrightText: 2026 Beomjoon Kim
# SPDX-License-Identifier: AGPL-3.0-only
"""POSCHAT 회원 서버 (2.9.1, 고급 베타 기능용, 선택 사항).

pidstech.com 서버에서 127.0.0.1에만 붙고, nginx가 HTTPS의 /api/account/ 만 넘겨 준다.
표준 라이브러리만 쓴다(서버 파이썬 3.9).

보안 설계
- 비밀번호: scrypt(N=2^15, r=8, p=1, 소금 16바이트)로만 저장. 비교는 hmac.compare_digest.
  없는 이메일로 로그인해도 같은 시간이 걸리도록 가짜 해시를 계산한다.
- 토큰: 32바이트 난수(secrets). DB에는 SHA-256만 저장(DB가 새어도 토큰을 쓸 수 없다). 30일 만료, 사용자당 10개.
- 속도 제한: IP별 가입(시간당 5)·로그인(15분에 20), 이메일별 연속 실패 10번이면 15분 잠금. nginx도 IP별로 한 번 더 막는다.
- 요청: JSON만, 4KB 이하. 응답은 Cache-Control: no-store. 오류는 이메일 존재 여부를 흘리지 않는 같은 문구.
- 로그: 이메일·비밀번호·토큰을 적지 않는다(이벤트 종류와 사용자 번호만).
"""
import base64
import hashlib
import hmac
import json
import os
import re
import secrets
import sqlite3
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

PREFIX = "/api/account/"
MAX_BODY = 4096
TOKEN_DAYS = 30
MAX_TOKENS = 10
SCRYPT = {"n": 2 ** 15, "r": 8, "p": 1}
EMAIL_RE = re.compile(r"^[^@\s]{1,64}@[A-Za-z0-9.-]{1,185}\.[A-Za-z]{2,24}$")
PW_MIN, PW_MAX = 10, 200
LOCK_AFTER, LOCK_SECONDS = 10, 15 * 60
LIMITS = {"signup": (5, 3600), "login": (20, 15 * 60), "delete": (10, 15 * 60)}
FEATURES = ["reasoning"]          # 지금 회원에게 열린 베타 기능
GENERIC_LOGIN = "이메일 또는 비밀번호가 올바르지 않습니다."


class ApiError(Exception):
    def __init__(self, status, message):
        super().__init__(message)
        self.status = status
        self.message = message


# ---- 비밀번호 ----

def _scrypt(password, salt, n, r, p):
    return hashlib.scrypt(password.encode("utf-8"), salt=salt, n=n, r=r, p=p, maxmem=128 * 1024 * 1024, dklen=32)


def hash_password(password):
    salt = secrets.token_bytes(16)
    key = _scrypt(password, salt, **SCRYPT)
    b64 = lambda b: base64.b64encode(b).decode("ascii")  # noqa: E731
    return f"scrypt${SCRYPT['n']}${SCRYPT['r']}${SCRYPT['p']}${b64(salt)}${b64(key)}"


def verify_password(password, stored):
    try:
        kind, n, r, p, salt, key = stored.split("$")
        if kind != "scrypt":
            return False
        got = _scrypt(password, base64.b64decode(salt), int(n), int(r), int(p))
        return hmac.compare_digest(got, base64.b64decode(key))
    except (ValueError, TypeError):
        return False


_DUMMY = None


def _dummy_hash():
    global _DUMMY
    if _DUMMY is None:
        _DUMMY = hash_password(secrets.token_urlsafe(16))
    return _DUMMY


def token_hash(token):
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def normalize_email(email):
    email = str(email or "").strip()
    if len(email) > 254 or not EMAIL_RE.match(email):
        raise ApiError(400, "이메일 형식이 올바르지 않습니다.")
    local, domain = email.rsplit("@", 1)
    return f"{local}@{domain.lower()}".lower()


def check_password_rules(password, email):
    if not isinstance(password, str) or not (PW_MIN <= len(password) <= PW_MAX):
        raise ApiError(400, f"비밀번호는 {PW_MIN}~{PW_MAX}자로 정해 주세요.")
    if password.lower() == email or len(set(password)) < 4:
        raise ApiError(400, "더 추측하기 어려운 비밀번호를 정해 주세요.")


# ---- 저장소 ----

class Store:
    def __init__(self, path):
        self.path = path
        self.lock = threading.Lock()
        self.con = sqlite3.connect(path, check_same_thread=False, isolation_level=None)
        self.con.row_factory = sqlite3.Row
        self.con.execute("PRAGMA journal_mode=WAL")
        self.con.execute("PRAGMA foreign_keys=ON")
        self.con.executescript("""
            CREATE TABLE IF NOT EXISTS users(
                id INTEGER PRIMARY KEY, email TEXT UNIQUE NOT NULL, pw TEXT NOT NULL,
                created INTEGER NOT NULL, failed INTEGER NOT NULL DEFAULT 0, locked_until INTEGER NOT NULL DEFAULT 0);
            CREATE TABLE IF NOT EXISTS tokens(
                hash TEXT PRIMARY KEY, user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
                created INTEGER NOT NULL, expires INTEGER NOT NULL, last_used INTEGER NOT NULL);
            CREATE INDEX IF NOT EXISTS tokens_user ON tokens(user_id);
        """)
        try:
            os.chmod(path, 0o600)
        except OSError:
            pass

    def q(self, sql, args=()):
        with self.lock:
            return self.con.execute(sql, args).fetchall()

    def tx(self, fn):
        with self.lock:
            self.con.execute("BEGIN IMMEDIATE")
            try:
                out = fn(self.con)
                self.con.execute("COMMIT")
                return out
            except BaseException:
                self.con.execute("ROLLBACK")
                raise


class RateLimiter:
    def __init__(self):
        self.lock = threading.Lock()
        self.hits = {}

    def hit(self, action, key, now=None):
        limit, window = LIMITS[action]
        now = now or time.time()
        with self.lock:
            if len(self.hits) > 50000:          # 메모리 보호: 오래된 키 정리
                self.hits = {k: [t for t in v if t > now - 3600] for k, v in self.hits.items()}
                self.hits = {k: v for k, v in self.hits.items() if v}
            times = [t for t in self.hits.get((action, key), []) if t > now - window]
            if len(times) >= limit:
                self.hits[(action, key)] = times
                raise ApiError(429, "요청이 너무 많습니다. 잠시 뒤에 다시 시도해 주세요.")
            times.append(now)
            self.hits[(action, key)] = times


class Accounts:
    def __init__(self, store, now=time.time):
        self.store = store
        self.now = now
        self.limits = RateLimiter()

    def _issue(self, con, user_id):
        now = int(self.now())
        token = "pct_" + secrets.token_urlsafe(32)
        con.execute("DELETE FROM tokens WHERE expires < ?", (now,))
        con.execute("INSERT INTO tokens(hash, user_id, created, expires, last_used) VALUES(?,?,?,?,?)",
                    (token_hash(token), user_id, now, now + TOKEN_DAYS * 86400, now))
        extra = con.execute("SELECT hash FROM tokens WHERE user_id=? ORDER BY created DESC LIMIT -1 OFFSET ?",
                            (user_id, MAX_TOKENS)).fetchall()
        for r in extra:
            con.execute("DELETE FROM tokens WHERE hash=?", (r["hash"],))
        return token, now + TOKEN_DAYS * 86400

    def _session(self, email, token, expires):
        return {"email": email, "token": token, "expires": expires, "features": FEATURES}

    def signup(self, ip, body):
        self.limits.hit("signup", ip)
        email = normalize_email(body.get("email"))
        password = body.get("password")
        check_password_rules(password, email)
        pw = hash_password(password)

        def run(con):
            if con.execute("SELECT 1 FROM users WHERE email=?", (email,)).fetchone():
                raise ApiError(409, "이미 가입된 이메일입니다. 로그인해 주세요.")
            cur = con.execute("INSERT INTO users(email, pw, created) VALUES(?,?,?)", (email, pw, int(self.now())))
            return cur.lastrowid, self._issue(con, cur.lastrowid)
        user_id, (token, expires) = self.store.tx(run)
        log("signup", user_id)
        return 201, self._session(email, token, expires)

    def login(self, ip, body):
        self.limits.hit("login", ip)
        try:
            email = normalize_email(body.get("email"))
        except ApiError:
            raise ApiError(401, GENERIC_LOGIN)
        password = body.get("password")
        if not isinstance(password, str) or len(password) > PW_MAX:
            raise ApiError(401, GENERIC_LOGIN)
        rows = self.store.q("SELECT id, pw, failed, locked_until FROM users WHERE email=?", (email,))
        user = rows[0] if rows else None
        ok = verify_password(password, user["pw"] if user else _dummy_hash())
        now = int(self.now())
        if user and user["locked_until"] > now:
            raise ApiError(429, "로그인 실패가 많아 잠시 잠겼습니다. 15분 뒤에 다시 시도해 주세요.")
        if not user or not ok:
            if user:
                def fail(con):
                    failed = user["failed"] + 1
                    locked = now + LOCK_SECONDS if failed >= LOCK_AFTER else 0
                    con.execute("UPDATE users SET failed=?, locked_until=? WHERE id=?",
                                (0 if locked else failed, locked, user["id"]))
                self.store.tx(fail)
                log("login_fail", user["id"])
            raise ApiError(401, GENERIC_LOGIN)

        def run(con):
            con.execute("UPDATE users SET failed=0, locked_until=0 WHERE id=?", (user["id"],))
            return self._issue(con, user["id"])
        token, expires = self.store.tx(run)
        log("login", user["id"])
        return 200, self._session(email, token, expires)

    def authed(self, token):
        if not isinstance(token, str) or not token.startswith("pct_") or len(token) > 100:
            raise ApiError(401, "로그인이 필요합니다.")
        now = int(self.now())
        rows = self.store.q("SELECT t.hash, t.expires, u.id, u.email FROM tokens t JOIN users u ON u.id=t.user_id "
                            "WHERE t.hash=?", (token_hash(token),))
        if not rows or rows[0]["expires"] < now:
            raise ApiError(401, "로그인이 만료되었습니다. 다시 로그인해 주세요.")
        self.store.q("UPDATE tokens SET last_used=? WHERE hash=?", (now, rows[0]["hash"]))
        return rows[0]

    def me(self, token):
        row = self.authed(token)
        return 200, {"email": row["email"], "features": FEATURES, "expires": row["expires"]}

    def logout(self, token):
        row = self.authed(token)
        self.store.q("DELETE FROM tokens WHERE hash=?", (row["hash"],))
        return 200, {"ok": True}

    def delete(self, ip, token, body):
        self.limits.hit("delete", ip)
        row = self.authed(token)
        stored = self.store.q("SELECT pw FROM users WHERE id=?", (row["id"],))[0]["pw"]
        if not verify_password(str(body.get("password") or "")[:PW_MAX], stored):
            raise ApiError(401, "비밀번호가 올바르지 않습니다.")
        self.store.q("DELETE FROM users WHERE id=?", (row["id"],))
        log("delete", row["id"])
        return 200, {"ok": True}


def log(event, user_id):
    print(f"{time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime())} {event} user={user_id}", flush=True)


# ---- HTTP ----

def make_handler(accounts):
    class Handler(BaseHTTPRequestHandler):
        server_version = "poschat-accounts"
        sys_version = ""

        def log_message(self, *args):   # 기본 접근 로그에는 경로·IP가 남으므로 쓰지 않는다(nginx가 남긴다)
            pass

        def _send(self, status, data):
            raw = json.dumps(data, ensure_ascii=False).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(raw)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(raw)

        def _ip(self):
            return self.headers.get("X-Real-IP") or self.client_address[0]

        def _token(self):
            auth = self.headers.get("Authorization") or ""
            return auth[7:].strip() if auth.startswith("Bearer ") else ""

        def _body(self):
            if (self.headers.get("Content-Type") or "").split(";")[0].strip() != "application/json":
                raise ApiError(415, "JSON으로 보내 주세요.")
            try:
                length = int(self.headers.get("Content-Length") or 0)
            except ValueError:
                raise ApiError(400, "잘못된 요청입니다.")
            if length <= 0 or length > MAX_BODY:
                raise ApiError(413 if length > MAX_BODY else 400, "잘못된 요청입니다.")
            try:
                data = json.loads(self.rfile.read(length).decode("utf-8"))
            except (ValueError, UnicodeDecodeError):
                raise ApiError(400, "잘못된 요청입니다.")
            if not isinstance(data, dict):
                raise ApiError(400, "잘못된 요청입니다.")
            return data

        def _route(self, method):
            path = self.path.split("?")[0]
            if not path.startswith(PREFIX):
                raise ApiError(404, "없는 주소입니다.")
            name = path[len(PREFIX):]
            if method == "GET" and name == "me":
                return accounts.me(self._token())
            if method == "POST":
                if name == "signup":
                    return accounts.signup(self._ip(), self._body())
                if name == "login":
                    return accounts.login(self._ip(), self._body())
                if name == "logout":
                    return accounts.logout(self._token())
                if name == "delete":
                    return accounts.delete(self._ip(), self._token(), self._body())
            raise ApiError(404, "없는 주소입니다.")

        def _handle(self, method):
            try:
                status, data = self._route(method)
            except ApiError as e:
                status, data = e.status, {"error": e.message}
            except Exception as e:  # 내부 오류는 내용 없이
                print(f"error {type(e).__name__}", file=sys.stderr, flush=True)
                status, data = 500, {"error": "서버 오류입니다."}
            self._send(status, data)

        def do_GET(self):
            self._handle("GET")

        def do_POST(self):
            self._handle("POST")

    return Handler


def main():
    db_dir = os.environ.get("POSCHAT_ACCOUNTS_DB", "/opt/poschat-accounts/db")
    port = int(os.environ.get("POSCHAT_ACCOUNTS_PORT", "8790"))
    os.makedirs(db_dir, mode=0o700, exist_ok=True)
    accounts = Accounts(Store(os.path.join(db_dir, "accounts.sqlite3")))
    server = ThreadingHTTPServer(("127.0.0.1", port), make_handler(accounts))
    server.daemon_threads = True
    print(f"listening 127.0.0.1:{port}", flush=True)
    server.serve_forever()


if __name__ == "__main__":
    main()
