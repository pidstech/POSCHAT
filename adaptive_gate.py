# SPDX-FileCopyrightText: 2026 Beomjoon Kim
# SPDX-License-Identifier: AGPL-3.0-only
"""Auto 판정(게이트, 2.7): 이 PC의 작은 로컬 모델이 사용자의 요청 글을 보고 작업 종류·난이도·최신 정보 필요·실행 필요를
정해진 JSON으로 판정한다. 라우터(adaptive_router)의 규칙·글자 분류가 놓치는 자연스러운 요청을 바로잡는다.

- 글을 만들지 않고 판정만 한다(JSON 스키마로 출력을 묶고, 생각 단계를 끄고, 온도 0, 답 80토큰).
- 요청 글은 이 PC 밖으로 나가지 않는다. 외부 판정 서비스를 쓰지 않는 이유다.
- 판정 모델은 사용자가 고르지 않는다: 간편 설정이 받아 둔 판정용 모델(roles.gate), 없으면 설치된 모델 중 가장 작은 글 모델.
- 실패·시간 초과·낮은 확신이면 None을 돌려주고, 라우터는 예전처럼(불확실하면 Cloud) 고른다.
- 이 PC에서 판정이 느리면(평균 GATE_SLOW초 넘음) 저절로 범위를 줄여 '분류 불확실'일 때만 부른다. 설정할 것이 없다.

평가: tools/gate_eval.py(자연스러운 요청 134개, tools/gate_eval_data.py), CI gate-eval 워크플로가 실제 Ollama로 잰다.
"""
import hashlib
import json
import threading
import time
from dataclasses import dataclass

import adaptive_router as router
import local_ai

# 2.7.0: 기본으로 끈다. CI 실측(CPU, 평가 세트 134개)에서 Qwen3.5 0.8B는 작업 43%·난이도 30%만 맞히고 거의 모두를 Cloud로 보냈다
# (로컬 비율 1.5%, 라우팅 0.418 < 규칙 라우터 0.642), 판정 한 번 약 4초. 2B·4B는 시간 제한 안에 답하지 못했다.
# 판정 정확도를 올린 뒤(프롬프트·거부권 방식·GPU 실측) 켠다. 평가: tools/gate_eval.py, CI gate-eval.
ENABLED = False
GATE_TIMEOUT = 8.0          # 판정 한 번의 시간 제한(초). 넘으면 판정 없이 간다
GATE_SLOW = 2.5             # 이보다 평균이 느리면 '분류 불확실'일 때만 판정한다
GATE_MIN_CONFIDENCE = 0.5
GATE_MAX_CHARS = 1200       # 판정에 보내는 요청 글 길이
GATE_MODEL_MAX_BYTES = int(3.6 * 2**30)   # 이보다 큰 모델은 판정에 쓰지 않는다(느림)
SKIP_RULES = ("translation",)   # 이 규칙은 믿을 만해 판정하지 않는다(평가 세트에서 틀린 적 없음)
KEEP_ALIVE = "30m"

GATE_TASKS = ("general_chat", "translation", "summarization", "classification", "extraction", "paper", "browser",
              "research", "coding", "data_lab", "agent_planning", "tool_execution", "other")
SCHEMA = {
    "type": "object",
    "properties": {
        "task": {"type": "string", "enum": list(GATE_TASKS)},
        "difficulty": {"type": "string", "enum": list(router.DIFFICULTIES)},
        "fresh": {"type": "boolean"},
        "action": {"type": "boolean"},
        "confidence": {"type": "number"},
    },
    "required": ["task", "difficulty", "fresh", "action", "confidence"],
}

# 예시는 평가 세트(tools/gate_eval_data.py)와 겹치지 않게 따로 썼다
PROMPT = """너는 요청 분류기다. 아래 [요청]에 답하지 말고, 어떤 일인지만 JSON으로 판정하라.

task(작업 종류):
- general_chat: 잡담, 상식·개념 설명, 짧은 계산, 조언, 글쓰기 도움
- translation: 다른 언어로 옮기기, 외국어 뜻 묻기
- summarization: 주어진 글 요약·줄이기·다듬기·말투 바꾸기
- classification: 주어진 것을 종류로 나누기(긍정/부정, 스팸 여부 등)
- extraction: 주어진 글에서 값·항목 뽑기, 형식 바꾸기(표, JSON)
- paper: 논문 읽기·해석, browser: 웹페이지 읽기·비교
- research: 증명, 엄밀한 유도, 실험 설계 검토, 비판적 분석, 계약·법률 검토
- coding: 코드 작성·수정·디버깅(개념만 묻는 짧은 질문은 쉬움)
- data_lab: 데이터·실험 결과 분석, 통계
- agent_planning: 여러 단계 작업(파일 정리, 테스트 돌리고 고치기, 여러 자료 모아 정리)
- tool_execution: 프로그램 열기·메일 보내기·일정 넣기처럼 컴퓨터에서 직접 실행
- other: 앞의 대화 없이는 무슨 일인지 모름

difficulty: easy(작은 모델로 충분) | moderate(조금 생각 필요) | hard(전문 추론·긴 코드) | critical(틀리면 피해: 건강·돈·법·삭제·보내기)
fresh: 오늘 날짜 이후의 정보(시세, 최신 제품, 최근 결과·뉴스)가 있어야 답할 수 있으면 true
action: 파일·프로그램·메일·일정 등을 실제로 바꾸거나 실행해야 하면 true
confidence: 판정 확신(0~1)

예시:
[요청] 오늘 저녁 뭐 먹지 → {"task":"general_chat","difficulty":"easy","fresh":false,"action":false,"confidence":0.95}
[요청] 이 함수 왜 None을 돌려줘? 고쳐줘 → {"task":"coding","difficulty":"moderate","fresh":false,"action":false,"confidence":0.9}
[요청] 다운로드 폴더 사진만 새 폴더로 옮겨줘 → {"task":"agent_planning","difficulty":"critical","fresh":false,"action":true,"confidence":0.9}
[요청] 이번 달 금리 몇 퍼센트야 → {"task":"general_chat","difficulty":"moderate","fresh":true,"action":false,"confidence":0.9}
[요청] 귀류법으로 루트2가 무리수임을 보여줘 → {"task":"research","difficulty":"hard","fresh":false,"action":false,"confidence":0.9}
[요청] 이 문장 좀 공손하게: 빨리 보내주세요 → {"task":"summarization","difficulty":"easy","fresh":false,"action":false,"confidence":0.9}

[요청] """


@dataclass
class Verdict:
    task: str
    difficulty: str
    fresh: bool
    action: bool
    confidence: float
    model: str = ""
    ms: int = 0


def parse(text):
    """모델 답 → Verdict 또는 None(형식이 틀리면)."""
    try:
        start, end = text.index("{"), text.rindex("}") + 1
        d = json.loads(text[start:end])
    except (ValueError, TypeError):
        return None
    if not isinstance(d, dict) or d.get("task") not in GATE_TASKS or d.get("difficulty") not in router.DIFFICULTIES:
        return None
    try:
        conf = max(0.0, min(1.0, float(d.get("confidence", 0))))
    except (TypeError, ValueError):
        return None
    return Verdict(d["task"], d["difficulty"], bool(d.get("fresh")), bool(d.get("action")), conf)


def pick_model(models, roles=None, caps=None):
    """판정 모델: 간편 설정이 정한 roles.gate(설치돼 있으면), 없으면 설치된 글 모델 중 가장 작은 것(너무 크면 없음)."""
    ids = {m["id"]: m for m in models or []}
    chosen = (roles or {}).get("gate")
    if chosen and chosen in ids:
        return chosen
    usable = []
    for m in models or []:
        size = m.get("size") or 0
        if not size or size > GATE_MODEL_MAX_BYTES:
            continue
        c = caps(m["id"]) if caps else {"completion": True}
        if c.get("completion") and not c.get("embedding_only"):
            usable.append((size, m["id"]))
    return min(usable)[1] if usable else ""


class Gate:
    """PC 하나에 하나(LocalRuntime과 함께). 같은 글의 판정은 기억하고, 판정 속도를 재 범위를 스스로 줄인다."""

    def __init__(self, runtime, roles_getter=lambda: {}):
        self.runtime = runtime
        self.roles = roles_getter
        self._lock = threading.Lock()
        self._cache = {}
        self.avg_ms = None       # 판정 시간 이동 평균
        self._no_think = {}      # 모델별: think 옵션을 받지 않으면 False

    def model(self):
        try:
            models = self.runtime.models()
        except Exception:
            return ""
        caps = self.runtime.capabilities

        def safe_caps(mid):
            try:
                return caps(mid)
            except local_ai.LocalAIError:
                return {}
        return pick_model(models, self.roles(), safe_caps)

    def wanted(self, analysis):
        """이 요청을 판정할지: 규칙이 믿을 만하면 안 한다. 이 PC에서 판정이 느리면 '분류 불확실'일 때만."""
        if analysis.method == "purpose":
            return False
        if analysis.method == "rule" and analysis.task in SKIP_RULES:
            return False
        if self.avg_ms is not None and self.avg_ms > GATE_SLOW * 1000:
            return analysis.method == "ood"
        return True

    def judge(self, text, cancelled=lambda: False):
        text = str(text or "").strip()[:GATE_MAX_CHARS]
        if not text:
            return None
        key = hashlib.sha256(text.encode("utf-8")).hexdigest()
        with self._lock:
            if key in self._cache:
                return self._cache[key]
        model = self.model()
        if not model:
            return None
        t0 = time.monotonic()
        verdict = self._ask(model, text, cancelled)
        ms = int((time.monotonic() - t0) * 1000)
        with self._lock:
            self.avg_ms = ms if self.avg_ms is None else int(self.avg_ms * 0.7 + ms * 0.3)
            if verdict is not None:
                verdict.model, verdict.ms = model, ms
                if len(self._cache) > 500:
                    self._cache.clear()
                self._cache[key] = verdict
        return verdict

    def _ask(self, model, text, cancelled):
        p = self.runtime.provider()
        think = False if self._no_think.get(model, True) else None
        req = local_ai.LocalRequest(model=model, prompt=PROMPT + text + "\n[판정]", timeout=GATE_TIMEOUT, num_ctx=4096,
                                    max_tokens=80, schema=SCHEMA, temperature=0.0, think=think, keep_alive=KEEP_ALIVE)
        try:
            res = p.stream(req, None, cancelled)
        except local_ai.LocalAIError as e:
            if think is not None and "think" in str(e).lower():   # 생각 옵션을 모르는 실행기·모델: 빼고 한 번 더
                self._no_think[model] = False
                return self._ask(model, text, cancelled)
            return None
        return parse(res.text)


def apply(analysis, verdict):
    """판정을 분석 결과에 반영한다. 확신이 낮으면 바꾸지 않는다(라우터가 예전처럼 고른다)."""
    if verdict is None or verdict.confidence < GATE_MIN_CONFIDENCE:
        return analysis
    analysis.task, analysis.difficulty = verdict.task, verdict.difficulty
    analysis.method, analysis.confidence = "gate", round(verdict.confidence, 3)
    analysis.needs_fresh = analysis.needs_fresh or verdict.fresh
    if verdict.fresh and analysis.difficulty == "easy":
        analysis.difficulty = "moderate"
    if verdict.action or verdict.task in ("agent_planning", "tool_execution"):
        analysis.side_effects = True
        analysis.needs_tools = True
    return analysis
