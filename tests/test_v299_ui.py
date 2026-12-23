# SPDX-FileCopyrightText: 2026 Beomjoon Kim
# SPDX-License-Identifier: AGPL-3.0-only
"""2.9.9 화면: 사이드바 정리(브라우저 빼기·플러그인은 연결·도구 탭), 우편함 빨간 뱃지·새 우편 알림, 공용 공간 '일반 메시지'."""
import os
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from test_ui_smoke import HAVE_PLAYWRIGHT, UiSmokeTests  # noqa: E402


@unittest.skipUnless(HAVE_PLAYWRIGHT, "Playwright가 없어 화면 점검을 건너뜁니다")
class V299UiTests(UiSmokeTests):
    @classmethod
    def _tests(cls):
        return [n for n in cls.__dict__ if n.startswith("test_")]

    def test_sidebar_mailbox_and_room_chat(self):
        from playwright.sync_api import sync_playwright

        items = [{"id": 7, "kind": "share", "from": "b@example.com", "size": 10, "created": 0}]
        with sync_playwright() as p, patch.object(type(self.bridge), "mail_check",
                                                  lambda self_: {"ok": True, "items": list(items), "replies": 0}):
            browser, page, errors = self.open(p)
            try:
                # 사이드바: 브라우저·플러그인 칸이 없다. 플러그인은 연결·도구 창의 탭
                self.assertEqual(page.locator("#btn-browser").count(), 0)
                self.assertEqual(page.locator("#btn-plugins").count(), 0)
                page.click("#btn-mcp")
                page.wait_for_selector(".hub-tab:has-text('플러그인')")
                page.keyboard.press("Escape")
                page.wait_for_selector(".modal", state="detached")

                # 우편함: 새 우편이 오면 빨간 뱃지·알림(누르면 우편함)·창 제목에 개수
                page.evaluate("mailMemberChanged({ signed_in: true, email: 'a@example.com', features: ['share', 'agents'], mail_keys: true })")
                page.wait_for_selector("#btn-mailbox .mail-badge:not([hidden])")
                self.assertEqual(page.inner_text("#btn-mailbox .mail-badge"), "1")
                color = page.evaluate("getComputedStyle(document.querySelector('#btn-mailbox .mail-badge')).backgroundColor")
                self.assertEqual(color, "rgb(229, 72, 77)")
                page.wait_for_selector("#toast:not([hidden]) .toast-action:has-text('우편함 열기')")
                self.assertIn("b@example.com", page.inner_text("#toast"))
                self.assertTrue(page.evaluate("document.title.startsWith('(1) ')"))
                # 같은 우편으로는 다시 알리지 않는다
                page.evaluate("window._notified = []; const real = mailNotify; mailNotify = (t, ...a) => { _notified.push(t); return real(t, ...a); }; 0")
                page.evaluate("mailRefresh()")
                page.wait_for_timeout(400)
                self.assertEqual(page.evaluate("_notified"), [])
                self.shot(page, "mail-badge")

                # 공용 작업 공간: 입력란에 '일반 메시지' 켜기, 켜면 안내 글이 바뀐다
                self.assertFalse(page.is_visible("#room-chat-label"))
                page.evaluate("S.thread.room = { id: 'r1', title: '팀', host: 'a@example.com', role: 'host', members: ['a@example.com', 'b@example.com'] }; renderThreadModel()")
                page.wait_for_selector("#room-chat-label", state="visible")
                self.assertIn("내 에이전트가 답합니다", page.get_attribute("#input", "placeholder"))
                page.click("#room-chat-label")
                self.assertIn("에이전트는 답하지 않습니다", page.get_attribute("#input", "placeholder"))
                self.shot(page, "room-chat-toggle")
                # 다른 참가자의 일반 메시지: 보고 있지 않은 공간이면 알림(누르면 그 대화)
                page.evaluate("document.querySelector('#toast').hidden = true")
                page.evaluate("onBackendEvent({ type: 'room_chat', thread_id: 'other-room', from: 'b@example.com', title: '팀', text: '3시 어때요?' })")
                page.wait_for_selector("#toast:not([hidden]) .toast-action:has-text('열기')")
                self.assertIn("b@example.com (팀): 3시 어때요?", page.inner_text("#toast"))
                self.assertEqual([e for e in errors if "favicon" not in e], [])
            finally:
                browser.close()

    def test_paper_opens_and_closes_on_an_older_webview(self):
        """2.9.9: Promise.try·URL.parse 같은 최신 기능이 없는 웹뷰에서도 논문 PDF가 열리고 닫힌다(화면·작업자 모두)."""
        import tempfile

        from playwright.sync_api import sync_playwright

        from test_paper import PAGES, make_pdf

        strip = ("for (const [o, k] of [[Promise, 'try'], [Promise, 'withResolvers'], [URL, 'parse'], [URL, 'canParse'],"
                 " [Math, 'sumPrecise'], [AbortSignal, 'any']]) { try { delete o[k]; } catch (e) {} }\n")
        shim = open(os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "web", "pdf-shims.js"),
                    encoding="utf-8").read()
        with tempfile.TemporaryDirectory() as tmp, sync_playwright() as p:
            pdf = os.path.join(tmp, "old.pdf")
            with open(pdf, "wb") as f:
                f.write(make_pdf(PAGES))
            from test_ui_smoke import CHROMIUM
            browser = p.chromium.launch(**({"executable_path": CHROMIUM} if CHROMIUM else {}))
            try:
                page = browser.new_page(viewport={"width": 1240, "height": 860})
                errors, worker_checks = [], []
                page.on("pageerror", lambda e: errors.append(str(e)))
                page.on("worker", lambda w: worker_checks.append(w))
                # 화면과 작업자 모두에서 먼저 지운 뒤 채운다(오래된 웹뷰 흉내)
                page.route("**/pdf-shims.js", lambda route: route.fulfill(
                    status=200, content_type="text/javascript", body=strip + shim))
                page.add_init_script(self.init_script)
                page.goto(self.url)
                page.wait_for_selector("#btn-mcp")
                self.assertEqual(page.evaluate("typeof Promise.try + typeof URL.parse + typeof Math.sumPrecise"), "functionfunctionfunction")
                page.click("#btn-paper")
                page.wait_for_selector("#paper-pane:not([hidden])")
                page.set_input_files("#paper-pane input[type=file]", pdf)
                page.wait_for_selector(".pdf-page[data-page='1'] .textLayer span")
                self.assertTrue(worker_checks)
                self.assertIn("pdf-worker.js", worker_checks[0].url)
                page.click("button[aria-label='논문 화면 닫기']")
                page.wait_for_selector("#paper-pane", state="hidden")
                self.assertFalse(page.evaluate("document.querySelector('#app').classList.contains('paper-open')"))
                self.assertEqual(errors, [])
            finally:
                browser.close()


def load_tests(loader, tests, pattern):
    suite = unittest.TestSuite()
    for name in V299UiTests._tests():
        suite.addTest(V299UiTests(name))
    return suite


if __name__ == "__main__":
    unittest.main()
