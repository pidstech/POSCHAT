# SPDX-FileCopyrightText: 2026 Beomjoon Kim
# SPDX-License-Identifier: AGPL-3.0-only
"""2.9.3: 회원 우편(대화 공유·에이전트 우편)의 종단간 암호화.

- 회원마다 X25519 키 쌍. 개인키는 비밀번호에서 만든 키(scrypt)로 AES-256-GCM으로 잠가 서버에 둔다(다른 기기에서
  로그인해도 비밀번호로 풀어 쓴다). 서버는 공개키와 잠긴 개인키·암호문만 보며, 내용을 읽을 수 없다.
- 보내기: 받는 사람의 공개키로 봉인(임시 X25519 키 + HKDF-SHA256 + AES-256-GCM, 압축 후 암호화).
- 보낸 사람이 누구인지는 서버가 로그인 토큰으로 확인해 알려 준다(서명은 하지 않는다: 베타).
"""
import base64
import hashlib
import json
import os
import zlib

SCRYPT = {"n": 2 ** 15, "r": 8, "p": 1}
WRAP_AAD = b"poschat-key-v1"
SEAL_INFO = b"poschat-seal-v1"
MAX_PLAIN = 16 * 1024 * 1024


class E2EError(Exception):
    pass


def _b64(data):
    return base64.urlsafe_b64encode(data).decode("ascii")


def _unb64(text):
    return base64.urlsafe_b64decode(text.encode("ascii"))


def _wrap_key(password, salt):
    return hashlib.scrypt(password.encode("utf-8"), salt=salt, dklen=32, maxmem=128 * 1024 * 1024, **SCRYPT)


def new_keys(password):
    """{public, wrapped, salt, private} — private(base64)는 이 기기의 보안 저장소에만 둔다."""
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric.x25519 import X25519PrivateKey
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM

    priv = X25519PrivateKey.generate()
    raw = priv.private_bytes(serialization.Encoding.Raw, serialization.PrivateFormat.Raw, serialization.NoEncryption())
    pub = priv.public_key().public_bytes(serialization.Encoding.Raw, serialization.PublicFormat.Raw)
    salt, nonce = os.urandom(16), os.urandom(12)
    wrapped = nonce + AESGCM(_wrap_key(password, salt)).encrypt(nonce, raw, WRAP_AAD)
    return {"public": _b64(pub), "wrapped": _b64(wrapped), "salt": _b64(salt), "private": _b64(raw)}


def unwrap(keys, password):
    """서버에 둔 잠긴 개인키를 비밀번호로 연다. 개인키(base64)."""
    from cryptography.exceptions import InvalidTag
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM

    try:
        blob = _unb64(keys["wrapped"])
        raw = AESGCM(_wrap_key(password, _unb64(keys["salt"]))).decrypt(blob[:12], blob[12:], WRAP_AAD)
    except (InvalidTag, KeyError, ValueError) as e:
        raise E2EError("비밀번호로 암호 키를 열지 못했습니다.") from e
    if public_of(_b64(raw)) != keys.get("public"):
        raise E2EError("암호 키가 맞지 않습니다.")
    return _b64(raw)


def public_of(private_b64):
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric.x25519 import X25519PrivateKey

    priv = X25519PrivateKey.from_private_bytes(_unb64(private_b64))
    return _b64(priv.public_key().public_bytes(serialization.Encoding.Raw, serialization.PublicFormat.Raw))


def _derive(shared, epk, rpk):
    from cryptography.hazmat.primitives import hashes
    from cryptography.hazmat.primitives.kdf.hkdf import HKDF

    return HKDF(algorithm=hashes.SHA256(), length=32, salt=None, info=SEAL_INFO + epk + rpk).derive(shared)


def seal(obj, recipient_public_b64):
    """객체(JSON) → 받는 사람만 열 수 있는 글(JSON 문자열)."""
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric.x25519 import X25519PrivateKey, X25519PublicKey
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM

    plain = json.dumps(obj, ensure_ascii=False).encode("utf-8")
    if len(plain) > MAX_PLAIN:
        raise E2EError("보낼 내용이 너무 큽니다.")
    rpk = _unb64(recipient_public_b64)
    eph = X25519PrivateKey.generate()
    epk = eph.public_key().public_bytes(serialization.Encoding.Raw, serialization.PublicFormat.Raw)
    key = _derive(eph.exchange(X25519PublicKey.from_public_bytes(rpk)), epk, rpk)
    nonce = os.urandom(12)
    ct = AESGCM(key).encrypt(nonce, zlib.compress(plain, 6), None)
    return json.dumps({"v": 1, "epk": _b64(epk), "n": _b64(nonce), "ct": _b64(ct)})


def open_sealed(text, private_b64):
    from cryptography.exceptions import InvalidTag
    from cryptography.hazmat.primitives.asymmetric.x25519 import X25519PrivateKey, X25519PublicKey
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM

    try:
        env = json.loads(text)
        if env.get("v") != 1:
            raise E2EError("알 수 없는 암호 형식입니다.")
        priv = X25519PrivateKey.from_private_bytes(_unb64(private_b64))
        epk = _unb64(env["epk"])
        rpk = _unb64(public_of(private_b64))
        key = _derive(priv.exchange(X25519PublicKey.from_public_bytes(epk)), epk, rpk)
        plain = AESGCM(key).decrypt(_unb64(env["n"]), _unb64(env["ct"]), None)
        d = zlib.decompressobj()
        data = d.decompress(plain, MAX_PLAIN)
        if d.unconsumed_tail:
            raise E2EError("받은 내용이 너무 큽니다.")
        return json.loads(data.decode("utf-8"))
    except (InvalidTag, KeyError, ValueError, TypeError, zlib.error) as e:
        raise E2EError("받은 우편을 열지 못했습니다(이 기기의 암호 키로 잠긴 것이 아닙니다).") from e


# ---- 2.9.4 공용 작업 공간: 방 키(32바이트)로 메시지를 잠근다. 방 키는 참가자마다 그 사람의 공개키로 봉인(seal)해 서버에 둔다 ----

def new_room_key():
    return _b64(os.urandom(32))


def room_seal(obj, key_b64, room_id):
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM

    plain = json.dumps(obj, ensure_ascii=False).encode("utf-8")
    if len(plain) > MAX_PLAIN:
        raise E2EError("보낼 내용이 너무 큽니다.")
    nonce = os.urandom(12)
    ct = AESGCM(_unb64(key_b64)).encrypt(nonce, zlib.compress(plain, 6), b"poschat-room-v1:" + str(room_id).encode())
    return json.dumps({"v": 1, "n": _b64(nonce), "ct": _b64(ct)})


def room_open(text, key_b64, room_id):
    from cryptography.exceptions import InvalidTag
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM

    try:
        env = json.loads(text)
        if env.get("v") != 1:
            raise E2EError("알 수 없는 암호 형식입니다.")
        plain = AESGCM(_unb64(key_b64)).decrypt(_unb64(env["n"]), _unb64(env["ct"]),
                                               b"poschat-room-v1:" + str(room_id).encode())
        d = zlib.decompressobj()
        data = d.decompress(plain, MAX_PLAIN)
        if d.unconsumed_tail:
            raise E2EError("받은 내용이 너무 큽니다.")
        return json.loads(data.decode("utf-8"))
    except (InvalidTag, KeyError, ValueError, TypeError, zlib.error) as e:
        raise E2EError("공용 작업 공간의 메시지를 열지 못했습니다.") from e


def room_seal_file(data, key_b64, room_id):
    """2.9.5 공용 작업 공간의 파일(바이트). 이미지·문서는 이미 압축된 경우가 많아 그대로 잠근다."""
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM

    if len(data) > MAX_PLAIN:
        raise E2EError("보낼 파일이 너무 큽니다.")
    nonce = os.urandom(12)
    ct = AESGCM(_unb64(key_b64)).encrypt(nonce, bytes(data), b"poschat-room-file-v1:" + str(room_id).encode())
    return _b64(nonce) + "." + _b64(ct)


def room_open_file(text, key_b64, room_id):
    from cryptography.exceptions import InvalidTag
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM

    try:
        n, ct = str(text).split(".", 1)
        return AESGCM(_unb64(key_b64)).decrypt(_unb64(n), _unb64(ct), b"poschat-room-file-v1:" + str(room_id).encode())
    except (InvalidTag, ValueError, TypeError) as e:
        raise E2EError("공용 작업 공간의 파일을 열지 못했습니다.") from e


def drive_entry(key_b64, room_id, path):
    """2.9.6 공유 드라이브 항목 id: 공간 키로 만든 경로의 HMAC(서버는 이름을 모르고, 같은 경로는 모든 기기에서 같은 id)."""
    import hmac
    digest = hmac.new(_unb64(key_b64), b"poschat-drive-v1:" + str(room_id).encode() + b":" + str(path).encode("utf-8"),
                      hashlib.sha256).digest()
    return _b64(digest).rstrip("=")


def drive_seal_file(data, key_b64, room_id, entry):
    """드라이브 파일 내용. 항목 id까지 묶어 잠가 서버가 다른 파일의 내용과 바꿔치지 못하게 한다."""
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM

    if len(data) > MAX_PLAIN:
        raise E2EError("올릴 파일이 너무 큽니다.")
    nonce = os.urandom(12)
    aad = b"poschat-drive-v1:" + str(room_id).encode() + b":" + str(entry).encode()
    return _b64(nonce) + "." + _b64(AESGCM(_unb64(key_b64)).encrypt(nonce, bytes(data), aad))


def drive_open_file(text, key_b64, room_id, entry):
    from cryptography.exceptions import InvalidTag
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM

    try:
        n, ct = str(text).split(".", 1)
        aad = b"poschat-drive-v1:" + str(room_id).encode() + b":" + str(entry).encode()
        return AESGCM(_unb64(key_b64)).decrypt(_unb64(n), _unb64(ct), aad)
    except (InvalidTag, ValueError, TypeError) as e:
        raise E2EError("공유 드라이브의 파일을 열지 못했습니다.") from e


def selfcheck():
    """설치본 점검(main.selftest): X25519·HKDF·AES-GCM이 묶였는지 봉인하고 열어 본다(비밀번호 잠금은 빼고)."""
    try:
        from cryptography.hazmat.primitives import serialization
        from cryptography.hazmat.primitives.asymmetric.x25519 import X25519PrivateKey

        priv = X25519PrivateKey.generate()
        raw = priv.private_bytes(serialization.Encoding.Raw, serialization.PrivateFormat.Raw, serialization.NoEncryption())
        ok = open_sealed(seal({"t": "ok"}, public_of(_b64(raw))), _b64(raw)) == {"t": "ok"}
        key = new_room_key()      # 2.9.4 공용 작업 공간
        ok = ok and room_open(room_seal({"t": "방"}, key, "selfcheck-room-id"), key, "selfcheck-room-id") == {"t": "방"}
        ok = ok and room_open_file(room_seal_file(b"\x89PNG", key, "r"), key, "r") == b"\x89PNG"
        entry = drive_entry(key, "r", "결과/a.png")       # 2.9.6 공유 드라이브
        ok = ok and len(entry) == 43 and drive_open_file(drive_seal_file(b"x", key, "r", entry), key, "r", entry) == b"x"
        return "OK" if ok else "FAIL roundtrip"
    except Exception as e:
        return f"FAIL {type(e).__name__}: {e}"
