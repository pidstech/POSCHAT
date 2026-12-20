# SPDX-FileCopyrightText: 2026 Beomjoon Kim
# SPDX-License-Identifier: AGPL-3.0-only
"""2.8 로컬 모델 도구 호출(local_tools + 엔진): 도구 줄 → Ollama 도구 정의, 도구 호출 → 에이전트 단계, 못 하는 모델은 예전처럼."""
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))
sys.path.insert(0, HERE)

import adaptive_engine  # noqa: E402
import agent  # noqa: E402
import local_tools  # noqa: E402
import telemetry  # noqa: E402
from fake_ollama import FakeOllama  # noqa: E402
from support import isolated_app_dir  # noqa: E402


def call(name, **args):
    return {"function": {"name": name, "arguments": args}}


class SchemaTests(unittest.TestCase):
    def test_tools_from_action_lines(self):
        tools = local_tools.tools_from_prompt("[도구]\n" + agent.ACTION_DOCS + "\n" + agent.WEB_ACTION_DOC + "\n일반 글 {\"action\" 아님")
        by = {t["function"]["name"]: t["function"] for t in tools}
        for name in ("list", "read", "search", "write", "edit", "run", "done", "web_search", "web_fetch", "paper_search"):
            self.assertIn(name, by)
        self.assertEqual(by["web_search"]["parameters"]["properties"]["limit"]["type"], "integer")
        self.assertEqual(by["read"]["parameters"]["properties"]["path"]["type"], "string")
        self.assertNotIn("action", by["read"]["parameters"]["properties"])
        self.assertIn("웹 검색", by["web_search"]["description"])
        self.assertEqual(local_tools.tools_from_prompt("도구 없음"), [])

    def test_to_action(self):
        self.assertEqual(json.loads(local_tools.to_action([call("read", path="a.py")])), {"action": "read", "path": "a.py"})
        s = local_tools.to_action([{"function": {"name": "web_search", "arguments": '{"query": "날씨"}'}}])
        self.assertEqual(json.loads(s), {"action": "web_search", "query": "날씨"})
        self.assertEqual(local_tools.to_action([call("rm_rf")], {"read"}), "")         # 목록에 없는 도구는 버린다
        self.assertEqual(local_tools.to_action([]), "")
        two = local_tools.to_action([call("read", path="1"), call("read", path="2")])
        self.assertEqual(json.loads(two)["path"], "1")                                   # 한 단계에 한 동작


class EngineTests(unittest.TestCase):
    def setUp(self):
        self.iso = isolated_app_dir()
        self.iso.__enter__()
        self.addCleanup(self.iso.__exit__, None, None, None)
        telemetry.config_getter = lambda: {}
        self.addCleanup(setattr, telemetry, "config_getter", None)
        adaptive_engine.NO_TOOLS.clear()
        self.fake = FakeOllama()
        self.addCleanup(self.fake.close)
        self.config = {"adaptive": {"enabled": True, "policy": "balanced", "local_retries": 0,
                                    "local": {"endpoint": self.fake.url, "default_model": "qwen2.5:7b"}}}
        self.rt = adaptive_engine.LocalRuntime(lambda: self.config)
        self.ws = tempfile.TemporaryDirectory()
        self.addCleanup(self.ws.cleanup)
        Path(self.ws.name, "notes.txt").write_text("비밀번호는 없음. 회의는 목요일.", encoding="utf-8")

    def run_agent(self, model):
        e = adaptive_engine.AdaptiveEngine(self.config, self.rt, lambda *a, **k: "Cloud", "claude-sonnet-5-5", False,
                                           mode=f"local:{model}")
        a = agent.Agent("k", self.ws.name, True, 6, 10, on_status=lambda t: None, on_tool=lambda s, d: None,
                        confirm=lambda *x: True, cancelled=lambda: False, engine=e, web=False)
        return a.run([], "notes.txt 읽고 회의 요일 알려 줘"), e

    def chats(self):
        return [r["body"] for r in self.fake.httpd.requests if r["path"] == "/api/chat"]

    def test_tool_calls_drive_the_agent(self):
        self.fake.replies.extend([{"tool_calls": [call("read", path="notes.txt")]},
                                  {"tool_calls": [call("done", answer="회의는 목요일입니다.")]}])
        reply, e = self.run_agent("qwen2.5:7b")
        self.assertIn("목요일", reply)
        bodies = self.chats()
        self.assertIn("tools", bodies[0])
        self.assertNotIn("format", bodies[0])                       # 도구 호출과 JSON 형식을 함께 쓰지 않는다
        self.assertIn("read", [t["function"]["name"] for t in bodies[0]["tools"]])
        self.assertIn("회의는 목요일", bodies[1]["messages"][-1]["content"])   # read 결과가 다음 단계에 들어갔다
        self.assertEqual(e.routes[0].get("tool_calls"), 1)

    def test_plain_json_reply_still_works_with_tools(self):
        self.fake.replies.append('{"action": "done", "answer": "도구 없이 바로 답합니다."}')
        reply, _ = self.run_agent("qwen2.5:7b")
        self.assertIn("바로 답합니다", reply)

    def test_model_without_tools_uses_json_format(self):
        self.fake.replies.append('{"action": "done", "answer": "예전 방식입니다."}')
        reply, _ = self.run_agent("llava:7b")
        self.assertIn("예전 방식", reply)
        self.assertNotIn("tools", self.chats()[0])
        self.assertEqual(self.chats()[0]["format"], "json")

    def test_refused_tools_retries_and_remembers(self):
        self.fake.replies.extend([{"status": 400, "error": "registry.ollama.ai/library/qwen2.5:7b does not support tools"},
                                  '{"action": "done", "answer": "다시 했습니다."}',
                                  '{"action": "done", "answer": "또 했습니다."}'])
        reply, _ = self.run_agent("qwen2.5:7b")
        self.assertIn("다시 했습니다", reply)
        self.assertIn("qwen2.5:7b", adaptive_engine.NO_TOOLS)
        self.run_agent("qwen2.5:7b")
        self.assertNotIn("tools", self.chats()[-1])


if __name__ == "__main__":
    unittest.main()
