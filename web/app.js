"use strict";
const $ = (id) => document.getElementById(id);
const AGENTS = { triage: "分診", investigator: "調查", repair_planner: "修復", safety_gate: "安全", single_agent: "值班" };
const FILES = { vault: "登入設定的資料夾", media: "圖片資料夾", backups: "備份資料夾", cleanup: "清理規則", cache: "快取設定", media_manifest: "圖片清單", static: "樣式檔資料夾", maintenance: "維護模式設定", access: "後台權限設定" };
const TOOLS = {
  probe_site: () => "檢查網站每個頁面",
  read_log: () => "讀今晚的網站紀錄",
  list_files: (a) => `查看${FILES[a.area] || "檔案"}`,
  read_config: (a) => `查看${FILES[a.name] || "設定"}`,
  search_runbook: () => "翻維運手冊",
  propose_repair: () => "提出修復方案",
};
const PAGES = { "/": "首頁", "/admin": "店長後台", "/static/site.css": "樣式檔", "/media/hero.svg": "首頁主圖", "/media/badge.svg": "營業中標誌" };
const TITLES = {
  awaiting_approval: "等你核准", no_action: "網站正常，不用修", handoff: "手冊沒有對應的修法，請真人處理", blocked: "安全檢查沒過，請真人接手", rejected: "你退回了這個方案",
  resolved: "修好了", failed: "動作已執行，但網站還沒恢復", error: "調查沒有完成", stale: "方案已過期，請重新調查",
};
// The agents read the English reason; people read this.
const REFUSALS = [
  [/Cite only runbooks/, "還沒翻過對應的手冊就提案，要先查手冊。"],
  [/stay broken/, "預演後還有地方沒修好，要再查一次手冊。"],
  [/not needed/, "網站其實不需要這些動作，和手冊的確認條件不符。"],
  [/healthy now/, "網站現在是正常的，不能修改。"],
  [/evidence_ids/, "引用的證據不存在。"],
  [/Unknown runbook/, "引用的手冊不存在。"],
];
const refusal = (reason) => (REFUSALS.find(([pattern]) => pattern.test(reason)) || [, "資料格式不對。"])[1];
let state;

const el = (tag, text, cls) => {
  const node = document.createElement(tag);
  if (text !== undefined) node.textContent = text;
  if (cls) node.className = cls;
  return node;
};
const list = (tag, items) => { const l = el(tag); l.append(...items.map((i) => el("li", i))); return l; };
const problemText = (row) => !row.problem ? "正常" : row.status !== 200 ? `壞了（${row.status}）` : "沒有快取";

async function post(url, body = {}) {
  const res = await fetch(url, { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) });
  if (!res.ok) throw new Error((await res.json()).error || "操作失敗，請再試一次。");
  return res;
}

function showPage(page) {
  document.querySelectorAll("[data-page]").forEach((b) => b.setAttribute("aria-pressed", String(b.dataset.page === page)));
  $("site").src = `/sandbox/${page}?r=${Date.now()}`;
}

function renderSite() {
  $("checks").replaceChildren(...state.site.map((row) => {
    const tr = el("tr");
    tr.append(el("td", PAGES[row.path] || row.path), el("td", problemText(row), row.problem ? "bad" : "good"));
    return tr;
  }));
  const broken = (path) => state.site.some((r) => r.path === path && r.problem);
  showPage((broken("/admin") && !broken("/")) || state.fault === "cleanup" ? "admin" : "");
}

function addLog(e) {
  let text = e.text?.replaceAll("`", "");
  if (e.kind === "call") text = (TOOLS[e.tool] || (() => e.tool))(e.args || {});
  else if (e.kind === "result") {
    if (!e.data || !(e.data.error || e.data.status === "rejected")) return;
    text = `程式退回：${refusal(e.data.reason || e.data.error)}`;
  }
  const li = el("li");
  li.append(el("span", AGENTS[e.agent] || "系統", "who"), el("span", text, e.kind === "error" ? "bad" : ""), el("time", `${(e.ms / 1000).toFixed(1)} 秒`));
  $("log").append(li);
}

function renderCase() {
  const run = state.run, box = $("case");
  box.hidden = !run || run.status === "investigating";
  if (box.hidden) return;
  box.className = run.status;
  const partly = run.status === "failed" && run.results?.length && !run.warnings.length;
  if (partly) box.className = "handoff";
  box.replaceChildren(el("h2", partly ? "修好一部分，其餘請真人處理" : TITLES[run.status] || run.status));
  const p = run.proposal;
  if (p) {
    box.append(el("h3", run.status === "handoff" ? "可能的原因" : "原因"), el("p", p.diagnosis.replaceAll("`", "")));
    if (p.actions.length) box.append(el("h3", run.results ? "已執行" : "核准後會做"), list("ol", run.results || run.action_labels));
    run.warnings.forEach((w) => box.append(el("p", w, "bad")));
  }
  if (run.verification) {
    const bad = run.verification.filter((r) => r.problem);
    box.append(el("h3", "驗證"), el("p", bad.length ? `仍有問題：${bad.map((r) => PAGES[r.path] || r.path).join("、")}` : "已模擬隔天的清理工作，網站仍然正常。"));
  }
  // Before approval these rows come from a trial run on a copy of the site.
  if (run.remaining?.length && !run.verification) {
    const waiting = run.status === "awaiting_approval";
    box.append(el("h3", waiting ? "核准後仍要真人處理" : "還沒修好的地方"), list("ul", run.remaining.map((r) => `${PAGES[r.path] || r.path}：${problemText(r)}`)));
  }
  if (run.related_log?.length && run.status !== "resolved") {
    box.append(el("h3", "相關的網站紀錄"));
    run.related_log.forEach((line) => box.append(el("p", line, "log-line")));
  }
  if (["handoff", "blocked"].includes(run.status) && run.evidence.length) {
    const checked = run.evidence.map((e) => (TOOLS[e.tool] || (() => e.tool))(e.args || {}));
    box.append(el("h3", "已經查過"), list("ul", [...new Set(checked)]));
  }
  const failed = run.checks.filter((c) => !c.ok);
  if (failed.length) box.append(el("h3", "沒通過的安全檢查"), list("ul", failed.map((c) => c.label)));
  if (run.status === "awaiting_approval") {
    const row = el("div", undefined, "decide"), yes = el("button", "核准並修復", "primary"), no = el("button", "退回");
    yes.onclick = () => act("/api/approve", { run_id: run.id });
    no.onclick = () => act("/api/reject", { run_id: run.id });
    row.append(yes, no); box.append(row);
  }
  const more = el("details"), cited = p ? run.evidence.filter((e) => p.evidence_ids.includes(e.id)) : run.evidence;
  more.append(el("summary", `查看證據與執行數據（${cited.length} 份證據）`));
  more.append(el("p", `${run.is_ai ? "模型" : "測試替身，不是 AI"}：${run.model}｜模型回合 ${run.llm_calls} 次｜耗時 ${(run.elapsed_ms / 1000).toFixed(1)} 秒｜token ${run.tokens ?? "未提供"}`));
  more.append(el("p", `通過的安全檢查：${run.checks.filter((c) => c.ok).length}/${run.checks.length}`), el("pre", JSON.stringify(cited, null, 2)));
  box.append(more);
}

function render() {
  $("backend").textContent = state.is_ai ? `本機模型：${state.model}` : "測試模式：目前由測試替身代打，不是 AI 的判斷";
  renderSite();
  $("log").replaceChildren();
  (state.run?.events || []).forEach(addLog);
  renderCase();
  if (!state.run) $("message").textContent = state.fault ? "網站壞了。艾莉不知道你選了哪一種故障。" : "先在網站那側選一種故障，或直接請艾莉巡一次。";
  else $("message").textContent = "";
  lock(state.busy);
}

function lock(busy) {
  document.querySelectorAll("button:not([data-page]),select").forEach((n) => { n.disabled = busy; });
  $("investigate").textContent = busy ? "調查中…" : "請艾莉調查";
}

async function act(url, body) {
  lock(true);
  try { await (await post(url, body)).json(); await load(); }
  catch (err) { await load().catch(() => lock(false)); $("message").textContent = err.message; }
}

async function investigate() {
  lock(true); $("log").replaceChildren(); $("case").hidden = true; $("message").textContent = "艾莉正在調查。";
  let failure = "";
  try {
    const reader = (await post("/api/investigate")).body.getReader(), decoder = new TextDecoder();
    let buffer = "";
    for (;;) {
      const { value, done } = await reader.read();
      if (done) break;
      buffer += decoder.decode(value, { stream: true });
      const lines = buffer.split("\n"); buffer = lines.pop();
      lines.filter(Boolean).map((l) => JSON.parse(l)).forEach((e) => { if (e.kind !== "done") addLog(e); });
    }
  } catch (err) { failure = err.message; }
  await load();
  if (failure) $("message").textContent = failure;
  else $("case").scrollIntoView({ block: "nearest" });
}

async function load() {
  const res = await fetch("/api/state");
  if (!res.ok) throw new Error("讀不到目前狀態，請重新整理。");
  state = await res.json();
  if (!$("fault").options.length) $("fault").append(...state.faults.map((f) => new Option(f.label, f.id)));
  if (state.fault) $("fault").value = state.fault;
  showHint();
  render();
}

function showHint() {
  $("fault-hint").textContent = `訪客會看到：${state.faults.find((f) => f.id === $("fault").value).visitor_sees}`;
}

$("fault").onchange = showHint;
document.querySelectorAll("[data-page]").forEach((b) => { b.onclick = () => showPage(b.dataset.page); });
$("break-form").onsubmit = (e) => { e.preventDefault(); act("/api/break", { fault: $("fault").value }); };
$("reset").onclick = () => act("/api/reset");
$("investigate").onclick = investigate;
load().catch((err) => { $("message").textContent = err.message; });
