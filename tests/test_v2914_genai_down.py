# SPDX-FileCopyrightText: 2026 Beomjoon Kim
# SPDX-License-Identifier: AGPL-3.0-only
"""2.9.14 POSTECH GenAI 서버 장애: 연결 자체가 안 되면 안내 문구(인터넷 끊김과 구분), 받아 둔 로컬 모델이 있으면
그 모델로 같은 요청에 대신 답한다. 요청이 서버에 닿았을 수 있는 오류(SSL·읽기 시간 초과)는 예전처럼 둔다."""
import os
import sys
import threading
import types
import unittest
from pathlib import Path
from unittest.mock import patch

import requests

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.modules.setdefault("webview", types.SimpleNamespace(FOLDER_DIALOG=20))

import agent  # noqa: E402
import api  # noqa: E402
import main  # noqa: E402
import storage  # noqa: E402
from fake_ollama import FakeOllama  # noqa: E402
from support import isolated_app_dir  # noqa: E402

URL = api.DEFAULT_CHAT_COMPLETIONS_URL


def connect_timeout(*_a, **_k):
    raise requests.exceptions.ConnectTimeout(
        "HTTPSConnectionPool(host='genai.postech.ac.kr', port=443): Max retries exceeded (connect timeout=15)")


class SendClassificationTests(unittest.TestCase):
    def test_connect_timeout_becomes_a_clear_notice(self):
        with patch.object(api.requests, "request", side_effect=connect_timeout), \
                patch.object(api, "_internet_ok", return_value=True):
            with self.assertRaises(api.ServerUnreachable) as cm:
                api._send("POST", URL, {}, {"x": 1})
        e = cm.exception
        self.assertIsInstance(e, api.ApiError)          # 예전 except ApiError 경로도 그대로 받는다
        self.assertEqual(e.host, api.POSTECH_HOST)
        self.assertIn("POSTECH GenAI 서버", str(e))
        self.assertIn("점검이나 장애", str(e))
        self.assertIn("로컬 모델", str(e))
        self.assertIn("connect timeout", str(e))          # 원래 오류도 끝에 남긴다(문의용)

    def test_offline_pc_is_told_apart(self):
        with patch.object(api.requests, "request", side_effect=connect_timeout), \
                patch.object(api, "_internet_ok", return_value=False):
            with self.assertRaises(api.ServerUnreachable) as cm:
                api._send("POST", URL, {}, {})
        self.assertIn("인터넷 연결이 끊긴", str(cm.exception))

    def test_dns_and_refused_count_as_unreachable(self):
        for text in ("Failed to resolve 'genai.postech.ac.kr'", "[Errno 111] Connection refused"):
            err = requests.exceptions.ConnectionError(text)
            with patch.object(api.requests, "request", side_effect=err), \
                    patch.object(api, "_internet_ok", return_value=True):
                with self.assertRaises(api.ServerUnreachable):
                    api._send("POST", URL, {}, {})

    def test_errors_after_connecting_stay_plain(self):
        # 요청이 서버에 닿았을 수 있다: 다른 모델로 다시 보내면 중복이 될 수 있으므로 예전 오류 그대로
        for err in (requests.exceptions.ReadTimeout("read timeout"),
                    requests.exceptions.SSLError("certificate verify failed"),
                    requests.exceptions.ConnectionError("Connection aborted. RemoteDisconnected")):
            with patch.object(api.requests, "request", side_effect=err):
                with self.assertRaises(api.ApiError) as cm:
                    api._send("POST", "https://example.com/x", {}, {})
            self.assertNotIsInstance(cm.exception, api.ServerUnreachable, err)
            self.assertIn("네트워크 오류", str(cm.exception))


class BridgeFallbackTests(unittest.TestCase):
    def setUp(self):
        env = patch.dict(os.environ, {"POSTECH_GENAI_API_KEY": "", "ANTHROPIC_API_KEY": ""})
        env.start()
        self.addCleanup(env.stop)
        self.iso = isolated_app_dir()
        self.iso.__enter__()
        self.addCleanup(self.iso.__exit__, None, None, None)
        self.fake = FakeOllama()
        self.addCleanup(self.fake.close)
        self.bridge = main.Bridge()
        self.addCleanup(setattr, api, "cloud_guard", None)
        self.addCleanup(self.bridge._events.stop)
        self.addCleanup(self.bridge._mcp.shutdown)
        self.done = threading.Event()
        self.bridge._push = lambda ev: ev.get("type") == "done" and self.done.set()
        self.cloud_calls = 0
        p = patch.object(agent, "ask", side_effect=self.down)
        p.start()
        self.addCleanup(p.stop)
        self.bridge._config["api_key"] = "k"

    def down(self, *_a, **_k):
        self.cloud_calls += 1
        raise api.ServerUnreachable("POSTECH GenAI 서버(genai.postech.ac.kr)가 응답하지 않습니다.", host=api.POSTECH_HOST)

    def send(self, thread):
        self.done.clear()
        r = self.bridge.send(thread["id"], "안녕하세요", False)
        self.assertTrue(r.get("ok"), r)
        self.assertTrue(self.done.wait(30))
        return storage.load_thread(thread["id"])["messages"]

    def cloud_thread(self):
        thread = self.bridge.new_thread()
        cloud = api.DEFAULT_MODEL
        if thread["model"] != cloud:
            self.assertNotIn("error", self.bridge.set_thread_model(thread["id"], cloud))
        return storage.load_thread(thread["id"])

    def test_local_model_answers_when_genai_is_down(self):
        r = self.bridge.adaptive_save({"enabled": True, "policy": "balanced", "endpoint": self.fake.url,
                                       "default_model": "qwen2.5:7b", "local_retries": 0})
        self.assertTrue(r["ok"], r)
        thread = self.cloud_thread()
        self.fake.replies.append("로컬 모델의 답입니다.")
        messages = self.send(thread)
        self.assertEqual(self.cloud_calls, 1)                   # Cloud로는 한 번만 시도하고 다시 보내지 않는다
        notice = [m for m in messages if m["role"] == "tool" and "로컬 모델(qwen2.5:7b)" in m["content"]]
        self.assertTrue(notice, messages)
        self.assertIn("POSTECH GenAI 서버", notice[0]["content"])
        last = messages[-1]
        self.assertEqual(last["role"], "assistant")
        self.assertEqual(last["content"], "로컬 모델의 답입니다.")
        self.assertEqual(last["model"], "local:qwen2.5:7b")
        self.assertFalse(any(m["role"] == "error" for m in messages))

    def test_notice_without_a_local_model(self):
        thread = self.cloud_thread()
        messages = self.send(thread)
        last = messages[-1]
        self.assertEqual(last["role"], "error")
        self.assertIn("POSTECH GenAI 서버", last["content"])
        self.assertFalse(any(r["path"] == "/api/chat" for r in self.fake.requests))


if __name__ == "__main__":
    unittest.main()
