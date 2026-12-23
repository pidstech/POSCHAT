/* SPDX-FileCopyrightText: 2026 Beomjoon Kim
   SPDX-License-Identifier: AGPL-3.0-only */
/* 2.9.11 Agents: 사이드바의 Agents 화면 — 나만의 에이전트(이름·설명·지시문·모델·권한)를 만들고 고치고 지운다.
   만든 에이전트는 입력란의 에이전트 선택(app.js renderThreadAgent)에서 모델처럼 대화마다 고른다. 저장은 agents_store.py */
const AGENTS = { editing: null };   // 고치는 중인 에이전트 id("" 새로 만들기, null 목록만)

PAGES.agents = { title: "Agents", button: "#btn-agents", render: (panel) => agentsRender(panel) };

window.agentsOpen = (editId = null) => {
  AGENTS.editing = editId;
  pageOpen("agents");
};

function agentsModelOptions(selected) {
  const models = typeof modeModels === "function" ? modeModels() : [];
  const opts = [h("option", { value: "" }, "대화 모델을 따름")];
  for (const m of models) opts.push(h("option", { value: m.id }, m.label));
  if (selected && !models.some((m) => m.id === selected)) opts.push(h("option", { value: selected }, `${selected} (지금 이용 방식에 없음)`));
  const sel = h("select", { "aria-label": "모델" }, ...opts);
  sel.value = selected || "";
  return sel;
}

function agentsForm(panel, agent) {
  const a = agent || { name: "", description: "", instructions: "", model: "", permission: "full" };
  const name = h("input", { type: "text", maxlength: 40, value: a.name, placeholder: "예: 논문 리뷰어", "aria-label": "이름" });
  const desc = h("input", { type: "text", maxlength: 200, value: a.description || "", placeholder: "한 줄 설명 (선택)", "aria-label": "설명" });
  const instr = h("textarea", { rows: 8, maxlength: 8000, "aria-label": "지시문",
    placeholder: "이 에이전트가 늘 따를 지시를 적으세요.\n예: 논문 PDF를 읽고 기여·방법·한계를 표로 정리한다. 근거는 쪽 번호와 함께 든다." });
  instr.value = a.instructions || "";
  const model = agentsModelOptions(a.model);
  const perm = h("select", { "aria-label": "권한" },
    h("option", { value: "full" }, "기본 에이전트와 같음 (파일 수정·명령 실행은 설정대로 승인)"),
    h("option", { value: "read" }, "읽기 전용 (읽고 찾기만, 파일 수정·명령 실행 안 함)"));
  perm.value = a.permission || "full";
  const save = async (btn) => {
    btn.disabled = true;
    const r = await api().agent_save({ id: agent ? agent.id : "", name: name.value, description: desc.value,
      instructions: instr.value, model: model.value, permission: perm.value });
    btn.disabled = false;
    if (!r.ok) return toast(r.error || "저장하지 못했습니다");
    S.agents = r.agents || [];
    AGENTS.editing = null;
    toast(agent ? "에이전트를 고쳤습니다" : `'${r.agent.name}' 에이전트를 만들었습니다. 입력란에서 고를 수 있습니다`);
    renderThreadAgent();
    agentsRender(panel);
  };
  return h("div", { class: "po-card agents-form" },
    h("b", {}, agent ? `'${agent.name}' 고치기` : "새 에이전트"),
    h("label", { class: "field" }, h("span", {}, "이름"), name),
    h("label", { class: "field" }, h("span", {}, "설명"), desc),
    h("label", { class: "field" }, h("span", {}, "지시문"), instr),
    h("label", { class: "field" }, h("span", {}, "모델"), model),
    h("small", { class: "muted" }, "모델을 정하면 이 에이전트를 고를 때 대화 모델도 그 모델로 바뀝니다."),
    h("label", { class: "field" }, h("span", {}, "권한"), perm),
    h("div", { class: "row", style: "gap:6px;margin-top:10px" },
      h("button", { class: "btn primary", type: "button", onclick: (e) => save(e.target) }, agent ? "저장" : "만들기"),
      h("button", { class: "btn", type: "button", onclick: () => { AGENTS.editing = null; agentsRender(panel); } }, "취소")));
}

async function agentsUse(agentId) {
  if (typeof pageLeave === "function") pageLeave();
  if (!S.currentId) return;
  if (S.thread && S.thread.room) await newThread();
  await chooseThreadAgent(agentId);
  $("#input").focus();
}

function agentsDelete(panel, agent) {
  if (!confirm(`'${agent.name}' 에이전트를 지울까요? 이 에이전트를 고른 대화는 기본 에이전트로 일합니다.`)) return;
  api().agent_delete(agent.id).then((r) => {
    if (!r.ok) return toast(r.error || "지우지 못했습니다");
    S.agents = r.agents || [];
    toast("지웠습니다");
    renderThreadAgent();
    agentsRender(panel);
  });
}

async function agentsRender(panel) {
  try {
    const r = await api().agents_list();
    if (r && r.ok) S.agents = r.agents || [];
  } catch (e) { /* 받아 둔 목록으로 */ }
  const agents = S.agents || [];
  const editing = AGENTS.editing;
  const intro = pageIntro("Agents",
    "나만의 에이전트를 만들어 두고, 입력란의 에이전트 선택에서 모델처럼 골라 씁니다. 지시문·모델·권한은 에이전트마다 정하고, 고른 에이전트는 대화마다 저장됩니다.",
    editing === null ? h("button", { class: "btn primary", type: "button", onclick: () => { AGENTS.editing = ""; agentsRender(panel); } }, "새 에이전트") : null);
  const card = (title, sub, ...actions) => h("div", { class: "po-card agents-item" },
    h("div", { class: "agents-item-head" }, h("b", {}, title), sub ? h("small", { class: "muted" }, sub) : null),
    h("div", { class: "row", style: "gap:6px;flex-wrap:wrap;margin-top:6px" }, ...actions));
  const useBtn = (id) => h("button", { class: "btn", type: "button", onclick: () => agentsUse(id) }, "이 대화에서 쓰기");
  const items = [
    card("기본 에이전트", "작업 폴더의 파일을 읽고, 고치고, 명령을 실행하며 작업합니다. 지시문 없음.", useBtn("default")),
    card("일반 대화", "파일을 다루지 않고 대화만 합니다.", useBtn("none")),
  ];
  for (const a of agents) {
    if (editing === a.id) { items.push(agentsForm(panel, a)); continue; }
    const meta = [a.description, a.model ? `모델: ${(modeModels().find((m) => m.id === a.model) || {}).label || a.model}` : "대화 모델을 따름",
      a.permission === "read" ? "읽기 전용" : null].filter(Boolean).join(" · ");
    items.push(card(a.name, meta, useBtn(a.id),
      h("button", { class: "btn", type: "button", onclick: () => { AGENTS.editing = a.id; agentsRender(panel); } }, "고치기"),
      h("button", { class: "btn danger", type: "button", onclick: () => agentsDelete(panel, a) }, "지우기")));
  }
  fill(panel, intro, editing === "" ? agentsForm(panel, null) : null,
    h("div", { class: "agents-list" }, ...items),
    agents.length ? null : h("p", { class: "muted" }, "아직 만든 에이전트가 없습니다. '새 에이전트'로 만들어 보세요."));
}

$("#btn-agents")?.addEventListener("click", () => agentsOpen(null));
