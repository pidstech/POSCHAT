# SPDX-FileCopyrightText: 2026 Beomjoon Kim
# SPDX-License-Identifier: AGPL-3.0-only
"""2.9.6 공용 작업 공간의 공유 드라이브.

- 공간마다 회원 서버에 드라이브가 하나 있고, 파일의 최신본을 둔다(공간 키로 잠근 암호문). 경로·이름도 암호문 안에만 있고,
  항목 id는 공간 키로 만든 경로의 HMAC(e2e.drive_entry)이라 서버는 이름을 모른다. 지운 파일은 내용 없는 기록으로 남는다.
- 각 기기의 공간 폴더(storage.session_dir)는 이 드라이브의 작업 사본이다. 에이전트가 그 폴더에서 코드를 돌리고 파일을 고친다.
  사용자는 동기화를 신경 쓰지 않는다: 뒤에서 서버의 바뀐 항목을 받고(pull), 폴더에서 바뀐 파일을 올린다(push).
- 올릴 때 알던 버전(base)을 함께 보내, 그 사이 다른 사람이 바꿨으면 서버가 거절한다(409). 그러면 받아 오고, 내 쪽에서도
  바뀐 파일은 '이름 (충돌 …).확장자'로 남겨 함께 올린다(아무것도 잃지 않는다).
- 상태: 공간 폴더의 .poschat/drive.json — cursor(받은 마지막 버전), files(경로 -> 마지막으로 맞춘 버전·해시·로컬 크기·시각),
  errors(올리지 못한 파일과 까닭).
"""
import hashlib
import json
import os
import re
import sys
import threading
import time
import unicodedata
from pathlib import Path

import storage

STATE = ".poschat/drive.json"
FILE_BYTES = 10 * 1024 * 1024      # 파일 하나(서버 암호문 상한 14MB)
MAX_FILES = 3000                   # 공간 폴더에서 살펴보는 파일 수
SETTLE = 1.5                       # 막 쓰고 있는 파일은 이만큼(초) 지난 뒤 올린다
UPLOADS_PER_ROUND = 40             # 한 번에 올리는 파일 수(나머지는 다음 차례)
RETRY_SECONDS = 60                 # 저장 공간 부족 등으로 못 올린 파일을 다시 시도하는 간격
MASS_DELETE = 20                   # 한 번에 이보다 많이(절반 넘게) 사라지면 지운 것으로 보지 않고 서버에서 다시 받는다
SKIP_DIRS = {".git", "node_modules", "__pycache__", ".venv", "venv", ".mypy_cache", ".pytest_cache", ".poschat",
             ".ipynb_checkpoints"}
SKIP_NAMES = {"thumbs.db", "desktop.ini"}
CASE_INSENSITIVE = sys.platform in ("win32", "darwin")
# 2.9.7 보안: 보이지 않는 글자·방향 바꾸는 글자(확장자를 숨기는 'invoice\u202egpj.exe' 등)와 Windows 예약 이름은 받지 않는다
HIDDEN_CHARS = re.compile("[\u200b-\u200f\u202a-\u202e\u2060-\u2064\u2066-\u2069\ufeff]")
WIN_RESERVED = re.compile(r"^(con|prn|aux|nul|com[0-9¹²³]|lpt[0-9¹²³])(\..*)?$", re.I)
NAME_MAX, PATH_MAX = 120, 240      # Windows 경로 길이(260)를 넘지 않게
TRASH = ".poschat/trash"           # 다른 사람이 지운 파일은 여기로 옮겨 둔다(30일 뒤 정리)
TRASH_DAYS = 30


class DriveError(Exception):
    pass


def norm(rel):
    """폴더 안 상대 경로를 드라이브 경로로(슬래시, 유니코드 NFC — 맥의 한글 파일 이름도 같은 항목이 되게)."""
    return unicodedata.normalize("NFC", str(rel).replace("\\", "/"))


def valid(path):
    """드라이브 경로로 쓸 수 있는가(모든 OS에서 만들 수 있는 이름, .. 없음, 깊이 12까지)."""
    import attachments
    if not isinstance(path, str) or not path or len(path) > PATH_MAX or path.startswith("/") or HIDDEN_CHARS.search(path):
        return False
    parts = path.split("/")
    if len(parts) > 12:
        return False
    for p in parts:
        if p in ("", ".", "..") or p.startswith(".") or attachments._safe_name(p) != p or len(p) > NAME_MAX:
            return False
        if WIN_RESERVED.match(p) or p.casefold() in SKIP_DIRS:    # 올리지 않는 폴더(.git·venv 등)에 몰래 심지 못하게
            return False
    return True


def _sha(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def _inside(folder, target):
    """target이 folder 안인가(심볼릭 링크를 따라간 실제 위치로)."""
    root = Path(folder).resolve()
    real = Path(target).resolve()
    return real == root or root in real.parents


def _write(dest, data, folder=None, foreign=False):
    if folder is not None and not _inside(folder, dest.parent if dest.parent.exists() else folder):
        raise OSError("공간 폴더 밖을 가리키는 경로입니다.")     # 2.9.7 보안: 링크된 폴더로 밖에 쓰지 않는다
    dest.parent.mkdir(parents=True, exist_ok=True)
    if folder is not None and not _inside(folder, dest.parent):
        raise OSError("공간 폴더 밖을 가리키는 경로입니다.")
    if dest.is_symlink():
        dest.unlink()
    tmp = dest.with_name(dest.name + ".part")
    tmp.write_bytes(data)
    os.replace(tmp, dest)
    if foreign and sys.platform == "win32":
        try:   # 2.9.7 보안: 다른 사람이 올린 파일은 '인터넷에서 받은 파일'로 표시(실행하면 Windows가 경고한다)
            with open(str(dest) + ":Zone.Identifier", "w", encoding="ascii") as f:
                f.write("[ZoneTransfer]\r\nZoneId=3\r\n")
        except OSError:
            pass


def scan(folder, limit=MAX_FILES):
    """폴더의 파일 {드라이브 경로: (실제 상대 경로, 크기, 바뀐 시각 ns)}와, 다 보지 못했는지(너무 많음)."""
    out, folder = {}, Path(folder)
    if not folder.is_dir():
        return out, False
    for root, dirs, files in os.walk(folder):
        dirs[:] = sorted(d for d in dirs if not d.startswith(".") and d not in SKIP_DIRS)
        for f in sorted(files):
            if f.startswith(".") or f.endswith(".part") or f.lower() in SKIP_NAMES:
                continue
            p = Path(root) / f
            if p.is_symlink():        # 2.9.7 보안: 링크(예: ~/.ssh/id_rsa를 가리킴)는 올리지 않는다
                continue
            try:
                st = p.stat()
            except OSError:
                continue
            rel = p.relative_to(folder).as_posix()
            out[norm(rel)] = (rel, st.st_size, int(st.st_mtime_ns))
            if len(out) >= limit:
                return out, True
    return out, False


class Drive:
    """공간 하나의 드라이브. 받기·올리기·목록은 공간마다 한 번에 하나(lock)."""

    def __init__(self, room_id, key, folder, me):
        self.rid, self.key, self.folder, self.me = room_id, key, Path(folder), me
        self.lock = threading.RLock()
        self.used, self.cap = 0, 0
        self.state = self._read()

    # ---- 상태 ----

    def _path(self):
        return self.folder / STATE

    def _read(self):
        try:
            st = json.loads(self._path().read_text(encoding="utf-8"))
            if isinstance(st, dict) and isinstance(st.get("files"), dict):
                st.setdefault("cursor", 0)
                st.setdefault("errors", {})
                return st
        except (OSError, ValueError):
            pass
        return {"cursor": 0, "files": {}, "errors": {}}

    def save(self):
        try:
            self._path().parent.mkdir(parents=True, exist_ok=True)
            storage._write_text(self._path(), json.dumps(self.state, ensure_ascii=False))
        except OSError:
            pass

    @property
    def files(self):
        return self.state["files"]

    def _local(self, path, rec=None):
        rec = rec if rec is not None else self.files.get(path) or {}
        local = rec.get("local") or path
        if not valid(norm(local)):        # 2.9.7 보안: 상태 파일의 경로도 폴더 안만
            local = path
        return self.folder / local

    def _record(self, path, entry, seq, sha, by, at, local=None, ver=None):
        p = self.folder / (local or path)
        st = p.stat()
        self.files[path] = {"entry": entry, "seq": seq, "sha": sha, "size": st.st_size, "mtime": int(st.st_mtime_ns),
                            "by": by, "at": at, "local": local or path, **({"ver": ver} if isinstance(ver, int) else {})}
        self.state["errors"].pop(path, None)

    def _tomb(self, path, entry, seq, by="", at=0, ver=None):
        self.files[path] = {"entry": entry, "seq": seq, "deleted": True, "by": by, "at": at,
                            **({"ver": ver} if isinstance(ver, int) else {})}

    def _next_ver(self, rec):
        """올릴 때 붙이는 항목 버전: 내가 아는 마지막 버전 + 1(받는 쪽은 이보다 오래된 것을 거절한다)."""
        return int((rec or {}).get("ver") or 0) + 1

    def _conflict_name(self, path):
        p = Path(path)
        who = (self.me.split("@")[0] or "나")[:20]
        stamp = time.strftime("%m-%d %H%M")
        for i in range(1, 100):
            extra = f" {i}" if i > 1 else ""
            cand = p.with_name(f"{p.stem} (충돌 {who} {stamp}{extra}){p.suffix}").as_posix()
            if not (self.folder / cand).exists() and cand not in self.files:
                return cand
        raise DriveError("충돌 사본 이름을 만들지 못했습니다.")

    def _case_clash(self, path):
        if not CASE_INSENSITIVE:
            return False
        low = path.casefold()
        return any(p != path and p.casefold() == low and not r.get("deleted") for p, r in self.files.items())

    # ---- 받기 ----

    def pull(self):
        """서버에서 바뀐 항목을 받아 폴더에 맞춘다. 바뀐 것이 있으면 True."""
        import account
        with self.lock:
            changed = False
            for _ in range(200):
                page = account.drive_list(self.rid, self.state["cursor"])
                self.used, self.cap = int(page.get("used") or 0), int(page.get("cap") or 0)
                for e in page.get("entries") or []:
                    changed = self._apply_safely(e) or changed
                    self.state["cursor"] = max(self.state["cursor"], int(e["seq"]))
                if not page.get("more"):
                    break
            retry = self.state.setdefault("retry", {})
            for entry, e in list(retry.items()):      # 지난번에 쓰지 못한 항목(파일이 잠겨 있었다 등)
                retry.pop(entry, None)
                changed = self._apply_safely(e) or changed
            self._clean_trash()
            self.save()
            return changed

    def _apply_safely(self, e):
        """2.9.7 보안: 항목 하나가 실패해도(쓸 수 없는 이름, 잠긴 파일) 나머지 동기화는 계속한다. 실패한 것은 다음에 다시."""
        try:
            return bool(self._apply(e))
        except OSError as err:
            if isinstance(e, dict) and isinstance(e.get("entry"), str):
                self.state.setdefault("retry", {})[e["entry"]] = e
                self.state["errors"][f"#{e['entry'][:12]}"] = {"reason": f"받지 못했습니다: {err}"[:200], "at": time.time()}
            return False

    def _trash(self, local):
        """다른 사람이 지운 파일: 바로 없애지 않고 .poschat/trash로 옮겨 둔다(악의적인 지우기·실수에서 되살릴 수 있게)."""
        dest = self.folder / TRASH / time.strftime("%Y%m%d-%H%M%S") / local.relative_to(self.folder)
        dest.parent.mkdir(parents=True, exist_ok=True)
        os.replace(local, dest)

    def _clean_trash(self):
        import shutil
        root = self.folder / TRASH
        try:
            for d in root.iterdir():
                if d.is_dir() and time.time() - d.stat().st_mtime > TRASH_DAYS * 86400:
                    shutil.rmtree(d, ignore_errors=True)
        except OSError:
            pass

    def _apply(self, e):
        import account
        import e2e
        try:
            entry, seq = str(e["entry"]), int(e["seq"])
            meta = e2e.room_open(e["meta"], self.key, self.rid)
            path = meta["path"]
        except Exception:        # 깨진 항목 하나로 멈추지 않는다
            return False
        if not valid(path) or e2e.drive_entry(self.key, self.rid, path) != entry:
            return False         # 경로와 항목 id가 맞지 않는다(잘못되었거나 조작됨)
        rec = self.files.get(path)
        if rec and rec.get("seq", 0) >= seq and not rec.get("restore"):
            return False         # 이미 맞춘 버전(내가 올린 것 등). 그 뒤 내 쪽에서 바꾼 것은 올리기가 맡는다
        # 2.9.7 보안: 서버의 '지움' 표시와 암호문 안의 표시가 같아야 하고, 버전(ver)이 내가 아는 것보다 새것이어야 한다
        #  (서버가 옛 암호문을 새 번호로 다시 내밀어 파일을 되돌리거나 지우지 못하게)
        if bool(e.get("deleted")) != (meta.get("deleted") is True):
            return False
        ver, known = meta.get("ver"), (rec or {}).get("ver")
        if isinstance(known, int) and not rec.get("restore"):
            if isinstance(ver, int) and ver <= known:
                return False
            # 2.9.6 앱이 올린 항목(ver 없음)은 시각이 더 나중이어야 한다(옛 암호문 되풀이 방지). 버전은 아는 것을 이어 간다
            if not isinstance(ver, int):
                if float(meta.get("at") or 0) <= float(rec.get("at") or 0):
                    return False
                ver = known
        # 고친 사람: 서버가 확인한 회원(2.9.7 서버가 알려 줌). 없으면 암호문 안의 이름
        by, at = str(e.get("by") or meta.get("by") or "")[:120], float(meta.get("at") or 0)
        local = self._local(path, rec)
        exists = local.is_file()
        cur = None
        if exists:
            st = local.stat()
            if rec and not rec.get("deleted") and rec.get("size") == st.st_size and rec.get("mtime") == int(st.st_mtime_ns):
                cur = rec.get("sha")
            else:
                cur = _sha(local)
        if e.get("deleted"):
            if exists and rec and not rec.get("deleted") and cur == rec.get("sha"):
                self._trash(local)
                self._prune_dirs(local.parent)
            # 내 쪽에서 고쳤거나 처음 보는 파일이면 남겨 둔다(다음 올리기에서 이 버전 위에 다시 올라간다)
            self._tomb(path, entry, seq, by, at, ver)
            return True
        sha = str(meta.get("sha") or "")
        if exists and cur == sha:
            self._record(path, entry, seq, sha, by, at, rec.get("local") if rec else None, ver)
            return True
        if self._case_clash(path):
            self.state["errors"][path] = {"reason": "이 PC에서는 대소문자만 다른 이름을 함께 둘 수 없어 받지 못했습니다.", "at": time.time()}
            return False
        try:
            got = account.drive_get(self.rid, entry)
        except account.AccountError as err:
            if err.status == 404:     # 그 사이 지워졌다: 뒤의 항목이 알려 준다
                return False
            raise
        if int(got.get("seq") or 0) != seq:   # 그 사이 더 새 버전이 올라왔다: 뒤의 항목에서 받는다
            return False
        data = e2e.drive_open_file(got["body"], self.key, self.rid, entry)
        if len(data) > FILE_BYTES + 1024 or hashlib.sha256(data).hexdigest() != sha:
            return False
        dirty = exists and (rec is None or rec.get("deleted") or cur != rec.get("sha"))
        if dirty:                # 내 쪽에서도 바꿨다: 내 것은 충돌 사본으로 남기고(다음에 올라간다), 서버 것을 제자리에
            os.replace(local, self.folder / self._conflict_name(path))
        _write(local, data, self.folder, foreign=by != self.me)
        self._record(path, entry, seq, sha, by, at, (rec or {}).get("local"), ver)
        return True

    def _prune_dirs(self, d):
        try:
            while d != self.folder and self.folder in d.parents and not any(d.iterdir()):
                d.rmdir()
                d = d.parent
        except OSError:
            pass

    # ---- 올리기 ----

    def push(self, settle=None):
        """폴더에서 바뀐 파일을 올리고 지운 파일을 알린다. (바뀐 것이 있는가, 받아 와야 하는가)."""
        import account
        import e2e
        settle = SETTLE if settle is None else settle
        with self.lock:
            local, truncated = scan(self.folder)
            now = time.time()
            changed = need_pull = False
            uploads = 0
            errors = self.state["errors"]
            for path, (rel, size, mtime) in local.items():
                rec = self.files.get(path)
                if rec and not rec.get("deleted") and rec.get("size") == size and rec.get("mtime") == mtime:
                    continue
                err = errors.get(path)
                if err and err.get("size") == size and err.get("mtime") == mtime and now < err.get("until", float("inf")):
                    continue
                if now - mtime / 1e9 < settle:
                    continue
                if not valid(path):
                    errors[path] = {"reason": "이름에 다른 OS에서 쓸 수 없는 글자가 있어 공유하지 않았습니다.",
                                    "size": size, "mtime": mtime}
                    continue
                if size > FILE_BYTES:
                    errors[path] = {"reason": f"{FILE_BYTES // 1024 // 1024}MB가 넘어 공유하지 않았습니다(내 PC에만 있습니다).",
                                    "size": size, "mtime": mtime}
                    continue
                if self._case_clash(path):
                    errors[path] = {"reason": "대소문자만 다른 같은 이름의 파일이 이미 있어 공유하지 않았습니다.",
                                    "size": size, "mtime": mtime}
                    continue
                try:
                    data = (self.folder / rel).read_bytes()
                except OSError:
                    continue
                sha = hashlib.sha256(data).hexdigest()
                if rec and not rec.get("deleted") and sha == rec.get("sha"):
                    rec.update(size=size, mtime=mtime)       # 내용은 같다(시각만 바뀜)
                    continue
                entry = e2e.drive_entry(self.key, self.rid, path)
                ver = self._next_ver(rec)
                meta = e2e.room_seal({"path": path, "sha": sha, "size": len(data), "by": self.me, "at": now, "ver": ver},
                                     self.key, self.rid)
                try:
                    seq = account.drive_put(self.rid, entry, (rec or {}).get("seq", 0), meta,
                                            e2e.drive_seal_file(data, self.key, self.rid, entry))
                except account.AccountError as err:
                    if err.status == 409:
                        need_pull = True
                        continue
                    if err.status in (400, 413, 507):
                        errors[path] = {"reason": str(err), "size": size, "mtime": mtime, "until": now + RETRY_SECONDS}
                        continue
                    raise
                self.files[path] = {"entry": entry, "seq": seq, "sha": sha, "size": size, "mtime": mtime,
                                    "by": self.me, "at": now, "local": rel, "ver": ver}
                errors.pop(path, None)
                changed = True
                uploads += 1
                if uploads >= UPLOADS_PER_ROUND:
                    self.save()
                    return changed, need_pull
            for path in [p for p in errors if p not in local]:
                errors.pop(path, None)
            gone = [p for p, r in self.files.items() if not r.get("deleted") and p not in local]
            live = sum(1 for r in self.files.values() if not r.get("deleted"))
            if gone and (truncated or not self.folder.is_dir() or (len(gone) > MASS_DELETE and len(gone) * 2 > live)):
                # 폴더가 통째로 없어졌거나 한꺼번에 많이 사라졌다: 지운 것으로 퍼뜨리지 않고 서버에서 다시 받는다
                if not truncated:
                    for p in gone:
                        self.files[p].update(mtime=-1, restore=True)
                    self.state["cursor"] = 0
                    need_pull = True
                gone = []
            for path in gone:
                rec = self.files[path]
                ver = self._next_ver(rec)
                meta = e2e.room_seal({"path": path, "deleted": True, "by": self.me, "at": now, "ver": ver}, self.key, self.rid)
                try:
                    seq = account.drive_put(self.rid, rec["entry"], rec.get("seq", 0), meta)
                except account.AccountError as err:
                    if err.status == 409:      # 그 사이 다른 사람이 고쳤다: 고친 것이 이긴다(다시 받는다)
                        need_pull = True
                        continue
                    raise
                self._tomb(path, rec["entry"], seq, self.me, now, ver)
                changed = True
            self.save()
            return changed, need_pull

    def sync(self, settle=None):
        """받고 올린다(올릴 때 그 사이 바뀐 것이 있으면 한 번 더). 바뀐 것이 있으면 True."""
        changed = self.pull()
        pushed, need_pull = self.push(settle)
        if need_pull:
            changed = self.pull() or changed
            pushed = self.push(settle)[0] or pushed
        return changed or pushed

    # ---- 화면 ----

    def snapshot(self):
        with self.lock:
            return {p: r.get("seq", 0) for p, r in self.files.items()}

    def changes_since(self, before):
        """before(snapshot) 뒤에 이 기기에서 올리거나 지운 파일: (바뀐 경로들, 지운 경로들)."""
        with self.lock:
            changed, deleted = [], []
            for p, r in self.files.items():
                if r.get("by") != self.me or r.get("seq", 0) == before.get(p, 0):
                    continue
                (deleted if r.get("deleted") else changed).append(p)
            return sorted(changed), sorted(deleted)

    def listing(self):
        """패널에 보일 목록: 드라이브에 있는 파일 + 아직 올리지 못한 파일."""
        with self.lock:
            local, _ = scan(self.folder)
            out = []
            for p, r in self.files.items():
                if r.get("deleted"):
                    continue
                l = local.get(p)
                status = "synced"
                if l is None:
                    status = "missing"
                elif l[1] != r.get("size") or l[2] != r.get("mtime"):
                    status = "pending"
                out.append({"path": p, "size": r.get("size", 0) if l is None else l[1], "by": r.get("by", ""),
                            "at": r.get("at", 0), "status": status})
            for p, (rel, size, mtime) in local.items():
                r = self.files.get(p)
                if r and not r.get("deleted"):
                    continue
                err = self.state["errors"].get(p)
                out.append({"path": p, "size": size, "by": self.me, "at": mtime / 1e9,
                            "status": "error" if err else "pending", **({"reason": err["reason"]} if err else {})})
            out.sort(key=lambda x: x["path"].casefold())
            return {"files": out, "used": self.used, "cap": self.cap}

    def local_file(self, path):
        """화면에서 고른 경로의 이 기기 파일(폴더 밖이면 오류)."""
        path = norm(path or "")
        target = (self.folder / (self.files.get(path, {}).get("local") or path)) if path else self.folder
        root = self.folder.resolve()
        resolved = target.resolve()
        if resolved != root and root not in resolved.parents:
            raise DriveError("공간 폴더 밖의 경로입니다.")
        return target

    def remove(self, path):
        """파일이나 폴더(그 안의 파일 모두)를 지운다. 다음 올리기에서 모두에게 지워진다."""
        import shutil
        with self.lock:
            target = self.local_file(path)
            if target == self.folder:
                raise DriveError("드라이브 전체는 지울 수 없습니다.")
            if target.is_dir():
                shutil.rmtree(target)
            elif target.exists():
                target.unlink()
            self._prune_dirs(target.parent)


def unique_dest(folder, rel):
    """올린 파일을 둘 자리: 같은 이름이 있으면 '이름 (2).확장자'."""
    dest = Path(folder) / rel
    if not dest.exists():
        return dest
    for i in range(2, 1000):
        cand = dest.with_name(f"{dest.stem} ({i}){dest.suffix}")
        if not cand.exists():
            return cand
    raise DriveError("같은 이름의 파일이 너무 많습니다.")


def clean_dir(rel):
    """화면이 고른 드라이브 안 폴더(올릴 곳)를 정리한다."""
    import attachments
    parts = [attachments._safe_name(x) for x in re.split(r"[\\/]+", str(rel or "")) if x not in ("", ".", "..")]
    return "/".join(p for p in parts if not p.startswith("."))[:300]
