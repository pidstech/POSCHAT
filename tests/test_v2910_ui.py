# SPDX-FileCopyrightText: 2026 Beomjoon Kim
# SPDX-License-Identifier: AGPL-3.0-only
"""2.9.10 Lab 화면: 새 실험에서 파일 고르기→바로 실행, 실행 전 설치할 패키지 안내, 실패한 Run의 원인 안내."""
import os
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from test_lab_ui import HAVE_PLAYWRIGHT, LabUiTests  # noqa: E402


@unittest.skipUnless(HAVE_PLAYWRIGHT, "Playwright가 없어 화면 점검을 건너뜁니다")
class Lab2910UiTests(LabUiTests):
    def test_quick_start_install_notice_and_failure_hint(self):
        import py_packages
        from playwright.sync_api import sync_playwright

        (self.ws / "fail.py").write_text("import argparse\np = argparse.ArgumentParser(); p.add_argument('--n', type=int, default=3)\n"
                                         "p.parse_args()\nopen('missing.csv')\n")
        (self.ws / "needs.py").write_text("import fakepkg_zz\n")
        with sync_playwright() as p:
            browser, page, errors = self.open(p)
            try:
                page.click("#btn-lab")
                page.wait_for_selector(".lab-new")
                page.click(".lab-new")
                page.wait_for_selector(".modal select[aria-label='실행할 파일'] option[value='fail.py']", state="attached")
                page.select_option(".modal select[aria-label='실행할 파일']", "fail.py")
                page.wait_for_selector(".lab-new-hint:has-text('인자 1개')")
                self.assertEqual(page.input_value(".modal input[aria-label='실험 이름']"), "fail")
                self.assertEqual(page.input_value(".modal input[aria-label='파라미터 이름']"), "n")
                self.assertEqual(page.input_value(".modal input[aria-label='파라미터 값']"), "3")
                self.shot(page, "lab-new-quick")
                page.click(".modal-foot button:has-text('만들고 ▶ 실행')")
                # 저장된 설정이 있으니 바로 승인 창(파라미터만 묻는 단계 없이)
                approve = page.locator(".modal:has(h2:has-text('실험 실행 승인'))")
                approve.wait_for()
                self.assertIn("--n 3", approve.locator("pre").inner_text())
                approve.locator(".modal-foot button:has-text('실행')").click()
                page.wait_for_selector(".lab-fail")
                self.assertNotIn("null", page.inner_text(".lab-detail"))   # 설명이 없을 때 'null'이 보이던 문제
                self.assertIn("파일을 찾지 못했습니다", page.inner_text(".lab-fail"))
                self.assertIn("missing.csv", page.inner_text(".lab-fail"))
                self.assertTrue(page.is_visible(".lab-fail button:has-text('다시 실행')"))
                self.assertTrue(page.is_visible("#lab-log"))      # 실패하면 출력이 위로
                self.shot(page, "lab-fail")

                # 실행 설정을 needs.py로 바꾸면 승인 창에 실행 전에 설치할 패키지가 보인다
                with patch.object(py_packages, "vet", return_value=(True, "")):
                    page.click("#lab-tab-setup")
                    page.wait_for_selector(".lab-form input[aria-label='스크립트·노트북 경로']")
                    page.wait_for_timeout(500)    # Run이 끝난 알림으로 다시 그려지는 것이 지나가게
                    page.fill(".lab-form input[aria-label='스크립트·노트북 경로']", "needs.py")
                    page.click("button:has-text('설정 저장')")
                    page.wait_for_selector("#toast:has-text('실행 설정을 저장했습니다')")
                    page.click(".lab-run-btn")
                    page.locator(".modal:has(h2:has-text('실행할 설정')) .modal-foot button:has-text('다음')").click()
                    approve = page.locator(".modal:has(h2:has-text('실험 실행 승인'))")
                    approve.wait_for()
                    self.assertIn("실행 전에 설치할 패키지(PyPI): fakepkg-zz", approve.inner_text())
                    self.shot(page, "lab-install")
                    approve.locator(".modal-foot button:has-text('취소')").click()
                self.assertEqual([e for e in errors if "favicon" not in e], [])
            finally:
                browser.close()


def load_tests(loader, tests, pattern):
    return unittest.TestSuite([Lab2910UiTests(n) for n in Lab2910UiTests.__dict__ if n.startswith("test_")])


if __name__ == "__main__":
    unittest.main()
