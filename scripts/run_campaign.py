"""Campaign runner: run a whole calling day from the call plan, many calls at once, within provider limits.

    .venv/bin/python scripts/run_campaign.py                       # stand-in model: no API key, no quota
    .venv/bin/python scripts/run_campaign.py --scale 10 --workers 200 --rpm 1200   # 500 outlets, limiter binds

What it shows (brief: "how a pilot can be expanded across a large retailer base"):
  - Dialling follows the plan: each retailer is queued at the start of its preferred calling window, highest
    priority first, and dialled as fast as capacity allows; never outside 10:00-19:00; do-not-call is checked
    again at dial time.
  - Many calls run at the same time (--workers), and every model request passes a shared rate limiter (--rpm), so
    a busy window queues requests instead of having them rejected by the provider.
  - Retailers are not always available (brief, business context). Retry policy: no answer -> again after 45
    minutes if the preferred window is still open, else in the next calling window, else the next day; after 3
    attempts the retailer is handed to the field sales rep. "Call me at 5" is called back at that time.
  - Each simulated retailer behaves in one of a few ways (orders, busy now, declines), and may not pick up.

Simulated time: the calling day is 20 Nov 2026 (and the next day for retries); calls in the same 15-minute slot
run at the same time. Results go to outputs/campaign_runs/<run>/ (report.md, attempts.csv, orders, tasks, logs).
"""
from __future__ import annotations

import argparse
import csv
import heapq
import json
import math
import os
import random
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

WINDOWS = [(10, 12), (12, 14), (15, 17), (17, 19)]       # calling windows in the data
MAX_ATTEMPTS = 3
RETRY_AFTER = timedelta(minutes=45)
SLOT = timedelta(minutes=15)
# Answer rates and behaviours of the simulated retailers (assumptions, stated in the report)
P_NO_ANSWER = 0.30          # a first or retry call is not picked up
P_NO_ANSWER_CALLBACK = 0.10  # a callback the retailer asked for is not picked up
BEHAVIOUR = [("order", 0.70), ("busy", 0.18), ("decline", 0.12)]
# Peak of a 5-lakh-a-day operation (docs/architecture.md, section 6.2)
PEAK_CALLS, PEAK_MINUTES, PEAK_CONCURRENT = 200_000, 120, 4_200


def window_hours(text: str) -> tuple[int, int]:
    a, b = text.split("-")
    return int(a.split(":")[0]), int(b.split(":")[0])


def next_attempt(t: datetime, preferred: tuple[int, int]) -> datetime:
    """No answer: retry after 45 min inside the preferred window, else the next calling window, else next day."""
    cand = t + RETRY_AFTER
    if cand.hour < preferred[1] and cand.date() == t.date():
        return cand
    for start, _ in WINDOWS:
        if start > t.hour:
            return t.replace(hour=start, minute=0)
    return (t + timedelta(days=1)).replace(hour=preferred[0], minute=0)


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--workers", type=int, default=100, help="calls at the same time in this process")
    ap.add_argument("--rpm", type=float, default=600, help="model requests per minute across all calls (0 = off)")
    ap.add_argument("--latency", type=float, default=0.3, help="stand-in model seconds per request")
    ap.add_argument("--seed", type=int, default=7)
    ap.add_argument("--learn-from", default="",
                    help="an earlier run folder: its cross-sell answers feed today's cross-sell choice (learning loop)")
    ap.add_argument("--scale", type=int, default=1,
                    help="market size multiplier: each planned retailer becomes N outlets, distributor stock x N")
    args = ap.parse_args()

    run_dir = ROOT / "outputs" / "campaign_runs" / datetime.now().strftime("%Y%m%d-%H%M%S")
    os.environ["OUTPUT_DIR"] = str(run_dir)                 # before the app reads its config
    os.environ["STATE_BACKEND"] = "memory"
    from app import config
    for d in (config.ORDERS_DIR, config.TASKS_DIR, config.CALL_LOGS_DIR, config.MESSAGES_DIR, config.BRIEFS_DIR):
        d.mkdir(parents=True, exist_ok=True)
    if args.learn_from:                   # yesterday's offer answers, read by app/learning.py
        src = Path(args.learn_from) / "tasks" / "offers.csv"
        if src.exists():
            (config.TASKS_DIR / "offers.csv").write_text(src.read_text(encoding="utf-8"), encoding="utf-8")
    from app.agent import Agent
    from app.data_store import get_store
    from app.planner import build_call_plan
    from app.ratelimit import LimitedLLM, RateLimiter
    from app.recommender import build_call_brief, compact_brief_for_llm
    from scripts.stub_model import StubSalesLLM, _item

    store = get_store()
    plan = [p for p in build_call_plan(store) if p["status"] == "CALL"]
    if args.scale > 1:                 # a bigger market: N outlets per planned retailer, stock grows with it
        plan = [{**p, "outlet": f"{p['retailer_id']}#{k}"} for k in range(args.scale) for p in plan]
        for key in store._stock:
            store._stock[key] *= args.scale
    for p in plan:
        p.setdefault("outlet", p["retailer_id"])
    rng = random.Random(args.seed)
    limiter = RateLimiter(args.rpm)
    # how likely shops are to accept each product as a cross-sell: fixed for the market (same every day), unknown
    # to the agent; the learning loop has to discover it from the answers
    market = random.Random(1000)
    xs_appeal = {sku: round(0.1 + 0.8 * market.random(), 2) for sku in sorted(store.products)}
    day0 = datetime.combine(config.SIM_DATE, datetime.min.time())

    behaviour = {}
    for p in plan:
        r, acc = rng.random(), 0.0
        for kind, share in BEHAVIOUR:
            acc += share
            if r <= acc:
                behaviour[p["outlet"]] = kind
                break

    # first attempts: queued at the start of the preferred window, in plan (priority) order
    events: list[tuple] = []
    seq = 0
    for p in plan:
        t = day0.replace(hour=window_hours(p["calling_window"])[0])
        heapq.heappush(events, (t, seq, p["outlet"], 1, "first"))
        seq += 1

    attempts, lock = [], threading.Lock()
    live = {"now": 0, "peak": 0}

    durations: list[float] = []

    def converse(outlet: str, when: datetime, kind: str) -> dict:
        """One dial. Returns the attempt record (and a follow-up to schedule, if any)."""
        rid = outlet.split("#")[0]
        rec = {"retailer_id": outlet, "sim_time": when.strftime("%d %b %H:%M"), "kind": kind,
               "behaviour": behaviour[outlet], "outcome": "", "order_value_inr": 0, "follow_up": None,
               "cross_sell": ""}
        if store.is_dnc(rid):
            rec["outcome"] = "blocked_dnc"
            return rec
        p_miss = P_NO_ANSWER_CALLBACK if kind == "callback" else P_NO_ANSWER
        if rng.random() < p_miss:
            rec["outcome"] = "no_answer"
            return rec
        with lock:
            live["now"] += 1
            live["peak"] = max(live["peak"], live["now"])
        began = time.perf_counter()
        try:
            agent = Agent(rid, llm=LimitedLLM(StubSalesLLM(args.latency), limiter), fallback_llm=None,
                          hindi_script="roman")
            agent.session.now = when
            agent.start()
            item = _item("CALL BRIEF " + json.dumps(compact_brief_for_llm(build_call_brief(store, rid))))
            mood = "order" if kind == "callback" else behaviour[outlet]
            late = when.hour >= 16
            lines = {"order": ["हाँ जी", f"{max(1, item.get('suggested_qty', 6))} bhej do", "haan kar do"],
                     "busy": ["हाँ जी", "abhi busy hoon, kal 11 baje call karna" if late
                              else "abhi busy hoon, shaam 5 baje call karna"],
                     "decline": ["हाँ जी", "nahi, abhi kuch nahi chahiye"]}[mood]
            xs = (agent.session.brief.get("cross_sell") or {}).get("sku_id")
            reply = None
            for _ in range(6):                     # the retailer answers what the agent last said
                text = reply or (lines.pop(0) if lines else None)
                if text is None:
                    break
                turn = agent.respond(text)
                if agent.session.ended:
                    break
                reply = None
                if turn.text.startswith("Ek suggestion") and xs:
                    yes = rng.random() < xs_appeal.get(xs, 0.3)
                    rec["cross_sell"] = f"{xs}:{'accepted' if yes else 'declined'}"
                    reply = "haan, wo bhi bhej do" if yes else "nahi, wo nahi chahiye"
            s = agent.session
            # not ended: a turn hit TURN_TIME_BUDGET_S while queued behind the rate limit (too little model capacity)
            rec["outcome"] = s.outcome or ("stalled_rate_limit" if not s.ended else "")
            if s.order.confirmed_order:
                rec["order_value_inr"] = s.order.confirmed_order["total_value_inr"]
            cb = next((t for t in s.tasks if t["kind"] == "callback" and t.get("callback_at")), None)
            if cb:
                rec["follow_up"] = datetime.fromisoformat(str(cb["callback_at"])[:16])
        finally:
            with lock:
                live["now"] -= 1
                durations.append(time.perf_counter() - began)
        return rec

    t_start = time.perf_counter()
    slots = 0
    with ThreadPoolExecutor(max_workers=args.workers) as pool:
        while events:
            slot_start = events[0][0]
            batch = []
            while events and events[0][0] < slot_start + SLOT:
                batch.append(heapq.heappop(events))
            slots += 1
            results = list(pool.map(lambda e: (e, converse(e[2], e[0], e[4])), batch))
            for (t, _, rid, n, kind), rec in results:
                rec["attempt"] = n
                attempts.append(rec)
                win = window_hours(store.retailer(rid.split("#")[0])["calling_window"])
                if rec["outcome"] == "no_answer":
                    if n < MAX_ATTEMPTS:
                        heapq.heappush(events, (next_attempt(t, win), seq, rid, n + 1, "retry"))
                        seq += 1
                    else:
                        rec["outcome"] = "no_answer_handed_to_field_rep"
                elif rec["outcome"] == "callback" and rec["follow_up"] and n < MAX_ATTEMPTS + 1:
                    heapq.heappush(events, (rec["follow_up"], seq, rid, n + 1, "callback"))
                    seq += 1
    wall = time.perf_counter() - t_start

    # ------------------------------------------------------------------ report
    final = {}
    for a in attempts:
        final[a["retailer_id"]] = a
    by_outcome: dict[str, int] = {}
    for a in final.values():
        by_outcome[a["outcome"]] = by_outcome.get(a["outcome"], 0) + 1
    connected = [a for a in attempts if a["outcome"] not in ("no_answer", "no_answer_handed_to_field_rep",
                                                             "blocked_dnc")]
    orders = [a for a in attempts if a["outcome"] == "order_placed"]
    retried = sum(1 for a in attempts if a["kind"] == "retry")
    callbacks = [a for a in attempts if a["kind"] == "callback"]
    req_per_call = limiter.requests / max(1, len(connected))
    value = sum(a["order_value_inr"] for a in orders)

    with (run_dir / "attempts.csv").open("w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=["retailer_id", "attempt", "kind", "sim_time", "behaviour", "outcome",
                                          "order_value_inr", "follow_up", "cross_sell"])
        w.writeheader()
        for a in attempts:
            w.writerow({**a, "follow_up": a["follow_up"].strftime("%d %b %H:%M") if a["follow_up"] else ""})

    peak_rpm = PEAK_CALLS / PEAK_MINUTES * req_per_call
    processes = math.ceil(PEAK_CONCURRENT / max(1, live["peak"]))
    durations.sort()
    med_call = durations[len(durations) // 2] if durations else 0
    report = f"""# Campaign run: one calling day from the call plan

Stand-in model ({args.latency}s per request, no API quota) · {args.workers} calls at a time in one process ·
rate limit {args.rpm:g} model requests/min · market x{args.scale} ({len(plan)} outlets) · seed {args.seed}

## The day

| | |
|---|---|
| Outlets in today's plan | {len(plan)} |
| Dials (incl. retries and callbacks) | {len(attempts)} |
| Connected conversations | {len(connected)} |
| Retries after no answer | {retried} |
| Callbacks at the retailer's requested time | {len(callbacks)} ({sum(1 for a in callbacks if a['outcome'] == 'order_placed')} ordered) |
| Orders | {len(orders)}, Rs {value:,} |
| Handed to the field rep after {MAX_ATTEMPTS} unanswered attempts | {by_outcome.get('no_answer_handed_to_field_rep', 0)} |

Final outcome per outlet: {", ".join(f"{k} {v}" for k, v in sorted(by_outcome.items()))}

## Throughput (measured)

| | |
|---|---|
| Wall time for the whole day | {wall:.1f} s ({slots} fifteen-minute slots) |
| Most calls in progress at once | {live['peak']} |
| Median connected call, wall time | {med_call:.1f} s (the model alone needs about {req_per_call * args.latency:.1f} s; the rest is waiting for the rate limit) |
| Model requests | {limiter.requests} ({req_per_call:.1f} per connected call) |
| Time requests waited for the rate limit | {limiter.waited_s:.0f} s in total |
| Calls stalled: a turn queued past the {config.TURN_TIME_BUDGET_S:g} s turn limit | {sum(1 for x in attempts if x["outcome"] == "stalled_rate_limit")} (too little model capacity for the peak: raise --rpm) |

## What this means at 5 lakh calls a day

The evening peak is about {PEAK_CALLS:,} calls in {PEAK_MINUTES} minutes and about {PEAK_CONCURRENT:,} calls at once
(docs/architecture.md, 6.2). At the {req_per_call:.1f} model requests per call measured here, the model provider
must accept about **{peak_rpm:,.0f} requests a minute** at the peak: that budget, not server count, is the
limit to buy and to enforce (this runner's rate limiter; in production one shared limiter per provider in
Redis). Servers: at {live['peak']} calls per process as run here, about **{processes} processes** for the
peak, behind a load balancer with shared call state (STATE_BACKEND=redis).

Assumptions: {P_NO_ANSWER:.0%} of first calls and retries are not answered ({P_NO_ANSWER_CALLBACK:.0%} of requested
callbacks); answered retailers order ({BEHAVIOUR[0][1]:.0%}), are busy and ask for a callback ({BEHAVIOUR[1][1]:.0%})
or decline ({BEHAVIOUR[2][1]:.0%}). Retry policy: after 45 minutes inside the preferred window, else the next
calling window, else the next day; {MAX_ATTEMPTS} attempts, then the field rep.
"""
    xs_answers = [a["cross_sell"].split(":")[1] for a in attempts if a.get("cross_sell")]
    xs_rate = sum(x == "accepted" for x in xs_answers) / len(xs_answers) if xs_answers else 0
    report += (f"\nCross-sell: {len(xs_answers)} offers, {xs_rate:.0%} accepted"
               + (f" (learning from {args.learn_from})" if args.learn_from else " (no learning history)") + ".\n")
    (run_dir / "summary.json").write_text(json.dumps({
        "outlets": len(plan), "dials": len(attempts), "connected": len(connected), "orders": len(orders),
        "order_value_inr": value, "peak_concurrent": live["peak"], "wall_s": round(wall, 1),
        "model_requests": limiter.requests, "requests_per_call": round(req_per_call, 2), "rpm_limit": args.rpm,
        "cross_sell_offers": len(xs_answers), "cross_sell_acceptance": round(xs_rate, 3),
        "learned_from": args.learn_from or None}, indent=2), encoding="utf-8")
    (run_dir / "report.md").write_text(report, encoding="utf-8")
    print(report)
    print(f"Saved to {run_dir}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
