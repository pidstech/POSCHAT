# SPDX-FileCopyrightText: 2026 Beomjoon Kim
# SPDX-License-Identifier: AGPL-3.0-only
"""2.4.1: PO노트 고정밀 모델(Cohere Transcribe 2 Nano, stt_cohere.py)과 그 모델의 내려받기·풀기(stt.py).

실제 모델(약 284MB)로 재는 정확도·속도·신뢰도 문턱은 tools/asr_eval.py와 CI의 stt-eval 작업이 맡는다.
여기서는 모델 없이 확인할 수 있는 것만 본다: 토큰 → 글, 소리 특징의 모양, 긴 소리 나누기, 디코딩 반복과 신뢰도,
바이트 섞기 + gzip 풀기와 해시 확인, 라이브러리가 없을 때 모델 숨기기, 엔진별 신뢰도 문턱."""
import gzip
import hashlib
import io
import json
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
import stt  # noqa: E402
import stt_cohere  # noqa: E402
from test_po_note import FakeLocal, FakeRefiner  # noqa: E402

try:
    import numpy as np
except ImportError:  # pragma: no cover
    np = None

CFG = {"sample_rate": 16000, "feature_bins": 8, "fft_size": 512, "window_size": 400, "hop_size": 160,
       "dither": 1e-05, "preemphasis": 0.97, "max_chunk_samples": 16000 * 3, "boundary_search_samples": 16000,
       "energy_window_samples": 1600, "eos_token_id": 3, "max_length": 64,
       "prompts": {"ko": {"verbatim": [9, 4, 110]}, "auto": {"verbatim": [9, 4, 21]}}}


def write_tokenizer(path):
    vocab = {"<unk>": 0, "<pad>": 2, "<|endoftext|>": 3, "<|startoftranscript|>": 4, "▁": 9,
             "▁안녕": 20, "하세요": 21, ".": 22, "▁Hello": 23, "<0xED>": 30, "<0x95>": 31, "<0x9C>": 32, "<0xFF>": 33}
    path.write_text(json.dumps({
        "added_tokens": [{"id": i, "content": c, "special": True} for c, i in vocab.items() if c.startswith("<|") or c in ("<unk>", "<pad>")],
        "decoder": {"type": "Sequence", "decoders": [{"type": "Replace"}, {"type": "ByteFallback"}, {"type": "Fuse"},
                                                     {"type": "Strip"}]},
        "model": {"type": "BPE", "byte_fallback": True, "vocab": vocab},
    }, ensure_ascii=False), encoding="utf-8")


class DetokenizerTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        path = Path(self.temp.name) / "tokenizer.json"
        write_tokenizer(path)
        self.tok = stt_cohere.Detokenizer(path)

    def tearDown(self):
        self.temp.cleanup()

    def test_spaces_specials_and_byte_fallback(self):
        self.assertEqual(self.tok.decode([4, 20, 21, 22, 3]), "안녕하세요.")
        self.assertEqual(self.tok.decode([20, 23]), "안녕 Hello")
        self.assertEqual(self.tok.decode([20, 30, 31, 32]), "안녕한")  # ED 95 9C = '한'
        self.assertEqual(self.tok.decode([20, 33, 22]), "안녕�.")  # 깨진 바이트는 �
        self.assertEqual(self.tok.decode([30, 31, 20]), "�� 안녕")  # 덜 끝난 글자도 바이트마다 �
        self.assertEqual(self.tok.decode([9999]), "")

    def test_rejects_other_decoders(self):
        path = Path(self.temp.name) / "other.json"
        data = json.loads((Path(self.temp.name) / "tokenizer.json").read_text(encoding="utf-8"))
        data["decoder"]["decoders"] = [{"type": "Metaspace"}]
        path.write_text(json.dumps(data), encoding="utf-8")
        with self.assertRaises(ValueError):
            stt_cohere.Detokenizer(path)


@unittest.skipIf(np is None, "numpy 없음")
class FeatureTests(unittest.TestCase):
    def tables(self):
        rng = np.random.default_rng(0)
        return np.concatenate([np.hanning(400), rng.random(8 * 257)]).astype("<f4")

    def test_shape_mask_and_normalization(self):
        audio = np.sin(np.arange(16000 * 2 + 37) / 7).astype(np.float32) * 0.1
        out = stt_cohere.features(audio, self.tables(), CFG)
        frames = 1 + len(audio) // 160
        self.assertEqual(out["input_features"].shape, (1, frames, 8))
        self.assertEqual(out["input_features"].dtype, np.float32)
        self.assertEqual(out["attention_mask"].dtype, np.bool_)
        self.assertEqual(int(out["attention_mask"].sum()), len(audio) // 160)  # 마지막 프레임은 가린다
        self.assertTrue(np.all(out["input_features"][0, -1] == 0))
        valid = out["input_features"][0, :-1]
        np.testing.assert_allclose(valid.mean(axis=0), 0, atol=1e-4)
        np.testing.assert_allclose(valid.std(axis=0, ddof=1), 1, atol=1e-3)

    def test_too_short(self):
        with self.assertRaises(ValueError):
            stt_cohere.features(np.zeros(300, np.float32), self.tables(), CFG)

    def test_long_audio_is_split_at_quiet_points(self):
        audio = np.ones(16000 * 7, np.float32)
        audio[16000 * 2 + 3200:16000 * 2 + 4800] = 0  # 3초 한도 안, 2.2초쯤이 조용하다
        parts = list(stt_cohere.chunks(audio, CFG))
        self.assertEqual(sum(len(p) for p in parts), len(audio))
        self.assertTrue(all(len(p) <= CFG["max_chunk_samples"] for p in parts))
        self.assertEqual(len(parts[0]), 16000 * 2 + 3200)


class FakeSession:
    def __init__(self, inputs, outputs, fn):
        self._inputs = [type("I", (), {"name": n, "shape": s})() for n, s in inputs]
        self._outputs = [type("O", (), {"name": n})() for n in outputs]
        self.fn, self.calls = fn, []

    def get_inputs(self):
        return self._inputs

    def get_outputs(self):
        return self._outputs

    def run(self, _, feed):
        self.calls.append(feed)
        return self.fn(feed)


@unittest.skipIf(np is None, "numpy 없음")
class DecodeTests(unittest.TestCase):
    def recognizer(self, script):
        """script: 디코더가 차례로 고를 토큰. 고른 토큰의 logit은 5(나머지 0)."""
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        write_tokenizer(Path(temp.name) / "tokenizer.json")
        r = object.__new__(stt_cohere.Recognizer)
        r.cfg, r.prompt = CFG, CFG["prompts"]["ko"]["verbatim"]
        r.tables = np.concatenate([np.hanning(400), np.ones(8 * 257)]).astype("<f4")
        r.tokenizer = stt_cohere.Detokenizer(Path(temp.name) / "tokenizer.json")
        r.encoder = FakeSession([("input_features", None), ("input.attention_mask", None)],
                                ["last_hidden_state", "output.attention_mask"],
                                lambda f: [np.zeros((1, 5, 4), np.float32), np.ones((1, 5), np.int32)])
        r.cache_init = FakeSession([("encoder_outputs.last_hidden_state", None), ("encoder_outputs.attention_mask", None)],
                                   ["cross_attn.0.encoder.key"], lambda f: [np.zeros((1, 2, 5, 4), np.float32)])
        steps = list(script)

        def decode(feed):
            logits = np.zeros((1, feed["input_ids"].shape[1], 40), np.float32)
            logits[0, -1, steps.pop(0) if steps else 20] = 5.0
            past = feed["past_key_values.0.decoder.key"]
            return [logits, np.zeros((1, 2, past.shape[2] + feed["input_ids"].shape[1], 4), np.float32)]
        r.decoder = FakeSession([("input_ids", None), ("position_ids", None), ("cross_bias", None),
                                 ("cross_attn.0.encoder.key", None), ("past_key_values.0.decoder.key", (1, 2, "p", 4))],
                                ["logits", "present.0.decoder.key"], decode)
        r._past = {"past_key_values.0.decoder.key": (2, 4)}
        return r

    def test_greedy_decoding_carries_cache_and_reports_confidence(self):
        r = self.recognizer([20, 21, 22, 3])
        text, conf = r.recognize(np.ones(16000, np.float32) * 0.1)
        self.assertEqual(text, "안녕하세요.")
        p = 1 / (1 + 39 * np.exp(-5))  # 고른 토큰의 softmax 확률
        self.assertAlmostEqual(conf, round(p, 3))
        feeds = r.decoder.calls
        self.assertEqual(feeds[0]["input_ids"].tolist(), [[9, 4, 110]])  # 프롬프트는 한 번에
        self.assertEqual(feeds[0]["position_ids"].tolist(), [[0, 1, 2]])
        self.assertEqual(feeds[1]["input_ids"].tolist(), [[20]])
        self.assertEqual(feeds[1]["position_ids"].tolist(), [[3]])
        self.assertEqual(feeds[1]["past_key_values.0.decoder.key"].shape[2], 3)  # 앞 단계의 캐시를 넘긴다
        self.assertEqual(feeds[0]["cross_bias"].shape, (1, 1, 1, 5))

    def test_runaway_output_stops_and_asks_for_server(self):
        r = self.recognizer([])  # 끝 토큰을 내지 않고 같은 말을 되풀이
        text, conf = r.recognize(np.ones(8000, np.float32) * 0.1)
        limit = stt_cohere.TOKENS_MIN + int(0.5 * stt_cohere.TOKENS_PER_SECOND)
        self.assertEqual(len(r.decoder.calls), limit)
        self.assertTrue(text)
        self.assertEqual(conf, 0.0)

    def test_silence_gives_no_text(self):
        r = self.recognizer([3])
        self.assertEqual(r.recognize(np.zeros(16000, np.float32)), ("", None))
        self.assertEqual(r.recognize(np.zeros(100, np.float32)), ("", None))


def shuffle_gzip(data, block=1024 * 1024):
    """byte-shuffle-gzip-v1로 줄인다(변환본 저장소가 하는 일의 반대)."""
    out = bytearray()
    for i in range(0, len(data), block):
        chunk = data[i:i + block]
        aligned = len(chunk) // 4 * 4
        out += np.frombuffer(chunk[:aligned], np.uint8).reshape(-1, 4).T.tobytes() + chunk[aligned:]
    return gzip.compress(bytes(out))


class FakeResponse:
    def __init__(self, body):
        self.status_code, self.body = 200, body

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def iter_content(self, chunk_size):
        stream = io.BytesIO(self.body)
        while chunk := stream.read(chunk_size):
            yield chunk


@unittest.skipIf(np is None, "numpy 없음")
class PackedDownloadTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.dir = Path(self.temp.name)

    def tearDown(self):
        self.temp.cleanup()

    def test_unshuffle_round_trip_and_checksum(self):
        data = bytes(np.random.default_rng(1).integers(0, 256, 1024 * 1024 * 2 + 4099, dtype=np.uint8))
        src, dst = self.dir / "w.bsgz", self.dir / "w"
        src.write_bytes(shuffle_gzip(data))
        stt._unshuffle(src, dst, len(data), hashlib.sha256(data).hexdigest())
        self.assertEqual(dst.read_bytes(), data)
        with self.assertRaises(stt.SttError):
            stt._unshuffle(src, dst, len(data), "0" * 64)
        with self.assertRaises(stt.SttError):
            stt._unshuffle(src, dst, len(data) + 1, hashlib.sha256(data).hexdigest())  # 잘린 파일

    def test_download_verifies_packed_and_restored_files(self):
        weights, graph = bytes(range(256)) * 41, b"graph"
        packed = shuffle_gzip(weights)
        sha = lambda b: hashlib.sha256(b).hexdigest()  # noqa: E731
        model = {"label": "t", "desc": "", "kind": "cohere", "dir": "t", "files": [
            ("enc/model.onnx", "https://x/enc/model.onnx", len(graph), sha(graph)),
            ("enc/model.onnx.data", "https://x/enc/model.onnx.data.bsgz", len(weights), sha(weights),
             (len(packed), sha(packed))),
        ]}
        bodies = {"https://x/enc/model.onnx": graph, "https://x/enc/model.onnx.data.bsgz": packed}
        progress = []
        with patch.object(stt, "MODELS_DIR", self.dir), patch.object(stt, "VAD_FILES", []), \
                patch.dict(stt.LOCAL_MODELS, {"t": model}), \
                patch.object(stt.requests, "get", lambda url, **kw: FakeResponse(bodies[url])):
            self.assertFalse(stt.model_installed("t"))
            stt.download("t", lambda done, total: progress.append((done, total)))
            self.assertTrue(stt.model_installed("t"))
            self.assertEqual((self.dir / "t" / "enc" / "model.onnx.data").read_bytes(), weights)
            self.assertEqual(sorted(p.name for p in (self.dir / "t" / "enc").iterdir()), ["model.onnx", "model.onnx.data"])
            self.assertEqual(progress[-1], (len(graph) + len(packed),) * 2)  # 진행률은 받는 크기로 센다

    def test_cohere_entry_matches_the_pinned_bundle(self):
        m = stt.LOCAL_MODELS["cohere"]
        names = [f[0] for f in m["files"]]
        for need in ("config.json", "frontend.f32", "tokenizer.json", "encoder/model.onnx", "encoder/model.onnx.data",
                     "cache_init/model.onnx", "cache_init/model.onnx.data", "decoder/model.onnx", "decoder/model.onnx.data"):
            self.assertIn(need, names)
        for f in m["files"]:
            self.assertIn("/resolve/0f160e8363f4febc59b4d8524a12239995f25b5f/", f[1])  # 커밋 고정
            self.assertEqual(len(f[3]), 64)
            self.assertEqual(f[1].endswith(".bsgz"), len(f) > 4)
        self.assertEqual(round(sum(stt._download_size(f) for f in m["files"]) / 1e6), 284)


class RuntimeTests(unittest.TestCase):
    def test_model_is_hidden_when_its_library_is_missing(self):
        with patch.dict(stt._runtime_ok, {("onnxruntime",): False}):
            self.assertNotIn("cohere", [m["key"] for m in stt.models_status()])
        with patch.dict(stt._runtime_ok, {("onnxruntime",): True}):
            row = [m for m in stt.models_status() if m["key"] == "cohere"][0]
            self.assertEqual(row["size_mb"], 284)
        self.assertEqual(stt.LOCAL_MODELS["cohere"]["conf_threshold"], 0.95)
        self.assertIn("ko", [m["key"] for m in stt.models_status()])


@unittest.skipIf(np is None, "numpy 없음")
class ThresholdTests(unittest.TestCase):
    def test_hybrid_uses_the_engine_threshold(self):
        def run(threshold):
            local = FakeLocal([0.85] * 3)
            if threshold is not None:
                local.conf_threshold = threshold
            refiner = FakeRefiner(lambda drafts: drafts)
            session = stt.LiveSession(local, lambda s: None, refiner=refiner, on_refine=lambda *a: None)
            session._segmenter = type("S", (), {"_np": np})()
            t = threading.Thread(target=session._refine_loop)
            t.start()
            for i in range(3):
                session._jobs.put((i * 16000 * 12, np.zeros(16000 * 10, dtype=np.float32)))
            session._jobs.put(None)
            session._transcribe()
            t.join(5)
            return len(refiner.calls)
        self.assertEqual(run(None), 0)   # 기본 문턱 0.8: 0.85는 확신
        self.assertEqual(run(0.9), 1)    # 엔진 문턱 0.9: 보정한다

    def test_segments_carry_the_engine_low_flag(self):
        segs = []
        local = FakeLocal([0.9, 0.97])
        local.conf_threshold = 0.95
        session = stt.LiveSession(local, segs.append)
        session._segmenter = type("S", (), {"_np": np})()
        for i in range(2):
            session._jobs.put((i * 16000 * 12, np.zeros(16000, dtype=np.float32)))
        session._jobs.put(None)
        session._transcribe()
        self.assertEqual([s.get("low") for s in segs], [None, None])  # 하이브리드가 아니면 conf가 없다

        session = stt.LiveSession(local, segs.append, refiner=FakeRefiner(lambda d: d), on_refine=lambda *a: None)
        local.confs = [0.9, 0.97]
        segs.clear()
        session._segmenter = type("S", (), {"_np": np})()
        for i in range(2):
            session._jobs.put((i * 16000 * 12, np.zeros(16000, dtype=np.float32)))
        session._jobs.put(None)
        session._transcribe()
        self.assertEqual([s["low"] for s in segs], [True, False])


if __name__ == "__main__":
    unittest.main()
