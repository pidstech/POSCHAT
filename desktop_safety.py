# SPDX-FileCopyrightText: 2026 Beomjoon Kim
# SPDX-License-Identifier: AGPL-3.0-only
"""2.9.13 컴퓨터 조작의 위험 동작 판정: 되돌리기 어려운 동작만 골라 사용자에게 묻는다.

2.5부터 컴퓨터 조작은 묻지 않고 실행했다. 2.9.13부터는 아래에 걸리는 동작만 실행 전에 확인을 받는다
(사용자 결정 2026-12-24 "위험 동작만 확인받게"). 나머지는 지금처럼 바로 실행한다.

판정은 모델의 말이 아니라 이 PC에서 직접 본 사실로 한다:
- 누를 곳의 UI Automation 이름(예: 버튼 "보내기"), 지금 앞에 있는 프로그램(터미널·메신저·메일), 누르는 키 조합,
  입력하는 글(셸 명령·카드 번호), 입력 칸이 비밀번호 칸인지.
- 모델이 단계에 "sensitive": true를 붙이면 묻는 쪽으로만 더한다(묻지 않게 만들 수는 없다).

생각의 출처(코드는 새로 썼다): saadkamal/opensky(MIT) app/controls/cost.js, lymvista/DeskDive(MIT OR Apache-2.0)
control/gate.rs, walidboulanouar/freefall(MIT) decide/local.py, BOT-HARI-01/opendive(MIT) src/core/policy.ts.
"""
import re

# 앞에 있는 프로그램 종류(실행 파일 이름, 소문자)
TERMINAL_APPS = {"terminal", "iterm2", "warp", "ghostty", "gnome-terminal-server", "gnome-terminal", "konsole",
                 "xterm", "kitty", "alacritty", "tilix", "terminator", "xfce4-terminal", "wezterm", "urxvt", "st",
                 "cmd.exe", "powershell.exe", "pwsh.exe", "windowsterminal.exe", "wt.exe", "conhost.exe",
                 "openconsole.exe", "mintty.exe", "bash.exe", "wsl.exe", "putty.exe", "kitty.exe", "alacritty.exe",
                 "wezterm-gui.exe", "mobaxterm.exe", "tabby.exe", "hyper.exe"}
MESSAGE_APPS = {"kakaotalk", "slack", "microsoft teams", "teams-for-linux", "discord", "telegram", "telegram-desktop",
                "telegramdesktop", "whatsapp", "line", "signal", "mail", "microsoft outlook", "messages", "thunderbird",
                "evolution", "zoom.us", "wechat", "naver works",
                "kakaotalk.exe", "slack.exe", "teams.exe", "ms-teams.exe", "discord.exe", "telegram.exe",
                "whatsapp.exe", "line.exe", "signal.exe", "outlook.exe", "olk.exe", "thunderbird.exe", "hxoutlook.exe",
                "mailspring.exe", "zoom.exe", "skype.exe", "wechat.exe", "weixin.exe", "naverworks.exe", "jandi.exe",
                "flow.exe", "dooray.exe", "messenger.exe"}

# 누를 곳 이름에 이런 말이 있으면 묻는다. (분류, 이유, 정규식) — 앞에 있는 것부터 맞춘다
_WORDS = [
    ("pay", "결제·송금", r"결제|구매|구입|주문\s*(하기|완료|확정)|송금|이체|납부|충전하기|후원하기|\bpay\b|pay now|purchase|\bbuy\b|"
                       r"checkout|place order|confirm order|subscribe|transfer|donate"),
    ("delete", "삭제·초기화", r"삭제|지우기|영구|비우기|초기화|포맷|탈퇴|해지|폐기|덮어쓰기|"
                            r"\bdelete\b|\bremove\b|\berase\b|permanently|empty trash|\breset\b|\bformat\b|"
                            r"overwrite|discard|deactivate|close account|wipe"),
    ("send", "보내기·게시", r"보내기|전송|발송|답장\s*보내기|게시|등록하기|올리기|제출|공유하기|"
                          r"\bsend\b|\bpost\b|\bpublish\b|\bsubmit\b|\breply\b|\btweet\b|\bshare\b|\bupload\b|\bmerge\b"),
    ("install", "설치·제거", r"설치|제거|업데이트\s*설치|\binstall\b|\buninstall\b|run as admin|관리자 권한으로 실행"),
    ("security", "계정·보안 설정", r"비밀번호\s*(변경|바꾸기)|보안\s*설정|권한\s*(허용|부여)|로그아웃|"
                               r"change password|grant access|allow access|sign out|log out|two-factor|2fa"),
]
_WORD_RES = [(cat, why, re.compile(rx, re.I)) for cat, why, rx in _WORDS]
# 이런 말은 위험한 단어를 담고 있어도 되돌리는 쪽이다(취소·닫기 등) — 단독으로 쓰였을 때 묻지 않는다
_BACK_OUT = re.compile(r"^\s*(취소|닫기|아니요|아니오|돌아가기|뒤로|cancel|close|no|back|dismiss|not now|나중에)\s*$", re.I)

# 입력하는 글 속의 위험한 명령
_COMMANDS = re.compile(
    r"\brm\s+-[a-z]*[rf]|\brmdir\s+/s|\brd\s+/s|\bdel\s+/[sfq]|\bformat\s+[a-z]:|\bdiskpart\b|\bmkfs\b|"
    r"remove-item\b.*-recurse|\bshutdown\b|\breg\s+delete\b|\bbcdedit\b|\bcipher\s+/w|"
    r"\bcurl\b[^\n|]*\|\s*(ba|z)?sh\b|\bwget\b[^\n|]*\|\s*(ba|z)?sh\b|\biwr\b[^\n|]*\|\s*iex\b|invoke-expression|\biex\s*\(|"
    r"\bgit\s+push\b[^\n]*(-f\b|--force)|\bgit\s+reset\s+--hard|\bdrop\s+(table|database)\b|\btruncate\s+table\b|"
    r"\bchmod\s+-r\s+777|\bset-executionpolicy\b|\bnet\s+user\b", re.I)
_CARD = re.compile(r"(?<!\d)(?:\d[ -]?){13,19}(?!\d)")


def _luhn(digits):
    total, alt = 0, False
    for ch in reversed(digits):
        d = int(ch)
        if alt:
            d = d * 2 - 9 if d > 4 else d * 2
        total += d
        alt = not alt
    return total % 10 == 0


def looks_like_card(text):
    for m in _CARD.finditer(str(text or "")):
        digits = re.sub(r"\D", "", m.group(0))
        if 13 <= len(digits) <= 19 and _luhn(digits):
            return True
    return False


def risky_name(name):
    """누를 곳 이름 → (분류, 이유) 또는 None."""
    name = " ".join(str(name or "").split())[:200]
    if not name or _BACK_OUT.match(name):
        return None
    for cat, why, rx in _WORD_RES:
        if rx.search(name):
            return cat, why
    return None


def app_kind(app):
    app = str(app or "").lower().rsplit("\\", 1)[-1].rsplit("/", 1)[-1]
    if app in TERMINAL_APPS:
        return "terminal"
    if app in MESSAGE_APPS:
        return "message"
    return ""


class Risk:
    """확인이 필요한 이유. title은 확인 창 제목, reason은 한 줄 설명."""

    def __init__(self, category, reason):
        self.category = category
        self.reason = reason

    def __repr__(self):
        return f"Risk({self.category!r}, {self.reason!r})"


def assess(action, *, keys="", text="", target=None, app="", title="", focused=None, sensitive=False, model_target="",
           mac=False):
    """동작 하나를 보고 확인이 필요하면 Risk, 아니면 None.

    action: click·drag·key·type. target: 누를 곳의 UI 요소 {"name", "role", "password"}(모르면 None).
    app/title: 지금 앞에 있는(또는 누를 곳의) 창의 프로그램·제목. focused: 입력 칸 {"password": bool}.
    sensitive: 모델이 스스로 위험하다고 표시함. model_target: 모델이 적은 누를 곳 설명(판정에는 묻는 쪽으로만 쓴다).
    mac: macOS면 cmd가 Windows·Linux의 ctrl 자리다(cmd+q·cmd+enter·Finder의 cmd+delete).
    """
    kind = app_kind(app)
    if action in ("click", "drag"):
        name = (target or {}).get("name", "")
        hit = risky_name(name) or risky_name(model_target)
        if hit:
            return Risk(hit[0], f"'{(name or model_target)[:60]}'을(를) 누릅니다 — {hit[1]}일 수 있습니다.")
    elif action == "key":
        combo = [k.strip().lower() for k in str(keys or "").replace(" ", "").split("+") if k.strip()]
        mods, last = set(combo[:-1]), (combo[-1] if combo else "")
        last = {"return": "enter", "del": "delete", "control": "ctrl", "escape": "esc"}.get(last, last)
        mods = {{"control": "ctrl"}.get(m, m) for m in mods}
        if mac:
            if last == "delete" or last == "backspace":
                if "cmd" in mods and str(app).lower() == "finder":
                    return Risk("delete", "Finder에서 고른 항목을 휴지통으로 옮깁니다" + ("(옵션을 누르면 바로 지움)." if "alt" in mods else "."))
            mods = {"ctrl" if m in ("cmd", "command", "win") else m for m in mods}
        if last == "f4" and "alt" in mods:
            return Risk("close", "Alt+F4로 지금 창(또는 Windows 종료 창)을 닫습니다. 저장하지 않은 내용이 사라질 수 있습니다.")
        if last == "q" and "ctrl" in mods:
            return Risk("close", "Ctrl+Q로 프로그램을 끝냅니다. 저장하지 않은 내용이 사라질 수 있습니다.")
        if last == "delete" and "shift" in mods:
            return Risk("delete", "Shift+Delete로 지웁니다. 파일이면 휴지통을 거치지 않고 바로 사라집니다.")
        if last == "delete" and str(app).lower().endswith("explorer.exe"):
            return Risk("delete", "파일 탐색기에서 고른 항목을 지웁니다.")
        if last == "enter":
            if kind == "terminal":
                return Risk("run", "터미널에서 Enter를 눌러 입력된 명령을 실행합니다.")
            if "ctrl" in mods or kind == "message":
                return Risk("send", "Enter로 메시지·메일을 보냅니다.")
        if last == "s" and "ctrl" in mods and "shift" not in mods and kind == "message":
            return Risk("send", "Ctrl+S로 보냅니다.")
        if last == "v" and "ctrl" in mods and kind == "terminal":
            return Risk("run", "터미널에 붙여 넣습니다. 붙인 글에 줄바꿈이 있으면 바로 실행됩니다.")
        if last == "r" and "win" in mods:
            return None   # 실행 창 열기 자체는 안전(입력·Enter에서 판정)
    elif action == "type":
        text = str(text or "")
        if (focused or {}).get("password"):
            return Risk("secret", "비밀번호 칸에 글을 넣습니다. 사용자가 준 비밀번호인지 확인하세요.")
        if looks_like_card(text):
            return Risk("secret", "카드 번호로 보이는 숫자를 입력합니다.")
        if _COMMANDS.search(text):
            return Risk("run", "지우기·포맷·강제 푸시 같은 위험한 명령을 입력합니다.")
        if "\n" in text.rstrip(" ") and kind == "terminal":
            return Risk("run", "터미널에 줄바꿈이 있는 글을 입력해 바로 명령이 실행됩니다.")
        if text.endswith("\n") and kind == "message":
            return Risk("send", "메신저·메일에 글을 넣고 Enter로 보냅니다.")
    if sensitive:
        return Risk("model", "에이전트가 이 동작을 되돌리기 어려운 동작으로 표시했습니다.")
    return None
