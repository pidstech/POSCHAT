# SPDX-FileCopyrightText: 2026 Beomjoon Kim
# SPDX-License-Identifier: AGPL-3.0-only
"""휴대폰 연결(2.7, main.Bridge의 믹스인): 같은 와이파이의 휴대폰 브라우저로 이 PC의 POSCHAT을 쓴다.

흐름
1. PC: 연결·도구 → 휴대폰 연결을 켜면 이 PC의 사설망 주소(예: 192.168.0.12:47823)에서 작은 웹 서버가 돈다.
   화면에 QR 코드(주소 + 한 번 쓰는 연결 코드)가 나온다.
2. 휴대폰: 카메라로 QR을 찍으면 브라우저가 열리고 연결을 요청한다. **PC 화면에 '허락할까요?'가 뜨고, 허락해야만** 그 휴대폰에
   기기 토큰을 준다. 다음부터는 QR 없이 같은 주소로 바로 쓴다(PC에서 언제든 기기를 지울 수 있다).
3. 휴대폰 화면은 PC와 같은 POSCHAT 화면이다(web/). 대화·에이전트·승인·컴퓨터 조작 지시가 PC에서 실행되고, 진행 상황이 양쪽에 보인다.

보안
- 서버는 휴대폰 연결을 켰을 때만 돈다. 연결 코드는 10분짜리 한 번용, PC의 허락이 있어야 기기가 된다. 틀린 코드를 여러 번 보내면 그 주소를 막는다.
- 기기 토큰은 해시만 저장한다. 모든 API·이벤트 요청에 토큰이 있어야 한다(쿠키를 쓰지 않아 다른 사이트가 대신 요청할 수 없다).
- Host 머리글이 이 PC의 주소가 아니면 거절한다(DNS 리바인딩 방지). CORS를 열지 않는다.
- 휴대폰이 부를 수 있는 기능은 ALLOWED 목록뿐이다: 대화·승인·모델 고르기·파일 첨부. 키·설정·파일 창·코드·터미널·SSH·플러그인·
  업데이트처럼 PC에서만 할 일은 부르지 못한다.
- 한계: 같은 와이파이 안에서는 HTTP(암호화 없음)로 오간다. 공용 와이파이에서는 켜지 말라고 화면에 밝힌다.
"""
import hashlib
import hmac
import ipaddress
import json
import secrets
import socket
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import storage

PORT = 47823
CODE_TTL = 600
MAX_FAILS = 8            # 이 주소에서 틀린 연결 코드가 이만큼이면
BLOCK_SECONDS = 600      # 이만큼 막는다
EVENT_BUFFER = 600
POLL_WAIT = 20.0
MAX_BODY = 12 * 1024 * 1024   # 파일 첨부 조각
MAX_DEVICES = 8
WEB = Path(__file__).resolve().parent / "web"

# 휴대폰이 부를 수 있는 Bridge 메서드
ALLOWED = frozenset({
    "get_state", "list_threads", "load_thread", "new_thread", "rename_thread", "delete_thread", "send", "stop",
    "resolve_confirm", "set_thread_model", "set_agent_mode", "feedback", "get_credit", "get_skills", "license_info",
    "upload_attachment", "discard_attachment", "attachment_preview", "list_memory", "adaptive_state",
    "local_setup_state", "voice_state",
})

# 화면이 시작할 때 부르는 PC 전용 기능: 휴대폰에는 '없음'으로 답한다(PC 브라우저 상태·업데이트를 건드리지 않는다)
STUBS = {
    "browser_state": {"available": False, "visible": False},
    "check_for_updates": {"available": False},
    "sync_models": {"changed": False},
}


def lan_addresses():
    """이 PC의 사설망 IPv4 주소들(와이파이·유선). 바깥으로 패킷을 보내지 않는다(UDP connect는 경로만 고른다)."""
    found = []
    for probe in ("192.168.0.1", "10.0.0.1", "172.16.0.1", "8.8.8.8"):
        try:
            s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
            s.connect((probe, 9))
            ip = s.getsockname()[0]
            s.close()
        except OSError:
            continue
        if ip not in found and ipaddress.ip_address(ip).is_private and not ipaddress.ip_address(ip).is_loopback:
            found.append(ip)
    try:
        for info in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET):
            ip = info[4][0]
            if ip not in found and ipaddress.ip_address(ip).is_private and not ipaddress.ip_address(ip).is_loopback:
                found.append(ip)
    except OSError:
        pass
    return found


def token_hash(token):
    return hashlib.sha256(str(token).encode("utf-8")).hexdigest()


def qr_svg(text):
    try:
        import segno
    except ImportError:
        return ""
    return segno.make(text, error="m").svg_inline(scale=5, border=2, dark="#111", light="#fff")


class EventHub:
    """PC 화면으로 가는 이벤트를 휴대폰에도 나눠 준다(번호를 붙여 최근 EVENT_BUFFER개를 둔다)."""

    def __init__(self):
        self._cv = threading.Condition()
        self._events = []
        self.seq = 0

    def publish(self, event):
        with self._cv:
            self.seq += 1
            self._events.append((self.seq, event))
            if len(self._events) > EVENT_BUFFER:
                del self._events[:len(self._events) - EVENT_BUFFER]
            self._cv.notify_all()

    def since(self, seq, wait=POLL_WAIT):
        """(새 번호, 이벤트들, reset). reset이면 휴대폰이 너무 오래 떨어져 있어 놓친 이벤트가 있다(상태를 다시 받는다)."""
        deadline = time.monotonic() + wait
        with self._cv:
            if seq < 0:   # 처음 연결: 지금 번호만(지난 이벤트를 다시 보내지 않는다)
                return self.seq, [], False
            while self.seq <= seq and time.monotonic() < deadline:
                self._cv.wait(max(0.05, deadline - time.monotonic()))
            oldest = self._events[0][0] if self._events else self.seq + 1
            reset = seq > 0 and seq + 1 < oldest
            return self.seq, [e for n, e in self._events if n > seq], reset


class RemoteApi:
    _remote_server = None
    _remote_hub = None

    # ---- 설정 ----
    def _remote_cfg(self):
        raw = self._config.get("remote") if isinstance(self._config.get("remote"), dict) else {}
        return {"enabled": bool(raw.get("enabled")), "port": int(raw.get("port") or PORT),
                "devices": [d for d in raw.get("devices") or [] if isinstance(d, dict) and d.get("hash")]}

    def _remote_save(self, cfg):
        with self._lock:
            self._config["remote"] = cfg
            storage.save_config(self._config)

    def _remote_public(self):
        cfg = self._remote_cfg()
        srv = self._remote_server
        url, qr, expires = "", "", 0
        if srv is not None:
            url = srv.pair_url()
            qr = qr_svg(url) if url else ""
            expires = int(srv.code_expires - time.time())
        return {"ok": True, "enabled": cfg["enabled"], "running": srv is not None,
                "addresses": srv.addresses if srv else [], "port": srv.port if srv else cfg["port"],
                "url": url, "qr": qr, "code_expires": max(0, expires),
                "pending": [{"id": k, "name": v["name"], "ip": v["ip"]} for k, v in (srv.pending.items() if srv else [])
                            if v["status"] == "pending"],
                "devices": [{"id": d["id"], "name": d.get("name", ""), "created": d.get("created", 0),
                             "last_seen": d.get("last_seen", 0)} for d in cfg["devices"]],
                "error": getattr(self, "_remote_error", "")}

    def remote_state(self):
        return self._remote_public()

    def remote_set_enabled(self, enabled):
        cfg = self._remote_cfg()
        cfg["enabled"] = bool(enabled)
        self._remote_save(cfg)
        if enabled:
            self._remote_start()
        else:
            self._remote_stop()
        return self._remote_public()

    def remote_new_code(self):
        if self._remote_server is not None:
            self._remote_server.new_code()
        return self._remote_public()

    def remote_approve(self, request_id, allow):
        srv = self._remote_server
        if srv is None:
            return {"ok": False, "error": "휴대폰 연결이 꺼져 있습니다."}
        req = srv.pending.get(str(request_id))
        if not req or req["status"] != "pending":
            return {"ok": False, "error": "이미 처리했거나 만료된 요청입니다."}
        if not allow:
            req["status"] = "denied"
            return self._remote_public()
        cfg = self._remote_cfg()
        if len(cfg["devices"]) >= MAX_DEVICES:
            cfg["devices"] = sorted(cfg["devices"], key=lambda d: d.get("last_seen", 0))[1:]
        token = secrets.token_urlsafe(32)
        cfg["devices"].append({"id": secrets.token_hex(6), "name": req["name"][:60], "hash": token_hash(token),
                               "created": int(time.time()), "last_seen": int(time.time())})
        self._remote_save(cfg)
        req.update(status="approved", token=token)
        srv.new_code()   # 연결 코드는 한 번만 쓴다
        return self._remote_public()

    def remote_forget(self, device_id):
        cfg = self._remote_cfg()
        cfg["devices"] = [d for d in cfg["devices"] if d["id"] != device_id]
        self._remote_save(cfg)
        return self._remote_public()

    # ---- 서버 ----
    def _remote_autostart(self):
        """앱을 켤 때: 휴대폰 연결을 켜 두었으면 서버를 다시 띄운다."""
        if self._remote_cfg()["enabled"]:
            self._remote_start()

    def _remote_start(self):
        if self._remote_server is not None:
            return
        self._remote_error = ""
        if self._remote_hub is None:
            self._remote_hub = EventHub()
        try:
            self._remote_server = RemoteServer(self, self._remote_hub, self._remote_cfg()["port"])
        except OSError as e:
            self._remote_error = f"휴대폰 연결 서버를 열지 못했습니다: {e}"
            self._remote_server = None

    def _remote_stop(self):
        srv, self._remote_server = self._remote_server, None
        if srv is not None:
            srv.close()

    def _remote_publish(self, event):
        hub = self._remote_hub
        if hub is not None and self._remote_server is not None:
            hub.publish(event)

    def _remote_device(self, token):
        if not token:
            return None
        h = token_hash(token)
        for d in self._remote_cfg()["devices"]:
            if hmac.compare_digest(d["hash"], h):
                return d
        return None

    def _remote_touch(self, device):
        now = int(time.time())
        if now - int(device.get("last_seen") or 0) < 60:
            return
        cfg = self._remote_cfg()
        for d in cfg["devices"]:
            if d["id"] == device["id"]:
                d["last_seen"] = now
        self._remote_save(cfg)

    def _remote_call(self, name, args):
        if name in STUBS:
            return dict(STUBS[name])
        if name not in ALLOWED:
            raise PermissionError(f"휴대폰에서는 쓸 수 없는 기능입니다({name}). PC에서 하세요.")
        result = getattr(self, name)(*args)
        if name == "get_state" and isinstance(result, dict):
            result = dict(result)
            result["remote"] = True
            result["voice"] = {**(result.get("voice") or {}), "available": False}   # PC 마이크는 휴대폰에서 쓰지 않는다
        return result


class RemoteServer:
    def __init__(self, bridge, hub, port=PORT):
        self.bridge, self.hub = bridge, hub
        self.pending = {}
        self.fails = {}
        self.addresses = lan_addresses()
        self.new_code()
        handler = _make_handler(self)
        try:
            self.httpd = ThreadingHTTPServer(("0.0.0.0", port), handler)
        except OSError:
            self.httpd = ThreadingHTTPServer(("0.0.0.0", 0), handler)   # 자리가 차 있으면 아무 포트나
        self.httpd.daemon_threads = True
        self.port = self.httpd.server_address[1]
        self.thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)
        self.thread.start()

    def new_code(self):
        self.code = secrets.token_urlsafe(16)
        self.code_expires = time.time() + CODE_TTL

    def pair_url(self):
        if not self.addresses:
            return ""
        return f"http://{self.addresses[0]}:{self.port}/#pair={self.code}"

    def allowed_host(self, host):
        host = (host or "").strip().lower()
        names = set(self.addresses) | {"127.0.0.1", "localhost"}
        return any(host == f"{n}:{self.port}" for n in names)

    def blocked(self, ip):
        f = self.fails.get(ip)
        return bool(f and f[0] >= MAX_FAILS and time.time() - f[1] < BLOCK_SECONDS)

    def fail(self, ip):
        n, _ = self.fails.get(ip, (0, 0))
        self.fails[ip] = (n + 1, time.time())

    def close(self):
        try:
            self.httpd.shutdown()
            self.httpd.server_close()
        except OSError:
            pass


CTYPES = {".html": "text/html; charset=utf-8", ".js": "text/javascript; charset=utf-8", ".css": "text/css; charset=utf-8",
          ".svg": "image/svg+xml", ".png": "image/png", ".woff2": "font/woff2", ".woff": "font/woff", ".ttf": "font/ttf",
          ".json": "application/json", ".mjs": "text/javascript; charset=utf-8", ".ico": "image/x-icon"}


def _make_handler(server):
    bridge = server.bridge

    class Handler(BaseHTTPRequestHandler):
        server_version = "POSCHAT"
        sys_version = ""

        def log_message(self, *args):
            pass

        def _send(self, status, body, ctype="application/json; charset=utf-8", extra=None):
            data = body if isinstance(body, bytes) else json.dumps(body, ensure_ascii=False).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(data)))
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("X-Frame-Options", "DENY")
            self.send_header("Referrer-Policy", "no-referrer")
            self.send_header("Cache-Control", "no-store")
            for k, v in (extra or {}).items():
                self.send_header(k, v)
            self.end_headers()
            self.wfile.write(data)

        def _guard(self):
            if not server.allowed_host(self.headers.get("Host")):
                self._send(421, {"error": "이 주소로는 열 수 없습니다."})
                return False
            origin = self.headers.get("Origin")
            if origin and origin.rstrip("/") != f"http://{self.headers.get('Host')}":
                self._send(403, {"error": "다른 사이트에서 온 요청입니다."})
                return False
            return True

        def _device(self):
            d = bridge._remote_device(self.headers.get("X-POSCHAT-Token"))
            if d is None:
                self._send(401, {"error": "이 휴대폰은 연결되지 않았습니다. PC의 QR 코드를 다시 찍으세요.", "pair": True})
                return None
            bridge._remote_touch(d)
            return d

        def _body(self):
            n = int(self.headers.get("Content-Length") or 0)
            if n > MAX_BODY:
                raise ValueError("요청이 너무 큽니다.")
            return json.loads(self.rfile.read(n) or b"null")

        def do_GET(self):  # noqa: N802
            if not self._guard():
                return
            path = self.path.split("?")[0]
            if path.startswith("/pair/status"):
                req = server.pending.get(self.path.partition("id=")[2][:40])
                if not req:
                    return self._send(404, {"status": "gone"})
                if req["status"] == "approved":
                    token = req.pop("token", None)
                    req["status"] = "done"
                    return self._send(200, {"status": "approved", "token": token} if token else {"status": "gone"})
                return self._send(200, {"status": req["status"]})
            if path == "/events":
                if self._device() is None:
                    return
                try:
                    seq = int(self.path.partition("since=")[2].split("&")[0] or -1)
                except ValueError:
                    seq = 0
                new, events, reset = server.hub.since(seq)
                return self._send(200, {"seq": new, "events": events, "reset": reset})
            if path in ("/", "/index.html"):
                html = (WEB / "index.html").read_text(encoding="utf-8")
                # 휴대폰용 연결 스크립트를 앱 스크립트보다 먼저 넣는다(연결이 끝나야 앱이 백엔드를 부른다)
                html = html.replace("<script ", '<script src="remote.js"></script>\n<script ', 1)
                return self._send(200, html.encode("utf-8"), CTYPES[".html"])
            target = (WEB / path.lstrip("/")).resolve()
            if WEB not in target.parents or not target.is_file():
                return self._send(404, {"error": "not found"})
            self._send(200, target.read_bytes(), CTYPES.get(target.suffix, "application/octet-stream"))

        def do_POST(self):  # noqa: N802
            if not self._guard():
                return
            ip = self.client_address[0]
            if self.path == "/pair":
                if server.blocked(ip):
                    return self._send(429, {"error": "잠시 뒤에 다시 하세요."})
                try:
                    body = self._body() or {}
                except ValueError:
                    return self._send(400, {"error": "잘못된 요청"})
                code = str(body.get("code") or "")
                if time.time() > server.code_expires or not hmac.compare_digest(code, server.code):
                    server.fail(ip)
                    return self._send(403, {"error": "연결 코드가 맞지 않거나 만료됐습니다. PC 화면의 새 QR 코드를 찍으세요."})
                if sum(1 for r in server.pending.values() if r["status"] == "pending") >= 3:
                    return self._send(429, {"error": "PC에서 앞의 연결 요청을 먼저 처리하세요."})
                rid = secrets.token_hex(8)
                name = str(body.get("name") or "휴대폰")[:60]
                server.pending[rid] = {"name": name, "ip": ip, "status": "pending", "at": time.time()}
                bridge._push({"type": "remote", "kind": "pair_request", "id": rid, "name": name, "ip": ip})
                return self._send(200, {"id": rid})
            if not self.path.startswith("/api/"):
                return self._send(404, {"error": "not found"})
            if self._device() is None:
                return
            name = self.path[len("/api/"):]
            try:
                args = self._body()
            except ValueError as e:
                return self._send(400, {"error": str(e)})
            if not isinstance(args, list):
                args = []
            try:
                return self._send(200, bridge._remote_call(name, args))
            except PermissionError as e:
                return self._send(403, {"error": str(e)})
            except TypeError as e:
                return self._send(400, {"error": f"잘못된 인자: {e}"})
            except Exception as e:
                return self._send(500, {"error": f"{type(e).__name__}: {e}"})

    return Handler
