# SPDX-FileCopyrightText: 2026 Beomjoon Kim
# SPDX-License-Identifier: AGPL-3.0-only
"""2.5 컴퓨터 조작 화면 시험: 스위치는 쓸 수 있을 때만 보이고, 켜고 보내면 send에 desktop=true가 간다.
리눅스(이 시험 환경)에서는 백엔드가 거절한다."""
import importlib.util
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

HAVE_PLAYWRIGHT = importlib.util.find_spec("playwright") is not None
CHROMIUM = os.environ.get("PLAYWRIGHT_CHROMIUM") or ("/opt/pw-browsers/chromium" if os.path.exists("/opt/pw-browsers/chromium") else None)


@unittest.skipUnless(HAVE_PLAYWRIGHT, "Playwright가 없어 화면 점검을 건너뜁니다")
class DesktopUiTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        import ui_harness
        from support import isolated_app_dir, preserved_hooks

        cls.saved_env = {k: os.environ.get(k) for k in ("APPDATA", "POSTECH_CHAT_SECRETS")}
        cls.hooks = preserved_hooks()
        cls.hooks.__enter__()
        cls.isolation = isolated_app_dir()
        data_dir = cls.isolation.__enter__()
        cls.bridge, cls.events = ui_harness.make_bridge(data_dir)
        cls.bridge.save_settings({"api_key": "test-key"})
        cls.server = ui_harness.serve(cls.bridge, cls.events)
        cls.url = f"http://127.0.0.1:{cls.server.server_address[1]}/"
        cls.init_script = ui_harness.INIT_SCRIPT

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()
        cls.bridge._events.stop()
        cls.bridge._mcp.shutdown()
        for k, v in cls.saved_env.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
        cls.isolation.__exit__(None, None, None)
        cls.hooks.__exit__(None, None, None)

    def test_backend_refuses_when_unavailable(self):
        thread = self.bridge.new_thread()
        tid = thread["id"]
        res = self.bridge.send(tid, "메모장 열어 줘", False, [], True)
        self.assertFalse(res["ok"])
        self.assertIn("컴퓨터 조작", res["error"])

    def test_toggle_visibility_and_send_flag(self):
        from playwright.sync_api import sync_playwright

        with sync_playwright() as p:
            browser = p.chromium.launch(**({"executable_path": CHROMIUM} if CHROMIUM else {}))
            page = browser.new_page(viewport={"width": 1300, "height": 800})
            errors = []
            page.on("pageerror", lambda e: errors.append(str(e)))
            page.add_init_script(self.init_script)
            page.goto(self.url)
            page.wait_for_function("typeof renderDesktopToggle === 'function' && S.config")
            try:
                self.assertTrue(page.is_hidden("#desktop-label"))   # 리눅스: 지원하지 않아 숨김
                page.evaluate("renderDesktopToggle(true)")
                self.assertTrue(page.is_visible("#desktop-label"))
                page.click("#desktop-label")
                page.wait_for_selector("#toast:has-text('Ctrl+Alt+Esc')")
                page.evaluate("""(() => { const real = window.pywebview.api;
                  window.pywebview.api = new Proxy({}, { get: (_, name) => name === 'send'
                    ? async (...args) => { window.__sent = args; return {ok: false, error: '시험'}; } : real[name] }); })()""")
                page.fill("#input", "메모장 열어 줘")
                page.evaluate("send()")
                page.wait_for_function("window.__sent")
                self.assertTrue(page.evaluate("window.__sent[4]"))
                page.evaluate("renderDesktopToggle(false)")
                self.assertTrue(page.is_hidden("#desktop-label"))
                self.assertFalse(page.is_checked("#desktop-toggle"))
                page.evaluate("window.__sent = null")
                page.evaluate("send()")
                page.wait_for_function("window.__sent && window.__sent[4] === false")
                self.assertEqual(errors, [])
            finally:
                browser.close()


if __name__ == "__main__":
    unittest.main()
