"""Learning from yesterday's calls: cross-sell acceptance rates feed tomorrow's cross-sell choice.

Every cross-sell offer and the retailer's answer is logged to tasks/offers.csv. For each product (and, when
there is enough data, each retailer segment) the acceptance rate is smoothed towards a prior, so a few answers
move the score a little and many answers move it more. The result is one score term in
recommender.pick_cross_sell: products that similar shops keep accepting rise, products they keep refusing sink.

With no answered offers yet, every adjustment is 0 and the recommender behaves exactly as before.
"""
from __future__ import annotations

import csv
import threading
from pathlib import Path

from app import config

PRIOR = 0.35          # assumed acceptance before any evidence
PRIOR_WEIGHT = 4      # the prior counts like this many offers
WEIGHT = 8.0          # score points per unit of (rate - prior): up to +5 / -2.8 with strong evidence
MIN_SEGMENT_OFFERS = 5

_cache: dict[str, tuple[tuple, dict]] = {}
_lock = threading.Lock()


def _stats(path: Path) -> dict:
    """{(sku, segment or None): [accepted, answered]} from offers.csv (only accepted/declined answers count)."""
    mtime = (path.stat().st_mtime_ns, path.stat().st_size) if path.exists() else (0, 0)   # changed file -> reload
    with _lock:
        hit = _cache.get(str(path))
        if hit and hit[0] == mtime:
            return hit[1]
    stats: dict = {}
    if path.exists():
        from app.data_store import get_store
        store = get_store()
        with path.open(newline="", encoding="utf-8") as f:
            for row in csv.DictReader(f):
                if row.get("offer_type") != "cross_sell" or row.get("response") not in ("accepted", "declined"):
                    continue
                rid = (row.get("retailer_id") or "").split("#")[0]
                segment = store.retailers.get(rid, {}).get("segment")
                for key in ((row["sku_id"], None), (row["sku_id"], segment)):
                    acc, n = stats.get(key, (0, 0))
                    stats[key] = (acc + (row["response"] == "accepted"), n + 1)
    with _lock:
        _cache[str(path)] = (mtime, stats)
    return stats


def cross_sell_adjustment(sku_id: str, segment: str | None) -> tuple[float, str]:
    """(score bonus, reason) for offering sku_id to a shop in this segment. (0.0, "") without evidence."""
    stats = _stats(config.TASKS_DIR / "offers.csv")
    seg = stats.get((sku_id, segment))
    acc, n, scope = (*seg, f"{segment} shops") if seg and seg[1] >= MIN_SEGMENT_OFFERS else \
        (*stats.get((sku_id, None), (0, 0)), "shops")
    if n == 0:
        return 0.0, ""
    rate = (acc + PRIOR * PRIOR_WEIGHT) / (n + PRIOR_WEIGHT)
    bonus = round(WEIGHT * (rate - PRIOR), 2)
    return bonus, f"learned: {acc} of {n} {scope} accepted it"
