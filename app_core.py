# SPDX-FileCopyrightText: 2026 Beomjoon Kim
# SPDX-License-Identifier: AGPL-3.0-only
"""앱(main.Bridge)과 CLI(cli.py)가 함께 쓰는, 화면(webview) 없는 핵심 도우미(2.4).

- ConfigMixin: 설정(self._config)에서 API 방식·키·모델 목록·대화별 모델 설정을 꺼낸다. 예전에는 main.Bridge에 있었다.
- auto_allowed: 승인 종류(edit·run·write…)를 설정·세션 허용으로 묻지 않고 통과시킬지 정한다(채팅 에이전트의 승인 규칙).
- tools_blocked·web_enabled: Local Only 정책의 외부 도구 막기와 인터넷 도구 켜짐 여부.

이 모듈은 webview·화면 이벤트를 불러오지 않는다(CLI가 창 없이 쓴다).
"""
import os

import adaptive_engine
import api
import connectors
from api import RESPONSES_MODELS, ApiSettings


class ConfigMixin:
    """self._config(dict)만 있으면 쓸 수 있는 설정 도우미."""

    def _mode(self):
        mode = self._config.get("api_mode", api.DEFAULT_MODE)
        return mode if mode in api.MODES else api.DEFAULT_MODE

    def _api_key(self):
        """지금 API 방식이 쓰는 키. 일반 AI 모델(Claude)이면 Claude(Anthropic) 키, 일반 AI 모델(GPT)이면 OpenAI 키,
        아니면(기본) POSTECH GenAI 키. 대화·에이전트·PO노트 노트 만들기·요약·평가 같은 모델 호출은 모두 이 키를 쓴다."""
        mode = self._mode()
        if mode == api.ANTHROPIC_MODE:
            return self._anthropic_key()
        if mode == api.OPENAI_MODE:
            return self._openai_key()
        if mode == api.CHATGPT_MODE:   # 2.9.7: 키 대신 ChatGPT 로그인(토큰은 chatgpt_auth가 갖는다)
            return self._chatgpt_key()
        return self._postech_key()

    def _chatgpt_key(self):
        try:
            import chatgpt_auth
            return api.CHATGPT_KEY if chatgpt_auth.status().get("signed_in") else ""
        except Exception:
            return ""

    def _postech_key(self):
        """POSTECH GenAI 키. 크레딧 확인과 PO노트의 서버 음성 인식은 API 방식과 관계없이 이 키를 쓴다."""
        return self._config.get("api_key") or os.environ.get("POSTECH_GENAI_API_KEY", "")

    def _anthropic_key(self):
        return self._config.get("anthropic_api_key") or os.environ.get("ANTHROPIC_API_KEY", "")

    def _openai_key(self):
        return self._config.get("openai_api_key") or os.environ.get("OPENAI_API_KEY", "")

    def _missing_key_error(self):
        if self._mode() == api.ANTHROPIC_MODE:
            return "Claude API 키가 없습니다. 설정 → API 방식 '일반 AI 모델 (Claude)'에서 키를 입력하세요."
        if self._mode() == api.OPENAI_MODE:
            return "OpenAI API 키가 없습니다. 설정 → API 방식 '일반 AI 모델 (GPT)'에서 키를 입력하세요."
        if self._mode() == api.CHATGPT_MODE:
            return "ChatGPT에 로그인하지 않았습니다. 설정 → API 방식 '일반 AI 모델 (GPT) — 내 ChatGPT 요금제'에서 'ChatGPT로 계속하기'를 누르세요."
        return "API 키가 없습니다. 설정에서 입력하세요."

    def _models(self, mode):
        """mode에서 고를 수 있는 (모델 ID, 이름). OpenAI 호환 API는 서버에서 받아 둔 목록을 먼저 쓴다."""
        if mode == "responses":
            return RESPONSES_MODELS
        if mode == api.ANTHROPIC_MODE:
            server = [m for m in self._config.get("anthropic_server_models") or [] if isinstance(m, str) and m]
            return [(m, api.model_label(m)) for m in server] if server else api.builtin_models(mode)
        if mode == api.OPENAI_MODE:
            server = [m for m in self._config.get("openai_server_models") or [] if isinstance(m, str) and m]
            return [(m, api.model_label(m)) for m in server] if server else api.builtin_models(mode)
        if mode == api.CHATGPT_MODE:   # 로그인한 계정의 /v1/models(slug, 이름)
            rows = [(m[0], m[1]) for m in self._config.get("chatgpt_server_models") or []
                    if isinstance(m, (list, tuple)) and len(m) == 2 and isinstance(m[0], str) and m[0]]
            return rows or api.builtin_models(mode)
        server = [m for m in self._config.get("server_models") or [] if isinstance(m, str) and m]
        return [(m, api.model_label(m)) for m in server] if server else api.builtin_models(mode)

    def _model_ids(self, mode):
        return {model_id for model_id, _ in self._models(mode)}

    def _default_model(self):
        mode = self._mode()
        allowed = self._models(mode)
        configured = api.normalize_model(self._config.get(api.model_config_key(mode)) or api.default_model(mode))
        return configured if configured in {model_id for model_id, _ in allowed} else allowed[0][0]

    def _thread_api_settings(self, thread):
        settings = ApiSettings.from_config(self._config)
        model = thread.get("model")
        allowed = self._models(settings.mode)
        if model in {model_id for model_id, _ in allowed}:
            settings.model = model
        elif settings.model not in {model_id for model_id, _ in allowed}:
            settings.model = allowed[0][0]
        return settings


def auto_allowed(config, kind, session_allow=()):
    """묻지 않고 허용할지. edit(파일 수정)·run(명령·외부 도구)·write(커넥터 쓰기)는 설정(permission)이나
    '이번 세션 동안 허용'으로 통과할 수 있고, send·destructive·exec·site(connectors.ALWAYS_ASK)는 늘 묻는다."""
    if kind in connectors.ALWAYS_ASK:
        return False
    permission = config.get("permission", "ask")
    return permission == "auto_all" or (permission == "auto_edit" and kind == "edit") or kind in session_allow


def tools_blocked(config):
    """Local Only 정책에서 외부 도구(MCP·인터넷)를 막도록 설정했는지."""
    return adaptive_engine.local_only(config) and adaptive_engine.settings(config)["local_only_tools"] == "block"


def web_enabled(config):
    """에이전트의 인터넷 도구(웹 검색·읽기·논문 찾기)를 켤지."""
    return connectors.feature_enabled(config, "web") and not tools_blocked(config)
