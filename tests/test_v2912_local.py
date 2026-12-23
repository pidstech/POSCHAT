# SPDX-FileCopyrightText: 2026 Beomjoon Kim
# SPDX-License-Identifier: AGPL-3.0-only
"""2.9.12 로컬 AI 고도화·효율화(사용자 요청: "로컬 AI 지금 쓸 수 없는 수준", "코딩은 엄청 잘하는 모델").

- 코딩 전용 모델(local_setup.CODING)을 간편 설정에서 받고, 받으면 코딩 담당(roles.code)이 된다(기본 로컬 모델은 그대로).
- PO 모드(예전 '자동')에서 코드 작업은 코딩 담당 모델이 맡는다(adaptive_router.route_coding). 실패하면 정책만큼 Cloud.
- 생각(thinking) 단계: 에이전트 단계·JSON에서는 끄고 어려운 대화만 켠다. gpt-oss는 단계(low·medium). 모델은 30분 메모리에.
- Code 화면의 /model."""
import os
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import adaptive_engine  # noqa: E402
import adaptive_router as router  # noqa: E402
import local_ai  # noqa: E402
import local_setup  # noqa: E402
import telemetry  # noqa: E402
from fake_ollama import MODELS, FakeOllama  # noqa: E402
from support import isolated_app_dir  # noqa: E402

GB = 2**30
CODER = dict(MODELS["qwen2.5:7b"], family="qwen2", parameter_size="7.6B")
THINKER = dict(MODELS["qwen2.5:7b"], family="qwen35", capabilities=["completion", "tools", "thinking"])


class CodingCatalogTests(unittest.TestCase):
    def test_candidates_listed_with_licenses(self):
        ids = [m["id"] for m in local_setup.CODING]
        self.assertEqual(ids, ["qwen2.5-coder:7b", "qwen2.5-coder:14b", "gpt-oss:20b", "devstral-small-2:24b", "qwen3-coder:30b"])
        self.assertTrue(all(m["license"] == "Apache-2.0" and m["size"] > 4 * GB for m in local_setup.CODING))
        self.assertTrue(local_setup.is_coding("gpt-oss:20b"))
        self.assertFalse(local_setup.is_coding("qwen3.5:4b"))
        self.assertEqual(local_setup.find("qwen3-coder:30b")["tier"], "코딩 · 최고")

    def test_coding_pick_by_laptop(self):
        def pick(res):
            rec = local_setup.recommend(res, None)
            self.assertEqual(sum(o["coding_recommended"] for o in rec["options"]), 1 if rec["coding_pick"] else 0)
            self.assertNotEqual(rec["pick"], rec["coding_pick"])           # 대화 추천은 그대로(코딩 모델은 자동 추천에 넣지 않는다)
            return rec["coding_pick"]
        self.assertEqual(pick({"ram_total": 8 * GB}), "qwen2.5-coder:7b")     # GPU 없는 8GB 노트북
        self.assertEqual(pick({"ram_total": 16 * GB}), "qwen2.5-coder:7b")    # 통짜 14B는 CPU로 너무 느리다
        self.assertEqual(pick({"ram_total": 24 * GB}), "gpt-oss:20b")         # MoE
        self.assertEqual(pick({"ram_total": 32 * GB}), "qwen3-coder:30b")
        self.assertEqual(pick({"ram_total": 16 * GB, "apple_silicon": True}), "qwen2.5-coder:14b")
        self.assertEqual(pick({"ram_total": 64 * GB, "gpus": [{"name": "RTX", "vram_total": 24 * GB}]}), "qwen3-coder:30b")
        self.assertEqual(pick({"ram_total": 4 * GB}), "")
        rec = local_setup.recommend({"ram_total": 16 * GB}, None)
        fam = {o["id"]: o["family"] for o in rec["options"]}
        self.assertEqual(fam["qwen2.5-coder:7b"], "coding")
        self.assertEqual(fam["granite4:micro-h"], "mamba")
        order = [o["family"] for o in rec["options"]]
        self.assertEqual(order, sorted(order, key=["transformer", "coding", "mamba"].index))   # 일반 → 코딩 → Mamba


class RouteCodingTests(unittest.TestCase):
    def cand(self, **kw):
        return router.Candidate(**{"provider": "local", "model": "qwen2.5-coder:7b", "context_length": 32768, "vision": False,
                                   "json": True, "memory_ok": True, **kw})

    def test_coding_goes_to_coder_with_escalation(self):
        a = router.analyze("main.py의 parse 함수 버그 고쳐 줘", "main.py의 parse 함수 버그 고쳐 줘", "code_agent_step")
        cloud = router.Candidate(provider="cloud", model="claude-sonnet-5-5")
        r = router.route_coding(a, "balanced", self.cand(), cloud, {"escalation": True})
        self.assertEqual((r.provider, r.model, r.reason_code, r.escalation, r.fallback_model),
                         ("local", "qwen2.5-coder:7b", "coding_model", True, "claude-sonnet-5-5"))
        r = router.route_coding(a, "local_only", self.cand(), cloud, {"escalation": True})
        self.assertFalse(r.escalation)                       # Local Only는 Cloud로 올리지 않는다

    def test_falls_back_when_coder_cannot(self):
        a = router.analyze("이 화면의 버그 고쳐 줘", "이 화면의 버그 고쳐 줘", "chat", images=True)
        self.assertIsNone(router.route_coding(a, "balanced", self.cand(), None, {}))            # 이미지를 못 읽음
        a = router.analyze("버그 고쳐 줘", "버그 고쳐 줘", "chat")
        self.assertIsNone(router.route_coding(a, "balanced", self.cand(memory_ok=False), None, {}))
        self.assertIsNone(router.route_coding(a, "balanced", None, None, {}))
        stats = {"qwen2.5-coder:7b": {"coding": {"ok": 5, "n": 40}}}
        with patch.object(router, "success_rate", return_value=(0.2, 40)):
            self.assertIsNone(router.route_coding(a, "balanced", self.cand(), None, {}, stats))   # 측정 성공률이 낮음
            self.assertIsNotNone(router.route_coding(a, "local_only", self.cand(), None, {}, stats))

    def test_more_coding_requests_are_recognized(self):
        for text in ("React 컴포넌트에 로딩 상태 추가해 줘", "파이썬 스크립트로 CSV 합치기", "유닛 테스트 만들어 줘"):
            self.assertEqual(router.analyze(text, text, "chat").task, "coding", text)
        for text in ("오늘 점심 뭐 먹지?", "이 논문 요약해 줘"):
            self.assertNotEqual(router.analyze(text, text, "chat").task, "coding", text)


class EngineTests(unittest.TestCase):
    def setUp(self):
        self.iso = isolated_app_dir()
        self.iso.__enter__()
        self.addCleanup(self.iso.__exit__, None, None, None)
        telemetry.config_getter = lambda: {}
        self.addCleanup(setattr, telemetry, "config_getter", None)
        self.fake = FakeOllama()
        self.addCleanup(self.fake.close)
        self.fake.httpd.models["qwen2.5-coder:7b"] = dict(CODER)
        self.fake.httpd.models["qwen3.5:4b"] = dict(THINKER)
        self.fake.httpd.models["gpt-oss:20b"] = dict(THINKER, family="gptoss")
        self.config = {"adaptive": {"enabled": True, "policy": "balanced", "local_retries": 0,
                                    "local": {"endpoint": self.fake.url, "default_model": "qwen3.5:4b",
                                              "roles": {"code": "qwen2.5-coder:7b"}}}}
        self.rt = adaptive_engine.LocalRuntime(lambda: self.config)
        p = patch.object(local_ai, "system_resources", return_value={"reliable": True, "ram_available": 32 * GB, "gpus": []})
        p.start()
        self.addCleanup(p.stop)
        self.cloud = []

    def engine(self, mode="auto"):
        def cloud_ask(prompt, model, on_delta, images, **kw):
            self.cloud.append(model)
            return "Cloud 답"
        return adaptive_engine.AdaptiveEngine(self.config, self.rt, cloud_ask, "claude-sonnet-5-5", True, mode=mode)

    def chats(self):
        return [r["body"] for r in self.fake.httpd.requests if r["path"] == "/api/chat"]

    def test_po_mode_sends_code_to_coder(self):
        e = self.engine()
        self.fake.httpd.replies.append("고친 코드입니다.\n```python\ndef parse(x):\n    return x\n```")
        e.ask("[현재 요청]\nmain.py의 parse 함수 버그 고쳐 줘", task_text="main.py의 parse 함수 버그 고쳐 줘")
        self.assertEqual(self.chats()[-1]["model"], "qwen2.5-coder:7b")
        self.assertEqual(e.routes[-1]["reason_code"], "coding_model")
        # 코딩이 아닌 가벼운 대화는 기본 로컬 모델
        self.fake.httpd.replies.append("점심은 비빔밥 어때요?")
        e.ask("[현재 요청]\n오늘 점심 뭐 먹지?", task_text="오늘 점심 뭐 먹지?")
        self.assertEqual(self.chats()[-1]["model"], "qwen3.5:4b")
        self.assertEqual(self.cloud, [])

    def test_agent_steps_for_coding_goal_use_coder(self):
        e = self.engine()
        self.fake.httpd.replies.append('{"action": "read", "path": "main.py"}')
        e.ask("[목표]\n버그 고쳐 줘\n다음 단계 JSON:", purpose="agent_step", task_text="main.py 버그 고쳐 줘")
        self.assertEqual(self.chats()[-1]["model"], "qwen2.5-coder:7b")
        # 코딩이 아닌 목표의 에이전트 단계는 예전처럼(중요·위험 → Cloud)
        e2 = self.engine()
        e2.ask("[목표]\n날씨 알려 줘\n다음 단계 JSON:", purpose="agent_step", task_text="내일 서울 날씨 알려 줘")
        self.assertEqual(self.cloud, ["claude-sonnet-5-5"])
        # Code 화면의 단계는 늘 코딩 담당
        self.fake.httpd.replies.append('{"action": "list", "path": "."}')
        self.engine().ask("다음 단계 JSON:", purpose="code_agent_step", task_text="정리해 줘")
        self.assertEqual(self.chats()[-1]["model"], "qwen2.5-coder:7b")

    def test_without_coder_old_routing(self):
        self.config["adaptive"]["local"]["roles"] = {}
        e = self.engine()
        e.ask("[목표]\n버그 고쳐 줘\n다음 단계 JSON:", purpose="agent_step", task_text="main.py 버그 고쳐 줘")
        self.assertEqual(self.cloud, ["claude-sonnet-5-5"])

    def test_think_off_for_steps_on_for_hard_chat_and_keep_alive(self):
        e = self.engine("local:qwen3.5:4b")
        self.fake.httpd.replies.append('{"action": "list", "path": "."}')
        e.ask("다음 단계 JSON:", purpose="agent_step", task_text="폴더 봐 줘")
        body = self.chats()[-1]
        self.assertIs(body["think"], False)
        self.assertEqual(body["keep_alive"], "30m")
        self.fake.httpd.replies.append("증명: 귀류법으로 보이면 됩니다. 결론적으로 참입니다.")
        e.ask("[현재 요청]\n소수가 무한히 많음을 증명해 줘", task_text="소수가 무한히 많음을 증명해 줘")
        self.assertIs(self.chats()[-1]["think"], True)
        # 생각 모델이 아니면 think를 보내지 않는다(오래된 실행기·모델이 거절하지 않게)
        self.engine("local:qwen2.5-coder:7b").ask("다음 단계 JSON:", purpose="agent_step", task_text="x")
        self.assertNotIn("think", self.chats()[-1])

    def test_gpt_oss_uses_levels_and_settings(self):
        e = self.engine("local:gpt-oss:20b")
        e.ask("다음 단계 JSON:", purpose="agent_step", task_text="폴더 봐 줘")
        self.assertEqual(self.chats()[-1]["think"], "low")
        self.config["adaptive"]["local"].update(think="on", keep_alive="2h")
        e = self.engine("local:gpt-oss:20b")
        e.ask("다음 단계 JSON:", purpose="agent_step", task_text="폴더 봐 줘")
        self.assertEqual((self.chats()[-1]["think"], self.chats()[-1]["keep_alive"]), ("medium", "2h"))
        self.config["adaptive"]["local"].update(think="off", keep_alive="rm -rf")
        e = self.engine("local:qwen3.5:4b")
        e.ask("[현재 요청]\n소수가 무한히 많음을 증명해 줘", task_text="소수가 무한히 많음을 증명해 줘")
        self.assertEqual((self.chats()[-1]["think"], self.chats()[-1]["keep_alive"]), (False, "30m"))

    def test_old_runner_rejecting_think_is_retried_without(self):
        self.fake.httpd.replies += [{"status": 400, "error": 'registry.ollama.ai/library/qwen3.5:4b does not support thinking'},
                                    "답입니다."]
        out = self.engine("local:qwen3.5:4b").ask("[현재 요청]\n안녕", task_text="안녕")
        self.assertIn("답", out)
        self.assertIn("think", self.chats()[-2])
        self.assertNotIn("think", self.chats()[-1])


class BridgeTests(unittest.TestCase):
    """간편 설정에서 코딩 모델을 받으면 코딩 담당이 되고, 정책 창·Code 화면(/model)에서 고른다."""

    @classmethod
    def setUpClass(cls):
        import ui_harness
        cls.iso = isolated_app_dir()
        cls.data = cls.iso.__enter__()
        cls.bridge, _ = ui_harness.make_bridge(cls.data)

    @classmethod
    def tearDownClass(cls):
        cls.bridge._events.stop()
        cls.bridge._mcp.shutdown()
        cls.iso.__exit__(None, None, None)

    def setUp(self):
        self.fake = FakeOllama()
        self.addCleanup(self.fake.close)
        self.fake.httpd.models["qwen2.5-coder:7b"] = dict(CODER)
        r = self.bridge.adaptive_save({"enabled": True, "endpoint": self.fake.url, "default_model": "qwen2.5:7b"})
        self.assertNotEqual(r.get("ok"), False, r)

    def test_setup_coding_model_sets_role_not_default(self):
        pushed = []
        with patch.object(self.bridge, "_push", side_effect=pushed.append), \
                patch.object(local_setup, "ensure_ollama", lambda *a, **k: None), \
                patch.object(local_ai, "pull_preview", return_value={"size": 1000}):
            self.bridge._ai_pull_cancel = __import__("threading").Event()
            self.bridge._local_setup_work("qwen2.5-coder:7b", True)
        done = [e for e in pushed if e.get("kind") == "setup_done"]
        self.assertTrue(done and done[0]["coding"], pushed[-3:])
        local = adaptive_engine.settings(self.bridge._config)["local"]
        self.assertEqual((local["default_model"], local["roles"].get("code")), ("qwen2.5:7b", "qwen2.5-coder:7b"))
        self.assertEqual(self.bridge.get_state()["config"]["adaptive"]["code_model"], "qwen2.5-coder:7b")
        st = self.bridge.local_setup_state()
        self.assertEqual(st["adaptive"]["code_model"], "qwen2.5-coder:7b")
        self.assertTrue(any(o["family"] == "coding" for o in st["recommendation"]["options"]))

    def test_policy_save_code_model_think_keep_alive(self):
        r = self.bridge.adaptive_save({"code_model": "qwen2.5-coder:7b", "think": "off", "keep_alive": "2h"})
        self.assertNotEqual(r.get("ok"), False, r)
        local = adaptive_engine.settings(self.bridge._config)["local"]
        self.assertEqual((local["roles"]["code"], local["think"], local["keep_alive"]), ("qwen2.5-coder:7b", "off", "2h"))
        self.assertFalse(self.bridge.adaptive_save({"keep_alive": "$(reboot)"}).get("ok", True))
        self.assertFalse(self.bridge.adaptive_save({"code_model": "../../etc"}).get("ok", True))
        self.bridge.adaptive_save({"code_model": ""})
        self.assertNotIn("code", adaptive_engine.settings(self.bridge._config)["local"]["roles"])

    def test_code_screen_model_choice(self):
        r = self.bridge.code_agent_models()
        ids = [o["id"] for o in r["options"]]
        self.assertIn("auto", ids)
        self.assertIn("local:qwen2.5-coder:7b", ids)
        self.assertTrue(self.bridge.code_agent_set_model("local:qwen2.5-coder:7b")["ok"])
        self.assertEqual(self.bridge._ca_model(), "local:qwen2.5-coder:7b")
        self.assertFalse(self.bridge.code_agent_set_model("없는-모델")["ok"])
        self.bridge.adaptive_save({"enabled": False})
        self.assertEqual(self.bridge._ca_model(), "")          # PO 모드를 끄면 기본(설정의 모델)으로
        self.assertFalse(self.bridge.code_agent_set_model("auto")["ok"])
        self.bridge.adaptive_save({"enabled": True})
        self.assertTrue(self.bridge.code_agent_set_model("")["ok"])


if __name__ == "__main__":
    unittest.main()
