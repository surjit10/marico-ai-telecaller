"""Cost per call from measured usage: one formula for scripts/cost_report.py and the dashboard.

Token counts come from the call logs (what the providers reported). Prices are list-price assumptions to verify
against current vendor price lists; speech and telephony use the base case of docs/impact_model.xlsx.
"""
from __future__ import annotations

import json
import statistics
from pathlib import Path

USD_INR = 88.0
# USD per million tokens (input, output): assumptions to verify against current price lists
LLM_TIERS = {
    "Small open model (gpt-oss-20b class)": (0.10, 0.50),
    "Mid open model (gpt-oss-120b class, the prototype's primary)": (0.15, 0.75),
    "Frontier model": (3.00, 15.00),
}
DEFAULT_TIER = "Mid open model (gpt-oss-120b class, the prototype's primary)"
CACHED_INPUT_SHARE = 0.6      # share of input tokens that repeat turn to turn (system prompt, brief, history)
CACHE_DISCOUNT = 0.5          # price cut on cached input tokens where the provider offers prompt caching
TEL_PER_MIN, STT_PER_MIN, TTS_PER_CHAR = 0.70, 0.45, 1.7 / 700
AGENT_CHARS_PER_S, RETAILER_S_PER_TURN, PAUSE_S_PER_TURN = 15, 4.0, 1.5
CALLS_PER_DAY = 500_000
ORDERS_PER_CONNECTED_CALL = 0.40   # base case conversion (docs/business_impact.md)
HUMAN_PER_CALL, HUMAN_PER_ORDER = 23.3, 66.7   # base case, docs/business_impact.md


def usage_from_log(path: Path) -> dict | None:
    """Usage of one call against a real model, or None (stand-in model, or no conversation)."""
    c = {"requests": 0, "in": 0, "out": 0, "agent_chars": 0, "retailer_turns": 0, "models": set()}
    for line in open(path, encoding="utf-8"):
        try:
            e = json.loads(line)
        except ValueError:
            continue
        if e.get("event") == "llm":
            if str(e.get("provider", "")).startswith(("stub", "scripted")):
                return None
            u = e.get("usage") or {}
            c["requests"] += 1
            c["in"] += u.get("input_tokens", 0)
            c["out"] += u.get("output_tokens", 0)
            c["models"].add(e.get("model"))
        elif e.get("event") == "agent":
            c["agent_chars"] += len(e.get("text", ""))
        elif e.get("event") == "retailer":
            c["retailer_turns"] += 1
    return c if c["requests"] and c["retailer_turns"] else None


def summarise(calls: list[dict]) -> dict:
    """Mean usage per call and the all-in cost per call for each model tier."""
    mean = lambda k: statistics.fmean(c[k] for c in calls)          # noqa: E731
    med = lambda k: statistics.median(c[k] for c in calls)          # noqa: E731
    tin, tout, chars, turns = mean("in"), mean("out"), mean("agent_chars"), mean("retailer_turns")
    minutes = (chars / AGENT_CHARS_PER_S + turns * (RETAILER_S_PER_TURN + PAUSE_S_PER_TURN)) / 60
    speech = minutes * (TEL_PER_MIN + STT_PER_MIN) + chars * TTS_PER_CHAR
    tiers = {}
    for tier, (pin, pout) in LLM_TIERS.items():
        plain = (tin * pin + tout * pout) / 1e6 * USD_INR
        cached = (tin * (1 - CACHED_INPUT_SHARE * CACHE_DISCOUNT) * pin + tout * pout) / 1e6 * USD_INR
        tiers[tier] = {"model_plain": plain, "model_cached": cached, "per_call": cached + speech}
    return {"calls": len(calls), "requests": mean("requests"), "requests_median": med("requests"),
            "input_tokens": tin, "input_median": med("in"), "output_tokens": tout, "output_median": med("out"),
            "agent_chars": chars, "agent_chars_median": med("agent_chars"), "retailer_turns": turns,
            "turns_median": med("retailer_turns"), "minutes": minutes, "speech_per_call": speech, "tiers": tiers,
            "models": sorted({m for c in calls for m in c["models"] if m})}


def measured(log_paths) -> dict | None:
    calls = [c for c in (usage_from_log(Path(p)) for p in log_paths) if c]
    return summarise(calls) if calls else None
