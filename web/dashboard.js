// Sales dashboard: reads /api/dashboard (read-only) for one result set, written for a first-time reader.
"use strict";

const $ = (id) => document.getElementById(id);
const esc = (s) => String(s ?? "").replace(/[&<>"]/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" }[c]));
const num = (n) => (n == null ? "–" : Number(n).toLocaleString("en-IN"));
const pct = (x) => (x == null ? "–" : `${Math.round(x * 100)}%`);
const inr = (n) => (n == null ? "–" : "₹" + Number(n).toLocaleString("en-IN", { maximumFractionDigits: 2 }));
const inrShort = (n) => {                    // ₹15.6 lakh, ₹2.3 crore: how Indian sales teams read money
  if (n == null) return "–";
  if (n >= 1e7) return `₹${(n / 1e7).toFixed(1)} crore`;
  if (n >= 1e5) return `₹${(n / 1e5).toFixed(1)} lakh`;
  return inr(Math.round(n));
};
const AI_ALL_IN_PER_CALL = 7;                // impact model, base case: phone line, speech, AI model, servers, people

// ---------------------------------------------------------------- data sources, in plain words
function describeRun(id, label) {
  if (id === "live") return {
    name: "Calls made in the Call Console", real: true,
    desc: "Every call made by hand in the Call Console with the real AI model. It grows as you make test calls." };
  if (id === "scenarios") return {
    name: "Test scenarios on the real AI model", real: true,
    desc: "Scripted test calls (the workbook's scenarios and the brief's surprise scenarios) played against the real AI "
      + "model. The place to see complaints, escalations and competitor notes." };
  const m = id.match(/^campaign:(\d{4})(\d{2})(\d{2})-(\d{2})(\d{2})/);
  if (m) {
    const when = new Date(+m[1], +m[2] - 1, +m[3], +m[4], +m[5]);
    const day = when.toLocaleDateString("en-IN", { day: "numeric", month: "short" });
    const time = when.toLocaleTimeString("en-IN", { hour: "2-digit", minute: "2-digit", hour12: false });
    return {
      name: `Simulated calling day · ${day}, ${time}`, real: false,
      desc: "A full calling day for 1,000 shops (the 100 in the data, copied), dialled many at a time with retries and "
        + "callbacks, using a stand-in AI model. Use it to judge scale and the calling process. Shop answers are "
        + "simulated, so order sizes and complaint counts are not realistic." };
  }
  return { name: label || id, real: true, desc: "" };
}

// ---------------------------------------------------------------- building blocks
function table(rows, cols, emptyHint) {
  if (!rows || !rows.length) {
    return `<div class="empty">Nothing recorded in these calls.${emptyHint ? " " + esc(emptyHint) : ""}</div>`;
  }
  const head = cols.map((c) => `<th class="${c.n ? "n" : ""}">${esc(c.h)}</th>`).join("");
  const body = rows.map((r) => `<tr>${cols.map((c) => `<td class="${c.n ? "n" : ""}">${c.f ? c.f(r) : esc(r[c.k])}</td>`).join("")}</tr>`).join("");
  return `<table><thead><tr>${head}</tr></thead><tbody>${body}</tbody></table>`;
}

function kpi(name, question, value, unit, detail) {
  return `<div class="kpi"><div class="k">${esc(name)}</div><div class="q">${esc(question)}</div>`
    + `<div class="v">${value}</div><div class="u">${unit}</div><div class="d">${detail}</div></div>`;
}

const bar = (x) => (x == null ? "" : `<span class="bar"><i style="width:${Math.round(x * 100)}%"></i></span>`);

// ---------------------------------------------------------------- page
function render(d, source) {
  const k = d.kpis, e = k.engagement, p = k.productivity, c = k.conversion, v = k.order_value, a = k.assortment, cost = k.cost;

  // the story in one line: dialled -> answered -> orders -> value
  const dialled = e.dials != null;
  $("funnel").innerHTML = [
    [num(dialled ? e.dials : e.connected), dialled ? "calls dialled" : "calls held"],
    [num(e.connected), dialled ? `answered (${pct(e.connect_rate)})` : "answered by the shop"],
    [num(c.orders), `orders (${pct(c.order_conversion)} of answered calls)`],
    [inrShort(v.total_inr), "of confirmed orders"],
  ].map(([val, l]) => `<div><div class="v">${val}</div><div class="l">${l}</div></div>`).join("");

  const callbacks = e.callbacks_made
    ? `${num(e.callbacks_answered)} of ${num(e.callbacks_made)} callbacks reached the shop at its chosen time`
    : `${num(e.callbacks_requested)} callbacks booked at the shop's chosen time`;
  const peak = p.peak_calls_at_once_per_process;
  $("kpis").innerHTML = [
    kpi("Retailer engagement", "Are shops picking up and talking?",
      e.connect_rate != null ? pct(e.connect_rate) : num(e.connected),
      e.connect_rate != null ? "of calls were answered" : "conversations held",
      `${callbacks} · <b>${num(e.language_switches_handled)}</b> calls where the shop switched language and the agent followed`
      + ` · ${num(e.complaints_logged_and_escalated)} complaints passed to a person`),
    kpi("Calling productivity", "How many calls can it handle?",
      peak != null ? num(peak) : "–",
      peak != null ? "calls at the same time, on one server" : "shown for simulated calling days",
      peak != null
        ? `${num(p.outlets_in_plan)} shops called in ${Math.round(p.wall_seconds_for_the_day)} seconds (simulated time) · `
          + `a human telecaller: <b>1 call at a time, about ${p.human_connected_calls_per_day} a day</b>`
        : "Choose a simulated calling day above to see how many calls run at once."),
    kpi("Order conversion", "How many answered calls end in an order?",
      pct(c.order_conversion), "of answered calls ended in a confirmed order",
      `${num(c.orders)} orders from ${num(c.connected_calls)} answered calls · every order is read back and confirmed by the shop first`),
    kpi("Average order value", "How big is each order?",
      inr(v.average_inr), "per order, at distributor billing price",
      `${v.lines_per_order != null ? Number(v.lines_per_order).toFixed(1) : "–"} products per order`
      + `${v.vs_shop_typical != null ? ` · ${Math.round(v.vs_shop_typical * 100)}% of the shop's usual order value` : ""}`
      + ` · ${inrShort(v.total_inr)} in total`),
    kpi("Assortment penetration", "Are shops trying new products?",
      pct(a.share_of_orders_with_a_new_product), "of orders included a product new to the shop",
      `New-product suggestions accepted: <b>${num(a.cross_sell_accepted)} of ${num(a.cross_sell_offers_answered)}</b> (${pct(a.cross_sell_acceptance)})`
      + (a.upsell_offers_answered ? ` · bigger pack accepted: <b>${num(a.upsell_accepted)} of ${num(a.upsell_offers_answered)}</b>` : "")),
    kpi("Cost per order", "What does each order cost?",
      inr(cost.per_order_inr), "AI model cost per order",
      `${inr(cost.per_connected_call_inr)} per answered call for the AI model alone. All-in (phone line, speech, servers, `
      + `people for escalations) about <b>₹${AI_ALL_IN_PER_CALL} per call vs ${inr(cost.human_per_call_inr)} for a human telecaller</b> `
      + `(${inr(cost.human_per_order_inr)} per human order). All-in figures: impact model, base case.`),
  ].join("");

  $("dispatch").innerHTML = table(d.dispatch, [
    { h: "Distributor", k: "distributor_id" }, { h: "Orders", k: "orders", n: 1 },
    { h: "Order value", n: 1, f: (r) => inr(r.value_inr) },
    { h: "What to pack (product × units)", f: (r) => r.skus.slice(0, 6).map((s) => `${esc(s.product)} × ${s.units}`).join(" · ")
      + (r.skus.length > 6 ? ` · +${r.skus.length - 6} more` : "") },
    { h: "Needs a check", n: 1, f: (r) => (r.held_for_review ? `<span class="tag">${r.held_for_review} unusually large</span>` : "–") },
  ], "Orders appear here once a shop confirms one.");

  const i = d.intelligence;
  $("lost").innerHTML = table(i.lost_demand_on_calls, [
    { h: "Distributor", k: "distributor_id" }, { h: "Product", k: "product" },
    { h: "Times asked", k: "asks", n: 1 }, { h: "Shops", k: "shops", n: 1 },
    { h: "Missed sale", n: 1, f: (r) => (r.units_short ? `${r.units_short} pcs · ${inr(r.value_short_inr)}` : "–") },
  ], "Appears when a shop asks for something its distributor has run out of.");
  $("gapsWhy").textContent = "From the data: shops due a call usually buy these, and their distributor has none in stock "
    + `(about ${inrShort(i.restock_alerts_total_monthly_inr)} of monthly sales at risk).`;
  $("gaps").innerHTML = table(i.restock_alerts, [
    { h: "Distributor", k: "distributor_id" }, { h: "Out of stock", k: "product" }, { h: "Shops", k: "shops", n: 1 },
    { h: "Monthly sales at risk", n: 1, f: (r) => `${num(r.monthly_units)} pcs · ${inr(r.monthly_value_inr)}` },
    { h: "Agent offers instead", f: (r) => esc(r.substitute || "–") },
  ]);
  $("xsell").innerHTML = table(i.cross_sell_answers, [
    { h: "Type", f: (r) => (r.offer_type === "upsell" ? `<span class="kind up">Bigger pack</span>` : `<span class="kind">New product</span>`) },
    { h: "Product", k: "product" }, { h: "Yes", k: "accepted", n: 1 }, { h: "No", k: "declined", n: 1 },
    { h: "Accepted", n: 1, f: (r) => `${bar(r.acceptance)}${pct(r.acceptance)}` },
  ], "Appears once shops answer a suggestion.");
  $("compl").innerHTML = table(i.complaints_by_type, [{ h: "Complaint", k: "category" }, { h: "Count", k: "count", n: 1 }],
    "Simulated calling days have none; the test scenarios include some.")
    + `<div style="height:10px"></div>`
    + table(i.escalations_by_reason, [{ h: "Passed to a person because", k: "reason" }, { h: "Count", k: "count", n: 1 }]);
  $("comp").innerHTML = table(i.competitor_notes, [{ h: "Brand", k: "brand" }, { h: "Shop", k: "retailer" }, { h: "What was said", k: "details" }],
    "Appears when a shop mentions another brand's scheme or price; try the test scenarios.");

  $("note").textContent = `${source.name}: ${num(d.calls)} calls. AI model cost basis: ${cost.basis || "–"}. `
    + "Phone and speech prices behind the all-in cost are list-price assumptions (docs/cost_measured.md, docs/business_impact.md).";
}

async function load(run, label) {
  const source = describeRun(run, label);
  $("runDesc").innerHTML = `<span class="badge ${source.real ? "real" : "sim"}">${source.real ? "Real AI model" : "Simulated"}</span>${esc(source.desc)}`;
  const r = await fetch(`/api/dashboard?run=${encodeURIComponent(run)}`);
  if (!r.ok) { $("kpis").innerHTML = `<div class="empty">Could not load these results.</div>`; return; }
  render(await r.json(), source);
}

(async function init() {
  const runs = await (await fetch("/api/runs")).json();
  const labels = Object.fromEntries(runs.map((r) => [r.id, r.label]));
  let latest = true;                         // runs come newest first
  $("run").innerHTML = runs.map((r) => {
    let name = describeRun(r.id, r.label).name;
    if (r.id.startsWith("campaign:") && latest) { name += " (latest)"; latest = false; }
    return `<option value="${esc(r.id)}">${esc(name)}</option>`;
  }).join("");
  const wanted = new URLSearchParams(location.search).get("run");
  const first = wanted || (runs.find((r) => r.id.startsWith("campaign:")) || runs.find((r) => r.id === "scenarios") || runs[0]).id;
  $("run").value = first;
  $("run").addEventListener("change", () => {
    history.replaceState(null, "", `?run=${encodeURIComponent($("run").value)}`);
    load($("run").value, labels[$("run").value]);
  });
  load(first, labels[first]);
})();
