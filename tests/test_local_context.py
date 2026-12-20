# SPDX-FileCopyrightText: 2026 Beomjoon Kim
# SPDX-License-Identifier: AGPL-3.0-only
"""2.6.1 로컬 모델 문맥 넘침: 'the prompt is longer than the context length' 오류가 나지 않게, 요청마다 문맥(num_ctx)을
필요한 만큼 키우고(모델 한도·메모리 안에서), 그래도 넘치면 가운데(오래된 기록)를 줄이고, 실행기가 거절하면 한 번 더 줄인다."""
import os
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import adaptive_engine  # noqa: E402
import adaptive_router  # noqa: E402
import local_ai  # noqa: E402
import telemetry  # noqa: E402
from fake_ollama import FakeOllama  # noqa: E402
from support import isolated_app_dir  # noqa: E402

GB = 2**30


class PlanTests(unittest.TestCase):
    def test_cap_respects_model_and_memory(self):
        self.assertEqual(adaptive_engine.context_cap(8192, 32768, 8 * GB), 32768)       # 모델 한도
        self.assertEqual(adaptive_engine.context_cap(8192, 262144, 100 * GB), 131072)   # 상한
        self.assertEqual(adaptive_engine.context_cap(8192, 262144, 0), 8192)            # 메모리 여유 없음 → 설정값
        self.assertEqual(adaptive_engine.context_cap(8192, 4096, 8 * GB), 4096)         # 설정보다 작은 모델
        self.assertEqual(adaptive_engine.context_cap(8192, 262144, 1 * GB), 8192 + 16000)

    def test_plan_grows_in_steps(self):
        self.assertEqual(adaptive_engine.plan_context(1000, 0, 8192, 131072), (8192, None))
        self.assertEqual(adaptive_engine.plan_context(7000, 0, 8192, 131072), (16384, None))   # 답 쓸 자리까지
        self.assertEqual(adaptive_engine.plan_context(5000, 2, 8192, 131072), (16384, None))   # 이미지도 센다
        ctx, room = adaptive_engine.plan_context(50000, 0, 8192, 32768)
        self.assertEqual(ctx, 32768)
        self.assertEqual(room, 32768 - adaptive_engine.CTX_OUT_RESERVE)

    def test_trim_keeps_head_and_tail(self):
        head = "[규칙] JSON으로만 답하세요.\n" * 20
        prompt = head + "옛 기록 " * 5000 + "\n[요청] 마지막 질문입니다"
        out, cut = adaptive_engine.trim_middle(prompt, 3000, len(head))
        self.assertGreater(cut, 0)
        self.assertLessEqual(adaptive_router.estimate_tokens(out), 3000)
        self.assertTrue(out.startswith(head))
        self.assertTrue(out.endswith("[요청] 마지막 질문입니다"))
        self.assertIn("생략했습니다", out)
        self.assertEqual(adaptive_engine.trim_middle("짧은 글", 3000), ("짧은 글", 0))


class EngineTests(unittest.TestCase):
    def setUp(self):
        self.iso = isolated_app_dir()
        self.iso.__enter__()
        self.addCleanup(self.iso.__exit__, None, None, None)
        telemetry.config_getter = lambda: {}
        self.addCleanup(setattr, telemetry, "config_getter", None)
        self.fake = FakeOllama()
        self.addCleanup(self.fake.close)
        self.fake.httpd.enforce_ctx = True
        self.fake.httpd.models["qwen2.5:7b"]["context_length"] = 32768
        self.config = {"adaptive": {"enabled": True, "policy": "local_only", "local_retries": 0,
                                    "local": {"endpoint": self.fake.url, "default_model": "qwen2.5:7b"}}}
        self.rt = adaptive_engine.LocalRuntime(lambda: self.config)
        res = {"reliable": True, "ram_available": 32 * GB, "gpus": []}
        p = patch.object(local_ai, "system_resources", return_value=res)
        p.start()
        self.addCleanup(p.stop)

    def engine(self, mode="auto"):
        return adaptive_engine.AdaptiveEngine(self.config, self.rt, lambda *a: "Cloud", "claude-sonnet-5-5", False, mode=mode)

    def test_long_conversation_grows_context_instead_of_failing(self):
        # 예전: num_ctx 8192 고정이라 1만 자가 넘는 대화가 400으로 실패했다
        self.fake.replies.append("긴 대화의 요점을 정리했습니다. 예산과 일정이 핵심입니다.")
        prompt = "[이전 대화]\n" + "회의 내용을 정리한 기록입니다. " * 700 + "\n[요청] 지금까지 대화를 요약해 줘"
        e = self.engine()
        out = e.ask(prompt, task_text="지금까지 대화를 요약해 줘")
        self.assertIn("요점", out)
        self.assertGreaterEqual(self.fake.httpd.ctx_seen[-1], 16384)
        self.assertNotIn("trimmed", e.routes[-1])   # 키워서 들어갔으니 줄이지 않았다

    def test_manual_local_model_too_long_is_trimmed(self):
        # 직접 고른 로컬 모델(라우터를 거치지 않는 길)도 모델 한도(32768)를 넘으면 가운데를 줄여 보낸다
        self.fake.replies.append("요약입니다. 마지막 질문에 답합니다.")
        head = "[규칙]\n한국어로 답하세요.\n"
        prompt = head + "아주 오래된 대화 " * 6000 + "\n[요청] 마지막 질문"
        e = self.engine("local:qwen2.5:7b")
        out = e.ask(prompt, task_text="마지막 질문")
        self.assertIn("요약", out)
        self.assertEqual(self.fake.httpd.ctx_seen[-1], 32768)
        self.assertGreater(e.routes[-1]["trimmed"], 0)
        sent = self.fake.httpd.requests[-1]["body"]["messages"][-1]["content"]
        self.assertTrue(sent.startswith(head))
        self.assertTrue(sent.endswith("[요청] 마지막 질문"))

    def test_runner_refusal_is_retried_smaller(self):
        # 어림이 빗나가 실행기가 거절해도(여기서는 어림보다 토큰을 많이 쓰는 글) 한 번 더 줄여서 성공한다
        self.fake.replies.append("다시 줄여서 답했습니다.")
        prompt = "abc " * 40000 + "\n[요청] 끝"   # 영어는 3.5자=1토큰으로 어림하지만 가짜 실행기는 글자 수로 센다
        e = self.engine("local:qwen2.5:7b")
        out = e.ask(prompt, task_text="끝")
        self.assertIn("줄여서", out)
        errors = [a for a in e.routes[-1]["attempts"] if a.get("error") == "context"]
        self.assertEqual(len(errors), 1)

    def test_too_many_images_gives_clear_error(self):
        self.fake.httpd.models["qwen2.5:7b"]["context_length"] = 4096
        imgs = [("image/png", "AAAA")] * 3
        with self.assertRaises(adaptive_engine.AdaptiveError) as cm:
            self.engine("local:qwen2.5:7b").ask("화면을 봐 줘", task_text="화면을 봐 줘", images=imgs)
        self.assertIn("이미지 3개", str(cm.exception))

    def test_router_uses_grown_context(self):
        cand, why = self.rt.candidate("qwen2.5:7b")
        self.assertEqual(why, "")
        self.assertEqual(cand.context_length, 32768)


if __name__ == "__main__":
    unittest.main()
