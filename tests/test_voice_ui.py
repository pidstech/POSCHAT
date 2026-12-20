# SPDX-FileCopyrightText: 2026 Beomjoon Kim
# SPDX-License-Identifier: AGPL-3.0-only
"""2.6 음성 입출력 화면 시험: 마이크 버튼이 음성 이벤트로 입력창을 채우고(바로 보내기 옵션), 읽어 주기는
이 PC 안의 한국어 음성이 있을 때만 보인다. 마이크·음성 합성은 가짜로 바꾼다."""
import importlib.util
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

HAVE_PLAYWRIGHT = importlib.util.find_spec("playwright") is not None
CHROMIUM = os.environ.get("PLAYWRIGHT_CHROMIUM") or ("/opt/pw-browsers/chromium" if os.path.exists("/opt/pw-browsers/chromium") else None)

FAKE_TTS = """
window.__spoken = [];
const fakeVoices = [{ name: '온라인', lang: 'ko-KR', localService: false }, { name: '로컬', lang: 'ko-KR', localService: true }];
Object.defineProperty(window, 'speechSynthesis', { value: {
  speaking: false, getVoices: () => fakeVoices, cancel: () => {}, addEventListener: () => {},
  speak: (u) => window.__spoken.push({ text: u.text, voice: u.voice && u.voice.name }) } });
window.SpeechSynthesisUtterance = function (t) { this.text = t; };
"""


@unittest.skipUnless(HAVE_PLAYWRIGHT, "Playwright가 없어 화면 점검을 건너뜁니다")
class VoiceUiTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        import ui_harness
        from support import isolated_app_dir, preserved_hooks

        cls.saved_env = {k: os.environ.get(k) for k in ("APPDATA", "POSTECH_CHAT_SECRETS")}
        cls.hooks = preserved_hooks()
        cls.hooks.__enter__()
        cls.isolation = isolated_app_dir()
        data_dir = cls.isolation.__enter__()
        cls.bridge, cls.events = ui_harness.make_bridge(data_dir)
        cls.bridge.save_settings({"api_key": "test-key"})
        cls.server = ui_harness.serve(cls.bridge, cls.events)
        cls.url = f"http://127.0.0.1:{cls.server.server_address[1]}/"
        cls.init_script = ui_harness.INIT_SCRIPT

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()
        cls.bridge._events.stop()
        cls.bridge._mcp.shutdown()
        for k, v in cls.saved_env.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
        cls.isolation.__exit__(None, None, None)
        cls.hooks.__exit__(None, None, None)

    def test_mic_fills_input_and_read_aloud(self):
        from playwright.sync_api import sync_playwright

        with sync_playwright() as p:
            browser = p.chromium.launch(**({"executable_path": CHROMIUM} if CHROMIUM else {}))
            page = browser.new_page(viewport={"width": 1300, "height": 800})
            errors = []
            page.on("pageerror", lambda e: errors.append(str(e)))
            page.add_init_script(self.init_script)
            page.add_init_script(FAKE_TTS)
            page.goto(self.url)
            page.wait_for_function("typeof voiceInit === 'function' && S.config")
            try:
                self.assertTrue(page.is_visible("#btn-speak"))      # 이 PC 안의 한국어 음성이 있다
                page.evaluate("voiceInit({available: true, options: {read: false, autosend: false}})")
                self.assertTrue(page.is_visible("#btn-mic"))
                page.evaluate("""(() => { const real = window.pywebview.api;
                  window.pywebview.api = new Proxy({}, { get: (_, name) =>
                    name === 'voice_start' ? async () => ({ok: true, model: '로컬'})
                    : name === 'send' ? async (...a) => { window.__sent = a; return {ok: false, error: '시험'}; }
                    : real[name] }); })()""")
                page.fill("#input", "참고:")
                page.click("#btn-mic")
                page.wait_for_function("document.querySelector('#btn-mic').classList.contains('listening')")
                page.evaluate("voiceEvent({type:'voice', kind:'text', text:'오늘 날씨'})")
                self.assertEqual(page.input_value("#input"), "참고: 오늘 날씨")
                page.evaluate("voiceEvent({type:'voice', kind:'final', text:'오늘 날씨 알려 줘'})")
                self.assertEqual(page.input_value("#input"), "참고: 오늘 날씨 알려 줘")
                self.assertFalse(page.evaluate("document.querySelector('#btn-mic').classList.contains('listening')"))
                self.assertFalse(page.evaluate("!!window.__sent"))   # 바로 보내기 꺼짐
                # 바로 보내기
                page.evaluate("VOICE.options.autosend = true")
                page.fill("#input", "")
                page.click("#btn-mic")
                page.evaluate("voiceEvent({type:'voice', kind:'final', text:'메모장 열어 줘'})")
                page.wait_for_function("window.__sent")
                self.assertEqual(page.evaluate("window.__sent[1]"), "메모장 열어 줘")
                # 읽어 주기: 로컬 음성만, 마크다운·코드는 빼고
                page.evaluate("VOICE.options.read = true; voiceAutoRead('## 제목\\n**굵게** 설명 https://x.y\\n```py\\nprint(1)\\n```')")
                spoken = page.evaluate("window.__spoken")
                self.assertTrue(spoken)
                self.assertEqual({s["voice"] for s in spoken}, {"로컬"})
                text = " ".join(s["text"] for s in spoken)
                self.assertIn("굵게 설명", text)
                self.assertNotIn("print", text)
                self.assertNotIn("https", text)
                self.assertNotIn("#", text)
                self.assertEqual(errors, [])
            finally:
                browser.close()


if __name__ == "__main__":
    unittest.main()
