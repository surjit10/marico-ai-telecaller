"""Recommendation engine: what to recommend, how much, and which single cross-sell / upsell.

Output is a call brief per retailer. Every item carries a reason, and only SKUs the mapped distributor
can supply are suggested.
Formulas are documented in docs/business_logic.md.
"""
from __future__ import annotations

import math
from statistics import median

from app import config
from app.learning import cross_sell_adjustment, open_complaints, upsell_adjustment
from app.data_store import DataStore, Product

# SKU groups behind the workbook's Cross_Sell_Opportunity labels
LABEL_SKUS = {
    "Parachute 200 ml to 500 ml trade-up": {"from": ["P002"], "to": ["P001"]},
    "Saffola Gold replenishment": {"group": ["P006", "P007"]},
    "Saffola Oats cross-sell": {"group": ["P009", "P010", "P011"]},
    "Livon / Set Wet personal care cross-sell": {"group": ["P012", "P013", "P014", "P015"]},
}
# small pack -> bigger pack of the same product (pack trade-up)
TRADE_UP_PAIRS = {"P002": "P001", "P017": "P018", "P013": "P012", "P009": "P010", "P006": "P007"}
# category adjacency for cross-sell (what else a buyer of X tends to need)
ADJACENT_CATEGORIES = {
    "Coconut oil": ["Personal care"],
    "Edible oil": ["Foods"],
    "Foods": ["Edible oil"],
    "Personal care": ["Coconut oil"],
}
# Marico sister products usable as substitutes when an SKU is out of stock
SISTER_SUBSTITUTES = {
    "P002": ["P017", "P001"], "P001": ["P018", "P003"], "P003": ["P001"], "P017": ["P002", "P018"],
    "P018": ["P001", "P017"], "P006": ["P008", "P007"], "P007": ["P006"], "P008": ["P006"],
    "P009": ["P010", "P011"], "P010": ["P009"], "P011": ["P009"], "P012": ["P013"], "P013": ["P012"],
    "P004": ["P005", "P002"], "P005": ["P004", "P002"],
}


def _safety_days(segment: str) -> int:
    return config.SAFETY_DAYS.get(segment, config.SAFETY_DAYS["default"])


def sku_metrics(row: dict) -> dict:
    """Depletion metrics for one retailer-SKU row. Used for ranking; the retailer is asked for actual stock."""
    daily = row["avg_monthly_qty"] / 30 if row["avg_monthly_qty"] else 0.0
    est_on_hand = max(0.0, row["last_qty"] - daily * row["days_since"]) if daily else float(row["last_qty"])
    expected_cover = (row["last_qty"] / daily) if daily else float("inf")
    return {
        "daily_rate": round(daily, 3),
        "est_on_hand": round(est_on_hand, 1),
        "days_cover_left": round(est_on_hand / daily, 1) if daily else None,
        "need_ratio": round(row["days_since"] / expected_cover, 2) if daily else 0.0,
        "trend": "up" if row["last_qty"] > row["prev_qty"] else ("down" if row["last_qty"] < row["prev_qty"] else "flat"),
    }


def suggested_quantity(row: dict, retailer: dict, on_hand: float | None = None) -> int:
    """ceil(daily_rate x (cycle + safety days) - on_hand), trend-adjusted, minimum 1. The caller clamps to stock."""
    daily = row["avg_monthly_qty"] / 30                       # unrounded: rounding here shifted ceil by one
    cycle = retailer["purchase_frequency_days"] + _safety_days(retailer["segment"])
    stock_now = max(0.0, row["last_qty"] - daily * row["days_since"]) if on_hand is None else on_hand
    qty = daily * cycle - stock_now
    if row["last_qty"] > row["prev_qty"] and row["last_qty"] > row["avg_monthly_qty"]:
        qty *= 1.10
    # minimum 1: a well-stocked SKU still gets the smallest suggestion, and the agent asks about stock first
    return max(1, math.ceil(round(qty, 6)))


def substitutes(store: DataStore, distributor_id: str, sku_id: str, limit: int = 2) -> list[dict]:
    """In-stock alternatives for an unavailable SKU: same product family first, then sister brand."""
    out = []
    for alt in SISTER_SUBSTITUTES.get(sku_id, []):
        avail = store.available(distributor_id, alt)
        if avail > 0:
            p = store.product(alt)
            out.append({"sku_id": alt, "product": p.label, "price_inr": p.price, "available": avail})
        if len(out) >= limit:
            break
    return out


def validate_cross_sell_label(store: DataStore, retailer: dict, bought: set[str]) -> dict:
    """Reclassify the workbook's cross-sell label against purchase history (the two often disagree)."""
    label = retailer["cross_sell_label"]
    spec = LABEL_SKUS.get(label)
    if not spec:
        return {"label": label, "validated_as": "none", "target_skus": []}
    if "to" in spec:
        if set(spec["to"]) & bought:
            return {"label": label, "validated_as": "replenish (already buys 500 ml)", "target_skus": []}
        if set(spec["from"]) & bought:
            return {"label": label, "validated_as": "trade_up", "target_skus": spec["to"]}
        return {"label": label, "validated_as": "new_to_store", "target_skus": spec["to"]}
    group = spec["group"]
    unbought = [s for s in group if s not in bought]
    if len(unbought) < len(group):
        return {"label": label, "validated_as": "already_buys_range; extend with unbought pack" if unbought
                else "replenish (buys whole range)", "target_skus": unbought}
    return {"label": label, "validated_as": "new_to_store", "target_skus": group}


def _peer_penetration(store: DataStore, retailer: dict) -> dict[str, float]:
    peers = [r for r in store.retailers.values()
             if r["segment"] == retailer["segment"] and r["retailer_id"] != retailer["retailer_id"]]
    counts: dict[str, int] = {}
    for r in peers:
        for row in store.retailer_history(r["retailer_id"]):
            counts[row["sku_id"]] = counts.get(row["sku_id"], 0) + 1
    n = max(1, len(peers))
    return {sku: c / n for sku, c in counts.items()}


def _peer_median_qty(store: DataStore, sku_id: str) -> float:
    vals = [row["avg_monthly_qty"] for rows in store.history.values() for row in rows if row["sku_id"] == sku_id]
    return median(vals) if vals else 4


def pick_cross_sell(store: DataStore, retailer: dict, bought: set[str], label_check: dict) -> dict | None:
    dist = retailer["distributor_id"]
    bought_brands = {store.product(s).brand for s in bought}
    bought_cats = {store.product(s).category for s in bought}
    adjacent = {c for cat in bought_cats for c in ADJACENT_CATEGORIES.get(cat, [])}
    pen = _peer_penetration(store, retailer)
    bought_names = {store.product(s).name for s in bought}
    best = None
    for p in store.products.values():
        if p.sku_id in bought or store.available(dist, p.sku_id) <= 0:
            continue
        if p.name in bought_names:        # another pack of a product they already sell = upsell, not cross-sell
            continue
        score, why = 0.0, []
        if p.sku_id in label_check["target_skus"]:
            score += 3; why.append(f"matches validated opportunity '{label_check['label']}'")
        if p.brand in retailer["preferred_brands"]:
            score += 2; why.append(f"{p.brand} is a stated preferred brand")
        if p.brand in bought_brands:
            score += 1.5; why.append(f"already sells other {p.brand} products")
        if p.category in adjacent:
            score += 1; why.append(f"{p.category} is adjacent to what they stock")
        score += pen.get(p.sku_id, 0)
        bonus, learned = cross_sell_adjustment(p.sku_id, retailer.get("segment"))   # 0 until offers are answered
        if bonus:
            score += bonus; why.append(learned)
        if score > (best[0] if best else 0):
            best = (score, p, why)
    if not best:
        return None
    score, p, why = best
    trial = max(3, math.ceil(0.35 * _peer_median_qty(store, p.sku_id)))
    if p.price <= 30:                     # low-priced sachets: trial quantity of at least 12
        trial = max(trial, 12)
    trial = min(trial, store.available(dist, p.sku_id))
    return {"sku_id": p.sku_id, "product": p.label, "price_inr": p.price, "trial_qty": trial,
            "trial_value_inr": trial * p.price, "available": store.available(dist, p.sku_id),
            "reason": "; ".join(why) or "relevant white-space SKU", "score": round(score, 2)}


def pick_upsell(store: DataStore, retailer: dict, history: list[dict]) -> dict | None:
    """Pack trade-up where justified by velocity, unit economics or distributor stock."""
    dist = retailer["distributor_id"]
    bought = {r["sku_id"]: r for r in history}
    best = None
    for small, big in TRADE_UP_PAIRS.items():
        if small not in bought or store.available(dist, big) <= 0:
            continue
        ps, pb = store.product(small), store.product(big)
        small_avail = store.available(dist, small)
        velocity = bought[small]["avg_monthly_qty"]
        saving = 1 - (pb.price / pb.size_base) / (ps.price / ps.size_base)
        score, why = 0.0, []
        if small_avail <= 15:
            score += 2; why.append(f"{ps.label} is short at distributor ({small_avail} left)")
        if velocity >= 8:
            score += 1; why.append(f"sells {velocity}/month of {ps.label}")
        if saving >= 0.05:
            score += 1; why.append(f"{saving:.0%} cheaper per ml/g in {pb.pack_size}")
        if big not in bought:
            score += 0.5
        bonus, learned = upsell_adjustment(big, retailer.get("segment"))   # 0 until upsell offers are answered
        if bonus:
            score += bonus; why.append(learned)
        if score >= 2 and score > (best[0] if best else 0):
            best = (score, ps, pb, why, saving)
    if not best:
        return None
    score, ps, pb, why, saving = best
    return {"from_sku": ps.sku_id, "from": ps.label, "to_sku": pb.sku_id, "to": pb.label,
            "to_price_inr": pb.price, "available": store.available(dist, pb.sku_id),
            "saving_per_ml_pct": round(saving * 100), "margin_per_unit_inr": {ps.sku_id: ps.mrp - ps.price,
                                                                               pb.sku_id: pb.mrp - pb.price},
            "reason": "; ".join(why)}


def build_call_brief(store: DataStore, retailer_id: str) -> dict:
    r = store.retailer(retailer_id)
    dist = r["distributor_id"]
    history = store.retailer_history(retailer_id)
    bought = {row["sku_id"] for row in history}

    lines = []
    for row in history:
        p: Product = store.product(row["sku_id"])
        m = sku_metrics(row)
        avail = store.available(dist, row["sku_id"])
        lines.append({
            "sku_id": p.sku_id, "product": p.label, "price_inr": p.price,
            "last_qty": row["last_qty"], "prev_qty": row["prev_qty"], "avg_monthly_qty": row["avg_monthly_qty"],
            "days_since_last_order": row["days_since"], "trend": m["trend"], "need_ratio": m["need_ratio"],
            "suggested_qty": min(suggested_quantity(row, r), avail) if avail else 0,
            "distributor_stock": avail, "stock_status": store.stock_label(dist, p.sku_id),
        })
    lines.sort(key=lambda x: (x["need_ratio"], x["avg_monthly_qty"] * x["price_inr"]), reverse=True)
    in_stock = [x for x in lines if x["distributor_stock"] > 0]
    for x in in_stock:
        notes = []
        if x["last_qty"] < x["avg_monthly_qty"] * 0.75:
            notes.append(f"last order {x['last_qty']} was below usual {x['avg_monthly_qty']}")
        if x["distributor_stock"] < x["suggested_qty"] * 2:
            notes.append(f"distributor has only {x['distributor_stock']}")
        x["talking_point"] = "; ".join(notes)
    replenish = in_stock[:config.REPLENISH_TOP_N]
    unavailable = [{**{k: x[k] for k in ("sku_id", "product", "last_qty", "avg_monthly_qty")},
                    "alternatives": substitutes(store, dist, x["sku_id"])}
                   for x in lines if x["distributor_stock"] == 0]

    label_check = validate_cross_sell_label(store, r, bought)
    cross_sell = pick_cross_sell(store, r, bought, label_check)
    upsell = pick_upsell(store, r, history)

    days_since_any = min((row["days_since"] for row in history), default=None)
    tov = r["typical_order_value_inr"]
    complaints = open_complaints(retailer_id)
    if complaints:                 # an unhappy shop hears about its complaint first, and no new offers this call
        cross_sell = upsell = None
    focus = call_focus(r, days_since_any, complaints)
    return {
        "retailer": {k: r[k] for k in ("retailer_id", "name", "city", "language", "outlet_type", "segment",
                                       "distributor_id", "calling_window", "purchase_frequency_days",
                                       "typical_order_value_inr", "preferred_brands")},
        "as_of": config.SIM_DATE.isoformat(),
        "days_since_last_order_any_sku": days_since_any,
        "replenish": replenish,
        "other_history": [{k: x[k] for k in ("sku_id", "product", "last_qty", "avg_monthly_qty", "distributor_stock")}
                          for x in in_stock[config.REPLENISH_TOP_N:]],
        "unavailable_history_skus": unavailable,
        "cross_sell": cross_sell,
        "upsell": upsell,
        "cross_sell_label_check": label_check,
        "open_complaints": complaints,
        "call_focus": focus,
        "guardrails": {"typical_order_value_inr": tov,
                       "soft_cap_inr": round(tov * config.SOFT_CAP_MULTIPLIER),
                       "hard_cap_inr": round(tov * config.HARD_CAP_MULTIPLIER),
                       "max_cross_sell_offers": config.MAX_CROSS_SELL_OFFERS,
                       "max_upsell_offers": config.MAX_UPSELL_OFFERS},
    }


def compact_brief_for_llm(brief: dict) -> dict:
    """Reduced brief for the LLM prompt: only the fields the conversation needs."""
    keep_line = ("sku_id", "product", "last_qty", "avg_monthly_qty", "days_since_last_order",
                 "suggested_qty", "distributor_stock", "talking_point")
    return {
        "retailer": {k: brief["retailer"][k] for k in ("name", "city", "language", "typical_order_value_inr")},
        "days_since_last_order": brief["days_since_last_order_any_sku"],
        "replenish": [{k: x.get(k) for k in keep_line if x.get(k) not in (None, "")} for x in brief["replenish"]],
        "other_skus_they_buy": [f"{x['sku_id']} {x['product']}" for x in brief["other_history"]],
        "out_of_stock_skus_they_buy": [{"sku_id": x["sku_id"], "product": x["product"],
                                        "alternatives": [f"{a['sku_id']} {a['product']} ({a['available']} left)"
                                                         for a in x["alternatives"]]}
                                       for x in brief["unavailable_history_skus"]],
        "cross_sell": ({k: brief["cross_sell"][k] for k in ("sku_id", "product", "trial_qty", "price_inr", "reason")}
                       if brief["cross_sell"] else None),
        "upsell": ({k: brief["upsell"][k] for k in ("from", "to", "to_sku", "saving_per_ml_pct", "reason")}
                   if brief["upsell"] else None),
        "soft_cap_inr": brief["guardrails"]["soft_cap_inr"],
        "call_focus": brief.get("call_focus"),
    }


def call_focus(retailer: dict, days_since_any: int | None, complaints: list[dict]) -> dict | None:
    """What the call must open with, right after identity, before any selling.

    open_complaint: a complaint from an earlier call is acknowledged and its status asked, so the shop does not
    hear a sales pitch while it is still waiting. win_back: a shop that has not ordered for LAPSED_CYCLES ordering
    cycles is asked warmly whether all is well before restocking is discussed."""
    if complaints:
        c = complaints[0]
        what = (c.get("details") or c.get("category") or "the last order")[:120]
        return {"type": "open_complaint", "complaint_id": c["task_id"], "category": c.get("category"),
                "say_first": (f"Before selling, acknowledge their complaint {c['task_id']} ({what}): say it was "
                              "passed to the team and ask if it has been resolved. If not resolved, log_complaint "
                              "again only if new details are given, reassure, and make no new offers this call.")}
    cycle = retailer["purchase_frequency_days"]
    if days_since_any is not None and days_since_any > config.LAPSED_CYCLES * cycle:
        return {"type": "win_back", "days_since_last_order": days_since_any, "usual_cycle_days": cycle,
                "say_first": (f"They have not ordered for {days_since_any} days (usually every {cycle}). Warmly "
                              "say you missed their order and ask if everything is fine; if they mention a "
                              "problem (price, service, a competitor), note it with log_market_insight or "
                              "log_complaint, then gently offer a small restock. No pressure.")}
    return None
