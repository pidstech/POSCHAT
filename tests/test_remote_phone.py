# SPDX-FileCopyrightText: 2026 Beomjoon Kim
# SPDX-License-Identifier: AGPL-3.0-only
"""2.7 휴대폰 연결(remote_api): 연결 코드·PC 허락·토큰·허용 목록·Host 확인·이벤트 전달."""
import json
import sys
import tempfile
import threading
import types
import unittest
import urllib.error
import urllib.request
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
sys.path.insert(0, str(HERE))
sys.modules.setdefault("webview", types.SimpleNamespace(FOLDER_DIALOG=20))

import remote_api  # noqa: E402
import ui_harness  # noqa: E402


class RemotePhoneTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.bridge, self.events = ui_harness.make_bridge(self.tmp.name)
        self._orig = remote_api.lan_addresses
        remote_api.lan_addresses = lambda: ["127.0.0.1"]
        self.bridge._config["remote"] = {}   # 데이터 폴더 경로는 처음 불러올 때 정해져 시험끼리 설정이 이어진다
        st = self.bridge.remote_set_enabled(True)
        self.assertTrue(st["running"], st)
        self.port = st["port"]
        self.base = f"http://127.0.0.1:{self.port}"

    def tearDown(self):
        self.bridge._remote_stop()
        remote_api.lan_addresses = self._orig
        self.bridge._events.stop()
        self.bridge._mcp.shutdown()
        self.tmp.cleanup()

    def req(self, method, path, body=None, token=None, headers=None):
        h = {"Content-Type": "application/json"}
        if token:
            h["X-POSCHAT-Token"] = token
        h.update(headers or {})
        data = None if body is None else json.dumps(body).encode()
        r = urllib.request.Request(self.base + path, data=data, method=method, headers=h)
        try:
            with urllib.request.urlopen(r, timeout=30) as resp:
                return resp.status, json.loads(resp.read() or b"null") if "json" in resp.headers.get("Content-Type", "") else resp.read()
        except urllib.error.HTTPError as e:
            return e.code, json.loads(e.read() or b"null")

    def pair(self):
        code = self.bridge._remote_server.code
        s, d = self.req("POST", "/pair", {"code": code, "name": "Android · Chrome"})
        self.assertEqual(s, 200, d)
        st = self.bridge.remote_state()
        self.assertEqual([p["name"] for p in st["pending"]], ["Android · Chrome"])
        s, waiting = self.req("GET", f"/pair/status?id={d['id']}")
        self.assertEqual(waiting["status"], "pending")
        self.bridge.remote_approve(d["id"], True)
        s, ok = self.req("GET", f"/pair/status?id={d['id']}")
        self.assertEqual(ok["status"], "approved")
        s, again = self.req("GET", f"/pair/status?id={d['id']}")   # 토큰은 한 번만 준다
        self.assertNotIn("token", again)
        return ok["token"]

    def test_pairing_needs_code_and_pc_approval(self):
        s, d = self.req("POST", "/pair", {"code": "wrong", "name": "x"})
        self.assertEqual(s, 403)
        s, d = self.req("POST", "/api/get_state", [])
        self.assertEqual(s, 401)
        old_code = self.bridge._remote_server.code
        token = self.pair()
        self.assertNotEqual(self.bridge._remote_server.code, old_code)   # 연결 코드는 한 번만
        cfg = self.bridge._config["remote"]
        self.assertEqual(len(cfg["devices"]), 1)
        self.assertNotIn(token, json.dumps(cfg))   # 토큰 원문은 저장하지 않는다
        s, st = self.req("POST", "/api/get_state", [], token=token)
        self.assertEqual(s, 200)
        self.assertTrue(st["remote"])
        self.assertFalse(st["voice"]["available"])

    def test_denied_request_gets_no_token(self):
        s, d = self.req("POST", "/pair", {"code": self.bridge._remote_server.code, "name": "x"})
        self.bridge.remote_approve(d["id"], False)
        s, st = self.req("GET", f"/pair/status?id={d['id']}")
        self.assertEqual(st, {"status": "denied"})
        self.assertEqual(self.bridge._config["remote"]["devices"], [])

    def test_only_allowed_functions(self):
        token = self.pair()
        for name in ("save_settings", "code_term_open", "choose_workspace", "remote_approve", "_push", "download_update"):
            s, d = self.req("POST", f"/api/{name}", [], token=token)
            self.assertEqual(s, 403, name)
        s, d = self.req("POST", "/api/list_threads", [], token=token)
        self.assertEqual(s, 200)

    def test_forget_revokes(self):
        token = self.pair()
        dev = self.bridge.remote_state()["devices"][0]
        self.bridge.remote_forget(dev["id"])
        s, d = self.req("POST", "/api/get_state", [], token=token)
        self.assertEqual(s, 401)

    def test_host_and_origin_checks(self):
        token = self.pair()
        s, d = self.req("POST", "/api/get_state", [], token=token, headers={"Host": "evil.example:80"})
        self.assertEqual(s, 421)
        s, d = self.req("POST", "/api/get_state", [], token=token, headers={"Origin": "http://evil.example"})
        self.assertEqual(s, 403)

    def test_bruteforce_blocked(self):
        for _ in range(remote_api.MAX_FAILS):
            self.req("POST", "/pair", {"code": "nope", "name": "x"})
        s, d = self.req("POST", "/pair", {"code": self.bridge._remote_server.code, "name": "x"})
        self.assertEqual(s, 429)

    def test_events_reach_phone(self):
        token = self.pair()
        s, first = self.req("GET", "/events?since=-1", token=token)
        self.assertEqual(first["events"], [])
        threading.Timer(0.3, lambda: self.bridge._send_event({"type": "ping", "n": 1})).start()
        s, d = self.req("GET", f"/events?since={first['seq']}", token=token)
        self.assertIn({"type": "ping", "n": 1}, d["events"])

    def test_page_injects_remote_script_and_blocks_traversal(self):
        r = urllib.request.urlopen(self.base + "/", timeout=10)
        html = r.read().decode()
        self.assertLess(html.index("remote.js"), html.index("app.js"))
        self.assertEqual(r.headers["X-Frame-Options"], "DENY")
        s, d = self.req("GET", "/../main.py")
        self.assertEqual(s, 404)
        s, d = self.req("GET", "/%2e%2e/main.py")
        self.assertEqual(s, 404)

    def test_disable_stops_server(self):
        self.bridge.remote_set_enabled(False)
        with self.assertRaises(OSError):
            urllib.request.urlopen(self.base + "/", timeout=3)
        self.assertFalse(self.bridge.remote_state()["running"])


if __name__ == "__main__":
    unittest.main()
