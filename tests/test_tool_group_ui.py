# SPDX-FileCopyrightText: 2026 Beomjoon Kim
# SPDX-License-Identifier: AGPL-3.0-only
"""2.9.2: 답을 준비하는 동안의 도구 단계는 이어지는 것끼리 접힌 묶음 하나로 보인다(사용자 요청)."""
import importlib.util
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

HAVE_PLAYWRIGHT = importlib.util.find_spec("playwright") is not None
CHROMIUM = os.environ.get("PLAYWRIGHT_CHROMIUM") or ("/opt/pw-browsers/chromium" if os.path.exists("/opt/pw-browsers/chromium") else None)


@unittest.skipUnless(HAVE_PLAYWRIGHT, "Playwright가 없어 화면 점검을 건너뜁니다")
class ToolGroupUiTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        import storage
        import ui_harness
        from support import isolated_app_dir, preserved_hooks

        cls.saved_env = {k: os.environ.get(k) for k in ("APPDATA", "POSTECH_CHAT_SECRETS")}
        cls.hooks = preserved_hooks()
        cls.hooks.__enter__()
        cls.isolation = isolated_app_dir()
        data_dir = cls.isolation.__enter__()
        cls.bridge, cls.events = ui_harness.make_bridge(data_dir)
        cls.bridge.save_settings({"api_key": "test-key"})
        t = storage.new_thread()
        t["title"] = "도구 단계"
        t["messages"] = [
            {"role": "user", "content": "조사해 줘"},
            {"role": "tool", "content": "🌐 web_search 회사", "detail": "결과"},
            {"role": "tool", "content": "🌐 web_fetch https://a.example", "detail": "글"},
            {"role": "tool", "content": "📄 read notes.md", "detail": "내용"},
            {"role": "assistant", "content": "정리했습니다."},
            {"role": "user", "content": "더"},
            {"role": "tool", "content": "🌐 web_search 더", "detail": "결과"},
            {"role": "assistant", "content": "끝."},
        ]
        storage.save_thread(t)
        cls.server = ui_harness.serve(cls.bridge, cls.events)
        cls.url = f"http://127.0.0.1:{cls.server.server_address[1]}/"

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

    def test_steps_are_folded_into_one_closed_group(self):
        from playwright.sync_api import sync_playwright
        import ui_harness

        with sync_playwright() as p:
            browser = p.chromium.launch(**({"executable_path": CHROMIUM} if CHROMIUM else {}))
            try:
                page = browser.new_page(viewport={"width": 1280, "height": 900})
                errors = []
                page.on("pageerror", lambda e: errors.append(str(e)))
                page.add_init_script(ui_harness.INIT_SCRIPT)
                page.goto(self.url)
                page.wait_for_selector("#messages .tool-group")
                groups = page.evaluate("""() => [...document.querySelectorAll('#messages > .tool-group')].map((g) => ({
                    open: g.open, steps: g.querySelectorAll(':scope > .msg.tool').length,
                    label: g.querySelector('.tg-sum').textContent,
                    visible: g.querySelector('.msg.tool').checkVisibility() }))""")
                self.assertEqual([g["steps"] for g in groups], [3, 1])
                self.assertTrue(all(not g["open"] and not g["visible"] for g in groups), groups)
                self.assertIn("작업 과정 · 3단계", groups[0]["label"])
                self.assertIn("read notes.md", groups[0]["label"])
                page.click("#messages > .tool-group >> nth=0 >> summary")
                self.assertTrue(page.evaluate(
                    "() => document.querySelector('#messages > .tool-group .msg.tool').checkVisibility()"))
                # 실행 중에 오는 단계도 같은 묶음에 붙는다
                page.evaluate("""() => { appendMessage({ role: 'tool', content: '⚙ run 1' });
                    appendMessage({ role: 'tool', content: '⚙ run 2' }); }""")
                last = page.evaluate("""() => { const gs = document.querySelectorAll('#messages > .tool-group');
                    const g = gs[gs.length - 1]; return [g.querySelectorAll('.msg.tool').length, g.open,
                    g.querySelector('.tg-sum').textContent]; }""")
                self.assertEqual(last[:2], [2, False])   # 답 뒤에 온 단계는 새 묶음
                self.assertIn("run 2", last[2])
                self.assertEqual(errors, [])
            finally:
                browser.close()


if __name__ == "__main__":
    unittest.main()
