/* SPDX-FileCopyrightText: 2026 Beomjoon Kim
   SPDX-License-Identifier: AGPL-3.0-only */
/* 2.9.4 회원 베타: 에이전트 공용 작업 공간 — 여러 회원이 호스트(공간을 연 사람)의 에이전트 하나를 단체 채팅방처럼 함께 쓴다.
   - 우측 위 '공용 작업 공간' 버튼: 공간 만들기·초대·내보내기·나가기·닫기와 내 공간 목록.
   - 방 대화(thread.room): 위쪽 띠(호스트·참가자·호스트 연결 상태), 다른 사람의 메시지에는 보낸 사람 표시.
   - 보내기는 방으로(app.js send), 동기화·호스트 에이전트 실행은 Python(rooms.py)이 한다. */
const ROOMS = { list: [], focused: null };
const ROOM_ICON = '<svg viewBox="0 0 24 24" width="18" height="18" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M16 21v-2a4 4 0 0 0-4-4H6a4 4 0 0 0-4 4v2"/><circle cx="9" cy="7" r="4"/><path d="M22 21v-2a4 4 0 0 0-3-3.87"/><path d="M16 3.13a4 4 0 0 1 0 7.75"/></svg>';

function roomsCan() {
  return !!(S.member && S.member.signed_in && (S.member.features || []).includes("rooms"));
}

function roomsButton() {
  const bar = $("#topbar");
  if (!bar) return;
  let btn = $("#btn-rooms");
  if (!btn) {
    btn = h("button", { class: "icon-btn", id: "btn-rooms", title: "공용 작업 공간 (회원 베타): 여러 사람이 에이전트 하나를 함께 씁니다",
      "aria-label": "공용 작업 공간", html: ROOM_ICON, onclick: () => showRooms() });
    bar.append(btn);
  }
  btn.hidden = !roomsCan();
}

window.roomsMemberChanged = async (st) => {
  roomsButton();
  // 앱을 켜며 마지막 대화(방)를 먼저 열었으면, 회원 상태가 온 지금 다시 그린다(내 글·다른 사람의 글 구분, 위쪽 띠)
  if (S.thread && S.thread.room) { renderMessages(); renderThreadModel(); }
  if (!roomsCan()) return;
  try {
    const r = await api().rooms_start();
    if (r && r.ok) ROOMS.list = r.rooms || [];
  } catch (e) { /* 다음에 다시 */ }
};

/* 화면에 연 대화가 방이면 빠르게 동기화(app.js renderThreadModel이 부른다) */
window.roomFocus = () => {
  const id = S.thread && S.thread.room ? S.currentId : "";
  if (ROOMS.focused === id) return;
  ROOMS.focused = id;
  if (roomsCan()) api().room_focus(id).catch(() => {});
};

window.roomBanner = () => {
  const room = S.thread && S.thread.room;
  if (!room) return null;
  if (room.closed) {
    return h("div", { class: "mail-banner room-banner" }, "👥 이 공용 작업 공간은 닫혔거나 더 이상 참가자가 아닙니다. 지난 대화만 볼 수 있습니다.");
  }
  const others = (room.members || []).filter((m) => m !== room.host);
  const host = room.role === "host" ? (room.runs_here ? "내가 호스트" : "내가 호스트(에이전트는 다른 기기에서)") : `호스트 ${room.host}`;
  const online = room.role === "host" && room.runs_here ? "" : room.online ? " · 🟢 호스트 연결됨" : " · ⚪ 호스트 연결 안 됨(돌아오면 답합니다)";
  return h("div", { class: "mail-banner room-banner" },
    h("span", {}, `👥 공용 작업 공간 · ${host} · 참가자 ${others.length}명${online}`),
    h("button", { class: "btn", type: "button", onclick: () => showRooms(room.id) }, "관리"),
    h("small", { class: "mail-note" }, room.role === "host" && room.runs_here
      ? "참가자의 메시지는 모두 이 PC의 내 에이전트(내 API 키)에게 갑니다. 에이전트는 이 공간 전용 폴더에서만 일하고, 내 기억·다른 대화·커넥터는 쓰지 않습니다. 명령 실행은 매번 내가 승인합니다."
      : room.role === "host" ? "이 공간의 에이전트는 공간을 만든 기기에서 돌아갑니다. 이 기기에서 답하게 하려면 '관리'에서 '이 기기에서 답하기'를 누르세요."
      : `여기에 쓰는 메시지는 모두 ${room.host}의 에이전트에게 가고, 답은 모든 참가자에게 보입니다.`));
};

async function showRooms(focusId) {
  if (!roomsCan()) return toast("공용 작업 공간은 회원 베타 기능입니다. 설정 → POSCHAT 회원에서 로그인하세요.");
  if (window.mailEnsureKeys && !(await mailEnsureKeys())) return;
  const list = h("div", { class: "mail-list room-list" }, h("p", { class: "mail-empty" }, "불러오는 중..."));
  let dialog = null;
  const load = async () => {
    const r = await api().rooms_status();
    if (!r.ok) {
      list.replaceChildren(h("p", { class: "mail-error" }, r.error || "불러오지 못했습니다"));
      return;
    }
    ROOMS.list = r.rooms || [];
    render();
  };
  const act = async (fn, okText) => {
    const r = await fn();
    if (!r.ok) return toast(r.error || "하지 못했습니다");
    if (r.errors && r.errors.length) toast("일부 실패: " + r.errors.join("; "));
    else if (okText) toast(okText);
    ROOMS.list = r.rooms || ROOMS.list;
    render();
    refreshThreads();
    if (S.thread && S.thread.room) openThread(S.currentId, false);
  };
  const open = async (room) => {
    if (dialog) dialog.close(null);
    await refreshThreads();
    if (room.thread_id) openThread(room.thread_id);
  };
  const render = () => {
    list.replaceChildren();
    if (!ROOMS.list.length) list.append(h("p", { class: "mail-empty" }, "아직 공용 작업 공간이 없습니다. 아래에서 만들거나, 다른 회원의 초대를 기다리세요."));
    for (const room of ROOMS.list) {
      const isHost = room.role === "host";
      const others = (room.members || []).filter((m) => m !== room.host);
      const actions = h("div", { class: "row", style: "gap:6px;margin-top:6px;flex-wrap:wrap" },
        h("button", { class: "btn primary", type: "button", onclick: () => open(room) }, "열기"));
      if (isHost && !room.runs_here) {
        actions.append(h("button", { class: "btn", type: "button", title: "같은 계정의 다른 기기 대신 이 기기에서 참가자에게 답합니다",
          onclick: () => confirm("이 기기에서 참가자에게 답하게 할까요? 지금 답하던 기기는 더 이상 답하지 않습니다.")
            && act(() => api().room_action(room.id, "run_here"), "이 기기에서 답합니다") }, "이 기기에서 답하기"));
      }
      if (isHost) {
        const invite = h("input", { type: "text", placeholder: "초대할 회원 이메일 (쉼표로 여러 명)", class: "room-invite" });
        actions.append(invite,
          h("button", { class: "btn", type: "button", onclick: () => invite.value.trim()
            && act(() => api().room_invite(room.id, invite.value), "초대했습니다") }, "초대"),
          h("button", { class: "btn danger", type: "button", onclick: () => confirm(`'${room.title}' 공간을 닫을까요? 모든 참가자에게서 사라지고 서버의 메시지도 지워집니다.`)
            && act(() => api().room_action(room.id, "close"), "공간을 닫았습니다") }, "닫기"));
      } else {
        actions.append(h("button", { class: "btn", type: "button", onclick: () => confirm(`'${room.title}' 공간에서 나갈까요?`)
          && act(() => api().room_action(room.id, "leave"), "나왔습니다") }, "나가기"));
      }
      const members = h("div", { class: "room-members" }, ...others.map((m) => h("span", { class: "room-chip" }, m,
        isHost ? h("button", { type: "button", title: `${m} 내보내기`, "aria-label": `${m} 내보내기`, html: ICONS.close,
          onclick: () => confirm(`${m}님을 내보낼까요?`) && act(() => api().room_action(room.id, "remove", m), "내보냈습니다") }) : null)));
      list.append(h("div", { class: "mail-item room-item" + (room.id === focusId ? " focus" : "") },
        h("div", { class: "mail-head" }, h("b", {}, `👥 ${room.title}`),
          h("span", {}, isHost ? (room.runs_here ? " · 내가 호스트(이 기기에서 답함)" : " · 내가 호스트(다른 기기에서 답함)")
            : ` · 호스트 ${room.host} · ${room.online ? "🟢 연결됨" : "⚪ 연결 안 됨"}`),
          room.pending ? h("span", {}, ` · 답을 기다리는 메시지 ${room.pending}개`) : null),
        others.length ? members : h("small", {}, "아직 참가자가 없습니다."),
        actions));
    }
  };
  const title = h("input", { type: "text", placeholder: "공간 이름 (예: 졸업 프로젝트 팀)", maxlength: 80 });
  const emails = h("input", { type: "text", placeholder: "초대할 회원 이메일 (쉼표로 여러 명, 나중에 더할 수 있음)" });
  const create = async (btn) => {
    btn.disabled = true;
    const r = await api().room_create(title.value, emails.value);
    btn.disabled = false;
    if (!r.ok) return toast(r.error || "만들지 못했습니다");
    if (r.errors && r.errors.length) toast("일부 초대 실패: " + r.errors.join("; "));
    else toast("공용 작업 공간을 만들었습니다");
    if (dialog) dialog.close(null);
    await refreshThreads();
    if (r.thread_id) openThread(r.thread_id);
  };
  dialog = modal({
    title: "공용 작업 공간 (회원 베타)",
    wide: true,
    body: h("div", {},
      h("p", {}, "여러 사람이 에이전트 하나를 단체 채팅방처럼 함께 씁니다. 공간을 연 사람(호스트)의 PC에서 호스트의 API 키로 에이전트가 일하고, ",
        "참가자의 메시지는 모두 그 에이전트에게 갑니다. 메시지는 참가자 기기에서만 열리도록 암호화합니다."),
      list,
      h("details", { class: "room-create", open: !ROOMS.list.length },
        h("summary", {}, "새 공용 작업 공간 만들기 (내가 호스트)"),
        h("div", { class: "field" }, h("label", {}, "이름"), title),
        h("div", { class: "field" }, h("label", {}, "초대할 사람"), emails),
        h("small", {}, "호스트의 에이전트는 이 공간 전용 폴더에서만 일하고, 호스트의 기억·USER.md·다른 대화·커넥터·컴퓨터 조작·브라우저는 쓰지 않습니다. ",
          "명령 실행 같은 작업은 호스트 설정과 관계없이 매번 호스트가 승인합니다. 호스트의 앱이 켜져 있어야 답하고, 꺼져 있던 동안 온 메시지는 다시 켜면 한 번에 답합니다."),
        h("div", { class: "row", style: "margin-top:8px" },
          h("button", { class: "btn primary", type: "button", onclick: (e) => create(e.target) }, "만들기")))),
    buttons: [{ label: "닫기", value: null }],
  });
  load();
}

/* 지금 연 방 대화가 바뀌면(다른 사람의 글·에이전트의 답·연결 상태) 화면 전체를 다시 그리지 않고 새 글만 붙인다
   (읽던 위치가 튀지 않게). 순서가 어긋나면 다시 연다. */
async function roomThreadChanged(id) {
  const version = S.chatViewVersion;
  const thread = await api().load_thread(id);
  if (!thread || id !== S.currentId || version !== S.chatViewVersion || !S.thread) return;
  const old = S.thread.messages || [];
  const same = old.every((m, i) => thread.messages[i] && thread.messages[i].id === m.id);
  if (!same) return openThread(id, false);
  const roomChanged = JSON.stringify(thread.room || {}) !== JSON.stringify(S.thread.room || {});
  S.thread = thread;
  for (const m of thread.messages.slice(old.length)) appendMessage(m);
  if (roomChanged) {
    const banner = $("#messages .room-banner"), next = roomBanner();
    if (banner && next) banner.replaceWith(next);
    renderThreadModel();
  }
}

(function hookRoomEvents() {
  const prev = window.onBackendEvent;
  window.onBackendEvent = (ev) => {
    if (ev && ev.type === "thread_changed" && ev.thread_id && ev.thread_id === S.currentId && S.thread && S.thread.room) {
      refreshThreads();
      roomThreadChanged(ev.thread_id);
      return;
    }
    if (ev && ev.type === "room_invited") {
      toast(`${ev.host}님이 공용 작업 공간 '${ev.title}'에 초대했습니다`);
      refreshThreads();
      return;
    }
    if (ev && ev.type === "room_run") {   // 호스트: 참가자의 메시지로 내 에이전트가 일하기 시작했다
      S.runningThreads.add(ev.thread_id);
      if (ev.thread_id === S.currentId) {
        S.busy = true;
        S.busyThread = ev.thread_id;
        S.status = "참가자의 메시지에 답하는 중...";
        openThread(S.currentId, false);
        updateSend();
      } else renderSidebar();
      return;
    }
    return prev && prev(ev);
  };
})();

/* app.js init()이 이 파일보다 먼저 회원 상태를 받았거나 방 대화를 열었으면 지금 맞춘다 */
if (typeof S !== "undefined") {
  if (S.member) window.roomsMemberChanged(S.member);
  else if (S.thread && S.thread.room) { renderMessages(); renderThreadModel(); }
}
