"""Sales-manager view of the calls: the brief's six KPIs, the distributor dispatch list, and field intelligence.

Read-only: it reads what the agent already writes (orders/*.json, tasks/*.csv, call_logs/*.jsonl, and for a
campaign run attempts.csv and summary.json) and never changes it.

KPIs (brief, Deliverable D): retailer engagement, calling productivity, order conversion, average order value,
assortment penetration, cost per order.
Field intelligence ("an intelligent sales channel, not merely an automated calling mechanism"):
  - lost demand heard on calls: the retailer asked for a product the distributor could not supply;
  - stock gaps predicted from the data: shops in today's plan that usually buy a product their distributor has
    none of (a restock alert for the distributor, before the calls);
  - competitor activity, complaints by type, why retailers said no, and cross-sell answers by product.
"""
from __future__ import annotations

import csv
import glob
import json
from collections import Counter, defaultdict
from functools import lru_cache
from pathlib import Path

from app import config, costs
from app.data_store import DataStore

NOT_CONNECTED = {"wrong_person", "no_response", "blocked_dnc", "no_answer", "no_answer_handed_to_field_rep"}
LOST_DEMAND_ERRORS = {"out_of_stock", "exceeds_stock", "stock_changed"}
HUMAN_CALLS_PER_DAY = 60          # connected calls a telecaller makes a day (docs/business_impact.md)


# ---------------------------------------------------------------------------- runs
def runs() -> list[dict]:
    """Result folders the dashboard can show, newest first."""
    out = [{"id": "live", "label": "Console calls (outputs/)", "paths": [None]}]     # None: the app's own folders
    scen = sorted(Path(p) for p in glob.glob(str(config.OUTPUT_DIR / "scenario_runs" / "*")) if Path(p).is_dir())
    if scen:
        out.append({"id": "scenarios", "label": f"All live scenario runs ({len(scen)} runs, real models)",
                    "paths": scen})
    for p in sorted(glob.glob(str(config.OUTPUT_DIR / "campaign_runs" / "*")), reverse=True):
        if Path(p).is_dir():
            out.append({"id": f"campaign:{Path(p).name}", "label": f"Campaign run {Path(p).name} (stand-in model)",
                        "paths": [Path(p)]})
    return out


def _csv(path: Path) -> list[dict]:
    if not path.exists():
        return []
    with path.open(newline="", encoding="utf-8") as f:
        return list(csv.DictReader(f))


def _call(path: Path) -> dict:
    c = {"call_id": path.stem, "retailer_id": None, "outcome": None, "turns": 0, "tools": [], "switched": False}
    for line in open(path, encoding="utf-8"):
        try:
            e = json.loads(line)
        except ValueError:
            continue
        ev = e.get("event")
        if ev == "call_start":
            c["retailer_id"] = e.get("retailer_id")
        elif ev in ("call_end", "hangup", "call_blocked"):
            c["outcome"] = e.get("outcome") or ("blocked_dnc" if ev == "call_blocked" else c["outcome"])
        elif ev == "retailer":
            c["turns"] += 1
        elif ev == "tool":
            c["tools"].append((e.get("tool"), e.get("args") or {}, e.get("result") or {}))
        elif ev == "language_switch":
            c["switched"] = True
    return c


def load(paths: list[Path]) -> dict:
    data = {"orders": [], "tasks": defaultdict(list), "calls": [], "attempts": [], "summary": None, "logs": []}
    from app.records import TASK_FILES
    for root in paths:
        if root is None:
            root, orders_dir, tasks_dir, logs_dir = None, config.ORDERS_DIR, config.TASKS_DIR, config.CALL_LOGS_DIR
        else:
            root = Path(root)
            orders_dir, tasks_dir, logs_dir = root / "orders", root / "tasks", root / "call_logs"
        for f in sorted(orders_dir.glob("ORD-*.json")) if orders_dir.exists() else []:
            data["orders"].append(json.loads(f.read_text(encoding="utf-8")))
        for kind, (filename, _) in TASK_FILES.items():
            data["tasks"][kind] += _csv(tasks_dir / filename)
        logs = sorted(logs_dir.glob("*.jsonl")) if logs_dir.exists() else []
        data["logs"] += logs
        data["calls"] += [_call(p) for p in logs]
        if root is None:
            continue
        data["attempts"] += _csv(root / "attempts.csv")
        if (root / "summary.json").exists():
            data["summary"] = json.loads((root / "summary.json").read_text(encoding="utf-8"))
    return data


# ---------------------------------------------------------------------------- KPIs
def _ratio(a: float, b: float) -> float | None:
    return round(a / b, 3) if b else None


def kpis(data: dict, store: DataStore) -> dict:
    calls = [c for c in data["calls"] if c["retailer_id"]]
    connected = [c for c in calls if c["turns"] and c["outcome"] not in NOT_CONNECTED]
    orders = data["orders"]
    attempts = data["attempts"]
    dials = len(attempts) if attempts else len(calls)
    answered = (sum(1 for a in attempts if a["outcome"] not in NOT_CONNECTED) if attempts else len(connected))

    typical = []
    for o in orders:
        t = store.retailers.get(o["retailer_id"], {}).get("typical_order_value_inr")
        if t:
            typical.append(o["total_value_inr"] / t)
    values = [o["total_value_inr"] for o in orders]
    extra_lines = [ln for o in orders for ln in o["lines"] if ln.get("source") in ("cross_sell", "upsell", "substitute")]
    orders_with_new = sum(1 for o in orders if any(ln.get("source") in ("cross_sell", "upsell") for ln in o["lines"]))
    offer_answers = [r for r in data["tasks"]["offer"] if r.get("response") in ("accepted", "declined")]
    offers = [r for r in offer_answers if (r.get("offer_type") or "cross_sell") == "cross_sell"]
    accepted = sum(1 for r in offers if r["response"] == "accepted")
    upsells = [r for r in offer_answers if r.get("offer_type") == "upsell"]
    callbacks_asked = len(data["tasks"]["callback"])
    callbacks_made = sum(1 for a in attempts if a.get("kind") == "callback")
    callbacks_answered = sum(1 for a in attempts if a.get("kind") == "callback" and a["outcome"] not in NOT_CONNECTED)

    m = costs.measured(data["logs"]) or _repo_cost()
    per_call = m["tiers"][costs.DEFAULT_TIER]["per_call"] if m else None
    per_order = per_call * len(connected) / len(orders) if per_call and orders else None
    summ = data["summary"] or {}
    return {
        "engagement": {
            "dials": dials, "connected": answered, "connect_rate": _ratio(answered, dials) if attempts else None,
            "callbacks_requested": callbacks_asked, "callbacks_made": callbacks_made,
            "callbacks_answered": callbacks_answered,
            "complaints_logged_and_escalated": len(data["tasks"]["complaint"]),
            "avg_retailer_turns": _ratio(sum(c["turns"] for c in connected), len(connected)),
            "language_switches_handled": sum(1 for c in calls if c["switched"]),
            "dnc_requests_honoured": len(data["tasks"]["dnc"]),
        },
        "productivity": {
            "peak_calls_at_once_per_process": summ.get("peak_concurrent"),
            "outlets_in_plan": summ.get("outlets"), "wall_seconds_for_the_day": summ.get("wall_s"),
            "human_connected_calls_per_day": HUMAN_CALLS_PER_DAY,
        },
        "conversion": {"orders": len(orders), "connected_calls": len(connected) or answered,
                       "order_conversion": _ratio(len(orders), len(connected) or answered)},
        "order_value": {"total_inr": sum(values), "average_inr": round(sum(values) / len(values)) if values else None,
                        "vs_shop_typical": round(sum(typical) / len(typical), 2) if typical else None,
                        "lines_per_order": _ratio(sum(len(o["lines"]) for o in orders), len(orders))},
        "assortment": {"cross_sell_offers_answered": len(offers), "cross_sell_accepted": accepted,
                       "cross_sell_acceptance": _ratio(accepted, len(offers)),
                       "upsell_offers_answered": len(upsells),
                       "upsell_accepted": sum(1 for r in upsells if r["response"] == "accepted"),
                       "orders_with_a_new_product": orders_with_new,
                       "share_of_orders_with_a_new_product": _ratio(orders_with_new, len(orders)),
                       "new_product_lines": len(extra_lines)},
        "cost": {"per_connected_call_inr": round(per_call, 2) if per_call else None,
                 "per_order_inr": round(per_order, 2) if per_order else None,
                 "human_per_call_inr": costs.HUMAN_PER_CALL, "human_per_order_inr": costs.HUMAN_PER_ORDER,
                 "basis": ("tokens measured on these calls" if costs.measured(data["logs"]) else
                           "tokens measured on the live scenario runs (these calls used the stand-in model)")
                 if m else None},
    }


@lru_cache(maxsize=1)
def _repo_cost() -> dict | None:
    return costs.measured(glob.glob(str(config.OUTPUT_DIR / "scenario_runs" / "*" / "call_logs" / "*.jsonl")))


def dispatch(data: dict, store: DataStore) -> list[dict]:
    """Today's orders grouped by distributor: what each one must pick and deliver."""
    by_dist: dict[str, dict] = {}
    for o in data["orders"]:
        d = by_dist.setdefault(o["distributor_id"], {"distributor_id": o["distributor_id"], "orders": 0,
                                                     "value_inr": 0, "skus": Counter(), "held_for_review": 0})
        d["orders"] += 1
        d["value_inr"] += o["total_value_inr"]
        d["held_for_review"] += o["confirmation"]["status"] != "CONFIRMED"
        for ln in o["lines"]:
            d["skus"][f"{ln['product']} {ln['pack_size']}"] += ln["qty_units"]
    out = []
    for d in sorted(by_dist.values(), key=lambda x: -x["value_inr"]):
        out.append({**d, "skus": [{"product": k, "units": v} for k, v in d["skus"].most_common()]})
    return out


# ---------------------------------------------------------------------------- field intelligence
def lost_demand(data: dict, store: DataStore) -> list[dict]:
    """Products retailers asked for on the call that their distributor could not supply."""
    rows: dict[tuple, dict] = {}
    for c in data["calls"]:
        r = store.retailers.get((c["retailer_id"] or "").split("#")[0])
        if not r:
            continue
        for tool, args, result in c["tools"]:
            if tool not in ("add_or_update_line", "check_inventory") or not isinstance(result, dict):
                continue
            err = result.get("error")
            sku = str(args.get("sku_id") or "").upper()
            p = store.product(sku) if sku else None
            if not p:
                continue
            asked = args.get("quantity") if isinstance(args.get("quantity"), (int, float)) else None
            if err in LOST_DEMAND_ERRORS:
                avail = result.get("available", result.get("available_now", 0))
                avail = avail.get(sku, 0) if isinstance(avail, dict) else (avail or 0)
                lost = max(0, int(asked) - int(avail)) if asked else None
            elif tool == "check_inventory" and result.get("available") == 0:
                lost = None
            else:
                continue
            key = (r["distributor_id"], sku)
            row = rows.setdefault(key, {"distributor_id": r["distributor_id"], "sku_id": sku,
                                        "product": p.label, "asks": 0, "shops": set(), "units_short": 0,
                                        "value_short_inr": 0})
            row["asks"] += 1
            row["shops"].add(r["retailer_id"])
            if lost:
                row["units_short"] += lost
                row["value_short_inr"] += lost * p.price
    out = [{**v, "shops": len(v["shops"])} for v in rows.values()]
    return sorted(out, key=lambda x: (-x["asks"], -x["value_short_inr"]))


@lru_cache(maxsize=1)
def stock_gaps() -> list[dict]:
    """Restock alerts from the data: shops due a call today that usually buy a product their distributor has none of."""
    from app.data_store import get_store
    from app.planner import build_call_plan
    from app.recommender import build_call_brief
    store = get_store()
    rows: dict[tuple, dict] = {}
    for p in build_call_plan(store):
        if p["status"] != "CALL":
            continue
        for u in build_call_brief(store, p["retailer_id"])["unavailable_history_skus"]:
            key = (p["distributor_id"], u["sku_id"])
            prod = store.product(u["sku_id"])
            row = rows.setdefault(key, {"distributor_id": p["distributor_id"], "sku_id": u["sku_id"],
                                        "product": u["product"], "shops": 0, "monthly_units": 0,
                                        "monthly_value_inr": 0,
                                        "substitute": (u.get("alternatives") or [{}])[0].get("product")})
            row["shops"] += 1
            row["monthly_units"] += u.get("avg_monthly_qty") or 0
            row["monthly_value_inr"] += (u.get("avg_monthly_qty") or 0) * (prod.price if prod else 0)
    return sorted(rows.values(), key=lambda x: -x["monthly_value_inr"])


def intelligence(data: dict, store: DataStore) -> dict:
    insights = data["tasks"]["insight"]
    competitor = Counter((r.get("brand") or "unknown", r.get("insight_type") or "") for r in insights)
    complaints = Counter(r.get("category") or "other" for r in data["tasks"]["complaint"])
    escalations = Counter(r.get("reason") or "other" for r in data["tasks"]["escalation"])
    declined_calls = sum(1 for c in data["calls"] if c["outcome"] == "declined")
    offers = defaultdict(lambda: {"accepted": 0, "declined": 0})
    for r in data["tasks"]["offer"]:
        if r.get("response") in ("accepted", "declined"):
            offers[(r.get("offer_type") or "cross_sell", r["sku_id"])][r["response"]] += 1
    gaps = stock_gaps()
    return {
        "lost_demand_on_calls": lost_demand(data, store),
        "restock_alerts": gaps[:15],
        "restock_alerts_total_monthly_inr": sum(g["monthly_value_inr"] for g in gaps),
        "competitor_activity": [{"brand": b, "type": t, "mentions": n} for (b, t), n in competitor.most_common()],
        "competitor_notes": [{"retailer": r.get("retailer_name"), "brand": r.get("brand"),
                              "details": r.get("details")} for r in insights[-10:]],
        "complaints_by_type": [{"category": k, "count": v} for k, v in complaints.most_common()],
        "escalations_by_reason": [{"reason": k, "count": v} for k, v in escalations.most_common()],
        "calls_declined": declined_calls,
        "cross_sell_answers": sorted(
            [{"offer_type": t, "sku_id": s, "product": store.product(s).label if store.product(s) else s, **v,
              "acceptance": _ratio(v["accepted"], v["accepted"] + v["declined"])} for (t, s), v in offers.items()],
            key=lambda x: -(x["accepted"] + x["declined"])),
    }


def report(run_id: str) -> dict:
    from app.data_store import get_store
    run = next((r for r in runs() if r["id"] == run_id), None)
    if not run:
        raise KeyError(run_id)
    store = get_store()
    data = load(run["paths"])
    return {"run": {"id": run["id"], "label": run["label"]}, "calls": len(data["calls"]),
            "kpis": kpis(data, store), "dispatch": dispatch(data, store), "intelligence": intelligence(data, store)}
