# SPDX-FileCopyrightText: 2026 Beomjoon Kim
# SPDX-License-Identifier: AGPL-3.0-only
"""로컬 모델의 긴 대화 압축(2.8): 대화가 길어질수록 로컬 모델이 느려지는 것을 막는다.

- 로컬 실행기(특히 CPU)는 프롬프트를 읽는 데 글 길이에 비례한 시간이 든다. 앱은 최근 대화(기본 20개)를 원문으로 보내므로 긴 답이 몇 개만
  쌓여도 매번 수십 초를 쓴다.
- 로컬로 가는 요청의 [이전 대화]가 BUDGET 글자를 넘으면: 최근 KEEP개 메시지는 원문, 그보다 오래된 메시지는 요약으로 바꾼다.
- 요약은 메시지마다 한 번, **답을 끝낸 뒤 뒤에서**(사용자가 다음 글을 쓰는 동안) 같은 로컬 모델이 만든다. 다음 요청 때 요약이 아직 없으면
  앞부분만 잘라 쓴다(기다리지 않는다). 요약은 메시지 앞부분의 해시로 기억하므로 같은 메시지는 다시 요약하지 않고, 그 덕에 프롬프트 앞부분이
  요청마다 같아져 실행기의 캐시(KV)도 다시 쓴다.
"""
import hashlib
import queue
import re
import threading

import local_ai

BUDGET = 3500          # [이전 대화]가 이보다 길면 줄인다(글자)
KEEP = 4               # 원문으로 둘 최근 메시지 수(2번 주고받음)
SUMMARIZE_MIN = 300    # 이보다 짧은 메시지는 요약하지 않고 그대로
CUT = 180              # 요약이 아직 없을 때 남길 앞부분
MAX_CACHE = 2000
HEAD_RE = re.compile(r"\n\n(?=(?:사용자|어시스턴트|\(수행한 단계\)): )")
BLOCK_RE = re.compile(r"(\[이전 대화\]\n)(.*?)(?=\n\n\[[^\]\n]{1,40}\]\n|\Z)", re.S)
PROMPT = ("다음은 대화의 메시지 하나입니다. 이 대화를 이어 가는 데 필요한 사실(결정·숫자·이름·파일·요청·결론)만 남겨 한국어 2~3문장으로 "
          "요약하세요. 요약만 쓰세요.\n\n[메시지]\n")


def key_of(content):
    norm = " ".join(str(content or "").split())[:300]
    return hashlib.sha256(norm.encode("utf-8")).hexdigest()[:24]


class Summaries:
    """메시지 요약 저장소 + 뒤에서 요약하는 일꾼 하나(LocalRuntime마다 하나)."""

    def __init__(self, provider_getter, ctx_getter=None):
        self._provider = provider_getter
        self._ctx = ctx_getter or (lambda model: 0)   # 대화와 같은 문맥 크기(다르면 실행기가 모델을 다시 불러온다)
        self._lock = threading.Lock()
        self._done = {}
        self._queued = set()
        self._jobs = queue.Queue()
        self._worker = None

    def get(self, content):
        with self._lock:
            return self._done.get(key_of(content))

    def put(self, content, summary):
        with self._lock:
            if len(self._done) >= MAX_CACHE:
                self._done.pop(next(iter(self._done)))
            self._done[key_of(content)] = summary

    def schedule(self, model, contents):
        """답을 끝낸 뒤 부른다: 아직 요약이 없는 긴 메시지를 뒤에서 요약한다."""
        added = False
        with self._lock:
            for c in contents:
                k = key_of(c)
                if len(str(c)) < SUMMARIZE_MIN or k in self._done or k in self._queued:
                    continue
                self._queued.add(k)
                self._jobs.put((model, str(c)))
                added = True
            if added and (self._worker is None or not self._worker.is_alive()):
                self._worker = threading.Thread(target=self._run, daemon=True, name="local-history")
                self._worker.start()

    def _run(self):
        while True:
            try:
                model, content = self._jobs.get(timeout=5)
            except queue.Empty:
                return
            try:
                res = self._provider().stream(local_ai.LocalRequest(
                    model=model, prompt=PROMPT + content[:6000], timeout=120, max_tokens=160, temperature=0.0, think=False,
                    num_ctx=int(self._ctx(model) or 0)),
                    None, None)
                text = " ".join(res.text.split())
                if text:
                    self.put(content, text[:600])
            except Exception:
                pass
            finally:
                with self._lock:
                    self._queued.discard(key_of(content))

    def wait_idle(self, timeout=10):
        """시험용: 뒤의 요약이 끝날 때까지."""
        w = self._worker
        if w is not None:
            w.join(timeout)


def split_messages(block):
    return [m for m in HEAD_RE.split(block) if m.strip()]


def _role_content(msg):
    role, sep, content = msg.partition(": ")
    return (role, content) if sep else ("", msg)


def compress(prompt, summaries, budget=BUDGET):
    """(줄인 프롬프트, 요약·자른 메시지 수, 뒤에서 요약할 원문 목록)."""
    m = BLOCK_RE.search(prompt)
    if not m or len(m.group(2)) <= budget:
        return prompt, 0, []
    msgs = split_messages(m.group(2))
    old, recent = msgs[:-KEEP], msgs[-KEEP:]
    out, changed, todo = [], 0, []
    for msg in old:
        role, content = _role_content(msg)
        if len(content) < SUMMARIZE_MIN:
            out.append(msg)
            continue
        summary = summaries.get(content)
        if summary:
            out.append(f"{role}: (요약) {summary}")
        else:
            out.append(f"{role}: {content[:CUT].rstrip()}…(줄임)")
            todo.append(content)
        changed += 1
    out += recent   # 최근 메시지는 원문 그대로(바로 앞에 붙인 문서를 묻는 경우). 길면 문맥 키우기·가운데 줄이기가 맡는다
    if not changed:
        return prompt, 0, []
    new_block = "\n\n".join(out)
    return prompt[:m.start(2)] + new_block + prompt[m.end(2):], changed, todo


def recent_contents(prompt):
    """이번 요청의 원문 메시지들(나중에 '오래된 메시지'가 될 것) — 답과 함께 미리 요약해 둔다."""
    m = BLOCK_RE.search(prompt)
    if not m:
        return []
    return [_role_content(x)[1] for x in split_messages(m.group(2))[-KEEP:]]
