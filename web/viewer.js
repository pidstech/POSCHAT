/* SPDX-FileCopyrightText: 2026 Beomjoon Kim
   SPDX-License-Identifier: AGPL-3.0-only */
/* 2.9.11 대화 안 뷰어: 첨부 파일·대화 폴더·공유 드라이브의 이미지와 PDF를 앱 안의 오른쪽 패널(아티팩트 패널)에서 본다.
   바이트는 Python(main.py viewer_read)이 1MB씩 준다. PDF는 논문 화면과 같은 PDF.js(paper.js paperLib)로 그림만 그린다
   (PDF 안의 스크립트·링크·양식은 쓰지 않는다). 이미지는 blob 주소의 <img>라 SVG 안의 스크립트도 돌지 않는다. */
const VIEWER = { token: 0, url: null, task: null, source: null, observer: null };
const VIEWER_EXT = /\.(pdf|png|jpe?g|gif|webp|bmp|svg)$/i;

window.viewerCanShow = (name) => VIEWER_EXT.test(String(name || ""));

function viewerCleanup() {
  VIEWER.token++;
  if (VIEWER.url) URL.revokeObjectURL(VIEWER.url);
  VIEWER.url = null;
  if (VIEWER.observer) VIEWER.observer.disconnect();
  VIEWER.observer = null;
  if (VIEWER.task) { try { VIEWER.task.destroy(); } catch (e) { /* 이미 닫힘 */ } }   // 불러오기 작업을 닫으면 문서도 닫힌다
  VIEWER.task = null;
  VIEWER.source = null;
}

function viewerChrome(on) {
  const panel = $("#artifact-panel");
  for (const sel of ["#artifact-version", ".artifact-tabs", "#artifact-copy", "#artifact-save"]) {
    const el = panel.querySelector(sel);
    if (el) el.hidden = on || (sel === "#artifact-version" && el.hidden);
  }
  panel.classList.toggle("viewer-mode", on);
}

async function viewerBytes(source, token, onProgress) {
  const parts = [];
  let size = 0, meta = null;
  for (let offset = 0; ;) {
    const r = await api().viewer_read(source, offset);
    if (token !== VIEWER.token) return null;
    if (!r || !r.ok) throw new Error((r && r.error) || "열지 못했습니다");
    meta = r;
    const bin = atob(r.data);
    const bytes = new Uint8Array(bin.length);
    for (let i = 0; i < bin.length; i++) bytes[i] = bin.charCodeAt(i);
    parts.push(bytes);
    size += bytes.length;
    offset += bytes.length;
    if (onProgress) onProgress(size, r.size);
    if (r.done || !bytes.length) break;
  }
  const data = new Uint8Array(size);
  let at = 0;
  for (const p of parts) { data.set(p, at); at += p.length; }
  return { ...meta, data };
}

/* source: {attachment: id} | {kind: "session"|"room", thread, path}. fallback: 열지 못할 때 부를 함수(기본 앱으로 열기 등) */
async function viewerOpen(source, name, fallback) {
  if (window.closeArtifact) closeArtifact();
  viewerCleanup();
  const token = VIEWER.token;
  VIEWER.source = source;
  const panel = $("#artifact-panel");
  const box = $("#artifact-frame-box");
  panel.hidden = false;
  document.getElementById("app").classList.add("artifact-open");
  viewerChrome(true);
  $("#artifact-title").textContent = name || "파일";
  const status = h("div", { class: "viewer-status" }, "여는 중…");
  box.replaceChildren(status);
  try {
    const file = await viewerBytes(source, token, (got, total) => {
      status.textContent = total > 2 * 1024 * 1024 ? `여는 중… ${Math.round((got / Math.max(1, total)) * 100)}%` : "여는 중…";
    });
    if (!file) return;
    $("#artifact-title").textContent = file.name;
    if (file.kind === "image") {
      VIEWER.url = URL.createObjectURL(new Blob([file.data], { type: file.mime }));
      const img = h("img", { class: "viewer-img", src: VIEWER.url, alt: file.name, title: "누르면 원래 크기 / 화면 맞춤" });
      img.addEventListener("click", () => img.classList.toggle("actual"));
      box.replaceChildren(h("div", { class: "viewer-img-box" }, img));
    } else {
      await viewerPdf(file, token, box);
    }
  } catch (e) {
    if (token !== VIEWER.token) return;
    box.replaceChildren(h("div", { class: "viewer-status" }, e.message || String(e),
      fallback ? h("div", { style: "margin-top:10px" }, h("button", { class: "btn", type: "button", onclick: fallback }, "기본 앱으로 열기")) : null));
  }
}

async function viewerPdf(file, token, box) {
  const lib = await paperLib();
  const base = new URL("vendor/pdfjs/", location.href).href;
  const task = lib.getDocument({
    data: file.data, cMapUrl: base + "cmaps/", cMapPacked: true, standardFontDataUrl: base + "standard_fonts/",
    wasmUrl: base + "wasm/", isEvalSupported: false, enableXfa: false, disableAutoFetch: true,
  });
  if (token !== VIEWER.token) { task.destroy(); return; }
  VIEWER.task = task;
  const pdf = await task.promise;
  if (token !== VIEWER.token) return;
  const pages = h("div", { class: "viewer-pdf" });
  const info = h("div", { class: "viewer-pdf-info" }, `${pdf.numPages}쪽`);
  box.replaceChildren(info, pages);
  const width = Math.max(300, box.clientWidth - 32);
  const first = await pdf.getPage(1);
  const vp1 = first.getViewport({ scale: 1 });
  const scale = width / vp1.width;
  const slots = [];
  for (let n = 1; n <= pdf.numPages; n++) {
    const slot = h("div", { class: "viewer-page", "data-page": String(n),
      style: `width:${Math.round(vp1.width * scale)}px;height:${Math.round(vp1.height * scale)}px` });
    pages.append(slot);
    slots.push(slot);
  }
  const render = async (slot) => {
    if (slot.dataset.done) return;
    slot.dataset.done = "1";
    const page = await pdf.getPage(Number(slot.dataset.page));
    if (token !== VIEWER.token) return;
    const ratio = window.devicePixelRatio || 1;
    const vp = page.getViewport({ scale: scale * ratio });
    const canvas = h("canvas", { width: Math.floor(vp.width), height: Math.floor(vp.height) });
    canvas.style.width = "100%";
    canvas.style.height = "100%";
    slot.style.height = `${Math.round(vp.height / ratio)}px`;
    slot.append(canvas);
    await page.render({ canvasContext: canvas.getContext("2d"), viewport: vp }).promise;
  };
  VIEWER.observer = new IntersectionObserver((entries) => {
    for (const e of entries) if (e.isIntersecting) render(e.target).catch(() => {});
  }, { root: box, rootMargin: "600px 0px" });
  slots.forEach((s) => VIEWER.observer.observe(s));
}

/* 아티팩트를 열거나 패널을 닫으면 뷰어를 정리하고 아티팩트 단추를 돌려 놓는다 */
(function hookArtifacts() {
  const prevOpen = window.openArtifact, prevClose = window.closeArtifact;
  if (prevOpen) window.openArtifact = (...a) => { viewerCleanup(); viewerChrome(false); return prevOpen(...a); };
  if (prevClose) window.closeArtifact = (...a) => { viewerCleanup(); viewerChrome(false); return prevClose(...a); };
  $("#artifact-close")?.addEventListener("click", () => { viewerCleanup(); viewerChrome(false); });
})();

window.viewerOpen = viewerOpen;
window.viewerCleanup = viewerCleanup;
