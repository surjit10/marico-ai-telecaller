"""Call planner: which retailers to call today and in what order, with reason codes.

Hard filters (DNC, frequency cap, stock) decide eligibility; a weighted 0-100 priority score
orders the list inside each preferred calling window. Weights live in config.PRIORITY_WEIGHTS.
"""
from __future__ import annotations

from app import config
from app.data_store import DataStore
from app.recommender import build_call_brief, sku_metrics


def _percentile_ranks(values: dict[str, float]) -> dict[str, float]:
    ordered = sorted(values, key=values.get)
    n = max(1, len(ordered) - 1)
    return {k: i / n for i, k in enumerate(ordered)}


def score_retailer(store: DataStore, retailer_id: str, value_rank: float) -> dict:
    r = store.retailer(retailer_id)
    history = store.retailer_history(retailer_id)
    if not history:                                   # nothing to base a call on: skip it, do not crash
        return {"retailer_id": retailer_id, "name": r["name"], "city": r["city"], "language": r["language"],
                "distributor_id": r["distributor_id"], "calling_window": r["calling_window"],
                "segment": r["segment"], "priority": 0.0, "call_today": False, "status": "EXCLUDED:NO_HISTORY",
                "cycle_ratio": 0.0, "reasons": "EXCLUDED:NO_HISTORY"}
    brief = build_call_brief(store, retailer_id)
    reasons: list[str] = []

    days_since_any = min(row["days_since"] for row in history)
    cycle_ratio = days_since_any / r["purchase_frequency_days"]
    top_value = sorted(history, key=lambda x: x["avg_monthly_qty"] * store.product(x["sku_id"]).price,
                       reverse=True)[:5]
    stockout_skus = [row["sku_id"] for row in top_value
                     if (sku_metrics(row)["days_cover_left"] or 0) <= config.STOCKOUT_COVER_DAYS]

    due = min(cycle_ratio, 1.5) / 1.5 + (0.2 if stockout_skus else 0)
    due = min(due, 1.0)
    if cycle_ratio >= 1:
        reasons.append(f"DUE_CYCLE({days_since_any}d/{r['purchase_frequency_days']}d)")
    elif cycle_ratio >= config.CALL_TODAY_CYCLE_RATIO:
        reasons.append(f"NEARLY_DUE({days_since_any}d/{r['purchase_frequency_days']}d)")
    if stockout_skus:
        reasons.append("STOCKOUT_RISK:" + ",".join(stockout_skus[:3]))

    label_ok = brief["cross_sell_label_check"]["validated_as"] not in ("none",)
    opportunity = 0.5 * bool(brief["cross_sell"]) + 0.25 * bool(brief["upsell"]) + 0.25 * label_ok
    if brief["cross_sell"]:
        reasons.append(f"XSELL:{brief['cross_sell']['sku_id']}")
    if brief["upsell"]:
        reasons.append(f"UPSELL:{brief['upsell']['from_sku']}->{brief['upsell']['to_sku']}")

    focus = brief.get("call_focus") or {}
    if focus.get("type") == "open_complaint":
        reasons.append(f"OPEN_COMPLAINT:{focus['complaint_id']}")
    elif focus.get("type") == "win_back":
        reasons.append(f"WIN_BACK({days_since_any}d/{r['purchase_frequency_days']}d)")

    declining = sum(1 for row in history if row["last_qty"] < row["prev_qty"]) / len(history)
    if declining >= 0.6:
        reasons.append(f"TREND_DOWN({declining:.0%} of SKUs)")

    candidates = brief["replenish"] + brief["unavailable_history_skus"]
    stock_fit = len(brief["replenish"]) / max(1, min(len(candidates), config.REPLENISH_TOP_N))
    for x in brief["unavailable_history_skus"][:2]:
        reasons.append(f"DIST_OOS:{x['sku_id']}")

    w = config.PRIORITY_WEIGHTS
    priority = 100 * (w["due"] * due + w["value"] * value_rank + w["opportunity"] * opportunity
                      + w["lapse"] * declining + w["stock_fit"] * min(stock_fit, 1.0))

    # ---- hard filters
    exclusion = None
    if store.is_dnc(retailer_id):
        exclusion = "EXCLUDED:DNC"
    elif days_since_any < max(3, 0.5 * r["purchase_frequency_days"]):
        exclusion = "EXCLUDED:RECENT_ORDER"
    elif not brief["replenish"]:
        exclusion = "EXCLUDED:NO_STOCK_AT_DISTRIBUTOR"

    # the depletion estimate is noisy, so on its own it triggers a call only after 60% of the cycle
    call_today = exclusion is None and (cycle_ratio >= config.CALL_TODAY_CYCLE_RATIO
                                        or (len(stockout_skus) >= config.CALL_TODAY_STOCKOUT_SKUS
                                            and cycle_ratio >= config.STOCKOUT_TRIGGER_MIN_CYCLE))
    if exclusion is None and not call_today:
        exclusion = "NOT_DUE_YET"

    return {
        "retailer_id": retailer_id, "name": r["name"], "city": r["city"], "language": r["language"],
        "distributor_id": r["distributor_id"], "calling_window": r["calling_window"],
        "segment": r["segment"], "priority": round(priority, 1), "call_today": call_today,
        "status": "CALL" if call_today else exclusion, "cycle_ratio": round(cycle_ratio, 2),
        "reasons": " | ".join(([exclusion] if exclusion and exclusion.startswith("EXCLUDED") else []) + reasons),
    }


def build_call_plan(store: DataStore) -> list[dict]:
    tov = {rid: r["typical_order_value_inr"] for rid, r in store.retailers.items()}
    ranks = _percentile_ranks(tov)
    rows = [score_retailer(store, rid, ranks[rid]) for rid in store.retailers]
    window_order = {"10:00-12:00": 0, "12:00-14:00": 1, "15:00-17:00": 2, "17:00-19:00": 3}
    rows.sort(key=lambda x: (not x["call_today"], window_order.get(x["calling_window"], 9), -x["priority"]))
    slot = 0
    for row in rows:
        if row["call_today"]:
            slot += 1
            row["call_sequence"] = slot
        else:
            row["call_sequence"] = None
    return rows
