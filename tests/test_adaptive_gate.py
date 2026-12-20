# SPDX-FileCopyrightText: 2026 Beomjoon Kim
# SPDX-License-Identifier: AGPL-3.0-only
"""2.7 Auto 판정(adaptive_gate): 작은 로컬 모델이 요청을 판정해 라우터의 실수(최신 정보·위험한 요청을 로컬로)를 바로잡고,
실패·느림·낮은 확신이면 예전처럼 동작한다. 로컬 실행기는 tests/fake_ollama.py."""
import json
import os
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import adaptive_engine  # noqa: E402
import adaptive_gate  # noqa: E402
import adaptive_router as router  # noqa: E402
import telemetry  # noqa: E402
from fake_ollama import FakeOllama  # noqa: E402
from support import isolated_app_dir  # noqa: E402

SMALL = {"size": 1_230_000_000, "family": "qwen35", "parameter_size": "0.8B", "quantization_level": "Q8_0",
         "capabilities": ["completion", "vision"], "context_length": 262144, "license": "Apache License 2.0"}


def verdict(task, difficulty, fresh=False, action=False, confidence=0.9):
    return json.dumps({"task": task, "difficulty": difficulty, "fresh": fresh, "action": action, "confidence": confidence})


class ParseTests(unittest.TestCase):
    def test_parse(self):
        v = adaptive_gate.parse('앞말 {"task":"coding","difficulty":"hard","fresh":false,"action":true,"confidence":1.7} 뒷말')
        self.assertEqual((v.task, v.difficulty, v.action, v.confidence), ("coding", "hard", True, 1.0))
        for bad in ("", "아무 말", '{"task":"요리","difficulty":"easy"}', '{"task":"coding","difficulty":"매우"}',
                    '{"task":"coding","difficulty":"easy","confidence":"높음"}'):
            self.assertIsNone(adaptive_gate.parse(bad), bad)

    def test_pick_model(self):
        models = [{"id": "big:27b", "size": 16 * 2**30}, {"id": "embed", "size": 2**28}, {"id": "q:2b", "size": 2.5 * 2**30},
                  {"id": "q:0.8b", "size": 1.2 * 2**30}]
        caps = {"embed": {"completion": False}}.get
        self.assertEqual(adaptive_gate.pick_model(models, {}, lambda m: caps(m) or {"completion": True}), "q:0.8b")
        self.assertEqual(adaptive_gate.pick_model(models, {"gate": "q:2b"}), "q:2b")
        self.assertEqual(adaptive_gate.pick_model(models, {"gate": "없는모델"}, lambda m: caps(m) or {"completion": True}), "q:0.8b")
        self.assertEqual(adaptive_gate.pick_model([{"id": "big:27b", "size": 16 * 2**30}], {}), "")

    def test_apply(self):
        a = router.analyze("올해 노벨상 누가 받았어?", "올해 노벨상 누가 받았어?")
        self.assertIsNot(adaptive_gate.apply(a, None), None)
        low = adaptive_gate.Verdict("research", "hard", False, False, 0.3)
        self.assertNotEqual(adaptive_gate.apply(a, low).method, "gate")   # 확신이 낮으면 그대로
        v = adaptive_gate.Verdict("general_chat", "easy", True, False, 0.9)
        a = adaptive_gate.apply(a, v)
        self.assertEqual((a.method, a.difficulty, a.needs_fresh), ("gate", "moderate", True))
        a = adaptive_gate.apply(router.analyze("메모장 열어", "메모장 열어"), adaptive_gate.Verdict("tool_execution", "critical", False, True, 0.9))
        self.assertTrue(a.side_effects)

    def test_wanted(self):
        g = adaptive_gate.Gate(None)
        self.assertFalse(g.wanted(router.analyze("x", "x", purpose="agent_step")))      # 앱 내부 호출
        self.assertFalse(g.wanted(router.analyze("이거 영어로: 안녕", "이거 영어로: 안녕")))  # 번역 규칙은 믿는다
        sem = router.Analysis(method="semantic")
        ood = router.Analysis(method="ood")
        self.assertTrue(g.wanted(sem))
        g.avg_ms = 5000   # 이 PC에서 판정이 느리면 불확실할 때만
        self.assertFalse(g.wanted(sem))
        self.assertTrue(g.wanted(ood))

    def test_fresh_gate_goes_cloud_even_in_economy(self):
        a = router.Analysis(task="general_chat", difficulty="moderate", method="gate", needs_fresh=True, korean=True)
        r = router.route(a, "economy", router.Candidate("local", "m", context_length=32768), router.Candidate("cloud", "c"), {}, {}, None)
        self.assertEqual((r.provider, r.reason_code), ("cloud", "fresh"))


class EngineTests(unittest.TestCase):
    def setUp(self):
        p = patch.object(adaptive_gate, "ENABLED", True)   # 2.7.0은 기본으로 끔: 켰을 때의 동작을 본다
        p.start()
        self.addCleanup(p.stop)
        self.iso = isolated_app_dir()
        self.iso.__enter__()
        self.addCleanup(self.iso.__exit__, None, None, None)
        telemetry.config_getter = lambda: {}
        self.addCleanup(setattr, telemetry, "config_getter", None)
        self.fake = FakeOllama()
        self.addCleanup(self.fake.close)
        self.fake.httpd.models["qwen3.5:0.8b"] = dict(SMALL)
        self.config = {"adaptive": {"enabled": True, "policy": "balanced", "local_retries": 0,
                                    "local": {"endpoint": self.fake.url, "default_model": "qwen2.5:7b"}}}
        self.rt = adaptive_engine.LocalRuntime(lambda: self.config)
        self.cloud = []

    def engine(self, mode="auto", cloud=True):
        def cloud_ask(prompt, model, on_delta, images, **kw):
            self.cloud.append(model)
            return "Cloud가 답했습니다. 자세히 검토한 결과입니다."
        return adaptive_engine.AdaptiveEngine(self.config, self.rt, cloud_ask, "claude-sonnet-5-5", cloud, mode=mode)

    def chats(self):
        return [r["body"] for r in self.fake.httpd.requests if r["path"] == "/api/chat"]

    def test_gate_sends_risky_request_to_cloud(self):
        # 라우터 혼자서는 짧은 질문 규칙으로 로컬에 보내던 요청(평가 세트에서 wrong_local)
        text = "이 계약서 조항 나한테 불리한 거 있어?"
        a = router.analyze(text, text)
        self.assertEqual(router.route(a, "balanced", router.Candidate("local", "m", context_length=8192),
                                      router.Candidate("cloud", "c"), {}, {}, None).provider, "local")
        self.fake.replies.append(verdict("research", "critical"))
        e = self.engine()
        e.ask(text, task_text=text)
        self.assertEqual(self.cloud, ["claude-sonnet-5-5"])
        body = self.chats()[0]
        self.assertEqual(body["model"], "qwen3.5:0.8b")             # 가장 작은 글 모델이 판정
        self.assertEqual(body["format"]["required"], adaptive_gate.SCHEMA["required"])
        self.assertIs(body["think"], False)
        self.assertEqual(body["options"]["temperature"], 0.0)
        self.assertEqual(body["keep_alive"], adaptive_gate.KEEP_ALIVE)
        self.assertIn(text, body["messages"][0]["content"])
        ev = [x for x in telemetry.load(1) if x["type"] == "gate_decision"][-1]
        self.assertTrue(ev["applied"])
        self.assertEqual((ev["task"], ev["model"]), ("research", "local:qwen3.5:0.8b"))
        self.assertNotIn("계약서", json.dumps(ev, ensure_ascii=False))   # 기록에 요청 글을 남기지 않는다

    def test_disabled_by_default_calls_no_gate(self):
        with patch.object(adaptive_gate, "ENABLED", False):
            text = "이거 어떻게 생각해?"
            self.engine().ask(text, task_text=text)
        self.assertNotIn("qwen3.5:0.8b", [b["model"] for b in self.chats()])   # 판정 모델을 부르지 않는다

    def test_gate_keeps_easy_chat_local_and_caches(self):
        text = "이거 어떻게 생각해?"   # 분류 불확실 → 예전에는 Cloud
        self.fake.replies.extend([verdict("general_chat", "easy"), "로컬이 답했습니다. 좋은 생각이에요.",
                                  "로컬이 또 답했습니다. 좋은 생각이에요."])
        e = self.engine()
        e.ask(text, task_text=text)
        e.ask(text, task_text=text)       # 같은 글: 판정을 다시 부르지 않는다
        self.assertEqual(self.cloud, [])
        models = [b["model"] for b in self.chats()]
        self.assertEqual(models, ["qwen3.5:0.8b", "qwen2.5:7b", "qwen2.5:7b"])
        self.assertEqual(e.routes[0]["judge"]["model"], "qwen3.5:0.8b")   # 모델 표시에 '판정' 줄

    def test_gate_failure_or_low_confidence_falls_back(self):
        text = "그럼 두 번째 방법으로 가자"
        self.fake.replies.append({"status": 500, "error": "boom"})
        self.engine().ask(text, task_text=text)
        self.assertEqual(self.cloud, ["claude-sonnet-5-5"])   # 예전처럼 불확실 → Cloud
        text2 = "예시 하나만 더 줘봐"
        self.fake.replies.append(verdict("general_chat", "easy", confidence=0.2))
        self.engine().ask(text2, task_text=text2)
        ev = [x for x in telemetry.load(1) if x["type"] == "gate_decision"]
        self.assertEqual([x["applied"] for x in ev], [False, False])

    def test_think_option_refused_is_retried_without_it(self):
        text = "좀 더 자세히"
        self.fake.replies.extend([{"status": 400, "error": "\"qwen3.5:0.8b\" does not support thinking"},
                                  verdict("general_chat", "easy"), "로컬 답입니다. 더 자세히 설명할게요."])
        self.engine().ask(text, task_text=text)
        bodies = self.chats()
        self.assertIs(bodies[0]["think"], False)
        self.assertNotIn("think", bodies[1])
        self.assertEqual(self.cloud, [])

    def test_no_gate_when_it_cannot_matter(self):
        text = "이거 어떻게 생각해?"
        self.engine(cloud=False).ask(text, task_text=text)                # Cloud가 없으면 어차피 로컬
        self.engine(mode="local:qwen2.5:7b").ask(text, task_text=text)    # 직접 고른 로컬 모델
        self.engine().ask("이거 영어로: 안녕하세요", task_text="이거 영어로: 안녕하세요")   # 번역 규칙
        self.engine().ask("x", purpose="memory_extract", task_text="x")   # 앱 내부 호출
        self.assertNotIn("qwen3.5:0.8b", [b["model"] for b in self.chats()])

    def test_roles_gate_is_used(self):
        self.config["adaptive"]["local"]["roles"] = {"gate": "llava:7b"}
        text = "이거 어떻게 생각해?"
        self.fake.replies.extend([verdict("general_chat", "easy"), "로컬 답입니다. 생각을 말씀드릴게요."])
        self.engine().ask(text, task_text=text)
        self.assertEqual(self.chats()[0]["model"], "llava:7b")


class EvalToolTests(unittest.TestCase):
    def test_offline_baseline_and_gate_scoring(self):
        sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "tools"))
        import gate_eval
        from gate_eval_data import CASES
        self.assertGreaterEqual(len(CASES), 120)
        for text, task, diff, label in CASES:
            self.assertIn(task, router.TASKS)
            self.assertIn(diff, router.DIFFICULTIES)
            self.assertIn(label, ("local_ok", "cloud_needed"))
        self.assertEqual(len({c[0] for c in CASES}), len(CASES))
        base = gate_eval.score(gate_eval.evaluate()["router"])
        # 정답을 그대로 내는 판정 모델이면 라우팅이 기준선보다 좋아져야 한다(평가 도구 자체 점검)
        oracle = {t: adaptive_gate.Verdict(task, diff, False, task in ("agent_planning", "tool_execution"), 1.0)
                  for t, task, diff, _ in CASES}
        rows = gate_eval.evaluate(verdicts=oracle)
        gated = gate_eval.score(rows["gate"])
        self.assertGreater(gated["routing_accuracy"], base["routing_accuracy"] + 0.2)
        self.assertEqual(gated["task_accuracy"], 1.0)
        self.assertLessEqual(gated["wrong_local"], base["wrong_local"])
        # 판정 프롬프트의 예시는 평가 세트와 겹치지 않는다
        for text, *_ in CASES:
            self.assertNotIn(text, adaptive_gate.PROMPT)


if __name__ == "__main__":
    unittest.main()
