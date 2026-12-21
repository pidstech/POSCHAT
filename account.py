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
TIMEOUT = 15
RECHECK_SECONDS = 6 * 3600
EFFORTS = ("low", "medium", "high", "max")     # 화면: 빠르게·보통·깊게·최대
_lock = threading.Lock()


class AccountError(Exception):
    pass


def _secret():
    import secret_store
    return secret_store


def _request(method, name, body=None, token=None):
    import requests

    headers = {"Accept": "application/json"}
    if token:
        headers["Authorization"] = "Bearer " + token
    try:
        r = requests.request(method, BASE_URL + name, json=body, headers=headers, timeout=TIMEOUT,
                             allow_redirects=False)
    except requests.RequestException as e:
        raise AccountError(f"회원 서버에 연결하지 못했습니다: {type(e).__name__}") from e
    try:
        data = r.json()
    except ValueError:
        data = {}
    if r.status_code >= 400:
        raise AccountError(str(data.get("error") or f"회원 서버 오류 {r.status_code}"))
    return r.status_code, data


def _save(config, session):
    _secret().set(TOKEN_KEY, session["token"])
    config["account"] = {"email": session.get("email", ""), "features": list(session.get("features") or []),
                         "checked": time.time()}
    storage.save_config(config)


def signup(config, email, password):
    _, data = _request("POST", "signup", {"email": email, "password": password})
    _save(config, data)
    return status(config)


def login(config, email, password):
    _, data = _request("POST", "login", {"email": email, "password": password})
    _save(config, data)
    return status(config)


def _forget(config):
    try:
        _secret().delete(TOKEN_KEY)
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
    _request("POST", "delete", {"password": password}, token)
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
    if not force and time.time() - float(acc.get("checked") or 0) < RECHECK_SECONDS:
        return status(config)
    with _lock:
        try:
            _, data = _request("GET", "me", token=token)
        except AccountError as e:
            if "로그인" in str(e):        # 만료·취소된 토큰
                _forget(config)
            return status(config)
        config["account"] = {"email": data.get("email", acc.get("email", "")),
                             "features": list(data.get("features") or []), "checked": time.time()}
        storage.save_config(config)
    return status(config)


def status(config):
    acc = config.get("account") or {}
    return {"signed_in": bool(acc.get("email")), "email": acc.get("email", ""),
            "features": list(acc.get("features") or []),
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
