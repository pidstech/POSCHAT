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
from urllib.parse import parse_qs

PREFIX = "/api/account/"
MAX_BODY = 4096
TOKEN_DAYS = 30
MAX_TOKENS = 10
SCRYPT = {"n": 2 ** 15, "r": 8, "p": 1}
EMAIL_RE = re.compile(r"^[^@\s]{1,64}@[A-Za-z0-9.-]{1,185}\.[A-Za-z]{2,24}$")
PW_MIN, PW_MAX = 10, 200
# 2.9.7 보안: 같은 (이메일, IP)에서 10번, 계정 전체로는 50번 틀리면 15분 잠근다(남의 계정을 쉽게 잠그지 못하게)
LOCK_AFTER, LOCK_SECONDS = 50, 15 * 60
PAIR_LIMIT = (10, 15 * 60)
# 2.9.7 보안: 앱은 비밀번호 대신 그것에서 만든 로그인 키(pa1_…)만 보낸다. 서버는 비밀번호를 보지 못한다(e2e 키를 열 수 없다).
AUTH_RE = re.compile(r"^pa1_[A-Za-z0-9_-]{43}$")
SCRYPT_SLOTS = threading.BoundedSemaphore(3)   # 옛 비밀번호 확인(scrypt, 약 27MB)은 동시에 3개까지(메모리 고갈 막기)
LIMITS = {"signup": (5, 3600), "login": (20, 15 * 60), "delete": (10, 15 * 60),
          "lookup": (120, 3600), "send": (60, 3600), "room_post": (600, 3600), "room_admin": (120, 3600),
          "room_file": (200, 3600), "room_drive": (3000, 3600), "room_drive_read": (6000, 3600),
          "login_pair": PAIR_LIMIT, "prove": (10, 15 * 60)}
FEATURES = ["reasoning", "share", "agents", "rooms"]   # 회원 베타(2.9.3 대화 공유·에이전트 우편, 2.9.4 공용 작업 공간)
# 2.9.3 우편함(대화 공유·에이전트 우편). 서버는 암호문만 보관한다(종단간 암호화: 받는 사람 기기에서만 풀린다).
MAX_MAIL_BODY = 4 * 1024 * 1024   # 암호문(base64) 한 통
MAIL_DAYS = 30
INBOX_MAX, INBOX_MAX_BYTES = 200, 64 * 1024 * 1024
MAIL_KINDS = ("share", "agent")
KEY_RE = re.compile(r"^[A-Za-z0-9+/=_-]{16,400}$")
MAIL_ID_RE = re.compile(r"^inbox/(\d{1,12})(/delete)?$")
# 2.9.4 공용 작업 공간(여러 회원이 호스트의 에이전트 하나를 함께 쓰는 방). 메시지는 방 키로 종단간 암호화된 글만 보관한다
ROOM_RE = re.compile(r"^rooms/([A-Za-z0-9_-]{12,32})/(invite|remove|leave|close|meta|post|file|drive)$")
ROOM_FILE_RE = re.compile(r"^rooms/([A-Za-z0-9_-]{12,32})/file/([0-9]{1,18})$")
ROOM_ID_RE = re.compile(r"^[A-Za-z0-9_-]{16,32}$")
ROOM_KINDS = ("user", "agent", "system")
ROOM_MAX_BODY = 256 * 1024
ROOM_MAX_MEMBERS = 20
ROOM_MAX_HOSTED = 20
ROOM_MAX_MSGS = 2000
ROOM_DAYS = 30
# 2.9.5 공용 작업 공간의 파일: 서버는 잠깐 맡기만 한다(모든 참가자가 받으면 지움, 아니어도 7일). 서버 디스크가 작아 상한을 둔다
ROOM_FILE_MAX = 14 * 1024 * 1024          # 암호문(base64) — 원본 10MB
ROOM_FILE_ROOM_BYTES = 150 * 1024 * 1024  # 공간마다 맡아 두는 합계
ROOM_FILE_TOTAL_BYTES = 800 * 1024 * 1024  # 서버 전체 합계
ROOM_FILE_DAYS = 7
DISK_RESERVE = 1024 * 1024 * 1024          # 디스크 여유가 이보다 적으면 파일을 받지 않는다
ROOM_ONLINE_SECONDS = 40
# 2.9.6 공용 작업 공간의 공유 드라이브: 파일의 최신본(공간 키로 잠근 암호문)을 공간이 있는 동안 둔다. 경로·이름도 암호문 안에만 있고,
# 항목 id는 공간 키로 만든 경로의 HMAC이라 서버는 이름을 모른다. 지운 파일은 내용 없이 기록만 남긴다(늦게 온 기기도 지운 것을 안다)
ROOM_DRIVE_RE = re.compile(r"^rooms/([A-Za-z0-9_-]{12,32})/drive(?:/([A-Za-z0-9_-]{16,64}))?$")
ENTRY_RE = re.compile(r"^[A-Za-z0-9_-]{16,64}$")
ROOM_DRIVE_BYTES = 300 * 1024 * 1024       # 공간마다(지금 있는 파일들의 암호문 합계)
ROOM_DRIVE_TOTAL = 2 * 1024 * 1024 * 1024  # 서버 전체
ROOM_DRIVE_ENTRIES = 20000                 # 공간마다 항목(지운 기록 포함)
DRIVE_PAGE = 500
# 2.9.7 보안: 한 회원이 서버 전체 상한을 혼자 채우지 못하게 회원별 상한을 둔다
USER_DRIVE_BYTES = 200 * 1024 * 1024       # 한 회원이 올린 공유 드라이브 파일(모든 공간 합, 저장된 암호문 — 원본의 약 4/3)
USER_DRIVE_ENTRIES = 20000
USER_FILE_BYTES = 200 * 1024 * 1024        # 한 회원이 보내 아직 받지 않은 공간 파일
USER_MSG_BYTES = 100 * 1024 * 1024         # 한 회원이 보낸 공간 메시지(보관 중인 것)
ROOM_MAX_JOINED = 50                       # 한 회원이 들어가 있을 수 있는 공간
TOMBSTONE_DAYS = 180                       # 지운 기록은 이만큼 지나면 정리
GENERIC_LOGIN = "이메일 또는 비밀번호가 올바르지 않습니다."


class ApiError(Exception):
    def __init__(self, status, message, extra=None):
        super().__init__(message)
        self.status = status
        self.message = message
        self.extra = extra or {}


# ---- 비밀번호 ----

def _scrypt(password, salt, n, r, p):
    if not SCRYPT_SLOTS.acquire(timeout=10):
        raise ApiError(503, "잠시 뒤 다시 시도해 주세요.")
    try:
        return hashlib.scrypt(password.encode("utf-8"), salt=salt, n=n, r=r, p=p, maxmem=128 * 1024 * 1024, dklen=32)
    finally:
        SCRYPT_SLOTS.release()


def hash_auth(auth):
    """로그인 키(앱이 비밀번호에서 scrypt로 만든 256비트 값)의 검증 값. 키가 이미 느리게 만들어졌으므로 서버는 SHA-256만."""
    return "a1$" + hashlib.sha256(auth.encode("ascii")).hexdigest()


def verify_auth(auth, stored):
    if not isinstance(auth, str) or not AUTH_RE.match(auth) or not stored.startswith("a1$"):
        return False
    return hmac.compare_digest(hash_auth(auth), stored)


def _auth_field(body):
    auth = body.get("auth")
    return auth if isinstance(auth, str) and AUTH_RE.match(auth) else None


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
            CREATE TABLE IF NOT EXISTS keys(
                user_id INTEGER PRIMARY KEY REFERENCES users(id) ON DELETE CASCADE,
                public TEXT NOT NULL, wrapped TEXT NOT NULL, salt TEXT NOT NULL, updated INTEGER NOT NULL);
            CREATE TABLE IF NOT EXISTS mail(
                id INTEGER PRIMARY KEY, to_user INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
                from_email TEXT NOT NULL, kind TEXT NOT NULL, body TEXT NOT NULL, size INTEGER NOT NULL,
                created INTEGER NOT NULL, expires INTEGER NOT NULL);
            CREATE INDEX IF NOT EXISTS mail_to ON mail(to_user);
            CREATE TABLE IF NOT EXISTS rooms(
                id TEXT PRIMARY KEY, host INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
                meta TEXT NOT NULL, created INTEGER NOT NULL, host_seen INTEGER NOT NULL DEFAULT 0);
            CREATE TABLE IF NOT EXISTS room_members(
                room TEXT NOT NULL REFERENCES rooms(id) ON DELETE CASCADE,
                user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
                wrapped TEXT NOT NULL, joined INTEGER NOT NULL, PRIMARY KEY(room, user_id));
            CREATE INDEX IF NOT EXISTS room_members_user ON room_members(user_id);
            CREATE TABLE IF NOT EXISTS room_msgs(
                id INTEGER PRIMARY KEY, room TEXT NOT NULL REFERENCES rooms(id) ON DELETE CASCADE,
                sender_email TEXT NOT NULL, kind TEXT NOT NULL, body TEXT NOT NULL, size INTEGER NOT NULL,
                created INTEGER NOT NULL);
            CREATE INDEX IF NOT EXISTS room_msgs_room ON room_msgs(room, id);
            CREATE TABLE IF NOT EXISTS room_files(
                id INTEGER PRIMARY KEY, room TEXT NOT NULL REFERENCES rooms(id) ON DELETE CASCADE,
                sender INTEGER NOT NULL, body TEXT NOT NULL, size INTEGER NOT NULL, created INTEGER NOT NULL);
            CREATE INDEX IF NOT EXISTS room_files_room ON room_files(room);
            CREATE TABLE IF NOT EXISTS room_file_seen(
                file INTEGER NOT NULL REFERENCES room_files(id) ON DELETE CASCADE, user_id INTEGER NOT NULL,
                PRIMARY KEY(file, user_id));
            CREATE TABLE IF NOT EXISTS room_drive(
                room TEXT NOT NULL REFERENCES rooms(id) ON DELETE CASCADE, entry TEXT NOT NULL,
                seq INTEGER NOT NULL, meta TEXT NOT NULL, body TEXT, size INTEGER NOT NULL DEFAULT 0,
                by_user INTEGER NOT NULL, updated INTEGER NOT NULL, PRIMARY KEY(room, entry));
            CREATE INDEX IF NOT EXISTS room_drive_seq ON room_drive(room, seq);
            CREATE INDEX IF NOT EXISTS room_drive_user ON room_drive(by_user);
            CREATE INDEX IF NOT EXISTS room_msgs_sender ON room_msgs(sender_email);
            CREATE INDEX IF NOT EXISTS room_files_sender ON room_files(sender);
            CREATE TABLE IF NOT EXISTS counters(name TEXT PRIMARY KEY, value INTEGER NOT NULL);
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
        auth = _auth_field(body)
        if not auth:     # 2.9.6 이하 앱(비밀번호를 그대로 보냄)
            raise ApiError(426, "앱을 최신 버전(2.9.7 이상)으로 업데이트한 뒤 가입해 주세요.")
        pw = hash_auth(auth)

        def run(con):
            if con.execute("SELECT 1 FROM users WHERE email=?", (email,)).fetchone():
                raise ApiError(409, "이미 가입된 이메일입니다. 로그인해 주세요.")
            cur = con.execute("INSERT INTO users(email, pw, created) VALUES(?,?,?)", (email, pw, int(self.now())))
            return cur.lastrowid, self._issue(con, cur.lastrowid)
        user_id, (token, expires) = self.store.tx(run)
        log("signup", user_id)
        return 201, self._session(email, token, expires)

    def _prove(self, user, body, fail_message=GENERIC_LOGIN):
        """2.9.7 보안: 로그인 키(옛 계정은 비밀번호)를 확인한다. 틀리면 잠금 횟수에 세고 401.
        옛 계정이 비밀번호와 로그인 키를 함께 보내면 로그인 키로 바꿔 둔다(그 뒤로 서버는 비밀번호를 받지 않는다)."""
        now = int(self.now())
        if user["locked_until"] > now:
            raise ApiError(429, "로그인 실패가 많아 잠시 잠겼습니다. 15분 뒤에 다시 시도해 주세요.")
        auth = _auth_field(body)
        password = body.get("password")
        password = password if isinstance(password, str) and len(password) <= PW_MAX else None
        stored, upgrade = user["pw"], None
        if stored.startswith("a1$"):
            if not auth:
                raise ApiError(426, "앱을 최신 버전(2.9.7 이상)으로 업데이트한 뒤 다시 시도해 주세요.")
            ok = verify_auth(auth, stored)
        else:
            if password is None:
                raise ApiError(409, "이 계정의 로그인 방식을 한 번 바꿉니다.", {"upgrade": True})
            ok = verify_password(password, stored)
            upgrade = hash_auth(auth) if ok and auth else None
        if not ok:
            def fail(con):
                con.execute("UPDATE users SET failed=failed+1 WHERE id=?", (user["id"],))
                if con.execute("SELECT failed FROM users WHERE id=?", (user["id"],)).fetchone()[0] >= LOCK_AFTER:
                    con.execute("UPDATE users SET failed=0, locked_until=? WHERE id=?", (now + LOCK_SECONDS, user["id"]))
            self.store.tx(fail)
            log("login_fail", user["id"])
            raise ApiError(401, fail_message)
        return upgrade

    def login(self, ip, body):
        self.limits.hit("login", ip)
        try:
            email = normalize_email(body.get("email"))
        except ApiError:
            raise ApiError(401, GENERIC_LOGIN)
        self.limits.hit("login_pair", f"{email}|{ip}")
        rows = self.store.q("SELECT id, pw, failed, locked_until FROM users WHERE email=?", (email,))
        if not rows:
            password = body.get("password")
            if isinstance(password, str) and len(password) <= PW_MAX:
                verify_password(password, _dummy_hash())     # 옛 앱: 없는 계정도 같은 시간이 걸리게
            raise ApiError(401, GENERIC_LOGIN)
        user = rows[0]
        upgrade = self._prove(user, body)

        def run(con):
            if upgrade:
                con.execute("UPDATE users SET failed=0, locked_until=0, pw=? WHERE id=?", (upgrade, user["id"]))
            else:
                con.execute("UPDATE users SET failed=0, locked_until=0 WHERE id=?", (user["id"],))
            return self._issue(con, user["id"])
        token, expires = self.store.tx(run)
        log("login_upgrade" if upgrade else "login", user["id"])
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
        user = self.store.q("SELECT id, pw, failed, locked_until FROM users WHERE id=?", (row["id"],))[0]
        self._prove(user, body, "비밀번호가 올바르지 않습니다.")   # 2.9.7 보안: 틀리면 잠금 횟수에 센다
        self.store.q("DELETE FROM users WHERE id=?", (row["id"],))
        log("delete", row["id"])
        return 200, {"ok": True}


# ---- 2.9.3 키·우편함 (서버는 공개키와 암호문만 다룬다) ----

def _key_field(body, name, limit=400):
    value = body.get(name)
    if not isinstance(value, str) or not KEY_RE.match(value) or len(value) > limit:
        raise ApiError(400, "키 형식이 올바르지 않습니다.")
    return value


def _mail_methods(cls):
    def set_keys(self, token, body):
        row = self.authed(token)
        public, wrapped, salt = (_key_field(body, "public"), _key_field(body, "wrapped"), _key_field(body, "salt"))
        # 2.9.7 보안: 이미 키가 있으면 바꿀 때 로그인 키(비밀번호) 확인이 필요하다 — 토큰만 훔쳐서는 공개키를 바꿔치기하지 못한다
        if self.store.q("SELECT 1 FROM keys WHERE user_id=?", (row["id"],)):
            self.limits.hit("prove", f"u{row['id']}")
            user = self.store.q("SELECT id, pw, failed, locked_until FROM users WHERE id=?", (row["id"],))[0]
            self._prove(user, body, "비밀번호가 올바르지 않습니다.")
        self.store.q("INSERT INTO keys(user_id, public, wrapped, salt, updated) VALUES(?,?,?,?,?) "
                     "ON CONFLICT(user_id) DO UPDATE SET public=excluded.public, wrapped=excluded.wrapped, "
                     "salt=excluded.salt, updated=excluded.updated", (row["id"], public, wrapped, salt, int(self.now())))
        log("keys", row["id"])
        return 200, {"ok": True}

    def my_keys(self, token):
        row = self.authed(token)
        rows = self.store.q("SELECT public, wrapped, salt FROM keys WHERE user_id=?", (row["id"],))
        if not rows:
            raise ApiError(404, "아직 암호 키가 없습니다.")
        return 200, dict(rows[0])

    def lookup(self, token, body):
        row = self.authed(token)
        self.limits.hit("lookup", f"u{row['id']}")
        try:
            email = normalize_email(body.get("email"))
        except ApiError:
            raise ApiError(404, "받는 사람을 찾지 못했습니다(회원이 아니거나 공유를 켜지 않았습니다).")
        rows = self.store.q("SELECT k.public FROM keys k JOIN users u ON u.id=k.user_id WHERE u.email=?", (email,))
        if not rows:
            raise ApiError(404, "받는 사람을 찾지 못했습니다(회원이 아니거나 공유를 켜지 않았습니다).")
        return 200, {"email": email, "public": rows[0]["public"]}

    def _purge(self):
        self.store.q("DELETE FROM mail WHERE expires < ?", (int(self.now()),))

    def send(self, token, body):
        row = self.authed(token)
        self.limits.hit("send", f"u{row['id']}")
        kind, data = body.get("kind"), body.get("body")
        if kind not in MAIL_KINDS or not isinstance(data, str) or not (16 <= len(data) <= MAX_MAIL_BODY):
            raise ApiError(400, "잘못된 우편입니다.")
        try:
            to = normalize_email(body.get("to"))
        except ApiError:
            raise ApiError(404, "받는 사람을 찾지 못했습니다.")
        self._purge()
        if self._disk_free() - len(data) < DISK_RESERVE:     # 2.9.7 보안
            raise ApiError(507, "서버 저장 공간이 부족합니다. 잠시 뒤 다시 시도하세요.")
        now = int(self.now())

        def run(con):
            target = con.execute("SELECT u.id FROM users u JOIN keys k ON k.user_id=u.id WHERE u.email=?", (to,)).fetchone()
            if not target:
                raise ApiError(404, "받는 사람을 찾지 못했습니다(회원이 아니거나 공유를 켜지 않았습니다).")
            n, total = con.execute("SELECT COUNT(*), COALESCE(SUM(size),0) FROM mail WHERE to_user=?", (target["id"],)).fetchone()
            if n >= INBOX_MAX or total + len(data) > INBOX_MAX_BYTES:
                raise ApiError(409, "받는 사람의 우편함이 가득 찼습니다.")
            cur = con.execute("INSERT INTO mail(to_user, from_email, kind, body, size, created, expires) VALUES(?,?,?,?,?,?,?)",
                              (target["id"], row["email"], kind, data, len(data), now, now + MAIL_DAYS * 86400))
            return cur.lastrowid
        mail_id = self.store.tx(run)
        log(f"send_{kind}", row["id"])
        return 200, {"ok": True, "id": mail_id}

    def inbox(self, token):
        row = self.authed(token)
        self._purge()
        rows = self.store.q("SELECT id, from_email, kind, size, created, expires FROM mail WHERE to_user=? ORDER BY id",
                            (row["id"],))
        return 200, {"items": [{"id": r["id"], "from": r["from_email"], "kind": r["kind"], "size": r["size"],
                                "created": r["created"], "expires": r["expires"]} for r in rows]}

    def mail_get(self, token, mail_id):
        row = self.authed(token)
        rows = self.store.q("SELECT id, from_email, kind, body, created FROM mail WHERE id=? AND to_user=?", (mail_id, row["id"]))
        if not rows:
            raise ApiError(404, "없는 우편입니다.")
        r = rows[0]
        return 200, {"id": r["id"], "from": r["from_email"], "kind": r["kind"], "body": r["body"], "created": r["created"]}

    def mail_delete(self, token, mail_id):
        row = self.authed(token)
        self.store.q("DELETE FROM mail WHERE id=? AND to_user=?", (mail_id, row["id"]))
        return 200, {"ok": True}

    for f in (set_keys, my_keys, lookup, _purge, send, inbox, mail_get, mail_delete):
        setattr(cls, f.__name__, f)
    return cls


_mail_methods(Accounts)


# ---- 2.9.4 공용 작업 공간(방). 서버는 방 키로 잠긴 글과 각 회원의 공개키로 잠긴 방 키만 다룬다 ----

def _sealed_field(body, name, limit):
    value = body.get(name)
    if not isinstance(value, str) or not (16 <= len(value) <= limit):
        raise ApiError(400, "잘못된 요청입니다.")
    return value


def _room_methods(cls):
    def _room(self, user, room_id, host_only=False):
        rows = self.store.q("SELECT r.id, r.host, r.host_seen FROM rooms r JOIN room_members m ON m.room=r.id "
                            "WHERE r.id=? AND m.user_id=?", (room_id, user["id"]))
        if not rows:
            raise ApiError(404, "공용 작업 공간을 찾지 못했습니다.")
        if host_only and rows[0]["host"] != user["id"]:
            raise ApiError(403, "호스트만 할 수 있습니다.")
        return rows[0]

    def room_create(self, token, body):
        user = self.authed(token)
        self.limits.hit("room_admin", f"u{user['id']}")
        meta, wrapped = _sealed_field(body, "meta", 4096), _sealed_field(body, "wrapped", 2048)
        room_id = body.get("id")       # 앱이 정한 무작위 id(방 키로 잠글 때 함께 묶는다)
        if not isinstance(room_id, str) or not ROOM_ID_RE.match(room_id):
            raise ApiError(400, "잘못된 요청입니다.")
        now = int(self.now())

        def run(con):
            if con.execute("SELECT 1 FROM rooms WHERE id=?", (room_id,)).fetchone():
                raise ApiError(409, "이미 있는 공간입니다.")
            n = con.execute("SELECT COUNT(*) FROM rooms WHERE host=?", (user["id"],)).fetchone()[0]
            if n >= ROOM_MAX_HOSTED:
                raise ApiError(409, f"공용 작업 공간은 {ROOM_MAX_HOSTED}개까지 열 수 있습니다.")
            con.execute("INSERT INTO rooms(id, host, meta, created, host_seen) VALUES(?,?,?,?,?)",
                        (room_id, user["id"], meta, now, now))
            con.execute("INSERT INTO room_members(room, user_id, wrapped, joined) VALUES(?,?,?,?)",
                        (room_id, user["id"], wrapped, now))
        self.store.tx(run)
        log("room_create", user["id"])
        return 200, {"id": room_id}

    def room_invite(self, token, room_id, body):
        user = self.authed(token)
        self.limits.hit("room_admin", f"u{user['id']}")
        self._room(user, room_id, host_only=True)
        wrapped = _sealed_field(body, "wrapped", 2048)
        try:
            email = normalize_email(body.get("email"))
        except ApiError:
            raise ApiError(404, "초대할 회원을 찾지 못했습니다.")

        def run(con):
            target = con.execute("SELECT u.id FROM users u JOIN keys k ON k.user_id=u.id WHERE u.email=?", (email,)).fetchone()
            if not target:
                raise ApiError(404, "초대할 회원을 찾지 못했습니다(회원이 아니거나 우편 암호 키가 없습니다).")
            joined = con.execute("SELECT COUNT(*) FROM room_members WHERE user_id=?", (target["id"],)).fetchone()[0]
            if joined >= ROOM_MAX_JOINED:     # 2.9.7 보안
                raise ApiError(409, "그 회원은 더 이상 공간에 들어갈 수 없습니다.")
            n = con.execute("SELECT COUNT(*) FROM room_members WHERE room=?", (room_id,)).fetchone()[0]
            if n >= ROOM_MAX_MEMBERS:
                raise ApiError(409, f"한 공간에는 {ROOM_MAX_MEMBERS}명까지 들어올 수 있습니다.")
            con.execute("INSERT INTO room_members(room, user_id, wrapped, joined) VALUES(?,?,?,?) "
                        "ON CONFLICT(room, user_id) DO UPDATE SET wrapped=excluded.wrapped",
                        (room_id, target["id"], wrapped, int(self.now())))
        self.store.tx(run)
        log("room_invite", user["id"])
        return 200, {"ok": True, "email": email}

    def room_remove(self, token, room_id, body):
        user = self.authed(token)
        room = self._room(user, room_id, host_only=True)
        try:
            email = normalize_email(body.get("email"))
        except ApiError:
            raise ApiError(404, "없는 참가자입니다.")
        rows = self.store.q("SELECT id FROM users WHERE email=?", (email,))
        if not rows or rows[0]["id"] == room["host"]:
            raise ApiError(400, "호스트는 내보낼 수 없습니다." if rows else "없는 참가자입니다.")
        self.store.q("DELETE FROM room_members WHERE room=? AND user_id=?", (room_id, rows[0]["id"]))
        return 200, {"ok": True}

    def room_leave(self, token, room_id):
        user = self.authed(token)
        room = self._room(user, room_id)
        if room["host"] == user["id"]:
            raise ApiError(400, "호스트는 나갈 수 없습니다. 공간을 닫으세요.")
        self.store.q("DELETE FROM room_members WHERE room=? AND user_id=?", (room_id, user["id"]))
        return 200, {"ok": True}

    def room_close(self, token, room_id):
        user = self.authed(token)
        self._room(user, room_id, host_only=True)
        self.store.q("DELETE FROM rooms WHERE id=?", (room_id,))
        log("room_close", user["id"])
        return 200, {"ok": True}

    def room_meta(self, token, room_id, body):
        user = self.authed(token)
        self._room(user, room_id, host_only=True)
        self.store.q("UPDATE rooms SET meta=? WHERE id=?", (_sealed_field(body, "meta", 4096), room_id))
        return 200, {"ok": True}

    def room_post(self, token, room_id, body):
        user = self.authed(token)
        self.limits.hit("room_post", f"u{user['id']}")
        room = self._room(user, room_id)
        kind = body.get("kind")
        if kind not in ROOM_KINDS:
            raise ApiError(400, "잘못된 메시지입니다.")
        # 2.9.5: 참가자마다 자기 에이전트를 쓴다(쓴 사람이 크레딧 부담) — 에이전트 답·알림은 누구나 자기 이름으로 보낸다
        data = _sealed_field(body, "body", ROOM_MAX_BODY)
        if kind == "system" and room["host"] != user["id"]:     # 2.9.7 보안: 알림은 호스트 기기만
            raise ApiError(403, "호스트만 할 수 있습니다.")
        if self._disk_free() - len(data) < DISK_RESERVE:
            raise ApiError(507, "서버 저장 공간이 부족합니다. 잠시 뒤 다시 시도하세요.")
        now = int(self.now())

        def run(con):
            mine = con.execute("SELECT COALESCE(SUM(size),0) FROM room_msgs WHERE sender_email=?", (user["email"],)).fetchone()[0]
            if mine + len(data) > USER_MSG_BYTES:
                raise ApiError(413, "보낸 메시지가 너무 많습니다. 오래된 공간을 닫은 뒤 다시 시도하세요.")
            cur = con.execute("INSERT INTO room_msgs(room, sender_email, kind, body, size, created) VALUES(?,?,?,?,?,?)",
                              (room_id, user["email"], kind, data, len(data), now))
            # 방마다 최근 ROOM_MAX_MSGS개만, ROOM_DAYS일까지
            con.execute("DELETE FROM room_msgs WHERE room=? AND id NOT IN (SELECT id FROM room_msgs WHERE room=? "
                        "ORDER BY id DESC LIMIT ?)", (room_id, room_id, ROOM_MAX_MSGS))
            con.execute("DELETE FROM room_msgs WHERE created < ?", (now - ROOM_DAYS * 86400,))
            return cur.lastrowid
        return 200, {"id": self.store.tx(run)}

    def _disk_free(self):
        import shutil
        try:
            return shutil.disk_usage(os.path.dirname(os.path.abspath(self.store.path))).free
        except (OSError, AttributeError):
            return DISK_RESERVE * 10

    def room_file_put(self, token, room_id, body):
        """참가자가 올린 파일 하나(공간 키로 잠근 암호문). 이름·종류는 메시지 안(암호문)에만 있다."""
        user = self.authed(token)
        self.limits.hit("room_file", f"u{user['id']}")
        self._room(user, room_id)
        data = _sealed_field(body, "body", ROOM_FILE_MAX)
        if self._disk_free() - len(data) < DISK_RESERVE:
            raise ApiError(507, "서버 저장 공간이 부족해 지금은 파일을 보낼 수 없습니다. 잠시 뒤 다시 시도하세요.")
        now = int(self.now())

        def run(con):
            con.execute("DELETE FROM room_files WHERE created < ?", (now - ROOM_FILE_DAYS * 86400,))
            room_total = con.execute("SELECT COALESCE(SUM(size),0) FROM room_files WHERE room=?", (room_id,)).fetchone()[0]
            if room_total + len(data) > ROOM_FILE_ROOM_BYTES:
                raise ApiError(413, "이 공간에 아직 받지 않은 파일이 너무 많습니다. 참가자들이 받은 뒤 다시 보내세요.")
            mine = con.execute("SELECT COALESCE(SUM(size),0) FROM room_files WHERE sender=?", (user["id"],)).fetchone()[0]
            if mine + len(data) > USER_FILE_BYTES:
                raise ApiError(413, "보낸 파일을 참가자들이 아직 받지 않았습니다. 받은 뒤 다시 보내세요.")
            total = con.execute("SELECT COALESCE(SUM(size),0) FROM room_files").fetchone()[0]
            if total + len(data) > ROOM_FILE_TOTAL_BYTES:
                raise ApiError(507, "서버 저장 공간이 부족해 지금은 파일을 보낼 수 없습니다. 잠시 뒤 다시 시도하세요.")
            cur = con.execute("INSERT INTO room_files(room, sender, body, size, created) VALUES(?,?,?,?,?)",
                              (room_id, user["id"], data, len(data), now))
            con.execute("INSERT INTO room_file_seen(file, user_id) VALUES(?,?)", (cur.lastrowid, user["id"]))
            return cur.lastrowid
        return 200, {"id": self.store.tx(run)}

    def room_file_get(self, token, room_id, file_id):
        """참가자만 받는다. 지금 참가자가 모두 받았으면 서버에서 지운다."""
        user = self.authed(token)
        self._room(user, room_id)

        def run(con):
            row = con.execute("SELECT body FROM room_files WHERE id=? AND room=?", (file_id, room_id)).fetchone()
            if row is None:
                raise ApiError(404, "파일이 없습니다(이미 지워졌거나 7일이 지났습니다).")
            con.execute("INSERT OR IGNORE INTO room_file_seen(file, user_id) VALUES(?,?)", (file_id, user["id"]))
            left = con.execute("SELECT COUNT(*) FROM room_members m WHERE m.room=? AND m.user_id NOT IN "
                               "(SELECT user_id FROM room_file_seen WHERE file=?)", (room_id, file_id)).fetchone()[0]
            if left == 0:
                con.execute("DELETE FROM room_files WHERE id=?", (file_id,))
            return row[0]
        return 200, {"body": self.store.tx(run)}

    def drive_list(self, token, room_id, after):
        """공유 드라이브에서 after 뒤에 바뀐 항목(바뀐 순서, 한 번에 DRIVE_PAGE개). 내용은 따로 받는다."""
        user = self.authed(token)
        self.limits.hit("room_drive_read", f"u{user['id']}")
        self._room(user, room_id)
        # 2.9.7 보안: 올린 회원의 이메일은 서버가 확인한 것을 함께 준다(암호문 안의 자기 신고 이름 대신 보인다)
        rows = self.store.q("SELECT d.entry, d.seq, d.meta, d.size, d.body IS NULL AS deleted, COALESCE(u.email, '') AS by_email "
                            "FROM room_drive d LEFT JOIN users u ON u.id=d.by_user WHERE d.room=? AND d.seq > ? "
                            "ORDER BY d.seq LIMIT ?", (room_id, after, DRIVE_PAGE + 1))
        used = self.store.q("SELECT COALESCE(SUM(size),0) AS n FROM room_drive WHERE room=?", (room_id,))[0]["n"]
        return 200, {"entries": [{"entry": r["entry"], "seq": r["seq"], "meta": r["meta"], "size": r["size"],
                                  "deleted": bool(r["deleted"]), "by": r["by_email"]} for r in rows[:DRIVE_PAGE]],
                     "more": len(rows) > DRIVE_PAGE, "used": used, "cap": ROOM_DRIVE_BYTES}

    def drive_get(self, token, room_id, entry):
        user = self.authed(token)
        self.limits.hit("room_drive_read", f"u{user['id']}")
        self._room(user, room_id)
        rows = self.store.q("SELECT seq, body FROM room_drive WHERE room=? AND entry=?", (room_id, entry))
        if not rows or rows[0]["body"] is None:
            raise ApiError(404, "파일이 없습니다(지워졌습니다).")
        return 200, {"seq": rows[0]["seq"], "body": rows[0]["body"]}

    def drive_put(self, token, room_id, body):
        """파일 하나를 올리거나(body) 지운다(body 없음). base는 올리는 쪽이 알던 버전 — 그 사이 다른 사람이 바꿨으면 409."""
        user = self.authed(token)
        self.limits.hit("room_drive", f"u{user['id']}")
        self._room(user, room_id)
        entry, base = body.get("entry"), body.get("base")
        if not isinstance(entry, str) or not ENTRY_RE.match(entry) or not isinstance(base, int) or isinstance(base, bool) or base < 0:
            raise ApiError(400, "잘못된 요청입니다.")
        meta = _sealed_field(body, "meta", 4096)
        data = body.get("body")
        if data is not None:
            data = _sealed_field(body, "body", ROOM_FILE_MAX)
            if self._disk_free() - len(data) < DISK_RESERVE:
                raise ApiError(507, "서버 저장 공간이 부족해 지금은 파일을 올릴 수 없습니다.")
        size = (len(data) if data is not None else 0) + len(meta)   # 2.9.7 보안: 지운 기록의 meta도 센다
        now = int(self.now())

        def run(con):
            con.execute("DELETE FROM room_drive WHERE body IS NULL AND updated < ?", (now - TOMBSTONE_DAYS * 86400,))
            row = con.execute("SELECT seq, size, by_user FROM room_drive WHERE room=? AND entry=?", (room_id, entry)).fetchone()
            current = row["seq"] if row else 0
            if base != current:
                raise ApiError(409, "그 사이 다른 사람이 이 파일을 바꿨습니다.", {"seq": current})
            old = row["size"] if row else 0
            if row is None:
                n = con.execute("SELECT COUNT(*) FROM room_drive WHERE room=?", (room_id,)).fetchone()[0]
                if n >= ROOM_DRIVE_ENTRIES:
                    raise ApiError(413, f"공유 드라이브의 파일이 너무 많습니다({ROOM_DRIVE_ENTRIES:,}개까지).")
                if con.execute("SELECT COUNT(*) FROM room_drive WHERE by_user=?", (user["id"],)).fetchone()[0] >= USER_DRIVE_ENTRIES:
                    raise ApiError(413, "내가 올린 공유 드라이브 항목이 너무 많습니다.")
            # 회원별 상한: 내 파일을 바꾸면 차이만, 남의 파일을 바꾸면 그 파일이 내 것이 되므로 전체를 센다. 지우기는 막지 않는다
            grow = size - (old if row and row["by_user"] == user["id"] else 0)
            if grow > 0 and (data is not None or size > old):
                mine = con.execute("SELECT COALESCE(SUM(size),0) FROM room_drive WHERE by_user=?", (user["id"],)).fetchone()[0]
                if mine + grow > USER_DRIVE_BYTES:
                    raise ApiError(413, f"내가 올린 공유 드라이브 파일이 회원 한도를 넘습니다(모든 공간 합 {USER_DRIVE_BYTES // 1024 // 1024}MB). "
                                        "내가 올린 파일 중 필요 없는 것을 지우세요.")
            if size > old:
                used = con.execute("SELECT COALESCE(SUM(size),0) FROM room_drive WHERE room=?", (room_id,)).fetchone()[0]
                if used - old + size > ROOM_DRIVE_BYTES:
                    raise ApiError(413, f"공유 드라이브가 가득 찼습니다(공간마다 {ROOM_DRIVE_BYTES // 1024 // 1024}MB). "
                                        "필요 없는 파일을 지우세요.")
                total = con.execute("SELECT COALESCE(SUM(size),0) FROM room_drive").fetchone()[0]
                if total - old + size > ROOM_DRIVE_TOTAL:
                    raise ApiError(507, "서버 저장 공간이 부족해 지금은 파일을 올릴 수 없습니다.")
            con.execute("INSERT INTO counters(name, value) VALUES('drive', 1) "
                        "ON CONFLICT(name) DO UPDATE SET value = value + 1")
            seq = con.execute("SELECT value FROM counters WHERE name='drive'").fetchone()[0]
            con.execute("INSERT INTO room_drive(room, entry, seq, meta, body, size, by_user, updated) VALUES(?,?,?,?,?,?,?,?) "
                        "ON CONFLICT(room, entry) DO UPDATE SET seq=excluded.seq, meta=excluded.meta, body=excluded.body, "
                        "size=excluded.size, by_user=excluded.by_user, updated=excluded.updated",
                        (room_id, entry, seq, meta, data, size, user["id"], now))
            return seq
        return 200, {"seq": self.store.tx(run)}

    def rooms_list(self, token):
        user = self.authed(token)
        now = int(self.now())
        rows = self.store.q("SELECT r.id, r.meta, r.created, r.host_seen, h.email AS host_email, m.wrapped "
                            "FROM rooms r JOIN room_members m ON m.room=r.id AND m.user_id=? JOIN users h ON h.id=r.host "
                            "ORDER BY r.created", (user["id"],))
        out = []
        for r in rows:
            members = [x["email"] for x in self.store.q(
                "SELECT u.email FROM room_members m JOIN users u ON u.id=m.user_id WHERE m.room=? ORDER BY m.joined", (r["id"],))]
            out.append({"id": r["id"], "meta": r["meta"], "host": r["host_email"], "wrapped": r["wrapped"],
                        "role": "host" if r["host_email"] == user["email"] else "member", "members": members,
                        "host_online": now - r["host_seen"] < ROOM_ONLINE_SECONDS, "created": r["created"]})
        return 200, {"rooms": out}

    def rooms_feed(self, token, after, serve=()):
        """내가 들어 있는 모든 방의 새 메시지(id 순, 한 번에 200개). serve: 호스트가 이 기기에서 에이전트를 돌리는 방 —
        그 방들만 '호스트 연결됨'을 갱신한다(같은 계정의 보기만 하는 기기는 연결로 치지 않는다)."""
        user = self.authed(token)
        now = int(self.now())
        serve = [r for r in serve if ROOM_ID_RE.match(r)][:ROOM_MAX_HOSTED]
        if serve:
            self.store.q(f"UPDATE rooms SET host_seen=? WHERE host=? AND id IN ({','.join('?' * len(serve))})",
                         (now, user["id"], *serve))
        msgs = self.store.q("SELECT x.id, x.room, x.sender_email, x.kind, x.body, x.created FROM room_msgs x "
                            "JOIN room_members m ON m.room=x.room AND m.user_id=? WHERE x.id > ? ORDER BY x.id LIMIT 200",
                            (user["id"], after))
        rooms = self.store.q("SELECT r.id, r.host_seen, (SELECT COALESCE(MAX(d.seq),0) FROM room_drive d WHERE d.room=r.id) "
                             "AS drive FROM rooms r JOIN room_members m ON m.room=r.id AND m.user_id=?", (user["id"],))
        return 200, {"msgs": [{"id": r["id"], "room": r["room"], "from": r["sender_email"], "kind": r["kind"],
                               "body": r["body"], "created": r["created"]} for r in msgs],
                     "rooms": {r["id"]: {"host_online": now - r["host_seen"] < ROOM_ONLINE_SECONDS, "drive": r["drive"]}
                               for r in rooms}}

    for f in (_room, room_create, room_invite, room_remove, room_leave, room_close, room_meta, room_post, rooms_list,
              rooms_feed, _disk_free, room_file_put, room_file_get, drive_list, drive_get, drive_put):
        setattr(cls, f.__name__, f)
    return cls


_room_methods(Accounts)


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

        def _body(self, limit=MAX_BODY):
            if (self.headers.get("Content-Type") or "").split(";")[0].strip() != "application/json":
                raise ApiError(415, "JSON으로 보내 주세요.")
            try:
                length = int(self.headers.get("Content-Length") or 0)
            except ValueError:
                raise ApiError(400, "잘못된 요청입니다.")
            if length <= 0 or length > limit:
                raise ApiError(413 if length > limit else 400, "잘못된 요청입니다.")
            try:
                data = json.loads(self.rfile.read(length).decode("utf-8"))
            except (ValueError, UnicodeDecodeError):
                raise ApiError(400, "잘못된 요청입니다.")
            if not isinstance(data, dict):
                raise ApiError(400, "잘못된 요청입니다.")
            return data

        def _route(self, method):
            path, _, query = self.path.partition("?")
            if not path.startswith(PREFIX):
                raise ApiError(404, "없는 주소입니다.")
            name = path[len(PREFIX):]
            if method == "GET" and name == "me":
                return accounts.me(self._token())
            if method == "GET" and name == "keys":
                return accounts.my_keys(self._token())
            if method == "GET" and name == "inbox":
                return accounts.inbox(self._token())
            if method == "GET" and name == "rooms":
                return accounts.rooms_list(self._token())
            if method == "GET" and name == "rooms/feed":
                params = parse_qs(query)
                try:
                    after = int((params.get("after") or ["0"])[0])
                except ValueError:
                    after = 0
                serve = (params.get("serve") or [""])[0][:1000].split(",")
                return accounts.rooms_feed(self._token(), max(0, min(after, 2 ** 62)), serve)
            if method == "POST" and name == "rooms/create":
                return accounts.room_create(self._token(), self._body())
            d = ROOM_DRIVE_RE.match(name)
            if d and method == "GET" and d.group(2):
                return accounts.drive_get(self._token(), d.group(1), d.group(2))
            if d and method == "GET":
                try:
                    after = int((parse_qs(query).get("after") or ["0"])[0])
                except ValueError:
                    after = 0
                return accounts.drive_list(self._token(), d.group(1), max(0, min(after, 2 ** 62)))
            f = ROOM_FILE_RE.match(name)
            if f and method == "GET":
                return accounts.room_file_get(self._token(), f.group(1), int(f.group(2)))
            r = ROOM_RE.match(name)
            if r and method == "POST":
                room_id, action = r.group(1), r.group(2)
                if action == "post":
                    accounts.authed(self._token())          # 큰 본문은 로그인을 확인한 뒤에만 읽는다
                    return accounts.room_post(self._token(), room_id, self._body(ROOM_MAX_BODY + 1024))
                if action == "file":
                    accounts.authed(self._token())
                    return accounts.room_file_put(self._token(), room_id, self._body(ROOM_FILE_MAX + 1024))
                if action == "drive":
                    accounts.authed(self._token())
                    return accounts.drive_put(self._token(), room_id, self._body(ROOM_FILE_MAX + 8192))
                if action in ("leave", "close"):
                    return getattr(accounts, "room_" + action)(self._token(), room_id)
                return getattr(accounts, "room_" + action)(self._token(), room_id, self._body())
            m = MAIL_ID_RE.match(name)
            if m and method == "GET" and not m.group(2):
                return accounts.mail_get(self._token(), int(m.group(1)))
            if m and method == "POST" and m.group(2):
                return accounts.mail_delete(self._token(), int(m.group(1)))
            if method == "POST":
                if name == "signup":
                    return accounts.signup(self._ip(), self._body())
                if name == "login":
                    return accounts.login(self._ip(), self._body())
                if name == "logout":
                    return accounts.logout(self._token())
                if name == "delete":
                    return accounts.delete(self._ip(), self._token(), self._body())
                if name == "keys":
                    return accounts.set_keys(self._token(), self._body())
                if name == "lookup":
                    return accounts.lookup(self._token(), self._body())
                if name == "send":
                    accounts.authed(self._token())          # 큰 본문은 로그인을 확인한 뒤에만 읽는다
                    return accounts.send(self._token(), self._body(MAX_MAIL_BODY + 1024))
            raise ApiError(404, "없는 주소입니다.")

        def _handle(self, method):
            try:
                status, data = self._route(method)
            except ApiError as e:
                status, data = e.status, {"error": e.message, **e.extra}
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
