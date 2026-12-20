# SPDX-FileCopyrightText: 2026 Beomjoon Kim
# SPDX-License-Identifier: AGPL-3.0-only
"""음성 입출력(2.6, main.Bridge의 믹스인): 채팅 입력창의 마이크 버튼과 답변 읽어 주기 설정.

- 음성 입력: PO노트와 같은 마이크·VAD·로컬 음성 인식(stt.LiveSession + stt.LocalEngine)을 쓴다. 음성은 이 PC 밖으로
  보내지 않는다(Cloud 음성 인식을 쓰지 않음). 인식 모델은 PO노트 설정의 모델(po_model), 없으면 한국어 모델(약 76MB)을 받게 한다.
- 말을 시작한 뒤 SILENCE_STOP초 조용하면 저절로 끝난다. 아무 말이 없으면 NO_SPEECH초 뒤, 길어도 MAX_SECONDS초에 끝난다.
  다시 누르면 바로 끝난다. 인식한 글은 {"type": "voice"} 이벤트로 화면에 보낸다(text: 지금까지, final: 끝).
- PO노트 녹음과 마이크를 함께 쓰지 않는다.
- 음성 출력(읽어 주기)은 화면(web/voice.js)이 OS 음성(speechSynthesis, 이 PC 안의 음성만)으로 한다. 여기서는 설정만 저장한다.
"""
import threading
import time

import storage
import stt

SILENCE_STOP = 1.4
NO_SPEECH = 8.0
MAX_SECONDS = 90.0
DEFAULT_OPTIONS = {"read": False, "autosend": False}


class VoiceApi:
    _voice = None            # {"session", "text", "started", "last_speech", "spoke", "stop"}

    def _voice_options(self):
        raw = self._config.get("voice") if isinstance(self._config.get("voice"), dict) else {}
        return {k: bool(raw.get(k, v)) for k, v in DEFAULT_OPTIONS.items()}

    def _voice_model(self):
        key = self._config.get("po_model", stt.DEFAULT_MODEL)
        return key if key in stt.LOCAL_MODELS else stt.DEFAULT_MODEL

    def voice_state(self):
        ok, reason = stt.available()
        key = self._voice_model()
        installed = ok and stt.model_installed(key)
        m = stt.LOCAL_MODELS[key]
        return {"ok": True, "available": ok, "reason": "" if ok else reason, "model": key, "model_label": m["label"],
                "model_installed": bool(installed),
                "model_size": f"{sum(f[2] for f in m.get('files') or []) / 2**20:.0f}MB" if m.get("files") else "",
                "listening": self._voice is not None, "options": self._voice_options()}

    def voice_set_options(self, values):
        values = values if isinstance(values, dict) else {}
        opts = self._voice_options()
        for k in DEFAULT_OPTIONS:
            if k in values:
                opts[k] = bool(values[k])
        with self._lock:
            self._config["voice"] = opts
            storage.save_config(self._config)
        return {"ok": True, "options": opts}

    def voice_start(self):
        ok, reason = stt.available()
        if not ok:
            return {"ok": False, "error": reason}
        if self._voice is not None:
            return {"ok": False, "error": "이미 듣고 있습니다."}
        if getattr(self, "_po_session", None):
            return {"ok": False, "error": "PO노트가 녹음 중이라 마이크를 쓸 수 없습니다."}
        key = self._voice_model()
        if not stt.model_installed(key):
            m = stt.LOCAL_MODELS[key]
            return {"ok": False, "need_model": True, "model": key, "model_label": m["label"],
                    "error": f"음성 인식 모델({m['label']})을 먼저 받아야 합니다."}
        try:
            if not stt.vad_installed():
                stt.download(None)   # 음성 구간 검출 모델(약 2MB)
            engine = stt.LocalEngine(key, self._config.get("po_language", "ko"))
        except stt.SttError as e:
            return {"ok": False, "error": str(e)}
        except Exception as e:
            return {"ok": False, "error": f"음성 인식을 시작하지 못했습니다: {type(e).__name__}: {e}"}
        state = {"text": [], "started": time.monotonic(), "last_speech": 0.0, "spoke": False,
                 "stop": threading.Event(), "level_at": 0.0}

        def on_segment(segment):
            text = str(segment.get("text") or "").strip()
            if text:
                state["text"].append(text)
                self._push({"type": "voice", "kind": "text", "text": " ".join(state["text"])})

        def on_level(level, speaking):
            now = time.monotonic()
            if speaking:
                state["spoke"] = True
                state["last_speech"] = now
            if now - state["level_at"] >= 0.1:
                state["level_at"] = now
                self._push({"type": "voice", "kind": "level", "level": round(float(level), 3), "speaking": bool(speaking)})

        def on_error(message):
            self._push({"type": "voice", "kind": "error", "error": str(message)})

        device = self._config.get("po_device", "")
        session = stt.LiveSession(engine, on_segment, on_level, on_error, device=device if device != "" else None)
        try:
            session.start()
        except stt.SttError as e:
            return {"ok": False, "error": str(e)}
        except Exception as e:
            return {"ok": False, "error": f"마이크를 열지 못했습니다: {type(e).__name__}: {e}"}
        state["session"] = session
        self._voice = state
        threading.Thread(target=self._voice_watch, args=(state,), daemon=True).start()
        self._push({"type": "voice", "kind": "start", "model": engine.label})
        return {"ok": True, "model": engine.label}

    def _voice_watch(self, state):
        """말을 마치면(조용해지면), 말이 없으면, 너무 길면 저절로 끝낸다."""
        while not state["stop"].wait(0.1):
            now = time.monotonic()
            if state["spoke"] and now - state["last_speech"] >= SILENCE_STOP:
                break
            if not state["spoke"] and now - state["started"] >= NO_SPEECH:
                break
            if now - state["started"] >= MAX_SECONDS:
                break
        self._voice_finish(state)

    def voice_stop(self):
        state = self._voice
        if state is None:
            return {"ok": True}
        state["stop"].set()
        return {"ok": True}

    def _voice_finish(self, state):
        if state.get("finished"):
            return
        state["finished"] = True
        try:
            state["session"].stop(timeout=30)   # 남은 말 구간을 받아 적는다
        except Exception:
            pass
        if self._voice is state:
            self._voice = None
        text = " ".join(state["text"]).strip()
        self._push({"type": "voice", "kind": "final", "text": text,
                    "notice": "" if text else ("말소리가 들리지 않았습니다." if not state["spoke"] else "알아듣지 못했습니다. 다시 말해 주세요.")})
