// Call Console: turn-based, hands-free voice loop around the /api endpoints.
// Speech in:  Chrome Web Speech API (locale follows the call language) or Groq Whisper via /api/stt.
// Speech out: browser speechSynthesis with a voice matching the call language.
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

function setStatus(text, cls = "") { const el = $("status"); el.textContent = text; el.className = "status " + cls; }

function addMsg(who, text, extra = "") {
  if (!text) return;
  const div = document.createElement("div");
  div.className = "msg " + who;
  const label = who === "agent" ? (S.cfg?.agent_name || "Agent") : who === "retailer" ? "Retailer" : "";
  div.innerHTML = (label ? `<span class="who">${label}${extra ? " · " + esc(extra) : ""}</span>` : "") + esc(text);
  $("transcript").appendChild(div);
  $("transcript").scrollTop = $("transcript").scrollHeight;
}

// ---------------------------------------------------------------- init
async function init() {
  try {
    const [health, cfg, retailers] = await Promise.all([api("/api/health"), api("/api/config"), api("/api/retailers")]);
    S.cfg = cfg; S.retailers = retailers;
    $("health").innerHTML = [
      `<span class="pill">Sim date ${esc(health.sim_date)}</span>`,
      `<span class="pill ${health.llm_key_set ? "ok" : "bad"}">LLM ${esc(health.llm_provider)} ${health.llm_key_set ? "ready" : "key missing"}</span>`,
      `<span class="pill ${health.whisper_stt ? "ok" : ""}">Whisper ${health.whisper_stt ? "available" : "off"}</span>`,
    ].join("");
    if (!health.whisper_stt) $("sttMode").querySelector('option[value="whisper"]').disabled = true;
    renderRetailers();
  } catch (e) { setStatus("Server not reachable: " + e.message); }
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

function renderRetailers() {
  const q = $("retailerFilter").value.trim().toLowerCase();
  const sel = $("retailerSelect");
  const keep = sel.value;
  sel.innerHTML = "";
  for (const r of S.retailers) {
    const tag = r.dnc ? "DNC" : (r.plan_status === "CALL" ? `CALL #${r.call_sequence}` : (r.plan_status || ""));
    const label = `${r.retailer_id} · ${r.name} · ${r.city} · ${r.language} · ${tag}`;
    if (q && !label.toLowerCase().includes(q)) continue;
    const o = document.createElement("option");
    o.value = r.retailer_id; o.textContent = label;
    if (r.dnc) o.style.color = "var(--danger)";
    sel.appendChild(o);
  }
  if (keep && [...sel.options].some((o) => o.value === keep)) sel.value = keep;
  else if (sel.options.length) sel.value = [...sel.options].some((o) => o.value === "R064") ? "R064" : sel.options[0].value;
  showRetailerInfo();
}

function showRetailerInfo() {
  const r = S.retailers.find((x) => x.retailer_id === $("retailerSelect").value);
  $("retailerInfo").textContent = r ? `${r.distributor_id} · window ${r.calling_window} · priority ${r.priority ?? "-"} · ${r.reasons || ""}` : "";
}

// ---------------------------------------------------------------- call lifecycle
async function startCall() {
  const rid = $("retailerSelect").value;
  if (!rid) return;
  stopAll();
  $("transcript").innerHTML = ""; $("trace").innerHTML = ""; $("latency").textContent = ""; $("timing").textContent = "";
  $("waBox").hidden = true; S.timing = null;
  $("orderBox").hidden = true; $("outcome").textContent = "-";
  setStatus("Dialling " + rid + "…", "thinking");
  try {
    const d = await api("/api/call/start", { retailer_id: rid, hindi_script: $("hindiScript").value });
    S.callId = d.call_id; S.ended = d.ended;
    renderBrief(d);
    addMsg("system", `Call ${d.call_id} → ${d.retailer.name}, ${d.retailer.city} (${d.retailer.language}, distributor ${d.retailer.distributor_id})`);
    if (d.error) { addMsg("system", d.error); }
    setCallUi(!d.ended);
    await handleTurn(d);
  } catch (e) { setStatus("Could not start: " + e.message); }
}

async function hangUp() {
  if (!S.callId) return;
  stopAll();
  try {
    const d = await api(`/api/call/${S.callId}/hangup`, {});
    addMsg("system", "Retailer hung up.");
    renderState(d.state, d.order);
  } catch (e) { addMsg("system", e.message); }
  S.ended = true; setCallUi(false); setStatus("Call ended");
}

function setCallUi(live) {
  $("startBtn").disabled = live; $("endBtn").disabled = !live;
  $("textInput").disabled = !live; $("sendBtn").disabled = !live;
  $("micBtn").disabled = !live || $("sttMode").value === "off";
  if (live) $("textInput").focus();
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
    const d = await api("/api/turn", { call_id: S.callId, text, confidence, stt_ms: sttMs });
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
  $("langBadge").textContent = `${d.language} · ${d.locale}`;
  renderState(d.state, d.order);
  renderTrace(d.tool_trace || [], d);
  if (d.text) addMsg("agent", d.text, d.latency_ms ? `${d.latency_ms} ms` : "");
  if (d.ended) {
    setCallUi(false);
    await speak(d.text);
    setStatus(`Call ended · outcome: ${d.state?.outcome || "-"}`);
    return;
  }
  S.lastAgentText = d.text;
  await speak(d.text);
  S.ttsEndedAt = performance.now();
  if ($("handsFree").checked && $("sttMode").value !== "off" && !S.ended) {
    await new Promise((res) => setTimeout(res, 700));       // let the speaker's echo die down first
    if (!S.ended && !S.busy) listen();
  } else setStatus("Your turn - speak (🎤) or type");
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
  const items = (b.replenish || []).map((x) =>
    `<div class="brief-item">• ${esc(x.product)} - last ${x.last_qty}, usual ${x.avg_monthly_qty}/mo, suggest <b>${x.suggested_qty}</b> (stock ${x.distributor_stock})</div>`).join("");
  const oos = (b.out_of_stock_skus_they_buy || []).map((x) => `<div class="brief-item">⚠ ${esc(x.product)} out of stock → ${esc(x.alternatives.join(", ") || "no alternative")}</div>`).join("");
  const xs = b.cross_sell ? `<div class="brief-item">➕ Cross-sell: ${esc(b.cross_sell.product)} ×${b.cross_sell.trial_qty} - ${esc(b.cross_sell.reason)}</div>` : "";
  const up = b.upsell ? `<div class="brief-item">⬆ Upsell: ${esc(b.upsell.from)} → ${esc(b.upsell.to)} - ${esc(b.upsell.reason)}</div>` : "";
  const plan = d.plan ? `<div class="brief-item muted">Planner: ${esc(d.plan.status)} · priority ${d.plan.priority} · ${esc(d.plan.reasons)}</div>` : "";
  $("brief").classList.remove("muted");
  $("brief").innerHTML = plan + items + oos + xs + up + `<div class="brief-item muted">Typical order ₹${inr(b.retailer?.typical_order_value_inr)} · re-confirm above ₹${inr(b.soft_cap_inr)}</div>`;
}

function renderState(state, order) {
  if (!state) return;
  const tbody = $("cart").querySelector("tbody");
  tbody.innerHTML = (state.cart || []).map((l) =>
    `<tr><td>${esc(l.product)}${l.source && l.source !== "requested" ? ` <span class="muted">(${esc(l.source)})</span>` : ""}</td><td class="num">${l.qty}</td><td class="num">${inr(l.value_inr)}</td></tr>`).join("")
    || `<tr><td colspan="3" class="muted">Empty</td></tr>`;
  $("cartTotal").textContent = inr(state.cart_total_inr);
  $("readback").innerHTML = state.order_id ? `<span class="flag ok">Order placed: ${esc(state.order_id)}</span>`
    : (state.cart?.length ? (state.readback_current ? `<span class="flag ok">Read back - waiting for a clear yes</span>`
      : `<span class="flag">Not read back yet - cannot be confirmed</span>`) : "");
  const tasks = (state.tasks || []).map((t) => `${t.kind} ${t.task_id}`).join(", ");
  $("outcome").innerHTML = `Outcome: <b>${esc(state.outcome || (state.ended ? "-" : "in progress"))}</b> · identity: ${esc(state.identity)}${tasks ? `<br>Records: ${esc(tasks)}` : ""}`;
  if (order) { $("orderBox").hidden = false; $("orderJson").textContent = JSON.stringify(order, null, 2); }
  if (order?.notification?.text) { $("waBox").hidden = false; $("waText").textContent = order.notification.text; }
}

function renderTrace(trace, d) {
  $("trace").innerHTML = trace.map((t) => {
    const ok = t.result && t.result.ok;
    const detail = ok ? "" : ` → <b>${esc(t.result?.error || "error")}</b> ${esc(t.result?.message || "")}`;
    return `<div class="tool ${ok ? "ok" : "err"}"><code>${esc(t.tool)}(${esc(JSON.stringify(t.args))})</code>${detail}</div>`;
  }).join("") || `<span class="muted">No tool calls</span>`;
  const u = d.usage || {};
  showTiming();
  $("latency").textContent = d.latency_ms ? `Agent turn ${d.latency_ms} ms · tokens in ${u.input_tokens ?? 0} / out ${u.output_tokens ?? 0}${d.error ? " · warning: " + d.error : ""}` : "";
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

function pickVoice(locale) {
  const voices = speechSynthesis.getVoices();
  const norm = (l) => (l || "").replace("_", "-").toLowerCase();
  const base = locale.split("-")[0];
  let cands = voices.filter((v) => norm(v.lang) === locale.toLowerCase());
  if (!cands.length) cands = voices.filter((v) => norm(v.lang).split("-")[0] === base);
  if (!cands.length && base === "en") cands = voices.filter((v) => norm(v.lang).startsWith("en"));
  // prefer natural / neural / online voices (Edge "Online (Natural)", Chrome "Google …") over robotic local ones
  const score = (v) => (/natural|neural|online/i.test(v.name) ? 4 : 0) + (/google|microsoft/i.test(v.name) ? 2 : 0)
    + (v.localService ? 0 : 1);
  return cands.sort((a, b) => score(b) - score(a))[0] || null;
}

async function speak(text) {
  if (!text || !$("voiceOn").checked || !("speechSynthesis" in window)) return;
  await loadVoices();
  return new Promise((resolve) => {
    speechSynthesis.cancel();
    // Chrome stops long utterances, so speak sentence by sentence
    const parts = text.match(/[^.!?।]+[.!?।]*/g) || [text];
    const voice = pickVoice(S.locale);
    S.warnedVoice = S.warnedVoice || {};
    if (!S.warnedVoice[S.locale]) {
      S.warnedVoice[S.locale] = true;
      addMsg("system", voice ? `Voice: ${voice.name} (${voice.lang})`
        : `No ${S.locale} voice in this browser - replies shown as text only. Microsoft Edge has natural Indian voices.`);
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
  if (!$("voiceOn").checked || !("speechSynthesis" in window)) return;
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
  const parts = [];
  if (t.stt != null) parts.push(`heard in ${t.stt} ms`);
  parts.push(`agent ${t.agent} ms`, `network+server ${t.roundTrip} ms`);
  if (t.voiceStart != null) parts.push(`voice started ${t.voiceStart} ms after reply`);
  const total = (t.stt || 0) + t.roundTrip + (t.voiceStart || 0);
  $("timing").textContent = `Turn timing: ${parts.join(" · ")} · end of speech → agent voice ≈ ${total} ms`;
}

function stopSpeaking() { S.speaking = false; if ("speechSynthesis" in window) speechSynthesis.cancel(); }

// ---------------------------------------------------------------- speech in
function listen(bargeInMode = false) {
  if (S.ended || S.busy || S.listening) return;
  const mode = $("sttMode").value;
  if (mode === "browser") return listenBrowser(bargeInMode);
  if (mode === "whisper" && !bargeInMode) return listenWhisper();
}

function listenBrowser(bargeInMode) {
  const SR = window.SpeechRecognition || window.webkitSpeechRecognition;
  if (!SR) return;
  const r = new SR();
  r.lang = S.locale; r.interimResults = true; r.continuous = false; r.maxAlternatives = 1;
  let finalText = "", conf = null, gotSpeech = false;
  r.onspeechstart = () => { r._speechAt = performance.now(); r._duringSpeech = S.speaking; };
  r.onspeechend = () => { r._speechEndAt = performance.now(); };
  r.onstart = () => { r._startAt = performance.now(); S.listening = true; $("micBtn").classList.add("live"); if (!S.speaking) setStatus(`Listening (${S.locale})…`, "listening"); };
  r.onresult = (ev) => {
    gotSpeech = true;
    if (S.speaking) stopSpeaking();                         // barge-in: the retailer talks over the agent
    let interim = "";
    for (let i = ev.resultIndex; i < ev.results.length; i++) {
      const res = ev.results[i];
      if (res.isFinal) { finalText += res[0].transcript; conf = res[0].confidence || null; }
      else interim += res[0].transcript;
    }
    if (interim) setStatus("Hearing: " + interim, "listening");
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
    S.listening = false; S.recog = null; $("micBtn").classList.remove("live");
    if (S.ended || r._aborted) return;                      // aborted by typing / hang-up: not a silence
    const text = finalText.trim();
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
    setStatus("Your turn - speak (🎤) or type");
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
    if ((spoke && now - lastVoice > 1100) || now - started > 15000 || (!spoke && now - started > 8000)) rec.stop();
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
$("retailerSelect").addEventListener("change", showRetailerInfo);
$("retailerSelect").addEventListener("dblclick", () => !S.callId || S.ended ? startCall() : null);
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
