# SPDX-FileCopyrightText: 2026 Beomjoon Kim
# SPDX-License-Identifier: AGPL-3.0-only
"""2.9.2: 웹 검색이 자주 실패하던 문제 — DuckDuckGo lite 재시도, 본인 키의 공식 웹 검색, 같은 검색어 기억."""
import os
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import web_research
import web_search_api

ANTHROPIC_RESPONSE = {"content": [
    {"type": "server_tool_use", "id": "s1", "name": "web_search", "input": {"query": "TetraMem founders"}},
    {"type": "web_search_tool_result", "tool_use_id": "s1", "content": [
        {"type": "web_search_result", "url": "https://tetramem.com/about", "title": "About TetraMem", "encrypted_content": "x"},
        {"type": "web_search_result", "url": "https://tracxn.com/tetramem", "title": "TetraMem - Tracxn", "encrypted_content": "y"}]},
    {"type": "text", "text": "TetraMem was founded by ...", "citations": [
        {"type": "web_search_result_location", "url": "https://tetramem.com/about", "title": "About TetraMem",
         "cited_text": "Founded by Miao Hu, Qiangfei Xia and Glenn Ge."}]},
]}
OPENAI_RESPONSE = {"output": [
    {"type": "web_search_call", "action": {"type": "search", "query": "q",
                                            "sources": [{"type": "url", "url": "https://b.example/2"}]}},
    {"type": "message", "content": [{"type": "output_text", "text": "Alpha result. Beta.",
                                     "annotations": [{"type": "url_citation", "url": "https://a.example/1", "title": "A",
                                                      "start_index": 0, "end_index": 12}]}]},
]}


class Resp:
    def __init__(self, status, text="", data=None):
        self.status_code, self.text, self._data = status, text, data

    def json(self):
        return self._data


class ParseTests(unittest.TestCase):
    def test_anthropic(self):
        out = web_search_api.parse_anthropic(ANTHROPIC_RESPONSE)
        self.assertEqual([r["url"] for r in out], ["https://tetramem.com/about", "https://tracxn.com/tetramem"])
        self.assertIn("Miao Hu", out[0]["snippet"])
        # 검색 도구 오류(content가 객체)는 결과 없음
        self.assertEqual(web_search_api.parse_anthropic({"content": [
            {"type": "web_search_tool_result", "content": {"type": "web_search_tool_result_error", "error_code": "max_uses_exceeded"}}]}), [])

    def test_openai(self):
        out = web_search_api.parse_openai(OPENAI_RESPONSE)
        self.assertEqual([r["url"] for r in out], ["https://a.example/1", "https://b.example/2"])
        self.assertEqual(out[0]["snippet"], "Alpha result")

    def test_ddg_lite(self):
        raw = """<table><tr><td><a rel="nofollow" href="//duckduckgo.com/l/?uddg=https%3A%2F%2Fa.example%2Fx&rut=1" class='result-link'>A &amp; B</a></td></tr>
        <tr><td class='result-snippet'>first <b>snippet</b></td></tr>
        <tr><td><a rel="nofollow" href="https://b.example/y" class='result-link'>B</a></td></tr>
        <tr><td class='result-snippet'>second</td></tr></table>"""
        out = web_research.parse_ddg_lite(raw)
        self.assertEqual(out, [{"title": "A & B", "url": "https://a.example/x", "snippet": "first snippet"},
                               {"title": "B", "url": "https://b.example/y", "snippet": "second"}])


class ChainTests(unittest.TestCase):
    def setUp(self):
        web_research._cache.clear()

    def test_ddg_blocked_then_lite(self):
        calls = []

        def fake_http(method, url, **kw):
            calls.append(url)
            if url == web_research.DDG_HTML:
                return Resp(202, "challenge")
            return Resp(200, "<a href=\"https://a.example/x\" class='result-link'>A</a><td class='result-snippet'>s</td>")
        with patch.object(web_research, "http", fake_http), patch.object(web_research, "_has_firecrawl", return_value=False):
            out = web_research.search("TetraMem founders")
        self.assertEqual(out[0]["url"], "https://a.example/x")
        self.assertEqual(calls, [web_research.DDG_HTML, web_research.DDG_LITE])

    def test_ddg_blocked_uses_own_key_search_and_caches(self):
        config = {"anthropic_api_key": "sk-test", "api_mode": "a1"}
        with patch.object(web_research, "http", return_value=Resp(202, "")), \
                patch.object(web_research, "_has_firecrawl", return_value=False), \
                patch("storage.load_config", return_value=config), \
                patch.object(web_search_api, "_anthropic", return_value=web_search_api.parse_anthropic(ANTHROPIC_RESPONSE)) as a, \
                patch.object(web_research, "_wikipedia") as wiki:
            out = web_research.search("TetraMem founders")
            again = web_research.search("tetramem   FOUNDERS")
        self.assertEqual(out[0]["url"], "https://tetramem.com/about")
        self.assertEqual(again, out)
        a.assert_called_once()            # 같은 검색어는 다시 부르지 않는다(비용·차단 줄이기)
        wiki.assert_not_called()

    def test_no_keys_falls_to_wikipedia(self):
        with patch.object(web_research, "http", return_value=Resp(202, "")), \
                patch.object(web_research, "_has_firecrawl", return_value=False), \
                patch("storage.load_config", return_value={}), patch.dict(os.environ, {}, clear=False) as env, \
                patch.object(web_research, "_wikipedia", return_value=[{"title": "W", "url": "https://ko.wikipedia.org/wiki/W", "snippet": ""}]):
            env.pop("ANTHROPIC_API_KEY", None)
            env.pop("OPENAI_API_KEY", None)
            out = web_research.search("무언가")
        self.assertEqual(out[0]["title"], "W")

    def test_key_order_follows_mode(self):
        cfg = {"anthropic_api_key": "a", "openai_api_key": "o", "api_mode": "openai"}
        self.assertEqual([p for p, _ in web_search_api.available_keys(cfg)], ["openai", "anthropic"])
        cfg["api_mode"] = "anthropic"
        self.assertEqual([p for p, _ in web_search_api.available_keys(cfg)], ["anthropic", "openai"])

    def test_anthropic_request_shape(self):
        import api
        seen = {}

        def fake_send(method, url, headers, data, timeout, *a, **k):
            seen.update(url=url, data=data, headers=headers)
            return Resp(200, data=ANTHROPIC_RESPONSE)
        with patch.object(api, "_anthropic_sdk", return_value=None), patch.object(api, "_send", fake_send):
            out = web_search_api._anthropic("TetraMem founders", "sk-test")
        self.assertTrue(seen["url"].endswith("/v1/messages"))
        self.assertEqual(seen["data"]["tools"], [web_search_api.ANTHROPIC_SEARCH_TOOL])
        self.assertEqual(seen["data"]["model"], "claude-haiku-5-5")
        self.assertIn("TetraMem founders", seen["data"]["messages"][0]["content"])
        self.assertEqual(seen["headers"]["x-api-key"], "sk-test")
        self.assertEqual(len(out), 2)

    def test_anthropic_400_retries_basic_tool(self):
        import api
        tools = []

        def fake_send(method, url, headers, data, timeout, *a, **k):
            tools.append(data["tools"][0]["type"])
            return Resp(400, data={}) if len(tools) == 1 else Resp(200, data=ANTHROPIC_RESPONSE)
        with patch.object(api, "_anthropic_sdk", return_value=None), patch.object(api, "_send", fake_send):
            out = web_search_api._anthropic("q", "sk-test")
        self.assertEqual(tools, ["web_search_20260318", "web_search_20250305"])
        self.assertEqual(len(out), 2)


if __name__ == "__main__":
    unittest.main()
