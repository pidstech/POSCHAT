# SPDX-FileCopyrightText: 2026 Beomjoon Kim
# SPDX-License-Identifier: AGPL-3.0-only
"""2.5 데스크톱 조작의 Windows 부분: 화면 캡처·마우스·키보드·창 목록·비상 정지 감시.

ctypes만 쓴다(새 의존성 없음). 2.5는 주 모니터만, 2.9.13부터 모니터를 골라 다룬다(좌표는 가상 화면 전체의 실제 픽셀).
- DPI: 호출하는 스레드만 '모니터별 DPI 인식 v2'로 바꿔 실제 픽셀 좌표로 캡처·입력한다
  (앱 창의 DPI 동작은 건드리지 않는다). Windows 10 1607 이전이면 바꾸지 않고 그대로 쓴다.
- 캡처: GDI StretchBlt(HALFTONE)로 줄여 찍고 PNG로 만든다. 줄이는 비율은 desktop_agent가 정한다.
- 입력: SendInput. 글은 KEYEVENTF_UNICODE(자판 배치·한영 상태와 무관), 단축키는 가상 키 코드.
- 관리자 권한으로 실행 중인 창에는 Windows(UIPI)가 입력을 막는다. SendInput은 오류 없이 넘어가므로
  2.9.13부터 동작 전에 blocked_reason으로 미리 알려 준다(보안 데스크톱·UAC·관리자 창).
- 2.9.13 사용자 개입 감지: 우리가 보내는 입력에는 dwExtraInfo에 TAG를 붙이고, 저수준 훅(WH_MOUSE_LL·WH_KEYBOARD_LL)으로
  TAG 없는 입력(사람이 직접 움직인 마우스·키보드)을 알아본다. 생각의 출처: walidboulanouar/freefall(MIT) act/interrupt_win.py,
  lymvista/DeskDive(MIT OR Apache-2.0) desktop/win32/input.rs. 코드는 새로 썼다.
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
MOUSEEVENTF_VIRTUALDESK = 0x4000
SM_XVIRTUALSCREEN, SM_YVIRTUALSCREEN, SM_CXVIRTUALSCREEN, SM_CYVIRTUALSCREEN = 76, 77, 78, 79
TAG = 0x504F5343            # 'POSC': POSCHAT이 보낸 입력 표시(사용자 입력과 구별)
WH_KEYBOARD_LL, WH_MOUSE_LL = 13, 14
WM_MOUSEMOVE_LL, WM_QUIT = 0x0200, 0x0012
LLMHF_INJECTED, LLKHF_INJECTED = 0x01, 0x10
USER_MOVE_PX = 8            # 사람이 이만큼(픽셀) 넘게 마우스를 움직이면 '사용자가 조작 중'
TOKEN_QUERY, TOKEN_ELEVATION_CLASS = 0x0008, 20
DESKTOP_READOBJECTS, UOI_NAME = 0x0001, 2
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


def diff_fraction(a, b, width, height, box=None, step=1, threshold=40):
    """BGRA 두 장(같은 크기)에서 box(x0, y0, x1, y1) 안의 픽셀 중 어느 채널이든 threshold 넘게 달라진 비율(0~1).
    step으로 건너뛰며 본다. 2.9.13: 동작 직전 화면 확인·동작 뒤 변화 확인·화면이 멈출 때까지 기다리기에 쓴다."""
    if not a or not b or len(a) != len(b) or len(a) < width * height * 4:
        return 1.0
    x0, y0, x1, y1 = box or (0, 0, width, height)
    x0, y0 = max(0, int(x0)), max(0, int(y0))
    x1, y1 = min(width, int(x1)), min(height, int(y1))
    if x1 <= x0 or y1 <= y0:
        return 0.0
    ma, mb = memoryview(a), memoryview(b)
    seen = changed = 0
    for y in range(y0, y1, step):
        row = y * width * 4
        for x in range(x0, x1, step):
            i = row + x * 4
            seen += 1
            if abs(ma[i] - mb[i]) > threshold or abs(ma[i + 1] - mb[i + 1]) > threshold or abs(ma[i + 2] - mb[i + 2]) > threshold:
                changed += 1
    return changed / max(seen, 1)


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

    class MSLLHOOKSTRUCT(ctypes.Structure):
        _fields_ = [("pt", wintypes.POINT), ("mouseData", wintypes.DWORD), ("flags", wintypes.DWORD),
                    ("time", wintypes.DWORD), ("dwExtraInfo", ULONG_PTR)]

    class KBDLLHOOKSTRUCT(ctypes.Structure):
        _fields_ = [("vkCode", wintypes.DWORD), ("scanCode", wintypes.DWORD), ("flags", wintypes.DWORD),
                    ("time", wintypes.DWORD), ("dwExtraInfo", ULONG_PTR)]

    class MONITORINFO(ctypes.Structure):
        _fields_ = [("cbSize", wintypes.DWORD), ("rcMonitor", wintypes.RECT), ("rcWork", wintypes.RECT),
                    ("dwFlags", wintypes.DWORD)]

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
    kernel32.GetCurrentThreadId.restype = wintypes.DWORD
    kernel32.GetModuleHandleW.restype = wintypes.HMODULE
    kernel32.GetModuleHandleW.argtypes = (wintypes.LPCWSTR,)
    kernel32.GetCurrentProcess.restype = wintypes.HANDLE
    advapi32 = ctypes.WinDLL("advapi32", use_last_error=True)
    advapi32.OpenProcessToken.argtypes = (wintypes.HANDLE, wintypes.DWORD, ctypes.POINTER(wintypes.HANDLE))
    advapi32.GetTokenInformation.argtypes = (wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD,
                                             ctypes.POINTER(wintypes.DWORD))
    LRESULT = ctypes.c_ssize_t
    HOOKPROC = ctypes.WINFUNCTYPE(LRESULT, ctypes.c_int, wintypes.WPARAM, wintypes.LPARAM)
    user32.SetWindowsHookExW.restype = wintypes.HHOOK
    user32.SetWindowsHookExW.argtypes = (ctypes.c_int, HOOKPROC, wintypes.HINSTANCE, wintypes.DWORD)
    user32.CallNextHookEx.restype = LRESULT
    user32.CallNextHookEx.argtypes = (wintypes.HHOOK, ctypes.c_int, wintypes.WPARAM, wintypes.LPARAM)
    user32.UnhookWindowsHookEx.argtypes = (wintypes.HHOOK,)
    user32.GetMessageW.argtypes = (ctypes.POINTER(wintypes.MSG), wintypes.HWND, wintypes.UINT, wintypes.UINT)
    user32.PostThreadMessageW.argtypes = (wintypes.DWORD, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM)
    MONITORENUMPROC = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HMONITOR, wintypes.HDC, ctypes.POINTER(wintypes.RECT),
                                         wintypes.LPARAM)
    user32.EnumDisplayMonitors.argtypes = (wintypes.HDC, ctypes.POINTER(wintypes.RECT), MONITORENUMPROC, wintypes.LPARAM)
    user32.GetMonitorInfoW.argtypes = (wintypes.HMONITOR, ctypes.POINTER(MONITORINFO))
    user32.OpenInputDesktop.restype = wintypes.HANDLE
    user32.OpenInputDesktop.argtypes = (wintypes.DWORD, wintypes.BOOL, wintypes.DWORD)
    user32.CloseDesktop.argtypes = (wintypes.HANDLE,)
    user32.GetUserObjectInformationW.argtypes = (wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD,
                                                 ctypes.POINTER(wintypes.DWORD))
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
    """desktop_agent.DesktopAgent가 쓰는 Windows 백엔드. 좌표는 모두 가상 화면(모든 모니터)의 실제 픽셀이고,
    주 모니터의 왼쪽 위가 (0, 0)이다(왼쪽·위에 놓인 보조 모니터는 음수 좌표)."""

    name = "Windows"

    def __init__(self):
        if not SUPPORTED:
            raise RuntimeError("Windows에서만 쓸 수 있습니다.")
        self._watch = None
        self._watch_stop = threading.Event()
        self._hidden = []   # hide_own으로 최소화한 이 앱의 창(끝나면 되살린다)
        self._hook_thread = None
        self._hook_tid = 0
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

    def monitors(self):
        """2.9.13: 모니터 목록 [{"left", "top", "right", "bottom", "primary"}] — 주 모니터 먼저, 나머지는 왼쪽부터."""
        found = []

        def visit(hmon, _hdc, _rect, _):
            info = MONITORINFO(cbSize=ctypes.sizeof(MONITORINFO))
            if user32.GetMonitorInfoW(hmon, ctypes.byref(info)):
                r = info.rcMonitor
                found.append({"left": r.left, "top": r.top, "right": r.right, "bottom": r.bottom,
                              "primary": bool(info.dwFlags & 1)})
            return True

        with _DpiAware():
            user32.EnumDisplayMonitors(None, None, MONITORENUMPROC(visit), 0)
        if not found:
            w, h = self.screen_size()
            found = [{"left": 0, "top": 0, "right": w, "bottom": h, "primary": True}]
        found.sort(key=lambda m: (not m["primary"], m["left"], m["top"]))
        return found

    def capture(self, width, height, rect=None):
        """화면(rect=(왼, 위, 오른, 아래), 없으면 주 모니터)을 width×height로 줄여 PNG로. (AI 커서는 찍히지 않는다)"""
        return png_rgb(width, height, bgra_to_rgb(self.capture_raw(width, height, rect)))

    def capture_raw(self, width, height, rect=None):
        """capture와 같지만 BGRA 바이트(위→아래)로. 2.9.13: 화면 비교(동작 직전 확인·변화 확인)에 쓴다."""
        if self.ai is not None:
            with self.ai.capture_hidden():
                return self._capture(width, height, rect)
        return self._capture(width, height, rect)

    def _capture(self, width, height, rect=None):
        with _DpiAware():
            if rect:
                sx, sy, sw, sh = rect[0], rect[1], rect[2] - rect[0], rect[3] - rect[1]
            else:
                sx, sy = 0, 0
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
                if not gdi32.StretchBlt(mem, 0, 0, width, height, screen, sx, sy, sw, sh, SRCCOPY | CAPTUREBLT):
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
        return buf.raw

    # ---- 마우스 ----

    def cursor(self):
        pt = wintypes.POINT()
        with _DpiAware():
            user32.GetCursorPos(ctypes.byref(pt))
        return pt.x, pt.y

    @staticmethod
    def _send(*inputs):
        for inp in inputs:   # 2.9.13: 우리가 보낸 입력 표시(사용자 개입 감지가 이 표시 없는 입력만 사람으로 본다)
            if inp.type == INPUT_MOUSE:
                inp.u.mi.dwExtraInfo = TAG
            elif inp.type == INPUT_KEYBOARD:
                inp.u.ki.dwExtraInfo = TAG
        arr = (INPUT * len(inputs))(*inputs)
        if user32.SendInput(len(inputs), arr, ctypes.sizeof(INPUT)) != len(inputs):
            raise OSError("입력을 보내지 못했습니다. 다른 프로그램이 입력을 막고 있을 수 있습니다(잠금 화면·UAC 창).")

    def _mouse(self, flags, x=0, y=0, data=0):
        return INPUT(type=INPUT_MOUSE, u=_INPUTUNION(mi=MOUSEINPUT(dx=x, dy=y, mouseData=data & 0xFFFFFFFF, dwFlags=flags)))

    def move(self, x, y):
        """가상 화면 전체 기준으로 옮긴다(2.9.13: 보조 모니터 포함). 0~65535 칸의 가운데를 겨눠 1픽셀 어긋남을 막는다."""
        with _DpiAware():
            vx, vy = user32.GetSystemMetrics(SM_XVIRTUALSCREEN), user32.GetSystemMetrics(SM_YVIRTUALSCREEN)
            vw = max(1, user32.GetSystemMetrics(SM_CXVIRTUALSCREEN))
            vh = max(1, user32.GetSystemMetrics(SM_CYVIRTUALSCREEN))
            nx = min(65535, max(0, ((int(x) - vx) * 65536 + 32768) // vw))
            ny = min(65535, max(0, ((int(y) - vy) * 65536 + 32768) // vh))
            self._send(self._mouse(MOUSEEVENTF_MOVE | MOUSEEVENTF_ABSOLUTE | MOUSEEVENTF_VIRTUALDESK, nx, ny))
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

    def foreground(self):
        return int(user32.GetForegroundWindow() or 0)

    def window_at(self, x, y):
        """그 화면 좌표에 있는 최상위 창(hwnd) — 0이면 없음."""
        with _DpiAware():
            hwnd = user32.WindowFromPoint(wintypes.POINT(int(x), int(y)))
            return int(user32.GetAncestor(hwnd, 2) or 0) if hwnd else 0   # GA_ROOT

    def window_info(self, hwnd):
        """{"id", "title", "app", "pid"} — 2.9.13 위험 판정(어떤 프로그램인지)에 쓴다."""
        if not hwnd:
            return {"id": 0, "title": "", "app": "", "pid": 0}
        pid, app = self._process(hwnd)
        return {"id": int(hwnd), "title": self._title(hwnd), "app": app, "pid": pid}

    @staticmethod
    def _elevated(pid=None):
        """그 프로세스(없으면 POSCHAT)가 관리자 권한으로 도는지. 알 수 없으면 None."""
        if pid is None:
            proc, close = kernel32.GetCurrentProcess(), False
        else:
            proc, close = kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, int(pid)), True
            if not proc:
                return None
        try:
            token = wintypes.HANDLE()
            if not advapi32.OpenProcessToken(proc, TOKEN_QUERY, ctypes.byref(token)):
                return None
            try:
                value, size = wintypes.DWORD(), wintypes.DWORD()
                if not advapi32.GetTokenInformation(token, TOKEN_ELEVATION_CLASS, ctypes.byref(value),
                                                    ctypes.sizeof(value), ctypes.byref(size)):
                    return None
                return bool(value.value)
            finally:
                kernel32.CloseHandle(token)
        finally:
            if close:
                kernel32.CloseHandle(proc)

    @staticmethod
    def _input_desktop():
        """지금 입력을 받는 데스크톱 이름('Default'가 보통). UAC·잠금 화면(보안 데스크톱)이면 열리지 않아 None."""
        h = user32.OpenInputDesktop(0, False, DESKTOP_READOBJECTS)
        if not h:
            return None
        try:
            buf = ctypes.create_unicode_buffer(64)
            need = wintypes.DWORD()
            if user32.GetUserObjectInformationW(h, UOI_NAME, buf, ctypes.sizeof(buf), ctypes.byref(need)):
                return buf.value
            return ""
        finally:
            user32.CloseDesktop(h)

    def blocked_reason(self, x=None, y=None):
        """2.9.13: Windows가 입력을 막을 상황이면 그 이유(아니면 ""). SendInput은 막혀도 오류 없이 넘어가므로 미리 본다."""
        name = self._input_desktop()
        if name is None or (name and name.lower() != "default"):
            return ("보안 화면(UAC 확인 창·잠금 화면·Ctrl+Alt+Del 화면)이 떠 있어 Windows가 조작을 막습니다. "
                    "done으로 사용자에게 직접 처리해 달라고 하세요.")
        hwnd = self.window_at(x, y) if x is not None else self.foreground()
        if hwnd and not self._elevated():
            pid = self._process(hwnd)[0]
            if pid and pid != os.getpid() and self._elevated(pid):
                return (f"'{self._title(hwnd)[:60]}' 창은 관리자 권한으로 실행 중이라 Windows가 POSCHAT의 입력을 막습니다. "
                        "다른 방법을 쓰거나 done으로 사용자에게 맡기세요.")
        return ""

    # ---- 2.9.13 UI Automation(화면 요소) ----

    def elements(self, rect=None, limit=60):
        import desktop_uia_win
        return desktop_uia_win.elements(self.foreground(), rect, limit)

    def element_at(self, x, y):
        import desktop_uia_win
        return desktop_uia_win.element_at(x, y)

    def focused_element(self):
        import desktop_uia_win
        return desktop_uia_win.focused()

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

    def start_watch(self, on_stop, on_user=None):
        """Ctrl+Alt+Esc를 누르거나 마우스를 화면 왼쪽 위 모서리로 밀면 on_stop(이유)을 부른다(0.03초 간격 확인).
        2.9.13: on_user가 있으면 사람이 직접 마우스·키보드를 쓸 때마다 on_user(종류)를 부른다(저수준 훅)."""
        self.stop_watch()
        self._watch_stop = stop = threading.Event()
        if on_user is not None:
            self._start_hooks(on_user)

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
        self._stop_hooks()

    def _start_hooks(self, on_user):
        """WH_MOUSE_LL·WH_KEYBOARD_LL 훅을 전용 스레드(메시지 루프)에 건다. TAG가 붙은 입력(POSCHAT이 보낸 것)은 무시한다.
        훅은 금방 돌려줘야 하므로(늦으면 Windows가 훅을 뗀다) 판단만 하고 on_user는 따로 부른다."""
        state = {"last": None, "moved": 0, "since": 0.0, "fired": {}}
        ready = threading.Event()

        def fire(kind):
            now = time.monotonic()   # 계속 움직여도 종류마다 0.25초에 한 번만 알린다(Esc는 두 번 누르기를 세야 해서 매번)
            if kind != "esc" and now - state["fired"].get(kind, 0.0) < 0.25:
                return
            state["fired"][kind] = now
            threading.Thread(target=on_user, args=(kind,), daemon=True).start()

        def on_mouse(code, wparam, lparam):
            try:
                if code == 0:
                    info = ctypes.cast(lparam, ctypes.POINTER(MSLLHOOKSTRUCT)).contents
                    if info.dwExtraInfo != TAG:
                        if wparam == WM_MOUSEMOVE_LL:
                            now = time.monotonic()
                            last = state["last"]
                            state["last"] = (info.pt.x, info.pt.y)
                            if now - state["since"] > 0.3:
                                state["moved"], state["since"] = 0, now
                            if last is not None and not (info.flags & LLMHF_INJECTED):
                                state["moved"] += abs(info.pt.x - last[0]) + abs(info.pt.y - last[1])
                                if state["moved"] > USER_MOVE_PX:
                                    state["moved"] = 0
                                    fire("mouse")
                        else:   # 누르기·휠
                            fire("click")
                    else:
                        state["last"] = (info.pt.x, info.pt.y)
            except Exception:
                pass
            return user32.CallNextHookEx(None, code, wparam, lparam)

        def on_key(code, wparam, lparam):
            try:
                if code == 0:
                    info = ctypes.cast(lparam, ctypes.POINTER(KBDLLHOOKSTRUCT)).contents
                    if info.dwExtraInfo != TAG and wparam in (0x0100, 0x0104):   # WM_KEYDOWN·WM_SYSKEYDOWN
                        fire("esc" if info.vkCode == VK_ESCAPE else "key")
            except Exception:
                pass
            return user32.CallNextHookEx(None, code, wparam, lparam)

        mouse_proc, key_proc = HOOKPROC(on_mouse), HOOKPROC(on_key)

        def loop():
            self._hook_tid = kernel32.GetCurrentThreadId()
            hinst = kernel32.GetModuleHandleW(None)
            hooks = [user32.SetWindowsHookExW(WH_MOUSE_LL, mouse_proc, hinst, 0),
                     user32.SetWindowsHookExW(WH_KEYBOARD_LL, key_proc, hinst, 0)]
            ready.set()
            try:
                msg = wintypes.MSG()
                while user32.GetMessageW(ctypes.byref(msg), None, 0, 0) > 0:
                    pass
            finally:
                for h in hooks:
                    if h:
                        user32.UnhookWindowsHookEx(h)
                self._hook_tid = 0

        self._hook_procs = (mouse_proc, key_proc)   # 콜백이 가비지 컬렉션되지 않게
        self._hook_thread = threading.Thread(target=loop, name="desktop-user-input", daemon=True)
        self._hook_thread.start()
        ready.wait(2)

    def _stop_hooks(self):
        tid, thread = self._hook_tid, self._hook_thread
        self._hook_thread = None
        if tid:
            user32.PostThreadMessageW(tid, WM_QUIT, 0, 0)
        if thread is not None:
            thread.join(1)


def selfcheck():
    """설치본 시험(--selftest): Windows면 화면을 한 번 작게 찍어 본다."""
    if not SUPPORTED:
        return "OK (Windows 아님 — 꺼짐)"
    try:
        d = WinDesktop()
        w, h = d.screen_size()
        png = d.capture(64, 36)
        ok = png.startswith(b"\x89PNG") and w > 0 and h > 0
        # 2.9.13: 모니터 목록·보안 데스크톱 확인·사용자 입력 훅·화면 요소(UI Automation)도 한 번씩 불러 본다
        mons = d.monitors()
        d.blocked_reason()
        d._start_hooks(lambda kind: None)
        hooked = bool(d._hook_tid)
        d._stop_hooks()
        import desktop_uia_win
        uia = desktop_uia_win.selfcheck()
        ok = ok and bool(mons) and uia.startswith("OK")   # 훅은 CI처럼 대화형이 아닌 세션에서 안 걸릴 수 있어 결과만 적는다
        return (f"{'OK' if ok else 'FAIL'} {w}x{h} {len(d.windows())} windows, {len(mons)} monitors, "
                f"hooks {'OK' if hooked else 'FAIL'}, uia {uia}")
    except Exception as e:
        return f"FAIL {type(e).__name__}: {e}"
