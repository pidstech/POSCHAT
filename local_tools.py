# SPDX-FileCopyrightText: 2026 Beomjoon Kim
# SPDX-License-Identifier: AGPL-3.0-only
"""로컬 모델의 도구 호출(2.8): Ollama의 공식 tool calling으로 에이전트 단계를 고르게 한다.

에이전트(agent.py·code_agent.py·desktop·browser·MCP)는 프롬프트에 도구를 이런 줄로 나열한다:
    {"action": "web_search", "query": "검색어", "limit": 8}  웹 검색(제목·주소·요약)
tools_from_prompt가 이 줄들을 읽어 Ollama 도구 정의(JSON 스키마, 예시 값으로 형식을 추정)를 만들고, 모델이 부른 도구는 to_action이
예전과 같은 {"action": 이름, ...} JSON 글로 바꾼다. 그래서 에이전트 루프·승인·안전 규칙은 그대로이고, 도구를 지원하지 않는 모델은
예전처럼 JSON 글로 답한다. 작은 모델이 JSON 꼴을 틀리는 일(끝 쉼표·따옴표·줄바꿈)을 실행기의 구조화된 출력으로 줄이는 것이 목적이다.
"""
import json
import re

MAX_TOOLS = 96
MAX_DESC = 400
ACTION_LINE_RE = re.compile(r'^\s*(\{\s*"action"\s*:\s*"([A-Za-z0-9_.:\-]+)"[^\n]*)$', re.M)
_DECODER = json.JSONDecoder()


def _type_of(value):
    if isinstance(value, bool):
        return {"type": "boolean"}
    if isinstance(value, int):
        return {"type": "integer"}
    if isinstance(value, float):
        return {"type": "number"}
    if isinstance(value, list):
        return {"type": "array", "items": _type_of(value[0]) if value else {}}
    if isinstance(value, dict):
        return {"type": "object"}
    return {"type": "string"}


def tools_from_prompt(prompt):
    """프롬프트의 도구 줄 → Ollama tools 목록. 도구 줄이 없으면 []."""
    tools, seen = [], set()
    for m in ACTION_LINE_RE.finditer(str(prompt or "")):
        line, name = m.group(1), m.group(2)
        if name in seen:
            continue
        try:
            example, end = _DECODER.raw_decode(line)
        except ValueError:
            continue
        if not isinstance(example, dict) or example.get("action") != name:
            continue
        seen.add(name)
        desc = " ".join(line[end:].split())[:MAX_DESC] or name
        props = {}
        for key, value in example.items():
            if key == "action":
                continue
            prop = _type_of(value)
            if isinstance(value, str) and value:
                prop["description"] = f"예: {value}"[:200]
            elif not isinstance(value, (dict, list)):
                prop["description"] = f"예: {json.dumps(value, ensure_ascii=False)}"
            props[key] = prop
        tools.append({"type": "function", "function": {"name": name, "description": desc,
                                                       "parameters": {"type": "object", "properties": props, "required": []}}})
        if len(tools) >= MAX_TOOLS:
            break
    return tools


def to_action(tool_calls, names=None):
    """Ollama의 message.tool_calls → 에이전트 단계 JSON 글(첫 호출만: 한 단계에 한 동작). 쓸 수 없으면 ""."""
    for call in tool_calls or []:
        fn = (call or {}).get("function") if isinstance(call, dict) else None
        if not isinstance(fn, dict):
            continue
        name = str(fn.get("name") or "").strip()
        if not name or (names is not None and name not in names):
            continue
        args = fn.get("arguments")
        if isinstance(args, str):
            try:
                args = json.loads(args)
            except ValueError:
                args = {}
        args = args if isinstance(args, dict) else {}
        args.pop("action", None)
        return json.dumps({"action": name, **args}, ensure_ascii=False)
    return ""
