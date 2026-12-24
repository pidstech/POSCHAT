# SPDX-FileCopyrightText: 2026 Beomjoon Kim
# SPDX-License-Identifier: AGPL-3.0-only
"""2.9.13 컴퓨터 조작: Windows UI Automation으로 화면 요소(버튼·입력 칸·링크 …)를 읽는다.

- 모델에게 '#4 button "보내기" (812, 640)'처럼 번호 붙은 목록을 주면, 작은 로컬 모델도 좌표를 짐작하지 않고
  요소 번호로 누를 수 있다(desktop_click의 element).
- 위험 동작 판정(desktop_safety)이 누를 곳의 진짜 이름(모델의 말이 아니라)과 비밀번호 칸 여부를 본다.

comtypes 없이 ctypes로 COM 함수 표(vtable)를 직접 부른다(새 의존성 없음). 함수 번호는 Windows SDK의
UIAutomationClient.h 순서이고, icodehq/icode-dive(Apache-2.0) sidecar/internal/desktop/windows/accessibility_windows.go의
방식(캐시 요청 + FindAllBuildCache)을 참고해 파이썬으로 새로 썼다.

안전: 비밀번호 칸은 이름·값을 읽지 않는다. 값(ValuePattern)은 아예 읽지 않는다. 응답하지 않는 프로그램에 묶이지 않게
작업 스레드에서 돌리고 시간이 지나면 빈 결과로 넘어간다. 요소 이름은 화면의 글이라 외부 데이터다.
"""
import ctypes
import sys
import threading

SUPPORTED = sys.platform == "win32"

# IUIAutomation 함수 번호(IUnknown 0~2 다음)
_A_GET_ROOT, _A_FROM_HANDLE, _A_FROM_POINT, _A_FOCUSED = 5, 6, 7, 8
_A_CONTROL_VIEW_CONDITION, _A_CREATE_CACHE_REQUEST = 18, 20
# IUIAutomationElement
_E_FIND_ALL_BUILD_CACHE = 8
_E_CUR_CONTROL_TYPE, _E_CUR_NAME, _E_CUR_IS_PASSWORD, _E_CUR_RECT = 21, 23, 35, 43
_E_CACHED_CONTROL_TYPE, _E_CACHED_NAME, _E_CACHED_ENABLED = 53, 55, 60
_E_CACHED_IS_PASSWORD, _E_CACHED_OFFSCREEN, _E_CACHED_RECT = 67, 70, 75
# IUIAutomationCacheRequest
_C_ADD_PROPERTY, _C_PUT_TREE_FILTER, _C_PUT_ELEMENT_MODE = 3, 9, 11
# IUIAutomationElementArray
_ARR_LENGTH, _ARR_GET = 3, 4
_RELEASE = 2

_PROPS = (30001, 30003, 30005, 30010, 30019, 30022)   # 사각형·종류·이름·사용 가능·비밀번호·화면 밖
TREE_SCOPE_DESCENDANTS = 4
MAX_NODES = 1500          # 아주 큰 트리(웹 페이지)에서 끝없이 돌지 않게
TIMEOUT = 1.5             # 초. 응답하지 않는 프로그램이면 요소 없이 넘어간다
POINT_TIMEOUT = 0.8

ROLES = {50000: "button", 50002: "checkbox", 50003: "combobox", 50004: "edit", 50005: "link", 50007: "listitem",
         50011: "menuitem", 50013: "radio", 50015: "slider", 50016: "spinner", 50018: "tab", 50019: "tabitem",
         50024: "treeitem", 50029: "dataitem", 50031: "splitbutton", 50035: "headeritem", 50006: "image",
         50020: "text", 50030: "document", 50009: "menu", 50010: "menubar", 50021: "toolbar", 50026: "group",
         50032: "window", 50033: "pane", 50025: "custom", 50008: "list", 50023: "tree", 50036: "table",
         50028: "datagrid", 50037: "titlebar", 50034: "header", 50017: "statusbar", 50022: "tooltip"}
# 목록에 넣는(누를 수 있는) 종류
CLICKABLE = {"button", "checkbox", "combobox", "edit", "link", "listitem", "menuitem", "radio", "slider", "spinner",
             "tabitem", "treeitem", "dataitem", "splitbutton", "headeritem"}

if SUPPORTED:
    from ctypes import wintypes

    ole32 = ctypes.WinDLL("ole32")
    oleaut32 = ctypes.WinDLL("oleaut32")
    ole32.CoInitializeEx.argtypes = (ctypes.c_void_p, wintypes.DWORD)
    ole32.CoInitializeEx.restype = ctypes.c_long
    ole32.CoCreateInstance.argtypes = (ctypes.c_void_p, ctypes.c_void_p, wintypes.DWORD, ctypes.c_void_p,
                                       ctypes.POINTER(ctypes.c_void_p))
    ole32.CoCreateInstance.restype = ctypes.c_long
    oleaut32.SysFreeString.argtypes = (ctypes.c_void_p,)

    class GUID(ctypes.Structure):
        _fields_ = [("Data1", wintypes.DWORD), ("Data2", wintypes.WORD), ("Data3", wintypes.WORD),
                    ("Data4", ctypes.c_ubyte * 8)]

    def _guid(d1, d2, d3, d4):
        return GUID(d1, d2, d3, (ctypes.c_ubyte * 8)(*d4))

    CLSID_CUIAutomation = _guid(0xFF48DBA4, 0x60EF, 0x4201, (0xAA, 0x87, 0x54, 0x10, 0x3E, 0xEF, 0x59, 0x4E))
    IID_IUIAutomation = _guid(0x30CBE57D, 0xD9D0, 0x452A, (0xAB, 0x13, 0x7A, 0xC5, 0xAC, 0x48, 0x25, 0xEE))


class UiaError(Exception):
    pass


def _call(obj, index, *args, argtypes=()):
    """obj(COM 인터페이스 포인터)의 vtable[index]를 부른다. HRESULT가 실패면 UiaError."""
    vtbl = ctypes.cast(obj, ctypes.POINTER(ctypes.POINTER(ctypes.c_void_p))).contents
    fn = ctypes.WINFUNCTYPE(ctypes.c_long, ctypes.c_void_p, *argtypes)(vtbl[index])
    hr = fn(obj, *args)
    if hr < 0:
        raise UiaError(f"UI Automation 호출 실패(0x{hr & 0xFFFFFFFF:08X}, {index})")
    return hr


def _release(obj):
    if obj:
        try:
            vtbl = ctypes.cast(obj, ctypes.POINTER(ctypes.POINTER(ctypes.c_void_p))).contents
            ctypes.WINFUNCTYPE(ctypes.c_ulong, ctypes.c_void_p)(vtbl[_RELEASE])(obj)
        except Exception:
            pass


def _out(obj, index, *args, argtypes=()):
    """마지막 인자가 인터페이스 포인터 출력인 호출 → 포인터(c_void_p 값)."""
    ptr = ctypes.c_void_p()
    _call(obj, index, *args, ctypes.byref(ptr), argtypes=(*argtypes, ctypes.POINTER(ctypes.c_void_p)))
    return ptr.value


def _bstr(obj, index):
    ptr = ctypes.c_void_p()
    try:
        _call(obj, index, ctypes.byref(ptr), argtypes=(ctypes.POINTER(ctypes.c_void_p),))
    except UiaError:
        return ""
    if not ptr.value:
        return ""
    try:
        return " ".join(ctypes.wstring_at(ptr.value).split())
    finally:
        oleaut32.SysFreeString(ptr)


def _int(obj, index, default=0):
    value = ctypes.c_int()
    try:
        _call(obj, index, ctypes.byref(value), argtypes=(ctypes.POINTER(ctypes.c_int),))
    except UiaError:
        return default
    return value.value


def _rect(obj, index):
    r = wintypes.RECT()
    try:
        _call(obj, index, ctypes.byref(r), argtypes=(ctypes.POINTER(wintypes.RECT),))
    except UiaError:
        return None
    return r.left, r.top, r.right, r.bottom


class _Session:
    """작업 스레드 하나의 COM 초기화 + IUIAutomation. with 블록이 끝나면 모두 놓는다."""

    def __enter__(self):
        import desktop_win

        self.dpi = desktop_win._DpiAware()
        self.dpi.__enter__()   # 요소 사각형을 실제 픽셀로 받는다(DesktopAgent와 같은 좌표)
        hr = ole32.CoInitializeEx(None, 0)   # COINIT_MULTITHREADED
        self.uninit = hr in (0, 1)
        self.objs = []
        ptr = ctypes.c_void_p()
        hr = ole32.CoCreateInstance(ctypes.byref(CLSID_CUIAutomation), None, 1, ctypes.byref(IID_IUIAutomation),
                                    ctypes.byref(ptr))
        if hr < 0 or not ptr.value:
            self.__exit__()
            raise UiaError("UI Automation을 쓸 수 없습니다.")
        self.auto = self.keep(ptr.value)
        return self

    def keep(self, obj):
        if obj:
            self.objs.append(obj)
        return obj

    def __exit__(self, *exc):
        for obj in reversed(getattr(self, "objs", [])):
            _release(obj)
        self.objs = []
        if self.uninit:
            ole32.CoUninitialize()
        self.dpi.__exit__()


def _run(fn, timeout, default):
    """fn을 작업 스레드에서 돌리고 timeout초 안에 끝나지 않으면 default. 예외도 default."""
    box = {"value": default}

    def work():
        try:
            box["value"] = fn()
        except Exception:
            pass

    t = threading.Thread(target=work, name="desktop-uia", daemon=True)
    t.start()
    t.join(timeout)
    return box["value"] if not t.is_alive() else default


def _clip(r, bound):
    if bound is None:
        return r
    x0, y0, x1, y1 = max(r[0], bound[0]), max(r[1], bound[1]), min(r[2], bound[2]), min(r[3], bound[3])
    return (x0, y0, x1, y1) if x1 > x0 and y1 > y0 else None


def _elements(hwnd, bound, limit):
    out, seen = [], set()
    with _Session() as s:
        root = s.keep(_out(s.auto, _A_FROM_HANDLE, wintypes.HWND(hwnd), argtypes=(wintypes.HWND,)))
        cond = s.keep(_out(s.auto, _A_CONTROL_VIEW_CONDITION))
        cache = s.keep(_out(s.auto, _A_CREATE_CACHE_REQUEST))
        for prop in _PROPS:
            _call(cache, _C_ADD_PROPERTY, prop, argtypes=(ctypes.c_int,))
        _call(cache, _C_PUT_TREE_FILTER, cond, argtypes=(ctypes.c_void_p,))
        _call(cache, _C_PUT_ELEMENT_MODE, 0, argtypes=(ctypes.c_int,))   # 캐시만(살아 있는 참조 없음)
        arr = s.keep(_out(root, _E_FIND_ALL_BUILD_CACHE, TREE_SCOPE_DESCENDANTS, cond, cache,
                          argtypes=(ctypes.c_int, ctypes.c_void_p, ctypes.c_void_p)))
        length = _int(arr, _ARR_LENGTH)
        for i in range(min(length, MAX_NODES)):
            if len(out) >= limit:
                break
            try:
                el = _out(arr, _ARR_GET, i, argtypes=(ctypes.c_int,))
            except UiaError:
                continue
            try:
                if _int(el, _E_CACHED_OFFSCREEN):
                    continue
                role = ROLES.get(_int(el, _E_CACHED_CONTROL_TYPE), "")
                if role not in CLICKABLE:
                    continue
                r = _rect(el, _E_CACHED_RECT)
                r = _clip(r, bound) if r else None
                if not r or (r[2] - r[0]) < 4 or (r[3] - r[1]) < 4:
                    continue
                password = bool(_int(el, _E_CACHED_IS_PASSWORD))
                name = "" if password else _bstr(el, _E_CACHED_NAME)[:80]
                if not name and role not in ("edit", "combobox") and not password:
                    continue   # 이름 없는 버튼은 모델에게 도움이 안 된다
                key = (role, name, r)
                if key in seen:
                    continue
                seen.add(key)
                out.append({"role": "password" if password else role, "name": name, "rect": r,
                            "enabled": bool(_int(el, _E_CACHED_ENABLED, 1)), "password": password})
            finally:
                _release(el)
    return out


def elements(hwnd, bound=None, limit=60):
    """그 창(hwnd)의 누를 수 있는 요소 [{"role", "name", "rect"(화면 픽셀), "enabled", "password"}]. 못 읽으면 []."""
    if not SUPPORTED or not hwnd:
        return []
    return _run(lambda: _elements(int(hwnd), bound, int(limit)), TIMEOUT, [])


def _describe(s, el):
    password = bool(_int(el, _E_CUR_IS_PASSWORD))
    return {"role": ROLES.get(_int(el, _E_CUR_CONTROL_TYPE), ""), "name": "" if password else _bstr(el, _E_CUR_NAME)[:120],
            "password": password, "rect": _rect(el, _E_CUR_RECT)}


def element_at(x, y):
    """그 화면 좌표의 요소 {"role", "name", "password", "rect"} — 모르면 None."""
    if not SUPPORTED:
        return None

    def work():
        with _Session() as s:
            el = s.keep(_out(s.auto, _A_FROM_POINT, wintypes.POINT(int(x), int(y)), argtypes=(wintypes.POINT,)))
            return _describe(s, el)

    return _run(work, POINT_TIMEOUT, None)


def focused():
    """키보드 입력을 받는 요소 {"role", "name", "password", "rect"} — 모르면 None."""
    if not SUPPORTED:
        return None

    def work():
        with _Session() as s:
            return _describe(s, s.keep(_out(s.auto, _A_FOCUSED)))

    return _run(work, POINT_TIMEOUT, None)


def selfcheck():
    """설치본 시험: UI Automation을 만들고 바탕 화면(루트) 요소의 종류·사각형을 읽어 본다."""
    if not SUPPORTED:
        return "OK (Windows 아님 — 꺼짐)"

    def work():
        try:
            with _Session() as s:
                root = s.keep(_out(s.auto, _A_GET_ROOT))
                info = _describe(s, root)
            hits = element_at(1, 1)   # 다른 스레드에서 한 번 더(점 좌표 호출의 구조체 값 전달 확인)
            return f"OK root={info['role'] or '?'} rect={info['rect']} point={'yes' if hits is not None else 'no'}"
        except Exception as e:
            return f"FAIL {type(e).__name__}: {e}"

    try:
        return _run(work, 5, "FAIL 시간 초과 또는 오류")
    except Exception as e:
        return f"FAIL {type(e).__name__}: {e}"
