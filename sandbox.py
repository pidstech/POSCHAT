# SPDX-FileCopyrightText: 2026 Beomjoon Kim
# SPDX-License-Identifier: AGPL-3.0-only
"""2.9: Code 에이전트·CLI가 실행하는 명령을 샌드박스 안에서 돌린다.

- Linux: bubblewrap(bwrap). 파일 시스템 전체를 읽기 전용으로 보이고, 작업 폴더·임시 폴더·흔한 캐시 폴더만 쓸 수 있다.
- macOS: sandbox-exec(Seatbelt). 같은 규칙.
- Windows나 도구가 없거나(설치·사용자 네임스페이스 막힘) 시험 실행에 실패하면 샌드박스 없이(예전처럼) 실행한다.
- 비밀이 흔히 있는 폴더(~/.ssh, ~/.aws, ~/.gnupg, ~/.config/gcloud, ~/.kube, ~/.docker, 앱 데이터 폴더)는 읽지도 못하게 가린다.
- network=False면 네트워크를 끊는다(묻지 않고 실행하는 명령).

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
CACHE_DIRS = (".cache", ".npm", ".cargo/registry", ".cargo/git", ".m2", ".gradle", ".nuget", "Library/Caches",
              ".local/share/uv", ".local/share/virtualenvs")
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
    out += [(home / d) for d in CACHE_DIRS if (home / d).exists()]
    return out


def _bwrap_args(workspace, network):
    args = ["bwrap", "--ro-bind", "/", "/", "--dev", "/dev", "--proc", "/proc", "--tmpfs", "/tmp",
            "--die-with-parent", "--new-session"]
    for p in _writable(workspace):
        if str(p) == "/tmp":
            continue
        args += ["--bind", str(p), str(p)]
    for p in _hidden(workspace):
        if p.is_dir():
            args += ["--tmpfs", str(p)]
        else:
            args += ["--ro-bind", "/dev/null", str(p)]
    if not network:
        args.append("--unshare-net")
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
    if not network:
        lines.append('(deny network* (remote ip))')
    return "\n".join(lines)


def kind():
    if sys.platform.startswith("linux") and shutil.which("bwrap"):
        return "bwrap"
    if sys.platform == "darwin" and os.path.exists("/usr/bin/sandbox-exec"):
        return "seatbelt"
    return ""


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
