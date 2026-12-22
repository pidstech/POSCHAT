# SPDX-FileCopyrightText: 2026 Beomjoon Kim
# SPDX-License-Identifier: AGPL-3.0-only
"""POSCHAT CLI 2.8 보조: 세션 저장·이어 하기, 권한 규칙, @파일 첨부, 프로젝트 설정(.poschat/settings.json).

세션(SessionStore)
- 요청을 마칠 때마다 대화(기록·모델·모드·작업 폴더)를 앱 데이터 폴더의 cli_sessions/<id>.json에 저장한다.
- poschat -c: 이 작업 폴더의 가장 최근 세션을 이어 한다. poschat -r <id 앞부분>: 그 세션. 대화형 /resume.

권한 규칙(Rules)
- 'kind:패턴' 꼴. kind는 run(명령)·edit(파일 수정)·web(에이전트가 만든 웹 주소)·*(모두). 패턴은 fnmatch(* ?)이고
  run은 명령 글 전체, edit는 작업 폴더 기준 경로, web은 주소와 맞춘다. 예: run:pytest*, run:git status, edit:src/**, web:https://docs.python.org/*
- deny가 allow보다 앞선다. 위험한 명령·저절로 실행되는 설정 파일(승인 종류 exec)과 늘 묻는 승인은 allow 규칙으로 건너뛰지 않는다.
- 출처: 명령줄(--allow·--deny), 사용자 설정(앱 데이터 폴더의 cli_settings.json), 프로젝트(작업 폴더의 .poschat/settings.json).
  프로젝트 파일의 allow는 그 저장소를 만든 사람이 정한 것이라 처음 한 번 사용자에게 믿을지 묻고, 파일 내용의 해시로 기억한다
  (파일이 바뀌면 다시 묻는다). 물을 터미널이 없으면 프로젝트 allow는 쓰지 않는다. deny는 묻지 않고 따른다.
"""
import fnmatch
import hashlib
import json
import re
import secrets
import time
from pathlib import Path

import storage

KINDS = ("run", "edit", "web", "*")
APPROVAL_KIND = {"run": "run", "edit": "edit", "site": "web", "exec": None}   # exec는 규칙으로 허용하지 않는다(늘 묻기)
MAX_SESSIONS = 200
MENTION_RE = re.compile(r"(?<![\w@])@([^\s\"'`]+)")
MENTION_MAX_BYTES = 200_000
MENTION_MAX_FILES = 10


# ---- 세션 ----

class SessionStore:
    def __init__(self, root=None):
        self.root = Path(root) if root else storage.APP_DIR / "cli_sessions"

    def _path(self, sid):
        if not re.fullmatch(r"[0-9a-f]{12}", str(sid)):
            raise ValueError("세션 id가 올바르지 않습니다.")
        return self.root / f"{sid}.json"

    @staticmethod
    def new_id():
        return secrets.token_hex(6)

    def save(self, sid, data):
        self.root.mkdir(parents=True, exist_ok=True)
        data = {**data, "id": sid, "updated": time.time()}
        data.setdefault("created", data["updated"])
        tmp = self._path(sid).with_suffix(".tmp")
        tmp.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
        tmp.replace(self._path(sid))
        self._prune()

    def load(self, sid):
        try:
            return json.loads(self._path(sid).read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return None

    def list(self, workspace=None, limit=20):
        out = []
        for p in self.root.glob("*.json") if self.root.is_dir() else []:
            try:
                d = json.loads(p.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                continue
            if workspace is not None and d.get("workspace") != str(workspace):
                continue
            out.append(d)
        out.sort(key=lambda d: d.get("updated", 0), reverse=True)
        return out[:limit]

    def find(self, prefix, workspace=None):
        """id 앞부분 또는 /resume 목록의 번호(1부터)로 찾는다."""
        prefix = str(prefix or "").strip().lower()
        items = self.list(workspace, MAX_SESSIONS)
        if prefix.isdigit() and 0 < int(prefix) <= len(items) and len(prefix) <= 3:
            return items[int(prefix) - 1]
        hits = [d for d in self.list(None, MAX_SESSIONS) if d.get("id", "").startswith(prefix)] if prefix else []
        return hits[0] if len(hits) == 1 else None

    def latest(self, workspace):
        items = self.list(workspace, 1)
        return items[0] if items else None

    def _prune(self):
        items = self.list(None, 10_000)
        for d in items[MAX_SESSIONS:]:
            try:
                self._path(d["id"]).unlink()
            except (OSError, ValueError, KeyError):
                pass


def title_of(history):
    for m in history:
        if m.get("role") == "user":
            return " ".join(str(m.get("content") or "").split())[:60]
    return ""


# ---- 권한 규칙 ----

def parse_rule(text):
    kind, sep, pattern = str(text or "").strip().partition(":")
    kind = kind.strip().lower()
    if not sep or kind not in KINDS or not pattern.strip():
        raise ValueError(f"규칙은 'run:명령 패턴', 'edit:경로 패턴', 'web:주소 패턴' 꼴입니다: {text}")
    return kind, pattern.strip()


# 2.9.7 보안: 셸 연결·여러 줄 — code_project.CHAIN_RE와 같다(GUI의 rule_allows처럼)
CHAIN_SPLIT_RE = re.compile(r"[;&|`<>^\n\r()]|\$\(")


def chained(command):
    try:
        import code_project

        rx = code_project.CHAIN_RE
    except Exception:
        rx = CHAIN_SPLIT_RE
    return bool(rx.search(str(command or "")))


class Rules:
    def __init__(self, allow=(), deny=()):
        self.allow = [parse_rule(r) for r in allow]
        self.deny = [parse_rule(r) for r in deny]

    def extend(self, allow=(), deny=()):
        self.allow += [parse_rule(r) for r in allow]
        self.deny += [parse_rule(r) for r in deny]

    @staticmethod
    def subject(kind, title, detail):
        """승인 요청에서 규칙과 맞출 글(명령·경로·주소)."""
        if kind in ("run", "exec") and title == "명령 실행":
            # 2.9.7 보안: 첫 줄만이 아니라 명령 전체(둘째 줄부터 끝까지)와 맞춘다 — 'git status\npython evil.py' 우회 막기
            _, sep, rest = str(detail or "").partition("\n")
            return rest.strip() if sep else ""
        if kind == "site":
            return str(detail or "").splitlines()[0].strip() if detail else ""
        if ":" in str(title):
            return str(title).split(":", 1)[1].strip()
        return ""

    @staticmethod
    def _match(rules, kind, subject):
        return next((f"{k}:{p}" for k, p in rules if (k == "*" or k == kind) and fnmatch.fnmatchcase(subject, p)), "")

    def decide(self, approval_kind, title, detail):
        """("deny"|"allow"|"", 맞은 규칙). exec(위험)은 deny만 본다."""
        kind = APPROVAL_KIND.get(approval_kind)
        subj = self.subject(approval_kind, title, detail)
        if not subj:
            return "", ""
        deny_kind = kind or ("run" if title == "명령 실행" else "edit")
        # 2.9.7: 거부 규칙은 명령 전체·줄마다·연결된 명령마다 맞춰 본다(하나라도 맞으면 거부)
        parts = [subj] + ([x.strip() for x in CHAIN_SPLIT_RE.split(subj) if x.strip()] if deny_kind == "run" else [])
        hit = next((h for h in (self._match(self.deny, deny_kind, x) for x in parts) if h), "")
        if hit:
            return "deny", hit
        if kind is None:
            return "", ""
        if kind == "run" and chained(subj):
            return "", ""   # 2.9.7 보안: 여러 줄·셸 연결(; && || | ` $( > <)이 있으면 규칙으로 허용하지 않고 묻는다
        hit = self._match(self.allow, kind, subj)
        return ("allow", hit) if hit else ("", "")

    def describe(self):
        return [f"허용 {k}:{p}" for k, p in self.allow] + [f"거부 {k}:{p}" for k, p in self.deny]


# ---- 설정 파일 ----

def _read_json(path):
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def user_settings():
    return _read_json(storage.APP_DIR / "cli_settings.json")


def project_settings_path(workspace):
    return Path(workspace) / ".poschat" / "settings.json"


def project_settings(workspace):
    return _read_json(project_settings_path(workspace))


def _perm(settings):
    perm = settings.get("permissions") if isinstance(settings.get("permissions"), dict) else {}
    allow = [str(x) for x in perm.get("allow") or [] if isinstance(x, str)]
    deny = [str(x) for x in perm.get("deny") or [] if isinstance(x, str)]
    return allow, deny


def _trust_path():
    return storage.APP_DIR / "cli_trust.json"


def project_digest(workspace):
    try:
        return hashlib.sha256(project_settings_path(workspace).read_bytes()).hexdigest()
    except OSError:
        return ""


def is_trusted(workspace):
    digest = project_digest(workspace)
    return bool(digest) and _read_json(_trust_path()).get(str(Path(workspace).resolve())) == digest


def trust(workspace):
    data = _read_json(_trust_path())
    data[str(Path(workspace).resolve())] = project_digest(workspace)
    path = _trust_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")


def load_rules(workspace, cli_allow=(), cli_deny=(), ask_trust=None, note=None):
    """명령줄 + 사용자 설정 + 프로젝트 설정의 규칙. ask_trust(allow 목록) -> bool 은 프로젝트 allow를 믿을지 묻는다."""
    rules = Rules(cli_allow, cli_deny)
    rules.extend(*_perm(user_settings()))
    p_allow, p_deny = _perm(project_settings(workspace))
    rules.extend((), p_deny)
    if p_allow:
        if is_trusted(workspace):
            rules.extend(p_allow, ())
        elif ask_trust is not None and ask_trust(p_allow):
            trust(workspace)
            rules.extend(p_allow, ())
        elif note:
            note("프로젝트 설정(.poschat/settings.json)의 자동 허용 규칙은 쓰지 않습니다(믿는다고 답하지 않음).")
    return rules


def load_hooks(workspace, ask_trust=None, note=None):
    """2.9: 사용자 설정 + (믿는) 프로젝트 설정의 훅 → hooks.parse 꼴. 잘못된 설정은 ValueError."""
    import hooks as hooks_mod

    mine = hooks_mod.parse(user_settings().get("hooks"))
    project = hooks_mod.parse(project_settings(workspace).get("hooks"))
    if project:
        listing = [f"hook {ev}: {h['command']}" for ev, items in project.items() for h in items]
        if is_trusted(workspace):
            pass
        elif ask_trust is not None and ask_trust(listing):
            trust(workspace)
        else:
            if note:
                note("프로젝트 설정(.poschat/settings.json)의 훅은 실행하지 않습니다(믿는다고 답하지 않음).")
            project = {}
    return hooks_mod.merge(mine, project)


# ---- @파일 ----

def expand_mentions(text, workspace):
    """요청 속 @경로(작업 폴더 기준, 있는 파일만)의 내용을 요청 끝에 붙인다. (새 요청, 붙인 경로 목록)."""
    root = Path(workspace).resolve()
    blocks, used = [], []
    for m in MENTION_RE.finditer(str(text or "")):
        raw = m.group(1).rstrip(".,;:!?)")
        if raw in used or len(used) >= MENTION_MAX_FILES:
            continue
        p = (root / raw).resolve() if not Path(raw).is_absolute() else Path(raw).resolve()
        if not p.is_file():
            continue
        try:
            data = p.read_bytes()[:MENTION_MAX_BYTES + 1]
        except OSError:
            continue
        if _is_document(p) or b"\x00" in data[:4096]:
            content = _document_text(p)
            if content is None:
                continue
        else:
            content = data[:MENTION_MAX_BYTES].decode("utf-8", errors="replace")
            if len(data) > MENTION_MAX_BYTES:
                content += "\n…(파일이 길어 뒷부분을 잘랐습니다)"
        used.append(raw)
        blocks.append(f"[첨부 파일: {raw}]\n```\n{content}\n```")
    if not blocks:
        return text, []
    return str(text) + "\n\n" + "\n\n".join(blocks), used


def _is_document(path):
    try:
        import documents
        return documents.is_document(str(path))
    except Exception:
        return False


def _document_text(path):
    """PDF·Word·한글 같은 문서면 글을 뽑는다(앱의 documents 모듈). 못 읽으면 None."""
    try:
        import documents
        text = documents.extract_text(str(path))
    except Exception:
        return None
    return str(text)[:MENTION_MAX_BYTES] if text else None
