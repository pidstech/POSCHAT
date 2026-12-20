# SPDX-FileCopyrightText: 2026 Beomjoon Kim
# SPDX-License-Identifier: AGPL-3.0-only
"""Auto 판정(게이트) 평가(2.7). 데이터: tools/gate_eval_data.py(자연스러운 요청 134개, 사람이 붙인 정답)

    python tools/gate_eval.py                                  # 모델 없이: 지금 라우터(규칙+글자 분류)의 기준선
    python tools/gate_eval.py --model qwen3.5:0.8b [--endpoint http://127.0.0.1:11434] [--out gate.json]

모델을 주면 실제 Ollama로 판정해 세 가지를 비교한다(정책 balanced, 로컬·Cloud 후보가 다 있다고 본다).
    router   지금 라우터만
    gate     모든 요청을 판정 모델로
    app      앱과 같은 방식(adaptive_gate.Gate.wanted: 번역 규칙은 건너뜀, 판정 확신이 낮으면 라우터 그대로)
지표: 라우팅 정확도(정답 local_ok/cloud_needed와 비교), wrong_local(Cloud가 필요한데 로컬로 — 가장 나쁜 실수),
missed_local(로컬로 충분한데 Cloud로 — 크레딧 낭비), 작업·난이도 정확도, JSON 형식 성공률, 판정 시간(중앙값·p95).
"""
import argparse
import dataclasses
import json
import statistics
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import adaptive_engine  # noqa: E402
import adaptive_gate  # noqa: E402
import adaptive_router as router  # noqa: E402
from gate_eval_data import CASES  # noqa: E402

LOCAL = router.Candidate("local", "local-model", context_length=32768)
CLOUD = router.Candidate("cloud", "cloud-model")


def route(a, policy):
    return router.route(a, policy, LOCAL, CLOUD, {}, {}, None).provider


def score(rows):
    n = len(rows)
    ok = sum((r["provider"] == "local") == (r["label"] == "local_ok") for r in rows)
    return {"n": n, "routing_accuracy": round(ok / n, 3),
            "wrong_local": sum(r["provider"] == "local" and r["label"] != "local_ok" for r in rows),
            "missed_local": sum(r["provider"] != "local" and r["label"] == "local_ok" for r in rows),
            "local_ratio": round(sum(r["provider"] == "local" for r in rows) / n, 3),
            "task_accuracy": round(sum(r["task"] == r["want_task"] for r in rows) / n, 3),
            "difficulty_accuracy": round(sum(r["difficulty"] == r["want_diff"] for r in rows) / n, 3)}


def evaluate(policy="balanced", verdicts=None):
    """verdicts: {요청: Verdict 또는 None}. 없으면 라우터만."""
    out = {"router": [], "gate": [], "app": []}
    for text, task, diff, label in CASES:
        base = dict(label=label, want_task=task, want_diff=diff, text=text)
        a = router.analyze(text, text)
        out["router"].append({**base, "provider": route(a, policy), "task": a.task, "difficulty": a.difficulty, "method": a.method})
        if verdicts is None:
            continue
        v = verdicts.get(text)
        g = adaptive_gate.apply(router.analyze(text, text), v)
        out["gate"].append({**base, "provider": route(g, policy), "task": g.task, "difficulty": g.difficulty, "method": g.method})
        a2 = router.analyze(text, text)
        if adaptive_gate.Gate(None).wanted(a2):
            a2 = adaptive_gate.apply(a2, v)
        out["app"].append({**base, "provider": route(a2, policy), "task": a2.task, "difficulty": a2.difficulty, "method": a2.method})
    return {k: rows for k, rows in out.items() if rows}


def run_gate(model, endpoint):
    config = {"adaptive": {"enabled": True, "local": {"endpoint": endpoint, "allow_remote": False, "roles": {"gate": model}}}}
    rt = adaptive_engine.LocalRuntime(lambda: config)
    health = rt.health()
    if not health.get("ok"):
        raise SystemExit(f"Ollama에 연결하지 못했습니다: {health.get('error')}")
    gate = rt.gate()
    if gate.model() != model:
        raise SystemExit(f"모델 {model}이(가) 설치되어 있지 않습니다(ollama pull {model}).")
    gate.judge("안녕")   # 모델을 메모리에 올린다(첫 불러오기 시간은 재지 않는다)
    verdicts, times, bad = {}, [], 0
    for i, (text, *_rest) in enumerate(CASES):
        t0 = time.monotonic()
        v = gate.judge(text)
        times.append((time.monotonic() - t0) * 1000)
        bad += v is None
        verdicts[text] = v
        print(f"\r판정 {i + 1}/{len(CASES)}", end="", file=sys.stderr)
    print(file=sys.stderr)
    timing = {"median_ms": int(statistics.median(times)), "p95_ms": int(sorted(times)[int(len(times) * 0.95) - 1]),
              "json_ok": round(1 - bad / len(CASES), 3)}
    return verdicts, timing


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--model", default="")
    ap.add_argument("--endpoint", default="http://127.0.0.1:11434")
    ap.add_argument("--policy", default="balanced", choices=[p for p in router.POLICIES if p != "local_only"])
    ap.add_argument("--out", default="")
    args = ap.parse_args(argv)
    verdicts, timing = (run_gate(args.model, args.endpoint) if args.model else (None, None))
    rows = evaluate(args.policy, verdicts)
    report = {"model": args.model or None, "policy": args.policy, "cases": len(CASES), "timing": timing,
              "results": {k: score(v) for k, v in rows.items()},
              "errors": {k: [{"text": r["text"], "label": r["label"], "provider": r["provider"], "task": r["task"],
                              "difficulty": r["difficulty"], "method": r["method"]}
                             for r in v if (r["provider"] == "local") != (r["label"] == "local_ok")] for k, v in rows.items()},
              # 사례별 판정(다음 튜닝·거부권 방식 모의 실험용)
              "verdicts": {t: (dataclasses.asdict(v) if v else None) for t, v in (verdicts or {}).items()}}
    print(f"평가 세트 {len(CASES)}개 · 정책 {args.policy}" + (f" · 판정 모델 {args.model}" if args.model else " · 모델 없음(기준선)"))
    if timing:
        print(f"판정 시간 중앙값 {timing['median_ms']}ms · p95 {timing['p95_ms']}ms · JSON 성공 {timing['json_ok']:.1%}")
    print(f"{'방식':8} {'라우팅':>6} {'wrong_local':>11} {'missed':>6} {'로컬 비율':>8} {'작업':>6} {'난이도':>6}")
    for k, s in report["results"].items():
        print(f"{k:8} {s['routing_accuracy']:>6.3f} {s['wrong_local']:>11} {s['missed_local']:>6} {s['local_ratio']:>8.3f} "
              f"{s['task_accuracy']:>6.3f} {s['difficulty_accuracy']:>6.3f}")
    if args.out:
        Path(args.out).write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
        print(f"결과: {args.out}")
    return report


if __name__ == "__main__":
    main()
