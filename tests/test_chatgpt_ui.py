# SPDX-FileCopyrightText: 2026 Beomjoon Kim
# SPDX-License-Identifier: AGPL-3.0-only
"""2.9.7 화면: 설정의 'ChatGPT 요금제' 칸(ChatGPT로 계속하기·로그아웃), 사용 중 표시, 첫 사용 안내, 한도 안내.
2.9.8: 입력란의 대화 모델 목록에서 ChatGPT로 로그인하고 ChatGPT 요금제 모델을 고른다(어느 이용 방식에서든 그 대화만)."""
import os
import sys
import time
import unittest
from unittest.mock import patch

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from test_ui_smoke import HAVE_PLAYWRIGHT, UiSmokeTests  # noqa: E402


@unittest.skipUnless(HAVE_PLAYWRIGHT, "Playwright가 없어 화면 점검을 건너뜁니다")
class ChatgptUiTests(UiSmokeTests):
    # UiSmokeTests의 시험은 다시 돌리지 않는다(설정·열기 도구만 빌려 쓴다, load_tests)
    @classmethod
    def _tests(cls):
        return [n for n in cls.__dict__ if n.startswith("test_")]

    def test_continue_with_chatgpt_and_plan_badges(self):
        from playwright.sync_api import sync_playwright
        import chatgpt_auth
        import secret_store

        class FakeFlow:
            def __init__(self, *a, **k):
                pass

            def start(self):
                return "https://auth.openai.com/api/accounts/authorize?x=1"

            def wait(self):
                time.sleep(0.3)
                secret_store.set_json(chatgpt_auth.TOKENS, {
                    "access_token": "AT-SECRET", "refresh_token": "RT-SECRET", "client_id": "oaiapp_1",
                    "scopes": list(chatgpt_auth.SCOPES), "expires_at": time.time() + 3600, "email": "me@example.com"})
                return chatgpt_auth.status()

            def cancel(self):
                pass

        models = [("gpt-6.2-sol", "GPT-6.2 Sol"), ("gpt-6.1-sol", "GPT-6.1 Sol")]
        with sync_playwright() as p, patch.object(chatgpt_auth, "LoginFlow", FakeFlow), \
                patch.object(chatgpt_auth, "list_models", lambda timeout=20: models), \
                patch.object(chatgpt_auth, "logout", lambda: (secret_store.delete(chatgpt_auth.TOKENS), True)[1]):
            browser, page, errors = self.open(p)
            try:
                page.evaluate("showSettings()")
                mode = page.locator(".modal select").nth(0)
                self.assertEqual(mode.input_value(), "chat_completions")         # 기본 방식은 그대로
                self.assertTrue(page.is_visible("#chatgpt-box"))                  # 2.9.8: 로그인 칸은 늘 보인다
                self.assertTrue(page.is_hidden("#chatgpt-box .gpt-model-field"))  # 기본 모델은 요금제 방식에서만
                mode.select_option("chatgpt")
                page.wait_for_selector("#chatgpt-box .gpt-model-field:not([hidden])")
                self.assertIn("ChatGPT로 계속하기", page.inner_text("#chatgpt-continue"))
                self.assertIn("POSCHAT은 따로 돈을 받지 않습니다", page.inner_text("#chatgpt-box"))
                page.click(".modal-foot button.primary")
                page.wait_for_selector("text=먼저 'ChatGPT로 계속하기'로 로그인하세요")    # 로그인 전에는 저장하지 않는다
                page.click("#chatgpt-continue")
                page.wait_for_selector("#chatgpt-box :text('로그인됨')")
                self.assertIn("me@example.com", page.inner_text("#chatgpt-box"))
                self.assertNotEqual(self.bridge._config.get("api_mode"), "chatgpt")   # 로그인만으로 방식을 바꾸지 않는다
                page.wait_for_function("[...document.querySelectorAll('#chatgpt-model option')].length === 2")
                page.select_option("#chatgpt-model", "gpt-6.1-sol")
                self.shot(page, "settings-chatgpt")
                page.click(".modal-foot button.primary")
                # 저장하면 설정 창이 닫히고, 처음 쓸 때 한 번 안내가 뜬다
                page.wait_for_selector(".modal:has-text('ChatGPT 요금제를 쓰고 있습니다')")
                self.assertEqual(page.locator(".modal").count(), 1)
                c = self.bridge._config
                self.assertEqual((c["api_mode"], c["chatgpt_model"]), ("chatgpt", "gpt-6.1-sol"))
                self.assertNotIn("SECRET", page.content())                        # 토큰은 화면에 오지 않는다
                page.wait_for_selector("#chatgpt-badge:not([hidden])")
                self.assertIn("ChatGPT 요금제 사용 중", page.inner_text("#chatgpt-badge"))
                self.shot(page, "chatgpt-welcome")
                page.click(".modal-foot button.primary")
                page.wait_for_selector(".modal", state="detached")
                deadline = time.time() + 5
                while not self.bridge._config.get("chatgpt_welcomed") and time.time() < deadline:
                    time.sleep(0.05)
                self.assertTrue(self.bridge._config.get("chatgpt_welcomed"))

                tid = page.evaluate("S.currentId")
                self.events.append({"type": "message", "thread_id": tid,
                                    "message": {"id": "e1", "role": "error", "content": "한도", "plan_limit": True}})
                page.wait_for_selector(".modal:has-text('사용 한도에 도달했습니다') button:has-text('사용량 관리')")
                self.shot(page, "chatgpt-limit")
                page.click(".modal-foot button:has-text('닫기')")
                self.assertEqual([e for e in errors if "favicon" not in e], [])
            finally:
                browser.close()
                self.bridge.save_settings({"api_mode": "chat_completions"})
                secret_store.delete(chatgpt_auth.TOKENS)

    def test_plan_models_in_the_composer_picker(self):
        """2.9.8: 대화 모델은 입력란에 있고, 이름만 보이며, 목록 아래 'ChatGPT 요금제'에서 로그인·선택한다."""
        from playwright.sync_api import sync_playwright
        import api
        import chatgpt_auth
        import secret_store
        import storage

        class FakeFlow:
            def __init__(self, *a, **k):
                pass

            def start(self):
                return "https://auth.openai.com/api/accounts/authorize?x=1"

            def wait(self):
                time.sleep(0.3)
                secret_store.set_json(chatgpt_auth.TOKENS, {
                    "access_token": "AT-SECRET", "refresh_token": "RT-SECRET", "client_id": "oaiapp_1",
                    "scopes": list(chatgpt_auth.SCOPES), "expires_at": time.time() + 3600, "email": "me@example.com"})
                return chatgpt_auth.status()

            def cancel(self):
                pass

        models = [("gpt-6.2-sol", "GPT-6.2 Sol"), ("gpt-6.1-sol", "GPT-6.1 Sol")]
        with sync_playwright() as p, patch.object(chatgpt_auth, "LoginFlow", FakeFlow), \
                patch.object(chatgpt_auth, "list_models", lambda timeout=20: models), \
                patch.object(chatgpt_auth, "logout", lambda: (secret_store.delete(chatgpt_auth.TOKENS), True)[1]):
            self.bridge._config.pop("chatgpt_welcomed", None)   # 첫 사용 안내를 다시 본다
            browser, page, errors = self.open(p)
            try:
                page.wait_for_selector("#composer #thread-model-picker:not([hidden])")   # 위쪽 막대가 아니라 입력란에
                self.assertEqual(page.locator("#topbar #thread-model").count(), 0)
                labels = page.evaluate("[...document.querySelectorAll('#thread-model option')].map((o) => o.textContent)")
                for label in labels:                                                      # 모델 이름만
                    self.assertNotRegex(label, "권장|가장|저렴|비용| — ", labels)
                self.assertIn("ChatGPT로 로그인…", labels)
                self.assertEqual(page.evaluate("document.querySelector('#thread-model optgroup').label"), "ChatGPT 요금제")
                self.shot(page, "composer-picker")
                page.select_option("#thread-model", "__chatgpt_login")
                page.wait_for_function("document.querySelector('#thread-model').value === 'chatgpt:gpt-6.2-sol'")
                self.assertEqual(self.bridge._config.get("api_mode", "chat_completions"), "chat_completions")   # 방식은 그대로
                tid = page.evaluate("S.currentId")
                thread = storage.load_thread(tid)
                self.assertEqual(thread["model"], "chatgpt:gpt-6.2-sol")
                settings = self.bridge._thread_api_settings(thread)
                self.assertEqual((settings.mode, settings.model), (api.CHATGPT_MODE, "gpt-6.2-sol"))
                self.assertEqual(self.bridge._key_for(thread["model"]), api.CHATGPT_KEY)
                page.wait_for_selector(".modal:has-text('ChatGPT 요금제를 쓰고 있습니다')")
                page.click(".modal-foot button.primary")
                page.wait_for_selector("#composer-wrap #chatgpt-badge:not([hidden])")
                self.shot(page, "composer-chatgpt")
                # 다른 모델로 바꾸면 표시가 사라진다
                page.select_option("#thread-model", api.DEFAULT_MODEL)
                page.wait_for_selector("#chatgpt-badge", state="hidden")
                # 로그아웃하면 목록에서 빠지고 다시 '로그인…'
                self.assertTrue(self.bridge.chatgpt_logout().get("ok", True))
                page.evaluate("(async () => { applyState(await api().get_state()); renderThreadModel(); })()")
                page.wait_for_function("[...document.querySelectorAll('#thread-model option')].some((o) => o.value === '__chatgpt_login')")
                self.assertEqual(self.bridge.set_thread_model(tid, "chatgpt:gpt-6.2-sol")["ok"], False)
                self.assertNotIn("SECRET", page.content())
                self.assertEqual([e for e in errors if "favicon" not in e], [])
            finally:
                browser.close()
                secret_store.delete(chatgpt_auth.TOKENS)
                self.bridge._config.pop("chatgpt_welcomed", None)


def load_tests(loader, tests, pattern):
    suite = unittest.TestSuite()
    for name in ChatgptUiTests._tests():
        suite.addTest(ChatgptUiTests(name))
    return suite


if __name__ == "__main__":
    unittest.main()
