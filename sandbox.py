# SPDX-FileCopyrightText: 2026 Beomjoon Kim
# SPDX-License-Identifier: AGPL-3.0-only
"""2.9: Code 에이전트·CLI가 실행하는 명령을 샌드박스 안에서 돌린다.

- Linux: bubblewrap(bwrap). 파일 시스템 전체를 읽기 전용으로 보이고, 작업 폴더·임시 폴더·흔한 캐시 폴더만 쓸 수 있다.
- macOS: sandbox-exec(Seatbelt). 같은 규칙.
- Windows나 도구가 없거나(설치·사용자 네임스페이스 막힘) 시험 실행에 실패하면 샌드박스 없이(예전처럼) 실행한다.
- 비밀이 흔히 있는 폴더(~/.ssh, ~/.aws, ~/.gnupg, ~/.config/gcloud, ~/.kube, ~/.docker, 앱 데이터 폴더)는 읽지도 못하게 가린다.
- network=False면 네트워크를 끊는다(묻지 않고 실행하는 명령).
- 2.9.7 보안: 세션 버스(/run/user/<uid>)·ssh-agent·화면 주소를 가리고, 작업 폴더의 .git은 읽기 전용, 네임스페이스는 모두 나눈다.
  macOS에서는 open·osascript·launchctl 실행과 AppleEvents·LaunchServices 서비스를 막는다.

설정: config.json "code": {"sandbox": "auto"(기본, 있으면 씀) | "off" | "strict"(늘 네트워크 끊음)}
"""
import functools
import os
import shlex
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

MODES = ("auto", "off", "strict")
SECRET_DIRS = (".ssh", ".aws", ".gnupg", ".config/gcloud", ".kube", ".docker", ".azure", ".netrc", ".pypirc",
               ".git-credentials", ".config/gh")
# 2.9.7 보안: 도구 폴더 전체(~/.gradle·~/.m2·~/.nuget)가 아니라 내려받은 것을 두는 하위 폴더만 쓰게 한다
# (~/.gradle/init.d·gradle.properties, ~/.m2/settings.xml 같은 설정은 샌드박스 밖의 다음 빌드가 실행한다)
CACHE_DIRS = (".cache", ".npm", ".cargo/registry", ".cargo/git", ".m2/repository", ".gradle/caches", ".gradle/wrapper",
              ".nuget/packages", "Library/Caches", ".local/share/uv", ".local/share/virtualenvs")
# 2.9.7 보안: 샌드박스 안 명령에 넘기지 않는 환경 변수(세션 버스·키 에이전트·화면 — 샌드박스 밖 프로세스를 부를 수 있는 통로)
DROP_ENV = ("DBUS_SESSION_BUS_ADDRESS", "SSH_AUTH_SOCK", "SSH_AGENT_PID", "GPG_AGENT_INFO", "GNOME_KEYRING_CONTROL",
            "GNOME_KEYRING_PID", "DISPLAY", "XAUTHORITY", "WAYLAND_DISPLAY", "SWAYSOCK", "I3SOCK", "KDE_FULL_SESSION",
            "SESSION_MANAGER", "TMUX", "TMUX_PANE", "STY", "KITTY_LISTEN_ON")
# 2.9.7 보안: macOS에서 다른 앱·스크립트를 샌드박스 밖에서 띄우는 프로그램과 서비스
MAC_DENY_EXEC = ("/usr/bin/open", "/usr/bin/osascript", "/usr/bin/osacompile", "/usr/bin/automator", "/usr/bin/shortcuts",
                 "/bin/launchctl", "/usr/bin/at", "/usr/bin/crontab")
MAC_DENY_MACH = ("com.apple.coreservices.appleevents", "com.apple.coreservices.launchservicesd")
# 샌드박스 때문에 실패한 듯한 출력
BLOCKED_HINTS = ("Read-only file system", "Operation not permitted", "Permission denied", "deny(1) file-write",
                 "Could not resolve host", "Temporary failure in name resolution", "Network is unreachable",
                 "getaddrinfo failed", "Name or service not known", "nodename nor servname")


def mode_of(config):
    m = str(((config or {}).get("code") or {}).get("sandbox") or "auto").lower()
    return m if m in MODES else "auto"


def _home():
    return Path(os.path.expanduser("~"))


def _app_dir():
    try:
        import storage

        return Path(storage.APP_DIR)
    except Exception:
        return None


def _hidden(workspace):
    home = _home()
    out = [home / d for d in SECRET_DIRS]
    app = _app_dir()
    if app:
        out.append(app)
    ws = Path(workspace).resolve()
    hidden = []
    for p in out:
        if not p.exists():
            continue
        rp = p.resolve()
        if ws == rp:
            continue
        if rp not in ws.parents:
            hidden.append(p)
            continue
        # 작업 폴더가 그 안에 있으면(대화 전용 폴더는 앱 데이터 폴더 안) 작업 폴더로 가는 길 말고 나머지를 모두 가린다
        cur = rp
        while cur != ws:
            nxt = next(a for a in [ws, *ws.parents] if a.parent == cur)
            try:
                hidden += [c for c in cur.iterdir() if c.resolve() != nxt]
            except OSError:
                pass
            cur = nxt
    return hidden


def _writable(workspace):
    home = _home()
    out = [Path(workspace).resolve(), Path(tempfile.gettempdir()).resolve()]
    for d in CACHE_DIRS:
        p = home / d
        if not p.exists() and "/" in d and (home / d.split("/")[0]).is_dir():
            try:   # 2.9.7: 도구 폴더(~/.gradle 등)는 있는데 캐시 하위 폴더가 아직 없으면 만들어 둔다(첫 빌드가 받을 곳)
                p.mkdir(parents=True, exist_ok=True)
            except OSError:
                pass
        if p.exists():
            out.append(p)
    return out


def _runtime_dir():
    """2.9.7: 세션 버스(systemd --user·D-Bus)·키링·Wayland 소켓이 있는 /run/user/<uid>."""
    cands = [os.environ.get("XDG_RUNTIME_DIR") or ""]
    if hasattr(os, "getuid"):
        cands.append(f"/run/user/{os.getuid()}")
    return [Path(c) for c in dict.fromkeys(cands) if c and os.path.isdir(c)]


def _bwrap_args(workspace, network):
    # 2.9.7 보안: 네임스페이스를 모두 나누고(IPC·PID 등), 네트워크는 허용할 때만 함께 쓴다
    args = ["bwrap", "--unshare-all"] + (["--share-net"] if network else []) + \
        ["--ro-bind", "/", "/", "--dev", "/dev", "--proc", "/proc", "--tmpfs", "/tmp", "--die-with-parent", "--new-session"]
    for p in _runtime_dir():   # 2.9.7 보안: 세션 버스(systemd-run --user로 샌드박스 밖 실행)를 가린다
        args += ["--tmpfs", str(p)]
    ws = Path(workspace).resolve()
    for p in _writable(workspace):
        if str(p) == "/tmp":
            continue
        args += ["--bind", str(p), str(p)]
    git = ws / ".git"
    if git.exists():   # 2.9.7 보안: 훅·설정(core.fsmonitor 등)을 고쳐 앱의 git이 실행하지 않게 읽기 전용
        args += ["--ro-bind", str(git.resolve()), str(git.resolve())]
    for p in _hidden(workspace):
        if p.is_dir():
            args += ["--tmpfs", str(p)]
        else:
            args += ["--ro-bind", "/dev/null", str(p)]
    return args


def _seatbelt_profile(workspace, network):
    def q(p):
        return '"' + str(p).replace("\\", "\\\\").replace('"', '\\"') + '"'
    writes = " ".join(f"(subpath {q(os.path.realpath(p))})" for p in _writable(workspace))
    lines = ["(version 1)", "(allow default)", "(deny file-write*)",
             f"(allow file-write* {writes} (subpath \"/private/var/folders\") (subpath \"/private/tmp\") (subpath \"/dev\"))"]
    hidden = [p for p in _hidden(workspace)]
    if hidden:
        lines.append("(deny file-read* " + " ".join(f"(subpath {q(os.path.realpath(p))})" for p in hidden) + ")")
    git = Path(workspace).resolve() / ".git"
    if git.exists():   # 2.9.7 보안: .git은 읽기 전용(훅·설정)
        lines.append(f"(deny file-write* (subpath {q(os.path.realpath(git))}))")
    # 2.9.7 보안: 다른 앱·AppleScript·launchd 작업으로 샌드박스 밖에서 실행하지 못하게
    lines.append("(deny process-exec " + " ".join(f"(literal {q(p)})" for p in MAC_DENY_EXEC) + ")")
    lines.append("(deny mach-lookup " + " ".join(f"(global-name {q(n)})" for n in MAC_DENY_MACH) + ")")
    if not network:
        lines.append('(deny network* (remote ip))')
    return "\n".join(lines)


def kind():
    if sys.platform.startswith("linux") and shutil.which("bwrap"):
        return "bwrap"
    if sys.platform == "darwin" and os.path.exists("/usr/bin/sandbox-exec"):
        return "seatbelt"
    return ""


def clean_env(env):
    """2.9.7 보안: 샌드박스 안 명령의 환경 변수에서 세션 버스·키 에이전트·화면 주소를 뺀다."""
    return {k: v for k, v in (env or {}).items() if k not in DROP_ENV}


def wrap(command, workspace, network=True, shell="/bin/sh"):
    """샌드박스 안에서 명령을 실행할 argv. 쓸 수 없으면 None."""
    k = kind()
    if k == "bwrap":
        return _bwrap_args(workspace, network) + ["--chdir", str(Path(workspace).resolve()), shell, "-c", command]
    if k == "seatbelt":
        return ["/usr/bin/sandbox-exec", "-p", _seatbelt_profile(workspace, network), shell, "-c", command]
    return None


@functools.lru_cache(maxsize=1)
def _works():
    """이 PC에서 샌드박스가 실제로 도는지(사용자 네임스페이스가 막힌 Linux 등) 한 번 시험한다."""
    if not kind():
        return False
    ws = tempfile.mkdtemp(prefix="poschat-sbx-")
    try:
        argv = wrap("echo ok > probe.txt && cat probe.txt", ws, network=False)
        p = subprocess.run(argv, cwd=ws, capture_output=True, timeout=20)
        return p.returncode == 0 and b"ok" in p.stdout
    except (OSError, subprocess.SubprocessError):
        return False
    finally:
        shutil.rmtree(ws, ignore_errors=True)


def available(config=None):
    """이 설정·이 PC에서 샌드박스를 쓰는지."""
    return os.name != "nt" and mode_of(config) != "off" and _works()


def describe(config=None):
    if mode_of(config) == "off":
        return "꺼짐(설정)"
    if os.name == "nt":
        return "없음(Windows는 아직 지원하지 않음)"
    if not kind():
        return "없음(" + ("bubblewrap(bwrap)을 설치하면 켜집니다" if sys.platform.startswith("linux") else "sandbox-exec 없음") + ")"
    if not _works():
        return "없음(이 시스템이 샌드박스 실행을 막음)"
    name = "bubblewrap" if kind() == "bwrap" else "macOS Seatbelt"
    return f"켜짐({name}, 쓰기는 작업 폴더·임시·캐시 폴더만" + (", 네트워크 늘 차단" if mode_of(config) == "strict" else "") + ")"


def looks_blocked(output):
    text = str(output or "")
    return any(h in text for h in BLOCKED_HINTS)


def shell_text(argv):
    return " ".join(shlex.quote(a) for a in argv)
