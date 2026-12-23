# SPDX-FileCopyrightText: 2026 Beomjoon Kim
# SPDX-License-Identifier: AGPL-3.0-only
"""2.9.10: 이 PC에 Python이 없으면 POSCHAT 전용 Python을 받아 둔다(Lab·에이전트 자동화가 쓴다).

- python-build-standalone(astral-sh, MIT/PSF)의 'install_only_stripped' 빌드: 압축만 풀면 되는 휴대용 CPython.
  관리자 권한·시스템 변경 없이 앱 데이터 폴더의 python-runtime/ 아래에만 둔다.
- 받을 파일의 주소와 SHA-256은 코드에 고정했다. 받은 파일의 해시가 다르면 버린다.
- 압축은 안전하게 푼다: 폴더 밖을 가리키는 경로·링크·장치 파일은 건너뛴다.
"""
import hashlib
import os
import platform
import shutil
import tarfile
import threading
import urllib.request
from pathlib import Path

import storage

VERSION = "3.12.16"
RELEASE = "20261215"
_BASE = f"https://github.com/astral-sh/python-build-standalone/releases/download/{RELEASE}/"
_NAME = "cpython-" + VERSION + "+" + RELEASE + "-{triple}-install_only_stripped.tar.gz"
BUILDS = {
    ("windows", "x86_64"): ("x86_64-pc-windows-msvc", 22404750,
                            "51ce1061f62891598a63d3adefd55d4e6381ac82f2d2dbc7fe352511789831da"),
    ("darwin", "arm64"): ("aarch64-apple-darwin", 22754654,
                          "608715a9847420a9928bdf8d2fb8138b85fdd688880a5f957c25513160597255"),
    ("darwin", "x86_64"): ("x86_64-apple-darwin", 22298272,
                           "c6383b7e07bfda82bde259e716b1a66b57e794601bc883c4a60a14d5685fa995"),
    ("linux", "x86_64"): ("x86_64-unknown-linux-gnu", 31010528,
                          "482ab7e324d42b0701f9ae88a8a86e9591b84a9a89d69e91d760796474609aad"),
    ("linux", "arm64"): ("aarch64-unknown-linux-gnu", 27197460,
                         "377068f63325422b75679c9c1b3f9a73d5630ea545b289cfe4bc6b969dfd1c20"),
}
TIMEOUT = 60

_lock = threading.Lock()


class PyRuntimeError(Exception):
    pass


def runtime_dir():
    return storage.APP_DIR / "python-runtime"


def _platform():
    system = platform.system().lower()
    machine = platform.machine().lower()
    machine = {"amd64": "x86_64", "x64": "x86_64", "aarch64": "arm64"}.get(machine, machine)
    return system, machine


def build():
    """이 PC에 맞는 (파일 이름, 주소, 크기, sha256) 또는 None."""
    item = BUILDS.get(_platform())
    if not item:
        return None
    triple, size, sha = item
    name = _NAME.format(triple=triple)
    return name, _BASE + name.replace("+", "%2B"), size, sha


def python_path(root=None):
    root = Path(root or runtime_dir()) / "python"
    return root / ("python.exe" if os.name == "nt" else "bin/python3")


def installed():
    """받아 둔 Python 실행 파일 경로(없으면 "")."""
    exe = python_path()
    return str(exe) if exe.is_file() else ""


def supported():
    return build() is not None


def _safe_members(tar, dest):
    dest = os.path.realpath(dest)
    for m in tar.getmembers():
        target = os.path.realpath(os.path.join(dest, m.name))
        if os.path.commonpath([dest, target]) != dest:
            continue
        if m.isdev() or m.isfifo():
            continue
        if m.issym() or m.islnk():
            link = os.path.realpath(os.path.join(os.path.dirname(target), m.linkname)) if m.issym() \
                else os.path.realpath(os.path.join(dest, m.linkname))
            if os.path.commonpath([dest, link]) != dest:
                continue
        yield m


def _download(url, size, sha, dest, progress=None):
    h = hashlib.sha256()
    got = 0
    req = urllib.request.Request(url, headers={"User-Agent": "POSCHAT"})
    with urllib.request.urlopen(req, timeout=TIMEOUT) as r, open(dest, "wb") as f:
        while True:
            chunk = r.read(1 << 16)
            if not chunk:
                break
            got += len(chunk)
            if got > size + 1024:
                raise PyRuntimeError("받은 파일이 예상보다 큽니다.")
            h.update(chunk)
            f.write(chunk)
            if progress:
                progress(got, size)
    if got != size or h.hexdigest() != sha:
        raise PyRuntimeError("받은 Python 파일의 확인값(SHA-256)이 맞지 않아 버렸습니다. 네트워크를 확인하고 다시 시도하세요.")


def ensure(progress=None):
    """Python이 없으면 받아서 풀고 실행 파일 경로를 돌려준다. 실패하면 PyRuntimeError."""
    with _lock:
        exe = installed()
        if exe:
            return exe
        info = build()
        if not info:
            raise PyRuntimeError(f"이 PC({' '.join(_platform())})에 맞는 Python을 자동으로 받을 수 없습니다. "
                                "python.org에서 Python을 설치하세요.")
        name, url, size, sha = info
        root = runtime_dir()
        root.parent.mkdir(parents=True, exist_ok=True)
        tmp = root.with_name(root.name + ".part")
        shutil.rmtree(tmp, ignore_errors=True)
        tmp.mkdir(parents=True)
        archive = tmp / name
        try:
            try:
                _download(url, size, sha, archive, progress)
            except PyRuntimeError:
                raise
            except Exception as e:
                raise PyRuntimeError(f"Python을 받지 못했습니다: {type(e).__name__}: {e}") from e
            with tarfile.open(archive, "r:gz") as tar:
                members = list(_safe_members(tar, tmp))
                if hasattr(tarfile, "data_filter"):
                    tar.extractall(tmp, members=members, filter="data")
                else:
                    tar.extractall(tmp, members=members)
            archive.unlink()
            if not python_path(tmp).is_file():
                raise PyRuntimeError("받은 Python에서 실행 파일을 찾지 못했습니다.")
            if root.exists():
                shutil.rmtree(root, ignore_errors=True)
            os.replace(tmp, root)
        finally:
            shutil.rmtree(tmp, ignore_errors=True)
        return installed()
