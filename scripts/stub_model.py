"""A stand-in model for load and crash tests: no API key, no quota.

It decides each step from the conversation so far (not from its own memory), so a call saved on one server and
continued on another gets the same next step, as a real model would. It confirms the shop, asks how many of one
item from the call brief (Parachute 500 ml when the shop buys it), adds what the retailer said, reads the order
back and confirms on a yes. "Call me at 5" books a callback; "nahi" ends the call politely. When the retailer
gives a number ("6 bhej do"), it also makes the brief's one cross-sell offer and records the answer.
"""
from __future__ import annotations

import json
import re
import time

from app.llm import ScriptedLLM

PRICE_P001 = 176


def _brief(system: str) -> dict:
    i = system.find("CALL BRIEF")
    if i < 0:
        return {}
    try:
        return json.loads(system[system.find("{", i):])
    except ValueError:
        return {}


def _item(system: str) -> dict:
    """The item the stub asks about: Parachute 500 ml if the shop buys it and it is in stock, else the first
    in-stock replenishment item."""
    items = [x for x in _brief(system).get("replenish", []) if x.get("distributor_stock", 0) > 0]
    return next((x for x in items if x["sku_id"] == "P001"), items[0] if items else
                {"sku_id": "P001", "product": "Parachute Coconut Oil 500 ml"})


class StubSalesLLM:
    provider = "stub"
    model = "stub-sales"

    def __init__(self, latency_s: float = 0.0):
        self.latency_s = latency_s

    def _step(self, system: str, messages: list[dict]):
        last = messages[-1]
        item = _item(system)
        if last["role"] == "tool":
            name = last.get("name")
            if name == "verify_identity":
                product = "Parachute 500 ml" if item["sku_id"] == "P001" else item["product"]
                return f"Ji, {product} kitne bhejoon?", []
            if name == "add_or_update_line":
                xs = _brief(system).get("cross_sell") or {}
                offered = any(m.get("name") == "record_offer" for m in messages if m["role"] == "tool")
                numbered = any(m["role"] == "user" and re.search(r"\d+\s+bhej", m.get("content", "")) for m in messages)
                if xs.get("sku_id") and numbered and not offered and last.get("content", "").find('"ok": true') >= 0:
                    return (f"Ek suggestion: {xs['product']} bhi rakhiye, {xs.get('trial_qty', 3)} pieces se shuru "
                            "karein?", [])
                return "", [("get_order_summary", {})]
            if name == "record_offer":
                return "", [("get_order_summary", {})]
            if name == "get_order_summary":
                content = last.get("content", "")
                if '"basket_check"' in content:   # "anything else running low?" - the simulated shop has nothing to add
                    return "", [("get_order_summary", {})]
                m = re.search(r'"qty_units":\s*(\d+)', content)
                total = re.search(r'"total_inr":\s*(\d+)', content)
                qty = int(m.group(1)) if m else 0
                product = "Parachute 500 ml" if item["sku_id"] == "P001" else item["product"]
                amount = int(total.group(1)) if total else qty * PRICE_P001
                return f"{product} {qty} pieces, total {amount:,}. Confirm karoon?", []
            if name == "confirm_order":
                return "Dhanyavaad ji, aapka order confirm ho gaya.", [("end_call", {"outcome": "order_placed"})]
            if name == "schedule_callback":
                return "Ji, tab call karti hoon. Dhanyavaad!", [("end_call", {"outcome": "callback"})]
            return "Ji.", []
        said = last.get("content", "").split("\n[state:")[0].lower()
        prev = next((m.get("content") or "" for m in reversed(messages[:-1]) if m["role"] == "assistant"), "")
        if prev.startswith("Ek suggestion"):                 # the answer to the cross-sell offer
            xs = _brief(system).get("cross_sell") or {}
            if "nahi" in said:
                return "", [("record_offer", {"offer_type": "cross_sell", "sku_id": xs.get("sku_id", ""),
                                              "response": "declined", "reason": "retailer said no"})]
            return "", [("record_offer", {"offer_type": "cross_sell", "sku_id": xs.get("sku_id", ""),
                                          "response": "accepted"}),
                        ("add_or_update_line", {"sku_id": xs.get("sku_id", ""), "quantity": xs.get("trial_qty", 3),
                                                "source": "cross_sell"})]
        if "darjan" in said:
            return "", [("add_or_update_line", {"sku_id": item["sku_id"], "quantity": 12})]
        qty = re.search(r"(\d+)\s+bhej", said)
        if qty:
            return "", [("add_or_update_line", {"sku_id": item["sku_id"], "quantity": int(qty.group(1))})]
        if "kar do" in said:
            return "", [("confirm_order", {"retailer_utterance": said.strip()})]
        if "baje" in said:
            return "", [("schedule_callback", {"when_text": said.strip(), "reason": "retailer busy"})]
        if "nahi" in said:
            return "Koi baat nahi ji, dhanyavaad!", [("end_call", {"outcome": "declined"})]
        if "हाँ" in said or "haan" in said:
            return "", [("verify_identity", {"status": "confirmed"})]
        return "Ji, boliye.", []

    def chat(self, system: str, messages: list[dict], tools: list[dict]):
        if self.latency_s:
            time.sleep(self.latency_s)            # blocking, like the real SDKs
        return ScriptedLLM([self._step(system, messages)]).chat(system, messages, tools)


def install(latency_s: float = 0.0) -> None:
    """Make every call (new or continued on another server) use the stand-in model."""
    from app import agent as agent_mod
    agent_mod.make_llm = lambda *a, **k: StubSalesLLM(latency_s)
    agent_mod.make_fallback_chain = lambda: []
