// SPDX-FileCopyrightText: 2026 Beomjoon Kim
// SPDX-License-Identifier: AGPL-3.0-only
/* 음성 입출력(2.6): 입력창의 마이크(말 → 글, 이 PC의 음성 인식)와 답변 읽어 주기(OS 음성, 이 PC 안의 음성만).
   - 마이크: 누르면 듣고, 말을 마치면 저절로 끝나 입력창에 글이 들어간다. '말한 뒤 바로 보내기'를 켜면 바로 보낸다.
   - 읽어 주기: 스피커 버튼을 켜면 새 답변을 읽는다. 답변마다 '소리로 읽기' 버튼도 있다.
     온라인 음성(글을 음성 회사 서버로 보냄)은 쓰지 않는다(localService인 음성만). 이 PC에 음성이 없으면 버튼을 숨긴다. */

const VOICE = { available: false, listening: false, options: { read: false, autosend: false }, base: "", waitModel: null,
  speaking: null };

function voiceCanSpeak() {
  return !!(window.speechSynthesis && voicePick());
}

function voicePick() {
  if (!window.speechSynthesis) return null;
  const voices = speechSynthesis.getVoices().filter((v) => v.localService !== false);
  return voices.find((v) => /^ko/i.test(v.lang)) || null;
}

/* 마크다운을 읽기 좋은 글로: 코드 블록·수식·주소는 빼고, 표시 기호는 지운다 */
function voicePlain(md) {
  return String(md || "")
    .replace(/```[\s\S]*?```/g, " (코드 생략) ")
    .replace(/\\\[[\s\S]*?\\\]|\$\$[\s\S]*?\$\$/g, " (수식 생략) ")
    .replace(/\\\(([\s\S]*?)\\\)/g, "$1")
    .replace(/!\[[^\]]*\]\([^)]*\)/g, "")
    .replace(/\[([^\]]+)\]\([^)]*\)/g, "$1")
    .replace(/https?:\/\/\S+/g, "")
    .replace(/`([^`]+)`/g, "$1")
    .replace(/^\s{0,3}(#{1,6}|>|[-*+]|\d+\.)\s+/gm, "")
    .replace(/[*_~|]+/g, " ")
    .replace(/\s+/g, " ")
    .trim()
    .slice(0, 4000);
}

/* 긴 글을 문장 묶음으로 나눠 읽는다(긴 발화 하나는 중간에 끊기는 브라우저가 있다) */
function voiceSpeak(text, toggle) {
  if (!window.speechSynthesis) return;
  const voice = voicePick();
  if (!voice) return toast("이 PC에 한국어 음성이 없어 읽을 수 없습니다.");
  if (toggle && speechSynthesis.speaking) { speechSynthesis.cancel(); return; }
  speechSynthesis.cancel();
  const plain = voicePlain(text);
  if (!plain) return;
  const parts = plain.match(/[^.!?。…\n]+[.!?。…]*\s*/g) || [plain];
  const chunks = [];
  for (const p of parts) {
    if (chunks.length && (chunks[chunks.length - 1] + p).length < 220) chunks[chunks.length - 1] += p;
    else chunks.push(p);
  }
  for (const c of chunks) {
    const u = new SpeechSynthesisUtterance(c);
    u.voice = voice;
    u.lang = voice.lang;
    u.rate = 1.05;
    speechSynthesis.speak(u);
  }
}

function voiceStopSpeaking() {
  if (window.speechSynthesis) speechSynthesis.cancel();
}

function voiceAutoRead(content) {
  if (VOICE.options.read && voiceCanSpeak()) voiceSpeak(content);
}

function renderVoiceButtons() {
  const mic = $("#btn-mic");
  const speak = $("#btn-speak");
  mic.hidden = !VOICE.available;
  mic.classList.toggle("listening", VOICE.listening);
  mic.setAttribute("aria-pressed", String(VOICE.listening));
  mic.title = VOICE.listening ? "듣는 중 — 누르면 끝" : "음성으로 입력 (말을 마치면 저절로 끝납니다)";
  speak.hidden = !voiceCanSpeak();
  speak.setAttribute("aria-pressed", String(!!VOICE.options.read));
  speak.title = VOICE.options.read ? "답변 읽어 주기 켜짐 — 누르면 끔" : "답변 읽어 주기 (켜면 새 답변을 소리로 읽습니다)";
}

async function voiceToggleMic() {
  if (VOICE.listening) return api().voice_stop();
  voiceStopSpeaking();
  const input = $("#input");
  VOICE.base = input.value.trim();
  const r = await api().voice_start();
  if (r.ok === false) {
    if (r.need_model) return voiceOfferModel(r);
    return toast(r.error);
  }
  VOICE.listening = true;
  input.placeholder = "듣는 중… 말을 마치면 저절로 끝납니다";
  renderVoiceButtons();
}

function voiceOfferModel(r) {
  modal({
    title: "음성 입력 준비",
    body: h("div", {}, h("p", {}, `음성을 글로 바꾸는 모델(${r.model_label})을 이 PC에 한 번 받아야 합니다.`),
      h("small", { class: "muted block" }, "PO노트와 같은 모델입니다. 음성은 이 PC 밖으로 나가지 않습니다.")),
    buttons: [
      { label: "취소", value: null },
      { label: "받기", class: "primary", action: async (close) => {
        const d = await api().po_download_model(r.model);
        if (d.ok === false) return toast(d.error);
        VOICE.waitModel = r.model;
        toast("음성 인식 모델을 받는 중입니다. 끝나면 바로 들을 수 있습니다.");
        close();
      } },
    ],
  });
}

/* PO노트 모델 받기 이벤트: 음성 입력이 기다리던 모델이면 받은 뒤 바로 듣기 시작 */
function voicePoEvent(ev) {
  if (!VOICE.waitModel || ev.key !== VOICE.waitModel) return;
  if (ev.kind === "download_done") {
    VOICE.waitModel = null;
    voiceToggleMic();
  } else if (ev.kind === "download_error") {
    VOICE.waitModel = null;
    toast(ev.error);
  }
}

function voiceEvent(ev) {
  const input = $("#input");
  if (ev.kind === "level") {
    $("#btn-mic").style.setProperty("--voice-level", String(Math.min(1, ev.level * 8)));
    return;
  }
  if (ev.kind === "text" || ev.kind === "final") {
    if (ev.text) {
      input.value = (VOICE.base ? VOICE.base + " " : "") + ev.text;
      if (typeof autoresize === "function") autoresize();
      if (typeof updateSend === "function") updateSend();
    }
  }
  if (ev.kind === "error") toast(ev.error);
  if (ev.kind === "final") {
    VOICE.listening = false;
    input.placeholder = "무엇이든 물어보세요";
    $("#btn-mic").style.removeProperty("--voice-level");
    renderVoiceButtons();
    if (!ev.text) { if (ev.notice) toast(ev.notice); return; }
    input.focus();
    if (VOICE.options.autosend && !S.busy) send();
  }
}

async function voiceSetOption(key, value) {
  const r = await api().voice_set_options({ [key]: value });
  if (r.ok) VOICE.options = r.options;
  renderVoiceButtons();
}

/* 설정 창 칸 */
function voiceSettingsField() {
  const read = h("input", { type: "checkbox", style: "width:auto;margin:0 8px 0 0" });
  read.checked = !!VOICE.options.read;
  read.addEventListener("change", () => voiceSetOption("read", read.checked));
  const auto = h("input", { type: "checkbox", style: "width:auto;margin:0 8px 0 0" });
  auto.checked = !!VOICE.options.autosend;
  auto.addEventListener("change", () => voiceSetOption("autosend", auto.checked));
  const row = (box, label) => h("label", { style: "display:flex;align-items:center;cursor:pointer;margin:4px 0" }, box, label);
  return h("div", { class: "field" }, h("label", {}, "음성 입출력"),
    VOICE.available ? row(auto, "말한 뒤 바로 보내기 (끄면 입력창에 넣기만 하고 고쳐서 보냅니다)")
      : h("small", { class: "muted block" }, "이 PC에서는 마이크 음성 인식을 쓸 수 없습니다."),
    voiceCanSpeak() ? row(read, "새 답변을 소리로 읽어 주기") : h("small", { class: "muted block" }, "이 PC에 한국어 음성이 없어 읽어 주기를 쓸 수 없습니다."),
    h("small", {}, "음성 인식과 읽기 모두 이 PC 안에서 합니다(PO노트의 음성 인식 모델, OS 음성). 입력창의 마이크·스피커 버튼으로도 켭니다."));
}

function voiceInit(st) {
  VOICE.available = !!st.available;
  VOICE.options = { ...VOICE.options, ...(st.options || {}) };
  $("#btn-speak").innerHTML = ICONS.speaker;
  renderVoiceButtons();
}

$("#btn-mic").addEventListener("click", voiceToggleMic);
$("#btn-speak").addEventListener("click", () => {
  const on = !VOICE.options.read;
  if (!on) voiceStopSpeaking();
  voiceSetOption("read", on);
  toast(on ? "새 답변을 소리로 읽습니다" : "읽어 주기를 껐습니다");
});
if (window.speechSynthesis) speechSynthesis.addEventListener("voiceschanged", renderVoiceButtons);

window.voiceCanSpeak = voiceCanSpeak;
window.voiceSpeak = voiceSpeak;
window.voiceAutoRead = voiceAutoRead;
window.voiceEvent = voiceEvent;
window.voicePoEvent = voicePoEvent;
window.voiceInit = voiceInit;
window.voiceSettingsField = voiceSettingsField;
