// SPDX-FileCopyrightText: 2026 Beomjoon Kim
// SPDX-License-Identifier: AGPL-3.0-only
/* 2.9.6 공용 작업 공간의 공유 드라이브: 오른쪽 패널(VS Code 탐색기처럼 폴더 트리).
   서버(회원 서버)에 있는 드라이브를 모두가 함께 쓴다. 이 PC의 공간 폴더는 작업 사본이고 동기화는 뒤에서 저절로 된다(room_drive.py).
   2.9.11: 같은 패널로 일반 대화의 '대화 폴더'(대화마다 있는 작업 폴더, session_files.py)도 보인다(사용자 요청). */
const DRIVE_KINDS = {
  room: { title: "공유 드라이브", list: "room_drive", open: "room_drive_open", reveal: "room_drive_reveal",
    remove: "room_drive_delete", upload: "room_drive_upload", max: 10 * 1024 * 1024, storeKey: "poschat.driveOpen" },
  session: { title: "대화 폴더", list: "session_files", open: "session_file_open", reveal: "session_file_reveal",
    remove: "session_file_delete", upload: "session_file_upload", max: 50 * 1024 * 1024, storeKey: "poschat.folderOpen" },
};
const DRIVE = {
  kind: "", open: true,
  collapsed: new Set(JSON.parse(localStorage.getItem("poschat.driveCollapsed") || "[]")),
  thread: "", data: null, error: "", loading: false, timer: null, uploading: 0,
};
const driveK = () => DRIVE_KINDS[DRIVE.kind] || DRIVE_KINDS.room;
// 대화 폴더 패널은 좁은 창(패널이 화면을 덮는 서랍이 되는 900px 이하)에서는 기본으로 접는다. 한 번 열거나 닫으면 그 선택을 따른다
const DRIVE_OVERLAY = window.matchMedia("(max-width: 900px)");
const driveOpenPref = (kind) => {
  const saved = localStorage.getItem(DRIVE_KINDS[kind].storeKey);
  return saved === null ? !(kind === "session" && DRIVE_OVERLAY.matches) : saved !== "0";
};
// 창을 좁히면(서랍이 되면) 고른 적 없는 대화 폴더 패널은 접는다 — 논문·채팅 같은 본문 화면을 덮지 않게
DRIVE_OVERLAY.addEventListener("change", () => {
  if (DRIVE.kind === "session" && localStorage.getItem(DRIVE_KINDS.session.storeKey) === null) {
    DRIVE.open = !DRIVE_OVERLAY.matches;
    driveUpdate();
  }
});

function driveSaveUi() {
  if (DRIVE.kind) localStorage.setItem(driveK().storeKey, DRIVE.open ? "1" : "0");
  localStorage.setItem("poschat.driveCollapsed", JSON.stringify([...DRIVE.collapsed].slice(-300)));
}

function driveDom() {
  if ($("#drive-panel")) return;
  const btn = (id, title, icon, onclick) => h("button", { class: "icon-btn", id, title, "aria-label": title, html: ICONS[icon], onclick });
  const panel = h("aside", { id: "drive-panel", hidden: true, "aria-label": "공유 드라이브" },
    h("div", { class: "drive-head" },
      h("b", { id: "drive-title" }, "공유 드라이브"),
      btn("drive-upload", "파일 올리기", "up", () => $("#drive-file").click()),
      btn("drive-reveal", "내 PC에서 폴더 열기", "folder", () => driveCall(driveK().open, "")),
      btn("drive-refresh", "새로 고침", "retry", () => driveLoad(true)),
      btn("drive-close", "패널 닫기", "close", () => driveToggle(false))),
    h("div", { id: "drive-tree", class: "drive-tree", role: "tree" }),
    h("div", { id: "drive-foot", class: "drive-foot" }),
    h("input", { type: "file", id: "drive-file", multiple: true, hidden: true,
      onchange: (e) => { driveUpload([...e.target.files], ""); e.target.value = ""; } }));
  const tab = h("button", { id: "drive-tab", hidden: true, title: "공유 드라이브 열기", onclick: () => driveToggle(true) },
    h("span", { html: ICONS.folder }), h("span", { id: "drive-tab-label" }, "공유 드라이브"));
  $("#app").insertBefore(panel, $("#artifact-panel"));
  $("#app").append(tab);
  // 파일을 끌어 놓으면 그 폴더(파일 위면 그 파일의 폴더)에 올린다. 채팅 첨부로는 가지 않게 여기서 멈춘다
  panel.addEventListener("dragover", (e) => {
    if (![...(e.dataTransfer?.types || [])].includes("Files")) return;
    e.preventDefault();
    e.stopPropagation();
    panel.classList.add("drag");
    document.querySelectorAll(".drive-row.drop").forEach((r) => r.classList.remove("drop"));
    const row = e.target.closest?.(".drive-row");
    if (row) (row.dataset.dir !== undefined ? row : row.parentElement.closest(".drive-dir")?.querySelector(":scope > .drive-row"))?.classList.add("drop");
  });
  panel.addEventListener("dragleave", (e) => { if (!panel.contains(e.relatedTarget)) panel.classList.remove("drag"); });
  panel.addEventListener("drop", (e) => {
    e.preventDefault();
    e.stopPropagation();
    panel.classList.remove("drag");
    const row = e.target.closest?.(".drive-row");
    const dir = row ? (row.dataset.dir !== undefined ? row.dataset.dir : row.dataset.parent || "") : "";
    document.querySelectorAll(".drive-row.drop").forEach((r) => r.classList.remove("drop"));
    driveUpload([...(e.dataTransfer?.files || [])], dir);
  });
}

function driveToggle(open) {
  DRIVE.open = open;
  driveSaveUi();
  driveUpdate(true);
}

/* 대화를 열거나 바꿀 때(roomFocus·대화 폴더 정보가 올 때): 공간이면 공유 드라이브, 대화 폴더에서 일하는 대화면 그 폴더를
   패널(또는 접힌 탭)로, 아니면 아무것도 */
function driveUpdate(sync = false) {
  driveDom();
  const room = S.thread && S.thread.room;
  const ws = S.threadWs;
  const kind = room ? "room" : (S.thread && ws && ws.mode === "session" && ws.path && S.currentId && S.threadWsId === S.currentId) ? "session" : "";
  if (kind !== DRIVE.kind) {
    DRIVE.kind = kind;
    DRIVE.thread = "";            // 종류가 바뀌면 새로 읽는다
    if (kind) DRIVE.open = driveOpenPref(kind);
  }
  const panel = $("#drive-panel"), tab = $("#drive-tab");
  if (kind) {
    const k = driveK();
    $("#drive-title").textContent = k.title;
    $("#drive-tab-label").textContent = k.title;
    $("#drive-tab").title = `${k.title} 열기`;
    panel.setAttribute("aria-label", k.title);
  }
  const show = !!kind && DRIVE.open;
  panel.hidden = !show;
  tab.hidden = !kind || DRIVE.open;
  $("#app").classList.toggle("drive-open", show);
  clearInterval(DRIVE.timer);
  DRIVE.timer = null;
  if (!show) return;
  const changed = DRIVE.thread !== S.currentId;
  DRIVE.thread = S.currentId;
  if (changed) { DRIVE.data = null; DRIVE.error = ""; driveRender(); }
  driveLoad(sync || changed);
  DRIVE.timer = setInterval(() => {      // 올리는 중·받는 중인 파일이 있으면 자주, 아니면 드물게 다시 본다
    const busy = DRIVE.uploading || (DRIVE.data?.files || []).some((f) => f.status === "pending" || f.status === "missing")
      || (DRIVE.kind === "session" && S.runningThreads && S.runningThreads.has(DRIVE.thread));   // 에이전트가 일하는 중이면 자주
    if (busy || Date.now() % 15000 < 3000) driveLoad(false);
  }, 3000);
}

async function driveLoad(sync) {
  const id = DRIVE.thread;
  if (!id || DRIVE.loading) return;
  DRIVE.loading = true;
  try {
    const r = await api()[driveK().list](id, !!sync);
    if (id !== DRIVE.thread) return;
    if (r.ok) { DRIVE.data = r; DRIVE.error = ""; } else DRIVE.error = r.error || `${driveK().title}를 열지 못했습니다`;
    driveRender();
  } finally {
    DRIVE.loading = false;
  }
}

function driveTree(files) {
  const root = { name: "", path: "", dirs: new Map(), files: [] };
  for (const f of files) {
    const parts = f.path.split("/");
    let node = root;
    parts.slice(0, -1).forEach((p, i) => {
      if (!node.dirs.has(p)) node.dirs.set(p, { name: p, path: parts.slice(0, i + 1).join("/"), dirs: new Map(), files: [] });
      node = node.dirs.get(p);
    });
    node.files.push({ ...f, name: parts[parts.length - 1] });
  }
  return root;
}

function driveAgo(sec) {
  if (!sec) return "";
  const d = Date.now() / 1000 - sec;
  if (d < 60) return "방금";
  if (d < 3600) return `${Math.floor(d / 60)}분 전`;
  if (d < 86400) return `${Math.floor(d / 3600)}시간 전`;
  return new Date(sec * 1000).toLocaleDateString();
}

const DRIVE_EXT = [
  [/\.(png|jpe?g|gif|webp|bmp|svg|heic)$/i, "🖼"], [/\.(pdf)$/i, "📕"], [/\.(docx?|hwpx?|odt|rtf)$/i, "📝"],
  [/\.(xlsx?|csv|tsv|ods)$/i, "📊"], [/\.(pptx?|key|odp)$/i, "📽"], [/\.(zip|7z|tar|gz|rar)$/i, "🗜"],
  [/\.(py|js|ts|jsx|tsx|java|c|cpp|h|rs|go|rb|sh|ipynb|html|css|json|ya?ml|toml|sql)$/i, "🧩"],
  [/\.(md|txt|log)$/i, "📄"], [/\.(mp3|wav|m4a|ogg)$/i, "🎵"], [/\.(mp4|mov|webm|mkv)$/i, "🎞"],
];
const driveIcon = (name) => (DRIVE_EXT.find(([re]) => re.test(name)) || [null, "📄"])[1];

function driveRender() {
  const tree = $("#drive-tree"), foot = $("#drive-foot");
  if (!tree) return;
  const room = S.thread && S.thread.room;
  const closed = room && room.closed;
  $("#drive-upload").disabled = !!closed || !!DRIVE.error;
  tree.replaceChildren();
  if (DRIVE.error) {
    tree.append(h("div", { class: "drive-empty" }, DRIVE.error));
    foot.textContent = "";
    return;
  }
  const data = DRIVE.data;
  if (!data) { tree.append(h("div", { class: "drive-empty" }, "불러오는 중...")); return; }
  const files = data.files || [];
  if (!files.length) {
    tree.append(h("div", { class: "drive-empty" }, "아직 파일이 없습니다.", h("br"),
      DRIVE.kind === "session" ? "이 대화에서 에이전트가 만든 파일이 여기에 보입니다. 파일을 끌어 놓거나 ⬆ 올리기를 누르면 에이전트가 쓸 수 있습니다."
        : "파일을 여기로 끌어 놓거나 ⬆ 올리기를 누르세요. 에이전트가 만든 파일도 여기에 모입니다."));
  } else tree.append(...driveNodes(driveTree(files), 0));
  if (DRIVE.kind === "session") {   // 이 PC의 폴더라 동기화 상태 대신 파일 수와 위치만
    foot.replaceChildren(h("span", { title: data.folder || "" }, `파일 ${files.length}개${data.truncated ? "+" : ""}`),
      h("span", { class: "drive-ok" }, "이 PC에만 있음"));
    return;
  }
  const pending = files.filter((f) => f.status === "pending").length + DRIVE.uploading;
  const errors = files.filter((f) => f.status === "error").length;
  foot.replaceChildren(...[
    h("span", {}, `파일 ${files.length}개`),
    pending ? h("span", { class: "drive-badge" }, `⏳ 올리는 중 ${pending}`) : h("span", { class: "drive-ok" }, "✓ 모두와 같음"),
    errors ? h("span", { class: "drive-badge warn", title: "파일에 마우스를 올리면 까닭이 보입니다" }, `⚠ 공유 안 됨 ${errors}`) : null,
    data.cap ? h("span", { class: "drive-usage", title: "공유 드라이브 사용량 — 호스트 계정 기준, 호스트가 연 모든 공간 합(암호화된 크기)" },
      `${fmtSize(data.used || 0)} / ${fmtSize(data.cap)}`) : null,
  ].filter(Boolean));
}

function driveNodes(node, depth) {
  const out = [];
  const dirs = [...node.dirs.values()].sort((a, b) => a.name.localeCompare(b.name, "ko"));
  for (const d of dirs) {
    const open = !DRIVE.collapsed.has(d.path);
    const row = h("div", { class: "drive-row dir", role: "treeitem", "aria-expanded": String(open), tabindex: "0",
      style: `padding-left:${6 + depth * 14}px`, title: d.path },
      h("span", { class: "drive-chev" + (open ? " open" : ""), html: ICONS.chev }),
      h("span", { class: "drive-ico" }, open ? "📂" : "📁"),
      h("span", { class: "drive-name" }, d.name),
      driveActions(d.path, true));
    row.dataset.dir = d.path;
    const toggle = () => {
      if (open) DRIVE.collapsed.add(d.path); else DRIVE.collapsed.delete(d.path);
      driveSaveUi();
      driveRender();
    };
    row.addEventListener("click", (e) => { if (!e.target.closest(".drive-act")) toggle(); });
    row.addEventListener("keydown", (e) => { if (e.key === "Enter" || e.key === " ") { e.preventDefault(); toggle(); } });
    out.push(h("div", { class: "drive-dir" }, row, open ? driveNodes(d, depth + 1) : null));
  }
  const files = [...node.files].sort((a, b) => a.name.localeCompare(b.name, "ko"));
  for (const f of files) {
    const status = f.status === "pending" ? h("span", { class: "drive-st", title: "올리는 중" }, "⏳")
      : f.status === "missing" ? h("span", { class: "drive-st", title: "받는 중" }, "⬇")
      : f.status === "error" ? h("span", { class: "drive-st warn", title: f.reason || "공유하지 않았습니다" }, "⚠") : null;
    const tip = `${f.path}\n${f.status === "error" ? (f.reason || "") : DRIVE.kind === "session" ? `마지막 수정: ${driveAgo(f.at)}`
      : `마지막 수정: ${f.by || "?"} · ${driveAgo(f.at)}`}`;
    const row = h("div", { class: "drive-row file" + (f.status === "error" ? " local" : ""), role: "treeitem", tabindex: "0",
      style: `padding-left:${20 + depth * 14}px`, title: tip },
      h("span", { class: "drive-ico" }, driveIcon(f.name)),
      h("span", { class: "drive-name" }, f.name),
      status,
      h("small", { class: "drive-size" }, fmtSize(f.size || 0)),
      driveActions(f.path, false));
    row.dataset.parent = node.path;
    row.dataset.path = f.path;
    // 2.9.11: 이미지·PDF는 앱 안의 뷰어로(대화 폴더·공유 드라이브 모두)
    const open = () => (window.viewerOpen && viewerCanShow(f.name) && f.status !== "missing"
      ? viewerOpen({ kind: DRIVE.kind, thread: DRIVE.thread, path: f.path }, f.name, () => driveCall(driveK().open, f.path))
      : driveCall(driveK().open, f.path));
    row.addEventListener("click", (e) => { if (!e.target.closest(".drive-act")) open(); });
    row.addEventListener("keydown", (e) => { if (e.key === "Enter") { e.preventDefault(); open(); } });
    out.push(row);
  }
  return out;
}

function driveActions(path, isDir) {
  const closed = S.thread && S.thread.room && S.thread.room.closed;
  return h("span", { class: "drive-acts" },
    isDir ? h("button", { class: "drive-act", title: "이 폴더에 올리기", html: ICONS.up, onclick: () => driveUploadTo(path) }) : null,
    h("button", { class: "drive-act", title: "내 PC에서 폴더 열기", html: ICONS.folder,
      onclick: () => driveCall(driveK().reveal, path) }),
    closed ? null : h("button", { class: "drive-act", title: DRIVE.kind === "session" ? "지우기" : "지우기(모든 참가자에게서)", html: ICONS.trash,
      onclick: () => driveDelete(path, isDir) }));
}

function driveUploadTo(dir) {
  const input = h("input", { type: "file", multiple: true, hidden: true });
  input.addEventListener("change", () => { driveUpload([...input.files], dir); input.remove(); });
  document.body.append(input);
  input.click();
}

async function driveCall(method, path) {
  const r = await api()[method](DRIVE.thread || S.currentId, path);
  if (!r.ok) { toast(r.error || "열지 못했습니다"); return; }
  if (typeof r.text === "string") {   // 2.9.7 보안: 실행될 수 있는 파일은 열지 않고 내용만
    modal({ title: r.name || path.split("/").pop(), wide: true,
      body: h("div", {}, h("p", { class: "muted" }, r.note || ""),
        h("pre", { class: "attach-text" }, r.text + (r.truncated ? "\n\n… (앞부분만 표시했습니다)" : ""))) });
  }
}

function driveDelete(path, isDir) {
  const name = path.split("/").pop();
  modal({
    title: isDir ? "폴더 지우기" : "파일 지우기",
    body: h("p", {}, isDir ? `'${name}' 폴더와 그 안의 파일을 모두 지웁니다.` : `'${name}'을(를) 지웁니다.`, h("br"),
      DRIVE.kind === "session" ? "이 PC의 대화 폴더에서 지워집니다(휴지통으로 가지 않습니다)." : "공유 드라이브라 모든 참가자의 폴더에서 지워집니다."),
    buttons: [{ label: "취소", value: null }, {
      label: "지우기", class: "danger", action: async (close) => {
        close(null);
        const r = await api()[driveK().remove](DRIVE.thread, path);
        if (!r.ok) toast(r.error || "지우지 못했습니다");
        driveLoad(false);
      },
    }],
  });
}

async function driveUpload(files, dir) {
  const id = DRIVE.thread;
  if (!id || !files.length) return;
  for (const file of files) {
    const k = driveK();
    if (file.size > k.max) { toast(`'${file.name}'은(는) 너무 큽니다(${k.title}는 파일당 ${k.max / 1024 / 1024}MB까지)`); continue; }
    DRIVE.uploading++;
    driveRender();
    try {
      const uid = newAttachId();
      const CHUNK = 512 * 1024;
      let offset = 0, r = null;
      for (;;) {
        const blob = file.slice(offset, offset + CHUNK);
        const last = offset + blob.size >= file.size;
        r = await api()[k.upload](id, uid, dir, file.name, offset, await readBase64(blob), last);
        if (!r.ok) throw new Error(r.error);
        offset += blob.size;
        if (last) break;
      }
      toast(`'${r.path || file.name}'을(를) ${k.title}에 올렸습니다`);
    } catch (e) {
      toast(`'${file.name}'을(를) 올리지 못했습니다: ${e.message || e}`);
    } finally {
      DRIVE.uploading--;
    }
  }
  driveLoad(false);
}

(function hookDrive() {
  const prevFocus = window.roomFocus;
  window.roomFocus = (...a) => { const r = prevFocus && prevFocus(...a); driveUpdate(); return r; };
  const prev = window.onBackendEvent;
  window.onBackendEvent = (ev) => {
    if (ev && ev.type === "room_drive_changed") {
      if (ev.thread_id && ev.thread_id === DRIVE.thread && !$("#drive-panel")?.hidden) driveLoad(false);
      return;
    }
    return prev && prev(ev);
  };
  window.driveUpdate = driveUpdate;   // 2.9.11: app.js가 대화 폴더 정보를 받으면 부른다
  if (S.thread) driveUpdate();
})();
