# SPDX-FileCopyrightText: 2026 Beomjoon Kim
# SPDX-License-Identifier: AGPL-3.0-only
"""2.7: Auto 모드에서 모델의 JSON(단계 형식)이 답으로 그대로 보이던 문제(사용자 제보).
작은·로컬·경량 모델이 흔히 내는 '엄격하지 않은 JSON'을 읽고, 그래도 못 읽으면 JSON을 그대로 보이지 않는다.
생각 모델의 <think>…</think>도 답에서 뺀다."""
import json
import os
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import agent as agent_mod  # noqa: E402
import local_ai  # noqa: E402
from agent import clean_reply, parse_action  # noqa: E402
from fake_ollama import FakeOllama  # noqa: E402

LOOSE = {
    "literal newline": ('{"action": "done", "answer": "첫 줄\n둘째 줄"}', "첫 줄\n둘째 줄"),
    "markdown table": ('{"action": "done", "answer": "| a | b |\n|---|---|\n| 1 | 2 |"}', "| a | b |\n|---|---|\n| 1 | 2 |"),
    "tab": ('{"action": "done", "answer": "a\tb"}', "a\tb"),
    "trailing comma": ('{"action": "done", "answer": "답",}', "답"),
    "single quotes": ("{'action': 'done', 'answer': '답'}", "답"),
    "unescaped quotes": ('{"action": "done", "answer": "그는 "안녕"이라고 했다"}', '그는 "안녕"이라고 했다'),
    "think first": ('<think>생각 {괄호}</think>\n{"action": "done", "answer": "답"}', "답"),
    "fenced": ('```json\n{"action": "done", "answer": "여러\n줄"}\n```', "여러\n줄"),
}


class ParseTests(unittest.TestCase):
    def test_loose_json_is_read(self):
        for name, (raw, answer) in LOOSE.items():
            a = parse_action(raw)
            self.assertIsNotNone(a, name)
            self.assertEqual((a["action"], a["answer"]), ("done", answer), name)

    def test_tool_action_with_newlines(self):
        a = parse_action('{"action": "write", "path": "a.md", "content": "# 제목\n본문"}')
        self.assertEqual(a["content"], "# 제목\n본문")

    def test_plain_text_is_not_an_action(self):
        self.assertIsNone(parse_action("그냥 답입니다 {괄호} 포함"))

    def test_clean_reply_never_shows_action_json(self):
        self.assertEqual(clean_reply('{"action": "done", "answer": "첫 줄\n둘째"}'), "첫 줄\n둘째")
        broken = clean_reply('{"action": "done", "answer": 따옴표 없이 깨짐')
        self.assertNotIn('"action"', broken)
        self.assertIn("다시 보내", broken)
        self.assertEqual(clean_reply("평범한 답입니다."), "평범한 답입니다.")
        self.assertEqual(clean_reply("<think>음</think>평범한 답"), "평범한 답")


class AgentLoopTests(unittest.TestCase):
    def run_agent(self, replies):
        def fake_ask(key, prompt, **kw):
            return replies.pop(0)

        class D:   # 컴퓨터 조작 없이 단계 루프를 돌리려고 작업 폴더 없는 desktop 대신 가짜 화면을 쓴다
            coords = "pixel"

            def capture_b64(self):
                return ("image/png", "AAAA"), "화면"
        ag = agent_mod.Agent("k", None, False, 5, 5, on_status=lambda *a: None, on_tool=lambda *a: None,
                             confirm=lambda *a: True, cancelled=lambda: False, desktop=D())
        with patch.object(agent_mod, "ask", fake_ask), patch.object(agent_mod.storage, "search_threads", lambda *a, **k: []):
            return ag.run([], "표로 정리해 줘")

    def test_multiline_done_answer_is_clean(self):
        out = self.run_agent(['{"action": "done", "answer": "## 결과\n| a | b |\n|---|---|\n| 1 | 2 |"}'])
        self.assertTrue(out.startswith("## 결과"))
        self.assertNotIn('"action"', out)

    def test_unreadable_reply_is_not_shown_raw(self):
        # 단계로도, 변환으로도 읽지 못한 JSON 꼴 답
        out = self.run_agent(['{"action": "done", "answer": 깨진', '{"action": 이것도 깨짐'])
        self.assertNotIn('"action"', out)


class JsonAnswerTests(AgentLoopTests):
    """2.8 사용자 제보: 로컬 모델이 없는 단계(explain)를 부르고, 답을 {"summary", "steps"} JSON으로 써서 그대로 보였다."""
    REPORT = json.dumps({"summary": "Pb 6s가 VBM을 이루는 까닭을 정리했습니다.",
                         "steps": [{"step": 1, "description": "원리", "details": ["6s 고립쌍", "I 5p와 반결합"]},
                                   {"step": 2, "description": "더 찾아볼 것", "details": ["최신 논문"]}]}, ensure_ascii=False, indent=1)

    def test_reported_case_is_readable(self):
        tools = []
        out = self.run_agent(['{"action": "explain", "topic": "Pb"}', '{"action": "explain", "topic": "Pb"}', self.REPORT,
                              '{"action": "done", "answer": ' + json.dumps(self.REPORT, ensure_ascii=False) + '}'])
        self.assertNotIn('"summary"', out)
        self.assertNotIn("{", out)
        self.assertIn("Pb 6s가 VBM을 이루는 까닭", out)
        self.assertIn("- 원리", out)
        self.assertIn("  - 6s 고립쌍", out)

    def test_unknown_action_with_text_becomes_the_answer(self):
        out = self.run_agent(['{"action": "explain", "explanation": "Pb 6s 고립쌍 전자가 I 5p와 반결합을 이뤄 VBM을 이룹니다."}'])
        self.assertEqual(out, "Pb 6s 고립쌍 전자가 I 5p와 반결합을 이뤄 VBM을 이룹니다.")

    def test_readable_keeps_normal_text_and_actions(self):
        self.assertEqual(agent_mod.readable("그냥 답입니다 {괄호}"), "그냥 답입니다 {괄호}")
        self.assertEqual(agent_mod.readable('{"action": "read", "path": "a"}'), '{"action": "read", "path": "a"}')
        self.assertEqual(agent_mod.readable("```json\n[\"가\", \"나\"]\n```"), "- 가\n- 나")


class ThinkTests(unittest.TestCase):
    def test_strip(self):
        self.assertEqual(local_ai.strip_think("<think>추론\n중</think>\n\n## 답\n본문"), "## 답\n본문")
        self.assertEqual(local_ai.strip_think("<think>아직 추론 중"), "")
        self.assertEqual(local_ai.strip_think("보통 답"), "보통 답")

    def test_stream_hides_thinking(self):
        fake = FakeOllama()
        self.addCleanup(fake.close)
        fake.replies.append("<think>사용자가 인사를 했다. 친절하게 답하자.</think>\n안녕하세요! 무엇을 도와드릴까요?")
        p = local_ai.OllamaProvider(fake.url)
        seen = []
        res = p.stream(local_ai.LocalRequest(model="qwen2.5:7b", prompt="안녕"), seen.append, None)
        self.assertEqual(res.text, "안녕하세요! 무엇을 도와드릴까요?")
        self.assertTrue(seen)
        self.assertFalse([s for s in seen if "think" in s or "친절하게" in s])


if __name__ == "__main__":
    unittest.main()
