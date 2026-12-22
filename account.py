# SPDX-FileCopyrightText: 2026 Beomjoon Kim
# SPDX-License-Identifier: AGPL-3.0-only
"""2.9.1: POSCHAT 회원(선택) — 고급 베타 기능을 여는 로그인.

- 서버: https://pidstech.com/api/account/ (server/accounts/accounts_server.py). HTTPS만 쓴다.
- 비밀번호는 이 기기에 저장하지 않는다. 로그인으로 받은 토큰만 OS 보안 저장소(secret_store)에 둔다.
- config.json에는 이메일과 서버가 알려 준 베타 기능 목록, 마지막 확인 시각만 둔다(토큰 없음).
- 회원이 아니어도 POSCHAT의 모든 기본 기능은 그대로 쓴다. 베타 기능만 회원에게 열린다.
"""
import threading
import time

import storage

BASE_URL = "https://pidstech.com/api/account/"
TOKEN_KEY = "account:token"
MAIL_MAX = 4 * 1024 * 1024                # 서버의 MAX_MAIL_BODY와 같다
PRIVATE_KEY = "account:e2e_private"     # 2.9.3 우편 암호 개인키(이 기기의 보안 저장소에만)
TIMEOUT = 15
FILE_TIMEOUT = 120      # 2.9.5 공용 작업 공간 파일(10MB까지)
RECHECK_SECONDS = 6 * 3600
EFFORTS = ("low", "medium", "high", "max")     # 화면: 빠르게·보통·깊게·최대
_lock = threading.Lock()


class AccountError(Exception):
    def __init__(self, message, status=None, data=None):
        super().__init__(message)
        self.status = status
        self.data = data or {}


def _secret():
    import secret_store
    return secret_store


def _request(method, name, body=None, token=None, timeout=TIMEOUT):
    import requests

    headers = {"Accept": "application/json"}
    if token:
        headers["Authorization"] = "Bearer " + token
    try:
        r = requests.request(method, BASE_URL + name, json=body, headers=headers, timeout=timeout,
                             allow_redirects=False)
    except requests.RequestException as e:
        raise AccountError(f"회원 서버에 연결하지 못했습니다: {type(e).__name__}") from e
    try:
        data = r.json()
    except ValueError:
        data = {}
    if r.status_code >= 400:
        if r.status_code == 429 and not data.get("error"):    # nginx 속도 제한(본문이 JSON이 아님)
            raise AccountError("요청이 너무 잦습니다. 잠시 뒤 다시 시도하세요.", 429)
        raise AccountError(str(data.get("error") or f"회원 서버 오류 {r.status_code}"), r.status_code,
                           data if isinstance(data, dict) else {})
    return r.status_code, data


def _app_version():
    try:
        from version import APP_VERSION
        return APP_VERSION
    except Exception:
        return ""


def _save(config, session):
    _secret().set(TOKEN_KEY, session["token"])
    config["account"] = {"email": session.get("email", ""), "features": list(session.get("features") or []),
                         "checked": time.time(), "app": _app_version()}
    storage.save_config(config)


# 2.9.7 보안: 서버에는 비밀번호 대신 그것에서 만든 로그인 키만 보낸다. 비밀번호는 이 기기에서 암호 키(e2e)를 여는 데만 쓴다.
PW_MIN, PW_MAX = 10, 200
AUTH_SCRYPT = {"n": 2 ** 15, "r": 8, "p": 1}


def _norm_email(email):
    email = str(email or "").strip()
    return email.lower()


def auth_key(email, password):
    """로그인 키: scrypt(비밀번호, 이메일에서 정한 소금). 서버는 이것만 받으므로 비밀번호도, 비밀번호로 잠근 개인키도 알 수 없다."""
    import base64
    import hashlib
    salt = hashlib.sha256(("poschat-auth-v1:" + _norm_email(email)).encode("utf-8")).digest()[:16]
    key = hashlib.scrypt(str(password).encode("utf-8"), salt=salt, dklen=32, maxmem=128 * 1024 * 1024, **AUTH_SCRYPT)
    return "pa1_" + base64.urlsafe_b64encode(key).decode("ascii").rstrip("=")


def check_password(email, password):
    """가입할 때 비밀번호 규칙(서버는 비밀번호를 보지 않으므로 앱이 확인한다)."""
    if not isinstance(password, str) or not (PW_MIN <= len(password) <= PW_MAX):
        raise AccountError(f"비밀번호는 {PW_MIN}~{PW_MAX}자로 정해 주세요.")
    if password.lower() == _norm_email(email) or len(set(password)) < 4:
        raise AccountError("더 추측하기 어려운 비밀번호를 정해 주세요.")


def _proof(email, password, path, body, token=None):
    """로그인 키로 요청하고, 옛 계정이라 서버가 바꾸자고 하면(409 upgrade) 그때 한 번만 비밀번호를 함께 보내 로그인 키로 바꾼다."""
    auth = auth_key(email, password)
    try:
        return _request("POST", path, {**body, "auth": auth}, token)
    except AccountError as e:
        if e.status == 409 and (e.data or {}).get("upgrade"):
            return _request("POST", path, {**body, "auth": auth, "password": password}, token)
        raise


def signup(config, email, password):
    check_password(email, password)
    _, data = _request("POST", "signup", {"email": email, "auth": auth_key(email, password)})
    _save(config, data)
    _setup_keys_quietly(config, password)
    return status(config)


def login(config, email, password):
    _, data = _proof(email, password, "login", {"email": email})
    _save(config, data)
    _setup_keys_quietly(config, password)
    return status(config)


# ---- 2.9.3 우편(대화 공유·에이전트 우편): 종단간 암호 키 ----

def _setup_keys_quietly(config, password):
    try:
        setup_keys(config, password)
    except Exception:
        pass   # 키는 우편을 쓸 때 다시 만든다(로그인 자체는 성공)


def setup_keys(config, password):
    """비밀번호로 서버의 잠긴 개인키를 열어 이 기기에 둔다. 서버에 키가 없으면 새로 만든다."""
    import e2e

    token = _token()
    try:
        _, keys = _request("GET", "keys", token=token)
    except AccountError as e:
        if "아직 암호 키가 없습니다" not in str(e):
            raise
        keys = None
    if keys:
        try:
            private = e2e.unwrap(keys, password)
        except e2e.E2EError as e:
            raise AccountError(str(e)) from e
    else:
        made = e2e.new_keys(password)
        email = (config.get("account") or {}).get("email", "")
        _proof(email, password, "keys", {k: made[k] for k in ("public", "wrapped", "salt")}, token)
        private = made["private"]
    _secret().set(PRIVATE_KEY, private)
    return status(config)


def has_keys():
    try:
        return bool(_secret().get(PRIVATE_KEY))
    except Exception:
        return False


def _token():
    token = _secret().get(TOKEN_KEY)
    if not token:
        raise AccountError("로그인이 필요합니다.")
    return token


def _private():
    private = _secret().get(PRIVATE_KEY)
    if not private:
        raise AccountError("우편 암호 키가 없습니다. 설정 → POSCHAT 회원에서 비밀번호를 한 번 확인해 주세요.")
    return private


def send_mail(config, to, kind, payload):
    """payload를 받는 사람의 공개키로 봉인해 보낸다. 받는 사람 이메일(정규화된 것)."""
    import e2e

    feature = "share" if kind == "share" else "agents"
    if not has_feature(config, feature):
        raise AccountError("회원 베타 기능입니다. 로그인해 주세요.")
    token = _token()
    _private()     # 내 키가 있어야 답장·공유를 받을 수 있다
    _, found = _request("POST", "lookup", {"email": str(to).strip()}, token)
    try:
        body = e2e.seal(payload, found["public"])
    except e2e.E2EError as e:
        raise AccountError(str(e)) from e
    if len(body) > MAIL_MAX:
        raise AccountError("보낼 내용이 너무 큽니다(암호화 뒤 4MB까지). 긴 대화는 나눠 보내세요.")
    _request("POST", "send", {"to": found["email"], "kind": kind, "body": body}, token)
    return found["email"]


def inbox(config):
    if not (has_feature(config, "share") or has_feature(config, "agents")):
        return []
    _, data = _request("GET", "inbox", token=_token())
    return data.get("items") or []


def open_mail(config, mail_id):
    """(보낸 사람, 종류, 풀린 내용)."""
    import e2e

    _, data = _request("GET", f"inbox/{int(mail_id)}", token=_token())
    try:
        payload = e2e.open_sealed(data["body"], _private())
    except e2e.E2EError as e:
        raise AccountError(str(e)) from e
    if not isinstance(payload, dict):
        raise AccountError("알 수 없는 우편입니다.")
    return data["from"], data["kind"], payload


def delete_mail(config, mail_id):
    _request("POST", f"inbox/{int(mail_id)}/delete", {}, _token())


def _forget(config):
    for key in (TOKEN_KEY, PRIVATE_KEY):
        try:
            _secret().delete(key)
        except Exception:
            pass
    config.pop("account", None)
    storage.save_config(config)


def logout(config):
    token = _secret().get(TOKEN_KEY)
    if token:
        try:
            _request("POST", "logout", {}, token)
        except AccountError:
            pass   # 서버에 못 닿아도 이 기기에서는 지운다
    _forget(config)
    return status(config)


def delete_account(config, password):
    token = _secret().get(TOKEN_KEY)
    if not token:
        raise AccountError("로그인이 필요합니다.")
    _proof((config.get("account") or {}).get("email", ""), password, "delete", {}, token)
    _forget(config)
    return status(config)


def refresh(config, force=False):
    """토큰이 아직 유효한지 서버에 확인하고 베타 기능 목록을 새로 받는다. 서버에 못 닿으면 마지막 결과를 쓴다."""
    acc = config.get("account") or {}
    token = _secret().get(TOKEN_KEY)
    if not token:
        if acc:
            config.pop("account", None)
            storage.save_config(config)
        return status(config)
    # 앱을 업데이트한 뒤 처음 켜면 바로 다시 받는다(새 버전의 베타 기능이 6시간 기다리지 않고 보이게)
    if not force and acc.get("app") == _app_version() and time.time() - float(acc.get("checked") or 0) < RECHECK_SECONDS:
        return status(config)
    with _lock:
        try:
            _, data = _request("GET", "me", token=token)
        except AccountError as e:
            if "로그인" in str(e):        # 만료·취소된 토큰
                _forget(config)
            return status(config)
        config["account"] = {"email": data.get("email", acc.get("email", "")),
                             "features": list(data.get("features") or []), "checked": time.time(), "app": _app_version()}
        storage.save_config(config)
    return status(config)


def status(config):
    acc = config.get("account") or {}
    return {"signed_in": bool(acc.get("email")), "email": acc.get("email", ""),
            "features": list(acc.get("features") or []), "mail_keys": bool(acc.get("email")) and has_keys(),
            "reasoning": reasoning_settings(config)}


def has_feature(config, name):
    acc = config.get("account") or {}
    return bool(acc.get("email")) and name in (acc.get("features") or [])


def reasoning_settings(config):
    """(추론 강도, 빠른 모드). 회원이 아니거나 베타 기능이 없으면 ('', False) — 앱 기본값을 쓴다."""
    if not has_feature(config, "reasoning"):
        return "", False
    beta = config.get("beta") or {}
    effort = beta.get("effort") if beta.get("effort") in EFFORTS else ""
    return effort, bool(beta.get("fast"))


def set_reasoning(config, effort=None, fast=None):
    if not has_feature(config, "reasoning"):
        raise AccountError("추론 강도 조절은 회원 베타 기능입니다. 로그인해 주세요.")
    beta = dict(config.get("beta") or {})
    if effort is not None:
        if effort not in ("",) + EFFORTS:
            raise AccountError("알 수 없는 추론 강도입니다.")
        beta["effort"] = effort
    if fast is not None:
        beta["fast"] = bool(fast)
    config["beta"] = beta
    storage.save_config(config)
    return status(config)


# ---- 2.9.4 공용 작업 공간(회원 베타): 서버 호출만. 방 키·메시지 처리는 rooms.py ----

def my_public():
    import e2e
    return e2e.public_of(_private())


def private_key():
    return _private()


def lookup_public(email):
    _, found = _request("POST", "lookup", {"email": str(email).strip()}, _token())
    return found["email"], found["public"]


def rooms_list():
    return _request("GET", "rooms", token=_token())[1].get("rooms") or []


def rooms_feed(after, serve=()):
    """after 뒤의 방 메시지. serve: 이 기기에서 에이전트를 돌리는 내 방(호스트 연결됨 표시는 이 방들만)."""
    query = f"rooms/feed?after={int(after)}"
    serve = [r for r in serve if isinstance(r, str) and r.replace("-", "").replace("_", "").isalnum()][:20]
    if serve:
        query += "&serve=" + ",".join(serve)
    return _request("GET", query, token=_token())[1]


def room_file_get(room_id, file_id):
    """2.9.5: 공용 작업 공간의 파일 암호문."""
    return _request("GET", f"rooms/{room_id}/file/{int(file_id)}", token=_token(), timeout=FILE_TIMEOUT)[1]["body"]


def room_file_put(room_id, body):
    return _request("POST", f"rooms/{room_id}/file", {"body": body}, _token(), timeout=FILE_TIMEOUT)[1]["id"]


def drive_list(room_id, after):
    """2.9.6 공유 드라이브: after 뒤에 바뀐 항목들."""
    return _request("GET", f"rooms/{room_id}/drive?after={int(after)}", token=_token())[1]


def drive_get(room_id, entry):
    return _request("GET", f"rooms/{room_id}/drive/{entry}", token=_token(), timeout=FILE_TIMEOUT)[1]


def drive_put(room_id, entry, base, meta, body=None):
    """올리기(body) 또는 지우기(body 없음). 그 사이 다른 사람이 바꿨으면 AccountError(status=409, data={"seq"})."""
    payload = {"entry": entry, "base": int(base), "meta": meta}
    if body is not None:
        payload["body"] = body
    return _request("POST", f"rooms/{room_id}/drive", payload, _token(), timeout=FILE_TIMEOUT)[1]["seq"]


def room_call(room_id, action, body=None):
    if action == "create":
        return _request("POST", "rooms/create", body or {}, _token())[1]
    return _request("POST", f"rooms/{room_id}/{action}", body or {}, _token())[1]
