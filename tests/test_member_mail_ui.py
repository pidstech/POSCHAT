# SPDX-FileCopyrightText: 2026 Beomjoon Kim
# SPDX-License-Identifier: AGPL-3.0-only
"""2.9.3 화면 점검: 위쪽 막대의 추론 강도(모델 옆), 대화 공유·우편함 버튼, 받은 대화·에이전트 요청의 띠.
실제 회원 서버(server/accounts, 로컬 HTTP)를 띄워 설정 화면에서 가입하는 것부터 본다."""
import importlib.util
import os
import sys
import tempfile
import threading
import unittest
from http.server import ThreadingHTTPServer
from unittest.mock import patch

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.join(HERE, "..", "server", "accounts"))

HAVE_PLAYWRIGHT = importlib.util.find_spec("playwright") is not None
CHROMIUM = os.environ.get("PLAYWRIGHT_CHROMIUM") or ("/opt/pw-browsers/chromium" if os.path.exists("/opt/pw-browsers/chromium") else None)
SHOTS = os.environ.get("POSCHAT_UI_SHOTS")    # 폴더를 주면 화면을 PNG로 남긴다(검토용)
FAST = {"n": 2 ** 10, "r": 8, "p": 1}


@unittest.skipUnless(HAVE_PLAYWRIGHT, "Playwright가 없어 화면 점검을 건너뜁니다")
class MemberMailUiTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        import accounts_server as acc
        import account
        import e2e
        import storage
        import ui_harness
        from support import isolated_app_dir, preserved_hooks

        cls.saved_env = {k: os.environ.get(k) for k in ("APPDATA", "POSTECH_CHAT_SECRETS")}
        cls.hooks = preserved_hooks()
        cls.hooks.__enter__()
        cls.isolation = isolated_app_dir()
        data_dir = cls.isolation.__enter__()
        cls.tmp = tempfile.TemporaryDirectory()
        cls.patches = [patch.dict(acc.SCRYPT, FAST), patch.dict(e2e.SCRYPT, FAST)]
        for p in cls.patches:
            p.start()
        acc._DUMMY = None
        cls.store = acc.Store(os.path.join(cls.tmp.name, "a.sqlite3"))
        cls.acc_server = ThreadingHTTPServer(("127.0.0.1", 0), acc.make_handler(acc.Accounts(cls.store)))
        threading.Thread(target=cls.acc_server.serve_forever, daemon=True).start()
        cls.base = patch.object(account, "BASE_URL", f"http://127.0.0.1:{cls.acc_server.server_address[1]}/api/account/")
        cls.base.start()
        cls.bridge, cls.events = ui_harness.make_bridge(data_dir)
        cls.bridge.save_settings({"api_key": "test-key"})
        # 받는 사람 b는 먼저 가입해 키를 만들어 둔다(다른 기기). 화면에서는 a로 가입한다
        assert cls.bridge.account_auth("signup", "b@example.com", "pass-word-123")["ok"]
        cls.bridge.account_auth("logout")
        t = storage.new_thread()
        t["title"] = "실험 설계"
        t["model"] = "claude-sonnet-5-5"
        t["messages"] = [storage.make_message("user", "표본 크기를 정해 줘"),
                         storage.make_message("assistant", "검정력 0.8이면 n = 64입니다.")]
        storage.save_thread(t)
        cls.thread_id = t["id"]
        cls.server = ui_harness.serve(cls.bridge, cls.events)
        cls.url = f"http://127.0.0.1:{cls.server.server_address[1]}/"

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()
        cls.acc_server.shutdown()
        cls.acc_server.server_close()
        cls.base.stop()
        for p in cls.patches:
            p.stop()
        cls.bridge._events.stop()
        cls.bridge._mcp.shutdown()
        cls.store.con.close()
        cls.tmp.cleanup()
        for k, v in cls.saved_env.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
        cls.isolation.__exit__(None, None, None)
        cls.hooks.__exit__(None, None, None)

    def shot(self, page, name):
        if SHOTS:
            page.screenshot(path=os.path.join(SHOTS, f"{name}.png"))

    def visible(self, page, sel):
        return page.evaluate(f"() => {{ const e = document.querySelector({sel!r}); return !!e && e.checkVisibility(); }}")

    def test_member_flow_in_the_real_screen(self):
        from playwright.sync_api import sync_playwright
        import ui_harness

        with sync_playwright() as p:
            browser = p.chromium.launch(**({"executable_path": CHROMIUM} if CHROMIUM else {}))
            try:
                page = browser.new_page(viewport={"width": 1280, "height": 860})
                errors = []
                page.on("pageerror", lambda e: errors.append(str(e)))
                page.add_init_script(ui_harness.INIT_SCRIPT)
                page.goto(self.url)
                page.wait_for_selector("#thread-model-picker:not([hidden])")
                page.wait_for_timeout(400)
                # 회원이 아니면 아무것도 늘지 않는다(편의: 설정할 것이 없다)
                for sel in ("#thread-effort-picker", "#btn-share", "#btn-mailbox"):
                    self.assertFalse(self.visible(page, sel), sel)
                self.shot(page, "1-not-member")

                # 설정에서 가입하면 다시 불러오지 않아도 모델 옆에 '추론'과 공유·우편함 버튼이 나타난다
                page.click("#btn-settings")
                page.fill(".account-field input[type=email]", "a@example.com")
                page.fill(".account-field input[type=password]", "pass-word-123")
                page.click(".account-field button:has-text('회원 가입')")
                page.wait_for_selector(".account-field :text('a@example.com로 로그인됨')")
                self.assertIn("모델 옆 '추론'", page.inner_text(".account-field"))
                self.assertEqual(page.locator(".account-field select").count(), 0)   # 설정에는 추론 강도가 없다
                self.shot(page, "2-settings-member")
                page.keyboard.press("Escape")
                page.wait_for_selector("#thread-effort-picker:not([hidden])")
                for sel in ("#thread-effort-picker", "#btn-share", "#btn-mailbox"):
                    self.assertTrue(self.visible(page, sel), sel)
                order = page.evaluate("() => [...document.querySelectorAll('.composer-right > *')].filter((e) => e.checkVisibility()).map((e) => e.id)")
                self.assertEqual(order.index("thread-effort-picker"), order.index("thread-model-picker") + 1, order)
                opts = page.evaluate("() => [...document.querySelectorAll('#thread-effort option')].map((o) => o.textContent)")
                self.assertEqual(opts, ["자동", "낮게", "보통", "깊게", "최대"])

                # 모델 옆에서 고르면 저장되고(모든 대화), 다음 요청의 ApiSettings에 들어간다
                page.select_option("#thread-effort", "high")
                page.wait_for_function("() => document.querySelector('#toast').textContent.includes('추론 강도: 깊게')")
                self.assertEqual(self.bridge._config["beta"]["effort"], "high")
                import api
                self.assertEqual(api.ApiSettings.from_config(self.bridge._config).effort, "high")
                self.shot(page, "3-effort-in-topbar")
                applies = page.evaluate("""() => [effortApplies('claude-sonnet-5-5', 'anthropic'), effortApplies('claude-3-5-sonnet', 'anthropic'),
                    effortApplies('gpt-5', 'chat_completions'), effortApplies('gpt-4o', 'openai'), effortApplies('local:qwen3', 'chat_completions'),
                    effortApplies('auto', 'chat_completions')]""")
                self.assertEqual(applies, [True, False, True, False, False, True])

                # 대화 공유
                page.click("#btn-share")
                page.fill(".modal input[placeholder^='받는 회원']", "b@example.com")
                page.fill(".modal textarea", "검토 부탁해")
                self.shot(page, "4-share-dialog")
                page.click(".modal .btn.primary:has-text('보내기')")
                page.wait_for_function("() => document.querySelector('#toast').textContent.includes('b@example.com에게 보냈습니다')")

                # a의 에이전트가 b의 에이전트에게 요청(agent_mail 도구가 쓰는 것과 같은 길)
                import storage
                self.bridge._agent_mail_sender(self.thread_id, storage.load_thread(self.thread_id))("b@example.com", "검정력 0.9일 때 n을 다시 계산해 줘")

                # 받는 사람 b: 우편함 배지 → 받기 → 공유받은 대화와 띠
                self.bridge.account_auth("logout")
                self.assertTrue(self.bridge.account_auth("login", "b@example.com", "pass-word-123")["ok"])
                page.reload()
                page.wait_for_selector("#btn-mailbox .mail-badge:not([hidden])")
                self.assertEqual(page.inner_text("#btn-mailbox .mail-badge"), "2")
                page.click("#btn-mailbox")
                page.wait_for_selector(".mail-item")
                share = page.locator(".mail-item", has_text="대화 공유")
                request = page.locator(".mail-item", has_text="에이전트 요청")
                share.locator(".link-btn:has-text('미리 보기')").click()
                page.wait_for_selector(".mail-item .mail-note")
                self.assertIn("검토 부탁해", share.inner_text())
                self.assertIn("검정력 0.9", request.inner_text())
                self.assertEqual(request.locator(".btn.primary").inner_text(), "내 에이전트에게 맡기기")
                self.assertEqual(request.locator(".btn:not(.primary)").inner_text(), "거절")
                self.shot(page, "5-mailbox")
                request.locator(".btn:has-text('거절')").click()
                page.wait_for_function("() => document.querySelectorAll('.mail-item').length === 1")
                self.assertEqual(page.inner_text("#btn-mailbox .mail-badge"), "1")
                share.locator(".btn.primary:has-text('받기')").click()
                page.wait_for_selector(".mail-banner")
                self.assertIn("a@example.com님이 공유한 대화", page.inner_text(".mail-banner"))
                self.assertIn("[공유] 실험 설계", page.inner_text("#chat-title"))
                self.assertIn("n = 64", page.inner_text("#messages"))
                self.assertTrue(page.locator(".mail-badge").first.is_hidden())
                self.shot(page, "6-shared-thread")

                # 에이전트 요청 대화의 띠와 답장 창
                t = storage.new_thread()
                t["title"] = "[에이전트 요청] a@example.com: 표본"
                t["agent_request"] = {"from": "a@example.com", "reply_to": self.thread_id, "replied": False}
                t["messages"] = [storage.make_message("user", "요청"), storage.make_message("assistant", "n = 64 입니다")]
                storage.save_thread(t)
                page.evaluate(f"async () => {{ await refreshThreads(); await openThread({t['id']!r}); }}")
                page.wait_for_selector(".mail-banner button:has-text('답장 보내기')")
                page.click(".mail-banner button:has-text('답장 보내기')")
                page.wait_for_selector("textarea.mail-reply")
                self.assertEqual(page.input_value("textarea.mail-reply"), "n = 64 입니다")
                self.shot(page, "7-agent-reply")
                page.click(".modal .btn.primary:has-text('답장 보내기')")
                page.wait_for_function("() => document.querySelector('.mail-banner')?.textContent.includes('답장을 보냈습니다')")

                # 좁은 화면(휴대폰): 위쪽 막대가 넘치지 않는다
                page.set_viewport_size({"width": 390, "height": 800})
                page.evaluate("() => setCollapsed(true)")
                page.wait_for_timeout(400)
                for width in (390, 360):
                    page.set_viewport_size({"width": width, "height": 800})
                    page.wait_for_timeout(200)
                    over = page.evaluate("() => { const b = document.querySelector('#topbar'); return b.scrollWidth - b.clientWidth; }")
                    self.assertLessEqual(over, 0, width)
                    self.assertTrue(self.visible(page, "#btn-mailbox"), width)
                self.assertTrue(self.visible(page, "#thread-effort"))
                self.shot(page, "8-narrow")
                self.assertEqual(errors, [])
            finally:
                browser.close()


if __name__ == "__main__":
    unittest.main()
