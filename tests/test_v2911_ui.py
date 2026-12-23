# SPDX-FileCopyrightText: 2026 Beomjoon Kim
# SPDX-License-Identifier: AGPL-3.0-only
"""2.9.11 화면: 사이드바(Agents·공용 작업 공간 패널, Lab·자동화 없음), 입력란의 에이전트 선택, 대화 폴더 패널, 이미지·PDF 뷰어."""
import base64
import io
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from test_ui_smoke import HAVE_PLAYWRIGHT, UiSmokeTests  # noqa: E402

try:
    from PIL import Image
    HAVE_PIL = True
except ImportError:
    HAVE_PIL = False


@unittest.skipUnless(HAVE_PLAYWRIGHT and HAVE_PIL, "Playwright·Pillow가 없어 화면 점검을 건너뜁니다")
class V2911UiTests(UiSmokeTests):
    @classmethod
    def _tests(cls):
        return [n for n in cls.__dict__ if n.startswith("test_")]

    def test_sidebar_agents_and_picker(self):
        from playwright.sync_api import sync_playwright

        with sync_playwright() as p:
            browser, page, errors = self.open(p)
            try:
                for sel in ("#btn-lab", "#btn-auto", "#agent-label"):
                    self.assertEqual(page.locator(sel).count(), 0, sel)
                self.assertTrue(page.is_visible("#btn-agents"))
                page.wait_for_selector("#thread-agent-picker:not([hidden])")
                opts = page.evaluate("[...document.querySelectorAll('#thread-agent option')].map(o => o.textContent)")
                self.assertEqual(opts[:2], ["일반 대화", "기본 에이전트"])
                # 자동화는 연결·도구 창의 탭
                page.click("#btn-mcp")
                page.wait_for_selector(".hub-tab:has-text('자동화')")
                page.keyboard.press("Escape")
                page.wait_for_selector(".modal", state="detached")

                # Agents 화면에서 만들기 → 입력란에서 고르기
                page.click("#btn-agents")
                page.wait_for_selector("#tool-view h1:has-text('Agents')")
                page.click("#tool-view button:has-text('새 에이전트')")
                page.fill(".agents-form input[aria-label='이름']", "논문 리뷰어")
                page.fill(".agents-form textarea[aria-label='지시문']", "기여·방법·한계를 표로")
                page.select_option(".agents-form select[aria-label='권한']", "read")
                page.click(".agents-form button:has-text('만들기')")
                page.wait_for_selector(".agents-item:has-text('논문 리뷰어')")
                self.shot(page, "2911-agents")
                page.click(".agents-item:has-text('논문 리뷰어') button:has-text('이 대화에서 쓰기')")
                page.wait_for_selector("#tool-view", state="hidden")
                page.wait_for_function("S.thread && S.thread.agent && S.thread.agent.startsWith('ag_')")
                self.assertIn("논문 리뷰어", page.evaluate("document.querySelector('#thread-agent').selectedOptions[0].textContent"))
                self.assertTrue(page.evaluate("document.querySelector('#agent-toggle').checked"))
                page.select_option("#thread-agent", "none")
                page.wait_for_function("S.thread.agent === 'none'")
                self.assertFalse(page.evaluate("document.querySelector('#agent-toggle').checked"))
                self.shot(page, "2911-agent-picker")

                # 공용 작업 공간은 대화 목록이 아니라 따로 된 패널에
                page.evaluate("""S.threads = [{ id: 'room1', title: '팀 공간', updated: Date.now() / 1000, room: true },
                    { id: 'c1', title: '보통 대화', updated: Date.now() / 1000 }]; renderSidebar()""")
                page.wait_for_selector("#room-panel:not([hidden]) .thread:has-text('팀 공간')")
                self.assertEqual(page.locator("#thread-list .thread:has-text('팀 공간')").count(), 0)
                self.assertEqual(page.locator("#thread-list .thread:has-text('보통 대화')").count(), 1)
                self.shot(page, "2911-room-panel")
                self.assertEqual([e for e in errors if "favicon" not in e], [])
            finally:
                browser.close()

    def test_folder_panel_and_viewer(self):
        import attachments
        import storage
        from playwright.sync_api import sync_playwright

        png = io.BytesIO()
        Image.new("RGB", (320, 200), "orange").save(png, "PNG")
        pdf = io.BytesIO()
        Image.new("RGB", (600, 800), "white").save(pdf, "PDF", save_all=True,
                                                   append_images=[Image.new("RGB", (600, 800), "gray")])
        with tempfile.TemporaryDirectory() as tmp, patch.object(storage, "SESSIONS_DIR", Path(tmp) / "sessions"), \
                sync_playwright() as p:
            t = self.bridge.new_thread()
            thread = storage.load_thread(t["id"])
            thread["workspace_chosen"] = True
            thread["title"] = "폴더 대화"
            storage.save_thread(thread)
            folder = storage.session_dir(t["id"])
            (folder / "그림.png").write_bytes(png.getvalue())
            (folder / "보고서.pdf").write_bytes(pdf.getvalue())
            image_item = attachments.upload_chunk("e" * 32, "첨부.png", 0, base64.b64encode(png.getvalue()).decode(), True)
            browser, page, errors = self.open(p)
            try:
                page.evaluate(f"(async () => {{ await refreshThreads(); await openThread({t['id']!r}); }})()")
                page.wait_for_selector("#drive-panel:not([hidden]) #drive-title:has-text('대화 폴더')")
                page.wait_for_selector("#drive-tree .drive-row:has-text('보고서.pdf')")
                self.assertTrue(page.is_visible("#drive-tree .drive-row:has-text('그림.png')"))
                self.shot(page, "2911-folder-panel")

                # 대화 폴더의 PDF → 오른쪽 뷰어에 쪽이 그려진다
                page.click("#drive-tree .drive-row:has-text('보고서.pdf')")
                page.wait_for_selector("#artifact-panel.viewer-mode .viewer-page canvas", timeout=20000)
                self.assertIn("2쪽", page.inner_text(".viewer-pdf-info"))
                self.assertTrue(page.locator(".artifact-tabs").is_hidden())
                self.shot(page, "2911-viewer-pdf")

                # 첨부 이미지 → 같은 뷰어
                page.evaluate(f"openAttachment({{ id: {image_item['id']!r}, name: '첨부.png', kind: 'image' }})")
                page.wait_for_selector("#artifact-panel .viewer-img")
                page.wait_for_function("document.querySelector('.viewer-img').naturalWidth === 320")
                self.assertEqual(page.inner_text("#artifact-title"), "첨부.png")
                page.click("#artifact-close")
                self.assertTrue(page.locator("#artifact-panel").is_hidden())

                # 뷰어가 닫힌 뒤 아티팩트는 원래 단추와 함께 열린다
                page.evaluate("S.thread.messages.push({ id: 'm1', role: 'assistant', content: '```html artifact title=\"표\"\\n<b>x</b>\\n```' }); renderMessages(); openArtifact('html:표', 1)")
                page.wait_for_selector("#artifact-panel:not(.viewer-mode) .artifact-frame")
                self.assertTrue(page.locator(".artifact-tabs").is_visible())
                self.assertEqual([e for e in errors if "favicon" not in e], [])
            finally:
                browser.close()


def load_tests(loader, tests, pattern):
    suite = unittest.TestSuite()
    for name in V2911UiTests._tests():
        suite.addTest(V2911UiTests(name))
    return suite


if __name__ == "__main__":
    unittest.main()
