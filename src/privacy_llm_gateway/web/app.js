// Lumora Assistant: plain JavaScript, no dependencies, no build step.
// Talks to /api/assistant/stream (server-sent events) and draws the source viewer and the
// inspector from what the backend did for THIS question.
"use strict";

const $ = (s, root = document) => root.querySelector(s);
const $$ = (s, root = document) => [...root.querySelectorAll(s)];

const SUGGESTIONS = [
  { q: "Wie viele Urlaubstage habe ich bei einer Vier-Tage-Woche?", note: "internal · PDF policy" },
  { q: "What is the total contract value with Helvion AG and who is our contact there?", note: "confidential · sales only" },
  { q: "Quelle est la fourchette de salaire d'un développeur confirmé ?", note: "restricted · never leaves the company" },
  { q: "When is the general availability of Project Nightjar?", note: "confidential · engineering" },
  { q: "Was war die Ursache des Ausfalls INC-4471?", note: "PDF post-mortem · keyword search" },
  { q: "Puis-je travailler depuis Lisbonne pendant deux semaines ?", note: "cross-lingual · FR → EN doc" },
];
const WHERE = { input: "local", retrieval: "mixed", gate: "local", masking: "local", llm: "external", answer: "local" };
const STEP_COLORS = { input: "#8f8d87", retrieval: "#2459c7", gate: "#18794e", masking: "#8a63d2", llm: "#b25e09", answer: "#5b5bd6" };
const AVATAR_COLORS = ["#5b5bd6", "#18794e", "#b25e09", "#c22a2a", "#2459c7", "#8a63d2"];

// ---------- icons (inline SVG, Lucide-style paths) ----------
const ICONS = {
  sidebar: '<rect x="3" y="4" width="18" height="16" rx="2"/><path d="M9 4v16"/>',
  plus: '<path d="M12 5v14M5 12h14"/>',
  activity: '<path d="M22 12h-4l-3 9L9 3l-3 9H2"/>',
  external: '<path d="M15 3h6v6M10 14 21 3M18 13v6a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2V8a2 2 0 0 1 2-2h6"/>',
  moon: '<path d="M21 12.8A9 9 0 1 1 11.2 3a7 7 0 0 0 9.8 9.8z"/>',
  shield: '<path d="M12 22s8-4 8-10V5l-8-3-8 3v7c0 6 8 10 8 10z"/><path d="m9 12 2 2 4-4"/>',
  "arrow-up": '<path d="M12 19V5M5 12l7-7 7 7"/>',
  stop: '<rect x="7" y="7" width="10" height="10" rx="1.5" fill="currentColor" stroke="none"/>',
  file: '<path d="M14 2H6a2 2 0 0 0-2 2v16a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V8z"/><path d="M14 2v6h6M8 13h8M8 17h5"/>',
  search: '<circle cx="11" cy="11" r="7"/><path d="m21 21-4.3-4.3"/>',
  x: '<path d="M18 6 6 18M6 6l12 12"/>',
  copy: '<rect x="9" y="9" width="13" height="13" rx="2"/><path d="M5 15H4a2 2 0 0 1-2-2V4a2 2 0 0 1 2-2h9a2 2 0 0 1 2 2v1"/>',
  check: '<path d="M20 6 9 17l-5-5"/>',
  chevron: '<path d="m9 18 6-6-6-6"/>',
  lock: '<rect x="4" y="11" width="16" height="10" rx="2"/><path d="M8 11V7a4 4 0 0 1 8 0v4"/>',
  zap: '<path d="M13 2 3 14h9l-1 8 10-12h-9z"/>',
  graph: '<circle cx="6" cy="6" r="3"/><circle cx="18" cy="18" r="3"/><path d="M6 9v3a3 3 0 0 0 3 3h6"/>',
  download: '<path d="M21 15v4a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2v-4M7 10l5 5 5-5M12 15V3"/>',
};
const icon = (name) => `<svg viewBox="0 0 24 24" aria-hidden="true">${ICONS[name] || ""}</svg>`;
function hydrateIcons(root = document) {
  for (const e of $$("[data-icon]", root)) { e.insertAdjacentHTML("afterbegin", icon(e.dataset.icon)); e.removeAttribute("data-icon"); }
}

// ---------- helpers ----------
const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
function el(tag, cls, html) { const e = document.createElement(tag); if (cls) e.className = cls; if (html != null) e.innerHTML = html; return e; }
const badge = (c) => `<span class="badge ${esc(c)}">${esc(c)}</span>`;
const fmt = (f) => `<span class="fmt ${esc(f)}">${esc(String(f || "").toUpperCase())}</span>`;
const fmtMs = (ms) => (ms == null ? "–" : ms >= 1000 ? (ms / 1000).toFixed(1) + " s" : Math.round(ms) + " ms");
const initials = (name) => name.split(/\s+/).map((p) => p[0]).join("").slice(0, 2).toUpperCase();
const highlightPlaceholders = (escaped) => escaped.replace(/&lt;[A-Z_]+_\d+&gt;|\[[A-Z_]{3,}\]/g, (m) => `<span class="ph">${m}</span>`);
const uid = () => Math.random().toString(36).slice(2, 10);

// Safe mini-markdown: escape first, then add a few constructs.
function renderMarkdown(text) {
  const lines = esc(text).split("\n");
  let html = "", list = null;
  const inline = (s) => s
    .replace(/\*\*(.+?)\*\*/g, "<strong>$1</strong>")
    .replace(/`([^`]+)`/g, "<code>$1</code>")
    .replace(/\[(\d+)\]/g, '<button class="cite" type="button" data-n="$1">$1</button>');
  for (const raw of lines) {
    const h = raw.match(/^#{1,4}\s+(.*)$/);
    const ul = raw.match(/^\s*[-*•]\s+(.*)$/);
    const ol = raw.match(/^\s*\d+[.)]\s+(.*)$/);
    const kind = ul ? "ul" : ol ? "ol" : null;
    if (list && kind !== list) { html += `</${list}>`; list = null; }
    if (kind) { if (!list) { html += `<${kind}>`; list = kind; } html += `<li>${inline((ul || ol)[1])}</li>`; continue; }
    if (h) html += `<h4>${inline(h[1])}</h4>`;
    else if (raw.trim()) html += `<p>${inline(raw)}</p>`;
  }
  if (list) html += `</${list}>`;
  return html || "<p></p>";
}

// ---------- state ----------
const state = {
  config: {}, users: [], me: null,
  // Chat history is kept in this browser (localStorage), separately per identity, like the
  // history of a desktop assistant. The full prompt sent to the LLM is NOT stored with it:
  // it contains every retrieved passage. Production would keep history server-side under the
  // same access rules as the documents.
  chats: loadChats(),
  chatId: null, controller: null, docCache: new Map(),
  panel: { response: null, docId: null, focusChunk: null },
};
function loadChats() {
  try { return JSON.parse(localStorage.getItem("lumora.chats.v2") || "[]"); } catch { return []; }
}
function slim(res) {
  if (!res) return res;
  return { ...res, steps: res.steps.map((s) => s.id === "masking" ? { ...s, detail: { ...s.detail, llm_messages: undefined } } : s) };
}
function saveChats() {
  state.chats = state.chats.slice(0, 60);
  const data = state.chats.map((c) => ({ ...c, turns: c.turns.map((t) => ({ ...t, res: slim(t.res) })) }));
  try { localStorage.setItem("lumora.chats.v2", JSON.stringify(data)); }
  catch { state.chats = state.chats.slice(0, 20); }  // storage full: keep the newest only
}
const currentChat = () => state.chats.find((c) => c.id === state.chatId);
const me = () => state.users.find((u) => u.id === state.me);

// ---------- boot ----------
async function boot() {
  hydrateIcons();
  applyTheme(localStorage.getItem("lumora.theme") || "system");
  const [config, users] = await Promise.all([
    fetch("/api/config").then((r) => r.json()),
    fetch("/api/users").then((r) => (r.ok ? r.json() : [])),
  ]);
  state.config = config; state.users = users;
  state.me = users.some((u) => u.id === localStorage.getItem("lumora.user")) ? localStorage.getItem("lumora.user") : users[0]?.id;
  const model = (config.model || "").split("/").pop();
  $("#model-pill").innerHTML = `${icon("zap")}${esc(model)}`;
  $("#fine-model").textContent = model;
  $("#open-langfuse").href = config.langfuse_url || "#";
  renderAccount(); renderHistory(); newChat();
  bindEvents();
}

function bindEvents() {
  $("#composer").addEventListener("submit", (e) => { e.preventDefault(); state.controller ? stop() : send($("#input").value); });
  const input = $("#input");
  input.addEventListener("keydown", (e) => { if (e.key === "Enter" && !e.shiftKey && !e.isComposing) { e.preventDefault(); if (!state.controller) send(input.value); } });
  input.addEventListener("input", autosize);
  $("#new-chat").addEventListener("click", newChat);
  $("#collapse").addEventListener("click", () => $("#app").classList.add("collapsed"));
  $("#expand").addEventListener("click", () => $("#app").classList.remove("collapsed"));
  $("#close-panel").addEventListener("click", closePanel);
  $("#theme").addEventListener("click", () => {
    const order = ["system", "light", "dark"];
    applyTheme(order[(order.indexOf(document.documentElement.dataset.theme) + 1) % 3]);
  });
  $("#account").addEventListener("click", (e) => { e.stopPropagation(); $("#identity-menu").hidden = !$("#identity-menu").hidden; });
  document.addEventListener("click", (e) => { if (!e.target.closest(".account-wrap")) $("#identity-menu").hidden = true; });
  for (const t of $$(".tab")) t.addEventListener("click", () => showTab(t.dataset.tab));
  document.addEventListener("keydown", (e) => {
    if (e.key === "Escape") closePanel();
    if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === "k") { e.preventDefault(); newChat(); }
  });
}

function applyTheme(t) {
  document.documentElement.dataset.theme = t;
  localStorage.setItem("lumora.theme", t);
  $("#theme-label").textContent = `Theme: ${t}`;
}
function autosize() { const i = $("#input"); i.style.height = "auto"; i.style.height = Math.min(i.scrollHeight, 200) + "px"; }

// ---------- identity ----------
function avatar(u) {
  const color = AVATAR_COLORS[state.users.indexOf(u) % AVATAR_COLORS.length];
  return `<span class="avatar" style="background:${color}">${esc(initials(u.name))}</span>`;
}
function renderAccount() {
  const u = me(); if (!u) return;
  $("#account").innerHTML = `${avatar(u)}<span class="who"><div class="name">${esc(u.name)}</div><div class="role">${esc(u.title)}</div></span>${badge(u.clearance)}`;
  const list = $("#identity-list"); list.innerHTML = "";
  for (const other of state.users) {
    const b = el("button", "account", `${avatar(other)}<span class="who"><div class="name">${esc(other.name)}</div><div class="role">${esc(other.title)} · ${esc(other.groups.join(", "))}</div></span>${badge(other.clearance)}`);
    if (other.id === state.me) b.style.background = "var(--bg-sunken)";
    b.addEventListener("click", () => {
      state.me = other.id; localStorage.setItem("lumora.user", other.id);
      $("#identity-menu").hidden = true; renderAccount(); renderHistory(); newChat();
    });
    list.appendChild(b);
  }
}

// ---------- history ----------
function renderHistory() {
  const nav = $("#history"); nav.innerHTML = "";
  const mine = state.chats.filter((c) => c.user_id === state.me).sort((a, b) => (b.updated || 0) - (a.updated || 0));
  if (!mine.length) { nav.innerHTML = `<div class="empty-hint">No chats yet as ${esc(me()?.name || "")}.</div>`; return; }
  const day = 864e5, now = Date.now();
  const group = (t) => (now - (t || 0) < day ? "Today" : now - (t || 0) < 7 * day ? "Previous 7 days" : "Older");
  let last = null;
  for (const c of mine) {
    const g = group(c.updated);
    if (g !== last) { nav.appendChild(el("div", "group", g)); last = g; }
    const row = el("div", `item${c.id === state.chatId ? " active" : ""}`);
    const b = el("button", "open", esc(c.title)); b.type = "button"; b.title = c.title;
    b.addEventListener("click", () => openChat(c.id));
    const del = el("button", "del icon-btn", icon("x")); del.type = "button"; del.title = "Delete chat";
    del.addEventListener("click", (e) => {
      e.stopPropagation(); state.chats = state.chats.filter((x) => x.id !== c.id); saveChats();
      if (state.chatId === c.id) newChat(); else renderHistory();
    });
    row.append(b, del); nav.appendChild(row);
  }
}
function newChat() {
  stop(); state.chatId = null; closePanel();
  $("#chat-title").textContent = "New chat";
  const t = $("#thread"); t.innerHTML = "";
  const u = me();
  const w = el("div", "welcome", `<h1>${u ? `Hi ${esc(u.name.split(" ")[0])}, what do you need?` : "Lumora Assistant"}</h1>
    <p>Answers come only from documents you may read, with sources you can open. Personal data is masked before anything leaves Lumora.</p>
    <div class="suggestions"></div>`);
  for (const s of SUGGESTIONS) {
    const b = el("button", "suggestion", `<span class="q">${esc(s.q)}</span><span class="note">${icon("file")}${esc(s.note)}</span>`);
    b.type = "button"; b.addEventListener("click", () => send(s.q));
    $(".suggestions", w).appendChild(b);
  }
  t.appendChild(w); renderHistory(); $("#input").focus();
}
function openChat(id) {
  stop(); closePanel();
  const c = state.chats.find((x) => x.id === id); if (!c) return;
  state.chatId = id; $("#chat-title").textContent = c.title;
  $("#thread").innerHTML = "";
  for (const turn of c.turns) {
    addUserMessage(turn.q);
    const view = addAssistantMessage();
    if (turn.res) finish(view, turn.res, turn.total_ms); else view.answer.innerHTML = '<div class="error-box">Stopped.</div>';
  }
  renderHistory();
}

// ---------- chat ----------
function addUserMessage(text) {
  $(".welcome")?.remove();
  const m = el("div", "msg user"); m.appendChild(el("div", "bubble", esc(text)));
  $("#thread").appendChild(m); return m;
}

function addAssistantMessage() {
  const m = el("div", "msg assistant", `<div class="logo">L</div><div class="body">
      <div class="progress"><span class="spinner"></span><span class="shimmer">Thinking</span></div>
      <div class="steps-live steps-mini" hidden></div>
      <div class="answer streaming"></div>
      <div class="sources"></div><div class="actions"></div></div>`);
  $("#thread").appendChild(m);
  return { root: m, progress: $(".progress", m), live: $(".steps-live", m), answer: $(".answer", m),
           sources: $(".sources", m), actions: $(".actions", m), text: "", steps: [], srcs: [] };
}

function scrollToBottom(force) {
  const s = $("#scroll");
  if (force || s.scrollHeight - s.scrollTop - s.clientHeight < 160) s.scrollTop = s.scrollHeight;
}

async function send(text) {
  text = text.trim(); if (!text || state.controller || !state.me) return;
  $("#input").value = ""; autosize();
  let chat = currentChat();
  if (!chat) {
    chat = { id: uid(), user_id: state.me, title: text.length > 48 ? text.slice(0, 46) + "…" : text, turns: [], updated: Date.now() };
    state.chats.unshift(chat); state.chatId = chat.id; $("#chat-title").textContent = chat.title;
  }
  const history = chat.turns.filter((t) => t.res).flatMap((t) => [
    { role: "user", content: t.q }, { role: "assistant", content: t.res.answer }]);
  // Passages cited in the last answer: a hint for follow-ups; the server re-checks them with RLS.
  const lastRes = chat.turns.filter((t) => t.res).pop()?.res;
  const contextChunks = (lastRes?.sources || []).filter((s) => s.cited).map((s) => s.chunk_id);
  const turn = { q: text, res: null }; chat.turns.push(turn); chat.updated = Date.now();
  state.chats = [chat, ...state.chats.filter((c) => c !== chat)]; saveChats(); renderHistory();

  addUserMessage(text);
  const view = addAssistantMessage();
  scrollToBottom(true);
  setBusy(true);
  const controller = new AbortController(); state.controller = controller;
  let raf = 0;
  const paint = () => { raf = 0; view.answer.innerHTML = renderMarkdown(view.text); bindCites(view); scrollToBottom(); };

  try {
    const resp = await fetch("/api/assistant/stream", {
      method: "POST", headers: { "Content-Type": "application/json" }, signal: controller.signal,
      body: JSON.stringify({ user_id: state.me, messages: [...history, { role: "user", content: text }], context_chunks: contextChunks }),
    });
    if (!resp.ok) { const e = await resp.json().catch(() => ({})); throw new Error(e.error?.message || `HTTP ${resp.status}`); }
    for await (const ev of readSSE(resp)) {
      if (ev.type === "progress") setProgress(view, ev.label);
      else if (ev.type === "step") addLiveStep(view, ev.step);
      else if (ev.type === "sources") { view.srcs = ev.sources; renderSourceCards(view, ev.sources, false); }
      else if (ev.type === "token") {
        if (!view.text) view.progress.hidden = true;
        view.text += ev.text; if (!raf) raf = requestAnimationFrame(paint);
      } else if (ev.type === "done") { turn.res = ev.response; turn.total_ms = ev.total_ms; saveChats(); finish(view, ev.response, ev.total_ms); }
      else if (ev.type === "error") throw new Error(ev.message);
    }
  } catch (err) {
    view.progress.hidden = true; view.answer.classList.remove("streaming");
    view.answer.insertAdjacentHTML("beforeend", err.name === "AbortError"
      ? '<p class="hint">Stopped.</p>' : `<div class="error-box">The assistant could not answer: ${esc(err.message)}</div>`);
  } finally {
    if (raf) cancelAnimationFrame(raf);
    state.controller = null; setBusy(false);
  }
}

async function* readSSE(resp) {
  const reader = resp.body.getReader(); const dec = new TextDecoder(); let buf = "";
  for (;;) {
    const { value, done } = await reader.read(); if (done) break;
    buf += dec.decode(value, { stream: true });
    let i;
    while ((i = buf.indexOf("\n\n")) >= 0) {
      const block = buf.slice(0, i); buf = buf.slice(i + 2);
      const data = block.split("\n").filter((l) => l.startsWith("data:")).map((l) => l.slice(5).trimStart()).join("\n");
      if (data) yield JSON.parse(data);
    }
  }
}

function stop() { if (state.controller) state.controller.abort(); }
function setBusy(busy) {
  const b = $("#send"); b.classList.toggle("stop", busy);
  b.innerHTML = icon(busy ? "stop" : "arrow-up"); b.title = busy ? "Stop" : "Send (Enter)";
}
function setProgress(view, label) { view.progress.hidden = false; $(".shimmer", view.progress).textContent = label + " …"; }
function addLiveStep(view, step) {
  view.steps.push(step);
  if (step.id === "input") return;
  view.live.hidden = false;
  view.live.insertAdjacentHTML("beforeend", stepLine(step));
}
const stepLine = (s) => `<div class="s ${esc(s.status)}">${icon(s.status === "ok" ? "check" : s.status === "skipped" ? "chevron" : "lock")}
  <span class="lbl">${esc(s.label)}</span> <span>${esc(s.summary)}</span><span class="ms">${s.ms ? fmtMs(s.ms) : ""}</span></div>`;

function finish(view, res, totalMs) {
  view.res = res; view.steps = res.steps; view.srcs = res.sources;
  view.progress.hidden = true; view.live.remove();
  view.answer.classList.remove("streaming");
  if (res.blocked) {
    view.answer.innerHTML = `<div class="error-box"><strong>Blocked by the privacy policy:</strong> ${esc(res.blocked.join(", "))}. Nothing was sent to the external model.</div>`;
  } else {
    view.text = res.answer; view.answer.innerHTML = renderMarkdown(res.answer); bindCites(view);
  }
  const worked = el("details", "worked", `<summary>${icon("chevron")}Worked for ${fmtMs(totalMs)}${res.ttft_ms ? ` · first token after ${fmtMs(res.ttft_ms)}` : ""}</summary>
    <div class="steps-mini">${res.steps.filter((s) => s.id !== "input").map(stepLine).join("")}</div>`);
  view.answer.before(worked);
  renderSourceCards(view, res.sources, true);
  renderActions(view, res, totalMs);
  scrollToBottom();
}

function bindCites(view) {
  for (const c of $$(".cite", view.answer)) {
    const src = view.srcs.find((s) => String(s.n) === c.dataset.n);
    if (!src) continue;
    c.onclick = () => openSource(view, src);
    c.onmouseenter = () => showHover(c, src);
    c.onmouseleave = hideHover;
  }
}

function renderSourceCards(view, sources, final) {
  view.sources.innerHTML = "";
  // After the answer: cited sources first, then withheld ones (so the user knows they exist).
  let list = sources;
  if (final) {
    const cited = sources.filter((s) => s.cited), withheld = sources.filter((s) => !s.sent_to_llm);
    const rest = sources.filter((s) => s.sent_to_llm && !s.cited);
    list = [...cited, ...withheld, ...rest];
    if (!cited.length && !withheld.length) list = rest;
  }
  for (const s of list) {
    const where = s.page ? `p. ${s.page} · ` : "";
    const card = el("button", `src-card${s.sent_to_llm ? "" : " withheld"}`,
      `<div class="row1">${fmt(s.format)}<span class="n">${s.n ? `[${s.n}]` : icon("lock")}</span>${badge(s.classification)}</div>
       <div class="title">${esc(s.title)}</div><div class="sub">${esc(where + s.heading)}</div>`);
    card.type = "button";
    card.title = s.sent_to_llm ? (s.cited ? "Cited in the answer" : "Retrieved, not cited") : "Restricted: found, but never sent to the external LLM";
    if (final && s.sent_to_llm && !s.cited && sources.some((x) => x.cited)) card.style.opacity = ".6";
    card.addEventListener("click", () => openSource(view, s));
    view.sources.appendChild(card);
  }
}

function renderActions(view, res, totalMs) {
  const counts = Object.entries(res.steps.find((s) => s.id === "masking")?.detail?.entity_counts || {});
  const masked = counts.reduce((a, [, n]) => a + n, 0);
  const a = view.actions; a.innerHTML = "";
  const btn = (name, title, fn) => { const b = el("button", "icon-btn", icon(name)); b.title = title; b.type = "button"; b.onclick = fn; a.appendChild(b); return b; };
  const copy = btn("copy", "Copy answer", async () => {
    await navigator.clipboard.writeText(res.answer); copy.innerHTML = icon("check"); setTimeout(() => (copy.innerHTML = icon("copy")), 1200);
  });
  btn("graph", "Inspect what happened", () => openInspector(view));
  if (res.trace_id && state.config.langfuse_trace_url) {
    const l = el("a", "icon-btn", icon("activity")); l.href = state.config.langfuse_trace_url + res.trace_id;
    l.target = "_blank"; l.rel = "noopener"; l.title = "Open trace in Langfuse"; a.appendChild(l);
  }
  a.insertAdjacentHTML("beforeend", res.blocked ? `<span class="chip bad">${icon("lock")}blocked</span>`
    : `<span class="chip ok" title="${esc(counts.map(([k, n]) => `${k}: ${n}`).join(", ") || "nothing to mask")}">${icon("shield")}${masked} masked</span>`);
  a.insertAdjacentHTML("beforeend", `<span class="chip" title="total · first token">${fmtMs(totalMs)}${res.ttft_ms ? ` · ⚡ ${fmtMs(res.ttft_ms)}` : ""}</span>`);
}

// ---------- hover preview ----------
function showHover(anchor, s) {
  const h = $("#hovercard");
  h.innerHTML = `<div class="t">${fmt(s.format)}${esc(s.title)}</div>
    <div class="m">${badge(s.classification)}<span>${esc(s.heading)}${s.page ? ` · page ${s.page}` : ""}</span></div>
    <div class="x">${esc(s.content)}</div>`;
  h.hidden = false;
  const r = anchor.getBoundingClientRect();
  h.style.left = Math.max(8, Math.min(r.left - 20, innerWidth - 356)) + "px";
  h.style.top = (r.bottom + 8 + 180 > innerHeight ? r.top - h.offsetHeight - 8 : r.bottom + 8) + "px";
}
function hideHover() { $("#hovercard").hidden = true; }

// ---------- right panel ----------
function showTab(name) {
  for (const t of $$(".tab")) t.classList.toggle("active", t.dataset.tab === name);
  $("#tab-source").hidden = name !== "source"; $("#tab-inspector").hidden = name !== "inspector";
}
function closePanel() { $("#panel").hidden = true; $$(".src-card.active").forEach((c) => c.classList.remove("active")); }

async function openSource(view, src) {
  hideHover();
  state.panel = { view, docId: src.doc_id, focusChunk: src.chunk_id };
  $("#panel").hidden = false; showTab("source");
  $$(".src-card.active").forEach((c) => c.classList.remove("active"));
  renderInspector(view);
  await renderSourceViewer();
}

async function fetchDoc(docId) {
  const key = `${state.me}:${docId}`;
  if (!state.docCache.has(key)) {
    const r = await fetch(`/api/documents/${encodeURIComponent(docId)}?user_id=${encodeURIComponent(state.me)}`);
    state.docCache.set(key, r.ok ? await r.json() : null);
  }
  return state.docCache.get(key);
}

// Sentences of the answer that cite [n] → which passage sentences supported them.
const words = (t) => new Set((t.toLowerCase().match(/[\p{L}\p{N}][\p{L}\p{N}.,€%-]*/gu) || [])
  .map((w) => w.replace(/[.,]+$/, "")).filter((w) => w.length >= 4 || /\d/.test(w)));
const splitSentences = (t) => t.split(/(?<=[.!?;:])\s+|\n+/).filter((s) => s.trim());
function citingSentences(answer, n) {
  return splitSentences(answer || "").filter((s) => new RegExp(`\\[${n}\\]`).test(s)).map((s) => s.replace(/\[\d+\]/g, ""));
}
function markSupport(paragraph, answerWords) {
  if (!answerWords.size) return esc(paragraph);
  return splitSentences(paragraph).map((sent) => {
    const w = words(sent); let hit = 0;
    for (const x of w) if (answerWords.has(x)) hit++;
    return hit >= 2 || (hit === 1 && [...w].some((x) => /\d/.test(x) && answerWords.has(x))) ? `<mark>${esc(sent)}</mark>` : esc(sent);
  }).join(" ");
}

async function renderSourceViewer() {
  const { view, docId, focusChunk } = state.panel;
  const box = $("#tab-source");
  const res = view.res || { sources: view.srcs, answer: view.text };
  // One tab per document behind this answer: cited ones, the withheld ones and the one clicked.
  const docs = [];
  for (const s of res.sources) {
    if ((s.cited || !s.sent_to_llm || s.doc_id === docId) && !docs.some((d) => d.doc_id === s.doc_id)) docs.push(s);
  }
  box.innerHTML = `<div class="doc-switch">${docs.map((d) => `<button type="button" data-doc="${esc(d.doc_id)}" class="${d.doc_id === docId ? "active" : ""}">${fmt(d.format)}<span class="t">${esc(d.title)}</span></button>`).join("")}</div><div id="doc-view"><p class="hint">Loading …</p></div>`;
  for (const b of $$(".doc-switch button", box)) b.onclick = () => {
    const first = res.sources.find((s) => s.doc_id === b.dataset.doc && (s.cited || !s.sent_to_llm)) || res.sources.find((s) => s.doc_id === b.dataset.doc);
    state.panel.docId = b.dataset.doc; state.panel.focusChunk = first?.chunk_id; renderSourceViewer();
  };

  const doc = await fetchDoc(docId);
  const dv = $("#doc-view", box);
  if (!doc) { dv.innerHTML = '<p class="hint">This document is not available for your identity.</p>'; return; }
  const used = new Map(res.sources.filter((s) => s.doc_id === docId).map((s) => [s.chunk_id, s]));
  const focusPage = used.get(focusChunk)?.page;
  const fileUrl = `/api/documents/${encodeURIComponent(docId)}/file?user_id=${encodeURIComponent(state.me)}`;
  const openLabel = doc.format === "docx" ? "Download original" : "Open original";
  dv.innerHTML = `
    <div class="doc-head">${fmt(doc.format)}<div><div class="doc-title">${esc(doc.title)}</div></div></div>
    <div class="doc-meta">${badge(doc.classification)}<span title="Where the classification comes from">${icon("shield")} ${esc(doc.label_source)}</span>
      <span>groups: ${esc(doc.groups.join(", "))}</span><span>${esc(doc.lang.toUpperCase())}</span><span>${esc(doc.source_file)}</span></div>
    <div class="doc-actions"><a class="btn" target="_blank" rel="noopener" href="${fileUrl}${doc.format === "pdf" && focusPage ? `#page=${focusPage}` : ""}">${icon(doc.format === "docx" ? "download" : "external")}${openLabel}${focusPage ? ` · page ${focusPage}` : ""}</a></div>
    ${doc.classification === "restricted" ? `<div class="locked">${icon("lock")}<div>Restricted: shown to you because your clearance allows it. These passages were <strong>not</strong> sent to the external model.</div></div>` : ""}
    <div class="doc-body"></div>`;
  const body = $(".doc-body", dv);
  let lastPage = null;
  for (const c of doc.chunks) {
    const s = used.get(c.chunk_id);
    const isUsed = s && (s.cited || !s.sent_to_llm || c.chunk_id === focusChunk);
    const answerWords = isUsed && s.n ? words(citingSentences(res.answer, s.n).join(" ")) : new Set();
    const sec = el("div", `doc-section${isUsed ? " cited" : ""}`);
    sec.dataset.chunk = c.chunk_id;
    const pageTag = c.page && c.page !== lastPage ? `<span class="page">page ${c.page}</span>` : "";
    lastPage = c.page ?? lastPage;
    const tag = isUsed ? `<span class="used">${s.sent_to_llm ? `${icon("check")}used for [${s.n}]` : `${icon("lock")}withheld`}</span>` : "";
    sec.innerHTML = `<h4>${esc(c.heading)}${pageTag}${tag}</h4>` +
      c.content.split(/\n{2,}/).map((p) => `<p>${isUsed ? markSupport(p, answerWords) : esc(p)}</p>`).join("");
    body.appendChild(sec);
  }
  const target = $(`.doc-section[data-chunk="${CSS.escape(focusChunk || "")}"]`, body) || $(".doc-section.cited", body);
  if (target) requestAnimationFrame(() => target.scrollIntoView({ block: "center", behavior: "smooth" }));
}

// ---------- inspector ----------
function openInspector(view) {
  state.panel = { view, docId: null, focusChunk: null };
  $("#panel").hidden = false; renderInspector(view); showTab("inspector");
  const first = view.srcs.find((s) => s.cited) || view.srcs[0];
  if (first) { state.panel.docId = first.doc_id; state.panel.focusChunk = first.chunk_id; renderSourceViewer(); }
  else $("#tab-source").innerHTML = '<p class="hint">No sources for this answer.</p>';
}

function renderInspector(view) {
  const steps = view.res?.steps || view.steps;
  const box = $("#tab-inspector");
  const total = steps.reduce((a, s) => a + (s.ms || 0), 0) || 1;
  let offset = 0;
  const wf = steps.filter((s) => s.id !== "input").map((s) => {
    const left = (offset / total) * 100, width = Math.max((s.ms / total) * 100, 0.6); offset += s.ms || 0;
    return `<div class="wf-row"><span>${esc(s.label)}</span><div class="wf-track"><div class="wf-bar" style="left:${left}%;width:${width}%;background:${STEP_COLORS[s.id] || "#999"}"></div></div><span class="wf-ms">${fmtMs(s.ms)}</span></div>`;
  }).join("");
  const nodes = steps.map((s) => {
    const fan = s.id === "retrieval" ? `<div class="fan">${(s.detail.hits || []).map((h) => {
      const withheld = !(view.res?.sources || view.srcs).find((x) => x.chunk_id === h.chunk_id)?.sent_to_llm;
      return `<span class="chunk ${withheld ? "withheld" : ""}" style="color:var(--${h.classification})" title="${esc(h.title)} – ${esc(h.heading)}">${esc(h.heading)}</span>`;
    }).join("")}</div>` : "";
    const boundary = s.id === "llm" ? '<div class="boundary"><span>leaves the company · masked data only</span></div>' : '<div class="edge"></div>';
    return `${s.id === "input" ? "" : boundary}<div class="node ${esc(s.status)}" data-step="${esc(s.id)}">
      <div class="node-head"><span class="node-label">${esc(s.label)}</span><span class="node-ms">${s.ms ? fmtMs(s.ms) : ""}</span></div>
      <div class="node-summary">${esc(s.summary)}</div><div class="node-where ${WHERE[s.id] || "local"}">${{ local: "inside Lumora", mixed: "masked query to embedding API · search inside Lumora", external: "external provider" }[WHERE[s.id] || "local"]}</div>${fan}</div>
      ${s.id === "llm" ? '<div class="boundary"><span>back inside the company</span></div>' : ""}`;
  }).join("");
  const res = view.res;
  box.innerHTML = `<div class="ins-sub"><span>${esc(me()?.name || "")}</span>${badge(me()?.clearance)}${res?.trace_id && state.config.langfuse_trace_url ? `<a class="btn" target="_blank" rel="noopener" href="${state.config.langfuse_trace_url}${res.trace_id}">${icon("activity")}Trace in Langfuse</a>` : ""}</div>
    <div class="label-sm">Timeline</div><div class="waterfall">${wf}</div>
    <div class="label-sm">What happened for this question</div><div class="graph">${nodes}</div>
    <div class="detail" id="step-detail"><p class="hint">Click a step to see exactly what it did.</p></div>`;
  for (const n of $$(".node", box)) n.onclick = () => {
    $$(".node", box).forEach((x) => x.classList.remove("selected")); n.classList.add("selected");
    $("#step-detail").innerHTML = stepDetail(steps.find((s) => s.id === n.dataset.step));
  };
}

function kv(pairs) { return `<div class="kv">${pairs.map(([k, v]) => `<div>${esc(k)}</div><div>${v}</div>`).join("")}</div>`; }
function stepDetail(s) {
  const d = s.detail || {};
  const pre = (t) => `<pre>${highlightPlaceholders(esc(t))}</pre>`;
  let html = `<h3>${esc(s.label)}</h3>`;
  if (s.id === "input") html += kv([["user", esc(d.user?.name)], ["clearance", badge(d.user?.clearance)], ["groups", esc(d.user?.groups?.join(", "))], ["language", esc(d.language)], ["history", `${d.history_messages} earlier messages`]]) + `<div class="label-sm">Question (stays inside Lumora)</div>${pre(d.question)}`;
  if (s.id === "retrieval") {
    html += kv([["embedding", `${esc(d.embedding.model)} · ${esc(d.embedding.where)} · ${fmtMs(d.embedding.ms)}${d.embedding.cached ? " · cached" : ""}${d.embedding.timed_out ? " · <strong>timed out → full-text only</strong>" : ""}`],
      ["search", `${esc(d.search.method)} · ${fmtMs(d.search.ms)}`], ["access", esc(d.access_rule)],
      ["visible", `${d.visible.documents} documents · ${d.visible.chunks} passages`]]);
    if (d.embedding.sent_text) html += `<div class="label-sm">Sent to the embedding API (masked)</div>${pre(d.embedding.sent_text)}`;
    html += `<div class="label-sm">Ranked passages</div><table class="hits"><tr><th>#</th><th>passage</th><th>class</th><th>vec</th><th>kw</th><th>cos</th></tr>${(d.hits || []).map((h, i) => `<tr><td>${i + 1}</td><td>${fmt(h.format)} ${esc(h.title)}<div class="hint">${esc(h.heading)}${h.page ? ` · p. ${h.page}` : ""}</div></td><td>${badge(h.classification)}</td><td class="num">${h.vector_rank ?? "–"}</td><td class="num">${h.keyword_rank ?? "–"}</td><td class="num">${h.cosine.toFixed(2)}</td></tr>`).join("")}</table>`;
  }
  if (s.id === "gate") html += kv([["rule", esc(d.rule)], ["sent", `${d.sent.length} passages`], ["withheld", d.withheld.length ? d.withheld.map((w) => `${esc(w.chunk_id)} ${badge(w.classification)}`).join("<br>") : "none"]]);
  if (s.id === "masking") {
    html += kv([["masked", Object.entries(d.entity_counts || {}).map(([k, n]) => `${esc(k)} × ${n}`).join(", ") || "nothing"], ["actions", esc(JSON.stringify(d.actions || {}))]]);
    if (d.masked_question) html += `<div class="label-sm">Question as the LLM sees it</div>${pre(d.masked_question)}`;
    if (d.llm_messages) html += `<div class="label-sm">Complete prompt sent to the external LLM</div>${pre(d.llm_messages.map((m) => `── ${m.role} ──\n${m.content}`).join("\n\n"))}`;
    else if (d.masked_question) html += '<p class="hint">The complete prompt is shown for live answers only; it is not stored in the chat history.</p>';
    if (d.blocked) html += `<div class="error-box">Blocked: ${esc(d.blocked.join(", "))}</div>`;
  }
  if (s.id === "llm") {
    html += kv([["model", esc(d.model || "not called")], ["first token", fmtMs(d.ttft_ms)], ["tokens", d.usage ? `${d.usage.input ?? "?"} in → ${d.usage.output ?? "?"} out` : "–"], ["finish", esc(d.finish_reason || "–")]]);
    if (d.masked_answer) html += `<div class="label-sm">Raw answer from the LLM (still masked)</div>${pre(d.masked_answer)}`;
  }
  if (s.id === "answer") html += kv([["restored", `${d.placeholders_restored ?? 0} placeholders`], ["cited", esc((d.cited || []).map((n) => `[${n}]`).join(" ") || "–")]]);
  return html;
}

boot().catch((e) => { $("#thread").innerHTML = `<div class="error-box">Could not start: ${esc(e.message)}</div>`; });
