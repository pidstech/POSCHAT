# SPDX-FileCopyrightText: 2026 Beomjoon Kim
# SPDX-License-Identifier: AGPL-3.0-only
"""2.7 휴대폰 연결 화면: 휴대폰 크기 브라우저가 QR 주소로 열고 → PC(화면)에서 허락 → 대화를 보내고 답을 받는다."""
import importlib.util
import os
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
sys.path.insert(0, str(HERE))

HAVE_PLAYWRIGHT = importlib.util.find_spec("playwright") is not None
CHROMIUM = os.environ.get("PLAYWRIGHT_CHROMIUM") or ("/opt/pw-browsers/chromium" if os.path.exists("/opt/pw-browsers/chromium") else None)


@unittest.skipUnless(HAVE_PLAYWRIGHT, "Playwright가 없어 화면 점검을 건너뜁니다")
class RemotePhoneUiTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        import agent
        import remote_api
        import ui_harness
        from support import isolated_app_dir, preserved_hooks

        cls.saved_env = {k: os.environ.get(k) for k in ("APPDATA", "POSTECH_CHAT_SECRETS")}
        cls.hooks = preserved_hooks()
        cls.hooks.__enter__()
        cls.isolation = isolated_app_dir()
        data_dir = cls.isolation.__enter__()
        cls.bridge, cls.events = ui_harness.make_bridge(data_dir)
        cls.bridge.save_settings({"api_key": "test-key"})
        cls.bridge._config["remote"] = {}
        cls.addr = patch.object(remote_api, "lan_addresses", lambda: ["127.0.0.1"])
        cls.addr.start()
        cls.cloud = patch.object(agent, "ask", side_effect=lambda key, prompt, settings=None, **kw: "휴대폰에서 받은 답입니다.")
        cls.cloud.start()
        st = cls.bridge.remote_set_enabled(True)
        cls.pair_url = st["url"]

    @classmethod
    def tearDownClass(cls):
        cls.bridge._remote_stop()
        cls.cloud.stop()
        cls.addr.stop()
        cls.bridge._events.stop()
        cls.bridge._mcp.shutdown()
        for k, v in cls.saved_env.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
        cls.isolation.__exit__(None, None, None)
        cls.hooks.__exit__(None, None, None)

    def test_pair_then_chat_on_phone(self):
        from playwright.sync_api import sync_playwright

        self.assertIn("#pair=", self.pair_url)
        with sync_playwright() as p:
            browser = p.chromium.launch(**({"executable_path": CHROMIUM} if CHROMIUM else {}))
            ctx = browser.new_context(viewport={"width": 390, "height": 844}, is_mobile=True, has_touch=True,
                                      user_agent="Mozilla/5.0 (Linux; Android 15) AppleWebKit/537.36 Chrome/140 Mobile Safari/537.36")
            page = ctx.new_page()
            errors = []
            page.on("pageerror", lambda e: errors.append(str(e)))
            try:
                page.goto(self.pair_url)
                page.wait_for_selector("#remote-pair:has-text('허락')")
                self.assertNotIn("pair=", page.url)   # 연결 코드를 주소에 남기지 않는다
                # PC: 연결 요청 이벤트가 오고, 허락한다
                for _ in range(100):
                    pending = self.bridge.remote_state()["pending"]
                    if pending:
                        break
                    page.wait_for_timeout(100)
                self.assertEqual(pending[0]["name"], "Android · Chrome")
                self.bridge.remote_approve(pending[0]["id"], True)
                page.wait_for_function("typeof S !== 'undefined' && S.config && S.currentId", timeout=15000)
                self.assertTrue(page.is_hidden("#remote-pair"))
                self.assertTrue(page.evaluate("document.documentElement.classList.contains('remote')"))
                for sel in ("#btn-settings", "#btn-code", "#btn-phone", "#btn-mic"):
                    self.assertTrue(page.is_hidden(sel), sel)
                page.fill("#input", "안녕")
                page.dispatch_event("#input", "input")
                page.evaluate("send()")
                page.wait_for_selector(".msg.assistant:has-text('휴대폰에서 받은 답입니다')", timeout=20000)
                # 다시 열어도(토큰이 브라우저에 있다) QR 없이 바로 쓴다
                page.goto(self.pair_url.split("#")[0])
                page.wait_for_function("typeof S !== 'undefined' && S.config && S.currentId", timeout=15000)
                self.assertTrue(page.evaluate("!!localStorage.getItem('poschat.remote.token')"))
                # PC에서 연결을 끊으면 다시 연결 안내
                dev = self.bridge.remote_state()["devices"][0]
                self.bridge.remote_forget(dev["id"])
                page.reload()
                page.wait_for_selector("#remote-pair:has-text('QR')", timeout=15000)
                self.assertEqual(errors, [])
            finally:
                browser.close()

    def test_pc_window_shows_qr_and_approval(self):
        import ui_harness
        from playwright.sync_api import sync_playwright

        server = ui_harness.serve(self.bridge, self.events)
        try:
            with sync_playwright() as p:
                browser = p.chromium.launch(**({"executable_path": CHROMIUM} if CHROMIUM else {}))
                page = browser.new_page(viewport={"width": 1300, "height": 860})
                errors = []
                page.on("pageerror", lambda e: errors.append(str(e)))
                page.add_init_script(ui_harness.INIT_SCRIPT)
                page.goto(f"http://127.0.0.1:{server.server_address[1]}/")
                page.wait_for_function("typeof showPhoneConnect === 'function' && typeof S !== 'undefined' && S.config")
                try:
                    self.assertTrue(page.is_visible("#btn-phone"), "사이드바에 휴대폰 연결")
                    page.evaluate("showPhoneConnect()")
                    page.wait_for_selector(".phone-qr svg")
                    self.assertIn("http://127.0.0.1:", page.inner_text(".phone-connect"))
                    # 휴대폰의 연결 요청 → PC 화면의 허락 창
                    import json
                    import urllib.request
                    code = self.bridge._remote_server.code
                    req = urllib.request.Request(self.pair_url.split("#")[0] + "pair", method="POST",
                                                 data=json.dumps({"code": code, "name": "iPhone · Safari"}).encode())
                    rid = json.loads(urllib.request.urlopen(req, timeout=10).read())["id"]
                    page.wait_for_selector(".phone-approve:has-text('iPhone · Safari')", timeout=10000)
                    page.click(".modal-foot button:has-text('거절')")
                    page.wait_for_timeout(300)
                    self.assertEqual(self.bridge._remote_server.pending[rid]["status"], "denied")
                    self.assertEqual(errors, [])
                finally:
                    browser.close()
        finally:
            server.shutdown()
            server.server_close()


if __name__ == "__main__":
    unittest.main()
