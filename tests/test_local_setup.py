# SPDX-FileCopyrightText: 2026 Beomjoon Kim
# SPDX-License-Identifier: AGPL-3.0-only
"""2.6 로컬 모델 간편 설정(local_setup.py, Bridge.local_setup_*): 사양별 추천, Ollama 준비(설치·켜기), 한 번에 받기·설정.
로컬 실행기는 tests/fake_ollama.py를 쓰고, Ollama 설치 파일·서명·실행은 가짜로 바꾼다."""
import os
import sys
import threading
import unittest
from unittest.mock import patch

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import adaptive_gate  # noqa: E402
import local_ai  # noqa: E402
import local_setup  # noqa: E402
from local_setup import GB, SetupError  # noqa: E402

PROFILES = {
    "cpu8": ({"ram_total": 8 * GB}, "qwen3.5:2b"),
    "cpu16": ({"ram_total": 16 * GB}, "qwen3.5:4b"),
    "cpu64": ({"ram_total": 64 * GB}, "qwen3.5:4b"),        # CPU만이면 RAM이 많아도 느리지 않은 크기까지
    "gpu6": ({"ram_total": 16 * GB, "gpus": [{"name": "RTX 3060", "vram_total": 6 * GB}]}, "qwen3.5:4b"),
    "gpu8": ({"ram_total": 16 * GB, "gpus": [{"name": "RTX 4060", "vram_total": 8 * GB}]}, "qwen3.5:9b"),
    "gpu12": ({"ram_total": 32 * GB, "gpus": [{"name": "RTX 4070", "vram_total": 12 * GB}]}, "gemma4:12b"),
    "gpu24": ({"ram_total": 64 * GB, "gpus": [{"name": "RTX 4090", "vram_total": 24 * GB}]}, "qwen3.5:27b"),
    "mac8": ({"ram_total": 8 * GB, "apple_silicon": True}, "qwen3.5:4b"),
    "mac16": ({"ram_total": 16 * GB, "apple_silicon": True}, "gemma4:12b"),
    "mac32": ({"ram_total": 32 * GB, "apple_silicon": True}, "qwen3.5:27b"),
    "unknown": ({}, "qwen3.5:2b"),
}


class RecommendTests(unittest.TestCase):
    def test_catalog_is_valid_and_ordered(self):
        sizes = [m["size"] for m in local_setup.RECOMMENDED]
        self.assertEqual(sizes, sorted(sizes))
        for m in local_setup.RECOMMENDED:
            self.assertTrue(local_ai.valid_model_name(m["id"]), m["id"])
            self.assertTrue(m["name"] and m["note"] and m["tier"])

    def test_pick_per_profile(self):
        for name, (res, want) in PROFILES.items():
            with self.subTest(name):
                rec = local_setup.recommend(res, 500 * GB)
                self.assertEqual(rec["pick"], want)
                self.assertEqual([o["id"] for o in rec["options"] if o["recommended"]], [want])
                picked = next(o for o in rec["options"] if o["id"] == want)
                self.assertTrue(picked["fits"] or name == "unknown")
                self.assertTrue(rec["basis"] and rec["why"])

    def test_bigger_models_are_marked_slow(self):
        rec = local_setup.recommend(PROFILES["cpu16"][0], 500 * GB)
        slow = [o["id"] for o in rec["options"] if not o["fits"]]
        self.assertIn("qwen3.5:9b", slow)
        self.assertIn("qwen3.5:27b", slow)
        self.assertNotIn("qwen3.5:2b", slow)

    def test_disk_space_limits_the_pick(self):
        res = PROFILES["gpu24"][0]
        rec = local_setup.recommend(res, 6 * GB)       # 4B(3.1GB + 여유 2GB)까지만 받을 수 있다
        self.assertEqual(rec["pick"], "qwen3.5:4b")
        self.assertFalse(next(o for o in rec["options"] if o["id"] == "qwen3.5:27b")["disk_ok"])
        rec = local_setup.recommend(res, 1 * GB)
        self.assertEqual(rec["pick"], "")
        self.assertIn("디스크", rec["why"])


class MambaTests(unittest.TestCase):
    """2.7: Mamba 계열은 고를 수 있게만 보이고 자동 추천은 바뀌지 않는다."""

    def test_listed_but_never_auto_picked(self):
        for name, (res, expected) in PROFILES.items():
            with self.subTest(profile=name):
                rec = local_setup.recommend(res, 500 * GB)
                self.assertEqual(rec["pick"], expected)
                ids = [o["id"] for o in rec["options"]]
                for m in local_setup.MAMBA:
                    self.assertIn(m["id"], ids)
                fam = [o["family"] for o in rec["options"]]
                self.assertEqual(fam, sorted(fam, key=lambda f: f == "mamba"))   # Mamba는 아래에 묶는다

    def test_flags_and_license(self):
        rec = local_setup.recommend(PROFILES["gpu24"][0], 500 * GB)
        by = {o["id"]: o for o in rec["options"]}
        self.assertTrue(by["qwen3.5:4b"]["vision"])
        self.assertEqual(by["qwen3.5:4b"]["family"], "transformer")
        tiny = by["granite4:tiny-h"]
        self.assertEqual((tiny["family"], tiny["vision"], tiny["korean"], tiny["license"]), ("mamba", False, True, "Apache-2.0"))
        nemo = by["nemotron-3-nano:30b"]
        self.assertFalse(nemo["korean"])
        self.assertEqual(nemo["license"], "NVIDIA Open Model License")
        self.assertEqual(local_setup.find("granite4:micro-h")["name"], "Granite 4.0 Micro (Mamba)")
        self.assertEqual(local_setup.gate_for("granite4:tiny-h"), local_setup.GATE_MODEL)

    def test_moe_judged_by_ram_on_cpu(self):
        by = {o["id"]: o for o in local_setup.recommend(PROFILES["cpu16"][0], 500 * GB)["options"]}
        self.assertTrue(by["granite4:tiny-h"]["fits"])      # 7B지만 실행은 1B: GPU 없는 16GB PC에서도 쓸 만하다
        self.assertFalse(by["qwen3.5:9b"]["fits"])          # 같은 크기의 밀집 모델은 느리다
        self.assertFalse(by["granite4:small-h"]["fits"])    # 19GB는 RAM 16GB의 절반을 넘는다
        by = {o["id"]: o for o in local_setup.recommend(PROFILES["cpu64"][0], 500 * GB)["options"]}
        self.assertTrue(by["nemotron-3-nano:30b"]["fits"])


class EnsureOllamaTests(unittest.TestCase):
    def setUp(self):
        self.steps = []

    def step(self, name, status, info=None):
        self.steps.append((name, status, (info or {}).get("message")))

    def test_running_needs_nothing(self):
        installs = []
        local_setup.ensure_ollama(lambda: {"ok": True}, None, self.step, install=lambda **k: installs.append(1))
        self.assertEqual(installs, [])
        self.assertEqual(self.steps[-1][:2], ("ollama", "done"))

    def test_remote_endpoint_is_not_installed(self):
        with self.assertRaises(SetupError) as cm:
            local_setup.ensure_ollama(lambda: {"ok": False}, "http://192.168.0.10:11434", self.step,
                                      install=lambda **k: self.fail("설치하면 안 됨"))
        self.assertEqual(cm.exception.kind, "remote")

    def test_mac_and_linux_need_manual_install(self):
        for plat in ("darwin", "linux"):
            with self.assertRaises(SetupError) as cm:
                local_setup.ensure_ollama(lambda: {"ok": False}, None, self.step, platform=plat, paths=lambda: [],
                                          install=lambda **k: self.fail("자동 설치하면 안 됨"))
            self.assertEqual(cm.exception.kind, "needs_manual")
            self.assertEqual(cm.exception.extra["url"], local_setup.OLLAMA_PAGE)
            self.assertEqual("command" in cm.exception.extra, plat == "linux")

    def test_windows_installs_then_starts(self):
        state = {"installed": False, "started": False, "checks": 0}

        def health():
            state["checks"] += 1
            return {"ok": state["started"] and state["checks"] > 3}

        def install(on_progress, cancelled):
            on_progress(50, 100)
            state["installed"] = True

        def start(paths):
            self.assertEqual(paths, [("app", "C:/Ollama/ollama app.exe")])
            state["started"] = True
            return True

        local_setup.ensure_ollama(health, None, self.step, platform="win32",
                                  paths=lambda: [("app", "C:/Ollama/ollama app.exe")] if state["installed"] else [],
                                  install=install, start=start, sleep=lambda s: None)
        self.assertTrue(state["installed"] and state["started"])
        self.assertEqual(self.steps[-1][:2], ("ollama", "done"))

    def test_installed_but_not_running_is_started(self):
        started = []
        ok = iter([False, False, True])
        local_setup.ensure_ollama(lambda: {"ok": next(ok)}, None, self.step, platform="linux",
                                  paths=lambda: [("cli", "/usr/bin/ollama")], start=lambda p: started.append(p) or True,
                                  sleep=lambda s: None)
        self.assertEqual(started, [[("cli", "/usr/bin/ollama")]])

    def test_start_failure_and_timeout(self):
        with self.assertRaises(SetupError) as cm:
            local_setup.ensure_ollama(lambda: {"ok": False}, None, self.step, paths=lambda: [("cli", "x")], start=lambda p: False)
        self.assertEqual(cm.exception.kind, "start")
        with self.assertRaises(SetupError) as cm:
            local_setup.ensure_ollama(lambda: {"ok": False}, None, self.step, paths=lambda: [("cli", "x")],
                                      start=lambda p: True, wait=0.05, sleep=lambda s: None)
        self.assertEqual(cm.exception.kind, "start")


class FakeResponse:
    def __init__(self, chunks, url="https://github.com/ollama/ollama/releases/download/v1/OllamaSetup.exe", status=200):
        self.chunks, self.url, self.status_code = chunks, url, status
        self.headers = {"content-length": str(sum(len(c) for c in chunks))}

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def iter_content(self, n):
        yield from self.chunks


class InstallWindowsTests(unittest.TestCase):
    def test_bad_signature_is_not_run(self):
        ran = []
        with self.assertRaises(SetupError) as cm:
            local_setup.install_windows(http=lambda *a, **k: FakeResponse([b"MZ" * 10]),
                                        verify=lambda p: (False, "설치 파일 서명이 유효하지 않습니다(NotSigned)."),
                                        run=lambda cmd: ran.append(cmd) or 0)
        self.assertIn("NotSigned", str(cm.exception))
        self.assertEqual(ran, [])

    def test_good_signature_runs_silent_install_and_cleans_up(self):
        ran, progress = [], []
        local_setup.install_windows(on_progress=lambda d, t: progress.append((d, t)),
                                    http=lambda *a, **k: FakeResponse([b"a" * 10, b"b" * 10]),
                                    verify=lambda p: (True, "CN=Ollama"), run=lambda cmd: ran.append(cmd) or 0)
        self.assertEqual(progress[-1], (20, 20))
        self.assertEqual(ran[0][1:], ["/SILENT", "/SUPPRESSMSGBOXES", "/NORESTART"])
        self.assertFalse(os.path.exists(ran[0][0]))   # 받은 설치 파일은 지운다

    def test_non_https_redirect_and_cancel(self):
        with self.assertRaises(SetupError):
            local_setup.install_windows(http=lambda *a, **k: FakeResponse([b"x"], url="http://evil.example/OllamaSetup.exe"),
                                        verify=lambda p: (True, "CN=Ollama"), run=lambda cmd: 0)
        with self.assertRaises(SetupError) as cm:
            local_setup.install_windows(cancelled=lambda: True, http=lambda *a, **k: FakeResponse([b"x"]),
                                        verify=lambda p: (True, "CN=Ollama"), run=lambda cmd: 0)
        self.assertEqual(cm.exception.kind, "cancelled")

    def test_install_failure_code(self):
        with self.assertRaises(SetupError) as cm:
            local_setup.install_windows(http=lambda *a, **k: FakeResponse([b"x"]), verify=lambda p: (True, "CN=Ollama"),
                                        run=lambda cmd: 5)
        self.assertIn("종료 코드 5", str(cm.exception))


class BridgeSetupTests(unittest.TestCase):
    def setUp(self):
        import api
        import main
        from fake_ollama import FakeOllama
        from support import isolated_app_dir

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
        self.events = []
        self.finished = threading.Event()

        def push(ev):
            self.events.append(ev)
            if ev.get("kind") in ("setup_done", "setup_error"):
                self.finished.set()
        self.bridge._push = push
        for p in (patch.object(local_ai, "pull_preview", return_value={"size": 1000}),
                  patch.object(local_ai, "disk_free", return_value=500 * GB),
                  patch.object(local_setup, "ollama_paths", return_value=[])):
            p.start()
            self.addCleanup(p.stop)

    def run_setup(self, model, enable=True):
        r = self.bridge.local_setup_start(model, enable)
        self.assertTrue(r["ok"], r)
        self.assertTrue(self.finished.wait(10))
        return self.events[-1]

    def test_state_shows_recommendation_and_installed(self):
        self.bridge.adaptive_save({"endpoint": self.fake.url})
        st = self.bridge.local_setup_state()
        self.assertTrue(st["supported"])
        self.assertTrue(st["ollama"]["running"])
        self.assertTrue(st["recommendation"]["pick"])
        self.assertIn("qwen2.5:7b", st["installed"])
        self.assertIsNone(st["task"])

    @patch.object(adaptive_gate, "ENABLED", True)
    def test_one_click_pulls_and_configures(self):
        self.bridge.adaptive_save({"endpoint": self.fake.url})
        self.assertFalse(self.bridge._adaptive()["enabled"])
        ev = self.run_setup("qwen3.5:4b")
        self.assertEqual(ev["kind"], "setup_done", ev)
        s = self.bridge._adaptive()
        self.assertTrue(s["enabled"])
        self.assertEqual(s["local"]["default_model"], "qwen3.5:4b")
        self.assertEqual(s["policy"], "balanced")
        steps = [(e["step"], e["status"]) for e in self.events if e.get("kind") == "setup"]
        self.assertIn(("ollama", "done"), steps)
        self.assertIn(("model", "running"), steps)
        self.assertIn(("model", "done"), steps)
        self.assertIn(("settings", "done"), steps)
        self.assertIn("qwen3.5:4b", [m["id"] for m in self.bridge.adaptive_state(True)["models"]])
        self.assertIsNone(self.bridge.local_setup_state()["task"])
        # 2.7: Auto 판정용 작은 모델도 함께 받아 역할로 정한다
        self.assertEqual(s["local"]["roles"], {"gate": "qwen3.5:0.8b"})
        pulled = [r["body"]["model"] for r in self.fake.requests if r["path"] == "/api/pull"]
        self.assertEqual(pulled, ["qwen3.5:4b", "qwen3.5:0.8b"])

    def test_already_installed_model_skips_download_and_can_leave_routing_off(self):
        self.bridge.adaptive_save({"endpoint": self.fake.url})
        ev = self.run_setup("qwen2.5:7b", enable=False)
        self.assertEqual(ev["kind"], "setup_done")
        self.assertFalse(self.bridge._adaptive()["enabled"])
        self.assertEqual(self.bridge._adaptive()["local"]["default_model"], "qwen2.5:7b")
        # 대화 모델은 다시 받지 않는다. 2.7.0은 Auto 판정이 꺼져 있어 판정 모델도 받지 않는다
        self.assertEqual([r["body"]["model"] for r in self.fake.requests if r["path"] == "/api/pull"], [])
        self.assertEqual(self.bridge._adaptive()["local"].get("roles") or {}, {})

    @patch.object(adaptive_gate, "ENABLED", True)
    def test_small_model_is_its_own_gate_and_gate_failure_is_not_fatal(self):
        self.bridge.adaptive_save({"endpoint": self.fake.url})
        ev = self.run_setup("qwen3.5:2b")
        self.assertEqual(ev["kind"], "setup_done")
        self.assertEqual(self.bridge._adaptive()["local"]["roles"], {"gate": "qwen3.5:2b"})
        self.assertEqual([r["body"]["model"] for r in self.fake.requests if r["path"] == "/api/pull"], ["qwen3.5:2b"])
        # 판정 모델을 못 받아도 설정은 끝난다(Auto는 판정 없이도 돈다)
        self.finished.clear()
        self.events.clear()
        orig = self.bridge._local_runtime().provider().pull

        def pull(model, *a, **k):
            if model == "qwen3.5:0.8b":
                raise local_ai.LocalAIError("받지 못함", "error")
            return orig(model, *a, **k)
        with patch.object(self.bridge._local_runtime().provider(), "pull", pull):
            ev = self.run_setup("qwen3.5:9b")
        self.assertEqual(ev["kind"], "setup_done")
        self.assertEqual(self.bridge._adaptive()["local"]["default_model"], "qwen3.5:9b")
        self.assertEqual(self.bridge._adaptive()["local"]["roles"], {"gate": "qwen3.5:2b"})   # 예전 판정 모델 유지

    def test_no_ollama_reports_manual_install(self):
        self.bridge.adaptive_save({"endpoint": "http://127.0.0.1:9"})   # 아무도 듣지 않는 이 PC 주소
        with patch.object(sys, "platform", "linux"), patch.object(local_setup.sys, "platform", "linux"):
            ev = self.run_setup("qwen3.5:4b")
        self.assertEqual(ev["kind"], "setup_error")
        self.assertEqual(ev["error_kind"], "needs_manual")
        self.assertEqual(ev["url"], local_setup.OLLAMA_PAGE)
        self.assertEqual(self.bridge._adaptive()["local"].get("default_model") or "", "")

    def test_pull_error_and_disk_and_double_start(self):
        self.bridge.adaptive_save({"endpoint": self.fake.url})
        self.fake.httpd.pull_error = "no space left on device"
        ev = self.run_setup("qwen3.5:9b")
        self.assertEqual(ev["kind"], "setup_error")
        self.assertIn("space", ev["error"])
        self.fake.httpd.pull_error = ""
        self.finished.clear()
        with patch.object(local_ai, "disk_free", return_value=3 * GB), \
                patch.object(local_ai, "pull_preview", return_value={"size": 6 * GB}):
            ev = self.run_setup("qwen3.5:9b")
        self.assertEqual(ev["error_kind"], "disk")
        self.bridge._local_setup_task = {"model": "x"}
        self.assertFalse(self.bridge.local_setup_start("qwen3.5:4b")["ok"])
        self.bridge._local_setup_task = None
        self.assertFalse(self.bridge.local_setup_start("bad name!")["ok"])


if __name__ == "__main__":
    unittest.main()
