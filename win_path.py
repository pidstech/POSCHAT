# SPDX-FileCopyrightText: 2026 Beomjoon Kim
# SPDX-License-Identifier: AGPL-3.0-only
"""2.4 Windows: 설치 폴더를 사용자 PATH(HKCU\\Environment)에 넣고 빼서 터미널에서 `poschat`(poschat.exe)을 쓸 수 있게 한다.

설치 프로그램(installer/installer.py)이 넣고, 앱의 제거(main.uninstall)가 뺀다. 관리자 권한이 필요 없는 사용자 PATH만 건드린다.
with_folder·without_folder는 글만 다뤄 어디서나 시험할 수 있다. add·remove는 Windows에서만 레지스트리를 쓴다.
"""
import os

ENV_KEY = "Environment"
VALUE = "Path"


def _norm(entry):
    entry = os.path.expandvars(entry.strip().strip('"'))
    return entry.rstrip("\\/").replace("/", "\\").lower()


def with_folder(value, folder):
    """PATH 글 value 끝에 folder를 더한다. 이미 있으면(대소문자·끝 \\·따옴표 무시) 그대로."""
    parts = [p for p in (value or "").split(";") if p.strip()]
    if any(_norm(p) == _norm(folder) for p in parts):
        return value or ""
    return ";".join(parts + [str(folder)])


def without_folder(value, folder):
    """PATH 글 value에서 folder를 모두 뺀다. 다른 항목의 순서·모양은 그대로 둔다."""
    parts = [p for p in (value or "").split(";") if p.strip()]
    return ";".join(p for p in parts if _norm(p) != _norm(folder))


def _read():
    import winreg
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, ENV_KEY) as k:
            value, kind = winreg.QueryValueEx(k, VALUE)
            return str(value or ""), kind
    except OSError:
        return "", winreg.REG_EXPAND_SZ


def _write(value, kind):
    import winreg
    with winreg.CreateKey(winreg.HKEY_CURRENT_USER, ENV_KEY) as k:
        if value:
            # %USERPROFILE% 같은 변수가 든 항목이 있을 수 있으므로 REG_SZ였던 값이 아니면 REG_EXPAND_SZ로 쓴다
            winreg.SetValueEx(k, VALUE, 0, kind if kind in (winreg.REG_SZ, winreg.REG_EXPAND_SZ) else winreg.REG_EXPAND_SZ, value)
        else:
            try:
                winreg.DeleteValue(k, VALUE)
            except OSError:
                pass
    _broadcast()


def _broadcast():
    """열려 있는 탐색기 등에 환경 변수가 바뀌었다고 알린다(새로 여는 터미널부터 PATH가 반영된다)."""
    try:
        import ctypes
        HWND_BROADCAST, WM_SETTINGCHANGE, SMTO_ABORTIFHUNG = 0xFFFF, 0x001A, 0x0002
        result = ctypes.c_ulong()
        ctypes.windll.user32.SendMessageTimeoutW(HWND_BROADCAST, WM_SETTINGCHANGE, 0, "Environment",
                                                 SMTO_ABORTIFHUNG, 3000, ctypes.byref(result))
    except Exception:
        pass


def add(folder):
    """사용자 PATH에 folder를 넣는다. 바꿨으면 True."""
    value, kind = _read()
    new = with_folder(value, folder)
    if new == value:
        return False
    _write(new, kind)
    return True


def remove(folder):
    """사용자 PATH에서 folder를 뺀다. 바꿨으면 True."""
    value, kind = _read()
    if not any(_norm(p) == _norm(folder) for p in value.split(";") if p.strip()):
        return False
    new = without_folder(value, folder)
    _write(new, kind)
    return True


def contains(folder):
    value, _ = _read()
    return any(_norm(p) == _norm(folder) for p in value.split(";") if p.strip())
