"""Build today's call plan (as of SIM_DATE) and one call brief per retailer.

Run:  .venv/bin/python scripts/run_planner.py
Outputs: outputs/call_plan_<date>.csv and outputs/call_briefs/<retailer_id>.json
"""
from __future__ import annotations

import csv
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app import config  # noqa: E402
from app.data_store import get_store  # noqa: E402
from app.planner import build_call_plan  # noqa: E402
from app.recommender import build_call_brief  # noqa: E402


def main() -> None:
    store = get_store()
    plan = build_call_plan(store)
    path = config.OUTPUT_DIR / f"call_plan_{config.SIM_DATE.isoformat()}.csv"
    fields = ["call_sequence", "retailer_id", "name", "city", "language", "distributor_id", "calling_window",
              "segment", "priority", "status", "cycle_ratio", "reasons"]
    with path.open("w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=fields, extrasaction="ignore")
        w.writeheader()
        w.writerows(plan)
    for rid in store.retailers:
        (config.BRIEFS_DIR / f"{rid}.json").write_text(
            json.dumps(build_call_brief(store, rid), indent=2, ensure_ascii=False), encoding="utf-8")

    calls = [p for p in plan if p["call_today"]]
    print(f"Call plan as of {config.SIM_DATE}: {len(calls)} calls today out of {len(plan)} retailers\n")
    print(f"{'#':>3} {'ID':5} {'Retailer':26} {'Lang':9} {'Window':12} {'Prio':>5}  Reasons")
    for p in calls:
        print(f"{p['call_sequence']:>3} {p['retailer_id']:5} {p['name'][:26]:26} {p['language'][:9]:9} "
              f"{p['calling_window']:12} {p['priority']:>5}  {p['reasons'][:70]}")
    excluded = {}
    for p in plan:
        if not p["call_today"]:
            excluded[p["status"]] = excluded.get(p["status"], 0) + 1
    print(f"\nNot called today: {excluded}")
    print("DNC:", ", ".join(f"{p['retailer_id']} {p['name']}" for p in plan if p["status"] == "EXCLUDED:DNC"))
    print(f"\nWritten {path} and {len(store.retailers)} briefs to {config.BRIEFS_DIR}")


if __name__ == "__main__":
    main()
