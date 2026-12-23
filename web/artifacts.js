// SPDX-FileCopyrightText: 2026 Beomjoon Kim
// SPDX-License-Identifier: AGPL-3.0-only
/* 아티팩트(2.7): AI가 만든 HTML·SVG·문서를 대화 옆 패널에서 바로 실행·미리보기한다.

   - 무엇이 아티팩트인가: 답 속의 코드 블록 ```html artifact title="제목" · ```svg artifact … · ```markdown artifact …
     (지시는 agent.ARTIFACT_RULE). 표시가 없어도 완성된 HTML 문서(<!DOCTYPE·<html)와 <svg>로 시작하는 SVG는 아티팩트로 본다.
   - 버전: 같은 대화에서 같은 제목이 다시 나오면 새 버전. 대화의 메시지에서 그때그때 모으므로 따로 저장하지 않는다.
   - 격리: HTML은 sandbox="allow-scripts"(allow-same-origin 없음 → 앱과 다른 출처) iframe의 srcdoc으로 돌린다.
     앱 API(pywebview)·쿠키·저장소에 닿지 못하고, 폼 보내기·팝업·최상위 이동도 막힌다. 문서 맨 앞의 CSP로 네트워크 요청과
     외부 이미지를 막고, 스크립트·스타일은 공개 CDN 두 곳(jsdelivr·cdnjs)에서만 받는다. 맨 앞 스크립트가 혹시 남은 앱 연결
     (window.pywebview·chrome.webview)을 지운다(심층 방어 — pywebview는 최상위 문서에만 연결을 넣는다). */

const ART = { open: null, view: "preview" };   // open: {key, version}

const ART_FENCE_RE = /^```(html|svg|markdown|md)([^\n]*)\n([\s\S]*?)\n```[ \t]*$/gm;
const ART_CSP = "default-src 'none'; script-src 'unsafe-inline' 'unsafe-eval' https://cdn.jsdelivr.net https://cdnjs.cloudflare.com; " +
  "style-src 'unsafe-inline' https://cdn.jsdelivr.net https://cdnjs.cloudflare.com; font-src data: https://cdn.jsdelivr.net https://cdnjs.cloudflare.com; " +
  "img-src data: blob:; media-src data: blob:; connect-src 'none'; form-action 'none'; base-uri 'none'; frame-src 'none'; worker-src blob:";
const ART_GUARD = "<script>(function(){try{delete window.pywebview}catch(e){}try{Object.defineProperty(window,'pywebview',{value:undefined})}catch(e){}" +
  "try{if(window.chrome){Object.defineProperty(window.chrome,'webview',{value:undefined})}}catch(e){}})();</scr" + "ipt>";

/* 글 → [{type, title, content, raw, index}] */
function artifactsIn(text) {
  const out = [];
  if (!text || text.indexOf("```") === -1) return out;
  ART_FENCE_RE.lastIndex = 0;
  let m;
  while ((m = ART_FENCE_RE.exec(text))) {
    const lang = m[1] === "md" ? "markdown" : m[1];
    const info = m[2] || "";
    const body = m[3];
    const marked_ = /\bartifact\b/i.test(info);
    const fullHtml = lang === "html" && /^\s*(<!doctype html|<html[\s>])/i.test(body);
    const svg = lang === "svg" && /^\s*(<\?xml[^>]*>\s*)?<svg[\s>]/i.test(body);
    if (!marked_ && !fullHtml && !svg) continue;
    out.push({ type: lang, title: artifactTitle(info, body, lang), content: body, raw: m[0], index: out.length });
  }
  return out;
}

function artifactTitle(info, body, lang) {
  const t = info.match(/title\s*=\s*"([^"]{1,80})"|title\s*=\s*'([^']{1,80})'/i);
  if (t) return (t[1] || t[2]).trim();
  const tag = body.match(/<title>([^<]{1,80})<\/title>/i);
  if (tag) return tag[1].trim();
  const head = lang === "markdown" && body.match(/^#{1,3}\s+(.{1,80})$/m);
  if (head) return head[1].trim();
  return { html: "웹 페이지", svg: "그림", markdown: "문서" }[lang] || "아티팩트";
}

const artifactKey = (a) => `${a.type}:${a.title.toLowerCase()}`;

/* 지금 대화의 아티팩트: key → [버전…](오래된 것부터) */
function threadArtifacts() {
  const map = new Map();
  for (const msg of (S.thread && S.thread.messages) || []) {
    if (msg.role !== "assistant") continue;
    for (const a of artifactsIn(msg.content)) {
      const k = artifactKey(a);
      if (!map.has(k)) map.set(k, []);
      map.get(k).push({ ...a, ts: msg.ts || 0 });
    }
  }
  return map;
}

/* 답 렌더링: 아티팩트 코드 블록 자리에 카드를 둔다(renderMarkdown 전에 자리표시로 바꿨다가 카드로) */
function renderWithArtifacts(text) {
  const arts = artifactsIn(text);
  if (!arts.length) return renderMarkdown(text);
  let replaced = text;
  arts.forEach((a, i) => { replaced = replaced.replace(a.raw, `\n\nPOSCHATARTIFACT${i}\n\n`); });
  const box = renderMarkdown(replaced);
  const versions = threadArtifacts();
  box.querySelectorAll("p").forEach((p) => {
    const m = p.textContent.trim().match(/^POSCHATARTIFACT(\d+)$/);
    if (!m) return;
    const a = arts[Number(m[1])];
    const list = versions.get(artifactKey(a)) || [a];
    const v = Math.max(1, list.findIndex((x) => x.content === a.content) + 1);
    p.replaceWith(artifactCard(a, v, list.length));
  });
  return box;
}

function artifactCard(a, version, total) {
  const kind = { html: "웹 페이지·앱", svg: "그림(SVG)", markdown: "문서" }[a.type];
  const card = h("button", { class: "artifact-card", title: "옆 패널에서 열기" },
    h("span", { class: "artifact-icon", html: ICONS[a.type === "markdown" ? "book" : "code"] || "" }),
    h("span", { class: "artifact-text" }, h("b", {}, a.title),
      h("small", {}, `${kind}${total > 1 ? ` · 버전 ${version}/${total}` : ""} · 눌러서 열기`)));
  card.addEventListener("click", () => openArtifact(artifactKey(a), version));
  return card;
}

/* iframe에 넣을 문서 */
function artifactDocument(a) {
  const head = `<meta charset="utf-8"><meta http-equiv="Content-Security-Policy" content="${ART_CSP}">` +
    `<meta name="viewport" content="width=device-width, initial-scale=1">${ART_GUARD}`;
  if (a.type === "svg") {
    return `<!DOCTYPE html><html><head>${head}<style>html,body{margin:0;height:100%;display:grid;place-items:center;background:#fff}` +
      `svg{max-width:100%;max-height:100vh}</style></head><body>${a.content}</body></html>`;
  }
  let html = a.content;
  // 2.9.7 보안: CSP·지킴 스크립트는 문서의 맨 앞(앞선 <!doctype 바로 뒤)에 둔다. 예전처럼 처음 나오는 `<head`를 찾으면
  // 그것이 주석·글 속에 있거나 앞에 <script>가 먼저 있을 때 CSP보다 먼저 스크립트가 돌 수 있었다.
  // <head>·<html> 앞의 meta·script는 파서가 자동으로 만든 head에 들어가고, 뒤에 나오는 원래 <html>·<head> 태그는 합쳐진다.
  // doctype은 따옴표가 없는 단순한 꼴만 앞에 둔다(따옴표 속 '>'로 CSP를 doctype 안에 넣어 무력화하지 못하게).
  if (/<html[\s>]|<head[\s>]|<!doctype/i.test(html)) {
    const dt = html.match(/^[\s\uFEFF]*<!doctype[^>"']*>/i);
    return dt ? dt[0] + head + html.slice(dt[0].length) : head + html;
  }
  return `<!DOCTYPE html><html><head>${head}<style>body{font-family:system-ui,-apple-system,"Malgun Gothic",sans-serif;margin:16px}</style>` +
    `</head><body>${html}</body></html>`;
}

function openArtifact(key, version) {
  const list = threadArtifacts().get(key);
  if (!list || !list.length) return toast("이 아티팩트를 찾지 못했습니다.");
  ART.open = { key, version: Math.min(Math.max(1, version || list.length), list.length) };
  renderArtifactPanel();
}

function closeArtifact() {
  ART.open = null;
  $("#artifact-panel").hidden = true;
  $("#artifact-frame-box").replaceChildren();
  document.getElementById("app").classList.remove("artifact-open");
}

function renderArtifactPanel() {
  const panel = $("#artifact-panel");
  const list = ART.open && threadArtifacts().get(ART.open.key);
  if (!list) return closeArtifact();
  const a = list[ART.open.version - 1];
  if (window.viewerCleanup) viewerCleanup();   // 2.9.11: 같은 패널을 쓰는 파일 뷰어(web/viewer.js)를 접고 단추를 돌려 놓는다
  for (const el of panel.querySelectorAll(".artifact-tabs, #artifact-copy, #artifact-save")) el.hidden = false;
  panel.classList.remove("viewer-mode");
  panel.hidden = false;
  document.getElementById("app").classList.add("artifact-open");
  $("#artifact-title").textContent = a.title;
  const ver = $("#artifact-version");
  ver.replaceChildren(...list.map((_, i) => h("option", { value: String(i + 1) }, `버전 ${i + 1}`)));
  ver.value = String(ART.open.version);
  ver.hidden = list.length < 2;
  const canPreview = true;
  $("#artifact-tab-preview").classList.toggle("active", ART.view === "preview");
  $("#artifact-tab-code").classList.toggle("active", ART.view === "code");
  const box = $("#artifact-frame-box");
  if (ART.view === "code" || !canPreview) {
    const pre = h("pre", { class: "artifact-code" }, h("code", {}, a.content));
    box.replaceChildren(pre);
  } else if (a.type === "markdown") {
    const doc = renderMarkdown(a.content);
    doc.classList.add("artifact-doc");
    box.replaceChildren(doc);
  } else {
    const frame = h("iframe", { class: "artifact-frame", sandbox: "allow-scripts", referrerpolicy: "no-referrer",
      title: a.title });
    frame.srcdoc = artifactDocument(a);
    box.replaceChildren(frame);
  }
}

async function saveArtifact() {
  const list = ART.open && threadArtifacts().get(ART.open.key);
  if (!list) return;
  const a = list[ART.open.version - 1];
  const ext = { html: "html", svg: "svg", markdown: "md" }[a.type];
  const r = await api().artifact_save(`${a.title}.${ext}`, a.content);
  if (r.ok) toast(`저장했습니다: ${r.path}`);
  else if (r.error) toast(r.error);
}

/* 새 답에 아티팩트가 있으면 패널을 바로 연다(가장 마지막 것).
   2.9.7 보안: 공용 작업 공간에서 다른 참가자(의 에이전트)가 보낸 답은 자동으로 열지 않는다 — 답 속 카드를 눌러야 열린다. */
function artifactFromOther(msg) {
  return !!(msg && msg.room_from && !(S.member && S.member.email === msg.room_from));
}

function artifactAutoOpen(msg) {
  if (!msg || msg.role !== "assistant") return;
  if (artifactFromOther(msg)) return;
  const arts = artifactsIn(msg.content);
  if (!arts.length) return;
  const last = arts[arts.length - 1];
  const key = artifactKey(last);
  openArtifact(key, (threadArtifacts().get(key) || []).length);
}

$("#artifact-close").addEventListener("click", closeArtifact);
$("#artifact-tab-preview").addEventListener("click", () => { ART.view = "preview"; renderArtifactPanel(); });
$("#artifact-tab-code").addEventListener("click", () => { ART.view = "code"; renderArtifactPanel(); });
$("#artifact-version").addEventListener("change", (e) => { ART.open.version = Number(e.target.value); renderArtifactPanel(); });
$("#artifact-copy").addEventListener("click", () => {
  const list = ART.open && threadArtifacts().get(ART.open.key);
  if (list) copyText(list[ART.open.version - 1].content);
});
$("#artifact-save").addEventListener("click", saveArtifact);

window.artifactsIn = artifactsIn;
window.renderWithArtifacts = renderWithArtifacts;
window.artifactAutoOpen = artifactAutoOpen;
window.openArtifact = openArtifact;
window.closeArtifact = closeArtifact;
window.artifactDocument = artifactDocument;
