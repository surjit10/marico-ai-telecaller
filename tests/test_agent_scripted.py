"""End-to-end agent loop tests with a scripted LLM (no API key, no tokens).

The scripted model deliberately attempts invalid actions to check that the guardrails hold.
"""
import csv

from app import config
from app.agent import Agent
from app.llm import AnthropicLLM, GroqLLM, ScriptedLLM


def make_agent(store, rid, steps):
    return Agent(rid, llm=ScriptedLLM(steps), store=store, fallback_llm=None)


def tool_results(turn, name):
    return [t["result"] for t in turn.tool_trace if t["tool"] == name]


def test_dnc_retailer_is_blocked_at_dial_time(store):
    agent = make_agent(store, "R001", [])
    turn = agent.start()
    assert turn.ended and agent.session.outcome == "blocked_dnc"


def test_happy_path_order_reaches_oms(store):
    agent = make_agent(store, "R064", [
        # turn 1: "Haan boliye"
        ("", [("verify_identity", {"status": "confirmed"})]),
        ("Ji, Parachute 500 ml pichhli baar 9 liye the - stock kaisa hai?", []),
        # turn 2: "Khatam hai, ek darjan bhej do" -> add line, read back in the same reply
        ("", [("add_or_update_line", {"sku_id": "P001", "quantity": 1, "unit": "dozen"})]),
        ("", [("get_order_summary", {})]),
        ("Parachute 500 ml 12 pieces, total 2,112 rupaye. Place kar doon?", []),
        # turn 3: "Haan kar do" -> confirm, closing line + end_call
        ("", [("confirm_order", {"retailer_utterance": "haan kar do"})]),
        ("Ho gaya ji, order number 0001. Dhanyavaad!", [("end_call", {"outcome": "order_placed"})]),
    ])
    assert "Marico" in agent.start().text
    agent.respond("Haan boliye")
    turn = agent.respond("Khatam hai, ek darjan bhej do")
    assert agent.session.order.confirmed_order is None and "Place kar doon" in turn.text
    turn = agent.respond("Haan kar do")
    s = agent.session
    order = s.order.confirmed_order
    assert order and order["lines"][0]["qty_units"] == 12 and order["total_value_inr"] == 2112
    assert order["oms_sync"]["status"] == "ACCEPTED"
    assert (config.ORDERS_DIR / f"{order['order_id']}.json").exists()
    assert turn.ended and s.outcome == "order_placed"


def test_confirm_in_same_turn_as_readback_is_blocked(store):
    agent = make_agent(store, "R064", [
        ("", [("verify_identity", {"status": "confirmed"}), ("add_or_update_line", {"sku_id": "P001", "quantity": 5}),
              ("get_order_summary", {}), ("confirm_order", {"retailer_utterance": "haan"})]),
        ("Parachute 500 ml 5 pieces. Confirm karoon?", []),
    ])
    agent.start()
    turn = agent.respond("haan, Parachute 500 ml 5 bhej do")
    assert tool_results(turn, "confirm_order")[0]["error"] == "await_retailer_answer"
    assert agent.session.order.confirmed_order is None


def test_identity_gate_blocks_order_tools(store):                 # CS15
    agent = make_agent(store, "R064", [("", [("add_or_update_line", {"sku_id": "P001", "quantity": 5})]), ("Ji?", [])])
    agent.start()
    turn = agent.respond("hello?")                              # not a yes to the shop name: still unverified
    assert tool_results(turn, "add_or_update_line")[0]["error"] == "identity_not_verified"


def test_wrong_person_never_gets_history(store):                  # CS15
    agent = make_agent(store, "R064", [("Maaf kijiye.", [("verify_identity", {"status": "wrong_person"}),
                                                           ("end_call", {"outcome": "wrong_person"})])])
    agent.start()
    agent.respond("Nahi, yeh Mahalaxmi Agency nahi hai")
    assert "CALL BRIEF" not in agent.system_prompt()
    assert agent.session.outcome == "wrong_person"


def test_brief_enters_prompt_only_after_verification(store):
    agent = make_agent(store, "R064", [("", [("verify_identity", {"status": "confirmed"})]), ("Ji", [])])
    agent.start()
    assert "CALL BRIEF" not in agent.system_prompt()
    agent.respond("haan main hi hoon")
    assert "CALL BRIEF" in agent.system_prompt()


def test_model_cannot_skip_readback(store):                       # CS17
    agent = make_agent(store, "R064", [
        ("", [("verify_identity", {"status": "confirmed"}), ("add_or_update_line", {"sku_id": "P001", "quantity": 5}),
              ("confirm_order", {"retailer_utterance": "haan"})]),
        ("Pehle order padh deta hoon.", []),
    ])
    agent.start()
    turn = agent.respond("haan, Parachute 500 ml 5 bhej do")
    assert tool_results(turn, "confirm_order")[0]["error"] == "readback_required"
    assert agent.session.order.confirmed_order is None


def test_language_switch_keeps_cart(store):                       # CS05 / S1
    agent = make_agent(store, "R064", [
        ("", [("verify_identity", {"status": "confirmed"}), ("add_or_update_line", {"sku_id": "P006", "quantity": 10})]),
        ("Sure, continuing in English.", [("set_language", {"language": "English"})]),
    ])
    agent.start()
    agent.respond("haan, Saffola Gold 10")
    agent.respond("Can we continue in English?")
    assert agent.session.language == "English"
    assert agent.session.order.cart.lines["P006"].qty_units == 10


def test_busy_retailer_gets_callback_and_no_order(store):         # CS02 / S6
    agent = make_agent(store, "R064", [("Theek hai ji, 5 baje call karta hoon.", [
        ("schedule_callback", {"when_text": "after 5 PM", "reason": "busy"}), ("end_call", {"outcome": "callback"})])])
    agent.start()
    agent.respond("Abhi busy hoon, 5 baje ke baad call karna")
    rows = list(csv.DictReader((config.TASKS_DIR / "callbacks.csv").open()))
    assert rows[0]["callback_at"].startswith("2026-11-20T17:00")
    assert agent.session.order.confirmed_order is None and agent.session.outcome == "callback"


def test_complaint_creates_complaint_and_escalation(store):       # CS06 / S3
    agent = make_agent(store, "R064", [
        ("", [("verify_identity", {"status": "confirmed"}),
              ("log_complaint", {"category": "wrong_quantity", "details": "ordered 9, received 6", "reference": "P001"})]),
        ("Maaf kijiye, complaint darj kar li.", []),
    ])
    agent.start()
    agent.respond("Haan ji. Pichhli baar 9 ki jagah 6 hi aaye")
    assert (config.TASKS_DIR / "complaints.csv").exists() and (config.TASKS_DIR / "escalations.csv").exists()


def test_dnc_request_is_recorded(store):                          # CS16
    agent = make_agent(store, "R064", [("Theek hai ji.", [("set_do_not_call", {"reason": "asked"}),
                                                           ("end_call", {"outcome": "dnc"})])])
    agent.start()
    agent.respond("Dobara call mat karna")
    assert store.is_dnc("R064") and agent.session.outcome == "dnc"


def test_second_cross_sell_offer_is_refused(store):               # CS14
    agent = make_agent(store, "R064", [
        ("", [("verify_identity", {"status": "confirmed"}),
              ("record_offer", {"offer_type": "cross_sell", "sku_id": "P016", "response": "declined"}),
              ("record_offer", {"offer_type": "cross_sell", "sku_id": "P014", "response": "declined"})]),
        ("Koi baat nahi.", []),
    ])
    agent.start()
    turn = agent.respond("haan ji, par woh nahi chahiye")
    results = tool_results(turn, "record_offer")
    assert results[0]["ok"] and results[1]["error"] == "offer_limit_reached"


def test_bad_tool_arguments_do_not_crash(store):
    agent = make_agent(store, "R064", [("", [("check_inventory", {"wrong": 1}), ("nonexistent_tool", {})]), ("Ji", [])])
    agent.start()
    turn = agent.respond("hello?")
    assert turn.tool_trace[0]["result"]["error"] == "bad_arguments"
    assert turn.tool_trace[1]["result"]["error"] == "unknown_tool"


def test_hangup_mid_order_places_nothing(store):                  # CS21
    agent = make_agent(store, "R064", [("", [("verify_identity", {"status": "confirmed"}),
                                             ("add_or_update_line", {"sku_id": "P001", "quantity": 5})])])
    agent.start()
    agent.respond("haan, Parachute 500 ml 5 bhej do")
    snap = agent.hangup()
    assert snap["order_id"] is None and snap["outcome"] == "callback"


def test_provider_message_conversion():
    history = [
        {"role": "user", "content": "[Call connected]"},
        {"role": "assistant", "content": "Namaste", "tool_calls": []},
        {"role": "user", "content": "haan"},
        {"role": "assistant", "content": None,
         "tool_calls": [{"id": "call_1", "name": "verify_identity", "arguments": {"status": "confirmed"}}]},
        {"role": "tool", "tool_call_id": "call_1", "name": "verify_identity", "content": "{\"ok\": true}"},
        {"role": "user", "content": "aur?"},
    ]
    a = AnthropicLLM._to_anthropic(history)
    assert [m["role"] for m in a] == ["user", "assistant", "user", "assistant", "user"]   # alternating
    assert a[-1]["content"][0]["type"] == "tool_result" and a[-1]["content"][1]["type"] == "text"
    g = GroqLLM._to_openai("sys", history)
    assert g[0]["role"] == "system" and g[4]["tool_calls"][0]["function"]["name"] == "verify_identity"
    assert g[5] == {"role": "tool", "tool_call_id": "call_1", "content": "{\"ok\": true}"}
