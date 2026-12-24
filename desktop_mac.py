# SPDX-FileCopyrightText: 2026 Beomjoon Kim
# SPDX-License-Identifier: AGPL-3.0-only
"""2.9.13 3단계: 컴퓨터 조작의 macOS 부분 — 화면 캡처·마우스·키보드·창 목록·비상 정지·사용자 개입 감지·권한.

- 이미 앱에 묶인 pyobjc(Quartz·AppKit·CoreFoundation)만 쓴다(새 의존성 없음). 접근성(AX) 함수는 ctypes로
  ApplicationServices를 부른다.
- 좌표는 macOS 전역 좌표(포인트, 주 디스플레이 왼쪽 위가 0,0). 화면 캡처는 Retina 픽셀이지만 DesktopAgent가 원하는
  크기로 줄이므로 같은 좌표계로 일한다.
- 입력: CGEvent. 우리가 보낸 이벤트에는 kCGEventSourceUserData에 TAG를 붙이고, 듣기 전용 이벤트 탭에서 TAG 없는
  이벤트(사람의 입력)를 알아본다. 글자는 CGEventKeyboardSetUnicodeString으로 20 UTF-16 단위씩(자판·한영 상태와 무관).
- 권한(TCC): '손쉬운 사용'(입력)과 '화면 기록'(캡처)이 필요하다. POSCHAT은 정식 개발자 서명이 없어(ad-hoc 서명)
  업데이트할 때마다 macOS가 예전 허용을 조용히 무효로 만든다 — 켜져 있는데도 안 되면 버전이 바뀐 것을 알아보고
  tccutil로 이 앱의 항목을 지운 뒤 다시 묻는다(shreyvaughn/osmodive(MIT) StalePermissions.swift의 방식을 참고).
- 생각의 출처(코드는 새로 썼다): zicojiao/opendive·nafisfaysal/OpenSkydive·walidboulanouar/freefall(모두 MIT)의 Swift 코드.
"""
import ctypes
import ctypes.util
import os
import subprocess
import sys
import tempfile
import threading
import time

UNAVAILABLE = ""
SUPPORTED = False
if sys.platform == "darwin":
    try:
        import AppKit
        import CoreFoundation
        import Quartz
        SUPPORTED = True
    except Exception as e:   # noqa: BLE001  pyobjc가 없는 소스 실행
        UNAVAILABLE = f"pyobjc(Quartz)를 불러오지 못했습니다: {e}"
else:
    UNAVAILABLE = "macOS가 아닙니다."

TAG = 0x504F5343           # 'POSC'
USER_MOVE_PX = 8
SETTINGS = {"accessibility": "x-apple.systempreferences:com.apple.preference.security?Privacy_Accessibility",
            "screen": "x-apple.systempreferences:com.apple.preference.security?Privacy_ScreenCapture"}

# macOS 가상 키 코드(kVK_*)
KEYCODES = {
    "a": 0, "s": 1, "d": 2, "f": 3, "h": 4, "g": 5, "z": 6, "x": 7, "c": 8, "v": 9, "b": 11, "q": 12, "w": 13, "e": 14,
    "r": 15, "y": 16, "t": 17, "1": 18, "2": 19, "3": 20, "4": 21, "6": 22, "5": 23, "=": 24, "9": 25, "7": 26, "-": 27,
    "8": 28, "0": 29, "]": 30, "o": 31, "u": 32, "[": 33, "i": 34, "p": 35, "enter": 36, "return": 36, "l": 37, "j": 38,
    "'": 39, "k": 40, ";": 41, "\\": 42, ",": 43, "/": 44, "n": 45, "m": 46, ".": 47, "tab": 48, "space": 49, "`": 50,
    "backspace": 51, "esc": 53, "escape": 53, "cmd": 55, "command": 55, "win": 55, "windows": 55, "super": 55,
    "shift": 56, "capslock": 57, "alt": 58, "option": 58, "opt": 58, "ctrl": 59, "control": 59, "fn": 63,
    "volumeup": 72, "volumedown": 73, "volumemute": 74, "f5": 96, "f6": 97, "f7": 98, "f3": 99, "f8": 100, "f9": 101,
    "f11": 103, "f13": 105, "f16": 106, "f14": 107, "f10": 109, "f12": 111, "f15": 113, "help": 114, "insert": 114,
    "home": 115, "pageup": 116, "delete": 117, "del": 117, "f4": 118, "end": 119, "f2": 120, "pagedown": 121, "f1": 122,
    "left": 123, "right": 124, "down": 125, "up": 126, "plus": 24, "minus": 27, "hangul": 104, "hanja": 102,
}
MODIFIER_FLAGS = {55: 1 << 20, 56: 1 << 17, 58: 1 << 19, 59: 1 << 18, 63: 1 << 23}   # cmd·shift·option·control·fn
ROLES = {"AXButton": "button", "AXTextField": "edit", "AXTextArea": "edit", "AXSecureTextField": "password",
         "AXLink": "link", "AXMenuItem": "menuitem", "AXMenuBarItem": "menuitem", "AXCheckBox": "checkbox",
         "AXRadioButton": "radio", "AXPopUpButton": "combobox", "AXComboBox": "combobox", "AXTab": "tabitem",
         "AXRow": "listitem", "AXCell": "dataitem", "AXSlider": "slider", "AXStaticText": "text", "AXImage": "image"}


def parse_keys(keys):
    """'cmd+shift+s' → [키 코드]. 모르는 이름이면 ValueError."""
    names = [k.strip().lower() for k in str(keys or "").replace(" ", "").split("+")]
    if not names or any(not n for n in names):
        raise ValueError("키 이름이 비어 있습니다. 예: cmd+s, cmd+space, enter")
    if len(names) > 5:
        raise ValueError("한 번에 누르는 키는 5개까지입니다.")
    out = []
    for n in names:
        if n not in KEYCODES:
            raise ValueError(f"모르는 키 이름: {n}")
        out.append(KEYCODES[n])
    return out


def utf16_chunks(text, size=20):
    """글을 UTF-16 size 단위 이하로 나눈다(대리 쌍을 가르지 않는다)."""
    chunk, units = "", 0
    for ch in text:
        n = 2 if ord(ch) > 0xFFFF else 1
        if units + n > size and chunk:
            yield chunk
            chunk, units = "", 0
        chunk += ch
        units += n
    if chunk:
        yield chunk


# ---- 접근성(AX)·CoreFoundation: ctypes ----

_ax = _cf = None
if SUPPORTED:
    try:
        _ax = ctypes.CDLL("/System/Library/Frameworks/ApplicationServices.framework/ApplicationServices")
        _cf = ctypes.CDLL("/System/Library/Frameworks/CoreFoundation.framework/CoreFoundation")
        _ax.AXIsProcessTrusted.restype = ctypes.c_bool
        _ax.AXIsProcessTrustedWithOptions.restype = ctypes.c_bool
        _ax.AXIsProcessTrustedWithOptions.argtypes = (ctypes.c_void_p,)
        _ax.AXUIElementCreateSystemWide.restype = ctypes.c_void_p
        _ax.AXUIElementCopyElementAtPosition.restype = ctypes.c_int32
        _ax.AXUIElementCopyElementAtPosition.argtypes = (ctypes.c_void_p, ctypes.c_float, ctypes.c_float,
                                                         ctypes.POINTER(ctypes.c_void_p))
        _ax.AXUIElementCopyAttributeValue.restype = ctypes.c_int32
        _ax.AXUIElementCopyAttributeValue.argtypes = (ctypes.c_void_p, ctypes.c_void_p, ctypes.POINTER(ctypes.c_void_p))
        _ax.AXUIElementSetMessagingTimeout.argtypes = (ctypes.c_void_p, ctypes.c_float)
        _cf.CFStringCreateWithCString.restype = ctypes.c_void_p
        _cf.CFStringCreateWithCString.argtypes = (ctypes.c_void_p, ctypes.c_char_p, ctypes.c_uint32)
        _cf.CFStringGetCString.restype = ctypes.c_bool
        _cf.CFStringGetCString.argtypes = (ctypes.c_void_p, ctypes.c_char_p, ctypes.c_long, ctypes.c_uint32)
        _cf.CFGetTypeID.restype = ctypes.c_ulong
        _cf.CFGetTypeID.argtypes = (ctypes.c_void_p,)
        _cf.CFStringGetTypeID.restype = ctypes.c_ulong
        _cf.CFRelease.argtypes = (ctypes.c_void_p,)
    except (OSError, AttributeError):
        _ax = _cf = None

_UTF8 = 0x08000100
_cfstr_cache = {}


def _cfstr(name):
    if name not in _cfstr_cache:
        _cfstr_cache[name] = _cf.CFStringCreateWithCString(None, name.encode(), _UTF8)
    return _cfstr_cache[name]


def _ax_string(el, attr):
    value = ctypes.c_void_p()
    if _ax.AXUIElementCopyAttributeValue(el, _cfstr(attr), ctypes.byref(value)) != 0 or not value.value:
        return ""
    try:
        if _cf.CFGetTypeID(value) != _cf.CFStringGetTypeID():
            return ""
        buf = ctypes.create_string_buffer(1024)
        return " ".join(buf.value.decode("utf-8", "replace").split()) if _cf.CFStringGetCString(value, buf, 1024, _UTF8) else ""
    finally:
        _cf.CFRelease(value)


def _describe(el):
    role_raw = _ax_string(el, "AXRole")
    password = role_raw == "AXSecureTextField" or _ax_string(el, "AXSubrole") == "AXSecureTextField"
    name = "" if password else (_ax_string(el, "AXTitle") or _ax_string(el, "AXDescription")
                                or _ax_string(el, "AXHelp"))[:120]
    return {"role": "password" if password else ROLES.get(role_raw, role_raw[2:].lower() if role_raw else ""),
            "name": name, "password": password, "rect": None}


def ax_trusted():
    return bool(_ax and _ax.AXIsProcessTrusted())


def screen_allowed():
    try:
        return bool(Quartz.CGPreflightScreenCaptureAccess())
    except AttributeError:   # 10.14 이전: 권한 없음
        return True


class MacDesktop:
    """desktop_agent.DesktopAgent가 쓰는 macOS 백엔드. 좌표는 전역 포인트 좌표."""

    name = "macOS"

    def __init__(self):
        if not SUPPORTED:
            raise RuntimeError(UNAVAILABLE or "macOS 컴퓨터 조작을 쓸 수 없습니다.")
        self._src = Quartz.CGEventSourceCreate(Quartz.kCGEventSourceStatePrivate)
        self._down = None           # 누르고 있는 버튼(끌기 중이면 이동을 끌기 이벤트로)
        self._flags = 0
        self._watch_stop = threading.Event()
        self._watch = None
        self._tap_loop = None
        self._hidden = False

    # ---- 권한 ----

    def permissions(self):
        return {"accessibility": ax_trusted(), "screen": screen_allowed()}

    def check_ready(self):
        """조작을 시작하기 전에: 권한이 없으면 묻고 설정을 열어 주며 안내 문구를 돌려준다(되면 "")."""
        perm = self.permissions()
        if all(perm.values()):
            return ""
        _reset_stale_grants()
        missing = []
        if not perm["accessibility"]:
            missing.append("손쉬운 사용")
            try:
                opts = AppKit.NSDictionary.dictionaryWithObject_forKey_(True, "AXTrustedCheckOptionPrompt")
                import objc
                _ax.AXIsProcessTrustedWithOptions(ctypes.c_void_p(objc.pyobjc_id(opts)))
            except Exception:
                subprocess.Popen(["open", SETTINGS["accessibility"]])
        if not perm["screen"]:
            missing.append("화면 기록")
            try:
                Quartz.CGRequestScreenCaptureAccess()
            except AttributeError:
                pass
            subprocess.Popen(["open", SETTINGS["screen"]])
        return ("macOS에서 컴퓨터 조작을 쓰려면 시스템 설정 → 개인정보 보호 및 보안에서 POSCHAT의 "
                + "·".join(missing) + " 권한을 켜야 합니다. 켠 뒤 POSCHAT을 다시 열고 보내 주세요. "
                "업데이트 뒤 켜져 있는데도 이 안내가 나오면 목록에서 POSCHAT을 빼고(−) 다시 넣어(+) 주세요.")

    # ---- 화면 ----

    def screen_size(self):
        b = Quartz.CGDisplayBounds(Quartz.CGMainDisplayID())
        return int(b.size.width), int(b.size.height)

    def monitors(self):
        main = Quartz.CGMainDisplayID()
        err, ids, count = Quartz.CGGetActiveDisplayList(16, None, None)
        found = []
        for did in (ids or [])[:count]:
            b = Quartz.CGDisplayBounds(did)
            x, y, w, h = int(b.origin.x), int(b.origin.y), int(b.size.width), int(b.size.height)
            found.append({"left": x, "top": y, "right": x + w, "bottom": y + h, "primary": did == main})
        if not found:
            w, h = self.screen_size()
            found = [{"left": 0, "top": 0, "right": w, "bottom": h, "primary": True}]
        found.sort(key=lambda m: (not m["primary"], m["left"], m["top"]))
        return found

    def _grab(self, rect):
        """rect(포인트) 영역 → PIL 이미지. CGWindowListCreateImage가 없으면(최신 macOS) screencapture 명령으로."""
        from PIL import Image

        x, y, w, h = rect[0], rect[1], rect[2] - rect[0], rect[3] - rect[1]
        img = None
        try:
            img = Quartz.CGWindowListCreateImage(Quartz.CGRectMake(x, y, w, h), Quartz.kCGWindowListOptionOnScreenOnly,
                                                 Quartz.kCGNullWindowID, Quartz.kCGWindowImageDefault)
        except Exception:   # noqa: BLE001  macOS 15 SDK에서 빠진 함수
            img = None
        if img is not None:
            iw, ih = Quartz.CGImageGetWidth(img), Quartz.CGImageGetHeight(img)
            bpr = Quartz.CGImageGetBytesPerRow(img)
            if Quartz.CGImageGetBitsPerPixel(img) == 32 and iw and ih:
                data = bytes(Quartz.CGDataProviderCopyData(Quartz.CGImageGetDataProvider(img)))
                return Image.frombuffer("RGBA", (iw, ih), data, "raw", "BGRA", bpr, 1)
        fd, path = tempfile.mkstemp(suffix=".png")
        os.close(fd)
        try:
            subprocess.run(["screencapture", "-x", "-t", "png", "-R", f"{x},{y},{w},{h}", path],
                           check=True, timeout=15, capture_output=True)
            with Image.open(path) as pic:
                return pic.convert("RGBA")
        except (OSError, subprocess.SubprocessError) as e:
            raise OSError(f"화면을 캡처하지 못했습니다. '화면 기록' 권한을 확인하세요({e}).")
        finally:
            try:
                os.unlink(path)
            except OSError:
                pass

    def capture_raw(self, width, height, rect=None):
        from PIL import Image

        if rect is None:
            w, h = self.screen_size()
            rect = (0, 0, w, h)
        pic = self._grab(rect)
        if pic.size != (width, height):
            pic = pic.resize((int(width), int(height)), Image.BILINEAR)
        return pic.convert("RGBA").tobytes("raw", "BGRA")

    def capture(self, width, height, rect=None):
        import desktop_win
        return desktop_win.png_rgb(width, height, desktop_win.bgra_to_rgb(self.capture_raw(width, height, rect)))

    # ---- 마우스 ----

    def cursor(self):
        p = Quartz.CGEventGetLocation(Quartz.CGEventCreate(None))
        return int(p.x), int(p.y)

    def _post(self, ev):
        Quartz.CGEventSetIntegerValueField(ev, Quartz.kCGEventSourceUserData, TAG)
        Quartz.CGEventPost(Quartz.kCGHIDEventTap, ev)

    def move(self, x, y):
        kinds = {None: Quartz.kCGEventMouseMoved, "left": Quartz.kCGEventLeftMouseDragged,
                 "right": Quartz.kCGEventRightMouseDragged, "middle": Quartz.kCGEventOtherMouseDragged}
        btn = {"left": Quartz.kCGMouseButtonLeft, "right": Quartz.kCGMouseButtonRight,
               "middle": Quartz.kCGMouseButtonCenter}.get(self._down, Quartz.kCGMouseButtonLeft)
        self._post(Quartz.CGEventCreateMouseEvent(self._src, kinds[self._down], (float(x), float(y)), btn))

    def _button_event(self, button, down, count=1):
        kinds = {"left": (Quartz.kCGEventLeftMouseDown, Quartz.kCGEventLeftMouseUp, Quartz.kCGMouseButtonLeft),
                 "right": (Quartz.kCGEventRightMouseDown, Quartz.kCGEventRightMouseUp, Quartz.kCGMouseButtonRight),
                 "middle": (Quartz.kCGEventOtherMouseDown, Quartz.kCGEventOtherMouseUp, Quartz.kCGMouseButtonCenter)}
        d, u, b = kinds[button]
        x, y = self.cursor()
        ev = Quartz.CGEventCreateMouseEvent(self._src, d if down else u, (float(x), float(y)), b)
        Quartz.CGEventSetIntegerValueField(ev, Quartz.kCGMouseEventClickState, int(count))
        self._post(ev)

    def button(self, button, down):
        self._button_event(button, down)
        self._down = button if down else None

    def click(self, x, y, button="left", count=1):
        self.move(x, y)
        time.sleep(0.03)
        for i in range(count):
            self._button_event(button, True, i + 1)
            self._button_event(button, False, i + 1)
            if i + 1 < count:
                time.sleep(0.06)

    def scroll(self, x, y, dy=0, dx=0):
        """dy>0이면 아래로, dx>0이면 오른쪽으로(칸 수)."""
        self.move(x, y)
        time.sleep(0.03)
        ev = Quartz.CGEventCreateScrollWheelEvent(self._src, Quartz.kCGScrollEventUnitLine, 2, -int(dy), -int(dx))
        self._post(ev)

    # ---- 키보드 ----

    def parse_keys(self, keys):
        return parse_keys(keys)

    def _key(self, code, down):
        ev = Quartz.CGEventCreateKeyboardEvent(self._src, int(code), bool(down))
        if code in MODIFIER_FLAGS:
            self._flags = (self._flags | MODIFIER_FLAGS[code]) if down else (self._flags & ~MODIFIER_FLAGS[code])
        Quartz.CGEventSetFlags(ev, self._flags)
        self._post(ev)

    def press(self, combo):
        for code in combo:
            self._key(code, True)
        for code in reversed(combo):
            self._key(code, False)
        self._flags = 0

    def type_text(self, text):
        """줄바꿈은 Return, 탭은 Tab, 나머지는 유니코드 글자로(20 UTF-16 단위씩)."""
        for line_no, line in enumerate(str(text).replace("\r\n", "\n").split("\n")):
            if line_no:
                self.press([KEYCODES["return"]])
            for part_no, part in enumerate(line.split("\t")):
                if part_no:
                    self.press([KEYCODES["tab"]])
                for chunk in utf16_chunks(part):
                    for down in (True, False):
                        ev = Quartz.CGEventCreateKeyboardEvent(self._src, 0, down)
                        Quartz.CGEventSetFlags(ev, 0)
                        Quartz.CGEventKeyboardSetUnicodeString(ev, len(chunk.encode("utf-16-le")) // 2, chunk)
                        self._post(ev)
                    time.sleep(0.01)

    # ---- 창 ----

    def _list(self):
        opts = Quartz.kCGWindowListOptionOnScreenOnly | Quartz.kCGWindowListExcludeDesktopElements
        out = []
        for w in Quartz.CGWindowListCopyWindowInfo(opts, Quartz.kCGNullWindowID) or []:
            if int(w.get("kCGWindowLayer", 0)) != 0:
                continue
            b = w.get("kCGWindowBounds") or {}
            out.append({"id": int(w.get("kCGWindowNumber", 0)), "pid": int(w.get("kCGWindowOwnerPID", 0)),
                        "app": str(w.get("kCGWindowOwnerName") or ""), "title": str(w.get("kCGWindowName") or ""),
                        "rect": (int(b.get("X", 0)), int(b.get("Y", 0)), int(b.get("X", 0)) + int(b.get("Width", 0)),
                                 int(b.get("Y", 0)) + int(b.get("Height", 0)))})
        return out

    def windows(self, own=False):
        active = self.foreground()
        out = []
        for w in self._list():
            if w["pid"] == os.getpid() and not own:
                continue
            title = w["title"] or w["app"]   # 화면 기록 권한이 없으면 창 제목이 비어 온다
            if not title:
                continue
            out.append({"id": w["id"], "title": title, "app": w["app"], "pid": w["pid"], "minimized": False,
                        "active": w["id"] == active})
        return out

    def foreground(self):
        app = AppKit.NSWorkspace.sharedWorkspace().frontmostApplication()
        pid = int(app.processIdentifier()) if app is not None else 0
        for w in self._list():
            if w["pid"] == pid:
                return w["id"]
        return 0

    def window_rect(self, win):
        for w in self._list():
            if w["id"] == int(win):
                return w["rect"]
        return None

    def window_at(self, x, y):
        for w in self._list():
            r = w["rect"]
            if r[0] <= x < r[2] and r[1] <= y < r[3]:
                return w["id"]
        return 0

    def window_info(self, win):
        for w in self._list():
            if w["id"] == int(win or 0):
                return {"id": w["id"], "title": w["title"], "app": w["app"], "pid": w["pid"]}
        return {"id": 0, "title": "", "app": "", "pid": 0}

    def focus(self, win):
        info = self.window_info(win)
        if not info["pid"]:
            raise OSError("그 창이 없습니다(닫혔을 수 있습니다).")
        if info["pid"] == os.getpid():
            raise OSError("POSCHAT 창은 조작하지 않습니다.")
        app = AppKit.NSRunningApplication.runningApplicationWithProcessIdentifier_(info["pid"])
        if app is None:
            return False
        app.activateWithOptions_(AppKit.NSApplicationActivateIgnoringOtherApps)
        time.sleep(0.25)
        front = AppKit.NSWorkspace.sharedWorkspace().frontmostApplication()
        return front is not None and int(front.processIdentifier()) == info["pid"]

    def blocked_reason(self, x=None, y=None):
        try:
            session = Quartz.CGSessionCopyCurrentDictionary() or {}
            if session.get("CGSSessionScreenIsLocked"):
                return "화면이 잠겨 있어 조작할 수 없습니다. done으로 사용자에게 맡기세요."
        except Exception:   # noqa: BLE001
            pass
        if not ax_trusted():
            return "macOS '손쉬운 사용' 권한이 꺼져 있어 입력할 수 없습니다. done으로 사용자에게 권한을 켜 달라고 하세요."
        return ""

    # ---- 접근성 요소(위험 판정) ----

    def element_at(self, x, y):
        if _ax is None or not ax_trusted():
            return None
        system = _ax.AXUIElementCreateSystemWide()
        el = ctypes.c_void_p()
        try:
            _ax.AXUIElementSetMessagingTimeout(system, ctypes.c_float(0.5))
            if _ax.AXUIElementCopyElementAtPosition(system, float(x), float(y), ctypes.byref(el)) != 0 or not el.value:
                return None
            return _describe(el)
        finally:
            if el.value:
                _cf.CFRelease(el)
            _cf.CFRelease(ctypes.c_void_p(system))

    def focused_element(self):
        if _ax is None or not ax_trusted():
            return None
        system = _ax.AXUIElementCreateSystemWide()
        el = ctypes.c_void_p()
        try:
            _ax.AXUIElementSetMessagingTimeout(system, ctypes.c_float(0.5))
            if _ax.AXUIElementCopyAttributeValue(system, _cfstr("AXFocusedUIElement"), ctypes.byref(el)) != 0 or not el.value:
                return None
            return _describe(el)
        finally:
            if el.value:
                _cf.CFRelease(el)
            _cf.CFRelease(ctypes.c_void_p(system))

    # ---- POSCHAT 창 숨기기 ----

    def hide_own(self):
        app = AppKit.NSApplication.sharedApplication()
        if not app.isHidden():
            app.performSelectorOnMainThread_withObject_waitUntilDone_("hide:", None, True)
            self._hidden = True
            time.sleep(0.4)

    def restore_own(self):
        if self._hidden:
            app = AppKit.NSApplication.sharedApplication()
            app.performSelectorOnMainThread_withObject_waitUntilDone_("unhide:", None, True)
            app.performSelectorOnMainThread_withObject_waitUntilDone_("activateIgnoringOtherApps:", True, False)
            self._hidden = False

    # ---- 비상 정지·사용자 개입 ----

    def start_watch(self, on_stop, on_user=None):
        """Ctrl+Option+Esc·마우스를 화면 왼쪽 위 모서리로 밀면 on_stop(이유). on_user가 있으면 사람의 입력을 알린다
        (듣기 전용 이벤트 탭 — '손쉬운 사용' 권한이 있어야 걸린다)."""
        self.stop_watch()
        self._watch_stop = stop = threading.Event()
        hid = Quartz.kCGEventSourceStateHIDSystemState
        ctrl_opt = MODIFIER_FLAGS[59] | MODIFIER_FLAGS[58]

        def poll():
            while not stop.is_set():
                try:
                    flags = Quartz.CGEventSourceFlagsState(hid)
                    if (flags & ctrl_opt) == ctrl_opt and Quartz.CGEventSourceKeyState(hid, KEYCODES["esc"]):
                        on_stop("사용자가 Ctrl+Option+Esc로 멈췄습니다.")
                        return
                    x, y = self.cursor()
                    if x <= 1 and y <= 1:
                        on_stop("사용자가 마우스를 화면 왼쪽 위 모서리로 밀어 멈췄습니다.")
                        return
                except Exception:   # noqa: BLE001
                    pass
                stop.wait(0.03)

        self._watch = threading.Thread(target=poll, name="desktop-mac-stop", daemon=True)
        self._watch.start()
        if on_user is not None:
            threading.Thread(target=self._tap, args=(on_user, stop), name="desktop-mac-tap", daemon=True).start()

    def _tap(self, on_user, stop):
        state = {"moved": 0.0, "since": 0.0, "fired": {}}

        def fire(kind):
            now = time.monotonic()
            if kind != "esc" and now - state["fired"].get(kind, 0.0) < 0.25:
                return
            state["fired"][kind] = now
            threading.Thread(target=on_user, args=(kind,), daemon=True).start()

        def callback(proxy, kind, event, refcon):
            try:
                if Quartz.CGEventGetIntegerValueField(event, Quartz.kCGEventSourceUserData) != TAG:
                    if kind in (Quartz.kCGEventMouseMoved, Quartz.kCGEventLeftMouseDragged):
                        now = time.monotonic()
                        if now - state["since"] > 0.3:
                            state["moved"], state["since"] = 0.0, now
                        state["moved"] += abs(Quartz.CGEventGetIntegerValueField(event, Quartz.kCGMouseEventDeltaX)) + \
                            abs(Quartz.CGEventGetIntegerValueField(event, Quartz.kCGMouseEventDeltaY))
                        if state["moved"] > USER_MOVE_PX:
                            state["moved"] = 0.0
                            fire("mouse")
                    elif kind == Quartz.kCGEventKeyDown:
                        code = Quartz.CGEventGetIntegerValueField(event, Quartz.kCGKeyboardEventKeycode)
                        fire("esc" if code == KEYCODES["esc"] else "key")
                    elif kind in (Quartz.kCGEventLeftMouseDown, Quartz.kCGEventRightMouseDown, Quartz.kCGEventScrollWheel):
                        fire("click")
            except Exception:   # noqa: BLE001
                pass
            return event

        mask = 0
        for k in (Quartz.kCGEventMouseMoved, Quartz.kCGEventLeftMouseDragged, Quartz.kCGEventKeyDown,
                  Quartz.kCGEventLeftMouseDown, Quartz.kCGEventRightMouseDown, Quartz.kCGEventScrollWheel):
            mask |= 1 << k
        tap = Quartz.CGEventTapCreate(Quartz.kCGSessionEventTap, Quartz.kCGHeadInsertEventTap,
                                      Quartz.kCGEventTapOptionListenOnly, mask, callback, None)
        if tap is None:   # 권한이 없으면 감지 없이(비상 정지는 그대로)
            return
        source = CoreFoundation.CFMachPortCreateRunLoopSource(None, tap, 0)
        loop = CoreFoundation.CFRunLoopGetCurrent()
        CoreFoundation.CFRunLoopAddSource(loop, source, CoreFoundation.kCFRunLoopCommonModes)
        Quartz.CGEventTapEnable(tap, True)
        self._tap_loop = loop
        while not stop.is_set():
            CoreFoundation.CFRunLoopRunInMode(CoreFoundation.kCFRunLoopDefaultMode, 0.2, False)
        Quartz.CGEventTapEnable(tap, False)
        CoreFoundation.CFRunLoopRemoveSource(loop, source, CoreFoundation.kCFRunLoopCommonModes)
        self._tap_loop = None

    def stop_watch(self):
        self._watch_stop.set()
        self._watch = None


def _marker():
    base = os.path.expanduser("~/Library/Application Support/PostechChat")
    return os.path.join(base, "desktop-permission-version.txt")


def _reset_stale_grants():
    """ad-hoc 서명 앱은 업데이트하면 예전 허용이 조용히 무효가 된다. 설치본이 새 버전으로 처음 권한을 물을 때
    이 앱의 손쉬운 사용·화면 기록 항목을 지워(tccutil reset) 목록에 '켜짐'으로 남은 낡은 항목을 없애고 다시 묻게 한다."""
    if not getattr(sys, "frozen", False):
        return False
    try:
        from version import APP_VERSION
        path = _marker()
        try:
            with open(path, encoding="utf-8") as f:
                if f.read().strip() == APP_VERSION:
                    return False
        except OSError:
            pass
        bundle = AppKit.NSBundle.mainBundle().bundleIdentifier()
        if not bundle:
            return False
        for service in ("Accessibility", "ScreenCapture"):
            subprocess.run(["tccutil", "reset", service, str(bundle)], timeout=10, capture_output=True)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w", encoding="utf-8") as f:
            f.write(APP_VERSION)
        return True
    except Exception:   # noqa: BLE001
        return False


def selfcheck():
    """설치본 시험: pyobjc·AX를 불러오고 모니터·창 목록·키 표·권한 상태를 읽는다(권한이 없어도 실패로 보지 않는다)."""
    if not SUPPORTED:
        return f"OK (macOS 조작 꺼짐: {UNAVAILABLE})"
    try:
        d = MacDesktop()
        mons = d.monitors()
        perm = d.permissions()
        wins = len(d.windows())
        keys = parse_keys("cmd+shift+s")
        ok = bool(mons) and keys == [55, 56, 1] and _ax is not None
        return (f"{'OK' if ok else 'FAIL'} macOS {len(mons)} monitors, {wins} windows, "
                f"ax={perm['accessibility']} screen={perm['screen']}")
    except Exception as e:   # noqa: BLE001
        return f"FAIL {type(e).__name__}: {e}"
