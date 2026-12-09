"""A stand-in model for load and crash tests: no API key, no quota.

It decides each step from the conversation so far (not from its own memory), so a call saved on one server and
continued on another gets the same next step, as a real model would. It sells Parachute 500 ml: confirms the
shop, asks how many, adds what the retailer said, reads the order back and confirms on a yes.
"""
from __future__ import annotations

import re
import time

from app.llm import ScriptedLLM

PRICE_P001 = 176


class StubSalesLLM:
    provider = "stub"
    model = "stub-sales"

    def __init__(self, latency_s: float = 0.0):
        self.latency_s = latency_s

    def _step(self, messages: list[dict]):
        last = messages[-1]
        if last["role"] == "tool":
            name = last.get("name")
            if name == "verify_identity":
                return "Ji, Parachute 500 ml kitne bhejoon?", []
            if name == "add_or_update_line":
                return "", [("get_order_summary", {})]
            if name == "get_order_summary":
                m = re.search(r'"qty_units":\s*(\d+)', last.get("content", ""))
                qty = int(m.group(1)) if m else 0
                return f"Parachute 500 ml {qty} pieces, total {qty * PRICE_P001:,}. Confirm karoon?", []
            if name == "confirm_order":
                return "Dhanyavaad ji, aapka order confirm ho gaya.", [("end_call", {"outcome": "order_placed"})]
            return "Ji.", []
        said = last.get("content", "").split("\n[state:")[0].lower()
        if "darjan" in said:
            return "", [("add_or_update_line", {"sku_id": "P001", "quantity": 12})]
        if "kar do" in said:
            return "", [("confirm_order", {"retailer_utterance": said.strip()})]
        if "हाँ" in said or "haan" in said:
            return "", [("verify_identity", {"status": "confirmed"})]
        return "Ji, boliye.", []

    def chat(self, system: str, messages: list[dict], tools: list[dict]):
        if self.latency_s:
            time.sleep(self.latency_s)            # blocking, like the real SDKs
        return ScriptedLLM([self._step(messages)]).chat(system, messages, tools)


def install(latency_s: float = 0.0) -> None:
    """Make every call (new or continued on another server) use the stand-in model."""
    from app import agent as agent_mod
    agent_mod.make_llm = lambda *a, **k: StubSalesLLM(latency_s)
    agent_mod.make_fallback_chain = lambda: []
