# SPDX-FileCopyrightText: 2026 Beomjoon Kim
# SPDX-License-Identifier: AGPL-3.0-only
"""2.9.1 회원(선택)과 회원 베타 '추론 강도·빠른 모드'."""
import os
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))  # support.py

import account
import api
import secret_store
import storage
from support import isolated_app_dir

SESSION = {"email": "u@example.com", "token": "pct_abc", "expires": 0, "features": ["reasoning"]}


class AccountTests(unittest.TestCase):
    def setUp(self):
        self._dir = isolated_app_dir()
        self._dir.__enter__()
        self.config = storage.load_config()

    def tearDown(self):
        self._dir.__exit__(None, None, None)

    def login(self):
        with patch.object(account, "_request", return_value=(200, dict(SESSION))) as req:
            st = account.login(self.config, "u@example.com", "pass-word-123")
        return st, req

    def test_login_keeps_token_out_of_config_and_never_stores_password(self):
        st, req = self.login()
        self.assertTrue(st["signed_in"])
        self.assertEqual(secret_store.get(account.TOKEN_KEY), "pct_abc")
        raw = storage.CONFIG_PATH.read_text(encoding="utf-8")
        self.assertNotIn("pct_abc", raw)
        self.assertNotIn("pass-word-123", raw)
        self.assertEqual(req.call_args_list[0][0][:2], ("POST", "login"))

    def test_https_only(self):
        self.assertTrue(account.BASE_URL.startswith("https://"))

    def test_reasoning_is_member_only(self):
        self.config["beta"] = {"effort": "max", "fast": True}
        self.assertEqual(account.reasoning_settings(self.config), ("", False))   # 로그인 전: 무시
        s = api.ApiSettings.from_config({**self.config, "api_mode": "anthropic"})
        self.assertEqual((s.effort, s.fast), ("", False))
        with self.assertRaises(account.AccountError):
            account.set_reasoning(self.config, "high")
        self.login()
        account.set_reasoning(self.config, "high", True)
        s = api.ApiSettings.from_config({**self.config, "api_mode": "anthropic", "anthropic_model": "claude-opus-5-5"})
        self.assertEqual((s.effort, s.fast), ("high", True))
        with self.assertRaises(account.AccountError):
            account.set_reasoning(self.config, "ultra")

    def test_logout_and_expired_token_forget(self):
        self.login()
        with patch.object(account, "_request", side_effect=account.AccountError("서버 꺼짐")):
            st = account.logout(self.config)          # 서버에 못 닿아도 이 기기에서는 지운다
        self.assertFalse(st["signed_in"])
        self.assertFalse(secret_store.get(account.TOKEN_KEY))
        self.login()
        with patch.object(account, "_request", side_effect=account.AccountError("로그인이 만료되었습니다.")):
            st = account.refresh(self.config, force=True)
        self.assertFalse(st["signed_in"])
        self.login()
        with patch.object(account, "_request", side_effect=account.AccountError("회원 서버에 연결하지 못했습니다")):
            st = account.refresh(self.config, force=True)   # 오프라인: 마지막 결과 유지
        self.assertTrue(st["signed_in"])


class ReasoningMappingTests(unittest.TestCase):
    def test_anthropic_effort_and_fast(self):
        s = api.ApiSettings(mode="anthropic", model="claude-opus-5-5", effort="max", fast=True)
        params, _ = api._anthropic_params(s, "hi", None, True)
        self.assertEqual(params["output_config"], {"effort": "max"})
        self.assertEqual(params["speed"], "fast")
        s = api.ApiSettings(mode="anthropic", model="claude-sonnet-5-5", effort="low", fast=True)
        params, _ = api._anthropic_params(s, "hi", None, True)
        self.assertEqual(params["output_config"], {"effort": "low"})
        self.assertNotIn("speed", params)               # Sonnet은 빠른 모드가 없다
        params, _ = api._anthropic_params(api.ApiSettings(mode="anthropic", model="claude-sonnet-5-5"), "hi", None, True)
        self.assertEqual(params["output_config"], {"effort": api.ANTHROPIC_EFFORT})

    def test_fast_falls_back_on_429(self):
        s = api.ApiSettings(mode="anthropic", model="claude-opus-5-5", fast=True)
        seen = []

        def fake(api_key, params, betas, timeout, on_delta, cancelled):
            seen.append("speed" in params)
            if "speed" in params:
                raise api.ApiError("Anthropic API 요청 한도를 넘었습니다. 잠시 뒤 다시 시도하세요 (HTTP 429).")
            return "ok", None
        with patch.object(api, "_anthropic_sdk", return_value=None), patch.object(api, "_ask_anthropic_http", fake):
            self.assertEqual(api._ask_anthropic("k", "hi", 10, s, None, None)[0], "ok")
        self.assertEqual(seen, [True, False])

    def test_openai_effort(self):
        self.assertEqual(api._responses_payload("gpt-5.5", "hi", None, False, "max")["reasoning"], {"effort": "high"})
        self.assertEqual(api._responses_payload("gpt-5.5", "hi", None, False)["reasoning"], {"effort": api.REASONING_EFFORT})
        self.assertNotIn("reasoning", api._responses_payload("gpt-4o", "hi", None, False, "high"))


if __name__ == "__main__":
    unittest.main()
