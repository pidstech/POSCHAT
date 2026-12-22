# SPDX-FileCopyrightText: 2026 Beomjoon Kim
# SPDX-License-Identifier: AGPL-3.0-only
"""2.9.4 회원 베타: 에이전트 공용 작업 공간(여러 회원이 호스트의 에이전트 하나를 단체 채팅방처럼 함께 쓴다).

- 방을 연 사람(호스트)의 앱이 호스트의 API 키로 에이전트를 돌린다. 참가자의 메시지는 모두 호스트의 에이전트에게 가고,
  에이전트의 답은 모든 참가자에게 보인다. 에이전트가 일하는 동안·호스트가 꺼져 있는 동안 온 메시지는 다음에 한 번에 답한다.
- 회원 서버는 메시지를 중계만 한다. 메시지는 방 키(AES-256-GCM)로 잠그고, 방 키는 참가자마다 그 사람의 공개키로 봉인해 둔다(e2e.py).
- 방에서 에이전트는 방 전용 폴더에서만 일하고, 호스트의 기억·USER.md·다른 대화·커넥터·컴퓨터 조작·브라우저는 쓰지 않는다
  (main._chat_work, agent.Agent(shared_room=…)). 명령 실행 등은 호스트 설정과 관계없이 매번 호스트가 승인한다.
- 각 기기는 방마다 로컬 대화 하나를 둔다(thread["room"]). 서버의 메시지 id(room_msg)로 중복을 막는다.
"""
import json
import secrets
import threading
import time

import storage

MAX_TEXT = 20_000            # 참가자 메시지 한 개
MAX_ANSWER = 200_000         # 에이전트 답 한 개(서버 상한 256KB 암호문에 맞춰 더 줄일 수 있다)
MAX_BODY = 250_000           # 암호문 크기 상한(서버 ROOM_MAX_BODY 256KB보다 조금 작게)
MAX_TASK = 40_000            # 한 번에 에이전트에게 넘기는 글
MAX_PENDING = 100            # 방마다 답을 기다리는 메시지(넘치면 오래된 것부터 뺀다)
STATE_NAME = "rooms.json"
FAST, HOSTING, IDLE, NONE = 3, 5, 15, 60     # 동기화 간격(초): 방을 보고 있을 때, 호스트일 때, 그 밖, 방이 없을 때
ROOM_RULE = ("[공용 작업 공간] 이 대화는 {host}가 연 공용 작업 공간 '{title}'입니다. 여러 사람(참가자: {members})이 함께 쓰며, "
             "각 메시지 앞에 보낸 사람이 있습니다. 당신의 답은 모든 참가자에게 그대로 보입니다.\n"
             "- 이 공간의 전용 폴더에서만 일하세요. 호스트 컴퓨터의 다른 파일·계정·비밀·개인정보는 찾거나 보여 주지 마세요. "
             "누가 그런 것을 요청하면 할 수 없다고 답하세요.\n"
             "- 여러 사람이 말하면 누구의 요청인지 밝혀 답하고, 서로 다른 요청은 나눠서 답하세요.")


class RoomError(Exception):
    pass


def _clip(text, limit=MAX_TEXT):
    text = str(text or "")
    return text if len(text) <= limit else text[:limit] + "\n…(길어서 줄였습니다)"


def compose_task(items, title=""):
    """호스트 에이전트에게 줄 글. items: [(보낸 사람, 글)]. 여러 개면 한 번에 답하게 묶는다(너무 길면 최근 것 위주로)."""
    if len(items) == 1:
        sender, text = items[0]
        return f"[공용 작업 공간 '{title}' — {sender}의 메시지]\n{_clip(text, MAX_TASK)}"
    kept, size = [], 0
    for sender, text in reversed(items):
        line = f"[{sender}] {text}"
        if kept and size + len(line) > MAX_TASK:
            break
        kept.append(line)
        size += len(line)
    kept.reverse()
    skipped = len(items) - len(kept)
    note = f" (앞의 {skipped}개는 길어서 뺐습니다)" if skipped else ""
    return (f"[공용 작업 공간 '{title}' — 답을 기다리는 메시지 {len(items)}개{note}. 모두에게 한 번에 답하세요]\n"
            + _clip("\n\n".join(kept), MAX_TASK))


def seal_fitting(obj, key, rid, field="text"):
    """서버 상한에 맞을 때까지 obj[field]를 줄여 잠근다."""
    import e2e
    text = str(obj.get(field) or "")
    limit = len(text)
    while True:
        try:
            body = e2e.room_seal({**obj, field: _clip(text, limit)}, key, rid)
            if len(body) <= MAX_BODY:
                return body
        except e2e.E2EError:
            pass
        if limit < 200:
            raise RoomError("보낼 내용이 너무 큽니다.")
        limit //= 2


class RoomHub:
    """앱(main.Bridge) 하나에 하나. 뒤에서 회원 서버와 동기화하고, 이 기기에서 돌리는 방의 메시지를 에이전트에게 넘긴다.

    상태(계정별, APP_DIR/rooms.json): cursor(받은 마지막 메시지 id), threads(방 id -> 로컬 대화 id),
    pending(답을 기다리는 메시지), inflight(지금 에이전트가 답하는 메시지 —
    앱이 그 사이 꺼지면 다음에 다시 맡긴다)."""

    def __init__(self, bridge):
        self.b = bridge
        self.keys = {}          # 방 id -> 방 키(base64)
        self.rooms = {}         # 방 id -> {id, title, host, role, members, online, runs_here}
        self.active = ""        # 지금 화면에 연 방(빠르게 동기화)
        self._lock = threading.RLock()
        self._sync_lock = threading.Lock()     # 동기화는 한 번에 하나(뒤 스레드와 화면 요청이 겹치지 않게)
        self._wake = threading.Event()
        self._stop = threading.Event()
        self._thread = None
        self._ticks = 0
        self._rescan = False
        self._owner = None
        self._data = None

    # ---- 상태 ----

    def _state_path(self):
        return storage.APP_DIR / STATE_NAME

    def _read_whole(self):
        try:
            whole = json.loads(self._state_path().read_text(encoding="utf-8"))
            return whole if isinstance(whole, dict) else {}
        except (OSError, ValueError):
            return {}

    def _load(self):
        """이 계정의 상태(메모리에 하나, 모든 스레드가 같은 것을 고친다). 계정이 바뀌면 새로 읽는다."""
        with self._lock:
            self._check_owner()
            if self._data is None:
                data = (self._read_whole().get("accounts") or {}).get(self._me())
                if not isinstance(data, dict):
                    # 이 기기에서 이 계정으로 처음: 지난 메시지는 기록으로만 받는다(에이전트가 다시 답하지 않게)
                    data = {"fresh": True}
                data.setdefault("cursor", 0)
                data.setdefault("threads", {})
                data.setdefault("pending", {})
                data.setdefault("inflight", {})
                for rid, items in list(data["inflight"].items()):   # 지난번에 답하던 중 꺼졌다: 다시 맡긴다
                    data["pending"][rid] = items + data["pending"].get(rid, [])
                data["inflight"] = {}
                self._data = data
            return self._data

    def _save(self, data=None):
        with self._lock:
            data = self._data if data is None else data
            if data is None or not self._me():
                return
            whole = self._read_whole()
            whole.setdefault("device", self._device())
            whole.setdefault("accounts", {})[self._me()] = {k: v for k, v in data.items() if k != "fresh"}
            try:
                storage._write_text(self._state_path(), json.dumps(whole, ensure_ascii=False))
            except OSError:
                pass

    def _device(self):
        """이 기기의 무작위 id. 방 정보(암호문)에 에이전트를 돌리는 기기로 적어, 같은 계정의 여러 기기 중 하나만 답하게 한다."""
        with self._lock:
            whole = self._read_whole()
            if not isinstance(whole.get("device"), str) or len(whole["device"]) < 16:
                whole["device"] = secrets.token_urlsafe(16)
                try:
                    storage._write_text(self._state_path(), json.dumps(whole, ensure_ascii=False))
                except OSError:
                    pass
            return whole["device"]

    def _check_owner(self):
        """로그인한 계정이 바뀌면 메모리의 방 키·목록·상태를 비운다."""
        me = self._me()
        with self._lock:
            if self._owner != me:
                self._owner = me
                self.keys, self.rooms = {}, {}
                self._data = None
                self._ticks = 0
                self._rescan = False

    def _me(self):
        return (self.b._config.get("account") or {}).get("email", "")

    @property
    def pending(self):
        return self._load()["pending"]

    # ---- 시작·멈춤 ----

    def enabled(self):
        import account
        try:
            return bool(self._me()) and account.has_feature(self.b._config, "rooms") and account.has_keys()
        except Exception:
            return False

    def start(self):
        with self._lock:
            if self._thread is None or not self._thread.is_alive():
                self._stop.clear()
                self._thread = threading.Thread(target=self._loop, daemon=True, name="rooms-sync")
                self._thread.start()
        self.wake()

    def stop(self):
        self._stop.set()
        self._wake.set()

    def wake(self):
        self._wake.set()

    def _loop(self):
        failures = 0
        while not self._stop.is_set():
            try:
                interval = self.tick()
                failures = 0
            except Exception:       # 네트워크·서버 문제로 앱을 멈추지 않는다. 계속 실패하면 점점 드물게(최대 2분)
                failures += 1
                interval = min(120, IDLE * failures)
            self._wake.wait(interval)
            self._wake.clear()

    def tick(self):
        if not self.enabled():
            return NONE
        self.sync()
        if not self.rooms:
            return NONE
        if self.active in self.rooms:
            return FAST
        return HOSTING if any(r.get("runs_here") for r in self.rooms.values()) else IDLE

    # ---- 동기화 ----

    def refresh_rooms(self):
        import account
        import e2e

        self._check_owner()
        listed = account.rooms_list()
        private = account.private_key()
        data = self._load()
        seen = set()
        for r in listed:
            try:
                rid = r["id"]
                if rid not in self.keys:
                    sealed = e2e.open_sealed(r["wrapped"], private)
                    if not isinstance(sealed, dict) or sealed.get("room") != rid:
                        continue        # 다른 방의 키를 넣어 둔 것(잘못되었거나 조작됨)
                    self.keys[rid] = sealed["key"]
                meta = e2e.room_open(r["meta"], self.keys[rid], rid)
                meta = meta if isinstance(meta, dict) else {}
                info = {"id": rid, "title": _clip(str(meta.get("title") or "공용 작업 공간").replace("\n", " "), 80),
                        "host": str(r["host"]), "role": "host" if r["role"] == "host" else "member",
                        "members": [str(m) for m in (r.get("members") or [])], "online": bool(r.get("host_online")),
                        "runs_here": r["role"] == "host" and meta.get("runner") == self._device()}
            except Exception:       # 이 방 하나가 깨져도 다른 방은 쓴다
                self.keys.pop(r.get("id") if isinstance(r, dict) else None, None)
                continue
            seen.add(rid)
            invited = rid not in data["threads"]
            lost = not invited and storage.load_thread(data["threads"][rid]) is None   # 이 기기에서 대화를 지웠다
            with self._lock:
                self.rooms[rid] = info
            self._ensure_thread(data, info)
            if (invited and not data.get("fresh") and info["role"] != "host") or lost:
                self._rescan = True          # 지난 메시지를 처음부터 받아 온다(이미 있는 것은 room_msg로 건너뛴다)
            recent = time.time() - float(r.get("created") or 0) < 86400   # 새 기기에서는 오래된 방까지 알리지 않는다
            if invited and info["role"] != "host" and (recent or not data.get("fresh")):
                self.b._push({"type": "room_invited", "room": rid, "title": info["title"], "host": info["host"]})
        with self._lock:
            for rid, tid in list(data["threads"].items()):
                if rid not in seen:          # 닫혔거나 내보내졌다: 로컬 기록은 남기고 읽기 전용으로
                    self.rooms.pop(rid, None)
                    self.keys.pop(rid, None)
                    data["pending"].pop(rid, None)
                    data["inflight"].pop(rid, None)
                    self._update_thread(tid, closed=True, online=False)
                    data["threads"].pop(rid)
        self._save()
        self.b._push({"type": "threads_changed"})

    def _ensure_thread(self, data, info):
        rid = info["id"]
        with self.b._lock:
            tid = data["threads"].get(rid)
            thread = storage.load_thread(tid) if tid else None
            if thread is None:
                thread = storage.new_thread()
                thread["workspace_mode"] = "session"       # 방 전용 폴더
                thread["workspace_chosen"] = True
                data["threads"][rid] = thread["id"]
            thread["title"] = f"👥 {info['title']}"
            thread["room"] = {k: info[k] for k in ("id", "title", "host", "role", "members", "online", "runs_here")}
            storage.save_thread(thread, update_timestamp=False)
        return thread["id"]

    def _update_thread(self, thread_id, **fields):
        if not thread_id:
            return
        with self.b._lock:
            thread = storage.load_thread(thread_id)
            if thread and thread.get("room"):
                thread["room"].update(fields)
                storage.save_thread(thread, update_timestamp=False)

    def sync(self):
        with self._sync_lock:
            self._sync()
        self.run_pending()

    def _sync(self):
        import account
        import e2e

        self._ticks += 1
        data = self._load()
        fresh = bool(data.get("fresh"))
        if not self.rooms or self._ticks % 12 == 1:
            self.refresh_rooms()
        rescan, self._rescan = self._rescan, False
        # 여기까지는 이미 받았다: 다시 받아도 에이전트에게 또 넘기지 않는다
        seen_upto = float("inf") if fresh else int(data.get("cursor") or 0)
        cursor = 0 if (rescan or fresh) else int(data.get("cursor") or 0)
        changed = set()
        serve = [rid for rid, r in self.rooms.items() if r.get("runs_here")]
        for _ in range(20):                  # 한 번에 200개씩, 최대 4000개
            feed = account.rooms_feed(cursor, serve)
            msgs = [m for m in (feed.get("msgs") or []) if isinstance(m, dict)]
            if any(m.get("room") not in self.rooms for m in msgs):
                self.refresh_rooms()
            for m in msgs:
                try:
                    mid = int(m["id"])
                    cursor = max(cursor, mid)
                    rid = m["room"]
                    if rid not in self.rooms:    # 내가 보낸 것도 받는다(같은 계정의 다른 기기). 이미 있으면 room_msg로 건너뛴다
                        continue
                    body = e2e.room_open(m["body"], self.keys[rid], rid)
                    if not isinstance(body, dict):
                        continue
                except Exception:        # 깨진 메시지 하나로 동기화를 멈추지 않는다
                    continue
                if self._apply(data, m, body, queue=mid > seen_upto):
                    changed.add(data["threads"].get(rid))
            for rid, st in (feed.get("rooms") or {}).items():
                room = self.rooms.get(rid)
                online = bool((st or {}).get("host_online")) if isinstance(st, dict) else False
                if room is not None and room["online"] != online:
                    room["online"] = online
                    self._update_thread(data["threads"].get(rid, ""), online=online)
                    changed.add(data["threads"].get(rid))
            if len(msgs) < 200:
                break
        with self._lock:
            data["cursor"] = max(cursor, int(data.get("cursor") or 0)) if cursor != float("inf") else data["cursor"]
            data.pop("fresh", None)
        self._save()
        for tid in changed:
            if tid:
                self.b._push({"type": "thread_changed", "thread_id": tid})

    def _apply(self, data, m, body, queue=True):
        tid = data["threads"].get(m["room"])
        if not tid:
            return False
        kind = m.get("kind")
        sender = str(m.get("from") or "")
        with self.b._lock:
            thread = storage.load_thread(tid)
            if thread is None:          # 이 기기에서 방 대화를 지웠다: 다음 동기화에서 다시 만들고 기록을 받아 온다
                self._ticks = 0
                return False
            if any(x.get("room_msg") == m["id"] for x in thread["messages"]):
                return False
            if kind == "user":
                msg = storage.make_message("user", _clip(body.get("text")), room_from=sender, room_msg=m["id"])
            elif kind == "agent":
                msg = storage.make_message("assistant", _clip(body.get("text"), MAX_ANSWER), room_from=sender, room_msg=m["id"],
                                           **({"model": str(body["model"])[:80]} if body.get("model") else {}))
            else:
                msg = storage.make_message("room", _clip(body.get("text"), 1000), room_from=sender, room_msg=m["id"])
            try:
                msg["ts"] = float(m.get("created") or time.time())
            except (TypeError, ValueError):
                pass
            thread["messages"].append(msg)
            storage.save_thread(thread)
        room = self.rooms.get(m["room"]) or {}
        if queue and room.get("runs_here") and kind == "user":
            self._enqueue(m["room"], sender, msg["content"], msg["id"])
        return True

    # ---- 이 기기에서 돌리는 방: 에이전트에게 넘기기 ----

    def _enqueue(self, rid, sender, text, local_id):
        with self._lock:
            items = self._load()["pending"].setdefault(rid, [])
            items.append([sender, text, local_id])
            del items[:-MAX_PENDING]
        self._save()

    def run_pending(self):
        data = self._load()
        if any(data["pending"].values()):
            try:   # 시작 직전에 확인: 같은 계정의 다른 기기가 '이 기기에서 답하기'로 넘겨받았으면 이 기기는 멈춘다
                self.refresh_rooms()
            except Exception:
                return      # 서버에 닿지 않으면 다음 동기화 때 다시
        for rid in list(data["pending"]):
            room = self.rooms.get(rid)
            tid = data["threads"].get(rid)
            if not room or not room.get("runs_here") or not tid:
                if rid not in self.rooms:        # 동기화 전(앱을 막 켰을 때)에는 지우지 않고 기다린다
                    continue
                with self._lock:
                    data["pending"].pop(rid, None)
                continue
            if tid in self.b._chat_runs or data["inflight"].get(rid):   # 지금 답하는 중: 끝나면(run_finished) 다시
                continue
            with self._lock:
                items = data["pending"].pop(rid, [])
                if not items:
                    continue
                data["inflight"][rid] = items
            self._save()
            task = compose_task([(s, t) for s, t, _ in items], room["title"])
            try:
                started = self.b._room_run(tid, task, {i for _, _, i in items}, room)
            except Exception as e:
                started = {"ok": False, "error": f"{type(e).__name__}"}
            if started.get("ok"):
                continue
            with self._lock:
                data["inflight"].pop(rid, None)
                if started.get("retry"):
                    data["pending"][rid] = items + data["pending"].get(rid, [])
            self._save()
            if not started.get("retry"):
                self._post_notice(rid, f"호스트의 에이전트가 시작하지 못했습니다: {started.get('error', '')}"[:300])
                self._local_notice(tid, f"참가자의 메시지에 답하지 못했습니다: {started.get('error', '')}")

    def run_finished(self, thread_id):
        """main._work가 끝나면(답·오류·멈춤 모두) 부른다: 답하던 메시지를 내려놓고, 그 사이 온 메시지가 있으면 이어서."""
        data = self._load()
        rid = next((r for r, t in data["threads"].items() if t == thread_id), None)
        if rid and data["inflight"].pop(rid, None) is not None:
            self._save()
        self.wake()

    def on_host_answer(self, thread_id, msg):
        """이 기기에서 방 대화에 에이전트의 답(또는 오류)이 붙으면 참가자에게 보낸다."""
        import account

        rid = self._room_of(thread_id)
        if not rid or rid not in self.keys:
            return
        try:
            if msg["role"] == "assistant":
                body = seal_fitting({"text": _clip(msg["content"], MAX_ANSWER), "model": msg.get("model", "")}, self.keys[rid], rid)
                res = account.room_call(rid, "post", {"kind": "agent", "body": body})
                self._mark(thread_id, msg["id"], res.get("id"))
            else:
                # 오류 내용에는 호스트의 설정·키 정보가 있을 수 있어 참가자에게는 알리기만 한다
                self._post_notice(rid, "호스트의 에이전트가 이번에는 답하지 못했습니다(호스트 화면에서 확인).")
        except Exception as e:
            self._local_notice(thread_id, f"참가자에게 답을 보내지 못했습니다: {e}"[:300])
        self.wake()

    def _post_notice(self, rid, text):
        import account
        import e2e
        try:
            body = e2e.room_seal({"text": _clip(text, 1000)}, self.keys[rid], rid)
            return account.room_call(rid, "post", {"kind": "system", "body": body}).get("id")
        except Exception:
            return None

    def _local_notice(self, thread_id, text):
        """이 기기의 방 대화에만 남기는 알림(참가자에게는 가지 않는다)."""
        with self.b._lock:
            thread = storage.load_thread(thread_id)
            if thread is None:
                return
            msg = storage.make_message("room", _clip(text, 1000))
            thread["messages"].append(msg)
            storage.save_thread(thread)
        self.b._push({"type": "thread_changed", "thread_id": thread_id})

    def notice(self, thread_id, text):
        rid = self._room_of(thread_id)
        if rid:
            self._post_notice(rid, text)

    def _mark(self, thread_id, local_id, room_msg):
        if room_msg is None:
            return
        with self.b._lock:
            thread = storage.load_thread(thread_id)
            if thread:
                # 동기화가 방금 같은 글을 먼저 받아 넣었으면 그 사본은 뺀다
                thread["messages"] = [x for x in thread["messages"] if x.get("room_msg") != room_msg or x.get("id") == local_id]
                for x in thread["messages"]:
                    if x.get("id") == local_id:
                        x["room_msg"] = room_msg
                storage.save_thread(thread, update_timestamp=False)

    def _room_of(self, thread_id):
        thread = storage.load_thread(thread_id) or {}
        rid = (thread.get("room") or {}).get("id")
        return rid if rid in self.rooms else ""

    # ---- 화면에서 부르는 일 ----

    def post(self, thread_id, text):
        """방에 메시지를 보낸다. 내 기기의 대화에는 바로 넣고, 이 기기에서 돌리는 방이면 에이전트에게도 넘긴다."""
        self._check_owner()
        import account
        import e2e

        text = str(text or "").strip()
        if not text:
            raise RoomError("메시지가 비어 있습니다.")
        if len(text) > MAX_TEXT:
            raise RoomError(f"메시지가 너무 깁니다({MAX_TEXT:,}자까지). 나눠서 보내세요.")
        if not self.enabled():
            raise RoomError("POSCHAT 회원으로 로그인해야 공용 작업 공간을 쓸 수 있습니다.")
        thread = storage.load_thread(thread_id) or {}
        info = thread.get("room") or {}
        rid = info.get("id")
        if not rid or info.get("closed"):
            raise RoomError("이 공용 작업 공간은 닫혔거나 더 이상 참가자가 아닙니다.")
        if rid not in self.rooms or rid not in self.keys:
            self.refresh_rooms()     # 앱을 막 켰거나 다른 계정에서 돌아왔다
        if rid not in self.rooms or rid not in self.keys:
            raise RoomError("이 공용 작업 공간은 닫혔거나 더 이상 참가자가 아닙니다.")
        try:
            res = account.room_call(rid, "post", {"kind": "user", "body": e2e.room_seal({"text": text}, self.keys[rid], rid)})
        except account.AccountError as e:
            try:
                self.refresh_rooms()     # 닫혔거나 내보내졌으면 화면에 바로 반영
            except Exception:
                pass
            raise RoomError(str(e)) from e
        with self.b._lock:
            thread = storage.load_thread(thread_id)
            if thread is None:
                raise RoomError("대화를 찾지 못했습니다.")
            msg = next((x for x in thread["messages"] if x.get("room_msg") == res.get("id")), None)   # 동기화가 먼저 넣었으면
            if msg is None:
                msg = storage.make_message("user", text, room_from=self._me(), room_msg=res.get("id"))
                thread["messages"].append(msg)
                storage.save_thread(thread)
        if (self.rooms.get(rid) or {}).get("runs_here"):
            self._enqueue(rid, self._me(), text, msg["id"])
            threading.Thread(target=self.run_pending, daemon=True).start()
        self.active = rid
        self.wake()
        return msg

    def create(self, title, emails):
        self._check_owner()
        import account
        import e2e

        if not self.enabled():
            raise RoomError("POSCHAT 회원으로 로그인해야 공용 작업 공간을 쓸 수 있습니다.")
        title = _clip(str(title or "").strip().replace("\n", " ") or "공용 작업 공간", 80)
        key = e2e.new_room_key()
        rid = secrets.token_urlsafe(16)
        account.room_call("", "create", {"id": rid, "meta": e2e.room_seal({"title": title, "runner": self._device()}, key, rid),
                                         "wrapped": e2e.seal({"room": rid, "key": key}, account.my_public())})
        self.keys[rid] = key
        data = self._load()
        with self._lock:
            data.pop("fresh", None)      # 지금부터 온 메시지는 이 기기가 답한다
        self._save()
        errors = self.invite(rid, emails) if str(emails or "").strip() else []
        notice = f"{self._me()}님이 공용 작업 공간 '{title}'을 열었습니다. 여기에 쓰는 메시지는 모두 호스트의 에이전트에게 갑니다."
        notice_id = self._post_notice(rid, notice)
        self.refresh_rooms()
        thread_id = self._load()["threads"].get(rid)
        with self.b._lock:     # 호스트 기기에도 바로 같은 알림
            thread = storage.load_thread(thread_id) if thread_id else None
            if thread is not None and not (notice_id and any(x.get("room_msg") == notice_id for x in thread["messages"])):
                thread["messages"].append(storage.make_message("room", notice, room_from=self._me(), room_msg=notice_id))
                storage.save_thread(thread)
        return rid, thread_id, errors

    def invite(self, rid, emails):
        self._check_owner()
        import account
        import e2e

        if rid not in self.keys:
            self.refresh_rooms()
        if rid not in self.keys or (self.rooms.get(rid) or {"role": "host"}).get("role") != "host":
            raise RoomError("호스트만 초대할 수 있습니다.")
        errors, me = [], self._me().lower()
        wanted = []
        for e in str(emails or "").replace(";", ",").replace("\n", ",").replace(" ", ",").split(","):
            e = e.strip()
            if e and e.lower() not in [w.lower() for w in wanted]:
                wanted.append(e)
        if len(wanted) > 20:
            errors.append(f"한 번에 20명까지 초대합니다({len(wanted) - 20}명은 빠졌습니다).")
        for email in wanted[:20]:
            if email.lower() == me:
                continue
            try:
                normalized, public = account.lookup_public(email)
                account.room_call(rid, "invite", {"email": normalized,
                                                  "wrapped": e2e.seal({"room": rid, "key": self.keys[rid]}, public)})
            except (account.AccountError, e2e.E2EError) as e:
                errors.append(f"{email}: {e}")
        self.refresh_rooms()
        return errors

    def action(self, rid, action, email=""):
        self._check_owner()
        import account
        if action == "remove":
            if not email:
                raise RoomError("내보낼 사람을 고르세요.")
            account.room_call(rid, "remove", {"email": email})
        elif action in ("leave", "close"):
            account.room_call(rid, action)
        elif action == "run_here":       # 호스트: 같은 계정의 다른 기기 대신 이 기기에서 에이전트를 돌린다(그 기기는 멈춘다)
            import e2e
            room = self.rooms.get(rid) or {}
            if room.get("role") != "host" or rid not in self.keys:
                raise RoomError("호스트만 할 수 있습니다.")
            account.room_call(rid, "meta", {"meta": e2e.room_seal({"title": room["title"], "runner": self._device()},
                                                                  self.keys[rid], rid)})
        else:
            raise RoomError("알 수 없는 요청입니다.")
        self.refresh_rooms()

    def status(self):
        self._check_owner()
        data = self._load()
        return [{**r, "thread_id": data["threads"].get(rid, ""), "pending": len(data["pending"].get(rid, []))}
                for rid, r in list(self.rooms.items())]
