# SPDX-FileCopyrightText: 2026 Beomjoon Kim
# SPDX-License-Identifier: AGPL-3.0-only
"""2.9.12 로컬 AI 속도 측정: 실제 Ollama로 앱의 엔진(adaptive_engine)을 그대로 불러, 생각(thinking) 설정에 따라
에이전트 단계·대화·코드 작업이 몇 초 걸리는지 잰다. GitHub CPU 머신(GPU 없는 노트북에 가까움)에서 돈다(.github/workflows/local-bench.yml).

    python tools/local_speed_bench.py --model qwen3.5:2b --out bench.json

think: model(모델 기본값 — 2.9.11까지의 동작), auto(2.9.12 기본: 단계·JSON은 끄고 어려운 대화만), off
"""
import argparse
import json
import os
import statistics
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))

AGENT_PROMPT = """다음은 작업 진행 기록을 보고 '다음 단계'를 고르는 분류 작업입니다.
JSON 객체 하나로만 답하세요. 설명 문장 금지.

[단계 종류]
{"action": "list", "path": "."}  폴더 목록 보기
{"action": "read", "path": "파일 경로"}  파일 내용 보기
{"action": "edit", "path": "파일 경로", "old": "바꿀 부분", "new": "새 내용", "reason": "이유"}  부분 수정
{"action": "run", "command": "명령"}  명령 실행
{"action": "done", "answer": "최종 답변"}  작업 완료

[목표]
calc.py의 add 함수가 빼기를 하는 버그를 고쳐 줘

[진행 기록]
1. {"action": "list", "path": "."} →
calc.py (52 bytes)
2. {"action": "read", "path": "calc.py"} →
def add(a, b):
    return a - b

다음 단계 JSON:"""
CHAT = "[현재 요청]\n파이썬에서 리스트와 튜플의 차이를 세 줄로 알려 줘."
CODE = "[현재 요청]\n정수 리스트를 받아 짝수만 제곱해서 돌려주는 파이썬 함수를 만들어 줘. 코드만."


def run(model, think, repeat, endpoint):
    import adaptive_engine
    import telemetry

    telemetry.config_getter = lambda: {}
    local = {"default_model": model, "keep_alive": "30m", "endpoint": endpoint}
    local["think"] = "auto" if think == "model" else think
    config = {"adaptive": {"enabled": True, "policy": "local_only", "local_retries": 0, "local": local}}
    rt = adaptive_engine.LocalRuntime(lambda: config)
    original = adaptive_engine.AdaptiveEngine._think_for
    if think == "model":   # 2.9.11까지: think를 보내지 않아 모델 기본값(생각 모델이면 생각함)
        adaptive_engine.AdaptiveEngine._think_for = lambda self, *a: None
    try:
        return _measure(adaptive_engine, config, rt, model, think, repeat)
    finally:
        adaptive_engine.AdaptiveEngine._think_for = original


def _measure(adaptive_engine, config, rt, model, think, repeat):
    rows = {}
    for name, prompt, purpose, task in (("agent_step", AGENT_PROMPT, "agent_step", "calc.py 버그 고쳐 줘"),
                                        ("chat", CHAT, "chat", "리스트와 튜플 차이"),
                                        ("code", CODE, "chat", "짝수 제곱 함수 만들어 줘")):
        times, outs = [], []
        for _ in range(repeat):
            e = adaptive_engine.AdaptiveEngine(config, rt, lambda *a, **k: "", "", False, mode="local:" + model)
            t0 = time.monotonic()
            try:
                out = e.ask(prompt, purpose=purpose, task_text=task)
            except Exception as ex:   # 측정은 이어 간다
                out = f"(오류: {ex})"
            times.append(time.monotonic() - t0)
            outs.append(out)
        ok = sum(1 for o in outs if not o.startswith("(오류") and (('"action"' in o and "edit" in o) if name == "agent_step" else
                                     ("def " in o) if name == "code" else len(o) > 20))
        rows[name] = {"median_s": round(statistics.median(times), 1), "max_s": round(max(times), 1), "ok": ok, "n": repeat,
                      "sample": outs[-1][:300]}
        print(f"{model:22} think={think:5} {name:10} 중앙 {rows[name]['median_s']:6.1f}s  최대 {rows[name]['max_s']:6.1f}s  "
              f"성공 {ok}/{repeat}", flush=True)
    return rows


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--model", required=True)
    ap.add_argument("--repeat", type=int, default=3)
    ap.add_argument("--think", default="model,auto")
    ap.add_argument("--out", default="")
    ap.add_argument("--endpoint", default=os.environ.get("OLLAMA_HOST") or "http://127.0.0.1:11434")
    args = ap.parse_args()
    sys.path.insert(0, os.path.join(os.path.dirname(HERE), "tests"))
    from support import isolated_app_dir   # 앱 데이터(통계·기록)는 임시 폴더에

    result = {"model": args.model, "runs": {}}
    with isolated_app_dir():
        # 첫 호출은 모델을 메모리에 올리는 시간이 섞이므로 한 번 데운다
        run(args.model, "off", 1, args.endpoint)
        for think in [t.strip() for t in args.think.split(",") if t.strip()]:
            result["runs"][think] = run(args.model, think, args.repeat, args.endpoint)
    if args.out:
        with open(args.out, "w", encoding="utf-8") as f:
            json.dump(result, f, ensure_ascii=False, indent=1)


if __name__ == "__main__":
    main()
