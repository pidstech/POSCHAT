# SPDX-FileCopyrightText: 2026 Beomjoon Kim
# SPDX-License-Identifier: AGPL-3.0-only
"""2.5 컴퓨터 조작(desktop_agent·desktop_win·agent의 desktop_* 단계) 시험. 실제 화면 대신 가짜 백엔드를 쓴다."""
import json
import os
import struct
import sys
import threading
import unittest
import zlib
from unittest.mock import patch

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import agent as agent_mod  # noqa: E402
import desktop_agent  # noqa: E402
import desktop_win  # noqa: E402
from desktop_agent import DesktopAgent, DesktopError  # noqa: E402


class FakeDesktop:
    """실제 화면 2560x1440(모델 이미지는 1280x720으로 줄어든다)."""

    def __init__(self, size=(2560, 1440)):
        self.size = size
        self.calls = []
        self.on_stop = None
        self.hidden = False
        self.wins = [{"id": 11, "title": "메모장 - 제목 없음", "app": "notepad.exe", "pid": 5, "minimized": False, "active": True},
                     {"id": 12, "title": "보고서.docx - Word", "app": "WINWORD.EXE", "pid": 6, "minimized": True, "active": False},
                     {"id": 13, "title": "보고서 초안 - 메모장", "app": "notepad.exe", "pid": 7, "minimized": False, "active": False}]

    def screen_size(self):
        return self.size

    def capture(self, w, h):
        self.calls.append(("capture", w, h))
        return desktop_win.png_rgb(w, h, bytes(w * h * 3))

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
        return list(self.wins)

    def focus(self, hwnd):
        self.calls.append(("focus", hwnd))
        return True

    def start_watch(self, on_stop):
        self.on_stop = on_stop

    def stop_watch(self):
        self.calls.append(("stop_watch",))

    def hide_own(self):
        self.hidden = True

    def restore_own(self):
        self.hidden = False


def quick(da):
    da._settle = lambda *a, **k: None   # 시험에서는 화면이 바뀔 시간을 기다리지 않는다
    return da


class DesktopAgentTests(unittest.TestCase):
    def setUp(self):
        self.fake = FakeDesktop()
        self.da = quick(DesktopAgent(self.fake))

    def test_fit_keeps_ratio_and_never_enlarges(self):
        self.assertEqual(desktop_agent.fit(2560, 1440), (1280, 720))
        self.assertEqual(desktop_agent.fit(1920, 1080), (1280, 720))
        self.assertEqual(desktop_agent.fit(1024, 768), (1024, 768))
        self.assertEqual(desktop_agent.fit(1080, 1920), (720, 1280))

    def test_must_look_before_acting(self):
        with self.assertRaises(DesktopError):
            self.da.click(10, 10)

    def test_click_scales_image_coordinates_to_screen(self):
        png, note = self.da.capture()
        self.assertTrue(png.startswith(b"\x89PNG"))
        self.assertIn("1280x720", note)
        self.da.click(640, 360)
        self.da.click(100, 50, button="right", double=True)
        self.assertIn(("click", 1280, 720, "left", 1), self.fake.calls)
        self.assertIn(("click", 200, 100, "right", 2), self.fake.calls)

    def test_out_of_image_and_bad_values_are_refused(self):
        self.da.capture()
        for x, y in ((1280, 10), (-1, 10), (10, 720), ("가", 3)):
            with self.assertRaises(DesktopError):
                self.da.click(x, y)
        with self.assertRaises(DesktopError):
            self.da.click(10, 10, button="side")
        self.assertFalse([c for c in self.fake.calls if c[0] == "click"])

    def test_corner_is_reserved_for_emergency_stop(self):
        self.da.capture()
        self.da.click(0, 0)
        self.assertIn(("click", desktop_agent.CORNER, desktop_agent.CORNER, "left", 1), self.fake.calls)

    def test_emergency_stop_blocks_further_actions(self):
        self.da.start()
        self.assertTrue(self.fake.hidden)
        self.da.capture()
        self.fake.on_stop("사용자가 Ctrl+Alt+Esc로 멈췄습니다.")
        with self.assertRaises(DesktopError) as cm:
            self.da.click(10, 10)
        self.assertIn("Ctrl+Alt+Esc", str(cm.exception))
        with self.assertRaises(DesktopError):
            self.da.capture()
        self.da.finish()
        self.assertFalse(self.fake.hidden)
        self.assertIn(("stop_watch",), self.fake.calls)

    def test_stop_interrupts_long_typing(self):
        self.da.capture()
        original = self.fake.type_text

        def typing(text):
            original(text)
            self.da.emergency_stop("멈춤")

        self.fake.type_text = typing
        with self.assertRaises(DesktopError):
            self.da.type("가" * 500)
        self.assertEqual(len([c for c in self.fake.calls if c[0] == "type"]), 1)  # 50자 한 묶음 뒤에 멈춘다

    def test_cancel_and_pause(self):
        cancelled = [False]
        paused = threading.Event()
        da = quick(DesktopAgent(self.fake, cancelled=lambda: cancelled[0], paused=paused))
        da.capture()
        paused.set()
        threading.Timer(0.3, paused.clear).start()
        da.click(1, 1)   # 풀릴 때까지 기다렸다가 한다
        cancelled[0] = True
        with self.assertRaises(DesktopError):
            da.click(1, 1)

    def test_repeat_guard_and_limits(self):
        self.da.capture()
        self.da.click(5, 5)
        self.da.click(5, 5)
        with self.assertRaises(DesktopError):
            self.da.click(5, 5)
        self.da.actions = desktop_agent.MAX_ACTIONS
        with self.assertRaises(DesktopError):
            self.da.key("enter")

    def test_type_limits_and_keys(self):
        self.da.capture()
        with self.assertRaises(DesktopError):
            self.da.type("")
        with self.assertRaises(DesktopError):
            self.da.type("a" * (desktop_agent.MAX_TYPE + 1))
        self.da.type("안녕하세요\n두 번째 줄")
        self.assertEqual("".join(c[1] for c in self.fake.calls if c[0] == "type"), "안녕하세요\n두 번째 줄")
        self.da.key("Ctrl+Shift+S")
        self.assertIn(("press", [(0x11, False), (0x10, False), (ord("S"), False)]), self.fake.calls)
        with self.assertRaises(DesktopError):
            self.da.key("ctrl+banana")

    def test_drag_releases_button_and_scroll_directions(self):
        self.da.capture()
        self.da.drag(10, 10, 110, 60)
        buttons = [c for c in self.fake.calls if c[0] == "button"]
        self.assertEqual(buttons, [("button", "left", True), ("button", "left", False)])
        self.assertEqual([c for c in self.fake.calls if c[0] == "move"][-1], ("move", 220, 120))
        self.da.scroll(640, 360, "up", 99)
        self.da.scroll(640, 360, "right", 2)
        self.assertIn(("scroll", 1280, 720, -15, 0), self.fake.calls)
        self.assertIn(("scroll", 1280, 720, 0, 2), self.fake.calls)

    def test_windows_and_focus(self):
        text = self.da.windows()
        self.assertIn("11: 메모장 - 제목 없음 (notepad.exe) [지금 창]", text)
        self.assertIn("[최소화]", text)
        self.assertIn("Word", self.da.focus("word"))
        self.assertIn(("focus", 12), self.fake.calls)
        with self.assertRaises(DesktopError):
            self.da.focus("메모장")          # 둘이라 id로 고르게 한다
        self.da.focus("13")
        self.assertIn(("focus", 13), self.fake.calls)
        with self.assertRaises(DesktopError):
            self.da.focus("없는 창")


class DesktopWinHelpersTests(unittest.TestCase):
    def test_png_is_valid(self):
        w, h = 3, 2
        rgb = bytes(range(w * h * 3))
        png = desktop_win.png_rgb(w, h, rgb)
        self.assertEqual(png[:8], b"\x89PNG\r\n\x1a\n")
        width, height = struct.unpack(">II", png[16:24])
        self.assertEqual((width, height), (3, 2))
        idat = png.index(b"IDAT")
        size = struct.unpack(">I", png[idat - 4:idat])[0]
        raw = zlib.decompress(png[idat + 4:idat + 4 + size])
        self.assertEqual(raw, b"\x00" + rgb[:9] + b"\x00" + rgb[9:])

    def test_bgra_to_rgb(self):
        self.assertEqual(bytes(desktop_win.bgra_to_rgb(b"\x01\x02\x03\xff\x04\x05\x06\xff")), b"\x03\x02\x01\x06\x05\x04")

    def test_parse_keys(self):
        self.assertEqual(desktop_win.parse_keys("win+r"), [(0x5B, True), (ord("R"), False)])
        self.assertEqual(desktop_win.parse_keys("F5"), [(0x74, False)])
        for bad in ("", "ctrl+", "ctrl+a+b+c+d+e", "hyper"):
            with self.assertRaises(ValueError):
                desktop_win.parse_keys(bad)

    def test_selfcheck_off_windows(self):
        if not desktop_win.SUPPORTED:
            self.assertIn("Windows 아님", desktop_win.selfcheck())


class AgentDesktopStepsTests(unittest.TestCase):
    def _agent(self, replies, desktop):
        tools, prompts = [], []

        def fake_ask(key, prompt, **kw):
            prompts.append((prompt, list(kw.get("images") or [])))
            return replies.pop(0)

        agent = agent_mod.Agent("key", None, False, 10, 5, on_status=lambda *a: None,
                                on_tool=lambda s, d: tools.append(s), confirm=lambda *a: True,
                                cancelled=lambda: False, desktop=desktop)
        return agent, tools, prompts, fake_ask

    def test_loop_sees_screen_each_step_and_acts(self):
        fake = FakeDesktop()
        da = quick(DesktopAgent(fake))
        replies = [json.dumps({"action": "desktop_click", "x": 640, "y": 360}),
                   json.dumps({"action": "desktop_type", "text": "hello"}),
                   json.dumps({"action": "done", "answer": "메모장에 hello를 썼습니다."})]
        agent, tools, prompts, fake_ask = self._agent(replies, da)
        with patch.object(agent_mod, "ask", fake_ask), patch.object(agent_mod.storage, "search_threads", lambda *a, **k: []):
            answer = agent.run([], "메모장에 hello 써 줘")
        self.assertEqual(answer, "메모장에 hello를 썼습니다.")
        self.assertIn(("click", 1280, 720, "left", 1), fake.calls)
        self.assertIn(("type", "hello"), fake.calls)
        # 단계마다 최신 화면 하나가 이미지로 붙는다(첫 단계 포함)
        self.assertEqual(len(prompts), 3)
        for prompt, images in prompts:
            self.assertEqual(len(images), 1)
            self.assertEqual(images[0][0], "image/png")
            self.assertIn("desktop_click", prompt)
            self.assertIn("작업 폴더]\n(없음", prompt)
        self.assertEqual(len([c for c in fake.calls if c[0] == "capture"]), 3)

    def test_without_desktop_no_desktop_docs_and_tool_refuses(self):
        agent, tools, prompts, fake_ask = self._agent(["안녕하세요"], None)
        with patch.object(agent_mod, "ask", fake_ask), patch.object(agent_mod.storage, "search_threads", lambda *a, **k: []):
            self.assertEqual(agent.run([], "안녕"), "안녕하세요")
        self.assertNotIn("desktop_click", prompts[0][0])
        self.assertTrue(agent._execute({"action": "desktop_click", "x": 1, "y": 1}).startswith("오류:"))

    def test_stop_reaches_model_as_error(self):
        fake = FakeDesktop()
        da = quick(DesktopAgent(fake))
        replies = [json.dumps({"action": "desktop_key", "keys": "win"}),
                   json.dumps({"action": "done", "answer": "멈췄습니다."})]
        agent, tools, prompts, fake_ask = self._agent(replies, da)

        def ask_then_stop(key, prompt, **kw):
            reply = fake_ask(key, prompt, **kw)
            if len(prompts) == 1:
                da.emergency_stop("사용자가 Ctrl+Alt+Esc로 멈췄습니다.")
            return reply

        with patch.object(agent_mod, "ask", ask_then_stop), patch.object(agent_mod.storage, "search_threads", lambda *a, **k: []):
            self.assertEqual(agent.run([], "시작 메뉴 열어"), "멈췄습니다.")
        self.assertFalse([c for c in fake.calls if c[0] == "press"])
        self.assertIn("Ctrl+Alt+Esc", prompts[1][0])


if __name__ == "__main__":
    unittest.main()
