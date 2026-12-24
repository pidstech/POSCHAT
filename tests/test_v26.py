# SPDX-FileCopyrightText: 2026 Beomjoon Kim
# SPDX-License-Identifier: AGPL-3.0-only
"""2.6: 음성 입출력(voice_api), 로컬 모델의 컴퓨터 조작(비율 좌표·vision 확인), 기본 모델 Claude Sonnet 5.5."""
import os
import sys
import threading
import time
import unittest
from unittest.mock import patch

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import agent as agent_mod  # noqa: E402
import api  # noqa: E402
import desktop_agent  # noqa: E402
import stt  # noqa: E402
import voice_api  # noqa: E402
from test_desktop_agent import FakeDesktop, quick  # noqa: E402


class DefaultModelTests(unittest.TestCase):
    def test_sonnet_is_default(self):
        self.assertEqual(api.DEFAULT_MODEL, "claude-sonnet-5-5")
        self.assertEqual(api.MODELS[0][0], "claude-sonnet-5-5")
        self.assertEqual(len({m for m, _ in api.MODELS}), len(api.MODELS))   # 한 번씩만
        self.assertEqual(api.ApiSettings.from_config({"api_mode": "chat_completions"}).model, "claude-sonnet-5-5")

    def test_responses_mode_keeps_gpt(self):
        self.assertTrue(all(m.startswith("gpt-") for m, _ in api.RESPONSES_MODELS))
        self.assertEqual(api.default_model("responses"), "gpt-5.1-gs-2025-11-13")

    def test_models_json_matches(self):
        import json
        root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        with open(os.path.join(root, "models.json"), encoding="utf-8") as f:
            data = json.load(f)
        self.assertEqual(data["chat_completions"][0]["id"], "claude-sonnet-5-5")


class Norm1000Tests(unittest.TestCase):
    def test_ratio_coordinates_scale_to_screen(self):
        fake = FakeDesktop()   # 2560x1440
        da = quick(DesktopAgent := desktop_agent.DesktopAgent(fake, coords="norm1000", edge=desktop_agent.LOCAL_EDGE))
        _, note = da.capture()
        self.assertIn("0~1000", note)
        self.assertEqual(da.image_size, (1024, 576))
        da.click(500, 500)
        self.assertIn(("click", 1280, 720, "left", 1), fake.calls)
        da.click(1000, 1000)
        click = [c for c in fake.calls if c[0] == "click"][-1]
        self.assertLessEqual(click[1], 2559)
        self.assertLessEqual(click[2], 1439)
        with self.assertRaises(desktop_agent.DesktopError):
            da.click(1001, 10)
        self.assertEqual(DesktopAgent.coords, "norm1000")

    def test_unknown_mode_falls_back_to_pixel(self):
        self.assertEqual(desktop_agent.DesktopAgent(FakeDesktop(), coords="??").coords, "pixel")

    def test_prompt_tells_model_the_coordinate_system(self):
        for mode, word in (("norm1000", "0~1000으로 나눈 비율 좌표"), ("pixel", "픽셀 기준")):
            prompts = []

            def fake_ask(key, prompt, **kw):
                prompts.append(prompt)
                return '{"action": "done", "answer": "끝"}'

            da = quick(desktop_agent.DesktopAgent(FakeDesktop(), coords=mode))
            ag = agent_mod.Agent("key", None, False, 5, 5, on_status=lambda *a: None, on_tool=lambda *a: None,
                                 confirm=lambda *a: True, cancelled=lambda: False, desktop=da)
            with patch.object(agent_mod, "ask", fake_ask), patch.object(agent_mod.storage, "search_threads", lambda *a, **k: []):
                ag.run([], "아무거나")
            self.assertIn(word, prompts[0])
            self.assertNotIn("{coords}", prompts[0])


class BridgeCase(unittest.TestCase):
    def setUp(self):
        import main
        from support import isolated_app_dir

        env = patch.dict(os.environ, {"POSTECH_GENAI_API_KEY": "", "ANTHROPIC_API_KEY": ""})
        env.start()
        self.addCleanup(env.stop)
        self.iso = isolated_app_dir()
        self.iso.__enter__()
        self.addCleanup(self.iso.__exit__, None, None, None)
        self.bridge = main.Bridge()
        self.addCleanup(setattr, api, "cloud_guard", None)
        self.addCleanup(self.bridge._events.stop)
        self.addCleanup(self.bridge._mcp.shutdown)
        self.events = []
        self.bridge._push = self.events.append


class DesktopLocalTests(BridgeCase):
    def setUp(self):
        super().setUp()
        from fake_ollama import FakeOllama
        self.fake = FakeOllama()
        self.addCleanup(self.fake.close)
        self.bridge.adaptive_save({"endpoint": self.fake.url, "enabled": True})

    def test_cloud_thread_is_not_local(self):
        self.assertEqual(self.bridge._desktop_local("claude-sonnet-5-5"), ("", ""))

    def test_vision_local_model_is_used(self):
        self.assertEqual(self.bridge._desktop_local("local:llava:7b"), ("llava:7b", ""))

    def test_text_only_local_model_is_refused(self):
        model, why = self.bridge._desktop_local("local:qwen2.5:7b")
        self.assertEqual(model, "")
        self.assertIn("이미지를 읽지 못해", why)

    def test_local_only_auto_uses_default_model(self):
        self.bridge.adaptive_save({"policy": "local_only"})
        model, why = self.bridge._desktop_local("auto")
        self.assertEqual(model, "")
        self.assertIn("기본 로컬 모델", why)
        self.bridge.adaptive_save({"default_model": "llava:7b"})
        self.assertEqual(self.bridge._desktop_local("auto"), ("llava:7b", ""))

    def test_auto_with_cloud_stays_cloud(self):
        self.assertEqual(self.bridge._desktop_local("auto"), ("", ""))

    def test_refusal_allows_local_vision_model(self):
        with patch.object(type(self.bridge), "_desktop_available", lambda self: True):
            self.assertEqual(self.bridge._desktop_refusal("local:llava:7b"), "")
            self.assertIn("이미지를 읽지 못해", self.bridge._desktop_refusal("local:qwen2.5:7b"))

    def test_qwen_local_model_gets_ratio_coordinates(self):
        import desktop_backend   # 2.9.13: 운영체제마다 백엔드를 고른다(desktop_backend.make)
        with patch.object(desktop_backend, "make", FakeDesktop):
            da = self.bridge._make_desktop_agent("t", lambda: True, "qwen3.5:4b")
            self.assertEqual((da.coords, da.edge), ("norm1000", desktop_agent.LOCAL_EDGE))
            da = self.bridge._make_desktop_agent("t", lambda: True, "gemma4:12b")
            self.assertEqual((da.coords, da.edge), ("pixel", desktop_agent.LOCAL_EDGE))
            da = self.bridge._make_desktop_agent("t", lambda: True, "")
            self.assertEqual((da.coords, da.edge), ("pixel", desktop_agent.MAX_EDGE))


class FakeSession:
    """stt.LiveSession 대신: start하면 말 두 마디를 보내고, 그 뒤로는 조용하다."""
    instances = []

    def __init__(self, engine, on_segment, on_level=None, on_error=None, device=None, **kw):
        self.on_segment, self.on_level = on_segment, on_level
        self.stopped = False
        FakeSession.instances.append(self)

    def start(self):
        def talk():
            self.on_level(0.2, True)
            self.on_segment({"text": "오늘 날씨"})
            self.on_level(0.2, True)
            self.on_segment({"text": "알려 줘"})
        threading.Thread(target=talk, daemon=True).start()

    def stop(self, timeout=120):
        self.stopped = True


class FakeEngine:
    label = "로컬 AI · 한국어"

    def __init__(self, key, language="auto"):
        self.key = key


class VoiceTests(BridgeCase):
    def setUp(self):
        super().setUp()
        FakeSession.instances = []
        for p in (patch.object(stt, "available", return_value=(True, "")),
                  patch.object(stt, "model_installed", return_value=True),
                  patch.object(stt, "vad_installed", return_value=True),
                  patch.object(stt, "LiveSession", FakeSession),
                  patch.object(stt, "LocalEngine", FakeEngine),
                  patch.object(voice_api, "SILENCE_STOP", 0.2)):
            p.start()
            self.addCleanup(p.stop)

    def wait_final(self):
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline:
            finals = [e for e in self.events if e.get("type") == "voice" and e.get("kind") == "final"]
            if finals:
                return finals[-1]
            time.sleep(0.02)
        self.fail("음성 입력이 끝나지 않았습니다")

    def test_listen_until_silence_and_join_text(self):
        r = self.bridge.voice_start()
        self.assertTrue(r["ok"], r)
        self.assertFalse(self.bridge.voice_start()["ok"])   # 한 번에 하나만
        final = self.wait_final()
        self.assertEqual(final["text"], "오늘 날씨 알려 줘")
        self.assertTrue(FakeSession.instances[0].stopped)
        self.assertFalse(self.bridge.voice_state()["listening"])
        texts = [e["text"] for e in self.events if e.get("kind") == "text"]
        self.assertEqual(texts[-1], "오늘 날씨 알려 줘")

    def test_stop_button_ends_now(self):
        with patch.object(voice_api, "SILENCE_STOP", 30):
            self.assertTrue(self.bridge.voice_start()["ok"])
            time.sleep(0.1)
            self.bridge.voice_stop()
            self.assertEqual(self.wait_final()["text"], "오늘 날씨 알려 줘")

    def test_no_speech_gives_notice(self):
        class Quiet(FakeSession):
            def start(self):
                pass
        with patch.object(stt, "LiveSession", Quiet), patch.object(voice_api, "NO_SPEECH", 0.2):
            self.assertTrue(self.bridge.voice_start()["ok"])
            final = self.wait_final()
        self.assertEqual(final["text"], "")
        self.assertIn("들리지 않았습니다", final["notice"])

    def test_needs_model(self):
        with patch.object(stt, "model_installed", return_value=False):
            r = self.bridge.voice_start()
        self.assertFalse(r["ok"])
        self.assertTrue(r["need_model"])
        self.assertEqual(r["model"], stt.DEFAULT_MODEL)

    def test_po_recording_blocks_mic(self):
        self.bridge._po_session = object()
        try:
            r = self.bridge.voice_start()
        finally:
            self.bridge._po_session = None
        self.assertFalse(r["ok"])
        self.assertIn("PO노트", r["error"])

    def test_options_saved(self):
        self.assertEqual(self.bridge.voice_state()["options"], {"read": False, "autosend": False})
        r = self.bridge.voice_set_options({"read": True, "bogus": 1})
        self.assertEqual(r["options"], {"read": True, "autosend": False})
        self.assertTrue(self.bridge._config["voice"]["read"])
        self.assertEqual(self.bridge.get_state()["voice"]["options"]["read"], True)
        st = self.bridge.voice_state()
        self.assertTrue(st["model_size"].endswith("MB"))


if __name__ == "__main__":
    unittest.main()
