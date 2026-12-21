# SPDX-FileCopyrightText: 2026 Beomjoon Kim
# SPDX-License-Identifier: AGPL-3.0-only
"""2.9: 사용자 훅 — 에이전트의 단계 앞뒤, 요청을 보낼 때, 답을 마칠 때 사용자가 정한 명령을 실행한다(POSCHAT CLI).

설정(cli_settings.json 또는 작업 폴더의 .poschat/settings.json — 프로젝트 훅은 allow 규칙처럼 처음 한 번 믿을지 묻는다)
    {"hooks": {
        "PreToolUse":       [{"matcher": "edit|write|multi_edit", "command": "python check.py", "timeout": 60}],
        "PostToolUse":      [{"matcher": "edit|multi_edit", "command": "ruff format $POSCHAT_FILE"}],
        "UserPromptSubmit": [{"command": "..."}],
        "Stop":             [{"command": "pytest -q"}]}}

- matcher: 단계 이름 정규식(전체 일치). 비우거나 "*"면 모두.
- 훅은 표준 입력으로 JSON을 받는다: event, tool, args, output(PostToolUse), prompt(UserPromptSubmit), answer(Stop), cwd, session_id.
  환경 변수: POSCHAT_HOOK_EVENT, POSCHAT_PROJECT_DIR, POSCHAT_TOOL, POSCHAT_FILE(args.path가 있으면).
- 종료 코드 0: 통과. UserPromptSubmit의 표준 출력은 요청에 [훅이 더한 맥락]으로 붙는다.
- 종료 코드 2: 막음. PreToolUse는 단계를 실행하지 않고, PostToolUse는 표준 에러를 모델에 피드백으로, UserPromptSubmit은 요청을 보내지 않고,
  Stop은 표준 에러를 피드백으로 주고 한 번 더 일하게 한다(최대 STOP_ROUNDS번).
- 그 밖의 종료 코드: 경고만 보이고 계속한다.
"""
import json
import os
import re
import subprocess

EVENTS = ("PreToolUse", "PostToolUse", "UserPromptSubmit", "Stop")
DEFAULT_TIMEOUT = 60
MAX_TIMEOUT = 600
MAX_TEXT = 8000
STOP_ROUNDS = 2
BLOCK = 2


def parse(raw):
    """설정의 hooks 값 → {event: [{"matcher", "command", "timeout"}]}. 잘못된 항목은 ValueError."""
    out = {}
    if not raw:
        return out
    if not isinstance(raw, dict):
        raise ValueError("hooks는 {이벤트: [훅]} 꼴이어야 합니다.")
    for event, items in raw.items():
        if event not in EVENTS:
            raise ValueError(f"모르는 훅 이벤트: {event} (쓸 수 있는 것: {', '.join(EVENTS)})")
        if isinstance(items, dict):
            items = [items]
        for item in items or []:
            if not isinstance(item, dict) or not str(item.get("command") or "").strip():
                raise ValueError(f"{event} 훅에 command가 없습니다.")
            matcher = str(item.get("matcher") or "*").strip()
            try:
                re.compile(matcher if matcher != "*" else ".*")
            except re.error as e:
                raise ValueError(f"{event} 훅의 matcher가 정규식이 아닙니다: {e}")
            try:
                timeout = max(1, min(MAX_TIMEOUT, int(item.get("timeout") or DEFAULT_TIMEOUT)))
            except (TypeError, ValueError):
                timeout = DEFAULT_TIMEOUT
            out.setdefault(event, []).append({"matcher": matcher, "command": str(item["command"]), "timeout": timeout})
    return out


def merge(*configs):
    out = {}
    for c in configs:
        for event, items in (c or {}).items():
            out.setdefault(event, []).extend(items)
    return out


def _clip(text):
    text = str(text or "")
    return text if len(text) <= MAX_TEXT else text[:MAX_TEXT] + f"\n…({len(text):,}자 중 앞부분)"


class Hooks:
    def __init__(self, config, cwd, session_id="", note=None):
        self.config = config or {}
        self.cwd = str(cwd)
        self.session_id = session_id
        self.note = note or (lambda text: None)   # 경고를 보일 곳

    def __bool__(self):
        return any(self.config.values())

    def _matching(self, event, tool=""):
        for h in self.config.get(event) or []:
            m = h["matcher"]
            if m in ("", "*") or not tool or re.fullmatch(m, tool):
                yield h

    def _run(self, hook, event, payload, tool=""):
        data = {"event": event, "cwd": self.cwd, "session_id": self.session_id, **payload}
        env = dict(os.environ, POSCHAT_HOOK_EVENT=event, POSCHAT_PROJECT_DIR=self.cwd, POSCHAT_TOOL=tool or "")
        path = (payload.get("args") or {}).get("path") if isinstance(payload.get("args"), dict) else None
        if path:
            env["POSCHAT_FILE"] = os.path.join(self.cwd, str(path))
        try:
            p = subprocess.run(hook["command"], shell=True, cwd=self.cwd, input=json.dumps(data, ensure_ascii=False, default=str),
                               capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=hook["timeout"], env=env)
        except subprocess.TimeoutExpired:
            self.note(f"훅이 {hook['timeout']}초 안에 끝나지 않아 건너뜁니다({event}): {hook['command']}")
            return None, "", ""
        except OSError as e:
            self.note(f"훅을 실행하지 못했습니다({event}): {e}")
            return None, "", ""
        if p.returncode not in (0, BLOCK):
            self.note(f"훅이 종료 코드 {p.returncode}로 끝났습니다({event}): {hook['command']}\n{_clip(p.stderr).strip()}")
        return p.returncode, p.stdout, p.stderr

    def _blocked(self, event, payload, tool=""):
        """훅을 차례로 실행한다. 막은 훅이 있으면 그 까닭(표준 에러, 없으면 표준 출력), 아니면 None. 통과 훅의 표준 출력도 돌려준다."""
        outs = []
        for hook in self._matching(event, tool):
            code, out, err = self._run(hook, event, payload, tool)
            if code == BLOCK:
                return _clip((err or out).strip() or f"훅이 막았습니다: {hook['command']}"), outs
            if code == 0 and out.strip():
                outs.append(out.strip())
        return None, outs

    # ---- 에이전트가 부르는 것 ----

    def pre(self, tool, args):
        reason, _ = self._blocked("PreToolUse", {"tool": tool, "args": args}, tool)
        return reason

    def post(self, tool, args, output):
        reason, _ = self._blocked("PostToolUse", {"tool": tool, "args": args, "output": _clip(output)}, tool)
        return reason

    def prompt(self, text):
        """(막은 까닭 또는 None, 더할 맥락 글)"""
        reason, outs = self._blocked("UserPromptSubmit", {"prompt": text})
        return reason, _clip("\n\n".join(outs))

    def stop(self, answer):
        reason, _ = self._blocked("Stop", {"answer": _clip(answer)})
        return reason
