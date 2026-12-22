# SPDX-FileCopyrightText: 2026 Beomjoon Kim
# SPDX-License-Identifier: AGPL-3.0-only
"""2.7 아티팩트 화면 시험: 답 속 ```html artifact 블록이 카드가 되고, 누르면 옆 패널의 격리된 틀(sandbox, 다른 출처, CSP)에서
돌며, 같은 제목은 버전으로 묶인다. 틀 안의 스크립트는 앱(pywebview)·부모 창·네트워크에 닿지 못한다."""
import importlib.util
import os
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

HAVE_PLAYWRIGHT = importlib.util.find_spec("playwright") is not None
CHROMIUM = os.environ.get("PLAYWRIGHT_CHROMIUM") or ("/opt/pw-browsers/chromium" if os.path.exists("/opt/pw-browsers/chromium") else None)

V1 = '''계산기를 만들었습니다.

```html artifact title="덧셈 계산기"
<!DOCTYPE html>
<html><head><title>계산기</title></head>
<body><h1 id="h">계산기 v1</h1>
<script>
const r = {};
r.pywebview = typeof window.pywebview;
try { r.parent = typeof parent.document; } catch (e) { r.parent = "blocked"; }
try { r.cookie = document.cookie; r.cookieOk = "yes"; } catch (e) { r.cookieOk = "blocked"; }
r.fetch = "pending";
fetch("https://example.com/x").then(() => { r.fetch = "allowed"; done(); }).catch(() => { r.fetch = "blocked"; done(); });
function done() { document.body.setAttribute("data-result", JSON.stringify(r)); }
</script></body></html>
```'''
V2 = '''글자를 키웠습니다.

```html artifact title="덧셈 계산기"
<!DOCTYPE html><html><head><title>계산기</title></head><body><h1 id="h" style="font-size:40px">계산기 v2</h1></body></html>
```

그리고 그림도:

```svg
<svg xmlns="http://www.w3.org/2000/svg" width="100" height="100"><circle cx="50" cy="50" r="40" fill="tomato"/></svg>
```

짧은 예시는 아티팩트가 아닙니다:

```html
<b>굵게</b>
```'''


@unittest.skipUnless(HAVE_PLAYWRIGHT, "Playwright가 없어 화면 점검을 건너뜁니다")
class ArtifactUiTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        import ui_harness
        from support import isolated_app_dir, preserved_hooks

        cls.saved_env = {k: os.environ.get(k) for k in ("APPDATA", "POSTECH_CHAT_SECRETS")}
        cls.hooks = preserved_hooks()
        cls.hooks.__enter__()
        cls.isolation = isolated_app_dir()
        cls.data_dir = cls.isolation.__enter__()
        cls.bridge, cls.events = ui_harness.make_bridge(cls.data_dir)
        cls.bridge.save_settings({"api_key": "test-key"})
        cls.server = ui_harness.serve(cls.bridge, cls.events)
        cls.url = f"http://127.0.0.1:{cls.server.server_address[1]}/"
        # 2.9.7: 시험용 가짜 pywebview(/events 폴링)는 최상위 문서에만 넣는다. 아티팩트 틀(sandbox·CSP connect-src 'none')에서도
        # 돌면 폴링이 CSP에 막혀 "Failed to fetch"가 나고, 느린 환경에서 시험이 들쭉날쭉 실패했다
        cls.init_script = "if (window === window.top) {" + ui_harness.INIT_SCRIPT + "}"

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

    def test_save_without_window_goes_to_downloads(self):
        with patch.dict(os.environ, {"HOME": str(self.data_dir), "USERPROFILE": str(self.data_dir)}), \
                patch.object(self.bridge, "_window", None):
            r1 = self.bridge.artifact_save('../나쁜:이름?', "<b>x</b>")
            r2 = self.bridge.artifact_save('../나쁜:이름?', "<b>y</b>")
        self.assertTrue(r1["ok"], r1)
        p1, p2 = Path(r1["path"]), Path(r2["path"])
        self.assertEqual(p1.parent.name, "Downloads")
        self.assertEqual(p1.suffix, ".html")
        self.assertNotIn("..", p1.name)
        self.assertNotEqual(p1, p2)   # 덮어쓰지 않는다
        self.assertEqual(p2.read_text(encoding="utf-8"), "<b>y</b>")
        self.assertFalse(self.bridge.artifact_save("big.html", "x" * (6 * 1024 * 1024))["ok"])

    def test_card_panel_sandbox_versions(self):
        from playwright.sync_api import sync_playwright

        thread = self.bridge.new_thread()
        tid = thread["id"]
        self.bridge._add(tid, "user", "계산기 만들어 줘")
        self.bridge._add(tid, "assistant", V1)
        self.bridge._add(tid, "user", "글자 키워 줘")
        self.bridge._add(tid, "assistant", V2)
        # _add가 보낸 'message' 이벤트가 페이지를 연 뒤 늦게 도착하면 같은 메시지가 한 번 더 붙는다(느린 CI): 미리 비운다
        import time
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline and len([e for e in self.events if e.get("type") == "message"]) < 4:
            time.sleep(0.05)
        self.events.clear()
        with sync_playwright() as p:
            browser = p.chromium.launch(**({"executable_path": CHROMIUM} if CHROMIUM else {}))
            page = browser.new_page(viewport={"width": 1400, "height": 900})
            errors = []
            page.on("pageerror", lambda e: errors.append(str(e)))
            page.add_init_script(self.init_script)
            page.goto(self.url)
            page.wait_for_function("typeof openArtifact === 'function' && S.config && S.currentId")   # 앱이 시작하며 여는 대화가 끝난 뒤에
            try:
                page.evaluate(f"openThread('{tid}')")
                page.wait_for_timeout(300)
                page.wait_for_selector(".artifact-card")
                cards = page.locator(".artifact-card")
                self.assertEqual(cards.count(), 3)   # v1, v2, svg (짧은 html 예시는 카드가 아님)
                self.assertIn("버전 1/2", cards.nth(0).inner_text())
                self.assertIn("버전 2/2", cards.nth(1).inner_text())
                self.assertIn("그림", cards.nth(2).inner_text())
                pres = page.locator(".msg.assistant pre")
                self.assertEqual(pres.count(), 1, [pres.nth(i).evaluate("e => e.outerHTML.slice(0, 200)") for i in range(pres.count())])   # 짧은 예시는 코드 블록 그대로
                self.assertTrue(page.is_hidden("#artifact-panel"))
                # v1 열기: 격리된 틀
                cards.nth(0).click()
                page.wait_for_selector("#artifact-panel iframe")
                frame_el = page.locator("#artifact-panel iframe")
                self.assertEqual(frame_el.get_attribute("sandbox"), "allow-scripts")
                srcdoc = frame_el.get_attribute("srcdoc")
                self.assertIn("Content-Security-Policy", srcdoc)
                self.assertIn("connect-src 'none'", srcdoc)
                self.assertLess(srcdoc.index("Content-Security-Policy"), srcdoc.index("계산기 v1"))
                frame = page.frame_locator("#artifact-panel iframe")
                frame.locator("body[data-result]").wait_for(timeout=10000)
                import json
                result = json.loads(frame.locator("body").get_attribute("data-result"))
                self.assertEqual(result["pywebview"], "undefined")
                self.assertEqual(result["parent"], "blocked")
                self.assertEqual(result["cookieOk"], "blocked")   # 다른 출처(불투명): 저장소 없음
                self.assertEqual(result["fetch"], "blocked")
                self.assertEqual(page.input_value("#artifact-version"), "1")
                # 버전 2로
                page.select_option("#artifact-version", "2")
                self.assertIn("v2", page.frame_locator("#artifact-panel iframe").locator("#h").inner_text())
                # 코드 보기
                page.click("#artifact-tab-code")
                self.assertIn('font-size:40px', page.inner_text(".artifact-code"))
                page.click("#artifact-tab-preview")
                # SVG
                cards.nth(2).click()
                page.frame_locator("#artifact-panel iframe").locator("circle").wait_for()
                self.assertEqual(page.inner_text("#artifact-title"), "그림")
                page.click("#artifact-close")
                self.assertTrue(page.is_hidden("#artifact-panel"))
                # 새 답에 아티팩트가 오면 바로 열린다
                page.evaluate("""artifactAutoOpen({role: 'assistant', content: S.thread.messages[3].content})""")
                self.assertTrue(page.is_visible("#artifact-panel"))
                self.assertEqual(errors, [])
            finally:
                browser.close()


if __name__ == "__main__":
    unittest.main()
