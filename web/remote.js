// SPDX-FileCopyrightText: 2026 Beomjoon Kim
// SPDX-License-Identifier: AGPL-3.0-only
/* 휴대폰 연결(2.7): PC의 POSCHAT이 휴대폰 브라우저에 이 화면을 줄 때만 앱 스크립트보다 먼저 들어간다(remote_api.py).
   - 처음: QR 주소의 #pair=코드로 연결을 요청하고, PC에서 허락하면 기기 토큰을 받아 이 브라우저에 둔다.
   - 그다음: window.pywebview.api를 HTTP 호출로 바꿔 끼우고('pywebviewready'), PC의 이벤트를 길게 기다려 받는다(long-poll).
   토큰은 X-POSCHAT-Token 머리글로만 보낸다(쿠키를 쓰지 않는다). */
(function () {
  const KEY = "poschat.remote.token";
  document.documentElement.classList.add("remote");
  let token = localStorage.getItem(KEY) || "";
  let seq = -1;
  let started = false;
  const sleep = (ms) => new Promise((r) => setTimeout(r, ms));

  function overlay(title, text, busy) {
    let box = document.getElementById("remote-pair");
    if (!box) {
      box = document.createElement("div");
      box.id = "remote-pair";
      document.body.appendChild(box);
    }
    box.innerHTML = "";
    const card = document.createElement("div");
    card.className = "remote-pair-card";
    const h = document.createElement("h2");
    h.textContent = title;
    const p = document.createElement("p");
    p.textContent = text;
    card.append(h, p);
    if (busy) {
      const s = document.createElement("div");
      s.className = "remote-spin";
      card.append(s);
    }
    box.append(card);
    box.hidden = false;
  }
  function hideOverlay() {
    const box = document.getElementById("remote-pair");
    if (box) box.hidden = true;
  }
  function deviceName() {
    const ua = navigator.userAgent;
    const os = /iPhone/.test(ua) ? "iPhone" : /iPad/.test(ua) ? "iPad" : /Android/.test(ua) ? "Android" : "휴대폰";
    const br = /SamsungBrowser/.test(ua) ? "삼성 인터넷" : /CriOS|Chrome/.test(ua) ? "Chrome" : /Safari/.test(ua) ? "Safari" : "브라우저";
    return `${os} · ${br}`;
  }
  function needPair(message) {
    token = "";
    localStorage.removeItem(KEY);
    overlay("휴대폰 연결", message || "PC의 POSCHAT에서 연결·도구 → 휴대폰 연결을 켜고, 화면의 QR 코드를 이 휴대폰 카메라로 찍으세요.");
  }

  async function call(name, args) {
    const r = await fetch("/api/" + name, { method: "POST", headers: { "Content-Type": "application/json", "X-POSCHAT-Token": token },
      body: JSON.stringify(args) });
    let data = {};
    try { data = await r.json(); } catch (e) { /* 빈 답 */ }
    if (r.status === 401) { needPair(data.error); throw new Error(data.error || "연결이 끊겼습니다."); }
    if (!r.ok) throw new Error(data.error || `오류 ${r.status}`);
    return data;
  }

  async function poll() {
    for (;;) {
      try {
        const r = await fetch("/events?since=" + seq, { headers: { "X-POSCHAT-Token": token } });
        if (r.status === 401) return needPair();
        const d = await r.json();
        if (d.reset && seq >= 0) { location.reload(); return; }   // 오래 떨어져 있어 놓친 이벤트: 처음부터
        seq = d.seq;
        for (const ev of d.events || []) if (window.onBackendEvent) window.onBackendEvent(ev);
      } catch (e) {
        await sleep(2000);   // PC가 잠들었거나 와이파이가 끊김: 다시 시도
      }
    }
  }

  function start() {
    if (started) return;
    started = true;
    hideOverlay();
    window.pywebview = { api: new Proxy({}, { get: (_, name) => (...args) => call(String(name), args) }) };
    poll();
    window.dispatchEvent(new Event("pywebviewready"));
  }

  async function pair(code) {
    overlay("휴대폰 연결", "PC 화면에서 '허락'을 눌러 주세요.", true);
    let r;
    try {
      r = await fetch("/pair", { method: "POST", headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ code, name: deviceName() }) });
    } catch (e) { return needPair("PC에 연결하지 못했습니다. 같은 와이파이인지 확인하세요."); }
    const d = await r.json().catch(() => ({}));
    if (!r.ok) return needPair(d.error);
    for (let i = 0; i < 200; i++) {
      await sleep(1500);
      const s = await fetch("/pair/status?id=" + d.id).then((x) => x.json()).catch(() => ({}));
      if (s.status === "approved" && s.token) {
        token = s.token;
        localStorage.setItem(KEY, token);
        return start();
      }
      if (s.status === "denied") return needPair("PC에서 연결을 거절했습니다.");
      if (s.status === "gone") return needPair("연결 요청이 만료됐습니다. QR 코드를 다시 찍으세요.");
    }
    needPair("PC의 허락을 기다리다 시간이 지났습니다. QR 코드를 다시 찍으세요.");
  }

  const m = location.hash.match(/pair=([\w-]+)/);
  if (m) history.replaceState(null, "", location.pathname);   // 연결 코드를 주소창·방문 기록에 남기지 않는다
  if (m && !token) {
    document.addEventListener("DOMContentLoaded", () => pair(m[1]));
  } else if (token) {
    // 저장해 둔 토큰이 아직 유효한지 먼저 본다(PC에서 연결을 끊었으면 앱을 시작하지 않고 다시 연결 안내)
    fetch("/api/license_info", { method: "POST", headers: { "Content-Type": "application/json", "X-POSCHAT-Token": token }, body: "[]" })
      .then((r) => {
        if (r.status === 401) return r.json().catch(() => ({})).then((d) => document.readyState === "loading"
          ? document.addEventListener("DOMContentLoaded", () => needPair(d.error)) : needPair(d.error));
        start();
      })
      .catch(() => start());   // PC에 닿지 않음: 시작해 두고 다시 시도한다
  } else {
    document.addEventListener("DOMContentLoaded", () => needPair());
  }
  window.remoteSave = function (name, content, type) {   // 휴대폰에서는 PC가 아니라 휴대폰에 내려받는다
    const a = document.createElement("a");
    a.href = URL.createObjectURL(new Blob([content], { type: type || "text/plain" }));
    a.download = name;
    a.click();
    setTimeout(() => URL.revokeObjectURL(a.href), 5000);
  };
})();
