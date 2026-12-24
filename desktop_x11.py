# SPDX-FileCopyrightText: 2026 Beomjoon Kim
# SPDX-License-Identifier: AGPL-3.0-only
"""2.9.13 4단계: 컴퓨터 조작의 Linux(X11) 부분 — 화면 캡처·마우스·키보드·창 목록·비상 정지·사용자 개입 감지.

- ctypes로 libX11·libXtst(대부분 배포판에 기본으로 있음)를 부른다. 새 파이썬 의존성은 없다(줄이기는 Pillow).
- 좌표는 X 루트 창(모든 모니터를 합친 화면)의 픽셀. 모니터 목록은 XRandR(libXrandr)로, 없으면 화면 하나.
- 입력: XTest. 글자는 '빈 키 코드에 그 글자 키심을 잠깐 붙여 누르기'로 넣어 자판 배치·한영 상태와 무관하게 한다
  (xdotool과 같은 방식, kenveroworks/benson(MIT) linux X11InputBackend.cs의 설명을 참고해 새로 썼다).
- Xlib은 스레드마다 연결을 따로 연다(XInitThreads 없이 안전하게). 감시 스레드도 자기 연결을 쓴다.
- 사용자 개입 감지: XTest로 넣은 입력과 사람의 입력을 X가 구별해 주지 않으므로, 우리가 마지막으로 움직인 자리·누른 키를
  기억해 두고 그와 다른 포인터 이동·버튼·키를 사람의 것으로 본다(0.05초 간격 확인).
- Wayland 세션은 지원하지 않는다(desktop_backend).
"""
import ctypes
import ctypes.util
import os
import threading
import time

UNAVAILABLE = ""
SUPPORTED = False
_x11 = _xtst = _xrandr = None
try:
    _name = ctypes.util.find_library("X11") or "libX11.so.6"
    _x11 = ctypes.CDLL(_name)
    _xtst = ctypes.CDLL(ctypes.util.find_library("Xtst") or "libXtst.so.6")
    SUPPORTED = True
except OSError as e:   # 화면 없는 서버·최소 설치
    UNAVAILABLE = f"X11 라이브러리(libX11·libXtst)를 찾지 못했습니다: {e}"
try:
    _xrandr = ctypes.CDLL(ctypes.util.find_library("Xrandr") or "libXrandr.so.2")
except OSError:
    _xrandr = None

Window = ctypes.c_ulong
Atom = ctypes.c_ulong
KeySym = ctypes.c_ulong
ZPixmap, AllPlanes = 2, ctypes.c_ulong(-1).value
TAG = None
USER_MOVE_PX = 8
ClientMessage = 33
SubstructureRedirectMask, SubstructureNotifyMask = 1 << 20, 1 << 19
Button1Mask, Button2Mask, Button3Mask = 1 << 8, 1 << 9, 1 << 10

# 단축키 이름 → X 키심 이름
KEYSYMS = {
    "ctrl": "Control_L", "control": "Control_L", "alt": "Alt_L", "shift": "Shift_L",
    "win": "Super_L", "windows": "Super_L", "super": "Super_L", "cmd": "Super_L", "meta": "Super_L",
    "enter": "Return", "return": "Return", "esc": "Escape", "escape": "Escape", "tab": "Tab",
    "backspace": "BackSpace", "space": "space", "delete": "Delete", "del": "Delete", "insert": "Insert",
    "home": "Home", "end": "End", "pageup": "Prior", "pagedown": "Next",
    "up": "Up", "down": "Down", "left": "Left", "right": "Right", "capslock": "Caps_Lock",
    "printscreen": "Print", "menu": "Menu", "hangul": "Hangul", "hanja": "Hangul_Hanja",
    "volumeup": "XF86AudioRaiseVolume", "volumedown": "XF86AudioLowerVolume", "volumemute": "XF86AudioMute",
    "-": "minus", "=": "equal", "[": "bracketleft", "]": "bracketright", ";": "semicolon", "'": "apostrophe",
    ",": "comma", ".": "period", "/": "slash", "\\": "backslash", "`": "grave", "plus": "plus", "minus": "minus",
}
KEYSYMS.update({f"f{i}": f"F{i}" for i in range(1, 25)})
KEYSYMS.update({chr(c): chr(c) for c in range(ord("a"), ord("z") + 1)})
KEYSYMS.update({str(d): str(d) for d in range(10)})


def parse_keys(keys):
    """'ctrl+shift+s' → ['Control_L', 'Shift_L', 's']. 모르는 이름이면 ValueError."""
    names = [k.strip().lower() for k in str(keys or "").replace(" ", "").split("+")]
    if not names or any(not n for n in names):
        raise ValueError("키 이름이 비어 있습니다. 예: ctrl+s, alt+tab, enter")
    if len(names) > 5:
        raise ValueError("한 번에 누르는 키는 5개까지입니다.")
    out = []
    for n in names:
        if n not in KEYSYMS:
            raise ValueError(f"모르는 키 이름: {n}")
        out.append(KEYSYMS[n])
    return out


def char_keysym(ch):
    """글자 → X 키심 값(Latin-1은 그대로, 나머지는 0x01000000 + 코드 포인트)."""
    code = ord(ch)
    if 0x20 <= code <= 0x7E or 0xA0 <= code <= 0xFF:
        return code
    return 0x01000000 + code


if SUPPORTED:
    class XImage(ctypes.Structure):
        pass

    _IMG_FN = ctypes.CFUNCTYPE(ctypes.c_int, ctypes.POINTER(XImage))

    class _XImageFuncs(ctypes.Structure):
        _fields_ = [("create_image", ctypes.c_void_p), ("destroy_image", _IMG_FN), ("get_pixel", ctypes.c_void_p),
                    ("put_pixel", ctypes.c_void_p), ("sub_image", ctypes.c_void_p), ("add_pixel", ctypes.c_void_p)]

    XImage._fields_ = [("width", ctypes.c_int), ("height", ctypes.c_int), ("xoffset", ctypes.c_int),
                       ("format", ctypes.c_int), ("data", ctypes.POINTER(ctypes.c_char)), ("byte_order", ctypes.c_int),
                       ("bitmap_unit", ctypes.c_int), ("bitmap_bit_order", ctypes.c_int), ("bitmap_pad", ctypes.c_int),
                       ("depth", ctypes.c_int), ("bytes_per_line", ctypes.c_int), ("bits_per_pixel", ctypes.c_int),
                       ("red_mask", ctypes.c_ulong), ("green_mask", ctypes.c_ulong), ("blue_mask", ctypes.c_ulong),
                       ("obdata", ctypes.c_void_p), ("f", _XImageFuncs)]

    class XWindowAttributes(ctypes.Structure):
        _fields_ = [("x", ctypes.c_int), ("y", ctypes.c_int), ("width", ctypes.c_int), ("height", ctypes.c_int),
                    ("border_width", ctypes.c_int), ("depth", ctypes.c_int), ("visual", ctypes.c_void_p),
                    ("root", Window), ("class", ctypes.c_int), ("bit_gravity", ctypes.c_int),
                    ("win_gravity", ctypes.c_int), ("backing_store", ctypes.c_int), ("backing_planes", ctypes.c_ulong),
                    ("backing_pixel", ctypes.c_ulong), ("save_under", ctypes.c_int), ("colormap", ctypes.c_ulong),
                    ("map_installed", ctypes.c_int), ("map_state", ctypes.c_int), ("all_event_masks", ctypes.c_long),
                    ("your_event_mask", ctypes.c_long), ("do_not_propagate_mask", ctypes.c_long),
                    ("override_redirect", ctypes.c_int), ("screen", ctypes.c_void_p)]

    class _ClientData(ctypes.Union):
        _fields_ = [("b", ctypes.c_char * 20), ("s", ctypes.c_short * 10), ("l", ctypes.c_long * 5)]

    class XClientMessageEvent(ctypes.Structure):
        _fields_ = [("type", ctypes.c_int), ("serial", ctypes.c_ulong), ("send_event", ctypes.c_int),
                    ("display", ctypes.c_void_p), ("window", Window), ("message_type", Atom), ("format", ctypes.c_int),
                    ("data", _ClientData)]

    class XEvent(ctypes.Union):
        _fields_ = [("type", ctypes.c_int), ("xclient", XClientMessageEvent), ("pad", ctypes.c_long * 24)]

    class XRRMonitorInfo(ctypes.Structure):
        _fields_ = [("name", Atom), ("primary", ctypes.c_int), ("automatic", ctypes.c_int), ("noutput", ctypes.c_int),
                    ("x", ctypes.c_int), ("y", ctypes.c_int), ("width", ctypes.c_int), ("height", ctypes.c_int),
                    ("mwidth", ctypes.c_int), ("mheight", ctypes.c_int), ("outputs", ctypes.c_void_p)]

    _x11.XOpenDisplay.restype = ctypes.c_void_p
    _x11.XOpenDisplay.argtypes = (ctypes.c_char_p,)
    _x11.XCloseDisplay.argtypes = (ctypes.c_void_p,)
    _x11.XDefaultRootWindow.restype = Window
    _x11.XDefaultRootWindow.argtypes = (ctypes.c_void_p,)
    _x11.XDefaultScreen.argtypes = (ctypes.c_void_p,)
    _x11.XDisplayWidth.argtypes = (ctypes.c_void_p, ctypes.c_int)
    _x11.XDisplayHeight.argtypes = (ctypes.c_void_p, ctypes.c_int)
    _x11.XGetImage.restype = ctypes.POINTER(XImage)
    _x11.XGetImage.argtypes = (ctypes.c_void_p, Window, ctypes.c_int, ctypes.c_int, ctypes.c_uint, ctypes.c_uint,
                               ctypes.c_ulong, ctypes.c_int)
    _x11.XQueryPointer.argtypes = (ctypes.c_void_p, Window, ctypes.POINTER(Window), ctypes.POINTER(Window),
                                   ctypes.POINTER(ctypes.c_int), ctypes.POINTER(ctypes.c_int),
                                   ctypes.POINTER(ctypes.c_int), ctypes.POINTER(ctypes.c_int),
                                   ctypes.POINTER(ctypes.c_uint))
    _x11.XQueryKeymap.argtypes = (ctypes.c_void_p, ctypes.c_char * 32)
    _x11.XFlush.argtypes = (ctypes.c_void_p,)
    _x11.XSync.argtypes = (ctypes.c_void_p, ctypes.c_int)
    _x11.XStringToKeysym.restype = KeySym
    _x11.XStringToKeysym.argtypes = (ctypes.c_char_p,)
    _x11.XKeysymToKeycode.restype = ctypes.c_ubyte
    _x11.XKeysymToKeycode.argtypes = (ctypes.c_void_p, KeySym)
    _x11.XDisplayKeycodes.argtypes = (ctypes.c_void_p, ctypes.POINTER(ctypes.c_int), ctypes.POINTER(ctypes.c_int))
    _x11.XGetKeyboardMapping.restype = ctypes.POINTER(KeySym)
    _x11.XGetKeyboardMapping.argtypes = (ctypes.c_void_p, ctypes.c_ubyte, ctypes.c_int, ctypes.POINTER(ctypes.c_int))
    _x11.XChangeKeyboardMapping.argtypes = (ctypes.c_void_p, ctypes.c_int, ctypes.c_int, ctypes.POINTER(KeySym),
                                            ctypes.c_int)
    _x11.XFree.argtypes = (ctypes.c_void_p,)
    _x11.XInternAtom.restype = Atom
    _x11.XInternAtom.argtypes = (ctypes.c_void_p, ctypes.c_char_p, ctypes.c_int)
    _x11.XGetWindowProperty.argtypes = (ctypes.c_void_p, Window, Atom, ctypes.c_long, ctypes.c_long, ctypes.c_int,
                                        Atom, ctypes.POINTER(Atom), ctypes.POINTER(ctypes.c_int),
                                        ctypes.POINTER(ctypes.c_ulong), ctypes.POINTER(ctypes.c_ulong),
                                        ctypes.POINTER(ctypes.c_void_p))
    _x11.XGetWindowAttributes.argtypes = (ctypes.c_void_p, Window, ctypes.POINTER(XWindowAttributes))
    _x11.XTranslateCoordinates.argtypes = (ctypes.c_void_p, Window, Window, ctypes.c_int, ctypes.c_int,
                                           ctypes.POINTER(ctypes.c_int), ctypes.POINTER(ctypes.c_int),
                                           ctypes.POINTER(Window))
    _x11.XSendEvent.argtypes = (ctypes.c_void_p, Window, ctypes.c_int, ctypes.c_long, ctypes.POINTER(XEvent))
    _x11.XIconifyWindow.argtypes = (ctypes.c_void_p, Window, ctypes.c_int)
    _x11.XSetErrorHandler.restype = ctypes.c_void_p
    _xtst.XTestFakeMotionEvent.argtypes = (ctypes.c_void_p, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_ulong)
    _xtst.XTestFakeButtonEvent.argtypes = (ctypes.c_void_p, ctypes.c_uint, ctypes.c_int, ctypes.c_ulong)
    _xtst.XTestFakeKeyEvent.argtypes = (ctypes.c_void_p, ctypes.c_uint, ctypes.c_int, ctypes.c_ulong)
    if _xrandr is not None:
        try:
            _xrandr.XRRGetMonitors.restype = ctypes.POINTER(XRRMonitorInfo)
            _xrandr.XRRGetMonitors.argtypes = (ctypes.c_void_p, Window, ctypes.c_int, ctypes.POINTER(ctypes.c_int))
            _xrandr.XRRFreeMonitors.argtypes = (ctypes.c_void_p,)
        except AttributeError:   # RandR 1.5 이전
            _xrandr = None

    # X 오류(닫힌 창의 속성 읽기 등)로 프로세스가 끝나지 않게 무시하는 오류 처리기 — 처음 연결할 때 건다
    _ERROR_HANDLER = ctypes.CFUNCTYPE(ctypes.c_int, ctypes.c_void_p, ctypes.c_void_p)(lambda d, e: 0)
_handler_set = False


class _Conn:
    """스레드 하나의 X 연결."""

    def __init__(self):
        global _handler_set
        if not _handler_set:
            _x11.XSetErrorHandler(_ERROR_HANDLER)
            _handler_set = True
        self.dpy = _x11.XOpenDisplay(None)
        if not self.dpy:
            raise OSError("X 화면에 연결하지 못했습니다(DISPLAY 확인).")
        self.root = _x11.XDefaultRootWindow(self.dpy)
        self.atoms = {}

    def atom(self, name):
        if name not in self.atoms:
            self.atoms[name] = _x11.XInternAtom(self.dpy, name.encode(), 0)
        return self.atoms[name]

    def close(self):
        if self.dpy:
            _x11.XCloseDisplay(self.dpy)
            self.dpy = None

    def prop(self, win, name, kind=0):
        """창 속성 → (형식 비트, 항목 수, 바이트). 없으면 None. kind 0 = AnyPropertyType."""
        actual, fmt, n, after, data = Atom(), ctypes.c_int(), ctypes.c_ulong(), ctypes.c_ulong(), ctypes.c_void_p()
        if _x11.XGetWindowProperty(self.dpy, win, self.atom(name), 0, 1 << 16, 0, kind, ctypes.byref(actual),
                                   ctypes.byref(fmt), ctypes.byref(n), ctypes.byref(after), ctypes.byref(data)) != 0:
            return None
        if not data.value:
            return None
        try:
            if not n.value:
                return None
            item = {8: 1, 16: ctypes.sizeof(ctypes.c_short), 32: ctypes.sizeof(ctypes.c_long)}.get(fmt.value, 1)
            return fmt.value, n.value, ctypes.string_at(data.value, n.value * item)
        finally:
            _x11.XFree(data)

    def longs(self, win, name):
        got = self.prop(win, name)
        if not got or got[0] != 32:
            return []
        arr = (ctypes.c_ulong * got[1]).from_buffer_copy(got[2])
        return list(arr)

    def text(self, win):
        for name in ("_NET_WM_NAME", "WM_NAME"):
            got = self.prop(win, name)
            if got and got[0] == 8:
                return got[2].decode("utf-8", "replace").strip("\x00")
        return ""


class X11Desktop:
    """desktop_agent.DesktopAgent가 쓰는 Linux X11 백엔드. 좌표는 X 루트 창의 픽셀."""

    name = "Linux"

    def __init__(self):
        if not SUPPORTED:
            raise RuntimeError(UNAVAILABLE or "X11을 쓸 수 없습니다.")
        self._local = threading.local()
        self._watch_stop = threading.Event()
        self._watch = None
        self._hidden = []
        self._scratch = None          # 글자 입력에 잠깐 빌려 쓰는 빈 키 코드
        self._ours_at = 0.0           # 우리가 마지막으로 입력을 넣은 때(사용자 개입 감지에서 빼려고)
        self._ours_pos = None
        self._ours_keys = set()
        self.conn()   # 지금 연결되는지 확인

    def conn(self):
        c = getattr(self._local, "conn", None)
        if c is None or not c.dpy:
            c = self._local.conn = _Conn()
        return c

    # ---- 화면 ----

    def screen_size(self):
        c = self.conn()
        scr = _x11.XDefaultScreen(c.dpy)
        return _x11.XDisplayWidth(c.dpy, scr), _x11.XDisplayHeight(c.dpy, scr)

    def monitors(self):
        c = self.conn()
        found = []
        if _xrandr is not None:
            n = ctypes.c_int()
            mons = _xrandr.XRRGetMonitors(c.dpy, c.root, 1, ctypes.byref(n))
            if mons:
                try:
                    for i in range(n.value):
                        m = mons[i]
                        found.append({"left": m.x, "top": m.y, "right": m.x + m.width, "bottom": m.y + m.height,
                                      "primary": bool(m.primary)})
                finally:
                    _xrandr.XRRFreeMonitors(mons)
        if not found:
            w, h = self.screen_size()
            found = [{"left": 0, "top": 0, "right": w, "bottom": h, "primary": True}]
        if not any(m["primary"] for m in found):
            found[0]["primary"] = True
        found.sort(key=lambda m: (not m["primary"], m["left"], m["top"]))
        return found

    def capture_raw(self, width, height, rect=None):
        """화면(rect, 없으면 전체)을 width×height BGRA로."""
        from PIL import Image

        c = self.conn()
        if rect:
            x, y, w, h = rect[0], rect[1], rect[2] - rect[0], rect[3] - rect[1]
        else:
            (w, h), x, y = self.screen_size(), 0, 0
        img = _x11.XGetImage(c.dpy, c.root, int(x), int(y), int(w), int(h), AllPlanes, ZPixmap)
        if not img:
            raise OSError("화면을 캡처하지 못했습니다(XGetImage).")
        try:
            im = img.contents
            if im.bits_per_pixel != 32:
                raise OSError(f"지원하지 않는 화면 형식입니다({im.bits_per_pixel}비트).")
            data = ctypes.string_at(im.data, im.bytes_per_line * im.height)
            pic = Image.frombuffer("RGB", (im.width, im.height), data, "raw", "BGRX", im.bytes_per_line, 1)
        finally:
            img.contents.f.destroy_image(img)
        if pic.size != (width, height):
            pic = pic.resize((int(width), int(height)), Image.BILINEAR)
        return pic.convert("RGBA").tobytes("raw", "BGRA")

    def capture(self, width, height, rect=None):
        import desktop_win
        return desktop_win.png_rgb(width, height, desktop_win.bgra_to_rgb(self.capture_raw(width, height, rect)))

    # ---- 마우스 ----

    def cursor(self, conn=None):
        c = conn or self.conn()
        root, child = Window(), Window()
        rx, ry, wx, wy, mask = ctypes.c_int(), ctypes.c_int(), ctypes.c_int(), ctypes.c_int(), ctypes.c_uint()
        _x11.XQueryPointer(c.dpy, c.root, ctypes.byref(root), ctypes.byref(child), ctypes.byref(rx), ctypes.byref(ry),
                           ctypes.byref(wx), ctypes.byref(wy), ctypes.byref(mask))
        return rx.value, ry.value, mask.value

    def _mark(self, pos=None):
        self._ours_at = time.monotonic()
        if pos is not None:
            self._ours_pos = pos

    def move(self, x, y):
        c = self.conn()
        _xtst.XTestFakeMotionEvent(c.dpy, -1, int(x), int(y), 0)
        _x11.XFlush(c.dpy)
        self._mark((int(x), int(y)))

    def button(self, button, down):
        c = self.conn()
        _xtst.XTestFakeButtonEvent(c.dpy, {"left": 1, "middle": 2, "right": 3}[button], 1 if down else 0, 0)
        _x11.XFlush(c.dpy)
        self._mark()

    def click(self, x, y, button="left", count=1):
        self.move(x, y)
        time.sleep(0.03)
        for i in range(count):
            self.button(button, True)
            self.button(button, False)
            if i + 1 < count:
                time.sleep(0.06)

    def scroll(self, x, y, dy=0, dx=0):
        """dy>0이면 아래로, dx>0이면 오른쪽으로(칸 수). X에서는 휠이 버튼 4·5·6·7이다."""
        self.move(x, y)
        time.sleep(0.03)
        c = self.conn()
        for amount, (neg, pos) in ((dy, (4, 5)), (dx, (6, 7))):
            for _ in range(abs(int(amount))):
                b = pos if amount > 0 else neg
                _xtst.XTestFakeButtonEvent(c.dpy, b, 1, 0)
                _xtst.XTestFakeButtonEvent(c.dpy, b, 0, 0)
        _x11.XFlush(c.dpy)
        self._mark()

    # ---- 키보드 ----

    def parse_keys(self, keys):
        return parse_keys(keys)

    def _keycode(self, keysym_name):
        c = self.conn()
        ks = _x11.XStringToKeysym(keysym_name.encode())
        kc = _x11.XKeysymToKeycode(c.dpy, ks) if ks else 0
        if not kc:
            raise OSError(f"이 자판에 '{keysym_name}' 키가 없습니다.")
        return kc

    def _key(self, kc, down):
        c = self.conn()
        _xtst.XTestFakeKeyEvent(c.dpy, int(kc), 1 if down else 0, 0)
        (self._ours_keys.add if down else self._ours_keys.discard)(int(kc))
        self._mark()

    def press(self, combo):
        codes = [self._keycode(name) for name in combo]
        for kc in codes:
            self._key(kc, True)
        for kc in reversed(codes):
            self._key(kc, False)
        _x11.XFlush(self.conn().dpy)
        self._mark()

    def _spare(self):
        """키심이 붙지 않은 키 코드 하나(글자 입력용)."""
        if self._scratch:
            return self._scratch
        c = self.conn()
        lo, hi = ctypes.c_int(), ctypes.c_int()
        _x11.XDisplayKeycodes(c.dpy, ctypes.byref(lo), ctypes.byref(hi))
        per = ctypes.c_int()
        count = hi.value - lo.value + 1
        table = _x11.XGetKeyboardMapping(c.dpy, lo.value, count, ctypes.byref(per))
        try:
            for i in range(count - 1, -1, -1):   # 위쪽(잘 안 쓰는) 키 코드부터
                if all(table[i * per.value + j] == 0 for j in range(per.value)):
                    self._scratch = lo.value + i
                    return self._scratch
        finally:
            _x11.XFree(table)
        raise OSError("글자를 넣을 빈 키 코드가 없습니다.")

    def type_text(self, text):
        c = self.conn()
        for ch in str(text).replace("\r\n", "\n"):
            if ch == "\n":
                self.press(["Return"])
            elif ch == "\t":
                self.press(["Tab"])
            else:
                kc = self._spare()
                syms = (KeySym * 2)(char_keysym(ch), char_keysym(ch))
                _x11.XChangeKeyboardMapping(c.dpy, kc, 2, syms, 1)
                _x11.XSync(c.dpy, 0)
                self._key(kc, True)
                self._key(kc, False)
                _x11.XSync(c.dpy, 0)
            time.sleep(0.006)
        if self._scratch:   # 빌린 키 코드를 비워 둔다
            _x11.XChangeKeyboardMapping(c.dpy, self._scratch, 2, (KeySym * 2)(0, 0), 1)
            _x11.XFlush(c.dpy)

    # ---- 창 ----

    def _client_list(self, c):
        return [w for w in reversed(c.longs(c.root, "_NET_CLIENT_LIST_STACKING") or c.longs(c.root, "_NET_CLIENT_LIST"))]

    def window_rect(self, win, conn=None):
        c = conn or self.conn()
        attrs = XWindowAttributes()
        if not _x11.XGetWindowAttributes(c.dpy, Window(int(win)), ctypes.byref(attrs)):
            return None
        x, y, child = ctypes.c_int(), ctypes.c_int(), Window()
        _x11.XTranslateCoordinates(c.dpy, Window(int(win)), c.root, 0, 0, ctypes.byref(x), ctypes.byref(y),
                                   ctypes.byref(child))
        return x.value, y.value, x.value + attrs.width, y.value + attrs.height

    def window_info(self, win):
        c = self.conn()
        if not win:
            return {"id": 0, "title": "", "app": "", "pid": 0}
        pid = (c.longs(int(win), "_NET_WM_PID") or [0])[0]
        app = ""
        got = c.prop(int(win), "WM_CLASS")
        if got and got[0] == 8:
            parts = [p for p in got[2].split(b"\x00") if p]
            app = parts[-1].decode("utf-8", "replace").lower() if parts else ""
        if pid and not app:
            try:
                with open(f"/proc/{pid}/comm", encoding="utf-8") as f:
                    app = f.read().strip()
            except OSError:
                pass
        return {"id": int(win), "title": c.text(int(win)), "app": app, "pid": int(pid)}

    def windows(self, own=False):
        c = self.conn()
        active = self.foreground()
        out = []
        hidden_atom = c.atom("_NET_WM_STATE_HIDDEN")
        for win in self._client_list(c):
            info = self.window_info(win)
            if not info["title"]:
                continue
            if info["pid"] == os.getpid() and not own:
                continue
            states = c.longs(win, "_NET_WM_STATE")
            out.append({**info, "minimized": hidden_atom in states, "active": win == active})
        return out

    def foreground(self):
        c = self.conn()
        got = c.longs(c.root, "_NET_ACTIVE_WINDOW")
        return int(got[0]) if got else 0

    def window_at(self, x, y):
        for w in self.windows(own=True):
            if w["minimized"]:
                continue
            r = self.window_rect(w["id"])
            if r and r[0] <= x < r[2] and r[1] <= y < r[3]:
                return w["id"]
        return 0

    def _activate(self, c, win):
        ev = XEvent()
        ev.xclient.type = ClientMessage
        ev.xclient.send_event = 1
        ev.xclient.window = Window(int(win))
        ev.xclient.message_type = c.atom("_NET_ACTIVE_WINDOW")
        ev.xclient.format = 32
        ev.xclient.data.l[0] = 2   # 요청한 쪽: 사용자 대신 움직이는 도구(pager)
        ev.xclient.data.l[1] = 0
        _x11.XSendEvent(c.dpy, c.root, 0, SubstructureRedirectMask | SubstructureNotifyMask, ctypes.byref(ev))
        _x11.XFlush(c.dpy)

    def focus(self, win):
        c = self.conn()
        if self.window_info(win)["pid"] == os.getpid():
            raise OSError("POSCHAT 창은 조작하지 않습니다.")
        self._activate(c, win)
        time.sleep(0.2)
        return self.foreground() == int(win)

    def blocked_reason(self, x=None, y=None):
        return ""

    def hide_own(self):
        c = self.conn()
        self._hidden = [w["id"] for w in self.windows(own=True) if w["pid"] == os.getpid() and not w["minimized"]]
        scr = _x11.XDefaultScreen(c.dpy)
        for win in self._hidden:
            _x11.XIconifyWindow(c.dpy, Window(win), scr)
        _x11.XFlush(c.dpy)
        if self._hidden:
            time.sleep(0.4)

    def restore_own(self):
        c = self.conn()
        hidden, self._hidden = self._hidden, []
        for win in hidden:
            self._activate(c, win)

    # ---- 비상 정지·사용자 개입 ----

    def start_watch(self, on_stop, on_user=None):
        """Ctrl+Alt+Esc·마우스를 화면 왼쪽 위 모서리로 밀면 on_stop(이유). on_user가 있으면 사람의 입력을 알린다."""
        self.stop_watch()
        self._watch_stop = stop = threading.Event()

        def loop():
            try:
                c = _Conn()
            except OSError:
                return
            try:
                esc = _x11.XKeysymToKeycode(c.dpy, _x11.XStringToKeysym(b"Escape"))
                ctrl = {_x11.XKeysymToKeycode(c.dpy, _x11.XStringToKeysym(n)) for n in (b"Control_L", b"Control_R")}
                alt = {_x11.XKeysymToKeycode(c.dpy, _x11.XStringToKeysym(n)) for n in (b"Alt_L", b"Alt_R")}
                last_pos, last_keys, last_mask, moved, since, fired = None, set(), 0, 0, 0.0, {}

                def fire(kind):
                    now = time.monotonic()
                    if kind != "esc" and now - fired.get(kind, 0.0) < 0.25:
                        return
                    fired[kind] = now
                    if on_user is not None:
                        threading.Thread(target=on_user, args=(kind,), daemon=True).start()

                while not stop.is_set():
                    x, y, mask = self.cursor(c)
                    keymap = (ctypes.c_char * 32)()
                    _x11.XQueryKeymap(c.dpy, keymap)
                    raw = bytes(keymap)
                    down = {i * 8 + b for i in range(32) for b in range(8) if raw[i] >> b & 1}
                    if esc in down and down & ctrl and down & alt:
                        on_stop("사용자가 Ctrl+Alt+Esc로 멈췄습니다.")
                        return
                    if x <= 1 and y <= 1:
                        on_stop("사용자가 마우스를 화면 왼쪽 위 모서리로 밀어 멈췄습니다.")
                        return
                    recent = time.monotonic() - self._ours_at < 0.15
                    # 사람의 키: 새로 눌렸고 우리가 누른 키가 아닌 것
                    for kc in down - last_keys - self._ours_keys:
                        if not recent:
                            fire("esc" if kc == esc else "key")
                    # 사람의 마우스: 우리가 둔 자리가 아닌 곳으로 움직임
                    if last_pos is not None and (x, y) != last_pos and (x, y) != self._ours_pos and not recent:
                        now = time.monotonic()
                        if now - since > 0.3:
                            moved, since = 0, now
                        moved += abs(x - last_pos[0]) + abs(y - last_pos[1])
                        if moved > USER_MOVE_PX:
                            moved = 0
                            fire("mouse")
                    buttons = mask & (Button1Mask | Button2Mask | Button3Mask)
                    if buttons & ~last_mask and not recent:
                        fire("click")
                    last_pos, last_keys, last_mask = (x, y), down, buttons
                    stop.wait(0.05)
            finally:
                c.close()

        self._watch = threading.Thread(target=loop, name="desktop-x11-watch", daemon=True)
        self._watch.start()

    def stop_watch(self):
        self._watch_stop.set()
        self._watch = None


def selfcheck():
    """설치본 시험: X 화면이 있으면 작게 한 번 찍어 보고 창 목록·모니터를 읽는다."""
    if not SUPPORTED:
        return f"OK (X11 없음 — 꺼짐: {UNAVAILABLE})"
    try:
        d = X11Desktop()
        w, h = d.screen_size()
        raw = d.capture_raw(64, 36)
        ok = len(raw) == 64 * 36 * 4 and w > 0 and h > 0
        return f"{'OK' if ok else 'FAIL'} X11 {w}x{h} {len(d.windows())} windows, {len(d.monitors())} monitors"
    except Exception as e:
        return f"FAIL {type(e).__name__}: {e}"
