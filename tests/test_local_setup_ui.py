# SPDX-FileCopyrightText: 2026 Beomjoon Kim
# SPDX-License-Identifier: AGPL-3.0-only
"""2.6 로컬 모델 간편 설정 화면 시험: 설정 → '로컬 모델 간편 설정' → 이 PC 사양·추천 모델 → '설치하고 쓰기' → 단계 진행 → 완료.
로컬 실행기는 tests/fake_ollama.py. Playwright가 없으면 건너뛴다."""
import importlib.util
import os
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

HAVE_PLAYWRIGHT = importlib.util.find_spec("playwright") is not None
CHROMIUM = os.environ.get("PLAYWRIGHT_CHROMIUM") or ("/opt/pw-browsers/chromium" if os.path.exists("/opt/pw-browsers/chromium") else None)


@unittest.skipUnless(HAVE_PLAYWRIGHT, "Playwright가 없어 화면 점검을 건너뜁니다")
class LocalSetupUiTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        import local_ai
        import local_setup
        import ui_harness
        from fake_ollama import FakeOllama
        from support import isolated_app_dir, preserved_hooks

        cls.saved_env = {k: os.environ.get(k) for k in ("APPDATA", "POSTECH_CHAT_SECRETS", "POSTECH_GENAI_API_KEY")}
        os.environ.pop("POSTECH_GENAI_API_KEY", None)
        cls.hooks = preserved_hooks()
        cls.hooks.__enter__()
        cls.isolation = isolated_app_dir()
        data_dir = cls.isolation.__enter__()
        cls.fake = FakeOllama()   # RAM 32GB로 보이게 한다(GPU 없음 → CPU 추천)
        cls.patches = [patch.object(local_ai, "pull_preview", return_value={"size": 3 * 2**30}),
                       patch.object(local_ai, "disk_free", return_value=200 * 2**30),
                       patch.object(local_ai, "_gpus", return_value=[]),
                       patch.object(local_setup, "ollama_paths", return_value=[])]
        for p in cls.patches:
            p.start()
        cls.bridge, cls.events = ui_harness.make_bridge(data_dir)
        cls.bridge.save_settings({"api_key": "test-key"})
        cls.bridge.adaptive_save({"endpoint": cls.fake.url})
        cls.server = ui_harness.serve(cls.bridge, cls.events)
        cls.url = f"http://127.0.0.1:{cls.server.server_address[1]}/"
        cls.init_script = ui_harness.INIT_SCRIPT
        cls.shots = os.environ.get("POSTECH_UI_SHOTS")

    @classmethod
    def tearDownClass(cls):
        import api

        cls.server.shutdown()
        cls.server.server_close()
        cls.fake.close()
        for p in cls.patches:
            p.stop()
        cls.bridge._events.stop()
        cls.bridge._mcp.shutdown()
        api.cloud_guard = None
        for k, v in cls.saved_env.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
        cls.isolation.__exit__(None, None, None)
        cls.hooks.__exit__(None, None, None)

    def test_recommend_and_one_click_install(self):
        from playwright.sync_api import sync_playwright

        with sync_playwright() as p:
            browser = p.chromium.launch(**({"executable_path": CHROMIUM} if CHROMIUM else {}))
            page = browser.new_page(viewport={"width": 1300, "height": 900})
            errors = []
            page.on("pageerror", lambda e: errors.append(str(e)))
            page.add_init_script(self.init_script)
            page.goto(self.url)
            page.wait_for_selector("#btn-settings")
            try:
                page.click("#btn-settings")
                page.click("#btn-local-setup")
                dlg = page.locator(".modal:has(h2:has-text('로컬 모델 간편 설정'))")
                dlg.wait_for()
                spec = dlg.locator(".setup-spec").inner_text()
                self.assertIn("RAM 32.0GB", spec)
                self.assertIn("GPU 없음", spec)
                # CPU만 → 4B 추천, 그 카드가 골라져 있고 큰 모델은 '느릴 수 있음'
                rec = dlg.locator(".setup-card.recommended")
                self.assertEqual(rec.get_attribute("data-model"), "qwen3.5:4b")
                self.assertTrue(rec.locator("input").is_checked())
                self.assertIn("느릴 수 있음", dlg.locator(".setup-card[data-model='qwen3.5:27b']").inner_text())
                # 2.7 Mamba 계열: 묶음 제목 아래, 추천되지 않음, 이미지 X·라이선스 표시
                self.assertEqual(dlg.locator(".setup-group:has-text('Mamba 계열')").count(), 1)
                # 2.9.12 코딩 전용 묶음: RAM 32GB·CPU → Qwen3 Coder 30B(MoE)에 '코딩 추천'
                self.assertEqual(dlg.locator(".setup-group:has-text('코딩 전용')").count(), 1)
                self.assertIn("코딩 추천", dlg.locator(".setup-card[data-model='qwen3-coder:30b']").inner_text())
                self.assertEqual(dlg.locator(".setup-card[data-model^='qwen2.5-coder'], .setup-card[data-model='gpt-oss:20b'], "
                                             ".setup-card[data-model='devstral-small-2:24b']").count(), 4)
                nemo = dlg.locator(".setup-card[data-model='nemotron-3-nano:30b']").inner_text()
                self.assertIn("이미지 X", nemo)
                self.assertIn("한국어 약함", nemo)
                self.assertIn("NVIDIA Open Model License", nemo)
                self.assertEqual(dlg.locator(".setup-card.recommended[data-model^='granite4']").count(), 0)
                self.assertIn("실행 중", dlg.inner_text())
                if self.shots:
                    os.makedirs(self.shots, exist_ok=True)
                    page.screenshot(path=os.path.join(self.shots, "local-setup.png"))
                dlg.locator("button:has-text('설치하고 쓰기')").click()
                page.wait_for_selector(".setup-done:has-text('준비됐습니다')", timeout=15000)
                for step in ("ollama", "model", "settings"):
                    self.assertIn("done", dlg.locator(f".setup-step[data-step='{step}']").get_attribute("class"))
                self.assertIn("받아 둠", dlg.locator(".setup-card[data-model='qwen3.5:4b']").inner_text())
                self.assertEqual(dlg.locator("button:has-text('이 모델로 쓰기')").count(), 1)
                s = self.bridge._adaptive()
                self.assertTrue(s["enabled"])
                self.assertEqual(s["local"]["default_model"], "qwen3.5:4b")
                self.assertTrue(page.evaluate("S.config.adaptive && S.config.adaptive.enabled"))
                if self.shots:
                    page.screenshot(path=os.path.join(self.shots, "local-setup-done.png"))
                # 2.9.12 코딩 모델 받기: 기본 로컬 모델은 그대로, 코딩 담당으로
                dlg.locator(".setup-card[data-model='qwen3-coder:30b']").click()
                dlg.locator("button:has-text('설치하고 코딩에 쓰기')").click()
                page.wait_for_selector(".setup-done:has-text('코드 작업')", timeout=15000)
                s = self.bridge._adaptive()
                self.assertEqual((s["local"]["default_model"], s["local"]["roles"].get("code")), ("qwen3.5:4b", "qwen3-coder:30b"))
                self.assertIn("코딩 담당", dlg.locator(".setup-card[data-model='qwen3-coder:30b']").inner_text() + dlg.inner_text())
                self.assertEqual(errors, [])
            finally:
                browser.close()


if __name__ == "__main__":
    unittest.main()
