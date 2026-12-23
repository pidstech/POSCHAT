# SPDX-FileCopyrightText: 2026 Beomjoon Kim
# SPDX-License-Identifier: AGPL-3.0-only
"""2.9.12 사용자 결정: POSTECH 목록 전체에서 GPT-4·5를 뺀다(2.9.11에서는 OpenAI 호환 목록만 정리했다).
'Responses(a1)' 방식(GPT-5.x·4.1만 받음)은 설정에서 빼고 예전 설정은 OpenAI 호환으로 옮긴다. ChatGPT 요금제 목록은 GPT-6 계열만.
본인 OpenAI 키 방식은 그대로."""
import os
import sys
import unittest
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import api  # noqa: E402
import storage  # noqa: E402
from support import isolated_app_dir  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent


class ModelListTests(unittest.TestCase):
    def setUp(self):
        import ui_harness
        self.iso = isolated_app_dir()
        self.data = self.iso.__enter__()
        self.addCleanup(self.iso.__exit__, None, None, None)
        self.ui_harness = ui_harness

    def bridge(self, config=None):
        if config is not None:
            storage.save_config(config)
        b, _ = self.ui_harness.make_bridge(self.data)
        self.addCleanup(b._mcp.shutdown)
        self.addCleanup(b._events.stop)
        return b

    def test_postech_list_has_no_gpt4_or_gpt5(self):
        ids = [m for m, _ in api.MODELS]
        self.assertFalse([m for m in ids if m.startswith(("gpt-4", "gpt-5"))])

    def test_responses_mode_migrated_and_rejected(self):
        b = self.bridge({"api_mode": "responses", "migrated_1_9": True, "migrated_1_10": True, "migrated_2_1": True})
        self.assertEqual(b._mode(), api.DEFAULT_MODE)
        ids = [m for m, _ in b._models(b._mode())]
        self.assertFalse([m for m in ids if m.startswith(("gpt-4", "gpt-5"))], ids)
        r = b.save_settings({"api_mode": "responses", "responses_url": "https://x.test/agent/api/a1/openai/responses"})
        self.assertFalse(r["ok"])
        self.assertNotIn('value: "responses"', (ROOT / "web" / "app.js").read_text(encoding="utf-8"))

    def test_chatgpt_plan_list_only_gpt6(self):
        b = self.bridge()
        b._config["chatgpt_server_models"] = [["gpt-5.5", "GPT-5.5"], ["gpt-4.1", "GPT-4.1"], ["gpt-6.1", "GPT-6.1"], ["o4-mini", "o4"]]
        self.assertEqual([m for m, _ in b._models(api.CHATGPT_MODE)], ["gpt-6.1"])
        b._config["chatgpt_server_models"] = [["gpt-5.5", "GPT-5.5"]]
        self.assertEqual([m for m, _ in b._models(api.CHATGPT_MODE)], [m for m, _ in api.CHATGPT_MODELS])

    def test_own_openai_key_list_unchanged(self):
        self.assertIn("gpt-5.1", [m for m, _ in api.builtin_models(api.OPENAI_MODE)])


if __name__ == "__main__":
    unittest.main()
