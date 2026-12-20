# SPDX-FileCopyrightText: 2026 Beomjoon Kim
# SPDX-License-Identifier: AGPL-3.0-only
"""2.8 로컬 모델의 긴 대화 압축(local_history)과 문맥 크기 유지(sticky_ctx)."""
import os
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))
sys.path.insert(0, HERE)

import adaptive_engine  # noqa: E402
import local_history  # noqa: E402
import telemetry  # noqa: E402
from fake_ollama import FakeOllama  # noqa: E402
from support import isolated_app_dir  # noqa: E402

LONG_A = "어시스턴트: " + "첫 번째 긴 답입니다. 예산은 3억 원으로 정했습니다. " * 90
LONG_B = "어시스턴트: " + "두 번째 긴 답입니다. 일정은 3월로 미뤘습니다. " * 90


def prompt_with(msgs, req="다음은 뭐 해야 해?"):
    return "[지침]\n한국어로 답하세요.\n\n[이전 대화]\n" + "\n\n".join(msgs) + "\n\n[현재 요청]\n" + req


class CompressTests(unittest.TestCase):
    def setUp(self):
        self.s = local_history.Summaries(lambda: None)

    def test_short_history_unchanged(self):
        p = prompt_with(["사용자: 안녕", "어시스턴트: 안녕하세요"])
        self.assertEqual(local_history.compress(p, self.s), (p, 0, []))

    def test_old_long_messages_cut_then_summarized(self):
        msgs = ["사용자: 예산 정해 줘", LONG_A, "사용자: 일정은?", LONG_B, "사용자: 좋아", "어시스턴트: 네", "사용자: 그리고", "어시스턴트: 네네"]
        p = prompt_with(msgs)
        out, n, todo = local_history.compress(p, self.s)
        self.assertEqual(n, 2)                         # 오래된 긴 답 둘
        self.assertLess(len(out), len(p) // 2)
        self.assertIn("…(줄임)", out)
        self.assertTrue(out.endswith("[현재 요청]\n다음은 뭐 해야 해?"))
        self.assertIn("사용자: 그리고", out)            # 최근 4개는 원문
        self.assertEqual(len(todo), 2)
        self.s.put(todo[0], "예산은 3억 원.")
        self.s.put(todo[1], "일정은 3월로 미룸.")
        out2, n2, todo2 = local_history.compress(p, self.s)
        self.assertIn("어시스턴트: (요약) 예산은 3억 원.", out2)
        self.assertEqual(todo2, [])
        out3, _, _ = local_history.compress(p, self.s)
        self.assertEqual(out2, out3)                    # 같은 대화면 같은 글(실행기 캐시를 다시 쓴다)

    def test_recent_long_message_kept_whole(self):
        msgs = ["사용자: " + "붙여 넣은 문서 " * 600, "어시스턴트: 받았습니다"]
        p = prompt_with(msgs, "그 문서 요약해 줘")
        self.assertEqual(local_history.compress(p, self.s)[1], 0)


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

    def engine(self):
        return adaptive_engine.AdaptiveEngine(self.config, self.rt, lambda *a, **k: "Cloud", "claude-sonnet-5-5", False,
                                              mode="local:qwen2.5:7b")

    def bodies(self):
        return [r["body"] for r in self.fake.httpd.requests if r["path"] == "/api/chat"]

    def test_background_summary_then_reused(self):
        msgs = ["사용자: 예산 정해 줘", LONG_A, "사용자: 일정은?", LONG_B, "사용자: 좋아", "어시스턴트: 네", "사용자: 그리고", "어시스턴트: 네네"]
        p = prompt_with(msgs)
        self.fake.replies.extend(["다음은 발표 준비입니다."] + ["요약: 예산 3억."] * 10)
        e = self.engine()
        e.ask(p, task_text="다음은 뭐 해야 해?")
        self.assertEqual(e.routes[-1]["compressed"], 2)
        self.assertIn("…(줄임)", self.bodies()[0]["messages"][-1]["content"])
        self.rt.summaries.wait_idle()
        jobs = self.bodies()[1:]
        self.assertTrue(jobs)                                          # 답을 끝낸 뒤 뒤에서 요약
        self.assertTrue(all(b["options"]["num_ctx"] == self.bodies()[0]["options"]["num_ctx"] for b in jobs))  # 같은 문맥 크기
        self.fake.replies.append("두 번째 답입니다.")
        e.ask(p, task_text="다음은 뭐 해야 해?")
        sent = [b for b in self.bodies() if "[현재 요청]" in b["messages"][-1]["content"]][-1]["messages"][-1]["content"]
        self.assertIn("(요약) 요약: 예산 3억.", sent)

    def test_context_size_is_sticky(self):
        self.fake.replies.extend(["긴 답입니다.", "짧은 답입니다."])
        e = self.engine()
        e.ask("[요청]\n" + "아주 긴 자료입니다. " * 2500, task_text="정리")
        big = self.bodies()[-1]["options"]["num_ctx"]
        self.assertGreater(big, 8192)
        e.ask("짧은 질문", task_text="짧은 질문")
        self.assertEqual(self.bodies()[-1]["options"]["num_ctx"], big)          # 줄이지 않아 모델을 다시 불러오지 않는다


if __name__ == "__main__":
    unittest.main()
