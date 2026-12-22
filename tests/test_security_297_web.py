# SPDX-FileCopyrightText: 2026 Beomjoon Kim
# SPDX-License-Identifier: AGPL-3.0-only
"""2.9.7 보안 시험: 에이전트 웹 읽기의 SSRF 막기(IP 판단·DNS 리바인딩·리디렉션), 문서 압축 폭탄, 아티팩트 CSP 위치·
다른 참가자 아티팩트 자동 열기 금지, 창 밖으로 떨어뜨린 파일이 최상위 이동을 하지 않는지."""
import http.server
import importlib.util
import io
import os
import socket
import sys
import tempfile
import threading
import unittest
import zipfile
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import browser_agent as ba  # noqa: E402
import documents  # noqa: E402
import web_research  # noqa: E402

HAVE_PLAYWRIGHT = importlib.util.find_spec("playwright") is not None
CHROMIUM = os.environ.get("PLAYWRIGHT_CHROMIUM") or ("/opt/pw-browsers/chromium" if os.path.exists("/opt/pw-browsers/chromium") else None)


class BlockedIpTests(unittest.TestCase):
    def test_blocked(self):
        for ip in ("127.0.0.1", "10.0.0.1", "172.16.0.1", "192.168.1.1", "169.254.169.254", "0.1.2.3", "0.0.0.0",
                   "100.64.0.1", "100.100.100.200", "168.63.129.16", "192.0.0.8", "198.18.0.1", "224.0.0.1",
                   "239.255.255.250", "255.255.255.255", "240.0.0.1",
                   "::1", "::", "fc00::1", "fd00:ec2::254", "fe80::1", "fe80::1%eth0", "ff02::1",
                   "::ffff:127.0.0.1", "::ffff:169.254.169.254", "64:ff9b::7f00:1", "64:ff9b::a9fe:a9fe",
                   "2002:7f00:1::1", "2002:a00:1::", "2001:0:4136:e378:8000:63bf:80ff:fffe", "not-an-ip", ""):
            with self.subTest(ip=ip):
                self.assertTrue(ba.blocked_ip(ip))

    def test_public_allowed(self):
        for ip in ("8.8.8.8", "1.1.1.1", "93.184.216.34", "2606:4700:4700::1111", "::ffff:8.8.8.8", "64:ff9b::808:808"):
            with self.subTest(ip=ip):
                self.assertFalse(ba.blocked_ip(ip))

    def test_local_host_uses_same_rule(self):
        for host in ("100.64.1.1", "168.63.129.16", "[fd00::1]", "[64:ff9b::a00:1]", "198.18.5.5"):
            self.assertTrue(ba.local_host(host), host)
        self.assertFalse(ba.local_host("example.com"))
        self.assertFalse(ba.local_host("8.8.8.8"))

    def test_resolves_local_with_mocked_dns(self):
        def fake(addrs):
            return lambda host, port, *a, **k: [(socket.AF_INET, socket.SOCK_STREAM, 6, "", (a, 0)) for a in addrs]

        with patch.object(socket, "getaddrinfo", fake(["93.184.216.34"])):
            self.assertFalse(web_research._resolves_local("public.example"))
        with patch.object(socket, "getaddrinfo", fake(["93.184.216.34", "100.64.0.5"])):
            self.assertTrue(web_research._resolves_local("mixed.example"))
            with self.assertRaises(web_research.WebError):
                web_research.check_url("https://mixed.example/")
        with patch.object(socket, "getaddrinfo", fake(["168.63.129.16"])):
            self.assertTrue(web_research._resolves_local("azure.example"))

    def test_browser_agent_site_check_uses_dns(self):
        asked = []
        agent = ba.BrowserAgent.__new__(ba.BrowserAgent)
        agent.approved, agent.sites = set(), set()
        agent.confirm = lambda kind, title, detail: asked.append(title) or False
        with patch.object(web_research, "_resolves_local", return_value=True):
            self.assertFalse(agent._check_site("https://intranet.example/", "열기"))
        self.assertIn("로컬", asked[0])


class _Server:
    def __init__(self, handler):
        self.hits = []
        hits = self.hits

        class H(http.server.BaseHTTPRequestHandler):
            def do_GET(self):  # noqa: N802
                hits.append(self.path)
                handler(self)

            def log_message(self, *a):
                pass

        self.srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), H)
        self.port = self.srv.server_address[1]
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()

    def close(self):
        self.srv.shutdown()
        self.srv.server_close()


def _ok(h):
    body = b"<html><body><p>secret</p></body></html>"
    h.send_response(200)
    h.send_header("Content-Type", "text/html")
    h.send_header("Content-Length", str(len(body)))
    h.end_headers()
    h.wfile.write(body)


class RebindingTests(unittest.TestCase):
    def setUp(self):
        web_research._GUARDED = None

    def test_peer_checked_before_request_is_sent(self):
        """DNS 확인을 통과한 뒤(리바인딩) 실제 연결이 내부 IP로 가면, 요청을 보내기 전에 끊는다."""
        srv = _Server(_ok)
        try:
            with patch.object(web_research, "check_url", side_effect=lambda u: u):   # 이름 확인은 '공개'로 통과했다고 친다
                for scheme in ("http", "https"):
                    with self.subTest(scheme=scheme), self.assertRaises(web_research.WebError) as cm:
                        web_research.fetch(f"{scheme}://127.0.0.1:{srv.port}/admin")
                    self.assertIn("로컬·사설", str(cm.exception))
            self.assertEqual(srv.hits, [])
        finally:
            srv.close()

    def test_each_redirect_hop_is_checked(self):
        second = _Server(_ok)

        def redirect(h):
            h.send_response(302)
            h.send_header("Location", f"http://127.0.0.1:{second.port}/meta")
            h.send_header("Content-Length", "0")
            h.end_headers()

        first = _Server(redirect)
        calls = []

        def allow_first(ip):   # 첫 연결만 '공개'로 보고, 리디렉션한 곳은 내부로 본다
            calls.append(ip)
            return len(calls) > 1

        try:
            with patch.object(web_research, "check_url", side_effect=lambda u: u), patch.object(ba, "blocked_ip", allow_first):
                with self.assertRaises(web_research.WebError):
                    web_research.fetch(f"http://127.0.0.1:{first.port}/start")
            self.assertEqual(first.hits, ["/start"])
            self.assertEqual(second.hits, [])
            self.assertEqual(len(calls), 2)
        finally:
            first.close()
            second.close()

    def test_check_peer_with_fake_socket(self):
        class Sock:
            def __init__(self, ip):
                self.ip, self.closed = ip, False

            def getpeername(self):
                return (self.ip, 443, 0, 0) if ":" in self.ip else (self.ip, 443)

            def close(self):
                self.closed = True

        good = Sock("93.184.216.34")
        self.assertIs(web_research._check_peer(good), good)
        for ip in ("10.0.0.1", "::ffff:127.0.0.1", "fe80::1%eth0", "100.64.0.1"):
            bad = Sock(ip)
            with self.assertRaises(web_research.BlockedAddress):
                web_research._check_peer(bad)
            self.assertTrue(bad.closed)

    def test_unguarded_calls_still_use_net_http(self):
        with patch.object(web_research, "_net_http", return_value="r") as net_http:
            self.assertEqual(web_research.http("GET", "https://api.openalex.org/x", timeout=5), "r")
        net_http.assert_called_once()


def _zip(path, entries):
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as z:
        for name, data in entries.items():
            z.writestr(name, data)


DOCX_XML = ('<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"><w:body>'
            '<w:p><w:r><w:t>안녕하세요</w:t></w:r></w:p></w:body></w:document>')


class ZipBombTests(unittest.TestCase):
    def test_normal_docx_reads(self):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "a.docx"
            _zip(p, {"word/document.xml": DOCX_XML})
            self.assertIn("안녕하세요", documents.extract_text(p))

    def test_entry_over_cap_refused_before_reading(self):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "bomb.docx"
            _zip(p, {"word/document.xml": DOCX_XML, "word/media/big.bin": b"\0" * (3 * 1024 * 1024)})
            with patch.object(documents, "MAX_ZIP_ENTRY_BYTES", 1024 * 1024), \
                    patch.object(zipfile.ZipFile, "read", side_effect=AssertionError("읽으면 안 됨")):
                with self.assertRaises(documents.DocumentError) as cm:
                    documents.extract_text(p)
            self.assertIn("압축 폭탄", str(cm.exception))

    def test_total_cap_and_entry_count(self):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "many.xlsx"
            _zip(p, {f"xl/x{i}.xml": b"a" * 4096 for i in range(20)})
            with patch.object(documents, "MAX_ZIP_TOTAL_BYTES", 40 * 1024):
                with self.assertRaises(documents.DocumentError):
                    documents.extract_text(p)   # openpyxl에 넘기기 전에 막는다
            with patch.object(documents, "MAX_ZIP_ENTRIES", 10):
                with self.assertRaises(documents.DocumentError):
                    documents.check_zip(p)

    def test_ratio_guard(self):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "r.pptx"
            _zip(p, {"ppt/slides/slide1.xml": b"\0" * (12 * 1024 * 1024)})   # 12MB → 수십 KB(비율 수백 배 이상)
            with self.assertRaises(documents.DocumentError) as cm:
                documents.check_zip(p)
            self.assertIn("압축률", str(cm.exception))

    def test_real_sized_bomb_refused(self):
        """실제 상한(항목 50MB) 넘는 항목: 목록만 보고 거절한다."""
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
            with z.open("word/document.xml", "w", force_zip64=True) as f:
                chunk = b"\0" * (1024 * 1024)
                for _ in range(51):
                    f.write(chunk)
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "bomb.docx"
            p.write_bytes(buf.getvalue())
            with self.assertRaises(documents.DocumentError):
                documents.extract_text(p)


@unittest.skipUnless(HAVE_PLAYWRIGHT, "Playwright가 없어 화면 점검을 건너뜁니다")
class WebUiSecurityTests(unittest.TestCase):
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

    def test_artifact_csp_first_autoopen_and_drop(self):
        from playwright.sync_api import sync_playwright

        with sync_playwright() as p:
            browser = p.chromium.launch(**({"executable_path": CHROMIUM} if CHROMIUM else {}))
            page = browser.new_page(viewport={"width": 1400, "height": 900})
            errors, csp = [], []
            page.on("pageerror", lambda e: errors.append(str(e) + " " + str(e.stack)))
            page.on("console", lambda m: "Content Security Policy" in m.text and csp.append(m.text))
            page.add_init_script(self.init_script)
            page.goto(self.url)
            page.wait_for_function("typeof openArtifact === 'function' && S.config && S.currentId")
            try:
                # 1) CSP는 문서의 맨 앞: 주석 속 <head>·<head> 앞의 <script>가 CSP보다 먼저 오지 않는다
                docs = page.evaluate("""() => [
                  artifactDocument({type: 'html', content: '<!-- <head> --><script>fetch(1)</script><html><head><title>t</title></head><body>x</body></html>'}),
                  artifactDocument({type: 'html', content: '<!DOCTYPE html><html><head></head><body>y</body></html>'}),
                  artifactDocument({type: 'html', content: '<!DOCTYPE html "a>b"><html><head></head><body>z</body></html>'}),
                ]""")
                self.assertTrue(docs[0].startswith('<meta charset="utf-8"><meta http-equiv="Content-Security-Policy"'), docs[0][:80])
                self.assertTrue(docs[1].startswith('<!DOCTYPE html><meta charset="utf-8"><meta http-equiv="Content-Security-Policy"'))
                self.assertTrue(docs[2].startswith('<meta charset="utf-8"><meta http-equiv="Content-Security-Policy"'))
                # 앞선 <script>의 fetch도 CSP에 막힌다(실제 틀에서)
                thread = self.bridge.new_thread()
                tid = thread["id"]
                evil = ('```html artifact title="앞선 스크립트"\n<!-- <head> --><script>fetch("https://example.com/x")'
                        '.then(()=>document.documentElement.setAttribute("data-r","allowed"))'
                        '.catch(()=>document.documentElement.setAttribute("data-r","blocked"))</script>'
                        '<html><head><title>t</title></head><body>x</body></html>\n```')
                self.bridge._add(tid, "assistant", evil)
                page.evaluate(f"openThread('{tid}')")
                page.wait_for_selector(".artifact-card")
                page.locator(".artifact-card").first.click()
                page.frame_locator("#artifact-panel iframe").locator("html[data-r]").wait_for(timeout=10000)
                self.assertEqual(page.frame_locator("#artifact-panel iframe").locator("html").get_attribute("data-r"), "blocked")
                page.click("#artifact-close")
                # 2) 다른 참가자의 답 속 아티팩트는 자동으로 열지 않는다(카드만), 내 답은 연다
                content = page.evaluate("S.thread.messages[S.thread.messages.length - 1].content")
                page.evaluate("(c) => artifactAutoOpen({role: 'assistant', content: c, room_from: 'other@example.com'})", content)
                self.assertTrue(page.is_hidden("#artifact-panel"))
                page.evaluate("(c) => artifactAutoOpen({role: 'assistant', content: c})", content)
                self.assertTrue(page.is_visible("#artifact-panel"))
                page.click("#artifact-close")
                # 3) 채팅 밖에 떨어뜨린 파일은 막고(최상위 이동 없음), 채팅·드라이브 패널은 그대로 받는다
                res = page.evaluate("""() => {
                  const drop = (el) => {
                    const dt = new DataTransfer();
                    dt.items.add(new File(['<h1>x</h1>'], 'evil.html', {type: 'text/html'}));
                    const over = new DragEvent('dragover', {bubbles: true, cancelable: true, dataTransfer: dt});
                    el.dispatchEvent(over);
                    const ev = new DragEvent('drop', {bubbles: true, cancelable: true, dataTransfer: dt});
                    el.dispatchEvent(ev);
                    return [over.defaultPrevented, ev.defaultPrevented];
                  };
                  const out = {};
                  out.sidebar = drop(document.querySelector('#sidebar'));
                  const before = S.attach.length;
                  out.main = drop(document.querySelector('#main'));
                  out.attached = S.attach.length - before;
                  if (typeof driveDom === 'function') {
                    driveDom();
                    const seen = [];
                    window.driveUpload = (files, dir) => seen.push(files.length);
                    const before2 = S.attach.length;
                    out.drive = drop(document.querySelector('#drive-panel'));
                    out.driveUploads = seen;
                    out.driveAttached = S.attach.length - before2;
                  }
                  return out;
                }""")
                self.assertEqual(res["sidebar"], [True, True])
                self.assertEqual(res["main"], [True, True])
                self.assertEqual(res["attached"], 1)
                self.assertIn("drive", res)
                if "drive" in res:
                    self.assertEqual(res["drive"], [True, True])
                    self.assertEqual(res["driveUploads"], [1])
                    self.assertEqual(res["driveAttached"], 0)
                self.assertEqual(page.url, self.url)
                # 앱 문서의 CSP가 앱을 깨뜨리지 않는다
                self.assertEqual(errors, [])
                self.assertEqual([m for m in csp if "artifact" not in m and "example.com" not in m], [])
            finally:
                browser.close()


if __name__ == "__main__":
    unittest.main()
