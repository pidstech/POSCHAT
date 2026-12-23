# SPDX-FileCopyrightText: 2026 Beomjoon Kim
# SPDX-License-Identifier: AGPL-3.0-only
"""2.9.11 대화 폴더 패널: 대화마다 있는 작업 폴더(앱 데이터 폴더/sessions/<대화 ID>)를 오른쪽 트리 패널에 보인다.

공용 작업 공간의 공유 드라이브 패널(web/drive.js)과 같은 화면을 쓰고, 여기서는 이 PC의 폴더만 다룬다
(서버로 보내는 것 없음). 모든 경로는 그 대화 폴더 안으로만 풀리고(.. ·절대 경로·밖을 가리키는 링크 거절),
숨김 폴더(.git·.poschat 등)는 목록에서 뺀다.
"""
import os
import re
import shutil
import time
from pathlib import Path

MAX_FILES = 2000                 # 목록에 보일 최대 파일 수(넘으면 truncated)
MAX_UPLOAD = 50 * 1024 * 1024    # 패널로 올리는 파일 하나의 크기
SKIP_DIRS = {"node_modules", "__pycache__", ".venv", "venv"}
UPLOAD_ID_RE = re.compile(r"[A-Za-z0-9_-]{8,64}")


class SessionFilesError(Exception):
    pass


def _root(folder):
    root = Path(folder).resolve()
    if not root.is_dir():
        raise SessionFilesError("대화 폴더가 아직 없습니다. 에이전트가 파일을 만들거나 파일을 올리면 생깁니다.")
    return root


def resolve(folder, rel, must_exist=True):
    """대화 폴더 안의 rel(슬래시 구분) → 절대 경로. 폴더 밖이면 거절."""
    root = Path(folder).resolve()
    rel = str(rel or "").replace("\\", "/").strip("/")
    if not rel:
        return root
    parts = rel.split("/")
    if any(p in ("", ".", "..") for p in parts) or re.match(r"^[A-Za-z]:", rel):
        raise SessionFilesError("잘못된 경로입니다.")
    target = (root / Path(*parts)).resolve()
    if target != root and root not in target.parents:
        raise SessionFilesError("대화 폴더 밖의 파일은 다룰 수 없습니다.")
    if must_exist and not target.exists():
        raise SessionFilesError("파일이 없습니다(이미 지웠거나 이름이 바뀌었습니다).")
    return target


def listing(folder):
    """{"files": [{"path", "size", "at"}], "truncated": bool} — 폴더가 없으면 빈 목록."""
    root = Path(folder).resolve()
    files, truncated = [], False
    if not root.is_dir():
        return {"files": [], "truncated": False}
    for dirpath, dirnames, filenames in os.walk(root, followlinks=False):
        dirnames[:] = sorted(d for d in dirnames if not d.startswith(".") and d not in SKIP_DIRS)
        base = Path(dirpath)
        for name in sorted(filenames):
            if name.startswith("."):
                continue
            p = base / name
            try:
                if p.is_symlink():
                    continue
                st = p.stat()
            except OSError:
                continue
            files.append({"path": p.relative_to(root).as_posix(), "size": st.st_size, "at": int(st.st_mtime)})
            if len(files) >= MAX_FILES:
                truncated = True
                break
        if truncated:
            break
    return {"files": files, "truncated": truncated}


def remove(folder, rel):
    root = _root(folder)
    target = resolve(root, rel)
    if target == root:
        raise SessionFilesError("대화 폴더 전체는 지울 수 없습니다.")
    if target.is_dir() and not target.is_symlink():
        shutil.rmtree(target)
    else:
        target.unlink()


def _free_name(folder, name):
    stem, suffix = os.path.splitext(name)
    candidate, n = folder / name, 2
    while candidate.exists():
        candidate = folder / f"{stem} ({n}){suffix}"
        n += 1
    return candidate


def upload_chunk(folder, upload_id, subdir, name, offset, data, last):
    """화면에서 조각으로 보낸 파일을 받는다. 마지막 조각이면 subdir에 두고(같은 이름이 있으면 '이름 (2)') 상대 경로를 돌려준다."""
    if not UPLOAD_ID_RE.fullmatch(str(upload_id or "")):
        raise SessionFilesError("잘못된 요청입니다.")
    name = os.path.basename(str(name or "").replace("\\", "/")).strip()
    if not name or name in (".", "..") or name.startswith("."):
        raise SessionFilesError("파일 이름이 잘못되었습니다.")
    root = Path(folder)
    root.mkdir(parents=True, exist_ok=True)
    root = root.resolve()
    stage = root / ".poschat" / "upload" / str(upload_id)
    stage.parent.mkdir(parents=True, exist_ok=True)
    size = stage.stat().st_size if stage.exists() else 0
    if int(offset) != size:
        raise SessionFilesError("파일 조각 순서가 어긋났습니다. 다시 올리세요.")
    if size + len(data) > MAX_UPLOAD:
        stage.unlink(missing_ok=True)
        raise SessionFilesError("파일이 너무 큽니다(50MB까지).")
    with open(stage, "ab") as f:
        f.write(data)
    if not last:
        return None
    dest_dir = resolve(root, subdir, must_exist=False)
    if dest_dir.exists() and not dest_dir.is_dir():
        dest_dir = dest_dir.parent
    dest_dir.mkdir(parents=True, exist_ok=True)
    dest = _free_name(dest_dir, name)
    os.replace(stage, dest)
    os.utime(dest, (time.time(), time.time()))
    return dest.relative_to(root).as_posix()
