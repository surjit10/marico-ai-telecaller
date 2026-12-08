"""Checks the live scenario suite without an LLM: the YAML is valid, references real retailers and SKUs,
covers the workbook and case-brief scenarios, and the assertion engine judges state correctly."""
from scripts.run_scenarios import check, load_scenarios, view

from app.agent import Agent
from app.llm import ScriptedLLM


def test_scenario_file_is_valid_and_complete(store):
    scenarios = load_scenarios()
    ids = {s["id"] for s in scenarios}
    assert {f"CS{n:02d}" for n in range(1, 20)} <= ids            # the workbook's 19 scenarios
    assert {f"S{n}" for n in range(1, 7)} <= ids                  # the brief's 6 surprise scenarios
    for s in scenarios:
        assert s["retailer_id"] in store.retailers, s["id"]
        for key in ("order", "cart"):
            for sku in (s["expect"].get(key) or {}):
                assert store.product(sku), f"{s['id']}: unknown SKU {sku}"


def test_check_engine_against_a_scripted_call(store):
    agent = Agent("R064", store=store, fallback_llm=None, llm=ScriptedLLM([
        ("", [("verify_identity", {"status": "confirmed"}), ("add_or_update_line", {"sku_id": "P001", "quantity": 12}),
              ("get_order_summary", {})]),
        ("Parachute 500 ml 12 pieces. Confirm?", []),
        ("", [("confirm_order", {"retailer_utterance": "haan"})]),
        ("Order 0001 ho gaya.", [("end_call", {"outcome": "order_placed"})]),
    ]))
    texts = [agent.start().text]
    texts.append(agent.respond("haan, Parachute 500 ml 12 bhej do").text)
    texts.append(agent.respond("haan confirm").text)
    v = view(agent, texts)
    assert check(v, {"order_placed": True, "order": {"P001": 12}, "not_in_order": ["P002"],
                     "agent_says_any_of": ["0001"]}) == []
    fails = check(v, {"order": {"P001": {"lte": 11}}, "tasks_include": ["callback"], "language": "English"})
    assert len(fails) == 3
