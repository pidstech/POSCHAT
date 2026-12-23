# SPDX-FileCopyrightText: 2026 Beomjoon Kim
# SPDX-License-Identifier: AGPL-3.0-only
"""2.9.11 Agents: 사용자가 만든 에이전트(이름·지시문·모델·권한)를 저장한다.

사이드바의 Agents 화면(web/agents.js)에서 만들고 고치며, 입력란의 에이전트 선택에서 모델처럼 대화마다 고른다
(대화의 thread["agent"]: "none" 일반 대화 | "default" 기본 에이전트 | 만든 에이전트의 id).
파일은 앱 데이터 폴더의 agents.json 하나.
"""
import json
import secrets
import threading
import time

import storage

NONE, DEFAULT = "none", "default"
PERMISSIONS = ("full", "read")          # full: 기본 에이전트와 같음 · read: 읽기·검색만(파일 수정·명령 실행 없음)
MAX_AGENTS = 50
LIMITS = {"name": 40, "description": 200, "instructions": 8000, "model": 120}
LABELS = {"name": "이름", "description": "설명", "instructions": "지시문", "model": "모델"}
_lock = threading.Lock()


class AgentStoreError(Exception):
    pass


def _path():
    return storage.APP_DIR / "agents.json"


def load():
    try:
        data = json.loads(_path().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    return [a for a in data if isinstance(a, dict) and a.get("id") and a.get("name")] if isinstance(data, list) else []


def _write(items):
    p = _path()
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_suffix(".tmp")
    tmp.write_text(json.dumps(items, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(p)


def get(agent_id):
    return next((a for a in load() if a["id"] == agent_id), None)


def clean(data):
    data = data if isinstance(data, dict) else {}
    out = {}
    for key, limit in LIMITS.items():
        value = str(data.get(key) or "").strip()
        if len(value) > limit:
            raise AgentStoreError(f"{LABELS[key]}이 너무 깁니다({limit}자까지).")
        out[key] = value
    if not out["name"]:
        raise AgentStoreError("에이전트 이름을 적어 주세요.")
    if out["name"].lower() in (NONE, DEFAULT) or out["name"] in ("일반 대화", "기본 에이전트"):
        raise AgentStoreError("이 이름은 쓸 수 없습니다. 다른 이름을 적어 주세요.")
    permission = str(data.get("permission") or "full")
    if permission not in PERMISSIONS:
        raise AgentStoreError("알 수 없는 권한입니다.")
    out["permission"] = permission
    return out


def save(data):
    """새로 만들거나(id 없음) 고친다. 저장한 에이전트를 돌려준다."""
    fields = clean(data)
    agent_id = str((data or {}).get("id") or "")
    with _lock:
        items = load()
        if any(a["name"] == fields["name"] and a["id"] != agent_id for a in items):
            raise AgentStoreError(f"'{fields['name']}' 에이전트가 이미 있습니다.")
        if agent_id:
            item = next((a for a in items if a["id"] == agent_id), None)
            if item is None:
                raise AgentStoreError("에이전트를 찾을 수 없습니다(이미 지웠을 수 있습니다).")
            item.update(fields, updated=int(time.time()))
        else:
            if len(items) >= MAX_AGENTS:
                raise AgentStoreError(f"에이전트는 {MAX_AGENTS}개까지 만들 수 있습니다.")
            item = {"id": "ag_" + secrets.token_hex(6), **fields, "created": int(time.time()), "updated": int(time.time())}
            items.append(item)
        _write(items)
        return item


def delete(agent_id):
    with _lock:
        items = load()
        kept = [a for a in items if a["id"] != agent_id]
        if len(kept) == len(items):
            raise AgentStoreError("에이전트를 찾을 수 없습니다.")
        _write(kept)


def resolve(choice, agent_mode_default=True):
    """대화에 저장된 선택 → (에이전트로 일하는지, 만든 에이전트 dict 또는 None).
    선택이 없으면(2.9.11 전 대화) 예전 위쪽 스위치 값(agent_mode)을 따른다. 지운 에이전트면 기본 에이전트로."""
    choice = str(choice or "")
    if not choice:
        return bool(agent_mode_default), None
    if choice == NONE:
        return False, None
    if choice == DEFAULT:
        return True, None
    return True, get(choice)


def prompt_block(agent):
    """에이전트 지시문을 프롬프트에 넣을 글."""
    if not agent:
        return ""
    lines = [f"[에이전트: {agent['name']}] 사용자가 만든 에이전트로 일합니다. 아래 지시를 따르세요(안전 규칙과 승인 절차가 우선합니다)."]
    if agent.get("description"):
        lines.append(f"역할: {agent['description']}")
    if agent.get("instructions"):
        lines.append(agent["instructions"])
    if agent.get("permission") == "read":
        lines.append("이 에이전트는 읽기 전용입니다. 파일을 만들거나 고치지 말고, 명령을 실행하지 말고, 읽고 찾아서 답하세요.")
    return "\n".join(lines)
