// SPDX-FileCopyrightText: 2026 Beomjoon Kim
// SPDX-License-Identifier: AGPL-3.0-only
/* 휴대폰 연결(2.7) — PC 쪽 화면: 켜기·QR 코드·연결 허락·연결된 기기(remote_api.py). */

const PHONE = { modal: null, timer: 0 };

function phoneAgo(ts) {
  if (!ts) return "";
  const s = Math.max(0, Date.now() / 1000 - ts);
  return s < 120 ? "방금" : s < 7200 ? `${Math.round(s / 60)}분 전` : s < 172800 ? `${Math.round(s / 3600)}시간 전` : `${Math.round(s / 86400)}일 전`;
}

function phoneBody(st) {
  const toggle = h("input", { type: "checkbox", style: "width:auto;margin:0 8px 0 0" });
  toggle.checked = !!st.enabled;
  toggle.addEventListener("change", async () => phoneRender(await api().remote_set_enabled(toggle.checked)));
  const parts = [
    h("p", { class: "muted" }, "같은 와이파이에 연결된 휴대폰의 브라우저로 이 PC의 POSCHAT을 씁니다. 대화·에이전트·컴퓨터 조작이 이 PC에서 실행되고, 휴대폰으로 지시하고 결과를 봅니다."),
    h("label", { style: "display:flex;align-items:center;cursor:pointer;margin:8px 0" }, toggle, "휴대폰 연결 켜기"),
  ];
  if (st.error) parts.push(h("p", { class: "error" }, st.error));
  if (st.running) {
    if (st.url) {
      parts.push(h("div", { class: "phone-qr", html: st.qr || "" }),
        h("p", { style: "text-align:center" }, "휴대폰 카메라로 QR 코드를 찍으세요. 그다음 이 PC에 뜨는 '허락'을 누르면 연결됩니다."),
        h("small", { class: "muted block", style: "text-align:center" }, `주소: http://${st.addresses[0]}:${st.port} · QR은 ${Math.ceil(st.code_expires / 60)}분 동안, 한 번만 쓸 수 있습니다`),
        h("div", { style: "text-align:center;margin:6px 0" }, h("button", { onclick: async () => phoneRender(await api().remote_new_code()) }, "새 QR 코드")));
    } else {
      parts.push(h("p", { class: "error" }, "이 PC의 와이파이(사설망) 주소를 찾지 못했습니다. 와이파이에 연결돼 있는지 확인하세요."));
    }
  }
  if (st.devices.length) {
    parts.push(h("h4", {}, "연결된 기기"), h("ul", { class: "phone-devices" }, ...st.devices.map((d) =>
      h("li", {}, h("span", {}, d.name || "휴대폰", h("small", { class: "muted" }, ` · 마지막 사용 ${phoneAgo(d.last_seen)}`)),
        h("button", { onclick: async () => phoneRender(await api().remote_forget(d.id)) }, "연결 끊기")))));
  }
  parts.push(h("small", { class: "muted block", style: "margin-top:10px" },
    "보안: 이 PC가 허락한 휴대폰만 쓸 수 있고, 휴대폰에서는 키·설정·파일 창·코드·터미널을 쓸 수 없습니다. 같은 와이파이 안에서는 암호화 없이(HTTP) 오가므로 카페·공용 와이파이에서는 켜지 마세요. 학교·회사 와이파이는 기기끼리 연결을 막아 두기도 합니다."));
  return h("div", { class: "phone-connect" }, ...parts);
}

function phoneRender(st) {
  if (!PHONE.modal || !st) return;
  PHONE.modal.replaceChildren(phoneBody(st));
}

async function showPhoneConnect() {
  const st = await api().remote_state();
  PHONE.modal = h("div", {});
  modal({ title: "휴대폰 연결", body: PHONE.modal, buttons: [{ label: "닫기", value: null }],
    onClose: () => { PHONE.modal = null; clearInterval(PHONE.timer); } });
  phoneRender(st);
  clearInterval(PHONE.timer);
  PHONE.timer = setInterval(async () => { if (PHONE.modal) phoneRender(await api().remote_state()); }, 15000);
}

async function phoneEvent(ev) {
  if (ev.kind !== "pair_request") return;
  const ok = await new Promise((resolve) => modal({
    title: "휴대폰 연결 허락",
    body: h("div", { class: "phone-approve" },
      h("p", {}, h("b", {}, ev.name), ` (${ev.ip})이(가) 이 PC의 POSCHAT에 연결하려고 합니다.`),
      h("p", {}, "방금 QR 코드를 찍은 내 휴대폰이 맞으면 허락하세요. 허락하면 그 휴대폰에서 대화와 에이전트(컴퓨터 조작 포함)를 쓸 수 있습니다.")),
    buttons: [{ label: "거절", value: false }, { label: "허락", class: "primary", value: true }],
    onClose: (v) => resolve(v === true),
  }));
  const st = await api().remote_approve(ev.id, !!ok);
  if (st.ok === false) return toast(st.error);
  if (ok) toast("휴대폰을 연결했습니다");
  phoneRender(st);
}

$("#btn-phone").addEventListener("click", showPhoneConnect);
window.phoneEvent = phoneEvent;
window.showPhoneConnect = showPhoneConnect;
