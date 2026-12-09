// Sales dashboard: reads /api/dashboard (read-only) for one result set.
"use strict";

const $ = (id) => document.getElementById(id);
const esc = (s) => String(s ?? "").replace(/[&<>"]/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" }[c]));
const inr = (n) => (n == null ? "–" : "₹" + Number(n).toLocaleString("en-IN", { maximumFractionDigits: 2 }));
const pct = (x) => (x == null ? "–" : `${Math.round(x * 100)}%`);
const num = (n) => (n == null ? "–" : Number(n).toLocaleString("en-IN"));

function table(rows, cols) {
  if (!rows || !rows.length) return `<div class="empty">Nothing recorded in this result set.</div>`;
  const head = cols.map((c) => `<th class="${c.n ? "n" : ""}">${esc(c.h)}</th>`).join("");
  const body = rows.map((r) => `<tr>${cols.map((c) => `<td class="${c.n ? "n" : ""}">${c.f ? c.f(r) : esc(r[c.k])}</td>`).join("")}</tr>`).join("");
  return `<table><thead><tr>${head}</tr></thead><tbody>${body}</tbody></table>`;
}

function kpi(label, value, detail) {
  return `<div class="kpi"><div class="k">${esc(label)}</div><div class="v">${value}</div><div class="d">${detail}</div></div>`;
}

function render(d) {
  const k = d.kpis, e = k.engagement, p = k.productivity, c = k.conversion, v = k.order_value, a = k.assortment, $c = k.cost;
  $("kpis").innerHTML = [
    kpi("Retailer engagement", e.connect_rate != null ? pct(e.connect_rate) : num(e.connected),
      (e.connect_rate != null ? `${num(e.connected)} of ${num(e.dials)} dials answered · ` : `${num(e.connected)} conversations · `)
      + `${num(e.callbacks_requested)} callbacks booked${e.callbacks_made ? `, ${num(e.callbacks_answered)} of ${num(e.callbacks_made)} answered` : ""}`
      + ` · ${num(e.language_switches_handled)} language switches · ${num(e.complaints_logged_and_escalated)} complaints escalated`),
    kpi("Calling productivity", p.peak_calls_at_once_per_process != null ? `${num(p.peak_calls_at_once_per_process)} at once` : "–",
      p.peak_calls_at_once_per_process != null
        ? `calls in progress at the same time in one server process · ${num(p.outlets_in_plan)} outlets dialled in ${Math.round(p.wall_seconds_for_the_day)} s · a telecaller: <b>1 at a time, ~${p.human_connected_calls_per_day} a day</b>`
        : "measured by a campaign run (pick one above)"),
    kpi("Order conversion", pct(c.order_conversion), `${num(c.orders)} orders from ${num(c.connected_calls)} connected calls`),
    kpi("Average order value", inr(v.average_inr),
      `${v.vs_shop_typical != null ? `${Math.round(v.vs_shop_typical * 100)}% of the shop's usual order · ` : ""}${v.lines_per_order ?? "–"} lines per order · total ${inr(v.total_inr)}`),
    kpi("Assortment penetration", pct(a.share_of_orders_with_a_new_product),
      `orders with a product new to the shop · cross-sell accepted ${num(a.cross_sell_accepted)} of ${num(a.cross_sell_offers_answered)} (${pct(a.cross_sell_acceptance)})`),
    kpi("Cost per order", inr($c.per_order_inr),
      `${inr($c.per_connected_call_inr)} per connected call · a telecaller: <b>${inr($c.human_per_order_inr)} per order</b>, ${inr($c.human_per_call_inr)} per call`),
  ].join("");

  $("dispatch").innerHTML = table(d.dispatch, [
    { h: "Distributor", k: "distributor_id" }, { h: "Orders", k: "orders", n: 1 },
    { h: "Value", n: 1, f: (r) => inr(r.value_inr) },
    { h: "Pick list", f: (r) => r.skus.slice(0, 6).map((s) => `${esc(s.product)} × ${s.units}`).join(" · ") + (r.skus.length > 6 ? ` · +${r.skus.length - 6} more` : "") },
    { h: "Held", n: 1, f: (r) => (r.held_for_review ? `<span class="tag">${r.held_for_review} to verify</span>` : "–") },
  ]);
  const i = d.intelligence;
  $("lost").innerHTML = table(i.lost_demand_on_calls, [
    { h: "Distributor", k: "distributor_id" }, { h: "Product", k: "product" },
    { h: "Asks", k: "asks", n: 1 }, { h: "Shops", k: "shops", n: 1 },
    { h: "Short", n: 1, f: (r) => (r.units_short ? `${r.units_short} pcs · ${inr(r.value_short_inr)}` : "–") },
  ]);
  $("gapsWhy").textContent = `From the data: shops due a call today that usually buy a product their distributor has none of `
    + `(about ${inr(i.restock_alerts_total_monthly_inr)} of monthly sales at risk).`;
  $("gaps").innerHTML = table(i.restock_alerts, [
    { h: "Distributor", k: "distributor_id" }, { h: "Out of stock", k: "product" }, { h: "Shops", k: "shops", n: 1 },
    { h: "Monthly", n: 1, f: (r) => `${num(r.monthly_units)} pcs · ${inr(r.monthly_value_inr)}` },
    { h: "Agent offers instead", f: (r) => esc(r.substitute || "–") },
  ]);
  $("comp").innerHTML = table(i.competitor_notes, [{ h: "Brand", k: "brand" }, { h: "Retailer", k: "retailer" }, { h: "Heard", k: "details" }]);
  $("compl").innerHTML = table(i.complaints_by_type, [{ h: "Complaint", k: "category" }, { h: "Count", k: "count", n: 1 }])
    + `<div style="height:10px"></div>` + table(i.escalations_by_reason, [{ h: "Escalated because", k: "reason" }, { h: "Count", k: "count", n: 1 }]);
  $("xsell").innerHTML = table(i.cross_sell_answers, [
    { h: "Product", k: "product" }, { h: "Accepted", k: "accepted", n: 1 }, { h: "Declined", k: "declined", n: 1 },
    { h: "Rate", n: 1, f: (r) => pct(r.acceptance) },
  ]);
  $("note").textContent = `${d.run.label} · ${d.calls} calls · cost basis: ${$c.basis || "–"}. Prices behind the cost are list-price assumptions (docs/cost_measured.md).`;
}

async function load(run) {
  const r = await fetch(`/api/dashboard?run=${encodeURIComponent(run)}`);
  if (!r.ok) { $("kpis").innerHTML = `<div class="empty">Could not load ${esc(run)}.</div>`; return; }
  render(await r.json());
}

(async function init() {
  const runs = await (await fetch("/api/runs")).json();
  const wanted = new URLSearchParams(location.search).get("run");
  $("run").innerHTML = runs.map((r) => `<option value="${esc(r.id)}">${esc(r.label)}</option>`).join("");
  const first = wanted || (runs.find((r) => r.id.startsWith("campaign:")) || runs.find((r) => r.id === "scenarios") || runs[0]).id;
  $("run").value = first;
  $("run").addEventListener("change", () => { history.replaceState(null, "", `?run=${encodeURIComponent($("run").value)}`); load($("run").value); });
  load(first);
})();
