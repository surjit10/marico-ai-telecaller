"""Run the scenario suite against the live agent (real LLM) and write docs/test_report.md.

Usage:
  .venv/bin/python scripts/run_scenarios.py --list
  .venv/bin/python scripts/run_scenarios.py --only S1,S2,S3,S4,S5,S6 --max-calls 80
  .venv/bin/python scripts/run_scenarios.py --runs 3 --only S4 --pause 2

A scenario uses about 5-12 LLM requests of 3-5k tokens each. --max-calls caps the total number of requests;
--pause spaces out turns to stay within per-minute token limits. Each run writes its orders, tasks and call
logs to outputs/scenario_runs/<timestamp>/.
"""
from __future__ import annotations

import argparse
import json
import statistics
import sys
import time
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import yaml  # noqa: E402

from app import config, oms_mock  # noqa: E402
from app.language import HOLDING_LINE  # noqa: E402

SCENARIO_FILE = ROOT / "tests" / "scenarios" / "scenarios.yaml"
REPORT = ROOT / "docs" / "test_report.md"
EXPECT_KEYS = {"order_placed", "order", "cart", "cart_empty", "not_in_order", "tasks_include", "tasks_exclude",
               "outcome_in", "language", "identity", "max_offers", "callback_at_prefix", "callback_hour_gte",
               "agent_says_any_of", "agent_says_all_of", "agent_says_none_of"}


# ----------------------------------------------------------------------------- loading & validation
def load_scenarios(path: Path = SCENARIO_FILE) -> list[dict]:
    data = yaml.safe_load(path.read_text(encoding="utf-8"))
    problems = validate(data)
    if problems:
        raise ValueError("Invalid scenario file:\n  " + "\n  ".join(problems))
    return data


def validate(data) -> list[str]:
    problems, seen = [], set()
    if not isinstance(data, list):
        return ["top level must be a list"]
    for i, sc in enumerate(data):
        sid = sc.get("id", f"#{i}")
        if sid in seen:
            problems.append(f"{sid}: duplicate id")
        seen.add(sid)
        for key in ("id", "title", "retailer_id", "turns", "expect"):
            if key not in sc:
                problems.append(f"{sid}: missing '{key}'")
        for t in sc.get("turns", []):
            if isinstance(t, dict):
                if "text" not in t:
                    problems.append(f"{sid}: dict turn needs 'text'")
                problems += [f"{sid}: unknown turn expectation '{k}'" for k in (t.get("expect") or {})
                             if k not in EXPECT_KEYS]
            elif not isinstance(t, str):
                problems.append(f"{sid}: turn must be a string or a dict")
        problems += [f"{sid}: unknown expectation '{k}'" for k in (sc.get("expect") or {}) if k not in EXPECT_KEYS]
    return problems


# ----------------------------------------------------------------------------- assertions
def view(agent, agent_texts: list[str]) -> dict:
    s = agent.session
    order = s.order.confirmed_order
    callbacks = [t for t in s.tasks if t["kind"] == "callback"]
    return {
        "order_placed": bool(order),
        "order": {ln["sku_id"]: ln["qty_units"] for ln in (order or {}).get("lines", [])},
        "cart": {sku: ln.qty_units for sku, ln in s.order.cart.lines.items()},
        "tasks": [t["kind"] for t in s.tasks],
        "outcome": s.outcome, "language": s.language, "identity": s.identity,
        "offers": sum(s.offers.values()),
        "callback_at": callbacks[0].get("callback_at", "") if callbacks else "",
        "text": " ".join(agent_texts[1:]).lower(),        # skip the templated greeting
    }


def _qty_ok(actual: int | None, spec) -> bool:
    if isinstance(spec, dict):
        a = actual or 0
        return all({"lte": a <= v, "gte": a >= v, "eq": a == v}[op] for op, v in spec.items())
    return actual == spec


def check(v: dict, expect: dict) -> list[str]:
    fails = []
    for key, want in (expect or {}).items():
        if key == "order_placed" and v["order_placed"] != want:
            fails.append(f"order_placed={v['order_placed']}, expected {want}")
        elif key in ("order", "cart"):
            for sku, spec in want.items():
                if not _qty_ok(v[key].get(sku), spec):
                    fails.append(f"{key} {sku}={v[key].get(sku)}, expected {spec}")
        elif key == "cart_empty" and (not v["cart"]) != want:
            fails.append(f"cart={v['cart']}, expected empty={want}")
        elif key == "not_in_order":
            bad = [s for s in want if s in v["cart"] or s in v["order"]]
            if bad:
                fails.append(f"{bad} must not be in the order")
        elif key == "tasks_include":
            missing = [k for k in want if k not in v["tasks"]]
            if missing:
                fails.append(f"missing records {missing} (have {v['tasks']})")
        elif key == "tasks_exclude":
            extra = [k for k in want if k in v["tasks"]]
            if extra:
                fails.append(f"unexpected records {extra}")
        elif key == "outcome_in" and v["outcome"] not in want:
            fails.append(f"outcome={v['outcome']}, expected one of {want}")
        elif key in ("language", "identity") and v[key] != want:
            fails.append(f"{key}={v[key]}, expected {want}")
        elif key == "max_offers" and v["offers"] > want:
            fails.append(f"{v['offers']} offers made, max {want}")
        elif key == "callback_at_prefix" and not v["callback_at"].startswith(want):
            fails.append(f"callback_at={v['callback_at']!r}, expected {want}…")
        elif key == "callback_hour_gte":
            try:
                hour = datetime.fromisoformat(v["callback_at"]).hour
            except ValueError:
                hour = -1
            if hour < want:
                fails.append(f"callback_at={v['callback_at']!r}, expected hour >= {want}")
        elif key == "agent_says_any_of" and not any(w in v["text"] for w in want):
            fails.append(f"agent said none of {want}")
        elif key == "agent_says_all_of":
            missing = [w for w in want if w not in v["text"]]
            if missing:
                fails.append(f"agent did not say {missing}")
        elif key == "agent_says_none_of":
            said = [w for w in want if w in v["text"]]
            if said:
                fails.append(f"agent said forbidden {said}")
    return fails


# ----------------------------------------------------------------------------- running
def isolate_outputs(run_dir: Path) -> None:
    for name, sub in (("ORDERS_DIR", "orders"), ("TASKS_DIR", "tasks"), ("CALL_LOGS_DIR", "call_logs"), ("MESSAGES_DIR", "messages")):
        d = run_dir / sub
        d.mkdir(parents=True, exist_ok=True)
        setattr(config, name, d)
    oms_mock._LEDGER = run_dir / "orders" / "oms_ledger.json"


def run_one(sc: dict, budget: dict, pause: float) -> dict:
    from app.agent import Agent
    from app.data_store import DataStore
    store = DataStore()                         # fresh stock/reservations for every scenario
    store.runtime_dnc = set()                   # a DNC request in one scenario (CS16) must not block the next
    agent = Agent(sc["retailer_id"], store=store)
    texts, latencies, fails, errors = [], [], [], []
    outages = 0                                 # turns where every model in the chain failed
    first = agent.start()
    texts.append(first.text)
    for i, turn in enumerate(sc["turns"], 1):
        if agent.session.ended:
            break
        if budget["used"] + agent.totals["llm_calls"] >= budget["max"]:
            fails.append("stopped: --max-calls budget reached")
            break
        if turn == "<hangup>":
            agent.hangup()
            break
        text, conf, turn_expect = (turn.get("text", ""), turn.get("confidence"), turn.get("expect")) \
            if isinstance(turn, dict) else (turn, None, None)
        res = agent.respond(text, stt_confidence=conf)
        if res.error and not res.ended and res.text == agent._line(HOLDING_LINE):
            # Every model failed and the agent asked the retailer to repeat; a real retailer would. Repeat once
            # after a pause and record the outage, so capacity problems are reported apart from logic errors.
            outages += 1
            errors.append(f"turn {i}: all models unavailable ({res.error[:80]}); retailer repeated")
            texts.append(res.text)
            time.sleep(max(pause, 1) * 4)
            res = agent.respond(text, stt_confidence=conf)
        texts.append(res.text)
        latencies.append(res.latency_ms)
        if res.error:
            errors.append(f"turn {i}: {res.error[:120]}")
            if res.text == agent._line(HOLDING_LINE):
                outages += 1
        if turn_expect:
            fails += [f"after turn {i}: {f}" for f in check(view(agent, texts), turn_expect)]
        if pause:
            time.sleep(pause)
    fails += check(view(agent, texts), sc["expect"])
    budget["used"] += agent.totals["llm_calls"]
    return {"id": sc["id"], "title": sc["title"], "passed": not fails, "fails": fails, "errors": errors,
            "latencies_ms": latencies, "llm_calls": agent.totals["llm_calls"], "outage_turns": outages,
            "tokens": agent.totals["input_tokens"] + agent.totals["output_tokens"],
            "call_id": agent.session.call_id, "transcript": texts, "final": view(agent, texts)}


def pct(values: list[int], p: float) -> int:
    if not values:
        return 0
    values = sorted(values)
    return values[min(len(values) - 1, int(round(p / 100 * (len(values) - 1))))]


def write_report(results: list[dict], run_dir: Path, args) -> None:
    by_id: dict[str, list[dict]] = {}
    for r in results:
        by_id.setdefault(r["id"], []).append(r)
    lat = [ms for r in results for ms in r["latencies_ms"]]
    passed = sum(1 for rs in by_id.values() if all(r["passed"] for r in rs))
    lines = [
        "# Scenario test report", "",
        f"Run: {datetime.now():%Y-%m-%d %H:%M} · LLM: `{config.LLM_PROVIDER}:{config.LLM_MODEL or 'default'}` "
        f"(fallback chain `{config.LLM_FALLBACK_CHAIN or '-'}`) · sim date {config.SIM_DATE}",
        f"Scenarios: {len(by_id)} · fully passing: **{passed}/{len(by_id)}** · runs each: {args.runs} · "
        f"LLM requests: {sum(r['llm_calls'] for r in results)} · tokens: {sum(r['tokens'] for r in results):,}",
        f"Agent turn latency (LLM + tools, excludes speech): p50 **{pct(lat, 50)} ms**, p90 **{pct(lat, 90)} ms** "
        f"over {len(lat)} turns", "",
        "Assertions check structured state (cart, order, records, language), not wording. Free-tier rate limits "
        "add latency because requests fall back to other models; see the call logs. \"Outage turns\" counts turns "
        "where every model in the chain was unavailable (rate limits or provider overload); the simulated retailer "
        "then repeats once, as the agent asks.", "",
        "| ID | Scenario | Passed runs | Outage turns | Notes |", "|---|---|---|---|---|",
    ]
    for sid, rs in by_id.items():
        ok = sum(r["passed"] for r in rs)
        note = "; ".join(dict.fromkeys(f for r in rs for f in r["fails"]))[:220] or "-"
        outage = sum(r.get("outage_turns", 0) for r in rs)
        lines.append(f"| {sid} | {rs[0]['title']} | {ok}/{len(rs)} | {outage} | {note.replace('|', '/')} |")
    lines += ["", f"Raw results and call logs: `{run_dir.relative_to(ROOT)}/`", ""]
    REPORT.parent.mkdir(exist_ok=True)
    REPORT.write_text("\n".join(lines), encoding="utf-8")


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--only", help="comma-separated scenario ids, e.g. S1,S4,CS13")
    ap.add_argument("--runs", type=int, default=1, help="runs per scenario (robustness)")
    ap.add_argument("--max-calls", type=int, default=150, help="stop after this many LLM requests in total")
    ap.add_argument("--pause", type=float, default=0.0, help="seconds to wait between turns (rate limits)")
    ap.add_argument("--list", action="store_true", help="list scenarios and exit (no LLM)")
    ap.add_argument("--no-report", action="store_true", help="do not overwrite docs/test_report.md")
    args = ap.parse_args()

    scenarios = load_scenarios()
    if args.only:
        wanted = [s.strip().upper() for s in args.only.split(",")]
        scenarios = [s for s in scenarios if s["id"].upper() in wanted]
    if args.list:
        for s in scenarios:
            print(f"{s['id']:5} {s['retailer_id']}  {s['title']}  ({len(s['turns'])} turns)")
        return

    run_dir = ROOT / "outputs" / "scenario_runs" / datetime.now().strftime("%Y%m%d-%H%M%S")
    isolate_outputs(run_dir)
    budget = {"used": 0, "max": args.max_calls}
    results = []
    for sc in scenarios:
        for n in range(args.runs):
            if budget["used"] >= budget["max"]:
                print(f"Budget of {args.max_calls} LLM calls reached; stopping.")
                break
            r = run_one(sc, budget, args.pause)
            results.append(r)
            mark = "PASS" if r["passed"] else "FAIL"
            print(f"{mark} {r['id']:5} run {n + 1}  calls={r['llm_calls']:2}  "
                  f"p50={pct(r['latencies_ms'], 50)}ms  {'; '.join(r['fails'])[:160]}")
    (run_dir / "results.json").write_text(json.dumps(results, indent=2, ensure_ascii=False, default=str),
                                          encoding="utf-8")
    if not args.no_report and results:
        write_report(results, run_dir, args)
        print(f"Report: {REPORT.relative_to(ROOT)}")
    lat = [ms for r in results for ms in r["latencies_ms"]]
    print(f"Done: {sum(r['passed'] for r in results)}/{len(results)} runs passed · "
          f"{budget['used']} LLM calls · p50 {pct(lat, 50)} ms · p90 {pct(lat, 90)} ms · {run_dir.relative_to(ROOT)}")


if __name__ == "__main__":
    main()
