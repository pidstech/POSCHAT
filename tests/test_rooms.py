# SPDX-FileCopyrightText: 2026 Beomjoon Kim
# SPDX-License-Identifier: AGPL-3.0-only
"""2.9.4 회원 베타: 에이전트 공용 작업 공간.

- 회원 서버의 방 API: 호스트만 초대·내보내기·닫기·에이전트 답, 참가자만 읽기, 상한, 탈퇴 때 지우기, HTTP 경계
- 앱 전체 흐름: 호스트가 공간을 만들고 초대 → 참가자가 메시지 → 호스트 앱의 에이전트가 제한된 채로 답 → 참가자에게 보임
- 호스트 보호: 방 실행은 기억·다른 대화·커넥터·브라우저·라이브러리·우편 없이, 승인은 설정의 자동 허용 없이
"""
import json
import os
import sqlite3
import sys
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer
from pathlib import Path
from unittest.mock import patch

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.join(HERE, "..", "server", "accounts"))
import accounts_server as acc  # noqa: E402

import e2e  # noqa: E402

FAST = {"n": 2 ** 10, "r": 8, "p": 1}
SEALED = "s" * 40


class RoomServerTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.p = patch.dict(acc.SCRYPT, FAST)
        self.p.start()
        acc._DUMMY = None
        self.clock = [1_000_000]
        self.store = acc.Store(os.path.join(self.tmp.name, "a.sqlite3"))
        self.acc = acc.Accounts(self.store, now=lambda: self.clock[0])

    def tearDown(self):
        self.p.stop()
        self.store.con.close()
        self.tmp.cleanup()

    def member(self, email, keys=True):
        import account as client
        _, s = self.acc.signup("1.1.1.1", {"email": email, "auth": client.auth_key(email, "pass-word-123")})
        if keys:
            self.acc.set_keys(s["token"], {"public": "A" * 43 + "=", "wrapped": "w" * 80, "salt": "s" * 24})
        return s["token"]

    def room(self, host, rid="room-id-0123456789"):
        self.acc.room_create(host, {"id": rid, "meta": SEALED, "wrapped": SEALED})
        return rid

    def test_host_member_and_outsider(self):
        a, b, c = self.member("a@example.com"), self.member("b@example.com"), self.member("c@example.com")
        rid = self.room(a)
        with self.assertRaises(acc.ApiError) as e:
            self.acc.room_create(a, {"id": rid, "meta": SEALED, "wrapped": SEALED})
        self.assertEqual(e.exception.status, 409)
        for bad in ("short", "has space in id 1234", "../../etc/passwd/xx"):
            with self.assertRaises(acc.ApiError):
                self.acc.room_create(a, {"id": bad, "meta": SEALED, "wrapped": SEALED})
        self.acc.room_invite(a, rid, {"email": "B@example.com", "wrapped": SEALED})
        with self.assertRaises(acc.ApiError) as e:
            self.acc.room_invite(b, rid, {"email": "c@example.com", "wrapped": SEALED})   # 참가자는 초대 못 함
        self.assertEqual(e.exception.status, 403)
        with self.assertRaises(acc.ApiError) as e:
            self.acc.room_post(c, rid, {"kind": "user", "body": SEALED})                 # 밖의 사람은 쓰지 못함
        self.assertEqual(e.exception.status, 404)
        self.acc.room_post(b, rid, {"kind": "user", "body": SEALED})
        with self.assertRaises(acc.ApiError) as e:
            self.acc.room_post(c, rid, {"kind": "agent", "body": SEALED})                # 밖의 사람은 에이전트 답도 못 씀
        self.assertEqual(e.exception.status, 404)
        self.acc.room_post(b, rid, {"kind": "agent", "body": SEALED})                    # 2.9.5: 참가자도 자기 에이전트 답을 쓴다
        self.acc.room_post(a, rid, {"kind": "agent", "body": SEALED})
        self.assertEqual([m["kind"] for m in self.acc.rooms_feed(b, 0)[1]["msgs"]], ["user", "agent", "agent"])
        self.assertEqual(self.acc.rooms_feed(c, 0)[1]["msgs"], [])
        rooms = self.acc.rooms_list(b)[1]["rooms"]
        self.assertEqual((rooms[0]["role"], rooms[0]["host"], rooms[0]["members"]), ("member", "a@example.com",
                                                                                     ["a@example.com", "b@example.com"]))
        self.assertTrue(rooms[0]["host_online"])
        self.clock[0] += acc.ROOM_ONLINE_SECONDS + 1
        self.assertFalse(self.acc.rooms_feed(b, 0)[1]["rooms"][rid]["host_online"])
        self.acc.rooms_feed(a, 0)                                    # 에이전트를 돌리지 않는(보기만 하는) 기기는 연결로 치지 않는다
        self.assertFalse(self.acc.rooms_feed(b, 0)[1]["rooms"][rid]["host_online"])
        self.acc.rooms_feed(b, 0, [rid])                             # 참가자가 serve를 보내도 소용없다
        self.assertFalse(self.acc.rooms_feed(b, 0)[1]["rooms"][rid]["host_online"])
        self.acc.rooms_feed(a, 0, [rid, "bad id!", "x" * 99])        # 호스트가 이 방을 돌리면 연결됨
        self.assertTrue(self.acc.rooms_feed(b, 0)[1]["rooms"][rid]["host_online"])

    def test_remove_leave_close_and_limits(self):
        a, b = self.member("a@example.com"), self.member("b@example.com")
        self.member("nokeys@example.com", keys=False)
        rid = self.room(a)
        with self.assertRaises(acc.ApiError) as e:
            self.acc.room_invite(a, rid, {"email": "nokeys@example.com", "wrapped": SEALED})
        self.assertEqual(e.exception.status, 404)
        self.acc.room_invite(a, rid, {"email": "b@example.com", "wrapped": SEALED})
        with self.assertRaises(acc.ApiError):
            self.acc.room_leave(a, rid)                                                   # 호스트는 나가지 않고 닫는다
        with self.assertRaises(acc.ApiError):
            self.acc.room_remove(a, rid, {"email": "a@example.com"})
        self.acc.room_remove(a, rid, {"email": "b@example.com"})
        self.assertEqual(self.acc.rooms_list(b)[1]["rooms"], [])
        self.acc.room_invite(a, rid, {"email": "b@example.com", "wrapped": SEALED})
        self.acc.room_leave(b, rid)
        self.assertEqual(self.acc.rooms_list(b)[1]["rooms"], [])
        with patch.object(acc, "ROOM_MAX_MSGS", 3):
            for _ in range(5):
                self.acc.room_post(a, rid, {"kind": "user", "body": SEALED})
            self.assertEqual(len(self.acc.rooms_feed(a, 0)[1]["msgs"]), 3)
        with self.assertRaises(acc.ApiError) as e:
            self.acc.room_post(a, rid, {"kind": "user", "body": "x" * (acc.ROOM_MAX_BODY + 1)})
        self.assertEqual(e.exception.status, 400)
        with self.assertRaises(acc.ApiError):
            self.acc.room_close(b, rid)
        self.acc.room_close(a, rid)
        for table in ("rooms", "room_members", "room_msgs"):
            self.assertEqual(self.store.q(f"SELECT COUNT(*) AS n FROM {table}")[0]["n"], 0, table)

    def test_delete_account_removes_hosted_rooms(self):
        a, b = self.member("a@example.com"), self.member("b@example.com")
        rid = self.room(a)
        self.acc.room_invite(a, rid, {"email": "b@example.com", "wrapped": SEALED})
        self.acc.room_post(b, rid, {"kind": "user", "body": SEALED})
        import account as client
        self.acc.delete("1.1.1.1", a, {"auth": client.auth_key("a@example.com", "pass-word-123")})
        self.assertEqual(self.acc.rooms_list(b)[1]["rooms"], [])
        self.assertEqual(self.store.q("SELECT COUNT(*) AS n FROM room_msgs")[0]["n"], 0)

    def test_room_files_are_held_briefly(self):
        a, b, c = self.member("a@example.com"), self.member("b@example.com"), self.member("c@example.com")
        rid = self.room(a)
        self.acc.room_invite(a, rid, {"email": "b@example.com", "wrapped": SEALED})
        fid = self.acc.room_file_put(b, rid, {"body": "f" * 1000})[1]["id"]
        with self.assertRaises(acc.ApiError) as e:
            self.acc.room_file_get(c, rid, fid)                       # 밖의 사람은 못 받는다
        self.assertEqual(e.exception.status, 404)
        with self.assertRaises(acc.ApiError):
            self.acc.room_file_put(c, rid, {"body": "f" * 1000})
        self.assertEqual(self.acc.room_file_get(a, rid, fid)[1]["body"], "f" * 1000)   # 호스트가 받으면 모두 받음 → 지움
        with self.assertRaises(acc.ApiError) as e:
            self.acc.room_file_get(b, rid, fid)
        self.assertEqual(e.exception.status, 404)
        with self.assertRaises(acc.ApiError) as e:
            self.acc.room_file_put(b, rid, {"body": "x" * (acc.ROOM_FILE_MAX + 1)})
        self.assertEqual(e.exception.status, 400)
        with patch.object(acc, "ROOM_FILE_ROOM_BYTES", 1500):
            self.acc.room_file_put(b, rid, {"body": "g" * 1000})
            with self.assertRaises(acc.ApiError) as e:
                self.acc.room_file_put(b, rid, {"body": "h" * 1000})  # 공간마다 받지 않은 파일 합계 상한
            self.assertEqual(e.exception.status, 413)
        with patch.object(acc, "ROOM_FILE_TOTAL_BYTES", 1500):
            with self.assertRaises(acc.ApiError) as e:
                self.acc.room_file_put(a, rid, {"body": "h" * 1000})  # 서버 전체 상한
            self.assertEqual(e.exception.status, 507)
        with patch.object(acc.Accounts, "_disk_free", lambda self_: acc.DISK_RESERVE):
            with self.assertRaises(acc.ApiError) as e:
                self.acc.room_file_put(a, rid, {"body": "h" * 1000})  # 디스크 여유가 모자라면 받지 않는다
            self.assertEqual(e.exception.status, 507)
        self.clock[0] += acc.ROOM_FILE_DAYS * 86400 + 1                # 7일이 지나면 지운다
        self.acc.room_file_put(a, rid, {"body": "n" * 100})
        self.assertEqual(self.store.q("SELECT COUNT(*) AS n FROM room_files")[0]["n"], 1)
        self.acc.room_close(a, rid)                                    # 공간을 닫으면 모두 지운다
        self.assertEqual(self.store.q("SELECT COUNT(*) AS n FROM room_files")[0]["n"], 0)
        self.assertEqual(self.store.q("SELECT COUNT(*) AS n FROM room_file_seen")[0]["n"], 0)

    def test_shared_drive_versions_caps_and_cleanup(self):
        a, b, c = self.member("a@example.com"), self.member("b@example.com"), self.member("c@example.com")
        rid = self.room(a)
        self.acc.room_invite(a, rid, {"email": "b@example.com", "wrapped": SEALED})
        e1, e2 = "a" * 43, "b" * 43
        s1 = self.acc.drive_put(b, rid, {"entry": e1, "base": 0, "meta": SEALED, "body": "x" * 100})[1]["seq"]
        with self.assertRaises(acc.ApiError) as e:
            self.acc.drive_put(a, rid, {"entry": e1, "base": 0, "meta": SEALED, "body": "y" * 100})   # 새 파일인 줄 알았다
        self.assertEqual((e.exception.status, e.exception.extra), (409, {"seq": s1}))
        s2 = self.acc.drive_put(a, rid, {"entry": e1, "base": s1, "meta": SEALED, "body": "y" * 100})[1]["seq"]
        self.assertGreater(s2, s1)
        self.assertEqual(self.acc.drive_get(b, rid, e1)[1], {"seq": s2, "body": "y" * 100})
        s3 = self.acc.drive_put(b, rid, {"entry": e1, "base": s2, "meta": SEALED})[1]["seq"]     # 지우기
        with self.assertRaises(acc.ApiError) as e:
            self.acc.drive_get(a, rid, e1)
        self.assertEqual(e.exception.status, 404)
        listed = self.acc.drive_list(a, rid, 0)[1]
        self.assertEqual([(x["entry"], x["seq"], x["deleted"]) for x in listed["entries"]], [(e1, s3, True)])
        self.assertEqual(listed["used"], len(SEALED))           # 2.9.7: 지운 기록의 meta도 사용량에 센다
        self.assertEqual(listed["entries"][0]["by"], "b@example.com")   # 서버가 확인한 올린 사람
        self.assertEqual(self.acc.drive_list(a, rid, s3)[1]["entries"], [])
        for who, call in ((c, lambda u: self.acc.drive_list(u, rid, 0)), (c, lambda u: self.acc.drive_get(u, rid, e1)),
                          (c, lambda u: self.acc.drive_put(u, rid, {"entry": e2, "base": 0, "meta": SEALED, "body": "z" * 20}))):
            with self.assertRaises(acc.ApiError) as e:
                call(who)                                                 # 밖의 사람은 보지도 쓰지도 못한다
            self.assertEqual(e.exception.status, 404)
        for bad in ({"entry": "../x", "base": 0, "meta": SEALED}, {"entry": e2, "base": -1, "meta": SEALED},
                    {"entry": e2, "base": "0", "meta": SEALED}, {"entry": e2, "base": 0, "meta": SEALED, "body": "x" * 3}):
            with self.assertRaises(acc.ApiError) as e:
                self.acc.drive_put(a, rid, bad)
            self.assertEqual(e.exception.status, 400)
        with patch.object(acc, "HOST_DRIVE_BYTES", 150 + 2 * len(SEALED)):      # 2.9.7: meta도 센다
            self.acc.drive_put(a, rid, {"entry": e2, "base": 0, "meta": SEALED, "body": "z" * 100})
            with self.assertRaises(acc.ApiError) as e:
                self.acc.drive_put(a, rid, {"entry": "c" * 43, "base": 0, "meta": SEALED, "body": "z" * 100})
            self.assertEqual(e.exception.status, 413)
            s = self.acc.drive_list(a, rid, 0)[1]["entries"][-1]["seq"]
            self.acc.drive_put(a, rid, {"entry": e2, "base": s, "meta": SEALED, "body": "w" * 120})   # 바꾸기는 차이만 센다
        with patch.object(acc, "ROOM_DRIVE_TOTAL", 10):
            with self.assertRaises(acc.ApiError) as e:
                self.acc.drive_put(a, rid, {"entry": "d" * 43, "base": 0, "meta": SEALED, "body": "z" * 100})
            self.assertEqual(e.exception.status, 507)
        with patch.object(acc.Accounts, "_disk_free", lambda self_: acc.DISK_RESERVE):
            with self.assertRaises(acc.ApiError) as e:
                self.acc.drive_put(a, rid, {"entry": "d" * 43, "base": 0, "meta": SEALED, "body": "z" * 100})
            self.assertEqual(e.exception.status, 507)
        with patch.object(acc, "ROOM_DRIVE_ENTRIES", 2):
            with self.assertRaises(acc.ApiError) as e:
                self.acc.drive_put(a, rid, {"entry": "f" * 43, "base": 0, "meta": SEALED})
            self.assertEqual(e.exception.status, 413)
        with patch.object(acc, "HOST_DRIVE_BYTES", 10):                    # 참가자가 올려도 호스트 몫으로 센다
            with self.assertRaises(acc.ApiError) as e:
                self.acc.drive_put(b, rid, {"entry": "g" * 43, "base": 0, "meta": SEALED, "body": "z" * 100})
            self.assertEqual(e.exception.status, 413)
        with self.assertRaises(acc.ApiError) as e:                         # 2.9.7: 알림(system)은 호스트만
            self.acc.room_post(b, rid, {"kind": "system", "body": SEALED})
        self.assertEqual(e.exception.status, 403)
        self.acc.room_post(a, rid, {"kind": "system", "body": SEALED})
        self.acc.room_close(a, rid)                                        # 공간을 닫으면 드라이브도 지운다
        self.assertEqual(self.store.q("SELECT COUNT(*) AS n FROM room_drive")[0]["n"], 0)

    def test_drive_host_limit(self):
        """드라이브 용량은 호스트 계정 기준: 호스트가 연 모든 공간을 합쳐 200MB(누가 올렸든). 바꾸기는 차이만 센다."""
        self.assertEqual(acc.HOST_DRIVE_BYTES, 200 * 1024 * 1024)
        self.assertFalse(hasattr(acc, "ROOM_DRIVE_BYTES") or hasattr(acc, "USER_DRIVE_BYTES"))
        a, b = self.member("a@example.com"), self.member("b@example.com")
        r1, r2 = self.room(a), self.room(a, "room-id-2222222222")
        rb = self.room(b, "room-id-3333333333")
        self.acc.room_invite(a, r1, {"email": "b@example.com", "wrapped": SEALED})

        def put(who, rid, name, base, n):
            body = {"entry": name * 43, "base": base, "meta": SEALED}
            if n:
                body["body"] = "x" * (n - len(SEALED))
            return self.acc.drive_put(who, rid, body)[1]["seq"]

        def refused(*args):
            with self.assertRaises(acc.ApiError) as e:
                put(*args)
            self.assertEqual(e.exception.status, 413)
            self.assertIn("호스트 계정 기준", e.exception.message)
            return e.exception.message
        with patch.object(acc, "HOST_DRIVE_BYTES", 1000):
            s1 = put(a, r1, "a", 0, 500)
            put(a, r2, "b", 0, 400)
            self.assertIn("내가 연 공간들", refused(a, r2, "c", 0, 101))     # 호스트가 연 모든 공간을 합쳐 센다
            self.assertIn("호스트가 연 공간들", refused(b, r1, "c", 0, 101))  # 참가자가 올려도 호스트 몫
            put(b, rb, "c", 0, 1000)                       # 참가자 자신이 연 공간은 그 사람 몫으로 따로
            s1 = put(a, r1, "a", s1, 600)                  # 바꾸기는 차이만 센다(900 → 1000)
            refused(a, r1, "a", s1, 601)
            refused(b, r1, "a", s1, 601)
            s1 = put(b, r1, "a", s1, 600)                  # 남의 파일을 같은 크기로 바꾸는 것은 된다(합계 그대로)
            put(b, r1, "a", s1, 0)                         # 지우기는 된다
            l = self.acc.drive_list(b, r1, 0)[1]
            self.assertEqual((l["used"], l["cap"]), (400 + len(SEALED), 1000))   # 목록의 사용량도 호스트 합계
        with patch.object(acc, "HOST_DRIVE_BYTES", 100):   # 상한을 내려도 있던 파일은 남고, 더 올리지만 못 한다
            refused(a, r1, "e", 0, 100)
            self.assertEqual(self.acc.drive_get(a, r2, "b" * 43)[1]["body"], "x" * (400 - len(SEALED)))

    def test_http_routes(self):
        server = ThreadingHTTPServer(("127.0.0.1", 0), acc.make_handler(self.acc))
        threading.Thread(target=server.serve_forever, daemon=True).start()
        base = f"http://127.0.0.1:{server.server_address[1]}/api/account/"

        def call(path, body=None, token=None, raw=None):
            data = raw if raw is not None else (json.dumps(body).encode() if body is not None else None)
            req = urllib.request.Request(base + path, data=data, method="POST" if data is not None else "GET")
            if data is not None:
                req.add_header("Content-Type", "application/json")
            if token:
                req.add_header("Authorization", "Bearer " + token)
            try:
                with urllib.request.urlopen(req) as r:
                    return r.status, json.loads(r.read())
            except urllib.error.HTTPError as e:
                return e.code, json.loads(e.read())
        try:
            a, b = self.member("a@example.com"), self.member("b@example.com")
            rid = "http-room-0123456789"
            self.assertEqual(call("rooms/create", {"id": rid, "meta": SEALED, "wrapped": SEALED}, a)[0], 200)
            self.assertEqual(call(f"rooms/{rid}/invite", {"email": "b@example.com", "wrapped": SEALED}, a)[0], 200)
            big = "y" * 100_000                                    # 방 메시지는 4KB보다 커도 된다
            status, res = call(f"rooms/{rid}/post", {"kind": "user", "body": big}, b)
            self.assertEqual(status, 200, res)
            feed = call(f"rooms/feed?after={res['id'] - 1}", token=a)[1]
            self.assertEqual([m["body"] for m in feed["msgs"]], [big])
            self.assertEqual(call(f"rooms/feed?after={res['id']}", token=a)[1]["msgs"], [])
            self.assertEqual(call("rooms/feed?after=abc", token=a)[0], 200)
            self.assertEqual(call("rooms/feed?after=-5&serve=" + ",".join([rid] * 50), token=a)[0], 200)
            self.assertEqual(call("rooms/feed?after=99999999999999999999999", token=a)[0], 200)
            self.assertEqual(len(call("rooms", token=b)[1]["rooms"]), 1)
            self.assertEqual(call(f"rooms/{rid}/post", raw=b"x" * 50_000)[0], 401)
            status, res = call(f"rooms/{rid}/file", {"body": "z" * 2_000_000}, b)       # 파일은 2MB 암호문도
            self.assertEqual(status, 200, res)
            status, got = call(f"rooms/{rid}/file/{res['id']}", token=a)
            self.assertEqual((status, len(got["body"])), (200, 2_000_000))
            self.assertEqual(call(f"rooms/{rid}/file/{res['id']}", token=b)[0], 404)  # 모두 받아 지웠다
            self.assertEqual(call(f"rooms/{rid}/file/abc", token=a)[0], 404)
            self.assertEqual(call(f"rooms/{rid}/file", raw=b"x" * 50_000)[0], 401)
            entry = "e" * 43                                       # 2.9.6 공유 드라이브
            status, res = call(f"rooms/{rid}/drive", {"entry": entry, "base": 0, "meta": SEALED, "body": "d" * 3_000_000}, b)
            self.assertEqual(status, 200, res)
            status, lst = call(f"rooms/{rid}/drive?after=0", token=a)
            self.assertEqual((status, [e["entry"] for e in lst["entries"]]), (200, [entry]))
            status, got = call(f"rooms/{rid}/drive/{entry}", token=a)
            self.assertEqual((status, got["seq"], len(got["body"])), (200, res["seq"], 3_000_000))
            status, err = call(f"rooms/{rid}/drive", {"entry": entry, "base": 0, "meta": SEALED, "body": "x" * 100}, a)
            self.assertEqual((status, err["seq"]), (409, res["seq"]))          # 알던 버전이 아니다
            self.assertEqual(call(f"rooms/{rid}/drive?after=abc", token=a)[0], 200)
            self.assertEqual(call(f"rooms/{rid}/drive/bad!", token=a)[0], 404)
            self.assertEqual(call(f"rooms/{rid}/drive", raw=b"x" * 50_000)[0], 401)
            feed = call("rooms/feed?after=0", token=a)[1]
            self.assertEqual(feed["rooms"][rid]["drive"], res["seq"])
            self.assertEqual(call(f"rooms/{rid}/close", {}, b)[0], 403)
            self.assertEqual(call(f"rooms/{rid}/nope", {}, a)[0], 404)
            self.assertEqual(call(f"rooms/{rid}/close", {}, a)[0], 200)
        finally:
            server.shutdown()
            server.server_close()


def storage_new_thread():
    import storage
    return storage.new_thread()["id"]


class RoomFlowTests(unittest.TestCase):
    """앱(main.Bridge)부터 실제 회원 서버(로컬 HTTP)까지. 두 회원이 한 기기에서 번갈아 로그인한다."""

    def setUp(self):
        import account
        import rooms
        import ui_harness
        from support import isolated_app_dir, preserved_hooks

        self.saved_env = {k: os.environ.get(k) for k in ("APPDATA", "POSTECH_CHAT_SECRETS")}
        self.hooks = preserved_hooks()
        self.hooks.__enter__()
        self.isolation = isolated_app_dir()
        data_dir = self.isolation.__enter__()
        self.tmp = tempfile.TemporaryDirectory()
        import main
        import storage
        self.patches = [patch.dict(acc.SCRYPT, FAST), patch.dict(e2e.SCRYPT, FAST),
                        patch.object(storage, "SESSIONS_DIR", Path(data_dir) / "sessions"),   # 공간 폴더도 임시 폴더에
                        patch.object(rooms.RoomHub, "start", lambda self: None),   # 동기화는 시험이 직접 부른다
                        patch.object(main.Agent, "run", lambda *a, **k: "답했습니다"),   # 실제 API는 부르지 않는다
                        patch("room_drive.SETTLE", 0)]                    # 방금 쓴 파일도 바로 올린다
        for p in self.patches:
            p.start()
        acc._DUMMY = None
        self.store = acc.Store(os.path.join(self.tmp.name, "a.sqlite3"))
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), acc.make_handler(acc.Accounts(self.store)))
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.base = patch.object(account, "BASE_URL", f"http://127.0.0.1:{self.server.server_address[1]}/api/account/")
        self.base.start()
        self.bridge, self.events = ui_harness.make_bridge(data_dir)
        self.bridge.save_settings({"api_key": "test-key"})

    def tearDown(self):
        end = time.time() + 5
        while self.bridge._chat_runs and time.time() < end:
            time.sleep(0.05)
        if self.bridge._rooms_hub is not None:   # 늦게 끝나는 답 보내기 등이 다음 시험의 상태를 건드리지 않게
            self.bridge._rooms_hub.closed = True
        self.base.stop()
        self.server.shutdown()
        self.server.server_close()
        self.bridge._events.stop()
        self.bridge._mcp.shutdown()
        for p in self.patches:
            p.stop()
        self.store.con.close()
        self.tmp.cleanup()
        for k, v in self.saved_env.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
        self.isolation.__exit__(None, None, None)
        self.hooks.__exit__(None, None, None)

    def auth(self, action, email):
        r = self.bridge.account_auth(action, email, "pass-word-123")
        self.assertTrue(r["ok"], r)
        return r

    def wait(self, cond, timeout=10):
        end = time.time() + timeout
        while time.time() < end:
            if cond():
                return True
            time.sleep(0.05)
        self.fail("기다리던 일이 일어나지 않았습니다")

    def test_each_member_runs_their_own_agent(self):
        import agent
        import main
        import storage

        self.auth("signup", "b@example.com")
        self.auth("logout", "")
        self.auth("signup", "a@example.com")
        storage.save_profile("# 사용자 정보\n- 호스트의 비밀 프로젝트: 블루버드")
        made = self.bridge.room_create("졸업 프로젝트", "b@example.com, nobody@example.com")
        self.assertTrue(made["ok"], made)
        self.assertIn("nobody@example.com", made["errors"][0])
        host_thread = made["thread_id"]
        t = storage.load_thread(host_thread)
        self.assertEqual((t["title"], t["room"]["role"], t["workspace_mode"]), ("👥 졸업 프로젝트", "host", "session"))
        self.assertEqual(t["messages"][0]["role"], "room")
        raw = sqlite3.connect(os.path.join(self.tmp.name, "a.sqlite3"))
        stored = " ".join(r[0] for r in raw.execute("SELECT meta FROM rooms")) + " ".join(
            r[0] for r in raw.execute("SELECT body FROM room_msgs"))
        raw.close()
        self.assertNotIn("졸업", stored)                    # 서버에는 이름도 암호문으로

        # 참가자 b: 초대받은 공간이 대화로 생기고, 메시지를 보내면 b의 에이전트(b의 API 키)가 답한다
        self.as_("b@example.com")
        storage.save_profile("# 사용자 정보\n- b의 비밀: 레드윙")
        hub = self.bridge._rooms()
        hub.sync()
        listed = self.bridge.rooms_status()["rooms"]
        self.assertEqual([(r["title"], r["role"], r["host"]) for r in listed], [("졸업 프로젝트", "member", "a@example.com")])
        member_thread = listed[0]["thread_id"]
        self.assertIn("공용 작업 공간 '졸업 프로젝트'을 열었습니다", storage.load_thread(member_thread)["messages"][0]["content"])
        self.assertTrue(any(e.get("type") == "room_invited" for e in self.events))
        seen = {}

        def fake_run(self_, history, task, forced=None, attached=()):
            self_._prepare_context(task)
            seen.update(agent=self_, task=task, context=list(self_.context_blocks), history=list(history))
            return "1) 결측치 처리 2) 정규화 — pandas로 하면 됩니다."
        self.bridge._config["permission"] = "auto_all"    # 모든 작업 자동 허용이어도 공간에서는 묻는다
        with patch.object(main.Agent, "run", fake_run):
            r = self.bridge.send(member_thread, "데이터 전처리 계획 세워 줘", True)   # 보내기도 공간으로 간다
            self.assertTrue(r["ok"], r)
            self.assertEqual(r["message"]["room_from"], "b@example.com")
            self.wait(lambda: self.answered(member_thread) and self.answered(member_thread)[-1].get("room_msg"))
        ag = seen["agent"]
        self.assertIn("b@example.com의 메시지]\n데이터 전처리 계획 세워 줘", seen["task"])
        self.assertTrue(ag.shared_room)
        self.assertEqual((ag.browser, ag.mcp, ag.paper, ag.desktop, ag.share_threads), (None, None, None, None, False))
        self.assertTrue(storage.is_session_dir(str(ag.workspace)))
        self.assertEqual(len(seen["context"]), 1)
        self.assertIn("당신은 b@example.com의 에이전트", seen["context"][0])
        self.assertNotIn("레드윙", " ".join(seen["context"]))
        with self.assertRaises(agent.ToolError):
            ag._tool_recall("비밀")
        with self.assertRaises(agent.ToolError):
            ag._tool_paper_read(paper="p1")
        self.assertFalse(self.bridge._confirm(member_thread, "run", "명령", "ls ~", lambda: False, set(), strict=True))
        self.assertTrue(self.bridge._confirm(member_thread, "run", "명령", "ls", lambda: False, set(), strict=False))

        # 호스트 a: b의 메시지와 b의 에이전트 답이 보이고, a의 에이전트(a의 크레딧)는 돌지 않는다
        self.as_("a@example.com")
        mine = []
        with patch.object(main.Agent, "run", lambda *a, **k: mine.append(1) or "x"):
            hub.sync()
            time.sleep(0.3)
        self.assertEqual(mine, [])
        host_msgs = storage.load_thread(host_thread)["messages"]
        self.assertEqual([(m["role"], m.get("room_from")) for m in host_msgs],
                         [("room", "a@example.com"), ("user", "b@example.com"), ("assistant", "b@example.com")])
        self.assertIn("pandas", host_msgs[-1]["content"])

        # a가 이어서 말하면 a의 에이전트가 답하고, 히스토리에 b와 b의 에이전트가 이름과 함께 있다
        seen.clear()
        with patch.object(main.Agent, "run", fake_run):
            self.assertTrue(self.bridge.room_post(host_thread, "좋아, 코드로 짜 줘")["ok"])
            self.wait(lambda: self.answered(host_thread)[-1].get("room_msg") and not self.answered(host_thread)[-1].get("room_from"))
        history = seen["agent"]._format_history(seen["history"]) if hasattr(seen["agent"], "_format_history") else ""
        self.assertIn("당신은 a@example.com의 에이전트", seen["context"][0])
        self.assertNotIn("블루버드", " ".join(seen["context"]))
        if history:
            self.assertIn("b@example.com의 에이전트", str(history))
        self.as_("b@example.com")
        hub.sync()
        last = self.answered(member_thread)[-1]
        self.assertEqual(last["room_from"], "a@example.com")

        # 호스트가 b를 내보내면 b의 대화는 읽기 전용으로 남는다
        self.as_("a@example.com")
        hub.sync()
        rid = storage.load_thread(host_thread)["room"]["id"]
        self.assertTrue(self.bridge.room_action(rid, "remove", "b@example.com")["ok"])
        self.as_("b@example.com")
        hub.sync()
        self.assertTrue(storage.load_thread(member_thread)["room"]["closed"])
        self.assertFalse(self.bridge.room_post(member_thread, "아직 있나요?")["ok"])

    # ---- 오류·경계 상황 ----

    def as_(self, email):
        self.wait(lambda: not self.bridge._chat_runs)     # 에이전트가 일하는 중에 계정을 바꾸지 않는다
        self.auth("logout", "")
        self.auth("login", email)

    def make_room(self):
        """a(호스트)·b(참가자)의 공간. b가 메시지를 하나 보내 b의 에이전트가 답한 뒤 a로 돌아온다(아직 a는 동기화하지 않음)."""
        self.auth("signup", "b@example.com")
        self.auth("logout", "")
        self.auth("signup", "a@example.com")
        made = self.bridge.room_create("팀", "b@example.com")
        self.assertTrue(made["ok"], made)
        self.as_("b@example.com")
        hub = self.bridge._rooms()
        hub.sync()
        member_thread = self.bridge.rooms_status()["rooms"][0]["thread_id"]
        self.run_mine(member_thread, "첫 요청")
        self.as_("a@example.com")
        return made["room"], made["thread_id"], member_thread, hub

    def answered(self, thread_id):
        import storage
        return [m for m in storage.load_thread(thread_id)["messages"] if m["role"] == "assistant"]

    def run_mine(self, thread_id, text, answer="답했습니다"):
        """지금 계정으로 공간에 보내고, 내 에이전트의 답이 공간에 올라갈 때까지 기다린다. 에이전트가 받은 task 목록."""
        import main
        tasks = []

        def fake_run(self_, history, task, forced=None, attached=()):
            tasks.append(task)
            return answer
        before = len(self.answered(thread_id))
        with patch.object(main.Agent, "run", fake_run):
            r = self.bridge.room_post(thread_id, text)
            self.assertTrue(r["ok"], r)
            self.wait(lambda: len(self.answered(thread_id)) > before and self.answered(thread_id)[-1].get("room_msg"))
            self.wait(lambda: thread_id not in self.bridge._chat_runs)
        return tasks

    def sync_counting(self, hub):
        """동기화만 하고, 그 사이 이 기기의 에이전트가 돈 횟수."""
        import main
        tasks = []
        with patch.object(main.Agent, "run", lambda self_, h, task, *a, **k: tasks.append(task) or "x"):
            hub.sync()
            time.sleep(0.3)
            self.wait(lambda: not self.bridge._chat_runs)
        return tasks

    def test_others_messages_and_new_devices_do_not_run_my_agent(self):
        import json as _json
        import storage
        rid, host_thread, member_thread, hub = self.make_room()
        self.assertEqual(self.sync_counting(hub), [])               # b의 메시지는 b의 에이전트가 답했다
        self.assertTrue(self.bridge.rooms_status()["rooms"][0]["runs_here"])
        # 같은 기기에서 이 계정의 상태가 없어졌다(처음 쓰는 것과 같다): 다시 받아도 돌지 않는다
        self.as_("b@example.com")
        path = storage.APP_DIR / "rooms.json"
        whole = _json.loads(path.read_text(encoding="utf-8"))
        whole["accounts"] = {}
        path.write_text(_json.dumps(whole), encoding="utf-8")
        self.bridge._rooms_hub = None
        hub = self.bridge._rooms()
        self.assertEqual(self.sync_counting(hub), [])
        # 공간 대화를 이 기기에서 지웠다: 다시 만들어 기록을 받아 오되, 다시 답하지 않는다
        tid = hub._load()["threads"][rid]
        storage.delete_thread(tid)
        hub._ticks = 0
        self.assertEqual(self.sync_counting(hub), [])
        new_tid = hub._load()["threads"][rid]
        self.assertNotEqual(new_tid, tid)
        msgs = storage.load_thread(new_tid)["messages"]
        self.assertEqual([m["content"] for m in msgs if m["role"] == "user"], ["첫 요청"])
        self.assertEqual(len([m for m in msgs if m["role"] == "assistant"]), 1)

    def test_people_chat_does_not_run_agents(self):
        """2.9.9: '일반 메시지'를 켜고 보내면 사람끼리의 대화 — 누구의 에이전트도 답하지 않고, 에이전트에게는 요청이 아닌 맥락으로만."""
        import main
        import storage
        from agent import Agent
        rid, host_thread, member_thread, hub = self.make_room()
        hub.sync()
        tasks = []
        with patch.object(main.Agent, "run", lambda self_, h, task, *a, **k: tasks.append(task) or "x"), \
                patch.object(self.bridge, "_api_key", return_value=""):    # 일반 메시지는 키가 없어도 보낸다
            r = self.bridge.room_post(host_thread, "회의는 3시에 할까요?", [], True)
            self.assertTrue(r["ok"], r)
            time.sleep(0.5)
        self.assertEqual(tasks, [])
        self.assertTrue(r["message"]["room_chat"])
        self.assertEqual(hub._load()["pending"], {})
        # 받는 쪽(b)에도 일반 메시지로, b의 에이전트도 돌지 않는다
        self.as_("b@example.com")
        pushed = []
        real_push = self.bridge._push
        with patch.object(self.bridge, "_push", lambda ev: (pushed.append(ev), real_push(ev))):
            self.assertEqual(self.sync_counting(hub), [])
        chats = [e for e in pushed if e.get("type") == "room_chat"]   # 받는 사람 화면에 알림
        self.assertEqual(len(chats), 1, pushed)
        self.assertEqual((chats[0]["from"], chats[0]["text"]), ("a@example.com", "회의는 3시에 할까요?"))
        got = [m for m in storage.load_thread(member_thread)["messages"] if m.get("content") == "회의는 3시에 할까요?"]
        self.assertEqual(len(got), 1)
        self.assertTrue(got[0]["room_chat"])
        self.assertEqual(got[0]["room_from"], "a@example.com")
        # 에이전트에게는 '참가자끼리 나눈 대화'로 보인다(요청이 아님)
        agent = Agent(api_key="k", workspace="", agent_mode=False, max_steps=1, history_messages=20, on_status=print,
                      on_tool=print, confirm=lambda *a: False, cancelled=lambda: False)
        prompt = agent._format_history(storage.load_thread(member_thread)["messages"])
        self.assertIn("(참가자끼리 나눈 대화, 에이전트에게 한 요청 아님) a@example.com: 회의는 3시에 할까요?", prompt)

    def test_inflight_messages_survive_app_restart(self):
        rid, host_thread, _, hub = self.make_room()
        hub.sync()
        with patch.object(self.bridge, "_room_run", return_value={"ok": True}) as started:   # 시작했는데 답하기 전에 앱이 꺼졌다
            self.assertTrue(self.bridge.room_post(host_thread, "남은 일")["ok"])
            self.wait(lambda: started.called)
        self.assertTrue(hub._load()["inflight"].get(rid))
        self.bridge._rooms_hub = None
        hub = self.bridge._rooms()
        tasks = self.sync_counting(hub)
        self.assertEqual(len(tasks), 1, tasks)
        self.assertIn("남은 일", tasks[0])
        self.assertEqual(hub._load()["inflight"], {})
        self.assertEqual(hub._load()["pending"], {})

    def test_my_key_is_needed_and_failed_start_tells_the_room(self):
        import storage
        rid, host_thread, member_thread, hub = self.make_room()
        hub.sync()
        with patch.object(self.bridge, "_api_needed", return_value=True), patch.object(self.bridge, "_api_key", return_value=""):
            r = self.bridge.room_post(host_thread, "키 없이")
        self.assertFalse(r["ok"])
        self.assertTrue(r.get("need_key"))                          # 내 메시지는 내 API 키로: 보내기 전에 알린다
        self.assertNotIn("키 없이", [m["content"] for m in storage.load_thread(host_thread)["messages"]])
        with patch.object(self.bridge, "_room_run", return_value={"ok": False, "error": "모델 오류"}):
            self.assertTrue(self.bridge.room_post(host_thread, "해 줘")["ok"])
            self.wait(lambda: "모델 오류" in storage.load_thread(host_thread)["messages"][-1]["content"])
        self.as_("b@example.com")
        hub.sync()
        last = storage.load_thread(member_thread)["messages"][-1]
        self.assertEqual(last["role"], "room")
        self.assertIn("a@example.com의 에이전트가 시작하지 못했습니다", last["content"])
        self.assertNotIn("모델 오류", last["content"])                # 자세한 오류는 본인에게만

    def test_huge_answer_and_broken_messages(self):
        rid, host_thread, member_thread, hub = self.make_room()
        raw = sqlite3.connect(os.path.join(self.tmp.name, "a.sqlite3"))
        raw.execute("INSERT INTO room_msgs(room, sender_email, kind, body, size, created) VALUES(?,?,?,?,?,?)",
                    (rid, "b@example.com", "user", "{not json", 9, int(time.time())))
        raw.commit()
        raw.close()
        hub.sync()
        big = "가나다라마바사 " * 60_000                      # 48만 자: 서버 상한(256KB 암호문)에 맞게 줄여서 보낸다
        self.run_mine(host_thread, "길게", big)
        self.as_("b@example.com")
        hub.sync()
        got = self.answered(member_thread)
        self.assertEqual(len(got), 2)
        self.assertIn("줄였습니다", got[-1]["content"])
        self.assertEqual(got[-1]["room_from"], "a@example.com")
        self.assertEqual(len(self.run_mine(member_thread, "다음")), 1)   # 깨진 글 하나로 멈추지 않는다

    def test_post_errors(self):
        rid, host_thread, member_thread, hub = self.make_room()
        self.assertFalse(self.bridge.room_post(host_thread, "   ")["ok"])
        r = self.bridge.room_post(host_thread, "x" * 20_001)
        self.assertIn("너무 깁니다", r["error"])
        self.assertTrue(self.bridge.room_action(rid, "close")["ok"])
        r = self.bridge.room_post(host_thread, "아직?")
        self.assertFalse(r["ok"])
        self.as_("b@example.com")
        hub.sync()
        r = self.bridge.room_post(member_thread, "아직?")
        self.assertFalse(r["ok"])
        self.assertIn("닫혔", r["error"])
        self.assertEqual(self.bridge.rooms_status()["rooms"], [])
        self.auth("logout", "")
        self.assertFalse(self.bridge.room_post(member_thread, "로그아웃")["ok"])
        self.assertFalse(self.bridge.room_create("x", "")["ok"])

    def test_invite_errors_and_member_limits(self):
        rid, host_thread, _, hub = self.make_room()
        r = self.bridge.room_invite(rid, "a@example.com; B@example.com\nnobody@example.com , ,")
        self.assertTrue(r["ok"], r)
        self.assertEqual(len(r["errors"]), 1)                     # 나 자신·이미 있는 사람은 조용히, 없는 회원만 실패
        self.assertIn("nobody@example.com", r["errors"][0])
        self.as_("b@example.com")
        hub.sync()
        r = self.bridge.room_invite(rid, "a@example.com")
        self.assertFalse(r["ok"])                                  # 참가자는 초대하지 못한다
        self.assertFalse(self.bridge.room_action(rid, "close")["ok"])
        self.assertFalse(self.bridge.room_action(rid, "run_here")["ok"])   # 2.9.5: 기기 넘겨받기가 없다(각자 자기 기기)
        self.assertFalse(self.bridge.room_action(rid, "explode")["ok"])

    def test_late_invite_tells_everyone_history_is_visible(self):
        """2.9.10 (사용자 결정 a): 나중에 초대해도 지난 기록을 보여 주고, 그 사실을 공간에 알린다."""
        import rooms
        import storage
        self.auth("logout", "")
        self.auth("signup", "c@example.com")
        self.auth("logout", "")
        rid, host_thread, member_thread, hub = self.make_room()
        r = self.bridge.room_invite(rid, "c@example.com")
        self.assertTrue(r["ok"], r)
        hub.sync()
        notes = [m["content"] for m in storage.load_thread(host_thread)["messages"] if m["role"] == "room"]
        self.assertTrue(any("c@example.com님을 초대했습니다" in n and rooms.HISTORY_NOTE in n for n in notes), notes)
        self.as_("c@example.com")
        hub.sync()
        tid = [x for x in self.bridge.rooms_status()["rooms"] if x["id"] == rid][0]["thread_id"]
        msgs = storage.load_thread(tid)["messages"]
        self.assertIn("첫 요청", [m["content"] for m in msgs if m["role"] == "user"])   # 지난 기록도 받는다

    def test_strict_confirm_times_out(self):
        import main
        import storage
        rid, host_thread, _, hub = self.make_room()
        hub.sync()
        told = []
        with patch.object(main, "ROOM_CONFIRM_SECONDS", 0.3), patch.object(hub, "notice", lambda t, text: told.append(text)):
            start = time.time()
            self.assertFalse(self.bridge._confirm(host_thread, "run", "명령", "rm -rf ~", lambda: True, set(), strict=True))
            self.assertLess(time.time() - start, 3)
        self.assertEqual(told, [])                                  # 무엇을 하려는지는 다른 참가자에게 알리지 않는다
        self.assertIn("승인 요청에", storage.load_thread(host_thread)["messages"][-1]["content"])
        self.assertTrue(any(e.get("type") == "confirm_expired" for e in self.events))

    def test_room_agent_skills_and_context(self):
        import agent
        import storage
        rid, host_thread, _, hub = self.make_room()
        skill_dir = storage.USER_SKILLS_DIR / "my-secret"
        skill_dir.mkdir(parents=True, exist_ok=True)
        (skill_dir / "SKILL.md").write_text("---\nname: my-secret\ndescription: 비밀 절차\n---\n집 주소는 …", encoding="utf-8")
        self.assertTrue(any(s.source == "사용자" for s in agent.discover_skills(None).values()))
        seen = {}
        import main

        def fake_run(self_, history, task, forced=None, attached=()):
            seen["skills"] = {k: v.source for k, v in self_.skills.items()}
            return "ok"
        hub.sync()
        with patch.object(main.Agent, "run", fake_run):
            self.assertTrue(self.bridge.room_post(host_thread, "스킬")["ok"])
            self.wait(lambda: "skills" in seen)
        self.assertNotIn("my-secret", seen["skills"])
        self.assertTrue(all(src == "내장" for src in seen["skills"].values()))

    def test_features_refresh_right_after_app_update(self):
        import account
        self.auth("signup", "a@example.com")
        acc = self.bridge._config["account"]
        acc.update(features=["reasoning"], checked=time.time())         # 방금 확인했지만 이전 버전 앱이 받은 목록
        self.assertFalse(account.has_feature(self.bridge._config, "rooms"))
        self.assertNotIn("rooms", account.refresh(self.bridge._config)["features"])   # 같은 버전이면 6시간 기다린다
        acc = self.bridge._config["account"]
        acc.update(app="2.9.3", features=["reasoning"], checked=time.time())
        self.assertIn("rooms", account.refresh(self.bridge._config)["features"])
        with patch.object(account, "_request", side_effect=AssertionError("다시 묻지 않아야 함")):
            account.refresh(self.bridge._config)                          # 같은 버전·6시간 안이면 서버에 묻지 않는다

    # ---- 2.9.5 파일·이미지 ----

    def attach(self, name, data):
        import attachments
        import base64
        import uuid
        aid = uuid.uuid4().hex
        item = attachments.upload_chunk(aid, name, 0, base64.b64encode(data).decode(), True)
        return item["id"]

    PNG = bytes.fromhex("89504e470d0a1a0a0000000d4948445200000001000000010806000000"
                        "1f15c4890000000d49444154789c63f8cfc0f01f0005000201e2b4e2950000000049454e44ae426082")

    def test_files_and_images_in_and_out(self):
        import main
        import storage
        rid, host_thread, member_thread, hub = self.make_room()
        # 참가자 b: 이미지와 글 파일을 보내고, b의 에이전트가 첨부로 받아 결과 파일을 만든다
        self.as_("b@example.com")
        hub.sync()
        img, doc = self.attach("chart.png", self.PNG), self.attach("data.csv", "x,y\n1,2\n".encode())
        seen = {}

        def fake_run(self_, history, task, forced=None, attached=()):
            seen.update(task=task, attached=[a["name"] for a in attached], ws=str(self_.workspace))
            out = Path(self_.workspace) / "결과"
            out.mkdir(exist_ok=True)
            (out / "report.md").write_text("# 보고서\n평균 1.5", encoding="utf-8")
            (out / "plot.png").write_bytes(self.PNG)
            (out / "bundle.zip").write_bytes(b"PK\x03\x04" + b"\x00" * 100)
            (Path(self_.workspace) / "받은 파일" / "data.csv").write_text("고친 것", encoding="utf-8")   # 공유 드라이브: 고친 것도 모두에게
            return "정리했습니다. 결과 폴더를 보세요."
        with patch.object(main.Agent, "run", fake_run):
            r = self.bridge.send(member_thread, "", True, [img, doc])            # 글 없이 파일만도 된다
            self.assertTrue(r["ok"], r)
            self.wait(lambda: self.answered(member_thread)[-1].get("attachments"))
        self.assertEqual([a["name"] for a in r["message"]["attachments"]], ["chart.png", "data.csv"])
        self.assertEqual(seen["attached"], ["chart.png", "data.csv"])
        self.assertIn("받은 파일/chart.png", seen["task"])
        mine = storage.session_dir(member_thread)
        self.assertEqual(seen["ws"], str(mine))
        self.assertTrue((mine / "받은 파일" / "chart.png").is_file())
        mine_answer = self.answered(member_thread)[-1]
        self.assertEqual(sorted(a["name"] for a in mine_answer["attachments"]), ["data.csv", "plot.png", "report.md"])
        raw = sqlite3.connect(os.path.join(self.tmp.name, "a.sqlite3"))
        blobs = " ".join(r[0] + (r[1] or "") for r in raw.execute("SELECT meta, body FROM room_drive"))
        raw.close()
        self.assertNotIn("x,y", blobs)                                       # 서버에는 암호문만(이름도)
        self.assertNotIn("data.csv", blobs)

        # 호스트 a: b가 보낸 파일·b의 에이전트 결과가 a의 폴더에도 같은 구조로 오고, a의 에이전트는 돌지 않는다
        self.as_("a@example.com")
        self.assertEqual(self.sync_counting(hub), [])
        folder = storage.session_dir(host_thread)
        self.assertEqual((folder / "받은 파일" / "data.csv").read_text(encoding="utf-8"), "고친 것")   # 최신본
        self.assertTrue((folder / "받은 파일" / "chart.png").is_file())
        self.assertEqual((folder / "결과" / "report.md").read_text(encoding="utf-8"), "# 보고서\n평균 1.5")
        self.assertTrue((folder / "결과" / "bundle.zip").is_file())
        users = [m for m in storage.load_thread(host_thread)["messages"] if m["role"] == "user"]
        got = self.answered(host_thread)[-1]
        self.assertEqual(got["room_from"], "b@example.com")
        self.assertEqual(sorted(a["name"] for a in got["attachments"]), ["data.csv", "plot.png", "report.md"])
        self.assertIn("📁 공유 드라이브: 결과/bundle.zip", got["content"])
        self.assertEqual(sorted(a["name"] for a in users[-1]["attachments"]), ["chart.png"])   # 보낸 뒤 바뀐 csv는 첨부 대신 안내
        self.assertIn("data.csv' — 그 뒤 다시 바뀌었습니다", users[-1]["content"])

        # a가 이어서 일하면 a의 에이전트는 a의 폴더(b의 결과가 이미 있다)에서 일하고, 새로 만든 것만 보낸다
        def fake_run2(self_, history, task, forced=None, attached=()):
            (Path(self_.workspace) / "결과" / "final.md").write_text("최종", encoding="utf-8")
            return "마무리했습니다."
        with patch.object(main.Agent, "run", fake_run2):
            self.assertTrue(self.bridge.room_post(host_thread, "마무리해 줘")["ok"])
            self.wait(lambda: self.answered(host_thread)[-1].get("attachments") and not self.answered(host_thread)[-1].get("room_from"))
        self.assertEqual([a["name"] for a in self.answered(host_thread)[-1]["attachments"]], ["final.md"])
        self.as_("b@example.com")
        hub.sync()
        self.assertEqual((mine / "결과" / "final.md").read_text(encoding="utf-8"), "최종")
        opened = []
        with patch.object(main, "open_path", lambda p: opened.append(p)):
            self.assertTrue(self.bridge.room_open_folder(member_thread)["ok"])
            self.assertFalse(self.bridge.room_open_folder(storage.new_thread()["id"])["ok"])
        self.assertEqual(opened, [str(mine)])

    # ---- 2.9.6 공유 드라이브 ----

    def folder(self, thread_id):
        import storage
        return storage.session_dir(thread_id)

    def test_shared_drive_is_the_same_for_everyone(self):
        import storage
        rid, host_thread, member_thread, hub = self.make_room()
        hub.sync()
        a_dir = self.folder(host_thread)
        (a_dir / "자료").mkdir()
        (a_dir / "자료" / "계획.md").write_text("1단계", encoding="utf-8")   # 사람이 직접 만든 파일도
        (a_dir / "자료" / "지울것.txt").write_text("x", encoding="utf-8")
        (a_dir / ".hidden").write_text("비밀", encoding="utf-8")            # 숨김 파일·의존성 폴더는 공유하지 않는다
        (a_dir / "node_modules").mkdir()
        (a_dir / "node_modules" / "big.js").write_text("x", encoding="utf-8")
        hub.sync()
        raw = sqlite3.connect(os.path.join(self.tmp.name, "a.sqlite3"))
        stored = " ".join(r[0] + (r[1] or "") for r in raw.execute("SELECT meta, body FROM room_drive"))
        raw.close()
        self.assertNotIn("계획", stored)
        self.assertNotIn("1단계", stored)

        self.as_("b@example.com")
        hub.sync()
        b_dir = self.folder(member_thread)
        self.assertEqual((b_dir / "자료" / "계획.md").read_text(encoding="utf-8"), "1단계")
        self.assertFalse((b_dir / ".hidden").exists())
        self.assertFalse((b_dir / "node_modules").exists())
        listed = self.bridge.room_drive(member_thread)
        self.assertTrue(listed["ok"], listed)
        self.assertEqual({f["path"]: f["by"] for f in listed["files"] if f["path"].startswith("자료/")},
                         {"자료/계획.md": "a@example.com", "자료/지울것.txt": "a@example.com"})
        (b_dir / "자료" / "계획.md").write_text("1단계\n2단계", encoding="utf-8")      # b가 고치고 지운다
        self.assertTrue(self.bridge.room_drive_delete(member_thread, "자료/지울것.txt")["ok"])
        hub.sync()

        self.as_("a@example.com")
        hub.sync()
        self.assertEqual((a_dir / "자료" / "계획.md").read_text(encoding="utf-8"), "1단계\n2단계")
        self.assertFalse((a_dir / "자료" / "지울것.txt").exists())

        # 나중에 들어온 c는 지금 드라이브 내용을 그대로 받는다(지운 파일은 없이)
        self.auth("logout", "")
        self.auth("signup", "c@example.com")
        self.as_("a@example.com")
        self.assertTrue(self.bridge.room_invite(rid, "c@example.com")["ok"])
        self.as_("c@example.com")
        hub.sync()
        c_thread = self.bridge.rooms_status()["rooms"][0]["thread_id"]
        c_dir = self.folder(c_thread)
        self.assertEqual((c_dir / "자료" / "계획.md").read_text(encoding="utf-8"), "1단계\n2단계")
        self.assertFalse((c_dir / "자료" / "지울것.txt").exists())
        self.assertTrue(storage.load_thread(c_thread)["room"])

    def test_drive_conflicts_keep_both_versions(self):
        rid, host_thread, member_thread, hub = self.make_room()
        hub.sync()
        a_dir = self.folder(host_thread)
        (a_dir / "보고서.md").write_text("처음", encoding="utf-8")
        hub.sync()
        self.as_("b@example.com")
        hub.sync()
        b_dir = self.folder(member_thread)
        self.as_("a@example.com")
        (a_dir / "보고서.md").write_text("a가 고침", encoding="utf-8")
        hub.sync()
        self.as_("b@example.com")
        (b_dir / "보고서.md").write_text("b가 고침", encoding="utf-8")      # 받기 전에 b도 고쳤다
        hub.sync()
        self.assertEqual((b_dir / "보고서.md").read_text(encoding="utf-8"), "a가 고침")
        copies = [p for p in b_dir.iterdir() if p.name.startswith("보고서 (충돌 b")]
        self.assertEqual(len(copies), 1, list(b_dir.iterdir()))
        self.assertEqual(copies[0].read_text(encoding="utf-8"), "b가 고침")
        self.as_("a@example.com")
        hub.sync()
        self.assertEqual((a_dir / copies[0].name).read_text(encoding="utf-8"), "b가 고침")   # 충돌 사본도 모두에게

    def test_drive_safety_and_limits(self):
        import account
        import e2e
        import room_drive
        rid, host_thread, member_thread, hub = self.make_room()
        hub.sync()
        a_dir = self.folder(host_thread)
        for i in range(5):
            (a_dir / f"f{i}.txt").write_text(str(i), encoding="utf-8")
        hub.sync()
        with patch("room_drive.MASS_DELETE", 2):            # 한꺼번에 많이 사라지면 지운 것으로 퍼뜨리지 않고 되살린다
            for i in range(5):
                (a_dir / f"f{i}.txt").unlink()
            hub.sync()
        self.assertEqual(sorted(p.name for p in a_dir.glob("f*.txt")), [f"f{i}.txt" for i in range(5)])
        with patch("room_drive.FILE_BYTES", 10):             # 너무 큰 파일은 내 PC에만, 패널에 까닭
            (a_dir / "big.bin").write_bytes(b"x" * 50)
            hub.sync()
            listed = {f["path"]: f for f in self.bridge.room_drive(host_thread)["files"]}
        self.assertEqual(listed["big.bin"]["status"], "error")
        self.assertIn("공유하지 않았습니다", listed["big.bin"]["reason"])
        (a_dir / "big.bin").unlink()
        with patch.object(acc, "HOST_DRIVE_BYTES", 10):      # 드라이브가 가득 찼다
            (a_dir / "more.txt").write_text("y" * 100, encoding="utf-8")
            hub.sync()
            listed = {f["path"]: f for f in self.bridge.room_drive(host_thread)["files"]}
        self.assertIn("가득 찼습니다", listed["more.txt"]["reason"])
        key = hub.keys[rid]                                  # 조작된 항목: 경로와 id가 맞지 않거나 폴더 밖 경로
        for path in ("../../밖.txt", "ok.txt"):
            entry = e2e.drive_entry(key, rid, "다른.txt")
            meta = e2e.room_seal({"path": path, "sha": "0", "size": 1}, key, rid)
            account.drive_put(rid, entry, 0, meta, e2e.drive_seal_file(b"x", key, rid, entry)) if path == "ok.txt" else None
        bad_entry = e2e.drive_entry(key, rid, "../../밖.txt")
        account.drive_put(rid, bad_entry, 0, e2e.room_seal({"path": "../../밖.txt", "sha": "0", "size": 1}, key, rid),
                          e2e.drive_seal_file(b"x", key, rid, bad_entry))
        self.as_("b@example.com")
        hub.sync()
        b_dir = self.folder(member_thread)
        self.assertFalse((b_dir / "ok.txt").exists())
        self.assertFalse((b_dir.parent.parent / "밖.txt").exists())
        self.assertEqual(len(list(b_dir.glob("f*.txt"))), 5)
        r = self.bridge.room_drive_open(member_thread, "../../../etc/passwd")
        self.assertFalse(r["ok"])
        self.assertFalse(room_drive.valid("a/../b"))
        self.assertTrue(room_drive.valid("자료/그림 1.png"))

    def test_drive_upload_and_open_from_panel(self):
        import base64
        import main
        rid, host_thread, member_thread, hub = self.make_room()
        hub.sync()
        data = b"hello drive" * 100
        b64 = base64.b64encode(data).decode()
        r1 = self.bridge.room_drive_upload(host_thread, "up12345678", "자료", "메모.txt", 0, b64[:400], False)
        self.assertTrue(r1["ok"], r1)
        r2 = self.bridge.room_drive_upload(host_thread, "up12345678", "자료", "메모.txt", 300, b64[400:], True)
        self.assertTrue(r2["ok"], r2)
        self.assertEqual(r2["path"], "자료/메모.txt")
        again = self.bridge.room_drive_upload(host_thread, "up87654321", "자료", "메모.txt", 0, b64, True)
        self.assertEqual(again["path"], "자료/메모 (2).txt")                  # 같은 이름은 덮어쓰지 않는다
        self.assertFalse(self.bridge.room_drive_upload(host_thread, "../evil", "", "x", 0, b64, True)["ok"])
        self.assertFalse(self.bridge.room_drive_upload(host_thread, "up00000000", "", "x", 5, b64, True)["ok"])
        listed = {f["path"]: f for f in self.bridge.room_drive(host_thread, True)["files"]}
        self.assertEqual(listed["자료/메모.txt"]["status"], "synced")
        opened = []
        with patch.object(main, "open_path", lambda p: opened.append(p)):
            self.assertTrue(self.bridge.room_drive_open(host_thread, "자료/메모.txt")["ok"])
            self.assertTrue(self.bridge.room_drive_reveal(host_thread, "자료/메모.txt")["ok"])
            self.assertTrue(self.bridge.room_drive_open(host_thread, "")["ok"])
        # 2.9.7 보안: .txt 같은 이미지·문서가 아닌 파일은 기본 앱으로 열지 않고 내용만 돌려준다(실행 방지)
        self.assertTrue(opened[0].endswith("자료"))
        with patch.object(main, "open_path", lambda p: opened.append(p)):
            shown = self.bridge.room_drive_open(host_thread, "자료/메모.txt")
        self.assertEqual((shown["name"], len(opened)), ("메모.txt", 2))
        self.assertIn("note", shown)
        img = self.bridge.room_drive_upload(host_thread, "up11112222", "자료", "그림.png", 0,
                                            base64.b64encode(b"\x89PNG\r\n").decode(), True)
        with patch.object(main, "open_path", lambda p: opened.append(p)):
            self.assertNotIn("text", self.bridge.room_drive_open(host_thread, img["path"]))
        self.assertTrue(opened[-1].endswith("그림.png"))                   # 이미지는 기본 앱으로
        self.assertTrue(self.bridge.room_drive_delete(host_thread, "자료")["ok"])        # 폴더째 지우기
        self.assertFalse(self.bridge.room_drive_delete(host_thread, "")["ok"])
        self.as_("b@example.com")
        hub.sync()
        self.assertFalse((self.folder(member_thread) / "자료").exists())
        self.assertFalse(self.bridge.room_drive(storage_new_thread())["ok"])

    def test_hostile_file_messages_are_contained(self):
        import account
        import e2e
        import hashlib
        import storage
        rid, host_thread, member_thread, hub = self.make_room()
        hub.sync()
        key = hub.keys[rid]
        good = b"hello"
        fid = account.room_file_put(rid, e2e.room_seal_file(good, key, rid))
        bad = account.room_file_put(rid, e2e.room_seal_file(b"evil", key, rid))
        sha = hashlib.sha256(good).hexdigest()
        files = [{"fid": fid, "name": "x.txt", "size": 5, "sha": sha, "path": "../../../../outside/x.txt"},
                 {"fid": bad, "name": "y.txt", "size": 4, "sha": sha, "path": "y.txt"},          # 해시가 다르다
                 {"fid": 999999, "name": "z.txt", "size": 4, "sha": sha},                        # 없는 파일
                 {"fid": fid, "name": "big.bin", "size": 99 * 1024 * 1024, "sha": sha},          # 너무 크다
                 "not a dict"]
        body = e2e.room_seal({"text": "결과", "files": files}, key, rid)
        account.room_call(rid, "post", {"kind": "agent", "body": body})
        self.as_("b@example.com")
        hub.sync()
        got = self.answered(member_thread)[-1]
        folder = storage.session_dir(member_thread)
        self.assertEqual((folder / "outside" / "x.txt").read_bytes(), good)       # 폴더 안으로만
        self.assertFalse((storage.SESSIONS_DIR.parent / "outside").exists())
        self.assertFalse((folder / "y.txt").exists())
        self.assertEqual(got["content"].count("⚠"), 3)
        self.assertIn("내용이 맞지 않습니다", got["content"])

    def test_file_send_errors(self):
        import storage
        rid, host_thread, member_thread, hub = self.make_room()
        hub.sync()
        r = self.bridge.room_post(host_thread, "", [self.attach(f"f{i}.txt", b"x") for i in range(11)])
        self.assertIn("10개", r["error"])
        r = self.bridge.room_post(host_thread, "", ["0" * 32])
        self.assertFalse(r["ok"])
        with patch("room_drive.FILE_BYTES", 3):
            r = self.bridge.room_post(host_thread, "", [self.attach("big.txt", b"abcdef")])
        self.assertIn("너무 큽니다", r["error"])
        self.assertTrue(self.bridge.room_post(host_thread, "파일 없이")["ok"])
        self.assertEqual(storage.load_thread(host_thread)["messages"][-1]["content"], "파일 없이")

    def test_compose_task_limits(self):
        import rooms
        one = rooms.compose_task([("b@example.com", "x" * 100_000)], "팀")
        self.assertLess(len(one), rooms.MAX_TASK + 200)
        many = rooms.compose_task([(f"u{i}@example.com", "y" * 5000) for i in range(30)], "팀")
        self.assertIn("답을 기다리는 메시지 30개", many)
        self.assertIn("길어서 뺐습니다", many)
        self.assertIn("u29@example.com", many)                     # 최근 것은 남긴다
        self.assertLess(len(many), rooms.MAX_TASK + 300)

    def test_room_threads_are_not_used_as_references(self):
        import storage

        t = storage.new_thread()
        t["room"] = {"id": "r", "role": "host"}
        t["messages"] = [storage.make_message("user", "고유한방낱말 계획", room_from="b@example.com")]
        storage.save_thread(t)
        self.assertEqual(storage.search_threads("고유한방낱말 계획", min_score=0.0), [])

    def test_history_names_the_speaker(self):
        import agent
        import storage

        a = object.__new__(agent.Agent)
        a.history_messages = 20
        text = a._format_history([storage.make_message("user", "안녕", room_from="b@example.com"),
                                  storage.make_message("user", "반가워")])
        self.assertIn("참가자 b@example.com: 안녕", text)
        self.assertIn("사용자: 반가워", text)


if __name__ == "__main__":
    unittest.main()
