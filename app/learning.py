"""Learning from earlier calls: what tomorrow's calls should do differently.

1. Offer answers. Every cross-sell and upsell offer and the retailer's answer is logged to tasks/offers.csv. For
   each product (and, with enough data, each retailer segment) the acceptance rate is smoothed towards a prior, so
   a few answers move the score a little and many answers move it more. The result is one score term in
   recommender.pick_cross_sell and recommender.pick_upsell: offers that similar shops keep accepting rise, offers
   they keep refusing sink. With no answered offers yet, every adjustment is 0 and nothing changes.
2. Open complaints. A complaint logged on an earlier call (tasks/complaints.csv) is followed up at the start of
   the shop's next call, before anything is sold.
"""
from __future__ import annotations

import csv
import threading
from datetime import datetime, timedelta
from pathlib import Path

from app import config

PRIOR = 0.35          # assumed acceptance before any evidence
PRIOR_WEIGHT = 4      # the prior counts like this many offers
WEIGHT = {"cross_sell": 8.0,   # score points per unit of (rate - prior): up to +5 / -2.8 with strong evidence
          "upsell": 3.0}       # the upsell score runs 0-4.5 (offered from 2), so up to about +2 / -1
MIN_SEGMENT_OFFERS = 5

_cache: dict[str, tuple[tuple, object]] = {}
_lock = threading.Lock()


def _cached(path: Path, build):
    """build(rows) over a task CSV, rebuilt only when the file changes."""
    stamp = (path.stat().st_mtime_ns, path.stat().st_size) if path.exists() else (0, 0)
    with _lock:
        hit = _cache.get(str(path) + build.__name__)
        if hit and hit[0] == stamp:
            return hit[1]
    rows = []
    if path.exists():
        with path.open(newline="", encoding="utf-8") as f:
            rows = list(csv.DictReader(f))
    value = build(rows)
    with _lock:
        _cache[str(path) + build.__name__] = (stamp, value)
    return value


def _offer_stats(rows: list[dict]) -> dict:
    """{(offer_type, sku, segment or None): (accepted, answered)}; only accepted/declined answers count."""
    from app.data_store import get_store
    store = get_store()
    stats: dict = {}
    for row in rows:
        kind = row.get("offer_type")
        if kind not in WEIGHT or row.get("response") not in ("accepted", "declined"):
            continue
        rid = (row.get("retailer_id") or "").split("#")[0]
        segment = store.retailers.get(rid, {}).get("segment")
        for key in ((kind, row["sku_id"], None), (kind, row["sku_id"], segment)):
            acc, n = stats.get(key, (0, 0))
            stats[key] = (acc + (row["response"] == "accepted"), n + 1)
    return stats


def offer_adjustment(offer_type: str, sku_id: str, segment: str | None) -> tuple[float, str]:
    """(score bonus, reason) for making this offer to a shop in this segment. (0.0, "") without evidence."""
    stats = _cached(config.TASKS_DIR / "offers.csv", _offer_stats)
    seg = stats.get((offer_type, sku_id, segment))
    acc, n, scope = (*seg, f"{segment} shops") if seg and seg[1] >= MIN_SEGMENT_OFFERS else \
        (*stats.get((offer_type, sku_id, None), (0, 0)), "shops")
    if n == 0:
        return 0.0, ""
    rate = (acc + PRIOR * PRIOR_WEIGHT) / (n + PRIOR_WEIGHT)
    return round(WEIGHT[offer_type] * (rate - PRIOR), 2), f"learned: {acc} of {n} {scope} accepted it"


def cross_sell_adjustment(sku_id: str, segment: str | None) -> tuple[float, str]:
    return offer_adjustment("cross_sell", sku_id, segment)


def upsell_adjustment(to_sku: str, segment: str | None) -> tuple[float, str]:
    """Upsell offers are logged under the bigger pack's SKU."""
    return offer_adjustment("upsell", to_sku, segment)


def _complaints_by_retailer(rows: list[dict]) -> dict:
    out: dict = {}
    for row in rows:
        out.setdefault((row.get("retailer_id") or "").split("#")[0], []).append(row)
    return out


def open_complaints(retailer_id: str) -> list[dict]:
    """Complaints this shop raised on earlier calls in the last OPEN_COMPLAINT_DAYS days, newest first."""
    rows = _cached(config.TASKS_DIR / "complaints.csv", _complaints_by_retailer).get(retailer_id, [])
    since = datetime.now().astimezone() - timedelta(days=config.OPEN_COMPLAINT_DAYS)
    recent = []
    for row in rows:
        try:
            if datetime.fromisoformat(row["created_at"]) >= since:
                recent.append({k: row.get(k, "") for k in ("task_id", "created_at", "category", "details",
                                                            "escalation_id")})
        except (KeyError, ValueError):
            continue
    return sorted(recent, key=lambda r: r["created_at"], reverse=True)
