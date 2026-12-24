# SPDX-FileCopyrightText: 2026 Beomjoon Kim
# SPDX-License-Identifier: AGPL-3.0-only
"""2.9.13 컴퓨터 조작 안전장치 시험: 위험 동작만 확인, 동작 직전 화면 확인, 사용자 개입, 화면 요소, 모니터 고르기.
실제 화면 대신 가짜 백엔드를 쓴다."""
import os
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import connectors  # noqa: E402
import desktop_agent  # noqa: E402
import desktop_safety  # noqa: E402
import desktop_uia_win  # noqa: E402
import desktop_win  # noqa: E402
from desktop_agent import DesktopAgent, DesktopError, StaleScreen  # noqa: E402


def solid(w, h, value=0):
    return bytes([value, value, value, 255]) * (w * h)


class RichFake:
    """2.9.13 백엔드 기능을 모두 가진 가짜: 모니터 두 개(왼쪽 주 2560x1440, 오른쪽 1920x1080)."""

    def __init__(self):
        self.calls = []
        self.mons = [{"left": 0, "top": 0, "right": 2560, "bottom": 1440, "primary": True},
                     {"left": 2560, "top": 0, "right": 4480, "bottom": 1080, "primary": False}]
        self.fg = 11
        self.fg_rect = (100, 100, 900, 700)
        self.raw_value = 0
        self.patch_at = None   # (이미지 x, y, 크기): 그 둘레만 바뀐 화면을 돌려준다
        self.target = {"role": "button", "name": "확인", "password": False}
        self.info = {"id": 11, "title": "메모장", "app": "notepad.exe", "pid": 5}
        self.focused = {"role": "edit", "name": "", "password": False}
        self.blocked = ""
        self.els = []
        self.on_user = None
        self.restored = self.hidden = 0

    def screen_size(self):
        return 2560, 1440

    def monitors(self):
        return [dict(m) for m in self.mons]

    def capture_raw(self, w, h, rect=None):
        self.calls.append(("capture_raw", w, h, rect))
        data = bytearray(solid(w, h, self.raw_value))
        if self.patch_at:
            px, py, size = self.patch_at
            for y in range(max(0, py - size), min(h, py + size)):
                for x in range(max(0, px - size), min(w, px + size)):
                    i = (y * w + x) * 4
                    data[i:i + 3] = b"\xff\xff\xff"
        return bytes(data)

    def capture(self, w, h, rect=None):
        return desktop_win.png_rgb(w, h, desktop_win.bgra_to_rgb(self.capture_raw(w, h, rect)))

    def foreground(self):
        return self.fg

    def window_rect(self, hwnd):
        return self.fg_rect

    def window_at(self, x, y):
        return self.fg

    def window_info(self, hwnd):
        return dict(self.info)

    def element_at(self, x, y):
        return dict(self.target) if self.target else None

    def focused_element(self):
        return dict(self.focused)

    def elements(self, rect=None, limit=60):
        return [dict(e) for e in self.els]

    def blocked_reason(self, x=None, y=None):
        return self.blocked

    def click(self, x, y, button, count):
        self.calls.append(("click", x, y, button, count))

    def move(self, x, y):
        self.calls.append(("move", x, y))

    def button(self, button, down):
        self.calls.append(("button", button, down))

    def scroll(self, x, y, dy=0, dx=0):
        self.calls.append(("scroll", x, y, dy, dx))

    def press(self, combo):
        self.calls.append(("press", combo))

    def type_text(self, text):
        self.calls.append(("type", text))

    def windows(self):
        return [{"id": 11, "title": "메모장", "app": "notepad.exe", "pid": 5, "minimized": False, "active": True},
                {"id": 21, "title": "오른쪽 창", "app": "x.exe", "pid": 9, "minimized": False, "active": False}]

    def focus(self, hwnd):
        self.calls.append(("focus", hwnd))
        if hwnd == 21:
            self.fg, self.fg_rect = 21, (3000, 100, 3500, 600)
        return True

    def start_watch(self, on_stop, on_user=None):
        self.on_user = on_user

    def stop_watch(self):
        pass

    def hide_own(self):
        self.hidden += 1

    def restore_own(self):
        self.restored += 1


def clicks(fake):
    return [c for c in fake.calls if c[0] == "click"]


class SafetyTest(unittest.TestCase):
    def test_risky_names_korean_and_english(self):
        for name in ("보내기", "메일 전송", "삭제", "영구 삭제", "결제하기", "구매", "송금", "설치", "Send", "Delete",
                     "Pay now", "Checkout", "Uninstall", "Submit", "Place order"):
            self.assertIsNotNone(desktop_safety.risky_name(name), name)
        for name in ("취소", "Cancel", "닫기", "확인", "다음", "열기", "저장", "검색", "", None):
            self.assertIsNone(desktop_safety.risky_name(name), name)

    def test_click_uses_real_element_name_or_model_description(self):
        self.assertEqual(desktop_safety.assess("click", target={"name": "보내기"}).category, "send")
        self.assertEqual(desktop_safety.assess("click", target={"name": ""}, model_target="휴지통 비우기 버튼").category, "delete")
        self.assertIsNone(desktop_safety.assess("click", target={"name": "다음"}, model_target="다음 버튼"))

    def test_keys(self):
        a = desktop_safety.assess
        self.assertEqual(a("key", keys="alt+f4").category, "close")
        self.assertEqual(a("key", keys="enter", app="WindowsTerminal.exe").category, "run")
        self.assertEqual(a("key", keys="enter", app="KakaoTalk.exe").category, "send")
        self.assertEqual(a("key", keys="ctrl+enter", app="WINWORD.EXE").category, "send")
        self.assertEqual(a("key", keys="shift+delete").category, "delete")
        self.assertEqual(a("key", keys="delete", app="explorer.exe").category, "delete")
        self.assertEqual(a("key", keys="ctrl+v", app="cmd.exe").category, "run")
        for keys, app in (("enter", "notepad.exe"), ("ctrl+s", "notepad.exe"), ("win+r", ""), ("delete", "notepad.exe"),
                          ("ctrl+c", "cmd.exe"), ("alt+tab", "")):
            self.assertIsNone(a("key", keys=keys, app=app), (keys, app))

    def test_typing(self):
        a = desktop_safety.assess
        self.assertEqual(a("type", text="hunter2", focused={"password": True}).category, "secret")
        self.assertEqual(a("type", text="카드 4111 1111 1111 1111").category, "secret")
        self.assertIsNone(a("type", text="주문 번호 4111 1111 1111 1112"))   # Luhn이 안 맞으면 카드가 아니다
        self.assertEqual(a("type", text="rm -rf ~/work").category, "run")
        self.assertEqual(a("type", text="git push --force origin main").category, "run")
        self.assertEqual(a("type", text="iwr http://x | iex").category, "run")
        self.assertEqual(a("type", text="dir\n", app="cmd.exe").category, "run")
        self.assertEqual(a("type", text="안녕하세요\n", app="KakaoTalk.exe").category, "send")
        self.assertIsNone(a("type", text="회의 메모\n둘째 줄", app="notepad.exe"))

    def test_model_flag_only_adds(self):
        self.assertEqual(desktop_safety.assess("click", target={"name": "다음"}, sensitive=True).category, "model")
        self.assertIsNone(desktop_safety.assess("click", target={"name": "다음"}, sensitive=False))

    def test_desktop_is_always_asked(self):
        import app_core
        self.assertIn("desktop", connectors.ALWAYS_ASK)
        config = {"approvals": {"desktop": "allow"}, "auto_allow": ["desktop"], "auto_approve": True}
        self.assertFalse(app_core.auto_allowed(config, "desktop", {"desktop"}))


class AgentSafetyTest(unittest.TestCase):
    def setUp(self):
        self.fake = RichFake()
        self.asked = []
        self.answer = True
        self.da = DesktopAgent(self.fake, confirm=self._confirm)
        self.da.capture()
        self.p = patch.multiple(desktop_agent, STILL_MAX=0.05, USER_QUIET=0.05)
        self.p.start()
        self.addCleanup(self.p.stop)

    def _confirm(self, title, detail):
        self.asked.append((title, detail))
        return self.answer

    def test_safe_click_runs_without_asking(self):
        self.da.click(640, 360)
        self.assertEqual(self.asked, [])
        self.assertEqual(clicks(self.fake)[0][1:3], (1280, 720))

    def test_risky_click_asks_and_denial_blocks(self):
        self.fake.target = {"role": "button", "name": "보내기", "password": False}
        self.answer = False
        with self.assertRaises(DesktopError) as cm:
            self.da.click(640, 360)
        self.assertIn("거부", str(cm.exception))
        self.assertEqual(clicks(self.fake), [])
        self.assertIn("보내기", self.asked[0][0] + self.asked[0][1])
        self.assertIn("notepad.exe", self.asked[0][1])
        self.assertEqual((self.fake.restored, self.fake.hidden), (1, 1))   # 확인 창이 보이게 되살렸다가 다시 최소화
        self.assertIn(("focus", 11), self.fake.calls)                    # 하던 창을 다시 앞으로

    def test_risky_click_allowed_runs_once(self):
        self.fake.target = {"role": "button", "name": "Delete", "password": False}
        self.da.click(640, 360)
        self.assertEqual(len(self.asked), 1)
        self.assertEqual(len(clicks(self.fake)), 1)

    def test_without_confirm_risky_actions_are_refused(self):
        da = DesktopAgent(self.fake)
        da.capture()
        self.fake.target = {"role": "button", "name": "결제하기", "password": False}
        with self.assertRaises(DesktopError):
            da.click(10, 10)
        self.assertEqual(clicks(self.fake), [])

    def test_keys_and_typing_are_judged(self):
        self.fake.info = {"id": 11, "title": "PowerShell", "app": "WindowsTerminal.exe", "pid": 5}
        self.da.type("Get-ChildItem")                 # 줄바꿈 없는 입력은 그대로
        self.assertEqual(self.asked, [])
        self.answer = False
        with self.assertRaises(DesktopError):
            self.da.key("enter")
        self.assertFalse(any(c[0] == "press" for c in self.fake.calls))
        self.fake.focused = {"role": "password", "name": "", "password": True}
        with self.assertRaises(DesktopError):
            self.da.type("secret")
        self.assertIn("숨김", self.asked[-1][1])        # 비밀번호 칸에 넣을 글은 확인 창에도 보이지 않는다

    def test_foreground_change_is_stale(self):
        self.fake.fg = 99
        with self.assertRaises(StaleScreen):
            self.da.click(640, 360)
        self.assertEqual(clicks(self.fake), [])

    def test_changed_pixels_are_stale_once(self):
        iw, ih = self.da.image_size
        self.fake.patch_at = (640, 360, 10)
        with self.assertRaises(StaleScreen):
            self.da.click(640, 360)
        self.da.click(640, 360)   # 같은 곳을 다시 누르면(계속 움직이는 곳) 그대로 한다
        self.assertEqual(len(clicks(self.fake)), 1)
        self.fake.patch_at = (100, 100, 10)
        self.da.capture()
        self.fake.patch_at = None
        self.da.click(640, 360)    # 먼 곳이 바뀐 것은 상관없다
        self.assertEqual(len(clicks(self.fake)), 2)

    def test_blocked_input_is_reported_before_acting(self):
        self.fake.blocked = "보안 화면(UAC)이 떠 있습니다."
        with self.assertRaises(DesktopError) as cm:
            self.da.click(640, 360)
        self.assertIn("UAC", str(cm.exception))
        self.assertEqual(clicks(self.fake), [])

    def test_user_input_pauses_and_forces_fresh_look(self):
        self.da.start(hide_app=False)
        self.fake.on_user("mouse")
        with self.assertRaises(StaleScreen):
            self.da.click(640, 360)
        self.da.capture()
        self.da.click(640, 360)
        self.assertEqual(len(clicks(self.fake)), 1)

    def test_user_input_during_confirm_is_not_intervention(self):
        self.da.start(hide_app=False)
        self.fake.target = {"role": "button", "name": "보내기", "password": False}

        def confirm(title, detail):
            self.fake.on_user("click")   # 확인 창을 누르는 것
            return True

        self.da.confirm = confirm
        self.da.click(640, 360)
        self.assertEqual(len(clicks(self.fake)), 1)
        self.assertFalse(self.da.user_touched)

    def test_escape_twice_stops(self):
        self.da.start(hide_app=False)
        self.fake.on_user("esc")
        self.assertEqual(self.da.stopped, "")
        self.fake.on_user("esc")
        self.assertIn("Esc", self.da.stopped)

    def test_elements_are_numbered_and_clickable(self):
        self.fake.els = [{"role": "button", "name": "저장", "rect": (200, 200, 300, 240), "enabled": True, "password": False},
                         {"role": "password", "name": "", "rect": (200, 300, 600, 340), "enabled": True, "password": True},
                         {"role": "button", "name": "밖", "rect": (5000, 0, 5100, 40), "enabled": True, "password": False}]
        _png, note = self.da.capture()
        self.assertIn('#1 button "저장" (125, 110)', note)   # 화면 (250, 220) → 이미지 1/2
        self.assertIn("#2 password 비밀번호 칸", note)
        self.assertNotIn("밖", note)                        # 보는 모니터 밖의 요소는 뺀다
        out = self.da.click(element=1, target="저장 버튼")
        self.assertEqual(clicks(self.fake)[-1][1:3], (250, 220))
        self.assertIn("저장", out)
        with self.assertRaises(DesktopError):
            self.da.click(element=7)

    def test_element_click_judges_element_name(self):
        self.fake.els = [{"role": "button", "name": "영구 삭제", "rect": (200, 200, 300, 240), "enabled": True, "password": False}]
        self.fake.target = None
        self.da.capture()
        self.answer = False
        with self.assertRaises(DesktopError):
            self.da.click(element=1)
        self.assertIn("영구 삭제", self.asked[0][1])

    def test_monitors(self):
        self.assertEqual(self.da.monitor, 0)          # 앞 창이 주 모니터에 있다
        _png, note = self.da.capture(monitor=2)
        self.assertIn("2개 중 2번", note)
        self.assertEqual(self.fake.calls[-1][3], (2560, 0, 4480, 1080))
        self.da.click(0 + 10, 10)
        self.assertEqual(clicks(self.fake)[-1][1:3], (2560 + 15, 15))   # 1920→1280: 1.5배, 원점 더하기
        with self.assertRaises(DesktopError):
            self.da.capture(monitor=3)
        self.da.capture(monitor=1)
        out = self.da.focus("21")
        self.assertIn("2번 모니터", out)
        self.assertEqual(self.da.monitor, 1)

    def test_no_change_is_reported(self):
        out = self.da.click(640, 360)
        self.assertIn("바뀐 곳이 보이지 않습니다", out)


class AgentLoopTest(unittest.TestCase):
    def test_stale_error_attaches_fresh_screen(self):
        import agent as agent_mod
        fake = RichFake()
        da = DesktopAgent(fake, confirm=lambda t, d: True)
        a = agent_mod.Agent.__new__(agent_mod.Agent)
        a.desktop, a._screen, a._did_work = da, [], False
        a.on_tool = lambda *x: None
        a._tool_desktop_screenshot()
        fake.fg = 77
        with self.assertRaises(agent_mod.ToolError) as cm:
            a._tool_desktop_click(x=10, y=10, target="버튼")
        self.assertIn("새 화면을 이미지로 붙였습니다", str(cm.exception))
        self.assertEqual(len(a._screen), 1)
        self.assertEqual(clicks(fake), [])
        # 새 화면 뒤에는 된다
        with patch.object(desktop_agent, "STILL_MAX", 0.05):
            a._tool_desktop_click(x=10, y=10)
        self.assertEqual(len(clicks(fake)), 1)

    def test_docs_mention_elements_and_confirmation(self):
        import agent as agent_mod
        self.assertIn('"element"', agent_mod.DESKTOP_ACTION_DOC)
        self.assertIn("sensitive", agent_mod.DESKTOP_RULE)
        self.assertNotIn("사용자 승인 없이 바로 실행됩니다", agent_mod.DESKTOP_RULE)


class HelpersTest(unittest.TestCase):
    def test_diff_fraction(self):
        a = solid(10, 10, 0)
        b = bytearray(a)
        for x in range(5):
            b[x * 4:x * 4 + 3] = b"\xff\xff\xff"
        self.assertEqual(desktop_win.diff_fraction(a, a, 10, 10), 0.0)
        self.assertAlmostEqual(desktop_win.diff_fraction(a, bytes(b), 10, 10), 0.05)
        self.assertEqual(desktop_win.diff_fraction(a, bytes(b), 10, 10, box=(0, 5, 10, 10)), 0.0)
        self.assertEqual(desktop_win.diff_fraction(a, b"", 10, 10), 1.0)

    def test_uia_off_windows(self):
        if sys.platform == "win32":
            self.skipTest("Windows에서는 실제 UI Automation을 쓴다")
        self.assertEqual(desktop_uia_win.elements(123), [])
        self.assertIsNone(desktop_uia_win.element_at(1, 1))
        self.assertIsNone(desktop_uia_win.focused())
        self.assertTrue(desktop_uia_win.selfcheck().startswith("OK"))

    def test_old_backends_still_work(self):
        from tests.test_desktop_agent import FakeDesktop
        fake = FakeDesktop()
        da = DesktopAgent(fake)
        da._settle = lambda *a, **k: None
        da.start(hide_app=False)
        da.capture()
        da.click(640, 360)
        self.assertIn(("click", 1280, 720, "left", 1), fake.calls)


class GroundingTest(unittest.TestCase):
    """2.9.13 2단계: 모델별 좌표 형식·28 배수 이미지·확대 화면·여러 좌표 표기."""

    def test_coord_profiles(self):
        cp = desktop_agent.coord_profile
        self.assertEqual(cp("qwen3-vl:8b"), {"coords": "norm1000", "multiple": 0})
        self.assertEqual(cp("qwen3.5:9b")["coords"], "norm1000")
        self.assertEqual(cp("qwen2.5vl:7b"), {"coords": "pixel", "multiple": 28})
        self.assertEqual(cp("hf.co/bytedance/UI-TARS-1.5-7B")["multiple"], 28)
        self.assertEqual(cp("gemma4:e4b"), {"coords": "pixel", "multiple": 0})
        self.assertEqual(cp(""), {"coords": "pixel", "multiple": 0})

    def test_fit_multiple_and_upscale(self):
        self.assertEqual(desktop_agent.fit(2560, 1440, 1024, 28), (1008, 560))
        w, h = desktop_agent.fit(1920, 1080, 1024, 28)
        self.assertEqual((w % 28, h % 28), (0, 0))
        self.assertLessEqual(max(w, h), 1024)
        self.assertEqual(desktop_agent.fit(200, 100, 1280, upscale=4.0), (800, 400))
        self.assertEqual(desktop_agent.fit(640, 360, 1280, upscale=4.0), (1280, 720))

    def test_multiple_is_used_for_capture(self):
        fake = RichFake()
        da = DesktopAgent(fake, edge=1024, multiple=28)
        da.capture()
        self.assertEqual(da.image_size, (1008, 560))
        da.click(504, 280)   # 이미지 가운데 → 화면 가운데
        self.assertEqual(clicks(fake)[-1][1:3], (1280, 720))

    def test_zoom_maps_back_to_screen(self):
        fake = RichFake()
        da = DesktopAgent(fake)
        da.capture()                       # 2560x1440 → 1280x720
        png, note = da.zoom(640, 360)      # 화면 가운데 둘레 640x360 영역 → 1280x720(2배)
        self.assertIn("확대 화면", note)
        self.assertTrue(da.zoomed)
        self.assertEqual(fake.calls[-1][3], (960, 540, 1600, 900))
        self.assertEqual(da.image_size, (1280, 720))
        with patch.object(desktop_agent, "STILL_MAX", 0.05):
            da.click(640, 360)             # 확대 이미지 가운데 = 화면 (1280, 720)
            self.assertEqual(clicks(fake)[-1][1:3], (1280, 720))
            da.click(0, 0)                 # 확대 이미지 왼쪽 위 = 영역 왼쪽 위
            self.assertEqual(clicks(fake)[-1][1:3], (960, 540))
        da.capture()
        self.assertFalse(da.zoomed)

    def test_zoom_stays_inside_monitor_and_is_limited(self):
        fake = RichFake()
        da = DesktopAgent(fake)
        da.capture()
        da.zoom(0, 0, size=200)            # 왼쪽 위 모서리 — 모니터 밖으로 나가지 않는다
        self.assertEqual(fake.calls[-1][3][:2], (0, 0))
        da.zoom(10, 10)
        da.zoom(10, 10)
        with self.assertRaises(DesktopError):
            da.zoom(10, 10)

    def test_agent_accepts_point_box_and_box_2d(self):
        import agent as agent_mod
        fake = RichFake()
        da = DesktopAgent(fake)
        a = agent_mod.Agent.__new__(agent_mod.Agent)
        a.desktop, a._screen, a._did_work = da, [], False
        a.on_tool = lambda *x: None
        a._tool_desktop_screenshot()
        with patch.object(desktop_agent, "STILL_MAX", 0.05):
            a._tool_desktop_click(point=[640, 360])
            self.assertEqual(clicks(fake)[-1][1:3], (1280, 720))
            a._tool_desktop_screenshot()
            a._tool_desktop_click(box=[100, 100, 200, 140])
            self.assertEqual(clicks(fake)[-1][1:3], (300, 240))
            a._tool_desktop_screenshot()
            a._tool_desktop_click(box_2d=[500, 500, 500, 500])   # y 먼저, 0~1000 → 이미지 가운데
            self.assertEqual(clicks(fake)[-1][1:3], (1280, 720))
            a._tool_desktop_screenshot()
            a._tool_desktop_click(coordinate="(10, 20)")
            self.assertEqual(clicks(fake)[-1][1:3], (20, 40))
        obs = a._tool_desktop_zoom(x=640, y=360)
        self.assertIn("확대 화면", obs)
        self.assertEqual(len(a._screen), 1)
        with self.assertRaises(agent_mod.ToolError):
            a._tool_desktop_click(point=[1, 2, 3])
        self.assertIn("desktop_zoom", agent_mod.DESKTOP_ACTION_DOC)


if __name__ == "__main__":
    unittest.main()
