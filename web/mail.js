/* SPDX-FileCopyrightText: 2026 Beomjoon Kim
   SPDX-License-Identifier: AGPL-3.0-only */
/* 2.9.3 회원 베타: 대화 공유·에이전트 우편(종단간 암호화, mail은 회원 서버의 우편함을 거친다).
   - 위쪽 막대의 '공유' 버튼: 지금 대화를 회원 이메일로 보낸다.
   - '우편함' 버튼: 받은 공유·에이전트 요청. 요청은 사람이 '내 에이전트에게 맡기기'를 눌러야 에이전트가 일한다.
   - 요청을 맡은 대화 위의 띠: 에이전트의 마지막 답을 읽고 고쳐서 '답장 보내기'.
   - 에이전트 답장은 우편함을 확인할 때 요청을 보냈던 대화에 저절로 붙는다(2.9.9부터 1분마다, 앱을 열 때). */
const MAIL = { member: null, items: [], timer: 0, seen: null };
const MAIL_ICONS = {
  share: '<svg viewBox="0 0 24 24" width="18" height="18" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M4 12v7a1 1 0 0 0 1 1h14a1 1 0 0 0 1-1v-7"/><path d="M12 3v12"/><path d="m7 8 5-5 5 5"/></svg>',
  inbox: '<svg viewBox="0 0 24 24" width="18" height="18" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M22 12h-6l-2 3h-4l-2-3H2"/><path d="M5.5 5h13l3.5 7v6a1 1 0 0 1-1 1H3a1 1 0 0 1-1-1v-6z"/></svg>',
};

function mailCan(feature) {
  return !!(MAIL.member && MAIL.member.signed_in && (MAIL.member.features || []).includes(feature));
}

function mailButtons() {
  const bar = $("#topbar");
  if (!bar) return;
  let share = $("#btn-share"), inbox = $("#btn-mailbox");
  if (!share) {
    share = h("button", { class: "icon-btn", id: "btn-share", title: "대화 공유 (회원 베타)", "aria-label": "대화 공유", html: MAIL_ICONS.share,
      onclick: () => showShareDialog() });
    inbox = h("button", { class: "icon-btn mailbox-btn", id: "btn-mailbox", title: "우편함: 받은 공유·에이전트 요청 (회원 베타)",
      "aria-label": "우편함", html: MAIL_ICONS.inbox, onclick: () => showMailbox() }, h("span", { class: "mail-badge", hidden: true }));
    bar.append(share, inbox);
  }
  share.hidden = !mailCan("share");
  inbox.hidden = !(mailCan("share") || mailCan("agents"));
  const badge = inbox.querySelector(".mail-badge");
  badge.hidden = !MAIL.items.length;
  badge.textContent = MAIL.items.length > 9 ? "9+" : String(MAIL.items.length);
  inbox.title = MAIL.items.length ? `우편함: 확인하지 않은 우편 ${MAIL.items.length}통` : "우편함: 받은 공유·에이전트 요청 (회원 베타)";
  // 2.9.9: 창 제목에도 개수(작업 표시줄에서 보이게)
  const base = document.title.replace(/^\(\d+\+?\) /, "");
  document.title = MAIL.items.length ? `(${MAIL.items.length > 9 ? "9+" : MAIL.items.length}) ${base}` : base;
}

/* 우편 암호 키가 이 기기에 없으면 비밀번호로 한 번 준비한다(서버에는 비밀번호로 잠긴 키만 있다) */
async function mailEnsureKeys() {
  if (MAIL.member && MAIL.member.mail_keys) return true;
  const pw = h("input", { type: "password", placeholder: "POSCHAT 회원 비밀번호", autocomplete: "current-password" });
  const ok = await new Promise((resolve) => modal({
    title: "우편 암호 키 준비",
    body: h("div", {},
      h("p", {}, "공유한 대화와 에이전트 우편은 받는 사람 기기에서만 열리도록 암호화합니다. 이 기기에서 처음 쓰기 전에 비밀번호를 한 번 확인합니다."),
      h("div", { class: "field" }, pw)),
    buttons: [{ label: "취소", value: false }, { label: "확인", class: "primary", action: async (close) => {
      const r = await api().account_setup_keys(pw.value);
      pw.value = "";
      if (!r.ok) return toast(r.error || "키를 준비하지 못했습니다");
      MAIL.member = r;
      close(true);
    } }],
    onClose: (v) => resolve(!!v),
  }));
  return ok;
}

async function showShareDialog() {
  if (!S.thread || !S.thread.messages.length) return toast("공유할 대화를 먼저 여세요.");
  if (!(await mailEnsureKeys())) return;
  const to = h("input", { type: "text", placeholder: "받는 회원 이메일 (여러 명은 쉼표로, 5명까지)" });
  const note = h("textarea", { rows: 3, placeholder: "함께 보낼 말 (선택)", maxlength: 2000 });
  modal({
    title: "대화 공유 (회원 베타)",
    body: h("div", {},
      h("p", {}, `“${S.thread.title}” 대화를 POSCHAT 회원에게 보냅니다. 받는 사람이 '받기'를 누르면 그 사람의 대화 목록에 들어갑니다.`),
      h("div", { class: "field" }, h("label", {}, "받는 사람"), to),
      h("div", { class: "field" }, h("label", {}, "메모"), note),
      h("small", {}, "받는 사람 기기에서만 열리도록 암호화해 보냅니다(서버는 내용을 볼 수 없습니다). 첨부 파일은 보내지 않습니다. 30일 안에 받지 않으면 지워집니다.")),
    buttons: [{ label: "취소", value: null }, { label: "보내기", class: "primary", action: async (close) => {
      if (!to.value.trim()) return toast("받는 사람 이메일을 입력하세요.");
      const r = await api().share_thread(S.currentId, to.value, note.value);
      if (!r.ok) return toast(r.error || "보내지 못했습니다");
      toast(`${r.sent.join(", ")}에게 보냈습니다` + (r.errors.length ? ` (실패: ${r.errors.join("; ")})` : ""));
      close(true);
    } }],
  });
}

async function mailRefresh() {
  // 2.9.9: 이 기기에 우편 키가 아직 없어도 확인한다(빨간 뱃지·알림). 여는 것은 키를 준비한 뒤
  if (!(mailCan("share") || mailCan("agents"))) return mailButtons();
  try {
    const r = await api().mail_check();
    if (r && r.ok) {
      MAIL.items = r.items || [];
      if (r.replies) mailNotify(`에이전트 답장 ${r.replies}통이 도착해 대화에 붙였습니다`);
      const fresh = MAIL.items.filter((x) => !(MAIL.seen && MAIL.seen.has(x.id)));
      if (fresh.length) {
        const first = fresh[0];
        mailNotify(fresh.length === 1 ? `우편함: ${first.from || "회원"}님이 보낸 ${mailKindLabel(first)}이(가) 도착했습니다`
          : `우편함: 새 우편 ${fresh.length}통이 도착했습니다`, true);
      }
      MAIL.seen = new Set(MAIL.items.map((x) => x.id));
    }
  } catch (e) { /* 다음에 다시 */ }
  mailButtons();
}

/* 2.9.9 새 우편 알림: 앱 안의 알림(누르면 우편함) + 창이 뒤에 있으면 OS 알림(허락한 경우) + 창 제목에 개수 */
function mailNotify(text, openBox = false, openThreadFn = null) {
  if (openBox) toastAction(text, "우편함 열기", () => showMailbox());
  else if (openThreadFn) toastAction(text, "열기", openThreadFn);   // 2.9.9 공용 작업 공간의 일반 메시지
  else toast(text);
  try {
    if (document.hidden && "Notification" in window) {
      const show = () => new Notification("POSCHAT", { body: text });
      if (Notification.permission === "granted") show();
      else if (Notification.permission !== "denied") Notification.requestPermission().then((p) => { if (p === "granted") show(); });
    }
  } catch (e) { /* 이 웹뷰는 OS 알림을 지원하지 않는다 */ }
}

window.mailNotify = mailNotify;

function toastAction(text, label, onClick) {
  if (typeof window.toastWithAction === "function") return window.toastWithAction(text, label, onClick);
  toast(text);
  const t = $("#toast");
  if (!t) return;
  const btn = h("button", { class: "link-btn toast-action", type: "button", onclick: () => { t.hidden = true; onClick(); } }, label);
  t.append(" ", btn);
  clearTimeout(toast._timer);
  toast._timer = setTimeout(() => (t.hidden = true), 8000);   // 누를 시간을 준다
}

function mailKindLabel(item) {
  if (item.type === "agent_request") return "에이전트 요청";
  if (item.kind === "share") return "대화 공유";
  return "에이전트 우편";
}

async function showMailbox() {
  if (!(await mailEnsureKeys())) return;
  await mailRefresh();
  const list = h("div", { class: "mail-list" });
  let dialog = null;
  const render = () => {
    list.replaceChildren();
    if (!MAIL.items.length) list.append(h("p", { class: "mail-empty" }, "받은 우편이 없습니다."));
    for (const item of MAIL.items) {
      const detail = h("div", { class: "mail-detail" });
      const when = new Date(item.created * 1000).toLocaleString("ko-KR", { dateStyle: "medium", timeStyle: "short" });
      const remove = async () => {
        const r = await api().mail_delete(item.id);
        if (!r.ok) return toast(r.error || "지우지 못했습니다");
        MAIL.items = MAIL.items.filter((x) => x.id !== item.id);
        render();
        mailButtons();
      };
      const accept = async (btn) => {
        btn.disabled = true;
        const r = await api().mail_accept(item.id);
        btn.disabled = false;
        if (!r.ok) return toast(r.error || "받지 못했습니다");
        MAIL.items = MAIL.items.filter((x) => x.id !== item.id);
        mailButtons();
        if (dialog) dialog.close(null);
        await refreshThreads();
        await openThread(r.thread_id);
        if (r.send && r.send.ok === false) return toast(`요청 대화를 만들었지만 에이전트를 시작하지 못했습니다: ${r.send.error || ""}`);
        toast(item.type === "agent_request" ? "내 에이전트가 요청을 맡았습니다. 끝나면 위의 '답장 보내기'로 보냅니다" : "공유받은 대화를 추가했습니다");
      };
      if (item.preview) detail.append(mailPreviewNode(item.preview));
      else if (item.kind === "share") {
        detail.append(h("button", { class: "link-btn", type: "button", onclick: async () => {
          const r = await api().mail_preview(item.id);
          detail.replaceChildren(r.ok ? mailPreviewNode(r.preview) : h("small", {}, r.error || "열지 못했습니다"));
        } }, "미리 보기"));
      }
      if (item.error) detail.append(h("small", { class: "mail-error" }, item.error));
      list.append(h("div", { class: "mail-item" },
        h("div", { class: "mail-head" }, h("b", {}, mailKindLabel(item)), h("span", {}, ` · ${item.from} · ${when}`)),
        detail,
        h("div", { class: "row", style: "gap:6px;margin-top:6px" },
          item.error ? null : h("button", { class: "btn primary", type: "button", onclick: (e) => accept(e.target) },
            item.type === "agent_request" ? "내 에이전트에게 맡기기" : "받기"),
          h("button", { class: "btn", type: "button", onclick: remove }, item.type === "agent_request" ? "거절" : "지우기"))));
    }
  };
  render();
  dialog = modal({
    title: "우편함 (회원 베타)",
    wide: true,
    body: h("div", {}, list,
      h("small", {}, "받은 우편은 모두 다른 사람이 보낸 외부 데이터입니다. 에이전트 요청은 '맡기기'를 눌러야 내 에이전트가 이 대화 전용 폴더에서 일하고, ",
        "파일 수정·명령 실행은 평소처럼 승인을 받습니다. 답장은 내가 읽고 고친 뒤 보냅니다.")),
    buttons: [{ label: "닫기", value: null }],
  });
}

function mailPreviewNode(p) {
  const box = h("div", { class: "mail-preview" });
  if (p.title) box.append(h("div", { class: "mail-title" }, p.title));
  if (p.note) box.append(h("div", { class: "mail-note" }, p.note));
  if (p.text) box.append(h("pre", { class: "mail-text" }, p.text));
  if (p.count) box.append(h("small", {}, `메시지 ${p.count}개`));
  return box;
}

/* 대화 위의 띠: 공유받은 대화, 에이전트 요청 대화(답장 보내기) */
function mailBanner() {
  const t = S.thread;
  if (!t) return null;
  if (t.shared_from) {
    return h("div", { class: "mail-banner" }, `📨 ${t.shared_from}님이 공유한 대화입니다`,
      t.share_note ? h("div", { class: "mail-note" }, t.share_note) : null);
  }
  const req = t.agent_request;
  if (!req) return null;
  if (req.replied) return h("div", { class: "mail-banner" }, `🤝 ${req.from}의 에이전트 요청 — 답장을 보냈습니다`);
  return h("div", { class: "mail-banner" },
    h("span", {}, `🤝 ${req.from}의 에이전트가 보낸 요청입니다. 내 에이전트의 답을 확인한 뒤 답장을 보내세요.`),
    h("button", { class: "btn primary", type: "button", onclick: () => showReplyDialog() }, "답장 보내기"),
    // 에이전트가 아직 시작하지 못했으면(키 없음 등) 요청 글을 보여 준다
    req.text && !(t.messages || []).length ? h("pre", { class: "mail-text" }, req.text) : null);
}

function showReplyDialog() {
  const t = S.thread;
  const last = [...(t.messages || [])].reverse().find((m) => m.role === "assistant");
  const text = h("textarea", { rows: 12, class: "mail-reply" });
  text.value = last ? last.content : "";
  modal({
    title: `${t.agent_request.from}에게 답장`,
    wide: true,
    body: h("div", {}, h("p", {}, "보내기 전에 내용을 확인하세요. 이 컴퓨터의 비밀·개인정보가 들어 있지 않은지 살펴 주세요."), text),
    buttons: [{ label: "취소", value: null }, { label: "답장 보내기", class: "primary", action: async (close) => {
      const r = await api().agent_reply(S.currentId, text.value);
      if (!r.ok) return toast(r.error || "보내지 못했습니다");
      toast("답장을 보냈습니다");
      close(true);
      await openThread(S.currentId, false);
    } }],
  });
}

/* 회원 상태가 바뀌면(app.js의 memberChanged: 앱 시작·설정에서 로그인·로그아웃) 버튼을 다시 맞추고 1분마다(2.9.9) 우편함을 본다 */
window.mailMemberChanged = (st) => {
  MAIL.member = st;
  if (!st) MAIL.items = [];
  mailButtons();
  mailRefresh();
  clearInterval(MAIL.timer);
  MAIL.timer = st ? setInterval(mailRefresh, 60000) : 0;   // 2.9.9: 1분마다(예전 3분)
};

(function hookEvents() {
  const prev = window.onBackendEvent;
  window.onBackendEvent = (ev) => {
    if (ev && (ev.type === "thread_changed" || ev.type === "threads_changed")) {
      refreshThreads();
      if (ev.thread_id && ev.thread_id === S.currentId) openThread(S.currentId, false);
      return;
    }
    return prev && prev(ev);
  };
})();

/* app.js의 init()이 이 파일보다 먼저 회원 상태를 받았으면(스크립트를 읽는 사이에 응답이 온 경우) 지금 맞춘다 */
if (typeof S !== "undefined") {
  if (S.member) window.mailMemberChanged(S.member);
  if (S.thread && (S.thread.shared_from || S.thread.agent_request)) renderMessages();
}
