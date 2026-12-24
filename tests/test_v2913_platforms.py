# SPDX-FileCopyrightText: 2026 Beomjoon Kim
# SPDX-License-Identifier: AGPL-3.0-only
"""2.9.13 3·4단계: macOS·Linux(X11) 컴퓨터 조작 백엔드 시험.
macOS 부분은 이 OS가 아니면 순수 함수만 본다. X11은 Xvfb가 있으면 가상 화면에서 실제로 찍고 누른다."""
import os
import shutil
import subprocess
import sys
import time
import unittest
from unittest.mock import patch

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import desktop_agent  # noqa: E402
import desktop_backend  # noqa: E402
import desktop_mac  # noqa: E402
import desktop_safety  # noqa: E402
import desktop_x11  # noqa: E402


class BackendChoiceTest(unittest.TestCase):
    def test_linux_sessions(self):
        with patch.dict(os.environ, {"XDG_SESSION_TYPE": "wayland", "WAYLAND_DISPLAY": "wayland-0", "DISPLAY": ":0"}):
            self.assertEqual(desktop_backend.linux_session(), "wayland")
        with patch.dict(os.environ, {"XDG_SESSION_TYPE": "x11", "DISPLAY": ":0"}, clear=True):
            self.assertEqual(desktop_backend.linux_session(), "x11")
        with patch.dict(os.environ, {}, clear=True):
            self.assertEqual(desktop_backend.linux_session(), "")

    def test_wayland_and_headless_are_refused_with_reason(self):
        with patch.object(desktop_backend, "platform_name", return_value="Linux"):
            with patch.dict(os.environ, {"XDG_SESSION_TYPE": "wayland", "WAYLAND_DISPLAY": "w"}, clear=True):
                ok, why = desktop_backend.availability()
                self.assertFalse(ok)
                self.assertIn("Wayland", why)
                self.assertIn("Linux wayland", desktop_backend.selfcheck())
            with patch.dict(os.environ, {}, clear=True):
                self.assertFalse(desktop_backend.availability()[0])
                with self.assertRaises(RuntimeError):
                    desktop_backend.make()

    def test_hints_per_platform(self):
        class B:
            name = "macOS"
        self.assertIn("cmd", desktop_backend.hint(B()))
        B.name = "Linux"
        self.assertIn("X11", desktop_backend.hint(B()))
        B.name = "Windows"
        self.assertIn("win", desktop_backend.hint(B()))

    def test_agent_rule_uses_platform_hint(self):
        import agent as agent_mod
        self.assertIn("{platform}", agent_mod.DESKTOP_RULE)

        class Mac:
            name = "macOS"
        da = desktop_agent.DesktopAgent(Mac())
        self.assertIn("Spotlight", da.platform_hint)


class MacPureTest(unittest.TestCase):
    def test_keys(self):
        self.assertEqual(desktop_mac.parse_keys("cmd+shift+s"), [55, 56, 1])
        self.assertEqual(desktop_mac.parse_keys("cmd+space"), [55, 49])
        self.assertEqual(desktop_mac.parse_keys("win+q"), [55, 12])   # win은 cmd로
        with self.assertRaises(ValueError):
            desktop_mac.parse_keys("cmd+nokey")

    def test_utf16_chunks_keep_surrogates(self):
        text = "가" * 25 + "😀" * 3
        chunks = list(desktop_mac.utf16_chunks(text))
        self.assertEqual("".join(chunks), text)
        for c in chunks:
            self.assertLessEqual(len(c.encode("utf-16-le")) // 2, 20)

    def test_off_mac(self):
        if sys.platform == "darwin":
            self.skipTest("macOS에서는 실제로 불러온다")
        self.assertFalse(desktop_mac.SUPPORTED)
        self.assertTrue(desktop_mac.selfcheck().startswith("OK"))

    def test_mac_safety_maps_cmd(self):
        a = desktop_safety.assess
        self.assertEqual(a("key", keys="cmd+q", mac=True).category, "close")
        self.assertEqual(a("key", keys="cmd+enter", mac=True).category, "send")
        self.assertEqual(a("key", keys="cmd+delete", app="Finder", mac=True).category, "delete")
        self.assertEqual(a("key", keys="enter", app="Terminal", mac=True).category, "run")
        self.assertEqual(a("key", keys="enter", app="KakaoTalk", mac=True).category, "send")
        self.assertIsNone(a("key", keys="cmd+s", app="TextEdit", mac=True))
        self.assertIsNone(a("key", keys="cmd+q"))   # Windows에서 win+q는 검색 창

    def test_linux_app_names(self):
        self.assertEqual(desktop_safety.app_kind("gnome-terminal-server"), "terminal")
        self.assertEqual(desktop_safety.app_kind("/usr/bin/konsole"), "terminal")
        self.assertEqual(desktop_safety.app_kind("thunderbird"), "message")


class X11PureTest(unittest.TestCase):
    def test_keys_and_keysyms(self):
        self.assertEqual(desktop_x11.parse_keys("ctrl+alt+t"), ["Control_L", "Alt_L", "t"])
        self.assertEqual(desktop_x11.parse_keys("super"), ["Super_L"])
        with self.assertRaises(ValueError):
            desktop_x11.parse_keys("ctrl+")
        self.assertEqual(desktop_x11.char_keysym("a"), 0x61)
        self.assertEqual(desktop_x11.char_keysym("é"), 0xE9)
        self.assertEqual(desktop_x11.char_keysym("가"), 0x0100AC00)


@unittest.skipUnless(sys.platform.startswith("linux") and shutil.which("Xvfb") and desktop_x11.SUPPORTED,
                     "Xvfb가 있어야 한다")
class X11LiveTest(unittest.TestCase):
    """가상 X 화면(Xvfb)에서 실제로 찍고, 옮기고, 누르고, 사람의 입력을 알아보는지."""

    @classmethod
    def setUpClass(cls):
        cls.display = ":%d" % (90 + os.getpid() % 50)
        cls.proc = subprocess.Popen(["Xvfb", cls.display, "-screen", "0", "1600x900x24", "-nolisten", "tcp"],
                                    stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        cls.env = patch.dict(os.environ, {"DISPLAY": cls.display, "XDG_SESSION_TYPE": "x11"})
        cls.env.start()
        for _ in range(50):
            try:
                desktop_x11._Conn().close()
                break
            except OSError:
                time.sleep(0.1)

    @classmethod
    def tearDownClass(cls):
        cls.env.stop()
        cls.proc.terminate()
        cls.proc.wait(5)

    def test_backend_basics(self):
        self.assertEqual(desktop_backend.availability(), (True, ""))
        self.assertTrue(desktop_backend.selfcheck().startswith("OK X11 1600x900"))
        d = desktop_backend.make()
        self.assertEqual(d.name, "Linux")
        self.assertEqual(d.screen_size(), (1600, 900))
        self.assertEqual(d.monitors()[0]["right"], 1600)
        self.assertEqual(len(d.capture_raw(160, 90)), 160 * 90 * 4)
        self.assertEqual(len(d.capture_raw(100, 50, (100, 100, 300, 200))), 100 * 50 * 4)
        d.click(400, 300)
        self.assertEqual(d.cursor()[:2], (400, 300))
        d.press(d.parse_keys("ctrl+shift+s"))
        d.type_text("안녕 Hi\n")
        d.scroll(10, 10, dy=2, dx=-1)

    def test_user_motion_is_noticed_but_ours_is_not(self):
        d = desktop_backend.make()
        seen, stops = [], []
        d.start_watch(stops.append, seen.append)
        try:
            time.sleep(0.2)
            d.move(700, 500)
            time.sleep(0.3)
            self.assertEqual(seen, [])
            c = desktop_x11._Conn()
            desktop_x11._xtst.XTestFakeMotionEvent(c.dpy, -1, 900, 650, 0)   # 다른 프로그램(사람 대신)
            desktop_x11._x11.XFlush(c.dpy)
            c.close()
            time.sleep(0.4)
            self.assertIn("mouse", seen)
        finally:
            d.stop_watch()

    def test_agent_end_to_end(self):
        d = desktop_backend.make()
        da = desktop_agent.DesktopAgent(d, confirm=lambda t, x: True)
        with patch.object(desktop_agent, "STILL_MAX", 0.2):
            _png, note = da.capture()
            self.assertIn("1280x720", note)
            out = da.click(640, 360)
            self.assertIn("눌렀습니다", out)
            self.assertEqual(d.cursor()[:2], (800, 450))
            da.capture()
            da.key("ctrl+a")


if __name__ == "__main__":
    unittest.main()
