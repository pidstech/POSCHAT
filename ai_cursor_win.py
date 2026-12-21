# SPDX-FileCopyrightText: 2026 Beomjoon Kim
# SPDX-License-Identifier: AGPL-3.0-only
"""2.9 컴퓨터 조작의 'AI 커서': 사용자 마우스 커서와 따로 보이는 커서(Windows).

- 맨 위에 뜨고 마우스를 통과시키는(클릭이 아래 창으로 가는) 작은 창을 화살표 모양(창 영역)으로 만든다. 그리기 코드가 없다:
  창의 배경 붓 색이 화살표 모양으로 보이고, 테두리용으로 조금 큰 흰 화살표 창을 뒤에 하나 더 둔다.
- 화면 캡처(모델이 보는 스크린샷)에는 찍히지 않게 SetWindowDisplayAffinity(WDA_EXCLUDEFROMCAPTURE)를 건다.
  지원하지 않는 Windows(10 2004 이전)면 capture_hidden()으로 찍는 동안만 숨긴다.
- 자기 스레드에서 창을 만들고 메시지를 돌린다. 위치는 실제 픽셀 좌표(모니터별 DPI v2).
- glide(x, y): 지금 자리에서 그 자리까지 짧게 미끄러지듯 옮긴다(사람이 따라 볼 수 있게).
"""
import ctypes
import sys
import threading
import time

SUPPORTED = sys.platform == "win32"

if SUPPORTED:
    from ctypes import wintypes

    user32 = ctypes.WinDLL("user32", use_last_error=True)
    gdi32 = ctypes.WinDLL("gdi32", use_last_error=True)
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)

    LRESULT = ctypes.c_ssize_t
    WNDPROC = ctypes.WINFUNCTYPE(LRESULT, wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM)

    class WNDCLASSEXW(ctypes.Structure):
        _fields_ = [("cbSize", wintypes.UINT), ("style", wintypes.UINT), ("lpfnWndProc", WNDPROC),
                    ("cbClsExtra", ctypes.c_int), ("cbWndExtra", ctypes.c_int), ("hInstance", wintypes.HINSTANCE),
                    ("hIcon", wintypes.HICON), ("hCursor", wintypes.HANDLE), ("hbrBackground", wintypes.HBRUSH),
                    ("lpszMenuName", wintypes.LPCWSTR), ("lpszClassName", wintypes.LPCWSTR), ("hIconSm", wintypes.HICON)]

    user32.DefWindowProcW.restype = LRESULT
    user32.DefWindowProcW.argtypes = (wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM)
    user32.RegisterClassExW.restype = wintypes.ATOM
    user32.RegisterClassExW.argtypes = (ctypes.POINTER(WNDCLASSEXW),)
    user32.CreateWindowExW.restype = wintypes.HWND
    user32.CreateWindowExW.argtypes = (wintypes.DWORD, wintypes.LPCWSTR, wintypes.LPCWSTR, wintypes.DWORD, ctypes.c_int,
                                       ctypes.c_int, ctypes.c_int, ctypes.c_int, wintypes.HWND, wintypes.HMENU,
                                       wintypes.HINSTANCE, wintypes.LPVOID)
    user32.SetWindowPos.argtypes = (wintypes.HWND, wintypes.HWND, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int,
                                    wintypes.UINT)
    user32.ShowWindow.argtypes = (wintypes.HWND, ctypes.c_int)
    user32.SetWindowRgn.argtypes = (wintypes.HWND, wintypes.HRGN, wintypes.BOOL)
    user32.SetLayeredWindowAttributes.argtypes = (wintypes.HWND, wintypes.COLORREF, wintypes.BYTE, wintypes.DWORD)
    user32.GetMessageW.argtypes = (ctypes.POINTER(wintypes.MSG), wintypes.HWND, wintypes.UINT, wintypes.UINT)
    user32.TranslateMessage.argtypes = (ctypes.POINTER(wintypes.MSG),)
    user32.DispatchMessageW.argtypes = (ctypes.POINTER(wintypes.MSG),)
    user32.PostThreadMessageW.argtypes = (wintypes.DWORD, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM)
    user32.DestroyWindow.argtypes = (wintypes.HWND,)
    gdi32.CreatePolygonRgn.restype = wintypes.HRGN
    gdi32.CreatePolygonRgn.argtypes = (ctypes.POINTER(wintypes.POINT), ctypes.c_int, ctypes.c_int)
    gdi32.CreateSolidBrush.restype = wintypes.HBRUSH
    gdi32.CreateSolidBrush.argtypes = (wintypes.COLORREF,)
    kernel32.GetModuleHandleW.restype = wintypes.HMODULE
    kernel32.GetModuleHandleW.argtypes = (wintypes.LPCWSTR,)
    try:
        _AFFINITY = user32.SetWindowDisplayAffinity
        _AFFINITY.argtypes = (wintypes.HWND, wintypes.DWORD)
        _AFFINITY.restype = wintypes.BOOL
    except AttributeError:
        _AFFINITY = None
    try:
        _SET_THREAD_DPI = user32.SetThreadDpiAwarenessContext
        _SET_THREAD_DPI.restype = ctypes.c_void_p
        _SET_THREAD_DPI.argtypes = (ctypes.c_void_p,)
    except AttributeError:
        _SET_THREAD_DPI = None

WS_POPUP = 0x80000000
WS_EX_TOPMOST, WS_EX_TOOLWINDOW, WS_EX_LAYERED, WS_EX_TRANSPARENT, WS_EX_NOACTIVATE = 0x8, 0x80, 0x80000, 0x20, 0x08000000
SWP_NOSIZE, SWP_NOACTIVATE, SWP_SHOWWINDOW, SWP_NOOWNERZORDER = 0x1, 0x10, 0x40, 0x200
HWND_TOPMOST = -1
SW_HIDE, SW_SHOWNOACTIVATE = 0, 4
LWA_ALPHA = 0x2
WDA_EXCLUDEFROMCAPTURE = 0x11
WM_APP_QUIT = 0x8000 + 1
WINDING = 2
DPI_V2 = -4
SIZE = 34
# 화살표(커서 끝이 (0, 0)): 끝 → 왼쪽 아래 → 꼬리 → 오른쪽
ARROW = [(0, 0), (0, 24), (6, 18), (11, 29), (15, 27), (10, 17), (18, 17)]
FILL = 0x00E36A1E      # COLORREF(BGR): 파랑 계열 #1E6AE3
EDGE = 0x00FFFFFF


def _rgb(r, g, b):
    return r | (g << 8) | (b << 16)


class AiCursor:
    """사용자 커서와 따로 보이는 AI 커서. 실패하면 조용히 아무것도 하지 않는다(조작은 계속된다)."""

    def __init__(self):
        self.ok = False
        self.excluded = False      # 캡처에서 빠지는지
        self.visible = False
        self.pos = None
        self._hwnds = []           # [테두리, 안쪽]
        self._thread = None
        self._tid = 0
        self._ready = threading.Event()
        self._proc = None

    # ---- 창 스레드 ----

    def _make(self, cls_name, brush, scale, offset, hinst):
        pts = (wintypes.POINT * len(ARROW))(*[wintypes.POINT(int(x * scale) + offset, int(y * scale) + offset) for x, y in ARROW])
        hwnd = user32.CreateWindowExW(WS_EX_TOPMOST | WS_EX_TOOLWINDOW | WS_EX_LAYERED | WS_EX_TRANSPARENT | WS_EX_NOACTIVATE,
                                      cls_name, "POSCHAT AI 커서", WS_POPUP, -100, -100, SIZE, SIZE, None, None, hinst, None)
        if not hwnd:
            return None
        rgn = gdi32.CreatePolygonRgn(pts, len(ARROW), WINDING)
        user32.SetWindowRgn(hwnd, rgn, True)   # 창이 영역을 가진다(지우지 않는다)
        user32.SetLayeredWindowAttributes(hwnd, 0, 235, LWA_ALPHA)
        if _AFFINITY is not None and _AFFINITY(hwnd, WDA_EXCLUDEFROMCAPTURE):
            self.excluded = True
        return hwnd

    def _loop(self):
        old = _SET_THREAD_DPI(ctypes.c_void_p(DPI_V2)) if _SET_THREAD_DPI else None
        try:
            hinst = kernel32.GetModuleHandleW(None)
            self._proc = WNDPROC(lambda h, m, w, l: user32.DefWindowProcW(h, m, w, l))
            hwnds = []
            for name, color in (("PoschatAiCursorEdge", EDGE), ("PoschatAiCursorFill", FILL)):
                wc = WNDCLASSEXW(cbSize=ctypes.sizeof(WNDCLASSEXW), lpfnWndProc=self._proc, hInstance=hinst,
                                 hbrBackground=gdi32.CreateSolidBrush(color), lpszClassName=name)
                user32.RegisterClassExW(ctypes.byref(wc))   # 두 번째 실행이면 이미 있다(실패해도 된다)
            edge = self._make("PoschatAiCursorEdge", None, 1.12, 0, hinst)
            fill = self._make("PoschatAiCursorFill", None, 0.92, 2, hinst)
            hwnds = [h for h in (edge, fill) if h]
            self.excluded = self.excluded and len(hwnds) == 2
            self._hwnds = hwnds
            self.ok = len(hwnds) == 2
            self._tid = kernel32.GetCurrentThreadId()
        except Exception:
            self.ok = False
        finally:
            self._ready.set()
        if not self.ok:
            return
        msg = wintypes.MSG()
        while user32.GetMessageW(ctypes.byref(msg), None, 0, 0) > 0:
            if msg.message == WM_APP_QUIT:
                break
            user32.TranslateMessage(ctypes.byref(msg))
            user32.DispatchMessageW(ctypes.byref(msg))
        for h in self._hwnds:
            user32.DestroyWindow(h)
        self._hwnds = []
        if old:
            _SET_THREAD_DPI(ctypes.c_void_p(old))

    # ---- 밖에서 부르는 것 ----

    def show(self, x=None, y=None):
        if not SUPPORTED:
            return False
        if self._thread is None:
            self._thread = threading.Thread(target=self._loop, daemon=True, name="ai-cursor")
            self._thread.start()
            self._ready.wait(3)
        if not self.ok:
            return False
        if x is not None:
            self._place(x, y)
        for h in self._hwnds:
            user32.ShowWindow(h, SW_SHOWNOACTIVATE)
        self.visible = True
        return True

    def _place(self, x, y):
        old = _SET_THREAD_DPI(ctypes.c_void_p(DPI_V2)) if _SET_THREAD_DPI else None
        try:
            for h in self._hwnds:
                user32.SetWindowPos(h, ctypes.c_void_p(HWND_TOPMOST).value, int(x), int(y), 0, 0,
                                    SWP_NOSIZE | SWP_NOACTIVATE | SWP_NOOWNERZORDER | (SWP_SHOWWINDOW if self.visible else 0))
        finally:
            if old:
                _SET_THREAD_DPI(ctypes.c_void_p(old))
        self.pos = (int(x), int(y))

    def glide(self, x, y, seconds=0.18):
        """지금 자리에서 (x, y)로 미끄러지듯 옮긴다."""
        if not self.ok:
            return
        if not self.visible:
            self.show(x, y)
            return
        start = self.pos or (x, y)
        steps = max(1, int(seconds / 0.015))
        for i in range(1, steps + 1):
            t = i / steps
            t = 1 - (1 - t) ** 3   # 끝에서 느려지게
            self._place(start[0] + (x - start[0]) * t, start[1] + (y - start[1]) * t)
            time.sleep(seconds / steps)

    def hide(self):
        if not self.ok:
            return
        for h in self._hwnds:
            user32.ShowWindow(h, SW_HIDE)
        self.visible = False

    def close(self):
        if self._thread is not None and self._tid:
            user32.PostThreadMessageW(self._tid, WM_APP_QUIT, 0, 0)
            self._thread.join(2)
        self._thread = None
        self.ok = False
        self.visible = False

    class _Hidden:
        def __init__(self, cursor):
            self.c = cursor
            self.was = False

        def __enter__(self):
            if self.c.ok and self.c.visible and not self.c.excluded:
                self.was = True
                self.c.hide()
            return self

        def __exit__(self, *exc):
            if self.was:
                self.c.show()

    def capture_hidden(self):
        """캡처에서 빠지지 않는 Windows면 찍는 동안만 숨긴다."""
        return AiCursor._Hidden(self)
