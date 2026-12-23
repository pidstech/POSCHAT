/* SPDX-FileCopyrightText: 2026 Beomjoon Kim
   SPDX-License-Identifier: AGPL-3.0-only
   2.9.7 ChatGPT 요금제로 쓰기(OpenAI 'Sign in with ChatGPT').
   - 설정의 'ChatGPT 요금제' 칸: 'ChatGPT로 계속하기'(브라우저로 OpenAI 로그인), 로그아웃, 모델 목록.
   - 2.9.8: 로그인하면 어느 이용 방식에서든 입력란의 대화 모델 목록 아래에 ChatGPT 요금제 모델이 함께 보인다
     (고른 대화만 요금제로). 로그인 전에는 그 자리에 'ChatGPT로 로그인…'.
   - 처음 쓸 때 한 번: 'ChatGPT 요금제를 쓰고 있습니다' 안내.
   - 입력란 아래: 'ChatGPT 요금제 사용 중 · 사용량 관리'.
   - 한도에 도달하면: '사용 한도에 도달했습니다'와 '사용량 관리'(chatgpt.com/settings/usage).
   토큰은 Python(chatgpt_auth.py)만 갖고 화면에는 오지 않는다. POSCHAT은 이 기능에 돈을 받지 않는다. */

const GPT = { pending: false, box: null, fromPicker: false };
window.GPT = GPT;

/* 로그인 시작(설정 칸의 버튼·대화 모델 목록의 'ChatGPT로 로그인…' 모두) */
async function chatgptStartLogin(fromPicker = true) {
  if (GPT.pending) return toast("브라우저에서 ChatGPT 로그인을 마치세요");
  GPT.pending = true;
  GPT.fromPicker = fromPicker;
  if (GPT.box) GPT.box.draw();
  if (typeof renderThreadModel === "function") renderThreadModel();
  const r = await api().chatgpt_login();
  if (!r.ok) {
    GPT.pending = false;
    if (GPT.box) GPT.box.draw();
    if (typeof renderThreadModel === "function") renderThreadModel();
    return toast(r.error || "로그인을 시작하지 못했습니다");
  }
  toast("브라우저에서 ChatGPT 로그인을 마치세요");
}

function chatgptState() {
  return (S.config && S.config.chatgpt) || { signed_in: false };
}

/* 설정 창의 'ChatGPT 요금제' 칸. onModels(models)로 모델 목록이 바뀐 것을 알린다 */
function chatgptSettingsBox(modelSelect, onModels) {
  const status = h("div", { class: "gpt-status" });
  const login = h("button", { class: "btn primary gpt-continue", type: "button", id: "chatgpt-continue" });
  const logout = h("button", { class: "btn", type: "button", id: "chatgpt-logout" }, "로그아웃");
  const load = h("button", { class: "btn", type: "button", id: "chatgpt-load", style: "margin-top:8px" }, "모델 목록 불러오기");
  const usage = h("a", { href: "#", class: "gpt-usage-link", onclick: (e) => { e.preventDefault(); api().chatgpt_manage_usage(); } },
    "ChatGPT 사용량 관리");
  login.append("ChatGPT로 계속하기");   // OpenAI 로고는 허락된 자산만 쓸 수 있어 글자만

  const draw = () => {
    const st = chatgptState();
    status.replaceChildren(st.signed_in
      ? h("span", {}, "✓ 로그인됨", st.email ? ` — ${st.email}` : "")
      : h("span", { class: "muted" }, GPT.pending ? "브라우저에서 로그인을 마치세요…" : "로그인하지 않았습니다."));
    login.hidden = !!st.signed_in;
    login.disabled = GPT.pending;
    logout.hidden = !st.signed_in;
    load.hidden = !st.signed_in;
  };
  login.addEventListener("click", () => chatgptStartLogin(false));
  logout.addEventListener("click", async () => {
    logout.disabled = true;
    const r = await api().chatgpt_logout();
    logout.disabled = false;
    if (r.warning) toast(r.warning); else toast("ChatGPT에서 로그아웃했습니다");
    applyState(await api().get_state());
    draw();
    if (typeof renderThreadModel === "function") renderThreadModel();
  });
  load.addEventListener("click", async () => {
    load.disabled = true;
    try {
      const r = await api().refresh_models({ api_mode: "chatgpt" });
      if (r.ok === false) return toast(r.error);
      onModels(r.models);
      toast(`이 계정의 요금제로 쓸 수 있는 모델 ${r.models.length}개를 받았습니다`);
    } finally {
      load.disabled = false;
    }
  });
  GPT.box = { draw };
  draw();
  const box = h("div", { id: "chatgpt-box" },
    h("div", { class: "field" }, h("label", {}, "내 ChatGPT 요금제 쓰기"),
      h("div", { class: "row", style: "gap:8px;align-items:center;flex-wrap:wrap" }, login, logout, status),
      h("small", {},
        "API 키 없이 ChatGPT(Plus·Pro 등) 계정으로 로그인해, 그 요금제의 사용량으로 GPT 모델을 씁니다. ",
        "로그인하면 입력란의 대화 모델 목록에 ChatGPT 요금제 모델이 함께 보이고, 고른 대화만 요금제로 답합니다. ",
        "요금제 사용량에서 차감되며 POSCHAT은 따로 돈을 받지 않습니다. 로그인 정보(토큰)는 이 PC의 보안 저장소에만 두고 ",
        "PIDS Tech. 서버로 보내지 않습니다. ", usage, h("br"),
        "공용 작업 공간에서 내가 보낸 메시지도 ChatGPT 요금제 모델로 답할 수 있습니다. 다른 회원이 보낸 에이전트 요청은 ",
        "ChatGPT 요금제로 처리하지 않습니다(OpenAI 약관). Plus 요금제는 다른 앱과 함께 5시간 사용 한도를 나눠 씁니다.")),
    h("div", { class: "field gpt-model-field" }, h("label", {}, "기본 모델"), modelSelect, load,
      h("small", {}, "계정마다 쓸 수 있는 모델이 다릅니다. 로그인하면 목록을 받아 옵니다.")),
  );
  if (S.chatgptSupported === false) box.hidden = true;
  return box;
}

/* 입력란 아래의 'ChatGPT 요금제 사용 중' 표시(이 대화가 요금제로 답할 때) */
function renderChatgptBadge() {
  let badge = $("#chatgpt-badge");
  const model = String((S.thread && S.thread.model) || "");
  const picked = ($("#thread-model") || {}).value || "";
  const on = !!S.thread && (S.config.api_mode === "chatgpt" ? !model.startsWith("local:") && model !== "auto"
    : picked.startsWith("chatgpt:"));
  if (!on) { if (badge) badge.hidden = true; return; }
  if (!badge) {
    const slot = $("#chatgpt-badge-slot");
    if (!slot) return;
    badge = h("span", { id: "chatgpt-badge", class: "chatgpt-badge", title: "이 대화는 내 ChatGPT 요금제의 사용량으로 답합니다" },
      "ChatGPT 요금제 사용 중 · ",
      h("a", { href: "#", onclick: (e) => { e.preventDefault(); api().chatgpt_manage_usage(); } }, "사용량 관리"));
    slot.append(badge);
  }
  badge.hidden = false;
  if (chatgptState().signed_in && !chatgptState().welcomed) chatgptWelcome();
}

let gptWelcomeShown = false;
function chatgptWelcome() {
  if (gptWelcomeShown) return;
  gptWelcomeShown = true;
  modal({
    title: "ChatGPT 요금제를 쓰고 있습니다",
    body: h("div", {},
      h("p", {}, "POSCHAT에서 보내는 요청은 로그인한 ChatGPT 계정의 요금제 사용량으로 처리됩니다. ",
        "사용량은 ChatGPT 설정 → 사용량에서 확인하고 관리할 수 있습니다."),
      h("p", { class: "muted" }, "POSCHAT은 이 기능에 돈을 받지 않습니다. 언제든 입력란의 대화 모델을 바꾸거나 설정에서 로그아웃할 수 있습니다.")),
    buttons: [
      { label: "사용량 관리", value: null, action: (close) => { api().chatgpt_manage_usage(); close(null); } },
      { label: "확인", class: "primary", value: true },
    ],
    onClose: () => {
      api().chatgpt_welcomed();
      if (S.config.chatgpt) S.config.chatgpt.welcomed = true;
    },
  });
}

/* 한도 도달(429): 사용량 관리가 주 버튼 */
function chatgptLimit() {
  modal({
    title: "사용 한도에 도달했습니다",
    body: h("p", {}, "ChatGPT 요금제의 사용 한도에 도달했습니다. 사용량을 확인하거나 한도가 풀린 뒤 다시 보내세요. ",
      "급하면 입력란의 대화 모델을 다른 모델로 바꿔 계속할 수 있습니다."),
    buttons: [
      { label: "닫기", value: null },
      { label: "사용량 관리", class: "primary", action: (close) => { api().chatgpt_manage_usage(); close(true); } },
    ],
  });
}

/* 백엔드 이벤트: 로그인 결과(chatgpt), 한도 오류 메시지 */
async function chatgptEvent(ev) {
  if (ev.type === "chatgpt") {
    GPT.pending = false;
    const fromPicker = GPT.fromPicker;
    GPT.fromPicker = false;
    applyState(await api().get_state());
    if (GPT.box) GPT.box.draw();
    if (ev.ok) toast(`ChatGPT에 로그인했습니다${ev.email ? ` (${ev.email})` : ""}`);
    else toast(ev.error || "ChatGPT에 로그인하지 못했습니다");
    if (window.chatgptModelsChanged) chatgptModelsChanged();
    // 대화 모델 목록에서 로그인했으면 그 대화를 첫 ChatGPT 요금제 모델로 바꾼다
    const first = (S.chatgptOverlay || [])[0];
    if (ev.ok && fromPicker && first && S.thread) {
      const t = await api().set_thread_model(S.thread.id, first.id);
      if (t && t.ok !== false) S.thread = t;
    }
    if (typeof renderThreadModel === "function") renderThreadModel();
    return;
  }
  if (ev.type === "message" && ev.message && ev.message.role === "error" && ev.message.plan_limit
      && ev.thread_id === S.currentId) chatgptLimit();
}

window.chatgptStartLogin = chatgptStartLogin;
