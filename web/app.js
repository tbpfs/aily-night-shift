"use strict";
const $ = (id) => document.getElementById(id);
let lang = new URLSearchParams(location.search).get("lang") || localStorage.getItem("lang");
lang = lang === "en" ? "en" : "zh";
// t("...{0}", value) returns the English text when there is one, otherwise the original.
const t = (text, ...values) => ((lang === "en" && EN[text]) || text).replace(/\{(\d)\}/g, (_, i) => values[i]);
// Server text can be a known sentence, or "known sentence：detail、detail".
const server = (text) => {
  if (lang !== "en" || EN[text]) return t(text);
  const cut = text.indexOf("："), head = cut < 0 ? text : text.slice(0, cut), count = head.match(/^已補傳 (\d+) 個檔案$/);
  const start = count ? t("已補傳 {0} 個檔案", count[1]) : t(head);
  return cut < 0 ? start : `${start}: ${text.slice(cut + 1).split("、").map((part) => t(part)).join(", ")}`;
};
const AGENTS = { triage: "分診", investigator: "調查", repair_planner: "修復", safety_gate: "安全", single_agent: "值班" };
const FILES = { vault: "登入設定的資料夾", media: "圖片資料夾", backups: "備份資料夾", cleanup: "清理規則", cache: "快取設定", media_manifest: "圖片清單", static: "樣式檔資料夾", maintenance: "維護模式設定", access: "後台權限設定" };
const TOOLS = {
  probe_site: () => t("檢查網站每個頁面"),
  read_log: () => t("讀今晚的網站紀錄"),
  list_files: (a) => t("查看{0}", t(FILES[a.area] || "檔案")),
  read_config: (a) => t("查看{0}", t(FILES[a.name] || "設定")),
  search_runbook: () => t("翻維運手冊"),
  propose_repair: () => t("提出修復方案"),
};
const PAGES = { "/": "首頁", "/admin": "店長後台", "/static/site.css": "樣式檔", "/media/hero.svg": "首頁主圖", "/media/badge.svg": "營業中標誌" };
const TITLES = {
  awaiting_approval: "等你核准", no_action: "網站正常，不用修", handoff: "手冊沒有對應的修法，請真人處理", blocked: "安全檢查沒過，請真人接手", rejected: "你退回了這個方案",
  approved: "已核准，修復沒有完成", resolved: "修好了", failed: "動作已執行，但網站還沒恢復", error: "調查沒有完成", stale: "方案已過期，請重新調查",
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
const refusal = (reason) => t((REFUSALS.find(([pattern]) => pattern.test(reason)) || [, "資料格式不對。"])[1]);
const GROUPS = { real: "真實故障", easy: "單一故障", hard: "難題", scale: "擴充題" };
const faultName = (f) => t(f.label).replace(/^[^：:]{2,5}[：:]\s*/, "").replace(/^[a-z]/, (c) => c.toUpperCase());
const pageName = (path) => t(PAGES[path] || path);
let state;

const el = (tag, text, cls) => {
  const node = document.createElement(tag);
  if (text !== undefined) node.textContent = text;
  if (cls) node.className = cls;
  return node;
};
const list = (tag, items) => { const l = el(tag); l.append(...items.map((i) => el("li", i))); return l; };
const problemText = (row) => !row.problem ? t("正常") : row.status !== 200 ? t("壞了（{0}）", row.status) : t(row.problem.startsWith("cache") ? "沒有快取" : "檔案打不開");

async function post(url, body = {}) {
  const res = await fetch(url, { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) });
  if (!res.ok) throw new Error(server((await res.json()).error || "操作失敗，請再試一次。"));
  return res;
}

function showPage(page) {
  document.querySelectorAll("[data-page]").forEach((b) => b.setAttribute("aria-pressed", String(b.dataset.page === page)));
  $("site").src = `/sandbox/${page}?lang=${lang}&r=${Date.now()}`;
}

function renderSite() {
  $("checks").replaceChildren(...state.site.map((row) => {
    const tr = el("tr");
    tr.append(el("td", pageName(row.path)), el("td", problemText(row), row.problem ? "bad" : "good"));
    return tr;
  }));
  const broken = (path) => state.site.some((r) => r.path === path && r.problem);
  showPage((broken("/admin") && !broken("/")) || state.fault === "cleanup" ? "admin" : "");
}

function addLog(e) {
  let text = e.text && server(e.text.replaceAll("`", ""));
  if (e.kind === "call") text = (TOOLS[e.tool] || (() => e.tool))(e.args || {});
  else if (e.kind === "result") {
    if (!e.data || !(e.data.error || e.data.status === "rejected")) return;
    text = t("程式退回：{0}", refusal(e.data.reason || e.data.error));
  }
  const li = el("li");
  li.append(el("span", t(AGENTS[e.agent] || "系統"), "who"), el("span", text, e.kind === "error" ? "bad" : ""), el("time", t("{0} 秒", (e.ms / 1000).toFixed(1))));
  $("log").append(li);
}

function renderCase() {
  const run = state.run, box = $("case");
  box.hidden = !run || run.status === "investigating";
  if (box.hidden) return;
  box.className = run.status;
  const partly = run.status === "failed" && run.results?.length && !run.warnings.length;
  if (partly) box.className = "handoff";
  box.replaceChildren(el("h2", t(partly ? "修好一部分，其餘請真人處理" : TITLES[run.status] || run.status)));
  const p = run.proposal;
  if (p) {
    box.append(el("h3", t(run.status === "handoff" ? "可能的原因" : "原因")), el("p", server(p.diagnosis.replaceAll("`", ""))));
    if (p.actions.length) box.append(el("h3", t(run.results ? "已執行" : "核准後會做")), list("ol", (run.results || run.action_labels).map(server)));
    run.warnings.forEach((w) => box.append(el("p", server(w), "bad")));
  }
  if (run.verification) {
    const bad = run.verification.filter((r) => r.problem);
    box.append(el("h3", t("驗證")), el("p", bad.length ? t("仍有問題：{0}", bad.map((r) => pageName(r.path)).join(t("、"))) : t("已模擬隔天的清理工作，網站仍然正常。")));
  }
  // Before approval these rows come from a trial run on a copy of the site.
  if (run.remaining?.length && !run.verification) {
    const waiting = run.status === "awaiting_approval";
    box.append(el("h3", t(waiting ? "核准後仍要真人處理" : "還沒修好的地方")), list("ul", run.remaining.map((r) => pageName(r.path) + t("：") + problemText(r))));
  }
  if (run.related_log?.length && run.status !== "resolved") {
    box.append(el("h3", t("相關的網站紀錄")));
    run.related_log.forEach((line) => box.append(el("p", line, "log-line")));
  }
  if (["handoff", "blocked"].includes(run.status) && run.evidence.length) {
    const checked = run.evidence.map((e) => (TOOLS[e.tool] || (() => e.tool))(e.args || {}));
    box.append(el("h3", t("已經查過")), list("ul", [...new Set(checked)]));
  }
  const failed = run.checks.filter((c) => !c.ok);
  if (failed.length) box.append(el("h3", t("沒通過的安全檢查")), list("ul", failed.map((c) => server(c.label))));
  if (run.status === "awaiting_approval") {
    const row = el("div", undefined, "decide"), yes = el("button", t("核准並修復"), "primary"), no = el("button", t("退回"));
    yes.onclick = () => act("/api/approve", { run_id: run.id });
    no.onclick = () => act("/api/reject", { run_id: run.id });
    row.append(yes, no); box.append(row);
  }
  const more = el("details"), cited = p ? run.evidence.filter((e) => p.evidence_ids.includes(e.id)) : run.evidence;
  more.append(el("summary", t("查看證據與執行數據（{0} 份證據）", cited.length)));
  more.append(el("p", t("{0}：{1}｜模型回合 {2} 次｜耗時 {3} 秒｜token {4}", t(run.is_ai ? "模型" : "測試替身，不是 AI"), run.model, run.llm_calls, (run.elapsed_ms / 1000).toFixed(1), run.tokens ?? t("未提供"))));
  more.append(el("p", t("通過的安全檢查：{0}/{1}", run.checks.filter((c) => c.ok).length, run.checks.length)), el("pre", JSON.stringify(cited, null, 2)));
  box.append(more);
}

function render() {
  $("backend").textContent = state.is_ai ? t("本機模型：{0}", state.model) : t("測試模式：目前由測試替身代打，不是 AI 的判斷");
  renderSite();
  $("log").replaceChildren();
  (state.run?.events || []).forEach(addLog);
  renderCase();
  if (!state.run) $("message").textContent = t(state.fault ? "網站壞了。艾莉不知道你選了哪一種故障。" : "先在網站那側選一種故障，或直接請艾莉巡一次。");
  else $("message").textContent = "";
  lock(state.busy);
}

function lock(busy) {
  document.querySelectorAll("button:not([data-page]),select").forEach((n) => { n.disabled = busy; });
  $("investigate").textContent = t(busy ? "調查中…" : "請艾莉調查");
}

async function act(url, body) {
  lock(true);
  try { await (await post(url, body)).json(); await load(); }
  catch (err) { await load().catch(() => lock(false)); $("message").textContent = err.message; }
}

async function investigate() {
  lock(true); $("log").replaceChildren(); $("case").hidden = true; $("message").textContent = t("艾莉正在調查。");
  let failure = "";
  try {
    const reader = (await post("/api/investigate", { lang })).body.getReader(), decoder = new TextDecoder();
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
  if (!res.ok) throw new Error(t("讀不到目前狀態，請重新整理。"));
  state = await res.json();
  if (!$("fault").options.length) fillFaults();
  if (state.fault) $("fault").value = state.fault;
  showHint();
  render();
  await showPast();
}

function fillFaults() {
  const chosen = $("fault").value;
  $("fault").replaceChildren(...Object.entries(GROUPS).map(([level, name]) => {
    const group = el("optgroup");
    group.label = t(name);
    group.append(...state.faults.filter((f) => f.level === level).map((f) => new Option(faultName(f), f.id)));
    return group;
  }));
  if (chosen) $("fault").value = chosen;
}

async function showPast() {
  const res = await fetch("/api/history"), runs = res.ok ? await res.json() : [], box = $("past");
  box.hidden = !runs.length;
  box.querySelector("summary").textContent = t("過去的處理紀錄（{0} 次）", runs.length);
  box.querySelector("ul").replaceChildren(...runs.map((run) => {
    const li = el("li"), fault = state.faults.find((f) => f.id === run.drill);
    const when = new Date(run.started).toLocaleString(lang === "en" ? "en-GB" : "zh-TW", { dateStyle: "short", timeStyle: "short" });
    li.append(el("time", when), el("span", `${fault ? faultName(fault) : t("手動檢查")}${t("：")}${t(TITLES[run.status] || run.status)}`));
    return li;
  }));
}

function applyLang() {
  document.documentElement.lang = lang === "en" ? "en" : "zh-Hant";
  document.title = t("艾莉的 AI 夜班");
  document.querySelectorAll("[data-t]").forEach((n) => { n.dataset.zh ||= n.textContent; n.textContent = t(n.dataset.zh); });
  document.querySelectorAll("[data-t-attr]").forEach((n) => { const a = n.dataset.tAttr; n.dataset.zh ||= n.getAttribute(a); n.setAttribute(a, t(n.dataset.zh)); });
  $("lang").textContent = lang === "en" ? "繁體中文" : "English";
  $("lang").lang = lang === "en" ? "zh-Hant" : "en";
}

function showHint() {
  $("fault-hint").textContent = t("訪客會看到：{0}", t(state.faults.find((f) => f.id === $("fault").value).visitor_sees));
}

$("fault").onchange = showHint;
$("lang").onclick = () => {
  lang = lang === "en" ? "zh" : "en";
  localStorage.setItem("lang", lang);
  applyLang(); fillFaults(); showHint(); render(); showPast();
};
applyLang();
document.querySelectorAll("[data-page]").forEach((b) => { b.onclick = () => showPage(b.dataset.page); });
$("break-form").onsubmit = (e) => { e.preventDefault(); act("/api/break", { fault: $("fault").value }); };
$("reset").onclick = () => act("/api/reset");
$("investigate").onclick = investigate;
load().catch((err) => { $("message").textContent = err.message; });
