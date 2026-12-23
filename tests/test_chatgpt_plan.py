# SPDX-FileCopyrightText: 2026 Beomjoon Kim
# SPDX-License-Identifier: AGPL-3.0-only
"""2.9.7 ChatGPT 요금제(Sign in with ChatGPT): 로그인 흐름·ID 토큰 확인·갱신·로그아웃·요금제 호출의 제약과 오류."""
import base64
import json
import os
import sys
import time
import unittest
import urllib.error
import urllib.request
from unittest.mock import patch
from urllib.parse import parse_qs, urlparse

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import api  # noqa: E402
import chatgpt_auth as ca  # noqa: E402
import secret_store  # noqa: E402
from support import isolated_app_dir  # noqa: E402

from cryptography.hazmat.primitives import hashes  # noqa: E402
from cryptography.hazmat.primitives.asymmetric import padding, rsa  # noqa: E402

KEY = rsa.generate_private_key(public_exponent=65537, key_size=2048)


def b64(data):
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode()


def jwks():
    n = KEY.public_key().public_numbers()
    return [{"kty": "RSA", "kid": "k1", "n": b64(n.n.to_bytes(256, "big")), "e": b64(n.e.to_bytes(3, "big"))}]


def id_token(aud, nonce, sub="user-1", email="me@example.com", exp=None, iss=ca.ISSUER, key=KEY, kid="k1"):
    head = b64(json.dumps({"alg": "RS256", "kid": kid}).encode())
    body = b64(json.dumps({"iss": iss, "aud": aud, "sub": sub, "email": email, "nonce": nonce,
                           "exp": exp or time.time() + 600}).encode())
    sig = key.sign(f"{head}.{body}".encode(), padding.PKCS1v15(), hashes.SHA256())
    return f"{head}.{body}.{b64(sig)}"


class FakeResponse:
    def __init__(self, status=200, lines=(), body="", ctype=None, chunk=0):
        self.status_code, self._lines, self.text = status, list(lines), body
        self.headers = {"Content-Type": ctype if ctype is not None else ("text/event-stream" if lines else "application/json")}
        self.content = ("\n".join(self._lines) + "\n").encode() if self._lines else body.encode()
        self._chunk = chunk

    def iter_lines(self):
        for line in self._lines:
            yield line.encode()

    def iter_content(self, chunk_size=None):
        if not self._chunk:
            yield self.content
            return
        for i in range(0, len(self.content), self._chunk):   # 줄·한글 중간에서 잘린 조각
            yield self.content[i:i + self._chunk]

    def json(self):
        return json.loads(self.text)

    def close(self):
        pass


def sse(*events):
    out = []
    for e in events:
        out += [f"event: {e['type']}", "data: " + json.dumps(e), ""]
    return out


class AuthTests(unittest.TestCase):
    def setUp(self):
        self.iso = isolated_app_dir()
        self.iso.__enter__()

    def tearDown(self):
        self.iso.__exit__(None, None, None)

    def test_id_token_checks(self):
        tok = id_token("oaiapp_1", "n1")
        self.assertEqual(ca.verify_id_token(tok, "oaiapp_1", "n1", keys=jwks())["sub"], "user-1")
        for bad, cid, nonce in ((tok, "oaiapp_2", "n1"), (tok, "oaiapp_1", "n2"),
                                (id_token("oaiapp_1", "n1", exp=time.time() - 3600), "oaiapp_1", "n1"),
                                (id_token("oaiapp_1", "n1", iss="https://evil.example"), "oaiapp_1", "n1"),
                                (id_token("oaiapp_1", "n1", key=rsa.generate_private_key(public_exponent=65537, key_size=2048)),
                                 "oaiapp_1", "n1"),
                                (tok.rsplit(".", 1)[0] + ".AAAA", "oaiapp_1", "n1"), ("garbage", "oaiapp_1", "n1")):
            with self.assertRaises(ca.ChatGPTAuthError):
                ca.verify_id_token(bad, cid, nonce, keys=jwks())

    def _login(self, issued="oaiapp_123", scope=" ".join(ca.SCOPES), token_scope=None, callback_client=True):
        urls, posts = [], []
        flow = ca.LoginFlow(opener=urls.append, timeout=20)

        def fake_post(url, data, timeout=30):
            posts.append((url, dict(data)))
            return 200, {"access_token": "AT1", "refresh_token": "RT1", "expires_in": 3600, "token_type": "Bearer",
                         "id_token": id_token(issued, flow.nonce),
                         **({"scope": token_scope} if token_scope is not None else {})}
        with patch.object(ca, "_post_form", fake_post):
            flow.start()
            q = {k: v[0] for k, v in parse_qs(urlparse(urls[0]).query).items()}
            cb = urlparse(q["redirect_uri"])
            base = f"http://127.0.0.1:{cb.port}{ca.CALLBACK_PATH}"
            with self.assertRaises(urllib.error.HTTPError):            # state가 다르면 무시(진짜 콜백을 계속 기다린다)
                urllib.request.urlopen(f"{base}?code=x&state=wrong", timeout=5)
            params = {"code": "CODE", "state": q["state"], "scope": scope}
            if callback_client:
                params["client_id"] = issued
            try:
                urllib.request.urlopen(base + "?" + "&".join(f"{k}={urllib.request.quote(v)}" for k, v in params.items()),
                                       timeout=5).read()
            except urllib.error.HTTPError:
                pass
            result = flow.wait(keys=jwks())
        return q, posts, result

    def test_first_login_registers_and_stores_locally(self):
        q, posts, result = self._login()
        self.assertEqual(q["client_id"], "dynamic_agent_client")
        self.assertEqual(q["agent_name_hint"], "POSCHAT")
        self.assertTrue(q["ext_agent_host_id"].startswith("urn:uuid:"))
        self.assertEqual(q["scope"].split(), list(ca.SCOPES))
        self.assertEqual((q["resource"], q["response_type"], q["code_challenge_method"]),
                         ("https://api.openai.com/v1", "code", "S256"))
        self.assertTrue(q["redirect_uri"].startswith("http://127.0.0.1:") and q["redirect_uri"].endswith("/auth/callback"))
        self.assertIn("nonce", q)
        url, data = posts[0]
        self.assertEqual(url, ca.TOKEN_URL)
        self.assertEqual((data["grant_type"], data["client_id"], data["code"], data["resource"]),
                         ("authorization_code", "oaiapp_123", "CODE", ca.RESOURCE))
        self.assertIn("code_verifier", data)
        self.assertNotIn("client_secret", data)
        self.assertEqual(result, {"signed_in": True, "email": "me@example.com", "plan": True, "since": result["since"]})
        stored = secret_store.get_json(ca.TOKENS)
        self.assertEqual((stored["client_id"], stored["refresh_token"]), ("oaiapp_123", "RT1"))
        self.assertNotIn("AT1", json.dumps(ca.status()))       # 화면 상태에는 토큰이 없다

        # 다시 로그인: 저장한 client_id, 이름 힌트 없음, 같은 host id, id_token_hint
        q2, posts2, _ = self._login(callback_client=False)
        self.assertEqual(q2["client_id"], "oaiapp_123")
        self.assertNotIn("agent_name_hint", q2)
        self.assertEqual(q2["ext_agent_host_id"], q["ext_agent_host_id"])
        self.assertIn("id_token_hint", q2)
        with self.assertRaises(ca.ChatGPTAuthError):           # 다른 등록의 client_id면 거절
            self._login(issued="oaiapp_other")

    def test_plan_scope_is_required(self):
        with self.assertRaises(ca.ChatGPTAuthError):
            self._login(scope="openid profile email", token_scope="openid profile email offline_access")
        self.assertFalse(ca.status()["signed_in"])

    def test_refresh_and_dead_refresh(self):
        self._login()
        rec = secret_store.get_json(ca.TOKENS)
        rec["expires_at"] = time.time() + 30                      # 곧 만료
        secret_store.set_json(ca.TOKENS, rec)
        posts = []

        def ok(url, data, timeout=30):
            posts.append(dict(data))
            return 200, {"access_token": "AT2", "refresh_token": "RT2", "expires_in": 3600}
        with patch.object(ca, "_post_form", ok):
            self.assertEqual(ca.access_token(), "AT2")
            self.assertEqual(ca.access_token(), "AT2")            # 한 번만 갱신
        self.assertEqual(posts, [{"grant_type": "refresh_token", "client_id": "oaiapp_123", "refresh_token": "RT1",
                                  "resource": ca.RESOURCE}])
        self.assertEqual(secret_store.get_json(ca.TOKENS)["refresh_token"], "RT2")
        rec = secret_store.get_json(ca.TOKENS)
        rec["expires_at"] = time.time() - 1
        secret_store.set_json(ca.TOKENS, rec)
        with patch.object(ca, "_post_form", lambda *a, **k: (400, {"error": "refresh_token_reused"})):
            with self.assertRaises(ca.NeedsLogin):
                ca.access_token()
        self.assertFalse(ca.status()["signed_in"])

    def test_logout_revokes_and_keeps_registration(self):
        self._login()
        host = secret_store.get(ca.HOST)
        posts = []
        with patch.object(ca, "_post_form", lambda url, data, timeout=30: (posts.append((url, dict(data))), (200, {}))[1]):
            self.assertTrue(ca.logout())
        self.assertEqual(posts, [(ca.REVOKE_URL, {"token": "RT1", "token_type_hint": "refresh_token",
                                                  "client_id": "oaiapp_123"})])
        self.assertFalse(ca.status()["signed_in"])
        self.assertEqual(secret_store.get(ca.HOST), host)
        self.assertEqual(secret_store.get_json(ca.CLIENTS), {"user-1": "oaiapp_123"})
        self._login()
        with patch.object(ca, "_post_form", lambda *a, **k: (500, {})), patch.object(ca.time, "sleep", lambda s: None):
            self.assertFalse(ca.logout())                         # 폐기를 확인하지 못해도 이 PC에서는 지운다
        self.assertFalse(ca.status()["signed_in"])


class PlanCallTests(unittest.TestCase):
    def setUp(self):
        self.p = patch.object(ca, "access_token", lambda: "AT")
        self.p.start()
        self.settings = api.ApiSettings(mode=api.CHATGPT_MODE, model="gpt-6.1-sol", stream=True)

    def tearDown(self):
        self.p.stop()

    def run_with(self, responses, on_delta=None, images=None):
        sent = []

        def fake_send(method, url, headers, data=None, timeout=60, stream=False, **kw):
            sent.append((url, dict(headers), json.loads(json.dumps(data))))
            return responses.pop(0)
        with patch.object(api, "_send", fake_send):
            text = api.ask(api.CHATGPT_KEY, "안녕", settings=self.settings, on_delta=on_delta, images=images)
        return text, sent

    def test_payload_follows_plan_rules_and_streams(self):
        deltas = []
        ok = FakeResponse(lines=sse({"type": "response.created"}, {"type": "response.output_text.delta", "delta": "안"},
                                    {"type": "response.output_text.delta", "delta": "녕"},
                                    {"type": "response.completed", "response": {"output_text": "안녕",
                                     "usage": {"input_tokens": 3, "output_tokens": 2}}}))
        text, sent = self.run_with([ok], on_delta=deltas.append)
        self.assertEqual((text, deltas), ("안녕", ["안", "안녕"]))
        url, headers, body = sent[0]
        self.assertEqual(url, "https://api.openai.com/v1/responses")
        self.assertEqual(headers["Authorization"], "Bearer AT")
        self.assertEqual((body["store"], body["stream"], body["input"]), (False, True, [{"role": "user", "content": "안녕"}]))
        for banned in ("temperature", "max_output_tokens", "previous_response_id", "metadata", "user", "top_p", "truncation"):
            self.assertNotIn(banned, body)
        # 스트리밍을 끈 호출(요약 등)도 요금제 경로는 늘 stream=true
        ok2 = FakeResponse(lines=sse({"type": "response.completed", "response": {"output_text": "끝"}}))
        text, sent = self.run_with([ok2], images=[("image/png", "AAAA")])
        self.assertEqual(text, "끝")
        content = sent[0][2]["input"][0]["content"]
        self.assertEqual([c["type"] for c in content], ["input_text", "input_image"])

    def test_stream_format_is_read_whatever_the_label(self):
        """2.9.8: 2.9.7은 text/event-stream이 아니면 이벤트를 모두 버려 '중간에 끊겼습니다'만 보였다."""
        events = sse({"type": "response.created"}, {"type": "response.output_text.delta", "delta": "가나"},
                     {"type": "response.output_text.delta", "delta": "다라"},
                     {"type": "response.completed", "response": {"output": [{"type": "message", "content": [
                         {"type": "output_text", "text": "가나다라"}]}], "usage": {"input_tokens": 1, "output_tokens": 2}}})
        for ctype in ("text/event-stream; charset=utf-8", "application/json", "application/octet-stream", ""):
            for chunk in (0, 1, 7):            # 한 바이트씩 와도(한글이 잘려도) 같다
                text, _ = self.run_with([FakeResponse(lines=events, ctype=ctype, chunk=chunk)])
                self.assertEqual(text, "가나다라", (ctype, chunk))
        crlf = FakeResponse(lines=[x + "\r" for x in sse({"type": "response.output_text.delta", "delta": "줄"},
                                                         {"type": "response.done", "response": {}})], ctype="text/plain")
        self.assertEqual(self.run_with([crlf])[0], "줄")
        # 이벤트 이름이 data에 없고 event: 줄에만 있어도
        bare = FakeResponse(lines=["event: response.output_text.delta", 'data: {"delta": "이름"}', "",
                                   "event: response.completed", 'data: {"response": {}}', ""])
        self.assertEqual(self.run_with([bare])[0], "이름")
        # JSON Lines, 여러 줄 JSON 한 덩어리(스트리밍이 아닌 응답)
        jl = FakeResponse(lines=[json.dumps({"type": "response.output_text.delta", "delta": "한"}),
                                 json.dumps({"type": "response.completed", "response": {}})], ctype="application/x-ndjson")
        self.assertEqual(self.run_with([jl])[0], "한")
        whole = FakeResponse(body=json.dumps({"object": "response", "status": "completed", "output_text": "덩어리"}, indent=2),
                             ctype="application/json")
        self.assertEqual(self.run_with([whole])[0], "덩어리")

    def test_cut_stream(self):
        # 완료 이벤트 없이 끝나도 받은 글은 버리지 않는다
        cut = FakeResponse(lines=sse({"type": "response.output_text.delta", "delta": "반쯤"}))
        text, _ = self.run_with([cut], on_delta=lambda t: None)
        self.assertTrue(text.startswith("반쯤") and "잘렸을 수" in text, text)
        done_part = FakeResponse(lines=sse({"type": "response.output_text.delta", "delta": "다"},
                                           {"type": "response.output_text.done", "text": "다 받음"}))
        self.assertEqual(self.run_with([done_part])[0], "다 받음")
        # 글이 하나도 없이 끊기면 한 번 더 보내고, 그래도 없으면 진단과 함께 알린다
        empty = lambda: FakeResponse(lines=sse({"type": "response.created"}, {"type": "response.in_progress"}))
        ok = FakeResponse(lines=sse({"type": "response.output_text.delta", "delta": "두 번째"},
                                    {"type": "response.completed", "response": {}}))
        with patch.object(api.time, "sleep", lambda s: None), patch.object(api, "_save_chatgpt_diag", lambda t: None):
            text, sent = self.run_with([empty(), ok])
            self.assertEqual((text, len(sent)), ("두 번째", 2))
            with self.assertRaises(api.ApiError) as e:
                self.run_with([empty(), empty()])
        self.assertIn("response.in_progress", str(e.exception))
        self.assertNotIn("끊겼습니다. 다시 시도하세요", str(e.exception))

    def test_limit_and_errors(self):
        limit = FakeResponse(429, body=json.dumps({"error": {"code": "subscription_sharing_usage_limit_exceeded"}}))
        with self.assertRaises(api.PlanLimitError):
            self.run_with([limit])
        mid = FakeResponse(lines=sse({"type": "response.failed", "response": {"error": {
            "code": "subscription_sharing_usage_limit_exceeded"}}}))
        with self.assertRaises(api.PlanLimitError):
            self.run_with([mid])
        not_eligible = FakeResponse(403, body=json.dumps({"error": {"code": "subscription_sharing_user_not_eligible"}}))
        with self.assertRaises(api.ApiError) as e:
            self.run_with([not_eligible])
        self.assertIn("요금제를 쓸 수 없습니다", str(e.exception))
        detail = FakeResponse(401, body=json.dumps({"detail": "nope"}))
        with self.assertRaises(api.ApiError) as e:
            self.run_with([detail])
        self.assertIn("다시 로그인", str(e.exception))

    def test_unsupported_reasoning_is_dropped_once(self):
        bad = FakeResponse(400, body=json.dumps({"error": {"code": "subscription_sharing_unsupported_capability",
                                                           "param": "reasoning.effort"}}))
        ok = FakeResponse(lines=sse({"type": "response.completed", "response": {"output_text": "ok"}}))
        text, sent = self.run_with([bad, ok])
        self.assertEqual(text, "ok")
        self.assertIn("reasoning", sent[0][2])
        self.assertNotIn("reasoning", sent[1][2])

    def test_model_list_uses_visible_slugs(self):
        resp = FakeResponse(body=json.dumps({"models": [
            {"slug": "gpt-6.2-sol", "display_name": "GPT-6.2 Sol", "visibility": "list"},
            {"slug": "hidden", "display_name": "x", "visibility": "hide"}]}))
        with patch.object(api, "_send", lambda *a, **k: resp):
            self.assertEqual(ca.list_models(), [("gpt-6.2-sol", "GPT-6.2 Sol")])


class BridgeTests(unittest.TestCase):
    def test_state_and_refusals(self):
        import storage
        import ui_harness
        from support import preserved_hooks
        with preserved_hooks(), isolated_app_dir() as d:
            bridge, _ = ui_harness.make_bridge(d)
            try:
                bridge.save_settings({"api_mode": "chatgpt"})
                st = bridge.get_state()
                self.assertEqual((st["config"]["api_mode"], st["config"]["chatgpt"]["signed_in"]), ("chatgpt", False))
                t = storage.new_thread()
                storage.save_thread(t)
                r = bridge.send(t["id"], "안녕", False)
                self.assertTrue(r.get("need_key"))
                self.assertIn("ChatGPT로 계속하기", r["error"])
                secret_store.set_json(ca.TOKENS, {"access_token": "SECRET-AT", "refresh_token": "SECRET-RT",
                                                  "client_id": "oaiapp_1", "scopes": list(ca.SCOPES),
                                                  "expires_at": time.time() + 3600, "email": "me@example.com"})
                st = bridge.get_state()
                self.assertTrue(st["config"]["chatgpt"]["signed_in"])
                self.assertNotIn("SECRET", json.dumps(st))           # 토큰은 화면에 가지 않는다
                t["agent_request"] = {"from": "a@example.com", "reply_to": "", "replied": False}
                storage.save_thread(t)
                r = bridge.send(t["id"], "해 줘", True)
                self.assertFalse(r["ok"])
                self.assertIn("ChatGPT 요금제로 처리할 수 없습니다", r["error"])
            finally:
                bridge._events.stop()
                bridge._mcp.shutdown()


if __name__ == "__main__":
    unittest.main()
