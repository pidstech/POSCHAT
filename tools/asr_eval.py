# SPDX-FileCopyrightText: 2026 Beomjoon Kim
# SPDX-License-Identifier: AGPL-3.0-only
"""한국어 로컬 음성 인식 정확도 측정(README의 'PO노트 → 로컬 AI 정확도' 표).

    pip install pyarrow soundfile        # requirements.txt 외에 필요
    python tools/asr_eval.py <작업 폴더> [--limit N] [--models ko,multi,cohere] [--variants rms0.05_up]
    python tools/asr_eval.py <작업 폴더> --models ko,cohere --variants rms0.05_up --threads 2   # 2.4.1 CI(stt-eval)

<작업 폴더>에 Zeroth-Korean test(457문장, 60MB)와 FLEURS ko_kr dev(226개, 126MB)를 받고(리비전 고정),
stt.LocalEngine의 한국어(ko)·다국어(multi) 모델을 '소리 크기 맞춤' 방식별로 돌려 글자 오류율(CER)을 낸다.
모델은 <작업 폴더>/stt_models에 받는다(stt.download). 숫자가 든 FLEURS 문장은 표기(아홉/9) 차이로 뺀다.
SHERPA_ONNX_CAPI 환경 변수와 함께 sys.modules["sherpa_onnx"]=None로 돌리면 안드로이드 경로(sherpa_capi)로 잰다
(결과는 pip 패키지와 같음을 확인했다).

2.4.1: 고정밀 모델(cohere)도 잰다. 신뢰도를 내는 모델은 문턱값별로 '서버 보정 없이 넘어가는 문장 비율'과 그 문장들의
오류율을 낸다. 하이브리드 크레딧은 2분 묶음 안에 문턱 아래 구간이 하나라도 있으면 쓰므로, 문장 하나가 문턱 위일 확률 p에서
구간이 n개인 묶음을 건너뛸 확률 p^n도 함께 적는다(n은 FLEURS 문장 길이로 2분을 나눈 값).
"""
import csv
import io
import re
import sys
import tarfile
import time
from pathlib import Path

import numpy as np
import pyarrow.parquet as pq
import requests
import soundfile as sf

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import stt  # noqa: E402

ZEROTH = ("https://huggingface.co/datasets/kresnik/zeroth_korean/resolve/1fe937899f828af822293d05e086200946088bdf"
          "/data/test-00000-of-00001.parquet")
FLEURS = "https://huggingface.co/datasets/google/fleurs/resolve/70bb2e84b976b7e960aa89f1c648e09c59f894dd/data/ko_kr"


def get(url, path):
    if not path.is_file():
        path.parent.mkdir(parents=True, exist_ok=True)
        with requests.get(url, stream=True, timeout=60) as r:
            r.raise_for_status()
            with open(path, "wb") as out:
                for chunk in r.iter_content(1 << 20):
                    out.write(chunk)
    return path


def norm(s):
    return re.sub(r"[^가-힣A-Za-z]", "", s)


def edits(a, b):
    row = list(range(len(b) + 1))
    for i in range(1, len(a) + 1):
        prev, row[0] = row[0], i
        for j in range(1, len(b) + 1):
            cur = row[j]
            row[j] = min(row[j] + 1, row[j - 1] + 1, prev + (a[i - 1] != b[j - 1]))
            prev = cur
    return row[-1]


def datasets(work, limit):
    z = pq.read_table(get(ZEROTH, work / "zeroth_test.parquet")).to_pylist()
    zeroth = [(r["text"], sf.read(io.BytesIO(r["audio"]["bytes"]), dtype="float32")[0]) for r in z]
    tsv = get(f"{FLEURS}/dev.tsv", work / "fleurs" / "dev.tsv")
    tar = get(f"{FLEURS}/audio/dev.tar.gz", work / "fleurs" / "dev.tar.gz")
    wavs = {}
    with tarfile.open(tar) as t:
        for m in t.getmembers():
            if m.isfile():
                wavs[Path(m.name).name] = sf.read(io.BytesIO(t.extractfile(m).read()), dtype="float32")[0]
    rows = csv.reader(open(tsv, encoding="utf-8"), delimiter="\t", quoting=csv.QUOTE_NONE)
    fleurs = [(r[3], wavs[r[1]]) for r in rows if r[1] in wavs and not re.search(r"\d", r[2])]
    return {"zeroth": zeroth[:limit], "fleurs": fleurs[:limit]}


def rms_up(x, target=0.05, cap=30.0):
    """조용한 구간만 키운다(최대 cap배, 잘림 방지)."""
    r = float(np.sqrt(np.mean(x ** 2))) if len(x) else 0.0
    return np.clip(x * min(cap, max(1.0, target / r)), -1, 1).astype(np.float32) if r > 0 else x


VARIANTS = {
    "none": lambda x: x,
    "peak0.5": lambda x: (x * min(30.0, 0.5 / max(1e-9, float(np.abs(x).max())))).astype(np.float32),
    "rms0.05_up": rms_up,
    "rms0.1_up": lambda x: rms_up(x, 0.1),
}


def option(name, default):
    return sys.argv[sys.argv.index(name) + 1] if name in sys.argv else default


THRESHOLDS = (0.6, 0.7, 0.75, 0.8, 0.85, 0.9, 0.95)


def conf_table(key, dname, rows):
    """rows: [(신뢰도, 오류 수, 글자 수, 초)]. 문턱값별 통과 비율·통과 문장 CER·2분 묶음을 건너뛸 확률."""
    rows = [r for r in rows if r[0] is not None]
    if not rows:
        return
    per_batch = max(1, round(120 / (sum(r[3] for r in rows) / len(rows))))
    for t in THRESHOLDS:
        hi = [r for r in rows if r[0] >= t]
        p = len(hi) / len(rows)
        cer = sum(r[1] for r in hi) / max(1, sum(r[2] for r in hi))
        print(f"  {key:6s} {dname:6s} conf>={t:.2f}: 통과 {p:6.1%} 통과문장CER={cer:.3f} "
              f"2분묶음(구간 {per_batch}개) 건너뜀 {p ** per_batch:6.1%}", flush=True)


def main():
    work = Path(sys.argv[1])
    limit = int(option("--limit", 0)) or None
    keys = option("--models", "ko,multi").split(",")
    variants = {k: VARIANTS[k] for k in option("--variants", ",".join(VARIANTS)).split(",")}
    stt.NUM_THREADS = int(option("--threads", stt.NUM_THREADS))
    stt.MODELS_DIR = work / "stt_models"
    for key in keys:
        stt.download(key)
    data = datasets(work, limit)
    for key in keys:
        t0 = time.perf_counter()
        engine = stt.LocalEngine(key, "ko")
        print(f"{key}: 모델 불러오기 {time.perf_counter() - t0:.1f}초, 신뢰도 문턱 {engine.conf_threshold}", flush=True)
        for name, f in variants.items():
            line, confs = [f"{key:6s} {name:11s}"], {}
            for dname, items in data.items():
                errors = chars = empty = hi_e = hi_n = hi_c = 0
                t, dur = time.perf_counter(), 0.0
                confs[dname] = []
                for ref, x in items:
                    text, conf = engine.recognize(f(x))
                    e = edits(norm(ref), norm(text))
                    errors, chars, empty, dur = errors + e, chars + len(norm(ref)), empty + (not text), dur + len(x) / 16000
                    confs[dname].append((conf, e, len(norm(ref)), len(x) / 16000))
                    if conf is not None and conf >= engine.conf_threshold:
                        hi_e, hi_c, hi_n = hi_e + e, hi_c + len(norm(ref)), hi_n + 1
                rtf = (time.perf_counter() - t) / dur
                conf_part = (f" conf>={engine.conf_threshold}: n={hi_n} CER={hi_e / max(1, hi_c):.3f}"
                             if any(c[0] is not None for c in confs[dname]) else "")
                line.append(f"{dname}[{len(items)}] CER={errors / chars:.3f} 빈결과={empty} RTF={rtf:.3f}{conf_part}")
            print(" | ".join(line), flush=True)
            for dname, rows in confs.items():
                conf_table(key, dname, rows)


if __name__ == "__main__":
    main()
