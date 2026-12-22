# SPDX-FileCopyrightText: 2026 Beomjoon Kim
# SPDX-License-Identifier: AGPL-3.0-only
"""2.9.4 화면 점검: 우측 위 '공용 작업 공간' 버튼, 공간 만들기, 호스트·참가자의 방 화면(띠·보낸 사람·숨기는 토글), 휴대폰 폭.
실제 회원 서버(server/accounts, 로컬 HTTP)를 띄우고, 두 회원이 한 기기에서 번갈아 로그인한다."""
import importlib.util
import os
from pathlib import Path
import sys
import tempfile
import threading
import time
import unittest
from http.server import ThreadingHTTPServer
from unittest.mock import patch

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.join(HERE, "..", "server", "accounts"))

HAVE_PLAYWRIGHT = importlib.util.find_spec("playwright") is not None
CHROMIUM = os.environ.get("PLAYWRIGHT_CHROMIUM") or ("/opt/pw-browsers/chromium" if os.path.exists("/opt/pw-browsers/chromium") else None)
SHOTS = os.environ.get("POSCHAT_UI_SHOTS")
FAST = {"n": 2 ** 10, "r": 8, "p": 1}
PNG = bytes.fromhex("89504e470d0a1a0a0000000d4948445200000001000000010806000000"
                    "1f15c4890000000d49444154789c63f8cfc0f01f0005000201e2b4e2950000000049454e44ae426082")


@unittest.skipUnless(HAVE_PLAYWRIGHT, "Playwright가 없어 화면 점검을 건너뜁니다")
class RoomsUiTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        import accounts_server as acc
        import account
        import e2e
        import rooms
        import ui_harness
        from support import isolated_app_dir, preserved_hooks

        cls.saved_env = {k: os.environ.get(k) for k in ("APPDATA", "POSTECH_CHAT_SECRETS")}
        cls.hooks = preserved_hooks()
        cls.hooks.__enter__()
        cls.isolation = isolated_app_dir()
        data_dir = cls.isolation.__enter__()
        cls.tmp = tempfile.TemporaryDirectory()
        import storage
        cls.patches = [patch.dict(acc.SCRYPT, FAST), patch.dict(e2e.SCRYPT, FAST),
                       patch.object(storage, "SESSIONS_DIR", Path(data_dir) / "sessions"),
                       patch.object(rooms.RoomHub, "start", lambda self: None)]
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
        assert cls.bridge.account_auth("signup", "b@example.com", "pass-word-123")["ok"]
        cls.bridge.account_auth("logout")
        assert cls.bridge.account_auth("signup", "a@example.com", "pass-word-123")["ok"]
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
            page.screenshot(path=os.path.join(SHOTS, f"room-{name}.png"))

    def visible(self, page, sel):
        return page.evaluate(f"() => {{ const e = document.querySelector({sel!r}); return !!e && e.checkVisibility(); }}")

    def switch(self, email):
        self.bridge.account_auth("logout")
        assert self.bridge.account_auth("login", email, "pass-word-123")["ok"]
        self.bridge._rooms().sync()

    def test_rooms_screens(self):
        from playwright.sync_api import sync_playwright
        import main
        import ui_harness

        with sync_playwright() as p:
            browser = p.chromium.launch(**({"executable_path": CHROMIUM} if CHROMIUM else {}))
            try:
                page = browser.new_page(viewport={"width": 1280, "height": 860})
                errors = []
                page.on("pageerror", lambda e: errors.append(str(e)))
                page.add_init_script(ui_harness.INIT_SCRIPT)
                page.goto(self.url)
                page.wait_for_selector("#btn-rooms:not([hidden])")
                order = page.evaluate("() => [...document.querySelectorAll('#topbar > *')].filter((e) => e.checkVisibility()).map((e) => e.id)")
                self.assertEqual(order[-1], "btn-rooms", order)          # 우측 위 맨 끝

                # 호스트 a: 공간 만들기
                page.click("#btn-rooms")
                page.wait_for_selector(".modal :text('아직 공용 작업 공간이 없습니다')")
                page.fill(".room-create input[placeholder^='공간 이름']", "졸업 프로젝트")
                page.fill(".room-create input[placeholder^='초대할 회원']", "b@example.com")
                self.shot(page, "1-create")
                page.click(".room-create .btn.primary:has-text('만들기')")
                page.wait_for_selector(".room-banner")
                self.assertIn("👥 졸업 프로젝트", page.inner_text("#chat-title"))
                self.assertIn("내가 호스트 · 참가자 1명", page.inner_text(".room-banner"))
                self.assertIn("공용 작업 공간 '졸업 프로젝트'을 열었습니다", page.inner_text(".msg.room-note"))
                self.assertFalse(self.visible(page, "#agent-label"))      # 방에서는 늘 에이전트(토글 없음)
                self.assertTrue(self.visible(page, "#thread-model-picker"))   # 호스트는 모델을 고른다
                self.shot(page, "2-host-room")

                # 참가자 b: 초대받은 공간에서 메시지 보내기
                self.switch("b@example.com")
                page.reload()
                page.wait_for_selector(".thread:has-text('👥 졸업 프로젝트')")
                page.click(".thread:has-text('👥 졸업 프로젝트')")
                page.wait_for_selector(".room-banner")
                self.assertIn("호스트 a@example.com", page.inner_text(".room-banner"))
                self.assertIn("내 API 키", page.inner_text(".room-banner"))
                self.assertFalse(self.visible(page, "#agent-label"))
                self.assertTrue(self.visible(page, "#thread-model-picker"))     # 2.9.5: 내 에이전트라 모델도 내가 고른다
                self.assertTrue(self.visible(page, "#btn-attach"))           # 2.9.5: 방에서도 파일·이미지를 보낸다
                self.assertFalse(self.visible(page, "#ws-chip"))
                png = os.path.join(self.tmp.name, "chart.png")
                with open(png, "wb") as f:
                    f.write(PNG)
                page.set_input_files("#file-input", png)
                page.wait_for_function("S.attach.length === 1 && S.attach[0].status === 'ready'")
                page.fill("#input", "데이터 전처리 계획 세워 줘")

                def fake_run(self_, history, task, forced=None, attached=()):
                    import pathlib
                    assert [a["name"] for a in attached] == ["chart.png"], attached
                    (pathlib.Path(self_.workspace) / "plot.png").write_bytes(PNG)
                    return "1) 결측치 처리 2) 정규화 — **pandas**로 하면 됩니다."
                with patch.object(main.Agent, "run", fake_run):          # b의 에이전트(b의 API 키)가 답한다
                    page.click("#btn-send")
                    page.wait_for_selector(".msg.user .bubble:has-text('데이터 전처리')")
                    page.wait_for_selector(".msg.user .msg-files")
                    page.wait_for_selector(".msg.assistant .msg-files .file-img img[src^='data:']", timeout=15000)   # 결과 이미지
                self.assertEqual(page.locator(".msg.user.from-other").count(), 0)   # 내 메시지는 보낸 사람 표시 없음
                self.assertEqual(page.locator(".msg.assistant .room-from").count(), 0)   # 내 에이전트의 답
                self.assertIn("pandas", page.inner_text(".msg.assistant"))
                # 2.9.6 공유 드라이브: 오른쪽 패널에 폴더 트리(보낸 파일·에이전트 결과)
                page.wait_for_selector("#drive-panel:not([hidden]) .drive-row.file:has-text('plot.png')")
                page.wait_for_selector(".drive-row.dir:has-text('받은 파일')")
                self.assertTrue(page.locator(".drive-row.file:has-text('chart.png')").is_visible())
                self.shot(page, "3-member-answered")
                for sel in ("#btn-share", "#ws-chip"):                      # 작업 폴더 바꾸기·공유는 숨김
                    self.assertFalse(self.visible(page, sel), sel)
                self.assertIn("공용 작업 공간에 메시지", page.get_attribute("#input", "placeholder"))
                page.click(".room-banner button:has-text('관리')")
                page.wait_for_selector(".room-item")
                self.assertTrue(page.locator(".room-item .btn:has-text('나가기')").count())
                self.assertEqual(page.locator(".room-item .btn:has-text('초대')").count(), 0)
                self.shot(page, "5-member-manage")
                page.keyboard.press("Escape")

                # 호스트 a: b의 메시지·파일과 b의 에이전트 답(누구의 에이전트인지)이 보인다
                end = time.time() + 10
                while time.time() < end and self.bridge._chat_runs:
                    time.sleep(0.05)
                self.switch("a@example.com")
                page.reload()
                page.wait_for_selector(".msg.user.from-other")
                self.assertIn("b@example.com", page.inner_text(".msg.user.from-other .room-from"))
                page.wait_for_selector(".msg.assistant .room-from")
                self.assertEqual(page.inner_text(".msg.assistant .room-from"), "b@example.com의 에이전트")
                page.wait_for_selector(".msg.assistant .msg-files .file-img img[src^='data:']")
                page.wait_for_selector("#drive-panel:not([hidden]) .drive-row.file:has-text('plot.png')")
                self.assertIn("b@example.com", page.get_attribute(".drive-row.file:has-text('plot.png')", "title"))
                notes = os.path.join(self.tmp.name, "회의록.md")
                with open(notes, "w", encoding="utf-8") as f:
                    f.write("# 회의록")
                page.set_input_files("#drive-file", notes)                      # 패널에서 올리기
                page.wait_for_selector(".drive-row.file:has-text('회의록.md')")
                page.wait_for_selector("#drive-foot:has-text('모두와 같음')")
                page.click(".drive-row.dir:has-text('받은 파일')")              # 폴더 접기
                page.wait_for_selector(".drive-row.file:has-text('chart.png')", state="detached")
                self.shot(page, "4-host-room")
                page.click("#drive-close")                                       # 닫으면 오른쪽 가장자리의 탭만
                self.assertTrue(self.visible(page, "#drive-tab"))
                self.assertFalse(self.visible(page, "#drive-panel"))
                self.shot(page, "4b-drive-tab")
                page.click("#drive-tab")
                page.wait_for_selector("#drive-panel:not([hidden])")
                page.click(".room-banner button:has-text('공유 드라이브')")      # 띠의 버튼으로도 열고 닫는다
                self.assertFalse(self.visible(page, "#drive-panel"))

                # 휴대폰 폭: 방 대화와 일반 대화(버튼 다섯 개) 모두 위쪽 막대가 넘치지 않는다
                for width in (390, 360):
                    page.set_viewport_size({"width": width, "height": 800})
                    page.evaluate("() => setCollapsed(true)")
                    page.wait_for_timeout(250)
                    over = page.evaluate("() => { const b = document.querySelector('#topbar'); return b.scrollWidth - b.clientWidth; }")
                    self.assertLessEqual(over, 0, width)
                self.shot(page, "6-narrow-room")
                page.evaluate("async () => { await newThread(); }")
                self.assertEqual(page.get_attribute("#input", "placeholder"), "무엇이든 물어보세요")
                self.assertFalse(self.visible(page, "#drive-panel"))           # 일반 대화에는 드라이브가 없다
                self.assertFalse(self.visible(page, "#drive-tab"))
                self.assertTrue(self.visible(page, "#btn-attach"))
                for width in (390, 360):
                    page.set_viewport_size({"width": width, "height": 800})
                    page.evaluate("() => setCollapsed(true)")
                    page.wait_for_timeout(250)
                    over = page.evaluate("() => { const b = document.querySelector('#topbar'); return b.scrollWidth - b.clientWidth; }")
                    self.assertLessEqual(over, 0, width)
                    self.assertTrue(self.visible(page, "#btn-rooms"), width)
                self.shot(page, "7-narrow")
                self.assertEqual(errors, [])
            finally:
                browser.close()


if __name__ == "__main__":
    unittest.main()
