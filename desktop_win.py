# SPDX-FileCopyrightText: 2026 Beomjoon Kim
# SPDX-License-Identifier: AGPL-3.0-only
"""2.5 데스크톱 조작의 Windows 부분: 화면 캡처·마우스·키보드·창 목록·비상 정지 감시.

ctypes만 쓴다(새 의존성 없음). 주 모니터만 다룬다(2.5).
- DPI: 호출하는 스레드만 '모니터별 DPI 인식 v2'로 바꿔 실제 픽셀 좌표로 캡처·입력한다
  (앱 창의 DPI 동작은 건드리지 않는다). Windows 10 1607 이전이면 바꾸지 않고 그대로 쓴다.
- 캡처: GDI StretchBlt(HALFTONE)로 줄여 찍고 PNG로 만든다. 줄이는 비율은 desktop_agent가 정한다.
- 입력: SendInput. 글은 KEYEVENTF_UNICODE(자판 배치·한영 상태와 무관), 단축키는 가상 키 코드.
- 관리자 권한으로 실행 중인 창에는 Windows(UIPI)가 입력을 막는다. SendInput은 오류 없이 넘어가므로 화면으로 확인한다.
"""
import ctypes
import os
import struct
import sys
import threading
import time
import zlib

if sys.platform == "win32":
    from ctypes import wintypes

    user32 = ctypes.WinDLL("user32", use_last_error=True)
    gdi32 = ctypes.WinDLL("gdi32", use_last_error=True)
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    try:
        dwmapi = ctypes.WinDLL("dwmapi")
    except OSError:
        dwmapi = None
    SUPPORTED = True
else:  # 다른 OS에서도 모듈은 불러올 수 있어야 한다(시험·selftest)
    SUPPORTED = False

INPUT_MOUSE, INPUT_KEYBOARD = 0, 1
MOUSEEVENTF_MOVE, MOUSEEVENTF_ABSOLUTE = 0x0001, 0x8000
MOUSEEVENTF_LEFTDOWN, MOUSEEVENTF_LEFTUP = 0x0002, 0x0004
MOUSEEVENTF_RIGHTDOWN, MOUSEEVENTF_RIGHTUP = 0x0008, 0x0010
MOUSEEVENTF_MIDDLEDOWN, MOUSEEVENTF_MIDDLEUP = 0x0020, 0x0040
MOUSEEVENTF_WHEEL, MOUSEEVENTF_HWHEEL = 0x0800, 0x1000
KEYEVENTF_EXTENDEDKEY, KEYEVENTF_KEYUP, KEYEVENTF_UNICODE = 0x0001, 0x0002, 0x0004
WHEEL_DELTA = 120
WM_MOUSEMOVE = 0x0200
SRCCOPY, CAPTUREBLT, HALFTONE = 0x00CC0020, 0x40000000, 4
DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE_V2 = -4
SM_CXSCREEN, SM_CYSCREEN = 0, 1
SW_RESTORE, SW_MINIMIZE = 9, 6
PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
DWMWA_CLOAKED = 14
VK_CONTROL, VK_MENU, VK_SHIFT, VK_ESCAPE = 0x11, 0x12, 0x10, 0x1B

BUTTONS = {
    "left": (MOUSEEVENTF_LEFTDOWN, MOUSEEVENTF_LEFTUP),
    "right": (MOUSEEVENTF_RIGHTDOWN, MOUSEEVENTF_RIGHTUP),
    "middle": (MOUSEEVENTF_MIDDLEDOWN, MOUSEEVENTF_MIDDLEUP),
}

# 단축키 이름 → 가상 키 코드. 두 번째 값이 True면 확장 키(화살표·Home 등 — 숫자 패드와 구분)
KEYS = {
    "ctrl": (0x11, False), "control": (0x11, False), "alt": (0x12, False), "shift": (0x10, False),
    "win": (0x5B, True), "windows": (0x5B, True), "cmd": (0x5B, True),
    "enter": (0x0D, False), "return": (0x0D, False), "esc": (0x1B, False), "escape": (0x1B, False),
    "tab": (0x09, False), "backspace": (0x08, False), "space": (0x20, False),
    "delete": (0x2E, True), "del": (0x2E, True), "insert": (0x2D, True),
    "home": (0x24, True), "end": (0x23, True), "pageup": (0x21, True), "pagedown": (0x22, True),
    "up": (0x26, True), "down": (0x28, True), "left": (0x25, True), "right": (0x27, True),
    "capslock": (0x14, False), "printscreen": (0x2C, True), "menu": (0x5D, True),
    "hangul": (0x15, False), "hanja": (0x19, False),
    "volumeup": (0xAF, True), "volumedown": (0xAE, True), "volumemute": (0xAD, True),
}
KEYS.update({f"f{i}": (0x6F + i, False) for i in range(1, 25)})
KEYS.update({chr(c).lower(): (c, False) for c in range(ord("A"), ord("Z") + 1)})
KEYS.update({str(d): (0x30 + d, False) for d in range(10)})
KEYS.update({"-": (0xBD, False), "=": (0xBB, False), "[": (0xDB, False), "]": (0xDD, False), ";": (0xBA, False),
             "'": (0xDE, False), ",": (0xBC, False), ".": (0xBE, False), "/": (0xBF, False), "\\": (0xDC, False),
             "`": (0xC0, False), "plus": (0xBB, False), "minus": (0xBD, False)})


def parse_keys(keys):
    """'ctrl+shift+s' → [(vk, 확장 키)]. 모르는 이름이 있으면 ValueError."""
    names = [k.strip().lower() for k in str(keys or "").replace(" ", "").split("+")]
    if not names or any(not n for n in names):
        raise ValueError("키 이름이 비어 있습니다. 예: ctrl+s, alt+tab, enter")
    if len(names) > 5:
        raise ValueError("한 번에 누르는 키는 5개까지입니다.")
    out = []
    for n in names:
        if n not in KEYS:
            raise ValueError(f"모르는 키 이름: {n}")
        out.append(KEYS[n])
    return out


def png_rgb(width, height, rgb):
    """RGB 바이트(위→아래 줄 순서)를 PNG로. 필터 없음, zlib 압축."""
    stride = width * 3
    raw = b"".join(b"\x00" + bytes(rgb[y * stride:(y + 1) * stride]) for y in range(height))

    def chunk(kind, data):
        return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data) & 0xFFFFFFFF)

    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress(raw, 6)) + chunk(b"IEND", b""))


def bgra_to_rgb(bgra):
    n = len(bgra) // 4
    rgb = bytearray(n * 3)
    rgb[0::3] = bgra[2::4]
    rgb[1::3] = bgra[1::4]
    rgb[2::3] = bgra[0::4]
    return rgb


if SUPPORTED:
    ULONG_PTR = ctypes.c_size_t

    class MOUSEINPUT(ctypes.Structure):
        _fields_ = [("dx", wintypes.LONG), ("dy", wintypes.LONG), ("mouseData", wintypes.DWORD),
                    ("dwFlags", wintypes.DWORD), ("time", wintypes.DWORD), ("dwExtraInfo", ULONG_PTR)]

    class KEYBDINPUT(ctypes.Structure):
        _fields_ = [("wVk", wintypes.WORD), ("wScan", wintypes.WORD), ("dwFlags", wintypes.DWORD),
                    ("time", wintypes.DWORD), ("dwExtraInfo", ULONG_PTR)]

    class HARDWAREINPUT(ctypes.Structure):
        _fields_ = [("uMsg", wintypes.DWORD), ("wParamL", wintypes.WORD), ("wParamH", wintypes.WORD)]

    class _INPUTUNION(ctypes.Union):
        _fields_ = [("mi", MOUSEINPUT), ("ki", KEYBDINPUT), ("hi", HARDWAREINPUT)]

    class INPUT(ctypes.Structure):
        _fields_ = [("type", wintypes.DWORD), ("u", _INPUTUNION)]

    class BITMAPINFOHEADER(ctypes.Structure):
        _fields_ = [("biSize", wintypes.DWORD), ("biWidth", wintypes.LONG), ("biHeight", wintypes.LONG),
                    ("biPlanes", wintypes.WORD), ("biBitCount", wintypes.WORD), ("biCompression", wintypes.DWORD),
                    ("biSizeImage", wintypes.DWORD), ("biXPelsPerMeter", wintypes.LONG),
                    ("biYPelsPerMeter", wintypes.LONG), ("biClrUsed", wintypes.DWORD), ("biClrImportant", wintypes.DWORD)]

    user32.SendInput.argtypes = (wintypes.UINT, ctypes.POINTER(INPUT), ctypes.c_int)
    user32.SetCursorPos.argtypes = (ctypes.c_int, ctypes.c_int)
    user32.WindowFromPoint.argtypes = (wintypes.POINT,)
    user32.WindowFromPoint.restype = wintypes.HWND
    user32.ScreenToClient.argtypes = (wintypes.HWND, ctypes.POINTER(wintypes.POINT))
    user32.PostMessageW.argtypes = (wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM)
    user32.SendInput.restype = wintypes.UINT
    user32.GetDC.restype = wintypes.HDC
    user32.GetDC.argtypes = (wintypes.HWND,)
    user32.ReleaseDC.argtypes = (wintypes.HWND, wintypes.HDC)
    gdi32.CreateCompatibleDC.restype = wintypes.HDC
    gdi32.CreateCompatibleDC.argtypes = (wintypes.HDC,)
    gdi32.CreateCompatibleBitmap.restype = wintypes.HBITMAP
    gdi32.CreateCompatibleBitmap.argtypes = (wintypes.HDC, ctypes.c_int, ctypes.c_int)
    gdi32.SelectObject.restype = wintypes.HGDIOBJ
    gdi32.SelectObject.argtypes = (wintypes.HDC, wintypes.HGDIOBJ)
    gdi32.DeleteObject.argtypes = (wintypes.HGDIOBJ,)
    gdi32.DeleteDC.argtypes = (wintypes.HDC,)
    gdi32.SetStretchBltMode.argtypes = (wintypes.HDC, ctypes.c_int)
    gdi32.SetBrushOrgEx.argtypes = (wintypes.HDC, ctypes.c_int, ctypes.c_int, ctypes.c_void_p)
    gdi32.StretchBlt.argtypes = (wintypes.HDC, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int,
                                 wintypes.HDC, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int, wintypes.DWORD)
    gdi32.GetDIBits.argtypes = (wintypes.HDC, wintypes.HBITMAP, wintypes.UINT, wintypes.UINT, ctypes.c_void_p,
                                ctypes.POINTER(BITMAPINFOHEADER), wintypes.UINT)
    WNDENUMPROC = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
    user32.EnumWindows.argtypes = (WNDENUMPROC, wintypes.LPARAM)
    user32.GetWindowTextLengthW.argtypes = (wintypes.HWND,)
    user32.GetWindowTextW.argtypes = (wintypes.HWND, wintypes.LPWSTR, ctypes.c_int)
    user32.IsWindowVisible.argtypes = (wintypes.HWND,)
    user32.IsIconic.argtypes = (wintypes.HWND,)
    user32.IsWindow.argtypes = (wintypes.HWND,)
    user32.GetWindowThreadProcessId.argtypes = (wintypes.HWND, ctypes.POINTER(wintypes.DWORD))
    user32.ShowWindow.argtypes = (wintypes.HWND, ctypes.c_int)
    user32.SetForegroundWindow.argtypes = (wintypes.HWND,)
    user32.GetForegroundWindow.restype = wintypes.HWND
    user32.GetAncestor.argtypes = (wintypes.HWND, wintypes.UINT)
    user32.GetAncestor.restype = wintypes.HWND
    user32.GetWindowRect.argtypes = (wintypes.HWND, ctypes.POINTER(wintypes.RECT))
    user32.GetAsyncKeyState.argtypes = (ctypes.c_int,)
    user32.GetAsyncKeyState.restype = ctypes.c_short
    kernel32.OpenProcess.restype = wintypes.HANDLE
    kernel32.OpenProcess.argtypes = (wintypes.DWORD, wintypes.BOOL, wintypes.DWORD)
    kernel32.QueryFullProcessImageNameW.argtypes = (wintypes.HANDLE, wintypes.DWORD, wintypes.LPWSTR,
                                                    ctypes.POINTER(wintypes.DWORD))
    kernel32.CloseHandle.argtypes = (wintypes.HANDLE,)
    try:
        user32.SetThreadDpiAwarenessContext.restype = ctypes.c_void_p
        user32.SetThreadDpiAwarenessContext.argtypes = (ctypes.c_void_p,)
        _SET_THREAD_DPI = user32.SetThreadDpiAwarenessContext
    except AttributeError:  # Windows 10 1607 이전
        _SET_THREAD_DPI = None


class _DpiAware:
    """with 블록 동안 이 스레드만 실제 픽셀 좌표(모니터별 DPI v2)로."""

    def __enter__(self):
        self.old = _SET_THREAD_DPI(ctypes.c_void_p(DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE_V2)) if _SET_THREAD_DPI else None
        return self

    def __exit__(self, *exc):
        if self.old:
            _SET_THREAD_DPI(ctypes.c_void_p(self.old))


class WinDesktop:
    """desktop_agent.DesktopAgent가 쓰는 Windows 백엔드. 좌표는 모두 주 모니터의 실제 픽셀."""

    name = "Windows"

    def __init__(self):
        if not SUPPORTED:
            raise RuntimeError("Windows에서만 쓸 수 있습니다.")
        self._watch = None
        self._watch_stop = threading.Event()
        self._hidden = []   # hide_own으로 최소화한 이 앱의 창(끝나면 되살린다)
        self.ai = None      # 2.9: 사용자 커서와 따로 보이는 AI 커서(ai_cursor_win.AiCursor)
        self._borrowed = 0

    # ---- 2.9 AI 커서: 사용자 커서를 쓰지 않는다 ----

    def show_ai_cursor(self):
        import ai_cursor_win

        try:
            self.ai = ai_cursor_win.AiCursor()
            if not self.ai.show(*self.cursor()):
                self.ai = None
        except Exception:
            self.ai = None
        return self.ai is not None

    def hide_ai_cursor(self):
        if self.ai is not None:
            try:
                self.ai.close()
            finally:
                self.ai = None

    def _ai_to(self, x, y, glide=True):
        if self.ai is not None:
            try:
                self.ai.glide(x, y) if glide else self.ai._place(x, y)
            except Exception:
                pass

    def borrow(self):
        """클릭·스크롤·끌기 동안만 시스템 커서를 빌리고, 끝나면 사용자가 두었던 자리로 돌려놓는다."""
        desk = self

        class _Borrow:
            def __enter__(self):
                desk._borrowed += 1
                self.pos = desk.cursor() if desk._borrowed == 1 else None
                return self

            def __exit__(self, *exc):
                desk._borrowed -= 1
                if self.pos is not None:
                    time.sleep(0.03)
                    with _DpiAware():
                        user32.SetCursorPos(int(self.pos[0]), int(self.pos[1]))
        return _Borrow()

    def hover(self, x, y):
        """마우스 '옮기기' 동작: AI 커서만 옮기고, 그 자리의 창에 마우스 이동 메시지를 보낸다(사용자 커서는 그대로)."""
        self._ai_to(x, y)
        with _DpiAware():
            pt = wintypes.POINT(int(x), int(y))
            hwnd = user32.WindowFromPoint(pt)
            if hwnd:
                user32.ScreenToClient(hwnd, ctypes.byref(pt))
                user32.PostMessageW(hwnd, WM_MOUSEMOVE, 0, (pt.y & 0xFFFF) << 16 | (pt.x & 0xFFFF))

    # ---- 화면 ----

    def screen_size(self):
        with _DpiAware():
            return user32.GetSystemMetrics(SM_CXSCREEN), user32.GetSystemMetrics(SM_CYSCREEN)

    def capture(self, width, height):
        """주 모니터 전체를 width×height로 줄여 PNG로. (AI 커서는 찍히지 않는다)"""
        if self.ai is not None:
            with self.ai.capture_hidden():
                return self._capture(width, height)
        return self._capture(width, height)

    def _capture(self, width, height):
        with _DpiAware():
            sw, sh = user32.GetSystemMetrics(SM_CXSCREEN), user32.GetSystemMetrics(SM_CYSCREEN)
            screen = user32.GetDC(None)
            if not screen:
                raise OSError("화면을 캡처할 수 없습니다(GetDC). 잠금 화면이나 원격 데스크톱 연결이 끊긴 상태일 수 있습니다.")
            mem = gdi32.CreateCompatibleDC(screen)
            bmp = gdi32.CreateCompatibleBitmap(screen, width, height)
            old = gdi32.SelectObject(mem, bmp)
            try:
                gdi32.SetStretchBltMode(mem, HALFTONE)
                gdi32.SetBrushOrgEx(mem, 0, 0, None)
                if not gdi32.StretchBlt(mem, 0, 0, width, height, screen, 0, 0, sw, sh, SRCCOPY | CAPTUREBLT):
                    raise OSError("화면을 캡처하지 못했습니다(StretchBlt).")
                info = BITMAPINFOHEADER(biSize=ctypes.sizeof(BITMAPINFOHEADER), biWidth=width, biHeight=-height,
                                        biPlanes=1, biBitCount=32, biCompression=0)
                buf = ctypes.create_string_buffer(width * height * 4)
                if gdi32.GetDIBits(mem, bmp, 0, height, buf, ctypes.byref(info), 0) != height:
                    raise OSError("화면을 캡처하지 못했습니다(GetDIBits).")
            finally:
                gdi32.SelectObject(mem, old)
                gdi32.DeleteObject(bmp)
                gdi32.DeleteDC(mem)
                user32.ReleaseDC(None, screen)
        return png_rgb(width, height, bgra_to_rgb(buf.raw))

    # ---- 마우스 ----

    def cursor(self):
        pt = wintypes.POINT()
        with _DpiAware():
            user32.GetCursorPos(ctypes.byref(pt))
        return pt.x, pt.y

    @staticmethod
    def _send(*inputs):
        arr = (INPUT * len(inputs))(*inputs)
        if user32.SendInput(len(inputs), arr, ctypes.sizeof(INPUT)) != len(inputs):
            raise OSError("입력을 보내지 못했습니다. 다른 프로그램이 입력을 막고 있을 수 있습니다(잠금 화면·UAC 창).")

    def _mouse(self, flags, x=0, y=0, data=0):
        return INPUT(type=INPUT_MOUSE, u=_INPUTUNION(mi=MOUSEINPUT(dx=x, dy=y, mouseData=data & 0xFFFFFFFF, dwFlags=flags)))

    def move(self, x, y):
        with _DpiAware():
            sw, sh = user32.GetSystemMetrics(SM_CXSCREEN), user32.GetSystemMetrics(SM_CYSCREEN)
            nx = int(round(x * 65535 / max(sw - 1, 1)))
            ny = int(round(y * 65535 / max(sh - 1, 1)))
            self._send(self._mouse(MOUSEEVENTF_MOVE | MOUSEEVENTF_ABSOLUTE, nx, ny))
        self._ai_to(x, y, glide=False)

    def button(self, button, down):
        flags = BUTTONS[button][0 if down else 1]
        self._send(self._mouse(flags))

    def click(self, x, y, button="left", count=1):
        self._ai_to(x, y)   # AI 커서가 먼저 가고, 누르는 순간만 시스템 커서를 빌린다
        with self.borrow():
            self.move(x, y)
            time.sleep(0.03)
            down, up = BUTTONS[button]
            for i in range(count):
                self._send(self._mouse(down), self._mouse(up))
                if i + 1 < count:
                    time.sleep(0.06)

    def scroll(self, x, y, dy=0, dx=0):
        """dy>0이면 아래로, dx>0이면 오른쪽으로(칸 수)."""
        self._ai_to(x, y)
        with self.borrow():
            self.move(x, y)
            time.sleep(0.03)
            if dy:
                self._send(self._mouse(MOUSEEVENTF_WHEEL, data=-dy * WHEEL_DELTA))
            if dx:
                self._send(self._mouse(MOUSEEVENTF_HWHEEL, data=dx * WHEEL_DELTA))

    # ---- 키보드 ----

    @staticmethod
    def _key(vk, up, extended=False):
        flags = (KEYEVENTF_KEYUP if up else 0) | (KEYEVENTF_EXTENDEDKEY if extended else 0)
        return INPUT(type=INPUT_KEYBOARD, u=_INPUTUNION(ki=KEYBDINPUT(wVk=vk, dwFlags=flags)))

    def press(self, combo):
        """parse_keys 결과를 차례로 누르고 거꾸로 뗀다."""
        downs = [self._key(vk, False, ext) for vk, ext in combo]
        ups = [self._key(vk, True, ext) for vk, ext in reversed(combo)]
        self._send(*downs, *ups)

    def type_text(self, text):
        """줄바꿈은 Enter, 탭은 Tab, 나머지는 유니코드 글자로."""
        for ch in str(text).replace("\r\n", "\n"):
            if ch == "\n":
                self.press([KEYS["enter"]])
            elif ch == "\t":
                self.press([KEYS["tab"]])
            else:
                units = ch.encode("utf-16-le")
                events = []
                for i in range(0, len(units), 2):
                    code = int.from_bytes(units[i:i + 2], "little")
                    for up in (False, True):
                        events.append(INPUT(type=INPUT_KEYBOARD, u=_INPUTUNION(ki=KEYBDINPUT(
                            wVk=0, wScan=code, dwFlags=KEYEVENTF_UNICODE | (KEYEVENTF_KEYUP if up else 0)))))
                self._send(*events)
            time.sleep(0.004)

    # ---- 창 ----

    @staticmethod
    def _title(hwnd):
        n = user32.GetWindowTextLengthW(hwnd)
        if n <= 0:
            return ""
        buf = ctypes.create_unicode_buffer(n + 1)
        user32.GetWindowTextW(hwnd, buf, n + 1)
        return buf.value

    @staticmethod
    def _process(hwnd):
        pid = wintypes.DWORD()
        user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        h = kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, pid.value)
        if not h:
            return pid.value, ""
        try:
            buf = ctypes.create_unicode_buffer(520)
            size = wintypes.DWORD(520)
            if kernel32.QueryFullProcessImageNameW(h, 0, buf, ctypes.byref(size)):
                return pid.value, buf.value.replace("/", "\\").rsplit("\\", 1)[-1]
            return pid.value, ""
        finally:
            kernel32.CloseHandle(h)

    @staticmethod
    def _cloaked(hwnd):
        if dwmapi is None:
            return False
        value = wintypes.DWORD()
        try:
            dwmapi.DwmGetWindowAttribute(wintypes.HWND(hwnd), DWMWA_CLOAKED, ctypes.byref(value), ctypes.sizeof(value))
        except OSError:
            return False
        return bool(value.value)

    def windows(self, own=False):
        """보이는 최상위 창 [{"id", "title", "app", "pid", "minimized", "active"}]. 앞에 있는 창부터.
        own=False면 이 앱(POSCHAT)의 창은 뺀다."""
        out = []
        active = user32.GetForegroundWindow()

        def visit(hwnd, _):
            if user32.IsWindowVisible(hwnd) and not self._cloaked(hwnd):
                title = self._title(hwnd)
                if title and user32.GetAncestor(hwnd, 2) == hwnd:  # GA_ROOT
                    pid, app = self._process(hwnd)
                    if pid == os.getpid() and not own:   # POSCHAT 자신의 창은 에이전트에게 보이지 않는다
                        return True
                    out.append({"id": int(hwnd), "title": title, "app": app, "pid": pid,
                                "minimized": bool(user32.IsIconic(hwnd)), "active": hwnd == active})
            return True

        user32.EnumWindows(WNDENUMPROC(visit), 0)
        return out

    def focus(self, hwnd):
        hwnd = wintypes.HWND(int(hwnd))
        if not user32.IsWindow(hwnd):
            raise OSError("그 창이 없습니다(닫혔을 수 있습니다).")
        if self._process(hwnd.value)[0] == os.getpid():
            raise OSError("POSCHAT 창은 조작하지 않습니다.")
        if user32.IsIconic(hwnd):
            user32.ShowWindow(hwnd, SW_RESTORE)
        # 백그라운드 프로세스는 SetForegroundWindow가 거부되는 일이 많다. Alt를 한 번 눌렀다 떼면 허용된다.
        self._send(self._key(VK_MENU, False), self._key(VK_MENU, True))
        user32.SetForegroundWindow(hwnd)
        time.sleep(0.15)
        return user32.GetForegroundWindow() == hwnd.value

    def window_rect(self, hwnd):
        r = wintypes.RECT()
        with _DpiAware():
            if not user32.GetWindowRect(wintypes.HWND(int(hwnd)), ctypes.byref(r)):
                return None
        return r.left, r.top, r.right, r.bottom

    def hide_own(self):
        """작업 동안 POSCHAT 창을 최소화한다(화면을 가리지 않게). restore_own이 원래 모양(최대화 포함)으로 되살린다."""
        self._hidden = [w["id"] for w in self.windows(own=True) if w["pid"] == os.getpid() and not w["minimized"]]
        for hwnd in self._hidden:
            user32.ShowWindow(wintypes.HWND(hwnd), SW_MINIMIZE)
        if self._hidden:
            time.sleep(0.4)   # 최소화 애니메이션이 끝난 화면을 찍는다

    def restore_own(self):
        hidden, self._hidden = self._hidden, []
        for hwnd in hidden:
            h = wintypes.HWND(hwnd)
            if user32.IsWindow(h):
                user32.ShowWindow(h, SW_RESTORE)
        if hidden and user32.IsWindow(wintypes.HWND(hidden[0])):
            self._send(self._key(VK_MENU, False), self._key(VK_MENU, True))
            user32.SetForegroundWindow(wintypes.HWND(hidden[0]))

    # ---- 비상 정지 ----

    def start_watch(self, on_stop):
        """Ctrl+Alt+Esc를 누르거나 마우스를 화면 왼쪽 위 모서리로 밀면 on_stop(이유)을 부른다(0.03초 간격 확인)."""
        self.stop_watch()
        self._watch_stop = stop = threading.Event()

        def loop():
            def down(vk):
                return bool(user32.GetAsyncKeyState(vk) & 0x8000)

            while not stop.is_set():
                try:
                    if down(VK_CONTROL) and down(VK_MENU) and (user32.GetAsyncKeyState(VK_ESCAPE) & 0x8001):
                        on_stop("사용자가 Ctrl+Alt+Esc로 멈췄습니다.")
                        return
                    x, y = self.cursor()
                    if x <= 1 and y <= 1:
                        on_stop("사용자가 마우스를 화면 왼쪽 위 모서리로 밀어 멈췄습니다.")
                        return
                except Exception:
                    pass
                stop.wait(0.03)

        self._watch = threading.Thread(target=loop, name="desktop-emergency-stop", daemon=True)
        self._watch.start()

    def stop_watch(self):
        self._watch_stop.set()
        self._watch = None


def selfcheck():
    """설치본 시험(--selftest): Windows면 화면을 한 번 작게 찍어 본다."""
    if not SUPPORTED:
        return "OK (Windows 아님 — 꺼짐)"
    try:
        d = WinDesktop()
        w, h = d.screen_size()
        png = d.capture(64, 36)
        ok = png.startswith(b"\x89PNG") and w > 0 and h > 0
        return f"{'OK' if ok else 'FAIL'} {w}x{h} {len(d.windows())} windows"
    except Exception as e:
        return f"FAIL {type(e).__name__}: {e}"
