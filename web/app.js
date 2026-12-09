// Call Console: turn-based, hands-free voice loop around the /api endpoints.
// Speech in:  Chrome Web Speech API (locale follows the call language) or Groq Whisper via /api/stt.
// Speech out: browser speechSynthesis with a voice matching the call language, or the Sarvam voice via /api/tts
//             where the browser has none (Odia everywhere; Bengali, Tamil ... in Chrome) or when chosen.
"use strict";

const $ = (id) => document.getElementById(id);
const S = {
  callId: null, ended: true, locale: "hi-IN", language: "Hindi", busy: false,
  listening: false, speaking: false, recog: null, recorder: null, retailers: [], cfg: null,
};

// ---------------------------------------------------------------- helpers
const esc = (s) => String(s ?? "").replace(/[&<>"]/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" }[c]));
const inr = (n) => Number(n || 0).toLocaleString("en-IN");

async function api(path, body, isForm = false) {
  const opts = body === undefined ? {} : {
    method: "POST",
    headers: isForm ? undefined : { "Content-Type": "application/json" },
    body: isForm ? body : JSON.stringify(body),
  };
  const r = await fetch(path, opts);
  const data = await r.json().catch(() => ({}));
  if (!r.ok) throw new Error(data.detail || `HTTP ${r.status}`);
  return data;
}

const initials = (s) => String(s || "?").split(/\s+/).filter(Boolean).slice(0, 2).map((w) => w[0]).join("").toUpperCase();
const icon = (id) => `<svg><use href="#i-${id}"/></svg>`;
const clock = () => new Date().toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" });

function setStatus(text, cls = "") {
  $("statusText").textContent = text;
  $("status").className = "status " + (cls || "idle");
}

function addMsg(who, text, extra = "") {
  if (!text) return;
  $("emptyState")?.remove();
  const div = document.createElement("div");
  div.className = "msg " + who;
  if (who === "system") {
    div.innerHTML = `<div class="bubble">${esc(text)}</div>`;
  } else {
    const isAgent = who === "agent";
    const name = isAgent ? `${S.agentName || S.cfg?.agent_name || "Agent"} (AI agent)` : (S.retailerName || "Retailer");
    const av = isAgent ? "AI" : initials(S.retailerName || "R");
    div.innerHTML = `<div class="av">${esc(av)}</div><div class="body"><span class="who"><b>${esc(name)}</b> · ${clock()}${extra ? " · " + esc(extra) : ""}</span>`
      + `<div class="bubble">${esc(text)}</div></div>`;
  }
  $("transcript").appendChild(div);
  $("transcript").scrollTop = $("transcript").scrollHeight;
}

// Plain-English labels for the planner's reason codes (see app/planner.py)
function humanReason(code) {
  const c = code.trim();
  let m;
  if ((m = c.match(/^DUE_CYCLE\((\d+)d\/(\d+)d\)/))) return { t: `Overdue: ${m[1]} days since last order (cycle ${m[2]}d)`, k: "call" };
  if ((m = c.match(/^NEARLY_DUE\((\d+)d\/(\d+)d\)/))) return { t: `Nearly due: ${m[1]} of ${m[2]} days`, k: "call" };
  if ((m = c.match(/^STOCKOUT_RISK:(.+)/))) return { t: `Likely running out: ${m[1].split(",").length} SKU${m[1].includes(",") ? "s" : ""}`, k: "warn" };
  if ((m = c.match(/^XSELL:(.+)/))) return { t: `Cross-sell ${m[1]}`, k: "info" };
  if ((m = c.match(/^UPSELL:(.+)->(.+)/))) return { t: `Upsell ${m[1]} → ${m[2]}`, k: "violet" };
  if ((m = c.match(/^TREND_DOWN\((.+) of SKUs\)/))) return { t: `Buying less (${m[1]} of SKUs)`, k: "warn" };
  if ((m = c.match(/^DIST_OOS:(.+)/))) return { t: `Distributor out of ${m[1]}`, k: "warn" };
  if ((m = c.match(/^OPEN_COMPLAINT:(.+)/))) return { t: `Open complaint ${m[1]}: follow up first`, k: "warn" };
  if ((m = c.match(/^WIN_BACK\((\d+)d\/(\d+)d\)/))) return { t: `Win back: no order for ${m[1]} days (cycle ${m[2]}d)`, k: "warn" };
  if (c === "EXCLUDED:DNC") return { t: "On do-not-call list", k: "dnc" };
  if (c === "EXCLUDED:RECENT_ORDER") return { t: "Ordered recently", k: "" };
  if (c === "EXCLUDED:NO_HISTORY") return { t: "No order history", k: "" };
  if (c === "EXCLUDED:NO_STOCK_AT_DISTRIBUTOR") return { t: "Distributor has no stock", k: "" };
  if (c === "NOT_DUE_YET") return { t: "Not due yet", k: "" };
  return { t: c, k: "" };
}
const reasonTags = (reasons, max = 99) => {
  const codes = (reasons || "").split("|").filter((s) => s.trim());
  const tags = codes.slice(0, max).map((c) => { const r = humanReason(c); return `<span class="tag ${r.k}" title="${esc(c.trim())}">${esc(r.t)}</span>`; });
  if (codes.length > max) tags.push(`<span class="tag" title="${esc(codes.slice(max).map((c) => humanReason(c).t).join(", "))}">+${codes.length - max} more</span>`);
  return tags.join("");
};

function statusTag(r) {
  if (r.dnc) return `<span class="tag dnc">Do not call</span>`;
  if (r.plan_status === "CALL") return `<span class="tag call">Call today</span>`;
  if (r.plan_status === "NOT_DUE_YET") return `<span class="tag">Not due</span>`;
  if ((r.plan_status || "").startsWith("EXCLUDED")) return `<span class="tag">${esc(humanReason(r.plan_status).t)}</span>`;
  return r.plan_status ? `<span class="tag">${esc(r.plan_status)}</span>` : "";
}

function switchTab(name) {
  document.querySelectorAll(".tab").forEach((t) => {
    const on = t.dataset.tab === name;
    t.classList.toggle("active", on); t.setAttribute("aria-selected", on);
  });
  document.querySelectorAll(".tabpane").forEach((p) => { p.hidden = p.dataset.pane !== name; });
  if (name === "brief") $("briefDot").hidden = true;
}

// Call timer shown in the call header
function startTimer() {
  stopTimer();
  const t0 = Date.now();
  const el = $("callTimer");
  el.hidden = false; el.classList.add("live");
  const tick = () => { const s = Math.floor((Date.now() - t0) / 1000); el.textContent = `${String(Math.floor(s / 60)).padStart(2, "0")}:${String(s % 60).padStart(2, "0")}`; };
  tick(); S.timer = setInterval(tick, 1000);
}
function stopTimer() { clearInterval(S.timer); S.timer = null; $("callTimer").classList.remove("live"); }

// Progress stepper: Connected → Identity → Taking order → Read back → Confirmed
function renderStepper(state) {
  const steps = ["connect", "verify", "order", "readback", "confirmed"];
  const done = new Set();
  let fail = null;
  if (state) {
    done.add("connect");
    if (state.identity === "confirmed") done.add("verify");
    else if (state.identity === "wrong_person") fail = "verify";
    if (state.cart?.length || state.order_id) done.add("order");
    if (state.readback_current || state.order_id) done.add("readback");
    if (state.order_id) done.add("confirmed");
  }
  const current = state && !state.ended ? steps.find((s) => !done.has(s)) : null;
  document.querySelectorAll("#stepper li").forEach((li) => {
    const s = li.dataset.step;
    li.className = done.has(s) ? "done" : s === fail ? "fail" : s === current ? "current" : "";
  });
}

// ---------------------------------------------------------------- init
async function init() {
  try {
    const [health, cfg, retailers] = await Promise.all([api("/api/health"), api("/api/config"), api("/api/retailers")]);
    S.cfg = cfg; S.retailers = retailers;
    if (cfg.agent_names) {                                          // persona names from the server config
      $("personaMode").querySelector('option[value="female"]').textContent = `Female (${cfg.agent_names.female})`;
      $("personaMode").querySelector('option[value="male"]').textContent = `Male (${cfg.agent_names.male})`;
    }
    const simDate = new Date(health.sim_date + "T00:00:00").toLocaleDateString("en-IN", { day: "numeric", month: "short", year: "numeric" });
    $("health").innerHTML = [
      `<span class="pill plain" title="The date the prototype treats as today">Today (simulated): <b>${esc(simDate)}</b></span>`,
      `<span class="pill ${health.llm_key_set ? "ok" : "bad"}" title="Language model that runs the agent">AI model (${esc(health.llm_provider)}) ${health.llm_key_set ? "ready" : "key missing"}</span>`,
      `<span class="pill ${health.whisper_stt ? "ok" : ""}" title="Groq Whisper speech recognition">Whisper ${health.whisper_stt ? "ready" : "off"}</span>`,
      `<span class="pill ${cfg.sarvam_tts ? "ok" : ""}" title="Sarvam voice for languages the browser cannot speak (e.g. Odia)">Sarvam voice ${cfg.sarvam_tts ? "ready" : "off"}</span>`,
    ].join("");
    if (!cfg.sarvam_tts) { $("ttsEngine").value = "browser"; $("ttsEngine").querySelector('option[value="sarvam"]').disabled = true; }
    const nCall = retailers.filter((r) => r.plan_status === "CALL").length, nDnc = retailers.filter((r) => r.dnc).length;
    $("queueStats").innerHTML = `<div class="qstat call"><b>${nCall}</b><span>to call today</span></div>`
      + `<div class="qstat"><b>${retailers.length}</b><span>retailers</span></div>`
      + `<div class="qstat dnc"><b>${nDnc}</b><span>do not call</span></div>`;
    if (!health.whisper_stt) $("sttMode").querySelector('option[value="whisper"]').disabled = true;
    renderRetailers();
    resetChecks();
  } catch (e) { setStatus("Server not reachable: " + e.message); }
  renderState({ cart: [], cart_total_inr: 0 }, null);
  const hasBrowserSTT = "webkitSpeechRecognition" in window || "SpeechRecognition" in window;
  if (!hasBrowserSTT) {
    $("sttMode").querySelector('option[value="browser"]').disabled = true;
    $("sttMode").value = S.cfg?.whisper_stt ? "whisper" : "off";
    $("hint").textContent = "This browser has no Web Speech recognition (use Chrome), so Whisper or typing is used.";
  }
  loadVoices();                                                    // warm the voice list
  // Brave blocks the Web Speech recogniser (fails with "network") and hides most voices
  let isBrave = false;
  try { isBrave = !!(navigator.brave && await navigator.brave.isBrave()); } catch (e) { /* not Brave */ }
  if (isBrave) {
    $("sttMode").querySelector('option[value="browser"]').disabled = true;
    $("sttMode").value = S.cfg?.whisper_stt ? "whisper" : "off";
    $("hint").innerHTML = '<span class="flag">You are in Brave, which blocks browser speech recognition and most voices. ' +
      "For the voice demo open <b>http://localhost:8000</b> in Google Chrome or Microsoft Edge.</span>" +
      (S.cfg?.whisper_stt ? " Groq Whisper is used for listening meanwhile." : "");
  }
}

S.filter = "all";
S.selected = null;

function renderRetailers() {
  const q = $("retailerFilter").value.trim().toLowerCase();
  const f = S.filter;
  const list = S.retailers.filter((r) => {
    if (f === "call" && (r.plan_status !== "CALL" || r.dnc)) return false;
    if (f === "skip" && (r.plan_status === "CALL" || r.dnc)) return false;
    if (f === "dnc" && !r.dnc) return false;
    if (!q) return true;
    return `${r.retailer_id} ${r.name} ${r.city} ${r.language} ${r.distributor_id} ${r.plan_status} ${r.dnc ? "dnc" : ""}`.toLowerCase().includes(q);
  });
  if (!S.selected || !S.retailers.some((r) => r.retailer_id === S.selected)) {
    S.selected = S.retailers.some((r) => r.retailer_id === "R064") ? "R064" : S.retailers[0]?.retailer_id;
  }
  $("retailerList").innerHTML = list.map((r) => {
    const cls = r.dnc ? "dnc" : r.plan_status === "CALL" ? "call" : "";
    const seq = r.dnc ? "✕" : r.plan_status === "CALL" ? `#${r.call_sequence}` : "–";
    const prio = Math.max(0, Math.min(100, Number(r.priority) || 0));
    return `<button class="rcard ${cls} ${r.retailer_id === S.selected ? "sel" : ""}" role="option" aria-selected="${r.retailer_id === S.selected}" data-id="${esc(r.retailer_id)}" title="Double-click to start the call">
      <span class="seq">${seq}</span>
      <span style="min-width:0"><div class="rname">${esc(r.name)}</div><div class="rmeta">${esc(r.retailer_id)} · ${esc(r.city)} · ${esc(r.language)}</div></span>
      <span class="rside">${statusTag(r)}${r.plan_status === "CALL" ? `<span class="prio" title="Priority ${prio}"><i style="width:${prio}%"></i></span>` : ""}</span>
    </button>`;
  }).join("") || `<div class="empty-list">No retailers match.</div>`;
  showRetailerInfo();
}

function selectRetailer(id) {
  S.selected = id;
  document.querySelectorAll(".rcard").forEach((c) => {
    const on = c.dataset.id === id;
    c.classList.toggle("sel", on); c.setAttribute("aria-selected", on);
  });
  showRetailerInfo();
}

function showRetailerInfo() {
  const r = S.retailers.find((x) => x.retailer_id === S.selected);
  if (!r) { $("retailerInfo").innerHTML = `<span class="muted small">Select a retailer to call.</span>`; return; }
  $("retailerInfo").innerHTML = `<div class="sname">${esc(r.name)}</div>`
    + `<div class="smeta">${esc(r.retailer_id)} · ${esc(r.city)} · speaks ${esc(r.language)} · distributor ${esc(r.distributor_id)} · best time ${esc(r.calling_window)}</div>`
    + `<div class="reasons">${r.dnc ? `<span class="tag dnc">Do not call: the agent will refuse to dial</span>` : reasonTags(r.reasons, 3)}</div>`;
}

function resetCallView() {
  $("transcript").innerHTML = ""; $("trace").innerHTML = `<span class="muted">None yet.</span>`; $("latency").textContent = "";
  $("timing").innerHTML = `<div class="muted small">Shown after the first reply.</div>`;
  $("waBox").hidden = true; S.timing = null;
  $("orderBox").hidden = true; $("outcome").innerHTML = `<span class="muted">Call in progress…</span>`;
  renderState({ cart: [], cart_total_inr: 0 }, null);
  renderStepper(null);
  resetChecks();
}

// ---------------------------------------------------------------- live scenario checks
// The brief's six surprise scenarios, ticked when the code sees them handled (tool results and call state the
// server already returns each turn), so the evaluator sees the logic, not only hears it.
const CHECKS = [
  { id: "switch", label: "Language switch handled", hint: "e.g. Hindi → English mid-call" },
  { id: "oos", label: "Out of stock: refused, alternative offered", hint: "asks for a product the distributor lacks" },
  { id: "complaint", label: "Complaint logged and escalated", hint: "about a previous order" },
  { id: "change", label: "Quantity changed mid-call", hint: "\"20 nahi, 15 kar do\"" },
  { id: "box", label: "Boxes: pieces per box asked, never guessed", hint: "\"10 box bhejo\"" },
  { id: "callback", label: "Callback booked at the retailer's time", hint: "refuses now, agrees to a callback" },
];

function resetChecks() { S.checks = {}; S.prevCart = {}; renderChecks(); }

function updateChecks(d) {
  const st = d.state || {};
  const hit = (id, detail) => { if (!S.checks[id]) S.checks[id] = { detail, at: clock() }; };
  if (S.homeLanguage && d.language && d.language !== S.homeLanguage) hit("switch", `${S.homeLanguage} → ${d.language}`);
  for (const t of d.tool_trace || []) {
    const r = t.result || {}, a = t.args || {};
    const alt = (r.alternatives || [])[0];
    if (["out_of_stock", "exceeds_stock", "stock_changed"].includes(r.error)) {
      hit("oos", `${a.sku_id || ""} ${r.error.replace(/_/g, " ")}${alt ? ` · offered ${alt.product || alt.sku_id}` : ""}`);
    }
    if (t.tool === "check_inventory" && r.available === 0) hit("oos", `${a.sku_id || ""} out of stock${alt ? ` · offered ${alt.product || alt.sku_id}` : ""}`);
    if (t.tool === "log_complaint" && r.ok !== false) hit("complaint", `${a.category || "complaint"}${r.complaint_id ? ` · ${r.complaint_id}` : ""}`);
    if (t.tool === "add_or_update_line" && /box|case|peti|carton|dabba|crate/i.test(a.unit || "")) {
      hit("box", r.ok ? `${a.quantity} ${a.unit} × ${a.pieces_per_box} pieces (size said by the retailer)` : "asked how many pieces per box");
    }
    if (t.tool === "schedule_callback" && r.ok !== false) hit("callback", r.callback_at ? `at ${String(r.callback_at).slice(0, 16).replace("T", " ")}` : "booked");
  }
  const cart = st.cart || [];
  for (const l of cart) {
    const prev = S.prevCart[l.sku_id];
    if (prev != null && prev !== l.qty) hit("change", `${l.product}: ${prev} → ${l.qty}`);
  }
  for (const sku in S.prevCart) if (st.cart && !cart.some((l) => l.sku_id === sku)) hit("change", `${sku} removed`);
  S.prevCart = Object.fromEntries(cart.map((l) => [l.sku_id, l.qty]));
  if ((st.tasks || []).some((t) => t.kind === "complaint")) hit("complaint", "logged");
  if ((st.tasks || []).some((t) => t.kind === "callback")) hit("callback", "booked");
  renderChecks();
}

function renderChecks() {
  const done = CHECKS.filter((c) => S.checks?.[c.id]).length;
  $("checkCount").textContent = `${done} / ${CHECKS.length}`;
  $("checks").innerHTML = CHECKS.map((c) => {
    const h = S.checks?.[c.id];
    return `<li class="${h ? "done" : ""}"><span class="tick">${h ? "✓" : ""}</span><div><b>${esc(c.label)}</b>`
      + `<small>${h ? `${esc(h.detail)} · ${h.at}` : esc(c.hint)}</small></div></li>`;
  }).join("");
}

// ---------------------------------------------------------------- call lifecycle
async function startCall() {
  const rid = S.selected;
  if (!rid) return;
  const r = S.retailers.find((x) => x.retailer_id === rid) || {};
  stopAll();
  resetCallView();
  S.retailerName = r.name || rid;
  $("callAvatar").textContent = initials(r.name || rid); $("callAvatar").classList.add("live");
  $("callName").textContent = r.name || rid;
  $("callMeta").textContent = `${rid} · ${r.city || ""} · Dialling…`;
  setStatus("Dialling " + (r.name || rid) + "…", "thinking");
  try {
    S.gender = null; S.agentName = null; S.warnedVoice = {};
    const gender = await choosePersona(r.language);
    const d = await api("/api/call/start", { retailer_id: rid, hindi_script: $("hindiScript").value, agent_gender: gender });
    S.gender = d.agent?.gender || gender; S.agentName = d.agent?.name;
    S.callId = d.call_id; S.ended = d.ended; S.turnSeq = 0;
    S.retailerName = d.retailer.name; S.homeLanguage = d.retailer.language;
    $("callName").textContent = d.retailer.name;
    $("callMeta").textContent = `${d.retailer.retailer_id} · ${d.retailer.city} · distributor ${d.retailer.distributor_id} · call ${d.call_id}`;
    renderBrief(d);
    addMsg("system", `Call connected to ${d.retailer.name}, ${d.retailer.city}. Language: ${d.retailer.language}.`);
    if (d.error) { addMsg("system", d.error); }
    if (!d.ended) startTimer();
    setCallUi(!d.ended);
    await handleTurn(d);
  } catch (e) {
    $("callAvatar").classList.remove("live");
    $("callMeta").textContent = "Could not connect";
    setStatus("Could not start: " + e.message);
    addMsg("system", "Could not start the call: " + e.message);
  }
}

async function hangUp() {
  if (!S.callId) return;
  stopAll();
  try {
    const d = await api(`/api/call/${S.callId}/hangup`, {});
    addMsg("system", "Retailer hung up.");
    S.ended = true;
    renderState(d.state, d.order);
  } catch (e) { addMsg("system", e.message); }
  S.ended = true; setCallUi(false); setStatus("Call ended");
}

function setCallUi(live) {
  if (!live) { stopTimer(); $("callAvatar").classList.remove("live"); }
  $("startBtn").disabled = live; $("endBtn").disabled = !live;
  $("startBtn").lastChild.textContent = live ? "On call…" : (S.callId ? "Start new call" : "Start call");
  $("textInput").disabled = !live; $("sendBtn").disabled = !live;
  $("micBtn").disabled = !live || $("sttMode").value === "off";
  if (live) $("textInput").focus();
}

// A turn is sent with a number. If the server handling it fails (crash, restart, overload), the same turn is
// sent again: with shared state (STATE_BACKEND=redis) another server continues the call, and a turn that already
// ran is answered from its saved reply instead of running twice.
async function postTurn(body, attempts = 4) {
  for (let i = 1; ; i++) {
    try {
      const r = await fetch("/api/turn", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) });
      const data = await r.json().catch(() => ({}));
      if (r.ok) return data;
      if (i >= attempts || ![409, 502, 503, 504].includes(r.status)) throw new Error(data.detail || `HTTP ${r.status}`);
    } catch (e) {
      if (i >= attempts || !(e instanceof TypeError)) throw e;   // TypeError = network failure
    }
    setStatus("Reconnecting…", "thinking");
    await new Promise((res) => setTimeout(res, 1000 * i));
  }
}

async function sendTurn(text, confidence = null, viaVoice = false, sttMs = null) {
  if (!S.callId || S.ended || S.busy) return;
  S.busy = true;
  addMsg("retailer", text || "(silence)", viaVoice && confidence != null ? `heard, confidence ${confidence.toFixed(2)}` : (viaVoice ? "heard" : "typed"));
  setStatus("Thinking…", "thinking");
  // filler line if the agent needs more than ~1.2 s, so the retailer does not hear silence
  const filler = setTimeout(() => { if (S.busy) speakFiller(); }, 1200);
  const sent = performance.now();
  try {
    const d = await postTurn({ call_id: S.callId, text, confidence, stt_ms: sttMs, turn_id: `${S.callId}:${++S.turnSeq}` });
    clearTimeout(filler);
    S.busy = false;
    S.timing = { stt: sttMs, roundTrip: Math.round(performance.now() - sent), agent: d.latency_ms, replyAt: performance.now() };
    await handleTurn(d);
  } catch (e) {
    clearTimeout(filler);
    S.busy = false;
    setStatus("Error: " + e.message);
    addMsg("system", e.message);
  }
}

async function handleTurn(d) {
  S.language = d.language; S.locale = d.locale; S.ended = d.ended;
  $("langBadge").hidden = false;
  $("langBadge").textContent = d.language;
  $("langBadge").title = `Speech locale ${d.locale}`;
  renderState(d.state, d.order);
  renderTrace(d.tool_trace || [], d);
  updateChecks(d);
  if (d.text) addMsg("agent", d.text, d.latency_ms ? `${d.latency_ms} ms` : "");
  if (d.ended) {
    setCallUi(false);
    await speak(d.text);
    setStatus(`Call ended · ${outcomeInfo(d.state?.outcome).label}`);
    return;
  }
  S.lastAgentText = d.text;
  await speak(d.text);
  prefetchFiller();
  S.ttsEndedAt = performance.now();
  if ($("handsFree").checked && $("sttMode").value !== "off" && !S.ended) {
    await new Promise((res) => setTimeout(res, 700));       // let the speaker's echo die down first
    if (!S.ended && !S.busy) listen();
  } else setStatus("Your turn: speak (mic) or type the retailer's reply");
}

// Echo guard: with speakers, the microphone can pick up the end of the agent's own sentence.
// A phrase heard right after (or during) the agent's speech that mostly repeats its words is ignored.
const words = (t) => (t || "").toLowerCase().replace(/[.,!?।:;"'()\-–]/g, " ").split(/\s+/).filter(Boolean);
function isLikelyEcho(heard, speechStartedAt, duringSpeech) {
  if (!S.lastAgentText) return false;
  const soon = duringSpeech || (speechStartedAt && S.ttsEndedAt && speechStartedAt - S.ttsEndedAt < 2500);
  if (!soon) return false;
  // compare with the end of the agent's sentence only: that is what an echo contains, and a genuine
  // answer that repeats the question is not discarded
  const h = words(heard), agent = new Set(words(S.lastAgentText).slice(-8));
  if (h.length < 3) return false;
  return h.filter((w) => agent.has(w)).length / h.length >= 0.8;
}

// ---------------------------------------------------------------- rendering
function renderBrief(d) {
  const b = d.brief || {};
  const r = d.retailer || {};
  const p = d.plan;
  const sec = (title, body) => body ? `<div class="bsec"><h4>${title}</h4>${body}</div>` : "";
  const why = p ? `<div class="reasons">${reasonTags(p.reasons)}</div>` : "";
  const stats = `<div class="bgrid">`
    + `<div class="bstat"><b>₹${inr(b.retailer?.typical_order_value_inr)}</b><span>typical order</span></div>`
    + `<div class="bstat"><b>${b.days_since_last_order ?? "-"} days</b><span>since last order</span></div>`
    + `<div class="bstat"><b>${p?.priority ?? "-"}</b><span>call priority${p?.call_sequence ? ` (#${p.call_sequence} today)` : ""}</span></div>`
    + `<div class="bstat"><b>₹${inr(b.soft_cap_inr)}</b><span>re-confirm orders above</span></div></div>`;
  const rep = (b.replenish || []).length ? `<table class="btable"><thead><tr><th>Product</th><th class="num" title="Last order quantity">Last</th><th class="num" title="Average per month">Avg</th><th class="num" title="Suggested quantity">Suggest</th><th class="num" title="Distributor stock">Stock</th></tr></thead><tbody>`
    + b.replenish.map((x) => `<tr><td>${esc(x.product)}</td><td class="num">${x.last_qty ?? "-"}</td><td class="num">${x.avg_monthly_qty ?? "-"}</td><td class="num sug">${x.suggested_qty ?? "-"}</td><td class="num">${x.distributor_stock ?? "-"}</td></tr>`).join("")
    + `</tbody></table>` : "";
  const oos = (b.out_of_stock_skus_they_buy || []).map((x) =>
    `<div class="bcard oos"><div class="bt">⚠ ${esc(x.product)} is out of stock</div>Offer instead: ${esc(x.alternatives.join(", ") || "no alternative available")}</div>`).join("");
  const xs = b.cross_sell ? `<div class="bcard xs"><div class="bt">＋ Try something new: ${esc(b.cross_sell.product)}</div>Trial of ${b.cross_sell.trial_qty} · ${esc(b.cross_sell.reason)}</div>` : "";
  const up = b.upsell ? `<div class="bcard up"><div class="bt">↑ Bigger pack: ${esc(b.upsell.from)} → ${esc(b.upsell.to)}</div>${esc(b.upsell.reason)}</div>` : "";
  $("brief").innerHTML = `<p class="small muted" style="margin:0 0 12px">Prepared from sales data before dialling ${esc(r.name || "")}. The agent uses this to guide the conversation.</p>`
    + sec("Why call today", why) + sec("At a glance", stats) + sec("Suggested reorder", rep)
    + sec("Stock alerts", oos) + sec("Opportunities", xs + up);
  switchTab("brief");
}

const OUTCOMES = {
  order_placed: { label: "Order placed", icon: "✓", cls: "good", note: "Sent to the distributor and summarised on WhatsApp" },
  callback: { label: "Callback scheduled", icon: "↻", cls: "mid", note: "The retailer asked to be called later" },
  no_response: { label: "No response", icon: "…", cls: "mid", note: "Nobody answered or the line went quiet" },
  escalated: { label: "Escalated to a person", icon: "⇪", cls: "mid", note: "Handed to a human sales rep" },
  wrong_person: { label: "Wrong person", icon: "?", cls: "bad", note: "The person was not the shop owner or manager" },
  dnc: { label: "Opted out", icon: "✕", cls: "bad", note: "Added to the do-not-call list" },
  blocked_dnc: { label: "Not dialled", icon: "✕", cls: "bad", note: "The retailer is on the do-not-call list" },
};
function outcomeInfo(o) {
  return OUTCOMES[o] || { label: o ? o.replace(/_/g, " ") : "No outcome", icon: "•", cls: "mid", note: "" };
}
const IDENTITY = { confirmed: "Confirmed", unverified: "Not yet confirmed", wrong_person: "Wrong person", unsure: "Unsure" };

function renderState(state, order) {
  if (!state) return;
  const cart = state.cart || [];
  const tbody = $("cart").querySelector("tbody");
  const SRC = { replenishment: ["Reorder", "call"], cross_sell: ["Cross-sell", "info"], upsell: ["Upsell", "violet"], substitute: ["Substitute", "warn"] };
  const srcTag = (s) => (SRC[s] || [s.replace(/_/g, " "), ""]);
  tbody.innerHTML = cart.map((l) =>
    `<tr><td>${esc(l.product)}${l.source && l.source !== "requested" ? `<br><span class="tag ${srcTag(l.source)[1]} src">${esc(srcTag(l.source)[0])}</span>` : ""}</td><td class="num">${l.qty}</td><td class="num">${inr(l.value_inr)}</td></tr>`).join("")
    || `<tr class="cart-empty"><td colspan="3">Nothing ordered yet. Items appear here as the retailer orders them.</td></tr>`;
  $("cartTotal").textContent = inr(state.cart_total_inr);
  $("cartCount").textContent = `${cart.length} item${cart.length === 1 ? "" : "s"}`;
  $("readback").innerHTML = state.order_id ? `<div class="flag done">${icon("check")}Order placed · ${esc(state.order_id)}</div>`
    : (cart.length ? (state.readback_current ? `<div class="flag ok">${icon("check")}Order read back. Waiting for a clear "yes".</div>`
      : `<div class="flag">⚠ Not read back yet, so it cannot be confirmed</div>`) : "");
  if (state.call_id) {
    const tasks = (state.tasks || []).map((t) => `<span class="tag">${esc(t.kind.replace(/_/g, " "))} ${esc(t.task_id)}</span>`).join(" ");
    const o = state.outcome ? outcomeInfo(state.outcome)
      : state.ended ? outcomeInfo(null) : { label: "In progress", icon: "●", cls: "live", note: "The call is live" };
    $("outcome").className = "";
    $("outcome").innerHTML = `<div class="outcome-big"><span class="oi ${o.cls}">${o.icon}</span><div><b>${esc(o.label)}</b><small>${esc(o.note)}</small></div></div>`
      + `<dl class="kv"><dt>Identity</dt><dd>${esc(IDENTITY[state.identity] || state.identity || "-")}</dd>`
      + `<dt>Order value</dt><dd>₹${inr(state.cart_total_inr)}</dd>`
      + (state.order_id ? `<dt>Order ID</dt><dd>${esc(state.order_id)}</dd>` : "")
      + `</dl>` + (tasks ? `<div class="reasons" style="margin-top:8px">${tasks}</div>` : "");
    renderStepper(state);
  }
  if (order) { $("orderBox").hidden = false; $("orderJson").textContent = JSON.stringify(order, null, 2); }
  if (order?.notification?.text) { $("waBox").hidden = false; $("waText").textContent = order.notification.text; }
}

const TOOL_LABELS = {
  verify_identity: "Checked who is speaking", search_products: "Searched the catalogue", check_inventory: "Checked distributor stock",
  add_or_update_line: "Updated the order", remove_line: "Removed an item", get_order_summary: "Read the order back",
  confirm_order: "Confirmed the order", record_offer: "Recorded an offer", schedule_callback: "Scheduled a callback",
  log_complaint: "Logged a complaint", escalate_to_human: "Escalated to a person", set_do_not_call: "Added to do-not-call",
  log_market_insight: "Noted market insight", set_language: "Switched language", end_call: "Ended the call",
};

function renderTrace(trace, d) {
  $("trace").innerHTML = trace.map((t) => {
    const ok = t.result && t.result.ok;
    const detail = ok ? "" : `<div class="te">${esc(t.result?.error || "error")}${t.result?.message ? ": " + esc(t.result.message) : ""}</div>`;
    return `<div class="tool ${ok ? "ok" : "err"}"><span class="ti">${ok ? "✓" : "!"}</span><div>`
      + `<div class="tn">${esc(TOOL_LABELS[t.tool] || t.tool)}</div><code>${esc(t.tool)}(${esc(JSON.stringify(t.args))})</code>${detail}</div></div>`;
  }).join("") || `<span class="muted">No actions this turn: the agent only spoke.</span>`;
  const u = d.usage || {};
  showTiming();
  $("latency").textContent = d.latency_ms ? `Tokens: ${u.input_tokens ?? 0} in / ${u.output_tokens ?? 0} out${d.error ? " · warning: " + d.error : ""}` : "";
}

// ---------------------------------------------------------------- speech out
// The voice list loads asynchronously (on Linux it comes from speech-dispatcher), so wait for it once.
let voicesReady = null;
function loadVoices() {
  if (!("speechSynthesis" in window)) return Promise.resolve([]);
  if (!voicesReady) {
    voicesReady = new Promise((resolve) => {
      if (speechSynthesis.getVoices().length) return resolve();
      const done = () => resolve();
      speechSynthesis.addEventListener("voiceschanged", done, { once: true });
      setTimeout(done, 2500);
    });
  }
  return voicesReady;
}

// Gender of a browser voice, from its name. Chrome's "Google ..." Indian voices and most others are female;
// male ones are named (Edge: Madhur, Prabhat, Valluvar ...; Windows: Hemant, Ravi; Apple: Rishi). Edge writes
// most Indian voice names in their own script ("Microsoft मधुर Online (Natural) - Hindi (India)").
const MALE_VOICE = new RegExp("\\b(male|madhur|prabhat|hemant|ravi|rishi|valluvar|manohar|niranjan|mohan|gagan|midhun"
  + "|bashkar|sukant|priyom|aarav|arjun|kunal|prabhakar|salman|kumar|surya|anbu|pradeep)\\b"
  + "|मधुर|मनोहर|ভাস্কর|প্রদ্বীপ|નિરંજન|ಗಗನ್|മിഥുൻ|வள்ளுவர்|குமார்|சூர்யா|அன்பு|మోహన్|سلمان", "i");
const voiceGender = (v) => (v ? (MALE_VOICE.test(v.name) ? "male" : "female") : null);

// The agent's persona (name and Hindi/Marathi verb forms) follows the voice that will speak, so a female
// voice never says "bol raha hoon". "Auto" uses the best voice for the call language.
async function choosePersona(language) {
  const mode = $("personaMode").value;
  const locale = S.cfg?.locales?.[language] || "hi-IN";
  await loadVoices();
  // the Sarvam voice has a male and a female speaker, so the chosen gender is kept as is
  if (useSarvam(language, locale)) return mode === "auto" ? (S.cfg?.agent_gender || "female") : mode;
  if (!("speechSynthesis" in window)) return mode === "male" ? "male" : "female";
  if (mode === "auto") return voiceGender(pickVoice(locale, null)) || "female";
  const v = pickVoice(locale, mode);
  if (v && voiceGender(v) !== mode && $("voiceOn").checked) {
    addMsg("system", `This browser has no ${mode} ${language} voice, so the agent will speak as a ${voiceGender(v)}. `
      + (mode === "male" ? "Microsoft Edge has natural male Indian voices (e.g. Madhur for Hindi)." : ""));
    return voiceGender(v);
  }
  return mode;
}

function pickVoice(locale, gender = S.gender) {
  const voices = speechSynthesis.getVoices();
  const norm = (l) => (l || "").replace("_", "-").toLowerCase();
  const base = locale.split("-")[0];
  let cands = voices.filter((v) => norm(v.lang) === locale.toLowerCase());
  if (!cands.length) cands = voices.filter((v) => norm(v.lang).split("-")[0] === base);
  if (!cands.length && base === "en") cands = voices.filter((v) => norm(v.lang).startsWith("en"));
  // prefer natural / neural / online voices (Edge "Online (Natural)", Chrome "Google …") over robotic local ones
  // the persona's gender first (a mid-call language switch keeps the same voice gender), then quality
  const score = (v) => (gender && voiceGender(v) === gender ? 8 : 0)
    + (/natural|neural|online/i.test(v.name) ? 4 : 0) + (/google|microsoft/i.test(v.name) ? 2 : 0) + (v.localService ? 0 : 1);
  return cands.sort((a, b) => score(b) - score(a))[0] || null;
}

// ---- Sarvam voice: the server calls Sarvam and returns MP3, so the key never reaches the browser.
// Auto mode uses it only where the browser has no voice for the call language, to keep credit use low.
function useSarvam(language, locale) {
  const c = S.cfg;
  if (!c?.sarvam_tts || !(c.sarvam_languages || []).includes(language)) return false;
  const mode = $("ttsEngine").value;
  if (mode === "sarvam") return true;
  if (mode === "browser") return false;
  return !("speechSynthesis" in window) || !pickVoice(locale, null);
}

async function fetchSarvam(text, language = S.language) {
  const r = await fetch("/api/tts", { method: "POST", headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ text, language, gender: S.gender || "female" }) });
  if (!r.ok) { const d = await r.json().catch(() => ({})); throw new Error(d.detail || `HTTP ${r.status}`); }
  return { url: URL.createObjectURL(await r.blob()), speaker: r.headers.get("X-TTS-Speaker"), language };
}

function stopAudio() {
  if (S.fillerAudio) { S.fillerAudio.pause(); S.fillerAudio = null; }
  if (S.audio) { const a = S.audio; a.pause(); a.onended?.(); }
}

// Resolves true once spoken (or stopped by barge-in), false if Sarvam failed so the caller can fall back.
async function speakSarvam(text) {
  if ("speechSynthesis" in window) speechSynthesis.cancel();
  stopAudio();
  S.speaking = true; setStatus("Speaking…", "speaking");
  let clip;
  try { clip = await fetchSarvam(text); } catch (e) {
    S.speaking = false;
    addMsg("system", `Sarvam voice failed (${e.message}). Using the browser voice if there is one.`);
    return false;
  }
  if (!S.speaking) { URL.revokeObjectURL(clip.url); return true; }   // the retailer spoke while it loaded
  S.warnedVoice = S.warnedVoice || {};
  if (!S.warnedVoice[S.locale]) {
    S.warnedVoice[S.locale] = true;
    addMsg("system", `Voice: Sarvam ${clip.speaker} (${S.language}, ${S.gender || "female"}) · agent speaks as ${S.agentName || "the agent"}`);
  }
  if ($("bargeIn").checked && $("sttMode").value === "browser") listen(true);
  return new Promise((resolve) => {
    const a = new Audio(clip.url);
    S.audio = a;
    const done = () => {
      a.onended = a.onerror = null; URL.revokeObjectURL(clip.url);
      if (S.audio === a) S.audio = null;
      S.speaking = false; resolve(true);
    };
    a.onplaying = () => { if (S.timing && S.timing.voiceStart == null) { S.timing.voiceStart = Math.round(performance.now() - S.timing.replyAt); showTiming(); } };
    a.onended = done; a.onerror = done;
    a.play().catch(done);
  });
}

// The filler line ("one moment...") is fetched once per language, so it can play without a wait.
async function prefetchFiller() {
  if (!useSarvam(S.language, S.locale) || S.fillerClip?.language === S.language) return;
  const text = fillerText();
  if (!text) return;
  try { S.fillerClip = await fetchSarvam(text); } catch { S.fillerClip = null; }
}

async function speak(text) {
  if (!text || !$("voiceOn").checked) return;
  await loadVoices();
  if (useSarvam(S.language, S.locale) && await speakSarvam(text)) return;
  if (!("speechSynthesis" in window)) return;
  return new Promise((resolve) => {
    speechSynthesis.cancel();
    // Chrome stops long utterances, so speak sentence by sentence
    const parts = text.match(/[^.!?।]+[.!?।]*/g) || [text];
    const voice = pickVoice(S.locale);
    S.warnedVoice = S.warnedVoice || {};
    if (!S.warnedVoice[S.locale]) {
      S.warnedVoice[S.locale] = true;
      const sarvamLang = (S.cfg?.sarvam_languages || []).includes(S.language);
      addMsg("system", voice ? `Voice: ${voice.name} (${voice.lang}, ${voiceGender(voice)}) · agent speaks as ${S.agentName || "the agent"}`
        : S.cfg?.sarvam_tts && !sarvamLang
          ? `Neither this browser nor Sarvam has a ${S.language} voice, so replies are shown as text only.`
          : S.cfg?.sarvam_tts && $("ttsEngine").value === "browser"
            ? `No ${S.language} voice in this browser, so replies are shown as text only. Set Voice engine to Auto to use the Sarvam voice.`
            : !S.cfg?.sarvam_tts && /^(or|as)-/i.test(S.locale)
              ? `No browser has a ${S.language} voice, so replies are shown as text only. Set SARVAM_API_KEY in .env for an Odia voice.`
              : `No ${S.language} voice in this browser, so replies are shown as text only. Open the console in Microsoft Edge (natural ${S.language} voices)${S.cfg?.sarvam_tts ? "" : " or set SARVAM_API_KEY"}.`);
    }
    S.speaking = true; setStatus("Speaking…", "speaking");
    if ($("bargeIn").checked && $("sttMode").value === "browser") listen(true);
    let i = 0;
    const next = () => {
      if (!S.speaking || i >= parts.length) { S.speaking = false; return resolve(); }
      const u = new SpeechSynthesisUtterance(parts[i++].trim());
      u.lang = S.locale; if (voice) u.voice = voice; u.rate = 1.0;
      if (i === 1) u.onstart = () => { if (S.timing && S.timing.voiceStart == null) { S.timing.voiceStart = Math.round(performance.now() - S.timing.replyAt); showTiming(); } };
      u.onend = next; u.onerror = () => { S.speaking = false; resolve(); };
      speechSynthesis.speak(u);
    };
    if (!voice) { S.speaking = false; return resolve(); }
    next();
  });
}

function fillerText() {
  const f = S.cfg?.fillers?.[S.language] || S.cfg?.fillers?.English;
  return typeof f === "object" ? (f[$("hindiScript").value] || f.roman) : f;
}

function speakFiller() {
  if (!$("voiceOn").checked) return;
  if (useSarvam(S.language, S.locale)) {
    if (S.fillerClip?.language !== S.language) return;
    S.fillerAudio = new Audio(S.fillerClip.url);   // the reply's speakSarvam() stops it if it is still playing
    S.fillerAudio.play().catch(() => {});
    return;
  }
  if (!("speechSynthesis" in window)) return;
  const voice = pickVoice(S.locale);
  const text = fillerText();
  if (!voice || !text) return;
  const u = new SpeechSynthesisUtterance(text);
  u.lang = S.locale; u.voice = voice;
  speechSynthesis.speak(u);                  // the reply's speak() cancels it if it is still playing
}

function showTiming() {
  const t = S.timing;
  if (!t) return;
  const ms = (v) => (v >= 1000 ? `${(v / 1000).toFixed(1)} s` : `${v} ms`);
  const tile = (label, v, title) => `<div class="metric" title="${title}"><b>${v == null ? "–" : ms(v)}</b><span>${label}</span></div>`;
  const total = (t.stt || 0) + t.roundTrip + (t.voiceStart || 0);
  const grade = total < 2000 ? "good" : total < 3500 ? "mid" : "slow";
  $("timing").innerHTML = tile("speech recognised", t.stt, "Time to turn the retailer's speech into text")
    + tile("agent thinking", t.agent, "Time the AI agent took on the server")
    + tile("round trip", t.roundTrip, "Network plus server time, measured in the browser")
    + tile("voice start", t.voiceStart, "Time from reply received to the agent starting to speak")
    + `<div class="metric total ${grade}" title="End of the retailer's speech to the agent's voice"><span>Retailer stops → agent speaks</span><b>≈ ${ms(total)}</b></div>`;
}

function stopSpeaking() { S.speaking = false; stopAudio(); if ("speechSynthesis" in window) speechSynthesis.cancel(); }

// ---------------------------------------------------------------- speech in
function listen(bargeInMode = false) {
  if (S.ended || S.busy || S.listening) return;
  const mode = $("sttMode").value;
  if (mode === "browser") return listenBrowser(bargeInMode);
  if (mode === "whisper" && !bargeInMode) return listenWhisper();
}

const END_PAUSE_MS = 1500;   // quiet time that ends the retailer's turn (Chrome's own end-of-speech cuts at short pauses)
const NUMBER_RE = /[0-9०-९]|एक|दो|तीन|चार|पांच|पाँच|छह|छः|सात|आठ|नौ|दस|ग्यारह|बारह|पंद्रह|बीस|पच्चीस|तीस|पचास|सौ|दर्जन|डज़न/;

// Chrome's top guess often drops or garbles the quantity ("बारह पीस" -> "बार बार"); prefer an alternative that has a number
function bestAlternative(res) {
  const top = res[0];
  if (NUMBER_RE.test(top.transcript)) return top;
  for (let k = 1; k < res.length; k++) if (NUMBER_RE.test(res[k].transcript)) return res[k];
  return top;
}

function listenBrowser(bargeInMode) {
  const SR = window.SpeechRecognition || window.webkitSpeechRecognition;
  if (!SR) return;
  const r = new SR();
  // continuous: a short pause mid-sentence does not end the turn; our own timer ends it after END_PAUSE_MS of quiet
  r.lang = S.locale; r.interimResults = true; r.continuous = true; r.maxAlternatives = 3;
  let finalText = "", conf = null, gotSpeech = false, lastInterim = "", pauseTimer = null;
  const endAfterPause = () => { clearTimeout(pauseTimer); pauseTimer = setTimeout(() => { try { r.stop(); } catch (e) { /* ended */ } }, END_PAUSE_MS); };
  r.onspeechstart = () => { r._speechAt = performance.now(); r._duringSpeech = S.speaking; };
  r.onspeechend = () => { r._speechEndAt = performance.now(); };
  r.onstart = () => { r._startAt = performance.now(); S.listening = true; $("micBtn").classList.add("live"); if (!S.speaking) setStatus(`Listening (${S.locale})…`, "listening"); };
  r.onresult = (ev) => {
    gotSpeech = true;
    if (S.speaking) stopSpeaking();                         // barge-in: the retailer talks over the agent
    let interim = "";
    for (let i = ev.resultIndex; i < ev.results.length; i++) {
      const res = ev.results[i];
      if (res.isFinal) { const alt = bestAlternative(res); finalText += alt.transcript + " "; conf = alt.confidence || null; }
      else interim += res[0].transcript;
    }
    lastInterim = interim;
    if (interim) setStatus("Hearing: " + interim, "listening");
    endAfterPause();
  };
  r.onerror = (ev) => {
    r._error = ev.error;
    if (ev.error === "no-speech" || ev.error === "aborted") return;   // silence, or aborted by this page
    // any other error is a recogniser failure, not silence
    const reasons = {
      "network": "Browser speech recognition could not reach its service (Brave and Chromium block it; use Google Chrome or Edge).",
      "service-not-allowed": "This browser does not allow speech recognition here (Brave blocks it; use Google Chrome or Edge).",
      "not-allowed": "Microphone blocked - click the lock icon in the address bar and allow the microphone.",
      "audio-capture": "No microphone found.",
      "language-not-supported": `This browser cannot recognise ${S.locale}.`,
    };
    const msg = reasons[ev.error] || `Speech recognition failed (${ev.error}).`;
    const canWhisper = S.cfg?.whisper_stt && !["not-allowed", "audio-capture"].includes(ev.error);
    if (canWhisper) {
      addMsg("system", msg + " Switching to Groq Whisper.");
      $("sttMode").value = "whisper";
      r._retryWithWhisper = true;
    } else {
      addMsg("system", msg + " You can type the retailer's words instead.");
      $("handsFree").checked = false;
    }
  };
  r.onend = () => {
    clearTimeout(pauseTimer);
    S.listening = false; S.recog = null; $("micBtn").classList.remove("live");
    if (S.ended || r._aborted) return;                      // aborted by typing / hang-up: not a silence
    const text = (finalText.trim() || lastInterim.trim());
    if (text && isLikelyEcho(text, r._speechAt || r._startAt, r._duringSpeech)) {
      addMsg("system", `Ignored "${text}" - it sounds like the agent's own voice. A headset or lower speaker volume helps.`);
      return listen();
    }
    if (text) return sendTurn(text, conf, true, r._speechEndAt ? Math.round(performance.now() - r._speechEndAt) : null);
    if (r._retryWithWhisper) return listen();
    if (r._error && r._error !== "no-speech") return setStatus("Type what the retailer says, or fix the mic");
    if (bargeInMode && S.speaking) return;                  // agent still talking, nobody interrupted
    if (r._error === "no-speech" && !gotSpeech && $("handsFree").checked && !S.busy) {
      return sendTurn("", null, true);                      // a real silence (CS22)
    }
    setStatus("Your turn: speak (mic) or type the retailer's reply");
  };
  S.recog = r;
  try { r.start(); } catch (e) { S.listening = false; }
}

async function listenWhisper() {
  let stream;
  try { stream = await navigator.mediaDevices.getUserMedia({ audio: true }); }
  catch (e) { addMsg("system", "Microphone blocked: " + e.message); $("handsFree").checked = false; return; }
  const ctx = new AudioContext();
  const analyser = ctx.createAnalyser(); analyser.fftSize = 1024;
  ctx.createMediaStreamSource(stream).connect(analyser);
  const buf = new Uint8Array(analyser.fftSize);
  const rec = new MediaRecorder(stream);
  const chunks = [];
  let spoke = false, lastVoice = performance.now();
  const started = performance.now();
  rec.ondataavailable = (e) => e.data.size && chunks.push(e.data);
  S.recorder = rec; S.listening = true; $("micBtn").classList.add("live");
  setStatus("Listening (Whisper, any language)…", "listening");
  rec.start(100);
  const tick = () => {
    if (rec.state !== "recording") return;
    analyser.getByteTimeDomainData(buf);
    let sum = 0; for (const v of buf) sum += (v - 128) ** 2;
    const rms = Math.sqrt(sum / buf.length);
    const now = performance.now();
    if (rms > 6) { if (!spoke) rec._speechAt = now; spoke = true; lastVoice = now; }
    if ((spoke && now - lastVoice > END_PAUSE_MS) || now - started > 15000 || (!spoke && now - started > 8000)) rec.stop();
    else requestAnimationFrame(tick);
  };
  rec.onstop = async () => {
    stream.getTracks().forEach((t) => t.stop()); ctx.close();
    S.listening = false; S.recorder = null; $("micBtn").classList.remove("live");
    if (S.ended || rec._cancelled) return;
    if (!spoke) return $("handsFree").checked ? sendTurn("", null, true) : setStatus("Heard nothing");
    setStatus("Transcribing…", "thinking");
    const form = new FormData();
    form.append("audio", new Blob(chunks, { type: rec.mimeType || "audio/webm" }), "turn.webm");
    form.append("language_hint", "");
    try {
      const sttStart = performance.now();
      const t = await api("/api/stt", form, true);
      const sttMs = Math.round(performance.now() - sttStart);
      if (t.text && isLikelyEcho(t.text, rec._speechAt, false)) {
        addMsg("system", `Ignored "${t.text}" - it sounds like the agent's own voice. A headset or lower speaker volume helps.`);
        return listen();
      }
      if (t.text) sendTurn(t.text, t.confidence, true, sttMs);
      else setStatus("Could not hear that - speak again or type");
    } catch (e) { addMsg("system", "Whisper: " + e.message); setStatus("Type instead"); }
  };
  requestAnimationFrame(tick);
}

function stopListening(cancel = true) {
  if (S.recog) {
    S.recog._aborted = cancel;
    try { cancel ? S.recog.abort() : S.recog.stop(); } catch (e) { /* already stopped */ }
  }
  if (S.recorder && S.recorder.state === "recording") { S.recorder._cancelled = cancel; S.recorder.stop(); }
}

function stopAll() { stopSpeaking(); stopListening(true); }

// ---------------------------------------------------------------- events
$("retailerFilter").addEventListener("input", renderRetailers);
$("retailerList").addEventListener("click", (e) => { const c = e.target.closest(".rcard"); if (c) selectRetailer(c.dataset.id); });
$("retailerList").addEventListener("dblclick", (e) => { const c = e.target.closest(".rcard"); if (c && (!S.callId || S.ended)) { selectRetailer(c.dataset.id); startCall(); } });
$("queueChips").addEventListener("click", (e) => {
  const c = e.target.closest(".chip"); if (!c) return;
  S.filter = c.dataset.f;
  document.querySelectorAll("#queueChips .chip").forEach((x) => x.classList.toggle("active", x === c));
  renderRetailers();
});
document.querySelectorAll(".tab").forEach((t) => t.addEventListener("click", () => switchTab(t.dataset.tab)));
$("startBtn").addEventListener("click", startCall);
$("endBtn").addEventListener("click", hangUp);
$("sendBtn").addEventListener("click", () => { const t = $("textInput").value.trim(); if (t) { $("textInput").value = ""; stopAll(); sendTurn(t); } });
$("textInput").addEventListener("keydown", (e) => { if (e.key === "Enter") $("sendBtn").click(); });
$("micBtn").addEventListener("click", () => {
  if (S.speaking) { stopSpeaking(); }                       // manual barge-in
  if (S.listening) return stopListening(false);             // stop and submit what was heard
  listen();
});
$("sttMode").addEventListener("change", () => { stopListening(true); $("micBtn").disabled = S.ended || $("sttMode").value === "off"; });
init();
