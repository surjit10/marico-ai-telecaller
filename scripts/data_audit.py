"""Data audit of the synthetic workbook; writes docs/data_audit.md.

Run:  .venv/bin/python scripts/data_audit.py
"""
from __future__ import annotations

import sys
from collections import Counter
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app import config  # noqa: E402
from app.data_store import get_store  # noqa: E402
from app.recommender import LABEL_SKUS, sku_metrics  # noqa: E402


def main() -> None:
    s = get_store()
    f = s.frames
    out: list[str] = ["# Data audit - Marico synthetic workbook", ""]

    def add(title: str, finding: str, action: str) -> None:
        out.append(f"## {title}\n- **Finding:** {finding}\n- **How the agent handles it:** {action}\n")

    ph = f["Purchase_History"]
    ref = (ph["Order_Date"].astype("datetime64[ns]") + ph["Days_Since_Last_Order"].astype("timedelta64[D]")
           ).dt.date.unique()
    inv_dates = f["Distributor_Inventory"]["Last_Updated"].astype(str).str[:10].unique()
    add("Fixed simulation date", f"Order_Date + Days_Since_Last_Order = {', '.join(map(str, ref))} for all rows; "
        f"inventory Last_Updated = {', '.join(inv_dates)}.", f"Simulation runs as of {config.SIM_DATE}.")

    dnc = [r for r in s.retailers.values() if r["dnc_flag"]]
    add("Do-Not-Call retailers", ", ".join(f"{r['retailer_id']} {r['name']} ({r['city']})" for r in dnc) +
        " - R001 'Sharma Traders' matches the brief's sample 'Sharma ji' call.",
        "Excluded by the planner and blocked again at call start.")

    names = Counter(r["name"] for r in s.retailers.values())
    dup = {n: c for n, c in names.items() if c > 1}
    same_city = Counter((r["name"], r["city"]) for r in s.retailers.values())
    add("Non-unique retailer names", f"{sum(dup.values())} retailers share {len(dup)} names; same name AND city: "
        + ", ".join(f"{n} ({c})" for (n, c), k in same_city.items() if k > 1) + ".",
        "Each call is placed to the shop's own Synthetic_Contact_ID (a call can be started from the contact ID), so same-name shops are never confused; the person must still say yes to the shop name before anything is disclosed.")

    per = Counter(row["sku_id"] for rows in s.history.values() for row in rows)
    rows_per = {len(v) for v in s.history.values()}
    add("Purchase history is a summary table", f"Rows per retailer: {sorted(rows_per)}; one row per retailer-SKU. "
        f"SKU penetration {min(per.values())}%-{max(per.values())}%.",
        "Use last/previous/average for trend and reorder maths; 50% assortment = cross-sell headroom.")

    mismatch = []
    for r in s.retailers.values():
        bought = {x["sku_id"] for x in s.history[r["retailer_id"]]}
        spec = LABEL_SKUS.get(r["cross_sell_label"])
        if not spec:
            continue
        group = spec.get("to") or spec.get("group")
        if set(group) & bought:
            mismatch.append(r["retailer_id"])
    add("Cross-sell labels contradict history", f"{len(mismatch)} retailers are tagged with a cross-sell/trade-up "
        "target they already buy (e.g. all 'Saffola Oats cross-sell' retailers already buy oats).",
        "Each label is re-validated against history (replenish / trade_up / new_to_store) before pitching.")

    pref_gap = sum(1 for r in s.retailers.values()
                   if set(r["preferred_brands"]) - {s.product(x["sku_id"]).brand for x in s.history[r["retailer_id"]]})
    add("Stated preference differs from behaviour", f"{pref_gap} retailers list a preferred brand they never bought.",
        "Used as a positive cross-sell signal.")

    inv = f["Distributor_Inventory"]
    oos = int((inv["Available_Stock_Units"] == 0).sum())
    low = int(((inv["Available_Stock_Units"] > 0) & (inv["Available_Stock_Units"] <= 15)).sum())
    oos_lines = sum(1 for rid, rows in s.history.items() for x in rows
                    if s.available(s.retailers[rid]["distributor_id"], x["sku_id"]) == 0)
    add("Stock contention", f"{oos} distributor-SKU pairs out of stock, {low} low (1-15); {oos_lines} history lines "
        "point at an SKU that is out of stock at the mapped distributor.",
        "Live stock check, atomic reservation at confirmation, substitutes offered, never above stock.")

    pm = f["Product_Master"]
    ratio = [float(x) for x in (pm["Distributor_Billing_Price_INR"] / pm["MRP_INR"]).round(3).unique()]
    add("Pricing and units", f"Billing price / MRP = {list(ratio)} for every SKU (uniform 20% retailer margin); "
        f"MOQ values {sorted(pm['MOQ_Units'].unique().tolist())}; no box/case size column.",
        "Margin used as a pitch fact; 'box/peti/carton' always clarified, never converted.")

    noisy = sum(1 for rows in s.history.values() for x in rows if sku_metrics(x)["est_on_hand"] == 0)
    add("Depletion signal is noisy", f"{noisy} of {len(ph)} lines are estimated to be already empty.",
        "Used for ranking only; the agent asks the retailer about current stock.")

    windows = Counter(r["calling_window"] for r in s.retailers.values())
    add("Calling windows", ", ".join(f"{w}: {c}%" for w, c in windows.most_common()) + ".",
        "Capacity sized for the evening peak; calls slotted inside each retailer's window.")

    scen = len(f["Call_Scenarios"])
    add("Documentation vs data", f"Workbook README says 100 inventory rows and 20 scenarios; actual {len(inv)} rows "
        f"and {scen} scenarios.", "Noted; own scenarios CS20-CS23 added.")

    path = config.BASE_DIR / "docs" / "data_audit.md"
    path.write_text("\n".join(out), encoding="utf-8")
    print("\n".join(out))
    print(f"\nWritten to {path}")


if __name__ == "__main__":
    main()
