# SPDX-FileCopyrightText: 2026 Beomjoon Kim
# SPDX-License-Identifier: AGPL-3.0-only
"""2.9.13 컴퓨터 조작 백엔드 고르기: Windows(desktop_win) · macOS(desktop_mac) · Linux X11(desktop_x11).

- 2.5~2.9.12는 Windows만 지원했다. 2.9.13 3단계(macOS)·4단계(Linux)에서 같은 인터페이스(WinDesktop과 같은 메서드)로 넓혔다.
- Linux는 X11 세션만 된다. Wayland는 보안 정책상 다른 프로그램이 화면을 찍거나 입력을 넣으려면 데스크톱 포털로
  사용자 승인을 받아야 해서 아직 지원하지 않는다(XWayland로는 Wayland 창을 보거나 누를 수 없다).
"""
import os
import sys

# 플랫폼마다 모델에게 주는 단축키·프로그램 열기 안내(agent.DESKTOP_RULE의 {platform})
HINTS = {
    "Windows": "프로그램을 열 때는 desktop_key로 win을 누르고 이름을 입력한 뒤 enter가 가장 확실합니다. "
               "창 전환은 desktop_windows → desktop_focus.",
    "macOS": "이 컴퓨터는 macOS입니다. 단축키는 cmd(⌘)를 씁니다(복사 cmd+c, 저장 cmd+s, 닫기 cmd+w). "
             "프로그램을 열 때는 desktop_key로 cmd+space(Spotlight)를 누르고 이름을 입력한 뒤 enter가 가장 확실합니다. "
             "창 전환은 desktop_windows → desktop_focus.",
    "Linux": "이 컴퓨터는 Linux(X11)입니다. 단축키는 ctrl을 씁니다. 프로그램 열기는 데스크톱 환경마다 다르니 "
             "desktop_windows로 열린 창을 먼저 보고, 필요하면 super 키나 alt+f2를 써 보세요. 창 전환은 desktop_windows → desktop_focus.",
}


def platform_name():
    if sys.platform == "win32":
        return "Windows"
    if sys.platform == "darwin":
        return "macOS"
    if sys.platform.startswith("linux"):
        return "Linux"
    return ""


def linux_session():
    """'x11' · 'wayland' · '' (화면 없음)."""
    kind = os.environ.get("XDG_SESSION_TYPE", "").lower()
    if kind == "wayland" or (os.environ.get("WAYLAND_DISPLAY") and kind != "x11"):
        return "wayland"
    return "x11" if os.environ.get("DISPLAY") else ""


def availability():
    """(쓸 수 있는지, 못 쓰면 이유). 앱이 '컴퓨터 조작' 스위치를 보일지 정한다."""
    name = platform_name()
    if name == "Windows":
        import desktop_win
        return bool(desktop_win.SUPPORTED), "" if desktop_win.SUPPORTED else "Windows API를 불러오지 못했습니다."
    if name == "macOS":
        import desktop_mac
        return desktop_mac.SUPPORTED, desktop_mac.UNAVAILABLE
    if name == "Linux":
        session = linux_session()
        if session == "wayland":
            return False, ("Wayland 세션에서는 아직 컴퓨터 조작을 지원하지 않습니다. 로그인 화면에서 'Xorg'(X11) 세션을 고르면 쓸 수 있습니다.")
        if not session:
            return False, "화면(X11 DISPLAY)이 없습니다."
        import desktop_x11
        if not desktop_x11.SUPPORTED:
            return False, desktop_x11.UNAVAILABLE
        try:
            desktop_x11._Conn().close()   # 지금 화면에 연결되는지
        except OSError as e:
            return False, str(e)
        return True, ""
    return False, "이 운영체제는 지원하지 않습니다."




def supported():
    return availability()[0]


def make():
    """이 컴퓨터의 백엔드. 못 쓰면 RuntimeError(이유)."""
    ok, why = availability()
    if not ok:
        raise RuntimeError(why or "컴퓨터 조작을 쓸 수 없습니다.")
    name = platform_name()
    if name == "Windows":
        import desktop_win
        backend = desktop_win.WinDesktop()
    elif name == "macOS":
        import desktop_mac
        backend = desktop_mac.MacDesktop()
    else:
        import desktop_x11
        backend = desktop_x11.X11Desktop()
    return backend


def hint(backend):
    return HINTS.get(getattr(backend, "name", "Windows"), HINTS["Windows"])


def selfcheck():
    """설치본 시험(--selftest)의 'desktop:' 줄."""
    name = platform_name()
    if name == "Windows":
        import desktop_win
        return desktop_win.selfcheck()
    if name == "macOS":
        import desktop_mac
        return desktop_mac.selfcheck()
    if name == "Linux":
        if linux_session() != "x11":
            return f"OK (Linux {linux_session() or '화면 없음'} — 꺼짐)"
        import desktop_x11
        return desktop_x11.selfcheck()
    return "OK (지원하지 않는 운영체제 — 꺼짐)"
