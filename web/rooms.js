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

/* 2.9.11: 사이드바의 공용 작업 공간 패널 — 대화 목록과 섞지 않고 따로 보인다(사용자 요청).
   회원 베타를 쓸 수 있거나 이 PC에 공간 대화가 남아 있으면(닫힌 공간의 지난 기록 포함) 보인다. app.js renderSidebar가 부른다. */
window.renderRoomPanel = () => {
  const panel = $("#room-panel");
  if (!panel) return;
  const rooms = (S.threads || []).filter((t) => t.room);
  panel.hidden = !(roomsCan() || rooms.length);
  if (panel.hidden) return panel.replaceChildren();
  const keep = panel.querySelector(".room-panel-list")?.scrollTop || 0;
  const list = h("div", { class: "room-panel-list" },
    rooms.length ? rooms.map((t) => threadItem(t))
      : h("small", { class: "room-panel-empty" }, "아직 공간이 없습니다. +로 만들거나 초대를 기다리세요."));
  panel.replaceChildren(
    h("div", { class: "room-panel-head" },
      h("span", { class: "room-panel-title", html: ROOM_ICON }),
      h("span", { class: "room-panel-label" }, "공용 작업 공간"),
      roomsCan() ? h("button", { class: "icon-btn", type: "button", id: "room-panel-manage", title: "공용 작업 공간 만들기·관리",
        "aria-label": "공용 작업 공간 만들기·관리", html: ICONS.plus, onclick: () => showRooms() }) : null),
    list);
  list.scrollTop = keep;
};

window.roomsMemberChanged = async (st) => {
  roomsButton();
  renderRoomPanel();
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
  const host = room.role === "host" ? "내가 호스트" : `호스트 ${room.host}`;
  // 2.9.8: 버튼은 왼쪽에 '관리' 옆으로 모은다(공유 드라이브가 오른쪽 끝으로 밀려나지 않게)
  return h("div", { class: "mail-banner room-banner" },
    h("span", { class: "room-banner-title" }, `👥 공용 작업 공간 · ${host} · 참가자 ${others.length}명`),
    h("div", { class: "room-banner-actions" },
      h("button", { class: "btn", type: "button", id: "room-manage", onclick: () => showRooms(room.id) }, "관리"),
      h("button", { class: "btn", type: "button", id: "room-auto", title: "@로 불렀을 때 자동 응답, 파일·키워드·AI 판단 자동화(POSTECH GenAI 크레딧으로만)",
        onclick: () => showRoomAuto() }, "⚙ 자동화"),
      window.driveToggle ? h("button", { class: "btn", type: "button", id: "room-drive", title: "모두가 함께 쓰는 파일(오른쪽 패널)",
        onclick: () => driveToggle(!DRIVE.open) }, "📁 공유 드라이브") : null),
    h("small", { class: "mail-note" },
      "내 메시지는 내 에이전트가 내가 고른 대화 모델(내 API 키 또는 내 ChatGPT 요금제)로 답하고, 다른 사람의 메시지는 그 사람의 에이전트가 답합니다. "
      + "파일은 오른쪽 공유 드라이브에 모이고, 누가 바꾸든 모두에게 같게 보입니다(파일당 10MB). 에이전트는 이 드라이브에서만 일하고 "
      + "내 기억·다른 대화·커넥터는 쓰지 않으며, 명령 실행은 매번 내가 승인합니다."));
};

/* 2.9.11 공용 작업 공간의 에이전트끼리 소통·자동화(room_auto.py). 설정은 이 PC의 내 것만, 언제나 POSTECH GenAI(내 크레딧)로만 일한다 */
const ROOM_TRIGGERS = [["file", "파일이 들어오면"], ["keyword", "메시지에 키워드가 있으면"], ["smart", "AI가 메시지를 보고 판단해 맞으면"]];

async function showRoomAuto() {
  const id = S.currentId;
  const r = await api().room_auto_get(id);
  if (!r.ok) return toast(r.error || "불러오지 못했습니다");
  const st = r.auto;
  const handle = "@" + String(st.me || "").split("@")[0];
  const respond = h("input", { type: "checkbox", id: "room-auto-respond" });
  respond.checked = !!st.respond;
  const cap = h("input", { type: "number", min: 1, max: 200, value: st.cap, style: "width:80px", "aria-label": "하루 상한" });
  const rulesBox = h("div", { class: "room-rules" });
  const rules = (st.rules || []).map((x) => ({ ...x, keywords: (x.keywords || []).join(", ") }));
  const draw = () => {
    rulesBox.replaceChildren(...rules.map((rule, i) => {
      const trig = h("select", { "aria-label": "계기", onchange: (e) => { rule.trigger = e.target.value; draw(); } },
        ...ROOM_TRIGGERS.map(([v, t]) => h("option", { value: v }, t)));
      trig.value = rule.trigger;
      const field = (key, ph, multi) => {
        const el = h(multi ? "textarea" : "input", { placeholder: ph, rows: multi ? 2 : undefined, "aria-label": ph,
          oninput: (e) => { rule[key] = e.target.value; } });
        el.value = rule[key] || "";
        return el;
      };
      const on = h("input", { type: "checkbox", onchange: (e) => { rule.enabled = e.target.checked; } });
      on.checked = rule.enabled !== false;
      return h("div", { class: "po-card room-rule" },
        h("div", { class: "row", style: "gap:6px;align-items:center" }, h("label", {}, on, " 켜기"), field("name", "이름 (예: 새 데이터 요약)"),
          h("button", { class: "btn danger", type: "button", onclick: () => { rules.splice(i, 1); draw(); } }, "지우기")),
        h("div", { class: "row", style: "gap:6px;align-items:center;margin-top:6px" }, trig,
          rule.trigger === "file" ? field("folder", "공유 드라이브 폴더 (비우면 전체)")
            : rule.trigger === "keyword" ? field("keywords", "키워드 (쉼표로 여러 개, 예: #정리, 요약해)")
              : field("condition", "조건 (예: 실험 결과나 수치가 올라왔을 때)")),
        field("instruction", "할 일 (예: 올라온 CSV를 요약해 표로 정리하고 결과/ 폴더에 저장)", true));
    }));
  };
  draw();
  const left = h("small", { class: "muted" }, `오늘 남은 자동 실행 ${st.remaining}번 · AI 판단 ${st.judges_left}번`);
  modal({
    title: "공용 작업 공간 자동화 (회원 베타)",
    wide: true,
    body: h("div", { class: "room-auto" },
      h("p", {}, "내 에이전트가 이 공간에서 스스로 움직이는 조건을 정합니다. 언제나 ", h("b", {}, "내 PC에서 내 크레딧으로만"),
        " 일하고, 바꾸면 참가자에게 무엇을 켰는지 알립니다."),
      h("p", { class: "po-card", id: "room-auto-engine", role: "status" }, st.blocked || st.gen_only,
        st.gen_model ? h("small", { class: "muted", style: "display:block" }, `자동화가 쓰는 모델: POSTECH GenAI · ${st.gen_model}`) : null),
      h("label", { class: "row", style: "gap:6px;align-items:center" }, respond,
        h("span", {}, `누가 ${handle}로 부르면 내 에이전트가 자동으로 답하기 (꺼 두면 알림만)`)),
      h("div", { class: "row", style: "gap:6px;align-items:center;margin:8px 0" }, h("span", {}, "하루 자동 실행 상한"), cap,
        h("small", { class: "muted" }, `에이전트끼리 부르는 답은 ${st.max_depth}단계까지`)),
      h("b", {}, "자동화"),
      h("small", { class: "muted", style: "display:block" }, "다른 참가자가 파일을 올리거나 메시지를 보낼 때 정해 둔 일을 합니다. AI 판단은 메시지마다 내 모델에 짧게 묻습니다."),
      rulesBox,
      h("button", { class: "btn", type: "button", style: "margin-top:6px",
        onclick: () => { rules.push({ trigger: "file", enabled: true, name: "", folder: "", keywords: "", condition: "", instruction: "" }); draw(); } },
        "+ 자동화 추가"),
      h("div", { style: "margin-top:8px" }, left)),
    buttons: [{ label: "취소", value: null }, { label: "저장", class: "primary", action: async (close) => {
      const res = await api().room_auto_save(id, { respond: respond.checked, cap: Number(cap.value), rules });
      if (!res.ok) return toast(res.error || "저장하지 못했습니다");
      toast("자동화 설정을 저장했습니다");
      close(true);
    } }],
  });
}
window.showRoomAuto = showRoomAuto;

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
      if (isHost) {
        const invite = h("input", { type: "text", placeholder: "초대할 회원 이메일 (쉼표로 여러 명)", class: "room-invite" });
        actions.append(invite, h("small", { class: "muted room-history-note" }, "새 참가자도 지난 대화와 공유 드라이브 파일을 볼 수 있습니다."),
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
          h("span", {}, isHost ? " · 내가 호스트" : ` · 호스트 ${room.host}`),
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
      h("p", {}, "여러 사람이 단체 채팅방처럼 에이전트와 함께 일합니다. 각자 보낸 메시지는 각자의 에이전트가 자기 API 키(자기 크레딧)로 답하고, ",
        "답과 파일은 모두에게 보입니다. 메시지와 파일은 참가자 기기에서만 열리도록 암호화합니다."),
      list,
      h("details", { class: "room-create", open: !ROOMS.list.length },
        h("summary", {}, "새 공용 작업 공간 만들기 (내가 호스트)"),
        h("div", { class: "field" }, h("label", {}, "이름"), title),
        h("div", { class: "field" }, h("label", {}, "초대할 사람"), emails),
        h("small", {}, "호스트는 초대·내보내기·닫기를 맡습니다. 에이전트는 각자의 PC에서 이 공간 폴더에서만 일하고, 기억·USER.md·다른 대화·커넥터·컴퓨터 조작·브라우저는 쓰지 않습니다. ",
          "명령 실행 같은 작업은 설정과 관계없이 매번 메시지를 보낸 사람이 승인합니다. ",
          "나중에 초대한 사람도 지난 대화(최근 30일·2000개까지)와 공유 드라이브 파일을 볼 수 있습니다."),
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
    if (ev && ev.type === "room_chat") {   // 2.9.9 다른 참가자의 일반 메시지: 보고 있지 않으면 알린다
      if (ev.thread_id !== S.currentId || document.hidden) {
        const text = `${ev.from} (${ev.title}): ${ev.text}`;
        if (window.mailNotify) mailNotify(text, false, () => openThread(ev.thread_id));
        else toast(text);
      }
      refreshThreads();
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
