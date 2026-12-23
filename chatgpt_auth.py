# SPDX-FileCopyrightText: 2026 Beomjoon Kim
# SPDX-License-Identifier: AGPL-3.0-only
"""2.9.7 ChatGPT 요금제로 쓰기(OpenAI 'Sign in with ChatGPT', 오픈소스·로컬 앱용 토큰 공유).

OpenAI 문서(developers.openai.com/siwc/token-sharing-open-source)의 흐름을 직접 구현한다(OpenAI DevKit 코드는 쓰지 않는다).
- 처음 로그인: client_id=dynamic_agent_client + agent_name_hint(앱 이름) + ext_agent_host_id(이 PC의 무작위 id, urn:uuid).
  콜백이 이 앱 등록에 발급된 client_id(oaiapp_…)를 돌려주면 그것을 저장해, 다음 로그인·갱신·폐기에 쓴다.
- 루프백 리디렉트 http://127.0.0.1:<포트>/auth/callback(1455를 먼저, 쓰고 있으면 아무 포트), PKCE S256, state·nonce.
- ID 토큰은 OpenAI JWKS로 서명(RS256)과 iss·aud(발급된 client_id)·exp·nonce를 확인한다.
  요금제 사용 권한(scope chatgpt.tokens.use.direct)이 허용됐는지 확인한 뒤에만 모델을 부른다.
- 토큰은 이 PC에만(secret_store: OS 보안 저장소, 없으면 0600 파일). 서버·로그·화면 상태에 넣지 않는다.
- 접근 토큰은 1시간: 만료 2분 전이면 갱신한다(동시에 한 번만). 갱신 토큰이 거절되면 지우고 다시 로그인하게 한다.
- 로그아웃: 요청을 멈추고 갱신 토큰을 OpenAI에서 폐기한 뒤 이 PC의 토큰을 지운다. 이 PC의 id와 계정별 client_id는 남긴다.
"""
import base64
import json
import threading
import time
import uuid
import webbrowser
from urllib.parse import parse_qs, urlencode, urlparse

import secret_store

ISSUER = "https://auth.openai.com"
AUTH_URL = "https://auth.openai.com/api/accounts/authorize"
TOKEN_URL = "https://auth.openai.com/api/accounts/oauth/token"
REVOKE_URL = "https://auth.openai.com/api/accounts/oauth/revoke"
JWKS_URL = "https://auth.openai.com/.well-known/jwks.json"
RESOURCE = "https://api.openai.com/v1"
API_BASE = "https://api.openai.com/v1"
PLAN_SCOPE = "chatgpt.tokens.use.direct"
SCOPES = ("openid", "profile", "email", "offline_access", "resource.invoke", PLAN_SCOPE)
USAGE_URL = "https://chatgpt.com/settings/usage"   # 'Manage usage'(사용량 관리)
DYNAMIC_CLIENT = "dynamic_agent_client"
AGENT_NAME = "POSCHAT"
CALLBACK_PATH = "/auth/callback"
PREFERRED_PORT = 1455
LOGIN_TIMEOUT = 300
REFRESH_MARGIN = 120
# 갱신 토큰이 더는 쓸 수 없다는 오류(지우고 다시 로그인)
DEAD_REFRESH = {"invalid_grant", "invalid_refresh_token", "token_expired", "refresh_token_expired",
                "refresh_token_invalidated", "refresh_token_reused"}
TOKENS = "chatgpt:tokens"
HOST = "chatgpt:host"
CLIENTS = "chatgpt:clients"       # 계정(sub) -> 발급된 client_id (로그아웃해도 남긴다)
PAGE = ("<!doctype html><meta charset='utf-8'><title>POSCHAT</title>"
        "<body style='font-family:sans-serif;padding:40px'><h2>{title}</h2><p>{text}</p></body>")


class ChatGPTAuthError(Exception):
    pass


class NeedsLogin(ChatGPTAuthError):
    """로그인하지 않았거나 다시 로그인해야 한다."""


_lock = threading.RLock()
_refresh_lock = threading.Lock()
_jwks = {"keys": None, "at": 0.0}


# ---- 저장 ----

def host_id():
    """이 PC의 ext_agent_host_id(처음 한 번 만든 UUIDv4, 이메일·사용자 id가 아닌 불투명한 값)."""
    with _lock:
        value = secret_store.get(HOST)
        if not value or not str(value).startswith("urn:uuid:"):
            value = f"urn:uuid:{uuid.uuid4()}"
            secret_store.set(HOST, value)
        return value


def _clients():
    data = secret_store.get_json(CLIENTS)
    return data if isinstance(data, dict) else {}


def _tokens():
    data = secret_store.get_json(TOKENS)
    return data if isinstance(data, dict) and data.get("access_token") else None


def _save_tokens(data):
    secret_store.set_json(TOKENS, data)


def status():
    """화면에 보일 상태(토큰은 넣지 않는다)."""
    t = _tokens()
    if not t:
        return {"signed_in": False}
    return {"signed_in": True, "email": t.get("email", ""), "plan": PLAN_SCOPE in (t.get("scopes") or []),
            "since": t.get("saved_at", 0)}


# ---- HTTP ----

def _http():
    import oauth
    return oauth._http()


def _post_form(url, data, timeout=30):
    import requests
    try:
        r = _http().post(url, data=data, timeout=timeout)
    except requests.RequestException as e:
        raise ChatGPTAuthError(f"OpenAI 인증 서버에 연결하지 못했습니다: {type(e).__name__}") from None
    try:
        body = r.json() if r.content else {}
    except ValueError:
        body = {}
    return r.status_code, body if isinstance(body, dict) else {}


def _error_code(body):
    err = body.get("error")
    if isinstance(err, dict):
        return str(err.get("code") or err.get("type") or "")
    return str(err or "")


def _error_text(body):
    code = _error_code(body) or "unknown_error"
    err = body.get("error")
    desc = body.get("error_description") or (err.get("message", "") if isinstance(err, dict) else "")
    return f"ChatGPT 로그인에 실패했습니다({code}){': ' + str(desc)[:200] if desc else ''}"


# ---- ID 토큰 확인 ----

def _b64(s):
    return base64.urlsafe_b64decode(s + "=" * (-len(s) % 4))


def _jwk_keys(refresh=False):
    if refresh or _jwks["keys"] is None or time.time() - _jwks["at"] > 3600:
        r = _http().get(JWKS_URL, timeout=20)
        if r.status_code != 200:
            raise ChatGPTAuthError(f"OpenAI 서명 키를 받지 못했습니다({r.status_code}).")
        _jwks.update(keys=r.json().get("keys") or [], at=time.time())
    return _jwks["keys"]


def verify_id_token(token, client_id, nonce, keys=None, now=None):
    """서명(RS256, OpenAI JWKS)과 iss·aud·exp·nonce를 확인하고 클레임을 돌려준다."""
    from cryptography.exceptions import InvalidSignature
    from cryptography.hazmat.primitives import hashes
    from cryptography.hazmat.primitives.asymmetric import padding, rsa
    try:
        head_b64, body_b64, sig_b64 = str(token).split(".")
        head, claims = json.loads(_b64(head_b64)), json.loads(_b64(body_b64))
        sig = _b64(sig_b64)
    except (ValueError, TypeError):
        raise ChatGPTAuthError("ID 토큰 형식이 올바르지 않습니다.") from None
    if head.get("alg") != "RS256":
        raise ChatGPTAuthError("ID 토큰 서명 방식이 올바르지 않습니다.")
    for attempt in range(2):
        pool = keys if keys is not None else _jwk_keys(refresh=attempt > 0)
        jwk = next((k for k in pool if k.get("kid") == head.get("kid") and k.get("kty") == "RSA"), None)
        if jwk or keys is not None:
            break
    if not jwk:
        raise ChatGPTAuthError("ID 토큰의 서명 키를 찾지 못했습니다.")
    pub = rsa.RSAPublicNumbers(int.from_bytes(_b64(jwk["e"]), "big"), int.from_bytes(_b64(jwk["n"]), "big")).public_key()
    try:
        pub.verify(sig, f"{head_b64}.{body_b64}".encode("ascii"), padding.PKCS1v15(), hashes.SHA256())
    except InvalidSignature:
        raise ChatGPTAuthError("ID 토큰 서명이 맞지 않습니다.") from None
    now = time.time() if now is None else now
    aud = claims.get("aud")
    auds = aud if isinstance(aud, list) else [aud]
    if claims.get("iss") != ISSUER or client_id not in auds:
        raise ChatGPTAuthError("ID 토큰의 발급자나 대상이 맞지 않습니다.")
    if float(claims.get("exp") or 0) < now - 60:
        raise ChatGPTAuthError("ID 토큰이 만료되었습니다.")
    if nonce is not None and claims.get("nonce") != nonce:
        raise ChatGPTAuthError("ID 토큰의 nonce가 맞지 않습니다.")
    if not claims.get("sub"):
        raise ChatGPTAuthError("ID 토큰에 계정 정보가 없습니다.")
    return claims


def _scopes(value):
    if isinstance(value, list):
        return [str(s) for s in value]
    return [s for s in str(value or "").replace(",", " ").split() if s]


def _when(value):
    """earliest_refresh_at: 초 단위 남은 시간이거나 절대 시각(유닉스 초). 모르면 0."""
    try:
        v = float(value or 0)
    except (TypeError, ValueError):
        return 0.0
    return time.time() + v if 0 < v < 10 ** 8 else v


def _record(body, client_id, claims, previous=None):
    previous = previous or {}
    scopes = _scopes(body.get("scope")) or previous.get("scopes") or []
    return {
        "client_id": client_id, "ext_agent_host_id": host_id(),
        "access_token": body["access_token"],
        "refresh_token": body.get("refresh_token") or previous.get("refresh_token", ""),
        "id_token": body.get("id_token") or previous.get("id_token", ""),
        "token_type": body.get("token_type", "Bearer"),
        "expires_at": time.time() + float(body.get("expires_in") or 3600),
        "earliest_refresh_at": _when(body.get("earliest_refresh_at")),
        "scopes": scopes,
        "subject": claims.get("sub", previous.get("subject", "")) if claims else previous.get("subject", ""),
        "email": (claims or {}).get("email") or previous.get("email", ""),
        "issuer": ISSUER, "saved_at": time.time(),
    }


# ---- 로그인 ----

class LoginFlow:
    """start()로 브라우저를 열고, wait()로 로그인을 마친다(토큰을 저장하고 status()를 돌려준다)."""

    def __init__(self, opener=webbrowser.open, timeout=LOGIN_TIMEOUT):
        import oauth
        self.opener, self.timeout = opener, timeout
        self.state, self.nonce = oauth.new_state(), oauth.new_state()
        self.verifier, self.challenge = oauth.pkce_pair()
        self._done = threading.Event()
        self._result = None
        self._server = None
        self.redirect_uri = ""
        self.client_id = ""          # 다시 로그인할 때 쓰는 발급된 client_id(처음이면 비어 있음)
        self.issued = ""             # 콜백이 돌려준 client_id

    def _listen(self, handler):
        import http.server
        for port in (PREFERRED_PORT, 0):
            try:
                return http.server.HTTPServer(("127.0.0.1", port), handler)
            except OSError:
                continue
        raise ChatGPTAuthError("로그인을 받을 포트를 열지 못했습니다.")

    def start(self):
        import hmac
        import http.server
        flow = self

        class Handler(http.server.BaseHTTPRequestHandler):
            def do_GET(self):  # noqa: N802
                url = urlparse(self.path)
                if url.path != CALLBACK_PATH:
                    self.send_error(404)
                    return
                params = {k: v[0] for k, v in parse_qs(url.query).items()}
                if not hmac.compare_digest(str(params.get("state", "")), flow.state):
                    self._page(400, "요청을 확인할 수 없습니다", "POSCHAT에서 로그인을 다시 시작하세요.")
                    return
                if flow._done.is_set():
                    self._page(400, "이미 처리했습니다", "POSCHAT으로 돌아가세요.")
                    return
                if params.get("iss") and params["iss"] != ISSUER:
                    flow._result = ("error", "다른 발급자의 응답입니다.")
                elif params.get("error"):
                    flow._result = ("error", "로그인을 취소했습니다." if params["error"] == "access_denied"
                                    else _error_text(params))
                elif params.get("code"):
                    flow._result = ("code", params)
                else:
                    flow._result = ("error", "인증 코드가 없습니다.")
                ok = flow._result[0] == "code"
                self._page(200 if ok else 400, "ChatGPT 로그인을 마쳤습니다" if ok else "로그인하지 못했습니다",
                           "이 창을 닫고 POSCHAT으로 돌아가세요." if ok else flow._result[1])
                flow._done.set()

            def _page(self, status, title, text):
                body = PAGE.format(title=title, text=text).encode("utf-8")
                self.send_response(status)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Content-Length", str(len(body)))
                self.send_header("Cache-Control", "no-store")
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, *args):
                pass   # 코드가 든 요청 줄을 남기지 않는다

        self._server = self._listen(Handler)
        self._server.timeout = 1
        self.redirect_uri = f"http://127.0.0.1:{self._server.server_address[1]}{CALLBACK_PATH}"
        threading.Thread(target=self._serve, daemon=True, name="chatgpt-login").start()
        prev = _tokens() or {}
        known = list(_clients().values())
        self.client_id = prev.get("client_id") or (known[-1] if known else "")
        params = {"client_id": self.client_id or DYNAMIC_CLIENT, "ext_agent_host_id": host_id(),
                  "response_type": "code", "redirect_uri": self.redirect_uri, "scope": " ".join(SCOPES),
                  "resource": RESOURCE, "state": self.state, "nonce": self.nonce,
                  "code_challenge": self.challenge, "code_challenge_method": "S256"}
        if not self.client_id:
            params["agent_name_hint"] = AGENT_NAME
        if prev.get("id_token"):
            params["id_token_hint"] = prev["id_token"]
        url = f"{AUTH_URL}?{urlencode(params)}"
        if self.opener:
            self.opener(url)
        return url

    def _serve(self):
        deadline = time.monotonic() + self.timeout
        while not self._done.is_set() and time.monotonic() < deadline:
            self._server.handle_request()
        if not self._done.is_set():
            self._result = ("error", "로그인 시간이 지났습니다(5분). 다시 시도하세요.")
            self._done.set()
        self._server.server_close()

    def cancel(self):
        if not self._done.is_set():
            self._result = ("error", "로그인을 취소했습니다.")
            self._done.set()

    def wait(self, keys=None):
        self._done.wait(self.timeout + 5)
        kind, value = self._result or ("error", "로그인 시간이 지났습니다.")
        if kind != "code":
            raise ChatGPTAuthError(value)
        issued = str(value.get("client_id") or "")
        if self.client_id and issued and issued != self.client_id:
            raise ChatGPTAuthError("다른 앱 등록의 응답입니다. 다시 로그인하세요.")
        client_id = issued or self.client_id
        if not client_id or client_id == DYNAMIC_CLIENT:
            raise ChatGPTAuthError("OpenAI가 이 앱의 등록 id를 돌려주지 않았습니다. 다시 시도하세요.")
        status_code, body = _post_form(TOKEN_URL, {
            "grant_type": "authorization_code", "client_id": client_id, "code": value["code"],
            "code_verifier": self.verifier, "redirect_uri": self.redirect_uri, "resource": RESOURCE})
        if status_code != 200 or not body.get("access_token"):
            raise ChatGPTAuthError(_error_text(body))
        claims = verify_id_token(body.get("id_token", ""), client_id, self.nonce, keys=keys)
        if not body.get("scope") and value.get("scope"):
            body["scope"] = value["scope"]
        record = _record(body, client_id, claims)
        if PLAN_SCOPE not in record["scopes"]:
            raise ChatGPTAuthError("ChatGPT 요금제 사용을 허용하지 않았습니다. 다시 로그인해 '요금제 사용'을 허용하세요.")
        with _lock:
            _save_tokens(record)
            clients = _clients()
            clients[record["subject"]] = client_id
            secret_store.set_json(CLIENTS, clients)
        return status()


# ---- 접근 토큰·로그아웃 ----

def access_token():
    """유효한 접근 토큰(곧 만료되면 갱신). 로그인하지 않았거나 갱신이 거절되면 NeedsLogin."""
    with _refresh_lock:
        t = _tokens()
        if not t:
            raise NeedsLogin("ChatGPT에 로그인하지 않았습니다. 설정 → AI 모델 이용 방식 '일반 AI 모델 (GPT) — 내 ChatGPT 요금제'에서 'ChatGPT로 계속하기'를 누르세요.")
        if PLAN_SCOPE not in (t.get("scopes") or []):
            raise NeedsLogin("ChatGPT 요금제 사용 권한이 없습니다. 다시 로그인하세요.")
        if float(t.get("expires_at") or 0) - REFRESH_MARGIN > time.time():
            return t["access_token"]
        if float(t.get("earliest_refresh_at") or 0) > time.time() and float(t.get("expires_at") or 0) > time.time():
            return t["access_token"]
        if not t.get("refresh_token"):
            forget()
            raise NeedsLogin("ChatGPT 로그인이 만료되었습니다. 다시 로그인하세요.")
        code, body = _post_form(TOKEN_URL, {"grant_type": "refresh_token", "client_id": t["client_id"],
                                            "refresh_token": t["refresh_token"], "resource": RESOURCE})
        if code != 200 or not body.get("access_token"):
            err = _error_code(body)
            if err in DEAD_REFRESH or code in (400, 401):
                forget()
                raise NeedsLogin("ChatGPT 로그인이 만료되었습니다. 다시 로그인하세요.")
            if err == "invalid_client":
                raise ChatGPTAuthError("이 앱의 ChatGPT 등록에 문제가 있습니다(invalid_client). 로그아웃 후 다시 로그인하세요.")
            raise ChatGPTAuthError(_error_text(body))
        claims = None
        if body.get("id_token"):
            try:
                claims = verify_id_token(body["id_token"], t["client_id"], None)
            except ChatGPTAuthError:
                body.pop("id_token", None)
        record = _record(body, t["client_id"], claims, previous=t)
        _save_tokens(record)
        return record["access_token"]


def forget():
    """이 PC의 토큰만 지운다(이 PC의 id와 계정별 client_id는 남긴다)."""
    secret_store.delete(TOKENS)


def logout():
    """OpenAI에서 갱신 토큰을 폐기하고 이 PC의 토큰을 지운다. 폐기를 확인했으면 True."""
    t = _tokens()
    confirmed = not t
    if t and t.get("refresh_token"):
        for delay in (0, 1, 3):
            time.sleep(delay)
            try:
                code, _ = _post_form(REVOKE_URL, {"token": t["refresh_token"], "token_type_hint": "refresh_token",
                                                  "client_id": t.get("client_id", "")}, timeout=15)
            except ChatGPTAuthError:
                continue
            if code == 200:
                confirmed = True
                break
            if code < 500:
                break
    forget()
    return confirmed


# ---- 모델 ----

def list_models(timeout=20):
    """이 계정의 요금제로 쓸 수 있는 모델 [(slug, 이름)]."""
    import api
    token = access_token()
    r = api._send("GET", f"{API_BASE}/models", {"Authorization": f"Bearer {token}", "Accept": "application/json"},
                  timeout=timeout)
    if r.status_code != 200:
        raise api.plan_error(r.status_code, r.text[:2000])
    try:
        items = r.json().get("models") or []
    except (ValueError, AttributeError):
        raise ChatGPTAuthError("모델 목록 형식이 올바르지 않습니다.") from None
    rows = []
    for m in items:
        if isinstance(m, dict) and m.get("visibility") == "list" and isinstance(m.get("slug"), str) and m["slug"]:
            rows.append((m["slug"], str(m.get("display_name") or m["slug"])[:80]))
    if not rows:
        raise ChatGPTAuthError("이 계정의 요금제로 쓸 수 있는 모델이 없습니다.")
    return rows
