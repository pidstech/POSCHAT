# SPDX-FileCopyrightText: 2026 Beomjoon Kim
# SPDX-License-Identifier: AGPL-3.0-only
"""Adaptive AI 화면 API(1.17, main.Bridge의 믹스인): 'AI 실행 정책' 창, 로컬 AI 관리, 대화별 자동·로컬 모델, 통계.

- 설정은 config["adaptive"](adaptive_engine.DEFAULTS). 기본은 꺼짐이라 켜기 전에는 예전 동작과 같다.
- 로컬 실행기 연결·모델 목록·받기·지우기는 사용자가 이 창에서 누를 때만 한다. 받기 전에는 크기·출처·라이선스를 먼저 보인다.
- 웹페이지·PDF·MCP 결과는 이 API를 부를 수 없다(웹페이지 뷰에는 js_api가 없다). 그래서 외부 콘텐츠가 정책을 바꾸지 못한다.
"""
import sys
import threading
import time

import adaptive_cost
import adaptive_gate
import adaptive_engine
import adaptive_router
import api
import local_ai
import local_setup
import storage
import telemetry
from api import ApiError, ApiSettings


class AdaptiveApi:
    # ---- 상태 ----

    def _adaptive(self):
        return adaptive_engine.settings(self._config)

    def _local_runtime(self):
        rt = getattr(self, "_local_rt", None)
        if rt is None:
            rt = self._local_rt = adaptive_engine.LocalRuntime(lambda: self._config)
        return rt

    def _adaptive_public(self):
        s = self._adaptive()
        return {"enabled": s["enabled"], "policy": s["policy"], "show_badge": bool(s.get("show_badge", True)),
                "default_model": s["local"].get("default_model") or "", "local_supported": local_ai.SUPPORTED,
                "code_model": (s["local"].get("roles") or {}).get("code") or ""}

    def _cloud_guard(self, kind):
        """api.cloud_guard: Local Only 정책이면 Cloud 모델 호출을 막는다(라우터를 거치지 않는 호출까지)."""
        if adaptive_engine.local_only(self._config):
            telemetry.record("routing_failure", kind="local_only_blocked", policy="local_only", purpose=kind)
            raise ApiError("Local Only 정책이라 Cloud 모델을 부르지 않았습니다. 설정 → AI 실행 정책에서 정책을 바꾸거나 로컬 모델을 고르세요.")

    def adaptive_state(self, refresh=False):
        """AI 실행 정책 창: 설정, 로컬 실행기 상태, 설치된 모델(기능·크기·메모리 추정), 이 PC 자원, Cloud 예산."""
        rt = self._local_runtime()
        if refresh:
            rt.forget()
        s = self._adaptive()
        health = rt.health() if local_ai.SUPPORTED else {"ok": False, "error": "이 기기(안드로이드)에서는 로컬 AI를 쓸 수 없습니다."}
        models = rt.models() if health.get("ok") else []
        res = rt.resources() if local_ai.SUPPORTED else {}
        budget = local_ai.memory_budget(res) if res else None
        num_ctx = int(s["local"].get("num_ctx") or 8192)
        rows = []
        for m in models:
            need = local_ai.estimate_memory(m.get("size"), num_ctx)
            rows.append({**m, "memory_est": need, "memory_ok": need is None or budget is None or need <= budget,
                         "speed": (s["local"].get("speed") or {}).get(m["id"])})
        cloud_models = [{"id": mid, "label": label} for mid, label in self._models(self._mode())]
        return {"ok": True, "settings": s, "supported": local_ai.SUPPORTED, "health": health, "models": rows,
                "resources": res, "memory_budget": budget, "cloud_models": cloud_models,
                "cloud_model": self._adaptive_cloud_model(), "light_model": self._adaptive_light_model(),
                "light_suggestions": [m for m in ("claude-haiku-5-5", "gpt-5-mini-gs-2025-08-07", "gemini-3.8-flash",
                                                  "gpt-4.1-mini-gs-2025-04-14") if m in self._model_ids(self._mode())],
                "has_cloud_key": bool(self._api_key()),
                "budget": adaptive_engine.budget_state(self._config), "policies": adaptive_router.POLICY_LABELS,
                "stats": adaptive_router.load_stats(), "download": getattr(self, "_ai_download", None),
                "economics": self._adaptive_economics()}

    def _adaptive_economics(self, est_tokens=2000):
        """정책 창의 손익분기 미리 보기: 지금 단가(경량·프런티어)와 최근 실측 토큰 분포로, 요청 길이 est_tokens일 때."""
        s = self._adaptive()
        light, frontier = self._adaptive_light_model(), self._adaptive_cloud_model()
        rates = (self._config.get("telemetry") or {}).get("rates") or {}
        pl, src_l = adaptive_cost.prices_for(light, s["prices"], rates)
        pf, src_f = adaptive_cost.prices_for(frontier, s["prices"], rates)
        out = {"light_model": light, "frontier_model": frontier, "light_source": src_l, "frontier_source": src_f,
               "light_prices": pl.to_dict() if pl else None, "frontier_prices": pf.to_dict() if pf else None, "est_tokens": est_tokens}
        if not light or pl is None or pf is None or src_l != src_f:
            return {**out, "known": False}
        events = [e for e in telemetry.load(30) if e.get("type") == "cloud_inference" and e.get("measured")]
        prof = adaptive_cost.measured_profile(events, est_tokens)
        prof.R = adaptive_router.estimate_tokens(adaptive_engine.CONSULT_RULE)
        p_esc = adaptive_engine.DEFAULT_P_ESCALATE   # 미리 보기는 작업을 모르므로 기본 승격 확률
        d = adaptive_cost.decide(pl, pf, prof, p_esc, cache=s["prompt_cache"])
        d_cache = adaptive_cost.decide(pl, pf, prof, p_esc, cache=True)
        return {**out, **d, "known": True, "measured_samples": len(events),
                "breakeven_consult_cached": d_cache["breakeven_consult"]}

    def adaptive_save(self, values):
        """정책 창의 저장. 알 수 없는 값은 무시하고, 주소는 정책(local_ai.check_endpoint)을 통과해야 저장한다."""
        values = values if isinstance(values, dict) else {}
        s = self._adaptive()
        local = dict(s["local"])
        if "endpoint" in values or "allow_remote" in values:
            allow = bool(values.get("allow_remote", local.get("allow_remote")))
            try:
                endpoint, _ = local_ai.check_endpoint(values.get("endpoint", local.get("endpoint")), allow, resolve=False)
            except local_ai.LocalAIError as e:
                return {"ok": False, "error": str(e)}
            local.update(endpoint=endpoint, allow_remote=allow)
        if "default_model" in values:
            model = str(values.get("default_model") or "").strip()
            if model and not local_ai.valid_model_name(model):
                return {"ok": False, "error": "로컬 모델 이름이 올바르지 않습니다."}
            local["default_model"] = model
        if "num_ctx" in values:
            try:
                local["num_ctx"] = max(2048, min(262144, int(values["num_ctx"])))
            except (TypeError, ValueError):
                pass
        if "code_model" in values:   # 2.9.12 코딩 담당(roles.code). 비우면 코드 작업도 보통 라우팅
            model = str(values.get("code_model") or "").strip()
            if model and not local_ai.valid_model_name(model):
                return {"ok": False, "error": "코딩 모델 이름이 올바르지 않습니다."}
            roles = {k: v for k, v in (local.get("roles") or {}).items() if k != "code"}
            local["roles"] = {**roles, **({"code": model} if model else {})}
        if values.get("think") in ("auto", "on", "off"):
            local["think"] = values["think"]
        if "keep_alive" in values:
            value = str(values.get("keep_alive") or "").strip()
            if not adaptive_engine.KEEP_ALIVE_RE.match(value):
                return {"ok": False, "error": "모델을 남겨 둘 시간은 30m·2h·-1(계속)처럼 적으세요."}
            local["keep_alive"] = value
        s["local"] = local
        if "enabled" in values:
            s["enabled"] = bool(values["enabled"])
        if values.get("policy") in adaptive_router.POLICIES:
            s["policy"] = values["policy"]
        if "light_model" in values:  # 3단계의 경량 Cloud 모델: 지금 API 방식에서 고를 수 있는 모델만, 비우면 쓰지 않음
            model = str(values.get("light_model") or "")
            s["light_model"] = model if model in self._model_ids(self._mode()) else ""
        if "consult_max" in values:
            try:
                s["consult_max"] = max(0, min(2, int(values["consult_max"])))
            except (TypeError, ValueError):
                pass
        if isinstance(values.get("prices"), dict):  # {모델: {input, output, cache_read, cache_write, call}} — 둘 다 있어야 저장
            prices = {}
            for model, raw in list(values["prices"].items())[:20]:
                p = adaptive_cost.Prices.from_config(raw)
                if p is not None and model in self._model_ids(self._mode()):
                    prices[model] = {k: v for k, v in p.to_dict().items() if v is not None and (k != "call" or v)}
            s["prices"] = prices
        for key in ("escalation", "show_badge", "manual_fallback", "consult", "tiered", "prompt_cache"):
            if key in values:
                s[key] = bool(values[key])
        for key, lo, hi in (("max_escalations", 0, adaptive_engine.MAX_ESCALATIONS), ("local_retries", 0, 1)):
            if key in values:
                try:
                    s[key] = max(lo, min(hi, int(values[key])))
                except (TypeError, ValueError):
                    pass
        if "cloud_model" in values:
            model = str(values.get("cloud_model") or "")
            s["cloud_model"] = model if model in self._model_ids(self._mode()) else ""
        if isinstance(values.get("budget"), dict):
            b = dict(s["budget"])
            for key in ("weekly_calls", "weekly_credits"):
                try:
                    b[key] = max(0, float(values["budget"].get(key) or 0)) if key == "weekly_credits" else max(0, int(values["budget"].get(key) or 0))
                except (TypeError, ValueError):
                    pass
            s["budget"] = b
        if "max_cost_per_request" in values:
            try:
                s["max_cost_per_request"] = max(0.0, float(values["max_cost_per_request"] or 0))
            except (TypeError, ValueError):
                pass
        if values.get("latency") in ("normal", "fast"):
            s["latency"] = values["latency"]
        if isinstance(values.get("privacy"), dict):
            p = dict(s["privacy"])
            for key in ("sensitive_local_only", "attachments_to_cloud"):
                if key in values["privacy"]:
                    p[key] = bool(values["privacy"][key])
            s["privacy"] = p
        if values.get("local_only_tools") in ("allow", "block"):
            s["local_only_tools"] = values["local_only_tools"]
        with self._lock:
            self._config["adaptive"] = s
            storage.save_config(self._config)
        self._local_runtime().forget()
        return {**self.adaptive_state(), "app": self.get_state()}

    def _adaptive_light_model(self):
        s = self._adaptive()
        light = s.get("light_model") or ""
        return light if light in self._model_ids(self._mode()) and light != self._adaptive_cloud_model() else ""

    def _adaptive_cloud_model(self):
        s = self._adaptive()
        return s["cloud_model"] if s["cloud_model"] in self._model_ids(self._mode()) else self._default_model()

    # ---- 로컬 AI 관리 ----

    def adaptive_test_connection(self, endpoint=None, allow_remote=None):
        """연결 시험(저장하지 않는다). 주소를 주면 그 주소로, 아니면 저장된 주소로."""
        if not local_ai.SUPPORTED:
            return {"ok": False, "error": "이 기기(안드로이드)에서는 로컬 AI를 쓸 수 없습니다."}
        local = self._adaptive()["local"]
        try:
            p = local_ai.OllamaProvider(endpoint if endpoint is not None else local.get("endpoint"),
                                        bool(local.get("allow_remote") if allow_remote is None else allow_remote))
        except local_ai.LocalAIError as e:
            return {"ok": False, "error": str(e)}
        h = p.health_check()
        if not h["ok"]:
            return {"ok": False, "error": h["error"], "health": h}
        try:
            models = p.list_models()
        except local_ai.LocalAIError as e:
            return {"ok": False, "error": str(e), "health": h}
        return {"ok": True, "health": h, "models": models}

    def adaptive_model_info(self, model):
        try:
            caps = self._local_runtime().capabilities(str(model))
        except local_ai.LocalAIError as e:
            return {"ok": False, "error": str(e)}
        return {"ok": True, "model": model, "capabilities": caps}

    def adaptive_measure(self, model):
        """속도 측정(짧은 질문 하나, 로컬에서만 돈다). 결과는 설정에 남겨 라우터가 '빠른 응답 우선'에 쓴다."""
        try:
            m = self._local_runtime().provider().measure(str(model))
        except local_ai.LocalAIError as e:
            return {"ok": False, "error": str(e)}
        with self._lock:
            s = self._adaptive()
            s["local"].setdefault("speed", {})[str(model)] = {**m, "at": time.time()}
            self._config["adaptive"] = s
            storage.save_config(self._config)
        return {"ok": True, "speed": m}

    def adaptive_test_chat(self, model, text):
        """모델별 간단한 시험 대화(로컬에서만, 대화 기록에 남기지 않는다)."""
        text = str(text or "").strip()[:2000]
        if not text:
            return {"ok": False, "error": "보낼 글을 쓰세요."}
        try:
            res = self._local_runtime().provider().stream(local_ai.LocalRequest(model=str(model), prompt=text, timeout=180,
                                                                                 max_tokens=512), None, None)
        except local_ai.LocalAIError as e:
            return {"ok": False, "error": str(e)}
        return {"ok": True, "text": res.text, "ms": res.ms, "tokens_per_s": res.tokens_per_s, "output_tokens": res.output_tokens}

    def adaptive_pull_preview(self, model):
        """받기 전 확인: 크기·출처·라이선스·남은 디스크(사용자가 '확인'을 눌렀을 때만 공개 저장소에 묻는다)."""
        if not local_ai.SUPPORTED:
            return {"ok": False, "error": "이 기기에서는 로컬 AI를 쓸 수 없습니다."}
        try:
            info = local_ai.pull_preview(str(model).strip())
        except local_ai.LocalAIError as e:
            return {"ok": False, "error": str(e)}
        free = local_ai.disk_free()
        return {"ok": True, **info, "disk_free": free, "disk_ok": free is None or not info["size"] or free > info["size"] * 1.1}

    def adaptive_pull(self, model):
        """모델 받기(백그라운드). 진행은 {"type": "adaptive", "kind": "pull"} 이벤트. 한 번에 하나만."""
        model = str(model or "").strip()
        if not local_ai.valid_model_name(model):
            return {"ok": False, "error": "모델 이름이 올바르지 않습니다(예: qwen2.5:7b)."}
        if getattr(self, "_ai_download", None):
            return {"ok": False, "error": "다른 모델을 받고 있습니다."}
        self._ai_download = {"model": model, "done": 0, "total": 0, "status": "시작"}
        self._ai_pull_cancel = threading.Event()
        threading.Thread(target=self._adaptive_pull_work, args=(model,), daemon=True).start()
        return {"ok": True}

    def _adaptive_pull_work(self, model):
        last = [0.0]

        def progress(done, total, status):
            self._ai_download = {"model": model, "done": done, "total": total, "status": status}
            if time.monotonic() - last[0] > 0.3:
                last[0] = time.monotonic()
                self._push({"type": "adaptive", "kind": "pull", **self._ai_download})

        try:
            self._local_runtime().provider().pull(model, progress, self._ai_pull_cancel.is_set)
            self._local_runtime().forget()
            self._push({"type": "adaptive", "kind": "pull_done", "model": model})
        except local_ai.LocalAIError as e:
            self._push({"type": "adaptive", "kind": "pull_error", "model": model, "error": str(e), "error_kind": e.kind})
        finally:
            self._ai_download = None

    def adaptive_pull_cancel(self):
        ev = getattr(self, "_ai_pull_cancel", None)
        if ev:
            ev.set()
        return {"ok": True}

    def adaptive_delete_model(self, model):
        try:
            self._local_runtime().provider().delete(str(model))
        except local_ai.LocalAIError as e:
            return {"ok": False, "error": str(e)}
        self._local_runtime().forget()
        return {"ok": True}

    # ---- 로컬 모델 간편 설정(2.6, local_setup.py) ----

    def local_setup_state(self):
        """간편 설정 창: 이 PC 사양, 추천 모델, Ollama 상태, 받아 둔 모델, 진행 중인 설치."""
        if not local_ai.SUPPORTED:
            return {"ok": True, "supported": False}
        rt = self._local_runtime()
        rt.forget()
        s = self._adaptive()
        res = rt.resources()
        disk = local_ai.disk_free()
        rec = local_setup.recommend(res, disk, int(s["local"].get("num_ctx") or 8192))
        health = rt.health()
        installed = [m["id"] for m in rt.models()] if health.get("ok") else []
        for o in rec["options"]:
            o["installed"] = o["id"] in installed
        return {"ok": True, "supported": True, "resources": res, "disk_free": disk, "recommendation": rec,
                "ollama": {"running": bool(health.get("ok")), "installed": bool(local_setup.ollama_paths()) or bool(health.get("ok")),
                           "version": health.get("version") or "", "loopback": local_setup.is_loopback(s["local"].get("endpoint"))},
                "platform": sys.platform, "gate": adaptive_gate.ENABLED, "installed": installed,
                "adaptive": {"enabled": s["enabled"], "policy": s["policy"], "default_model": s["local"].get("default_model") or "",
                             "code_model": (s["local"].get("roles") or {}).get("code") or ""},
                "task": getattr(self, "_local_setup_task", None)}

    def local_setup_start(self, model, enable=True):
        """버튼 하나: Ollama 확인·설치 → 모델 받기 → 기본 로컬 모델 지정(+ 자동 선택 켜기). 진행은 adaptive/setup 이벤트."""
        model = str(model or "").strip()
        if not local_ai.SUPPORTED:
            return {"ok": False, "error": "이 기기에서는 로컬 AI를 쓸 수 없습니다."}
        if not local_ai.valid_model_name(model):
            return {"ok": False, "error": "모델 이름이 올바르지 않습니다."}
        with self._lock:
            if getattr(self, "_local_setup_task", None) or getattr(self, "_ai_download", None):
                return {"ok": False, "error": "이미 모델을 받고 있습니다."}
            self._local_setup_task = {"model": model, "step": "ollama", "status": "running", "message": "확인하는 중…"}
            self._ai_pull_cancel = threading.Event()
        threading.Thread(target=self._local_setup_work, args=(model, bool(enable)), daemon=True).start()
        return {"ok": True}

    def local_setup_cancel(self):
        ev = getattr(self, "_ai_pull_cancel", None)
        if ev:
            ev.set()
        return {"ok": True}

    def local_setup_open_download(self):
        self._open_url(local_setup.OLLAMA_PAGE)
        return {"ok": True}

    def _local_setup_work(self, model, enable):
        cancel = self._ai_pull_cancel
        rt = self._local_runtime()
        last = [0.0]

        def step(name, status, info=None, force=False):
            task = {"model": model, "step": name, "status": status, **(info or {})}
            self._local_setup_task = task
            if force or status != "running" or time.monotonic() - last[0] > 0.3:
                last[0] = time.monotonic()
                self._push({"type": "adaptive", "kind": "setup", **task})

        try:
            local_setup.ensure_ollama(lambda: rt.provider().health_check(), self._adaptive()["local"].get("endpoint"),
                                      step, cancelled=cancel.is_set)
            rt.forget()
            if model in [m["id"] for m in rt.models()]:
                step("model", "done", {"message": f"{model}은(는) 이미 받아 두었습니다."})
            else:
                info = local_setup.find(model)
                size = info["size"] if info else 0
                try:
                    size = local_ai.pull_preview(model).get("size") or size
                except local_ai.LocalAIError:
                    pass
                free = local_ai.disk_free()
                if free is not None and size and free < size + 2 * local_setup.GB:
                    raise local_setup.SetupError(f"디스크 공간이 모자랍니다(필요 약 {size / local_setup.GB + 2:.1f}GB, "
                                                 f"남은 공간 {free / local_setup.GB:.1f}GB).", "disk")
                step("model", "running", {"message": f"{model} 받는 중…", "done": 0, "total": size}, force=True)
                rt.provider().pull(model, lambda done, total, status: step(
                    "model", "running", {"message": f"{model} 받는 중…", "done": done, "total": total or size}), cancel.is_set)
                step("model", "done", {"message": f"{model}을(를) 받았습니다."})
            gate = self._setup_gate_model(rt, model, step, cancel)
            rt.forget()
            coding = local_setup.is_coding(model)   # 2.9.12: 코딩 모델은 기본 모델을 바꾸지 않고 코딩 담당으로
            with self._lock:
                s = self._adaptive()
                roles = {**(s["local"].get("roles") or {}), **({"gate": gate} if gate else {}), **({"code": model} if coding else {})}
                s["local"] = {**s["local"], "roles": roles, **({} if coding else {"default_model": model})}
                if enable:
                    s["enabled"] = True
                self._config["adaptive"] = s
                storage.save_config(self._config)
            done = ("코딩 담당 모델로 정했습니다(PO 모드의 코드 작업과 Code 화면)." if coding else "기본 로컬 모델로 정했습니다.")
            step("settings", "done", {"message": done + (" PO 모드를 켰습니다." if enable else "")})
            self._push({"type": "adaptive", "kind": "setup_done", "model": model, "enabled": enable, "coding": coding,
                        "app": self.get_state()})
        except local_setup.SetupError as e:
            self._push({"type": "adaptive", "kind": "setup_error", "model": model, "error": str(e), "error_kind": e.kind,
                        **{k: v for k, v in e.extra.items() if k in ("url", "command")}})
        except local_ai.LocalAIError as e:
            kind = "cancelled" if e.kind == "cancelled" else "model"
            self._push({"type": "adaptive", "kind": "setup_error", "model": model, "error": str(e), "error_kind": kind})
        except Exception as e:
            self._push({"type": "adaptive", "kind": "setup_error", "model": model, "error": f"{type(e).__name__}: {e}",
                        "error_kind": "install"})
        finally:
            self._local_setup_task = None
            rt.forget()

    def _setup_gate_model(self, rt, model, step, cancel):
        """2.7: Auto 판정용 작은 모델을 함께 받는다(실패해도 설정은 이어 간다 — 판정 없이도 Auto는 돈다). 판정 모델 이름 또는 ""."""
        if not adaptive_gate.ENABLED:
            return ""   # 2.7.0: Auto 판정을 끈 동안에는 판정 모델을 받지 않는다
        gate = local_setup.gate_for(model)
        if gate == model or gate in [m["id"] for m in rt.models()]:
            return gate
        info = local_setup.find(gate)
        size = info["size"] if info else 0
        free = local_ai.disk_free()
        if free is not None and size and free < size + 2 * local_setup.GB:
            return ""
        try:
            step("model", "running", {"message": f"Auto 판정용 작은 모델({gate}) 받는 중…", "done": 0, "total": size}, force=True)
            rt.provider().pull(gate, lambda done, total, status: step(
                "model", "running", {"message": f"Auto 판정용 작은 모델({gate}) 받는 중…", "done": done, "total": total or size}),
                cancel.is_set)
        except local_ai.LocalAIError as e:
            if e.kind == "cancelled":
                raise
            return ""
        step("model", "done", {"message": f"{model}과 Auto 판정용 {gate}을(를) 받았습니다."})
        return gate

    def adaptive_stats(self, days=30):
        days = max(1, min(90, int(days or 30)))
        return {"ok": True, "summary": adaptive_engine.summary(days, config=self._config),
                "budget": adaptive_engine.budget_state(self._config)}

    def adaptive_breakeven(self, light_prices=None, frontier_prices=None, est_tokens=2000, cache=None):
        """정책 창의 '계산': 저장하지 않은 단가로 손익분기를 바로 계산한다(모델을 부르지 않는다)."""
        pl, pf = adaptive_cost.Prices.from_config(light_prices), adaptive_cost.Prices.from_config(frontier_prices)
        if pl is None or pf is None:
            return {"ok": False, "error": "경량·프런티어 모델의 입력·출력 단가를 모두 넣으세요(0보다 큰 수)."}
        try:
            est = max(50, min(400000, int(est_tokens or 2000)))
        except (TypeError, ValueError):
            est = 2000
        events = [e for e in telemetry.load(30) if e.get("type") == "cloud_inference" and e.get("measured")]
        prof = adaptive_cost.measured_profile(events, est)
        prof.R = adaptive_router.estimate_tokens(adaptive_engine.CONSULT_RULE)
        use_cache = self._adaptive()["prompt_cache"] if cache is None else bool(cache)
        d = adaptive_cost.decide(pl, pf, prof, adaptive_engine.DEFAULT_P_ESCALATE, cache=use_cache)
        return {"ok": True, **d, "measured_samples": len(events),
                "breakeven_consult_cached": adaptive_cost.breakeven_ratio(pf, prof, "consult", True)}

    def adaptive_dev_data(self, days=7):
        """개발자 모드: 라우팅·모델 호출·검증·승격·상담 기록(내용 없이)과 실측 토큰 합계, 손익분기, 설정. 개발자 모드일 때만."""
        if not self._config.get("developer_mode"):
            return {"ok": False, "error": "설정에서 개발자 모드를 켜면 볼 수 있습니다."}
        days = max(1, min(90, int(days or 7)))
        kinds = ("routing_decision", "local_inference", "cloud_inference", "quality_check", "escalation", "consult", "routing_failure")
        events = [e for e in telemetry.load(days) if e.get("type") in kinds]
        tokens = {}
        for e in events:
            if e.get("type") not in ("cloud_inference", "local_inference") or not e.get("ok"):
                continue
            tier = "local" if e["type"] == "local_inference" else (e.get("tier") or "frontier")
            row = tokens.setdefault(tier, {"calls": 0, "measured_calls": 0, "est_input": 0, "input_tokens": 0, "output_tokens": 0,
                                           "cache_read_input_tokens": 0, "cache_creation_input_tokens": 0})
            row["calls"] += 1
            row["est_input"] += int(e.get("est_tokens") or 0)
            if e.get("measured") or e["type"] == "local_inference":
                row["measured_calls"] += 1
                for k in adaptive_engine.USAGE_KEYS:
                    row[k] += int(e.get(k) or 0)
        for row in tokens.values():
            row["cache_hit_ratio"] = round(row["cache_read_input_tokens"] / row["input_tokens"], 3) if row["input_tokens"] else None
        s = self._adaptive()
        return {"ok": True, "days": days, "events": events[-300:], "event_count": len(events), "tokens": tokens,
                "economics": {str(t): self._adaptive_economics(t) for t in (500, 2000, 8000, 32000)},
                "settings": {k: v for k, v in s.items() if k != "local"} | {"local": {k: v for k, v in s["local"].items() if k != "speed"}},
                "stats": adaptive_router.load_stats()}

    # ---- 대화 실행에서 쓰는 도우미 ----

    def _thread_routed(self, model):
        """대화의 모델이 자동·로컬이고 자동 선택이 켜져 있는지."""
        return adaptive_engine.active(self._config) and (model == "auto" or bool(adaptive_engine.local_model_of(model)))

    def _desktop_local(self, thread_model):
        """2.6 컴퓨터 조작을 로컬 모델이 맡는지: (로컬 모델 이름 또는 "", 못 쓰는 이유 또는 "").

        대화 모델이 local:<모델>이거나, Local Only 정책의 '자동'이면 로컬 모델이 화면을 보고 조작한다.
        '자동'(Local Only 아님)은 조작이 파일·외부 작업으로 취급돼 Cloud 프런티어 모델로 가므로 ""를 돌려준다.
        로컬 모델은 이미지를 읽을 수 있어야(vision) 한다."""
        if not self._thread_routed(thread_model):
            return "", ""
        model = adaptive_engine.local_model_of(thread_model)
        if not model and adaptive_engine.local_only(self._config):
            model = adaptive_engine.settings(self._config)["local"].get("default_model") or ""
            if not model:
                return "", "Local Only 정책에서 컴퓨터 조작을 하려면 기본 로컬 모델을 정하세요(설정 → AI 실행 정책 → 로컬 모델 간편 설정)."
        if not model:
            return "", ""
        try:
            caps = self._local_runtime().capabilities(model)
        except Exception as e:
            return "", f"로컬 모델 '{model}'을(를) 확인하지 못했습니다: {e}"
        if not caps.get("vision"):
            return "", (f"로컬 모델 '{model}'은(는) 화면 이미지를 읽지 못해 컴퓨터 조작을 할 수 없습니다. "
                        "Qwen3.5·Gemma 4처럼 이미지를 읽는 모델을 고르세요.")
        return model, ""

    def _routed_model_ok(self, model):
        model = str(model or "")
        if not adaptive_engine.active(self._config):
            return False
        return model == "auto" or (model.startswith("local:") and local_ai.valid_model_name(model[6:]))

    def _make_engine(self, thread, api_key, cancelled, on_event=None, area=""):
        """대화 하나의 실행에 쓸 엔진. 자동·로컬 모델이 아니면 None(예전 경로)."""
        model = (thread or {}).get("model")
        if not self._thread_routed(model):
            return None
        settings = self._thread_api_settings(thread)
        cloud_model = self._adaptive_cloud_model()

        def cloud_ask(prompt, chosen, on_delta, images, cache_prefix=0):
            """(글, 서버가 알려 준 토큰 사용량). cache_prefix는 프롬프트 캐싱을 켰을 때만 엔진이 넘긴다."""
            import agent as agent_module  # 시험에서 agent.ask를 바꿔 끼울 수 있게 부를 때 찾는다

            s = ApiSettings(**{**settings.__dict__, "model": chosen or cloud_model})
            usage = {}
            extra = {"timeout": 600} if area == "po_note" else {}
            if cache_prefix:
                extra["cache_prefix"] = cache_prefix
            text = agent_module.ask(api_key, prompt, settings=s, on_delta=on_delta, cancelled=cancelled, images=images,
                                    usage_out=usage, **extra)
            return text, usage

        return adaptive_engine.AdaptiveEngine(self._config, self._local_runtime(), cloud_ask, cloud_model,
                                              cloud_available=bool(api_key), mode=model, on_event=on_event,
                                              cancelled=cancelled, area_hint=area, light_model=self._adaptive_light_model(),
                                              frontier_session=(thread or {}).get("frontier_session"))

    def _local_fallback_engine(self, cancelled, on_event=None, area=""):
        """2.9.14: Cloud 서버(POSTECH GenAI 등)에 연결하지 못했을 때 대신 답할 로컬 모델 엔진. (엔진, 모델) 또는 (None, 이유).

        간편 설정으로 기본 로컬 모델을 받아 두었고 Ollama가 켜져 있을 때만 쓴다(추가 설정 없이). Cloud로는 다시 보내지 않는다."""
        model = self._adaptive()["local"].get("default_model") or ""
        runtime = self._local_runtime()
        runtime.forget()   # 방금 켠 Ollama도 보이게 상태를 새로 읽는다
        candidate, reason = runtime.candidate(model)
        if candidate is None:
            return None, reason
        if not candidate.memory_ok:
            return None, f"메모리가 모자라 로컬 모델 '{model}'을(를) 돌릴 수 없음"

        def no_cloud(*_a, **_k):
            raise ApiError("Cloud 서버에 연결할 수 없어 로컬 모델로만 답합니다.")

        engine = adaptive_engine.AdaptiveEngine(self._config, runtime, no_cloud, "", cloud_available=False,
                                                mode="local:" + model, on_event=on_event, cancelled=cancelled,
                                                area_hint=area)
        return engine, model

    def _save_frontier_session(self, thread_id, engine):
        """이 대화의 프런티어 상담 기록(질문·답 앞부분, 최근 6개)을 대화에 남긴다. 다음 요청의 상담에 이어서 붙인다."""
        if engine is None or not engine.consults:
            return
        with self._lock:
            thread = storage.load_thread(thread_id)
            if thread is not None:
                thread["frontier_session"] = engine.frontier_session[-6:]
                storage.save_thread(thread, update_timestamp=False)

    def _routed_ask(self, thread_model, api_key, purpose, area="", cancelled=None):
        """PO노트·대화 요약처럼 Agent를 거치지 않는 호출: (ask(prompt, on_delta) 함수, 엔진) 또는 (None, None)."""
        engine = self._make_engine({"model": thread_model}, api_key, cancelled or (lambda: False), area=area)
        if engine is None:
            return None, None

        def ask(prompt, on_delta=None):
            try:
                return engine.ask(prompt, purpose=purpose, on_delta=on_delta)
            except adaptive_engine.AdaptiveError as e:
                raise ApiError(str(e)) from e
        return ask, engine

    @staticmethod
    def _api_needed(config, model):
        """이 모델로 보내려면 Cloud 키가 있어야 하는지(로컬 모델·Local Only 정책은 키 없이도 된다)."""
        if not adaptive_engine.active(config):
            return True
        if adaptive_engine.local_model_of(model):
            return False
        if model == "auto":
            return not adaptive_engine.local_only(config) and not adaptive_engine.settings(config)["local"].get("default_model")
        return True


def describe_model(model):
    """대화·노트에 남길 모델 이름."""
    if model == "auto":
        return "PO 모드"
    local = adaptive_engine.local_model_of(model)
    return f"로컬 {local}" if local else api.model_label(model)
