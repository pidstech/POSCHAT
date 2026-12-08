# SPDX-FileCopyrightText: 2026 Beomjoon Kim
# SPDX-License-Identifier: AGPL-3.0-only
"""PO노트 로컬 음성 인식: Cohere Transcribe 2 Nano(Apache-2.0)의 ONNX 변환본을 onnxruntime으로 돌린다(2.4.1).

sherpa-onnx에는 아직 Transcribe 2 모델이 없어서, 커뮤니티 ONNX 변환본(whisperian/cohere-transcribe-2.0-nano-onnx,
인코더 4비트·디코더 INT8)을 쓴다. 이 파일은 그 저장소의 transcribe.py가 하는 일을 torch 없이 numpy로 옮긴 것이다.

- 소리 → 로그 멜 특징(128칸, 10ms) → 인코더 → 교차 주의 캐시 → 디코더를 토큰 하나씩(탐욕) 돌린다.
- 신뢰도: 고른 토큰의 확률 평균(0~1). 한국어 Zipformer와 같은 방식이라 하이브리드가 서버 보정(크레딧)을 건너뛸지
  판단하는 데 그대로 쓴다. 토큰 한도에 걸리면(같은 말 되풀이 등) 0으로 내려 서버가 보정하게 한다.

모델 파일 목록·내려받기·압축 풀기는 stt.LOCAL_MODELS["cohere"]와 stt.download()가 맡는다.
"""
import json

import numpy as np

MODE = "verbatim"        # 들은 그대로 받아 적는다("clean"은 '어·음' 같은 군말을 뺀다). Cohere 발표 수치도 verbatim 기준
TOKENS_PER_SECOND = 12   # 소리 길이에 비해 이보다 많이 쓰면 되풀이(환각)로 보고 멈춘다
TOKENS_MIN = 32


class Detokenizer:
    """토큰 번호 → 글. tokenizer.json의 디코더(▁→띄어쓰기, 바이트 대체 <0xNN>, 이어 붙이기, 맨 앞 띄어쓰기 하나 떼기)를
    그대로 옮겼다. tokenizers 패키지(와 딸려 오는 huggingface-hub)를 앱에 넣지 않으려고 직접 한다. 특수 토큰은 뺀다."""

    def __init__(self, path):
        data = json.loads(path.read_text(encoding="utf-8"))
        decoder = [d["type"] for d in data["decoder"]["decoders"]]
        if decoder != ["Replace", "ByteFallback", "Fuse", "Strip"] or not data["model"].get("byte_fallback"):
            raise ValueError(f"지원하지 않는 토크나이저 디코더: {decoder}")
        self.pieces = {i: piece for piece, i in data["model"]["vocab"].items()}
        for added in data.get("added_tokens", []):
            self.pieces[added["id"]] = added["content"]
        self.special = {a["id"] for a in data.get("added_tokens", []) if a.get("special")}

    def decode(self, ids):
        out, pending = [], bytearray()

        def flush():
            if pending:
                # 바이트 대체: 이어진 바이트 토큰을 UTF-8로 읽고, 깨진 묶음은 바이트마다 �로 둔다(tokenizers와 같음)
                try:
                    out.append(pending.decode("utf-8"))
                except UnicodeDecodeError:
                    out.append("\ufffd" * len(pending))
                pending.clear()

        for i in ids:
            if i in self.special or i not in self.pieces:
                continue
            piece = self.pieces[i].replace("\u2581", " ")
            if len(piece) == 6 and piece.startswith("<0x") and piece.endswith(">"):
                pending.append(int(piece[3:5], 16))
                continue
            flush()
            out.append(piece)
        flush()
        text = "".join(out)
        return text[1:] if text.startswith(" ") else text


def _run(session, values):
    """입력·출력 이름 앞의 input./output.을 떼고 다룬다(변환본의 이름 규칙)."""
    def bare(name):
        return name.removeprefix("input.").removeprefix("output.")
    outputs = session.run(None, {i.name: values[bare(i.name)] for i in session.get_inputs()})
    return {bare(o.name): v for o, v in zip(session.get_outputs(), outputs)}


def features(audio, tables, cfg, seed=None):
    """16kHz 소리 → ({"input_features": [1, T, 128], "attention_mask": [1, T]}). torch.stft(center=True)와 같은 계산.

    T = 1 + 샘플 수 // hop 이고, 마지막 프레임은 가린다(원본 특징 추출기와 같음). 정규화는 가리지 않은 프레임으로 한다."""
    hop, nfft, wsize, bins = cfg["hop_size"], cfg["fft_size"], cfg["window_size"], cfg["feature_bins"]
    x = np.array(audio, dtype=np.float32, copy=True)
    count = len(x)
    valid = count // hop
    if valid < 2:
        raise ValueError("소리가 너무 짧습니다(20ms 미만).")
    # 디더: 원본은 torch 난수를 쓴다. 크기가 1e-5라 난수 생성기가 달라도 결과는 사실상 같다
    rng = np.random.default_rng(count if seed is None else seed)
    x += np.float32(cfg["dither"]) * rng.standard_normal(count).astype(np.float32)
    x = np.concatenate([x[:1], x[1:] - np.float32(cfg["preemphasis"]) * x[:-1]])
    window = np.zeros(nfft, dtype=np.float32)
    left = (nfft - wsize) // 2  # torch.stft는 win_length < n_fft이면 창을 가운데에 두고 양쪽을 0으로 채운다
    window[left:left + wsize] = tables[:wsize]
    mel = tables[wsize:].reshape(bins, -1)  # [128, nfft // 2 + 1]
    padded = np.pad(x, (nfft // 2, nfft // 2))  # center=True, pad_mode="constant"
    frames = np.lib.stride_tricks.sliding_window_view(padded, nfft)[::hop]  # [T, nfft]
    spectrum = np.fft.rfft(frames * window, axis=1)
    power = (spectrum.real ** 2 + spectrum.imag ** 2).astype(np.float32)
    values = np.log(power @ mel.T + np.float32(2 ** -24))  # [T, 128]
    mask = np.arange(len(values)) < valid
    mean = values[mask].mean(axis=0, keepdims=True)
    std = values[mask].std(axis=0, ddof=1, keepdims=True)
    values = ((values - mean) / (std + np.float32(1e-5))) * mask[:, None]
    return {"input_features": values[None].astype(np.float32), "attention_mask": mask[None]}


def chunks(audio, cfg):
    """긴 소리를 모델 한도(35초) 안으로 나눈다. 끝 5초 가운데 가장 조용한 곳에서 끊는다(transcribe.py와 같음)."""
    start, maximum, window = 0, cfg["max_chunk_samples"], cfg["energy_window_samples"]
    while start < len(audio):
        end = min(start + maximum, len(audio))
        if end < len(audio):
            search = max(start, end - cfg["boundary_search_samples"])
            end = min(range(search, end - window, window),
                      key=lambda o: float(np.mean(audio[o:o + window] ** 2)), default=(search + end) // 2)
        yield audio[start:end]
        start = end


class Recognizer:
    """directory: stt.download("cohere")가 풀어 둔 폴더. language: "ko", "en", "auto"(그 밖은 auto)."""

    def __init__(self, directory, language="auto", num_threads=2):
        import onnxruntime as ort
        ort.disable_telemetry_events()  # Windows판 onnxruntime의 사용 통계 보내기를 끈다
        self.cfg = json.loads((directory / "config.json").read_text(encoding="utf-8"))["onnx_bundle"]
        self.prompt = self.cfg["prompts"][language if language in self.cfg["prompts"] else "auto"][MODE]
        self.tables = np.fromfile(directory / "frontend.f32", dtype="<f4")
        self.tokenizer = Detokenizer(directory / "tokenizer.json")
        sessions = []
        for graph in ("encoder", "cache_init", "decoder"):
            options = ort.SessionOptions()
            options.intra_op_num_threads = num_threads
            options.inter_op_num_threads = 1
            options.graph_optimization_level = ort.GraphOptimizationLevel.ORT_ENABLE_ALL  # 변환본이 Nano에 권하는 값
            options.enable_cpu_mem_arena = graph == "decoder"  # 인코더는 한 번 쓰고 마는 큰 버퍼라 메모리를 바로 돌려준다
            sessions.append(ort.InferenceSession(str(directory / graph / "model.onnx"), options,
                                                 providers=["CPUExecutionProvider"]))
        self.encoder, self.cache_init, self.decoder = sessions
        self._past = {i.name: (int(i.shape[1]), int(i.shape[3])) for i in self.decoder.get_inputs()
                      if i.name.startswith("past_key_values.")}

    def recognize(self, samples):
        """(글, 신뢰도). 말이 없거나 너무 짧으면 ("", None)."""
        audio = np.asarray(samples, dtype=np.float32)
        texts, probs, capped = [], [], False
        for part in chunks(audio, self.cfg):
            if len(part) < 2 * self.cfg["hop_size"]:
                continue
            text, p, hit = self._chunk(part)
            if text:
                texts.append(text)
            probs += p
            capped |= hit
        text = " ".join(texts).strip()
        if not text:
            return "", None
        conf = 0.0 if capped else round(float(np.mean(probs)), 3) if probs else None
        return text, conf

    def _chunk(self, audio):
        inputs = features(audio, self.tables, self.cfg)
        encoded = _run(self.encoder, inputs)
        mask = encoded["attention_mask"]
        values = _run(self.cache_init, {"encoder_outputs.last_hidden_state": encoded["last_hidden_state"],
                                        "encoder_outputs.attention_mask": mask})
        del encoded
        values["cross_bias"] = np.where(mask[:, None, None, :], np.float32(0), np.float32(-1e4))
        for name, (heads, dim) in self._past.items():
            values[name] = np.empty((1, heads, 0, dim), dtype=np.float32)
        seconds = len(audio) / self.cfg["sample_rate"]
        limit = min(self.cfg["max_length"] - len(self.prompt), TOKENS_MIN + int(seconds * TOKENS_PER_SECOND))
        tokens, position, generated, probs = list(self.prompt), 0, [], []
        capped = True
        for _ in range(limit):
            values["input_ids"] = np.asarray([tokens], dtype=np.int64)
            values["position_ids"] = np.arange(position, position + len(tokens), dtype=np.int64)[None]
            outputs = _run(self.decoder, values)
            logits = outputs["logits"][0, -1].astype(np.float64)
            token = int(logits.argmax())
            if token == self.cfg["eos_token_id"]:
                capped = False
                break
            top = logits[token]
            probs.append(float(1.0 / np.exp(logits - top).sum()))  # softmax에서 고른 토큰의 확률
            generated.append(token)
            position += len(tokens)
            tokens = [token]
            for name, value in outputs.items():
                if name.startswith("present."):
                    values["past_key_values." + name.removeprefix("present.")] = value
        return self.tokenizer.decode(generated).strip(), probs, capped and bool(generated)
