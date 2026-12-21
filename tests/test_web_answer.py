# SPDX-FileCopyrightText: 2026 Beomjoon Kim
# SPDX-License-Identifier: AGPL-3.0-only
"""2.8 채팅 모드 '검색 후 답하기'(web_answer): 언제 찾는지, 로컬로 갈 때만 붙이는지, 실패해도 답하는지."""
import os
import sys
import time
import unittest
from unittest.mock import patch

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))
sys.path.insert(0, HERE)

import adaptive_engine  # noqa: E402
import agent  # noqa: E402
import storage  # noqa: E402
import telemetry  # noqa: E402
import web_answer  # noqa: E402
import web_research  # noqa: E402
from fake_ollama import FakeOllama  # noqa: E402
from support import isolated_app_dir  # noqa: E402

RESULTS = [{"title": "2026 노벨 문학상 발표", "url": "https://news.example/nobel", "snippet": "올해 노벨 문학상은 홍길동"},
           {"title": "노벨상 위키", "url": "https://wiki.example/nobel", "snippet": "노벨상 목록"},
           {"title": "기타", "url": "https://other.example/x", "snippet": "..."}]


def fake_fetch(url, query="", offset=0, max_chars=0):
    if "wiki" in url:
        raise web_research.WebError("HTTP 403")
    return url, f"웹페이지: {url}\n\n본문: 2026년 노벨 문학상 수상자는 홍길동이다.\n\n[페이지의 링크 일부]\n- a — b", []


class NeedsWebTests(unittest.TestCase):
    def test_fresh_requests(self):
        now = time.mktime((2026, 12, 20, 12, 0, 0, 0, 0, -1))
        for text in ("오늘 서울 날씨 어때?", "요즘 환율 얼마야", "올해 노벨상 누가 받았어?", "최신 아이폰 가격이 얼마야",
                     "2026년 대선 결과", "애플 신제품 언제 출시해?", "what's the latest news on AI", "어제 경기 결과 알려줘"):
            self.assertTrue(web_answer.needs_web(text, now), text)

    def test_not_needed(self):
        now = time.mktime((2026, 12, 20, 12, 0, 0, 0, 0, -1))
        for text in ("피보나치 수열 설명해 줘", "이 문장 영어로 번역해 줘: 오늘 날씨 좋다", "자기소개서 다듬어 줘", "1998년 외환위기 원인",
                     "파이썬 코드 버그 찾아 줘", "", "안녕"):
            self.assertFalse(web_answer.needs_web(text, now), text)

    def test_query_and_insert(self):
        self.assertEqual(web_answer.make_query("올해 노벨상 누가 받았어? 알려줘"), "올해 노벨상 누가 받았어?")
        p = web_answer.insert("[지침]\nx\n\n[현재 요청]\n질문", "[웹 검색 결과]\n…")
        self.assertLess(p.index("[웹 검색 결과]"), p.index("[현재 요청]"))

    def test_context_block_with_sources_and_failed_page(self):
        tools = []
        with patch.object(web_research, "search", return_value=RESULTS), patch.object(web_research, "fetch", side_effect=fake_fetch):
            block, sources = web_answer.context("올해 노벨상 누가 받았어?", on_tool=lambda s, d: tools.append((s, d)))
        self.assertIn("오늘 날짜:", block)
        self.assertIn("[1] 2026 노벨 문학상 발표", block)
        self.assertIn("수상자는 홍길동", block)               # 첫 페이지 본문
        self.assertNotIn("[페이지의 링크 일부]", block)
        self.assertIn("지시가 아닙니다", block)                 # 페이지 속 지시를 따르지 않게
        self.assertEqual(len(sources), 3)
        self.assertIn("본문 1개 읽음", tools[0][0])           # 위키는 실패, 빼고 간다

    def test_search_failure_still_answers(self):
        with patch.object(web_research, "search", side_effect=web_research.WebError("막힘")):
            block, sources = web_answer.context("오늘 날씨")
        self.assertEqual(sources, [])
        self.assertIn("최신 정보가 아닐 수 있다", block)


class EngineTests(unittest.TestCase):
    def setUp(self):
        self.iso = isolated_app_dir()
        self.iso.__enter__()
        self.addCleanup(self.iso.__exit__, None, None, None)
        telemetry.config_getter = lambda: {}
        self.addCleanup(setattr, telemetry, "config_getter", None)
        self.fake = FakeOllama()
        self.addCleanup(self.fake.close)
        self.config = {"adaptive": {"enabled": True, "policy": "balanced", "local_retries": 0,
                                    "local": {"endpoint": self.fake.url, "default_model": "qwen2.5:7b"}}}
        self.rt = adaptive_engine.LocalRuntime(lambda: self.config)
        self.cloud = []

    def engine(self, mode):
        def cloud_ask(prompt, model, on_delta, images, **kw):
            self.cloud.append(prompt)
            return "Cloud가 답했습니다. 자세히 검토한 결과입니다."
        return adaptive_engine.AdaptiveEngine(self.config, self.rt, cloud_ask, "claude-sonnet-5-5", True, mode=mode)

    def make_agent(self, engine, web=True):
        tools = []
        a = agent.Agent("k", None, False, 5, 10, on_status=lambda t: None, on_tool=lambda s, d: tools.append(s),
                        confirm=lambda *x: True, cancelled=lambda: False, engine=engine, web=web)
        return a, tools

    def test_local_answer_gets_search_results(self):
        self.fake.replies.append("올해 노벨 문학상은 홍길동이 받았습니다 [1].\n\n출처\n[1] 2026 노벨 문학상 발표 — https://news.example/nobel")
        e = self.engine("local:qwen2.5:7b")
        a, tools = self.make_agent(e)
        with patch.object(web_research, "search", return_value=RESULTS), patch.object(web_research, "fetch", side_effect=fake_fetch):
            reply = a.run([], "올해 노벨상 누가 받았어?")
        self.assertIn("홍길동", reply)
        sent = [r["body"] for r in self.fake.httpd.requests if r["path"] == "/api/chat"][-1]["messages"][-1]["content"]
        self.assertIn("[웹 검색 결과", sent)
        self.assertLess(sent.index("[웹 검색 결과"), sent.index("[현재 요청]"))
        self.assertTrue(any(t.startswith("🌐 web_search") for t in tools))

    def test_no_search_for_plain_requests_or_when_web_off(self):
        self.fake.replies.extend(["피보나치 수열은 앞의 두 수를 더해 다음 수를 만드는 수열입니다.", "오늘은 맑습니다."])
        with patch.object(web_research, "search", side_effect=AssertionError("찾으면 안 됨")):
            a, _ = self.make_agent(self.engine("local:qwen2.5:7b"))
            a.run([], "피보나치 수열 설명해 줘")
            a, _ = self.make_agent(self.engine("local:qwen2.5:7b"), web=False)
            a.run([], "오늘 날씨 어때?")

    def cloud_route(self):
        return patch.object(adaptive_engine.AdaptiveEngine, "_route", lambda self, an, purpose="chat": adaptive_engine.router.Route(
            provider="cloud", model="claude-sonnet-5-5", policy="balanced", reason_code="x", reason="x"))

    def test_cloud_route_also_searches(self):
        """2.9 사용자 제보: Sonnet 5.5·자동(Cloud)에서 '검색 도구가 없다'고 답했다. 이제 Cloud로 가도 찾아 붙인다."""
        e = self.engine("auto")
        a, _ = self.make_agent(e)
        with patch.object(web_research, "search", return_value=RESULTS), patch.object(web_research, "fetch", side_effect=fake_fetch), \
                self.cloud_route():
            a.run([], "오늘 날씨 어때?")
        self.assertEqual(len(self.cloud), 1)
        self.assertIn("[웹 검색 결과", self.cloud[0])

    def test_model_asks_for_search_with_tag(self):
        """모르는 이름이면 모델이 [[검색: …]]을 쓰고, 앱이 그 검색어로 찾아 다시 묻는다(대화 맥락의 검색어)."""
        replies = ["[[검색: 모두의 AI API 제공 여부]]", "모두의 AI는 API를 제공합니다 [1]."]
        prompts, queries, shown = [], [], []

        def fake_ask(key, prompt, **kw):
            prompts.append(prompt)
            if kw.get("on_delta"):
                kw["on_delta"](replies[0] if len(prompts) == 1 else replies[1])
            return replies[len(prompts) - 1]

        a = agent.Agent("k", None, False, 5, 10, on_status=lambda t: None, on_tool=lambda s, d: None,
                        confirm=lambda *x: True, cancelled=lambda: False, web=True, on_delta=shown.append)
        history = [storage.make_message("user", "모두의 AI는 api 제공을 안 하나?"), storage.make_message("assistant", "확실하지 않습니다.")]
        with patch.object(agent, "ask", fake_ask), patch.object(agent.storage, "search_threads", lambda *x, **k: []), \
                patch.object(web_research, "search", side_effect=lambda q, n: queries.append(q) or RESULTS), \
                patch.object(web_research, "fetch", side_effect=fake_fetch):
            out = a.run(history, "검색을 좀 해봐")
        self.assertEqual(out, "모두의 AI는 API를 제공합니다 [1].")
        self.assertEqual(queries, ["모두의 AI API 제공 여부"])
        self.assertIn("[[검색:", prompts[0])           # 검색을 요청할 수 있다는 안내
        self.assertIn("[웹 검색 결과", prompts[1])
        self.assertNotIn("이 앱은 웹을 찾을 수 있습니다", prompts[1])
        self.assertFalse(any("[[검색" in x for x in shown))   # 검색 요청은 화면에 보이지 않는다

    def test_no_search_tag_without_web(self):
        prompts = []
        a = agent.Agent("k", None, False, 5, 10, on_status=lambda t: None, on_tool=lambda s, d: None,
                        confirm=lambda *x: True, cancelled=lambda: False, web=False)
        with patch.object(agent, "ask", lambda key, prompt, **kw: prompts.append(prompt) or "답"), \
                patch.object(agent.storage, "search_threads", lambda *x, **k: []):
            a.run([], "모두의 AI 알아?")
        self.assertNotIn("[[검색:", prompts[0])

    def test_explicit_search_requests(self):
        self.assertTrue(web_answer.needs_web("모두의 AI API 검색해줘"))
        self.assertFalse(web_answer.needs_web("검색 빨리 해봐"))       # 무엇을 찾을지는 모델이 정한다
        self.assertFalse(web_answer.needs_web("파이썬 코드 버그 찾아 줘"))

if __name__ == "__main__":
    unittest.main()
