"""Guards for the fixes found in the live smoke test of 2026-12-08 (tracker items G04-G07, G10, G21).

All scripted: no API key, no tokens.
"""
import pytest

from app import config
from app.agent import Agent
from app.language import (CLOSING_LINE, CONFIRM_ASK_LINE, GREETINGS, HOLDING_LINE, NO_RESPONSE_END_LINE,
                          REPROMPT_LINE, claims_order_placed, detect_switch, line)
from app.llm import LLMError, ScriptedLLM


def make_agent(store, rid, steps, fallback=None):
    return Agent(rid, llm=ScriptedLLM(steps), store=store, fallback_llm=fallback)


def results(turn, name):
    return [t["result"] for t in turn.tool_trace if t["tool"] == name]


class FailingLLM:
    """Raises a given LLMError on every call."""
    provider, model = "fake", "fail"

    def __init__(self, kind="rate_limit"):
        self.kind = kind

    def chat(self, *a, **k):
        raise LLMError(self.kind, f"simulated {self.kind}")


class FailAfter(ScriptedLLM):
    """Scripted for the first n calls, then fails."""

    def __init__(self, steps, n):
        super().__init__(steps)
        self.n = n

    def chat(self, *a, **k):
        if self.calls >= self.n:
            raise LLMError("bad_request", "Groq bad request: tool call validation failed")
        return super().chat(*a, **k)


# ------------------------------------------------------------------ G05 / G07: box unit and stock maths
def test_quantity_change_after_box_order_is_pieces(store):           # surprise S4 as seen live
    agent = make_agent(store, "R064", [
        ("", [("verify_identity", {"status": "confirmed"})]), ("Ji, boliye.", []),
        ("Ek box mein kitne pieces?", []),
        ("", [("add_or_update_line", {"sku_id": "P001", "quantity": 10, "unit": "box", "pieces_per_box": 2})]),
        ("20 pieces note kiye.", []),
        ("Theek hai.", []),
        # the model wrongly reuses the box unit for "15 kar do" -> refused; then it uses pieces
        ("", [("add_or_update_line", {"sku_id": "P001", "quantity": 15, "unit": "box", "pieces_per_box": 2})]),
        ("", [("add_or_update_line", {"sku_id": "P001", "quantity": 15, "unit": "piece"})]),
        ("15 pieces kar diye.", []),
    ])
    agent.start()
    agent.respond("Haan ji main hi hoon")
    agent.respond("Parachute 500 ml ke 10 box bhej do")
    agent.respond("Ek box mein 2 piece")
    assert agent.session.order.cart.lines["P001"].qty_units == 20
    agent.respond("Aur kuch nahi abhi")
    turn = agent.respond("Parachute 500 ml 20 nahi, 15 kar do")
    first, second = results(turn, "add_or_update_line")
    assert first["error"] == "unit_not_said"
    assert second["ok"] and agent.session.order.cart.lines["P001"].qty_units == 15


def test_box_unit_allowed_when_retailer_said_box(store):            # surprise S5
    agent = make_agent(store, "R064", [
        ("", [("verify_identity", {"status": "confirmed"})]), ("Ji.", []),
        ("", [("add_or_update_line", {"sku_id": "P001", "quantity": 10, "unit": "box", "pieces_per_box": 2})]),
        ("Theek hai.", []),
    ])
    agent.start()
    agent.respond("haan")
    turn = agent.respond("10 box, ek box mein 2 piece")
    assert results(turn, "add_or_update_line")[0]["ok"]


def test_exceeds_stock_in_boxes_gives_box_numbers(store):           # G07: code does the maths, not the LLM
    from app.order_state import OrderSession
    order = OrderSession(store, "R064", "T1")               # D007 has 26 x P001
    res = order.add_or_update_line("P001", 15, "box", pieces_per_box=2)
    assert res["error"] == "exceeds_stock" and res["available"] == 26
    assert res["available_full_boxes"] == 13 and "13 full boxes" in res["message"]


# ------------------------------------------------------------------ G06: language switch
@pytest.mark.parametrize("text,current,home,expected", [
    ("Actually let's continue in English. That's all.", "Hindi", "Hindi", "English"),
    ("English mein baat karo", "Hindi", "Hindi", "English"),
    ("Can you send me ten pieces please", "Hindi", "Hindi", "English"),
    ("Yes, confirm it", "Hindi", "Hindi", None),                     # too short to be a switch
    ("Haan theek hai, 10 bhej do", "Hindi", "Hindi", None),
    ("Haan ji, Hindi mein boliye", "English", "Hindi", "Hindi"),
    ("haan theek hai bhej do", "English", "Hindi", "Hindi"),
    ("சரி, பத்து அனுப்புங்க", "English", "Tamil", "Tamil"),
    ("हो, दहा पाठवा", "Hindi", "Marathi", "Marathi"),
    ("ok order send karo", "Hindi", "Hindi", None),                  # Hinglish with English nouns
    ("इंग्लिश में बात करते हैं", "Hindi", "Hindi", "English"),          # Chrome hi-IN transcription
    ("हाँ ठीक है भेज दो", "Hindi", "Hindi", None),
])
def test_detect_switch(text, current, home, expected):
    assert detect_switch(text, current, home) == expected


def test_language_switch_is_recorded_without_the_model(store):     # surprise S1
    agent = make_agent(store, "R064", [
        ("", [("verify_identity", {"status": "confirmed"}), ("add_or_update_line", {"sku_id": "P006", "quantity": 10})]),
        ("Sure, I have noted it.", []),        # the model forgets set_language
    ])
    agent.start()
    agent.respond("haan, Saffola Gold 10 bhej do")
    turn = agent.respond("Can we please continue in English now?")
    assert agent.session.language == "English" and turn.state["language"] == "English"
    assert agent.session.order.cart.lines["P006"].qty_units == 10


def test_every_data_language_has_fixed_lines(store):                 # G10
    langs = {r["language"] for r in store.retailers.values()}
    for lang in langs:
        assert lang in GREETINGS and lang in HOLDING_LINE and lang in CLOSING_LINE, lang


def test_regional_retailer_greeted_without_llm(store):
    tamil = next(rid for rid, r in store.retailers.items() if r["language"] == "Tamil" and not store.is_dnc(rid))
    gujarati = next(rid for rid, r in store.retailers.items() if r["language"] == "Gujarati" and not store.is_dnc(rid))
    for rid in (tamil, gujarati):
        llm = ScriptedLLM([])
        agent = Agent(rid, llm=llm, store=store, fallback_llm=None)
        turn = agent.start()
        assert store.retailer(rid)["name"] in turn.text and llm.calls == 0


# ------------------------------------------------------------------ G04: LLM failures
def test_bad_request_falls_back_to_next_model(store):
    backup = ScriptedLLM([("", [("verify_identity", {"status": "confirmed"})]), ("Ji, boliye.", [])])
    agent = Agent("R064", llm=FailingLLM("bad_request"), store=store, fallback_llm=[backup])
    agent.start()
    turn = agent.respond("haan main hi hoon")
    assert turn.text == "Ji, boliye." and turn.error is None and agent.session.identity == "confirmed"


def test_failure_after_text_does_not_append_holding_line(store):
    llm = FailAfter([("Ji, kitne pieces bhejoon?", [("verify_identity", {"status": "confirmed"})])], n=1)
    agent = Agent("R064", llm=llm, store=store, fallback_llm=None)
    agent.start()
    turn = agent.respond("haan")
    assert turn.text == "Ji, kitne pieces bhejoon?" and turn.error


def test_failure_after_order_placed_says_order_line(store):
    llm = FailAfter([
        ("", [("verify_identity", {"status": "confirmed"}), ("add_or_update_line", {"sku_id": "P001", "quantity": 5})]),
        ("", [("get_order_summary", {})]),
        ("Parachute 500 ml 5 pieces, total 880. Confirm?", []),
        ("", [("confirm_order", {"retailer_utterance": "haan"})]),
    ], n=4)
    agent = Agent("R064", llm=llm, store=store, fallback_llm=None)
    agent.start()
    agent.respond("haan 5 bhej do")
    turn = agent.respond("haan confirm")
    assert agent.session.order.confirmed_order
    assert "confirm ho gaya" in turn.text and "dobara" not in turn.text


def test_all_models_down_gives_holding_line(store):
    agent = Agent("R064", llm=FailingLLM(), store=store, fallback_llm=[FailingLLM("connection")])
    agent.start()
    turn = agent.respond("haan")
    assert turn.text == line(HOLDING_LINE, "Hindi") and turn.error


def test_auth_error_is_not_hidden(store):
    agent = Agent("R064", llm=FailingLLM("auth"), store=store, fallback_llm=None)
    agent.start()
    with pytest.raises(LLMError):
        agent.respond("haan")


def test_order_number_always_spoken_when_order_placed(store):     # seen live: model ended with no text
    agent = make_agent(store, "R064", [
        ("", [("verify_identity", {"status": "confirmed"}), ("add_or_update_line", {"sku_id": "P001", "quantity": 5})]),
        ("", [("get_order_summary", {})]),
        ("Parachute 500 ml 5 pieces, total 880. Confirm?", []),
        ("", [("confirm_order", {"retailer_utterance": "yes"}), ("end_call", {"outcome": "order_placed"})]),
    ])
    agent.start()
    agent.respond("haan 5 bhej do")
    turn = agent.respond("Yes, confirm it")
    ref = agent.session.order.confirmed_order["order_id"][-4:]
    assert ref in turn.text and turn.ended and turn.text.lower().count("dhanyavaad") == 1   # one goodbye only


# ------------------------------------------------------------------ G25: invented order confirmation (seen live, S4)
def _cart_ready(store, steps):
    agent = make_agent(store, "R064", [
        ("", [("verify_identity", {"status": "confirmed"}), ("add_or_update_line", {"sku_id": "P001", "quantity": 15})]),
        ("", [("get_order_summary", {})]),
        ("Parachute 500 ml 15 pieces, total 2,640. Confirm karoon?", []),
        *steps,
    ])
    agent.start()
    agent.respond("15 bhej do")
    return agent


def test_invented_confirmation_is_corrected_into_a_real_order(store):
    agent = _cart_ready(store, [
        ("**Order confirmed!** Aapka order number **MO-20231120-001** hai.", [("end_call", {"outcome": "order_placed"})]),
        ("", [("confirm_order", {"retailer_utterance": "haan confirm"})]),          # after the correction
        ("Order number confirm ho gaya ji.", []),
    ])
    turn = agent.respond("Haan confirm")
    order = agent.session.order.confirmed_order
    assert order and order["order_id"][-4:] in turn.text
    assert "MO-20231120" not in turn.text


def test_repeated_invented_confirmation_becomes_a_safe_question(store):
    agent = _cart_ready(store, [
        ("Order confirmed! Order number ORD-9999.", [("end_call", {"outcome": "order_placed"})]),
        ("Aapka order place ho gaya hai.", []),
    ])
    turn = agent.respond("Haan confirm")
    s = agent.session
    assert s.order.confirmed_order is None and not s.ended and s.outcome is None
    assert turn.text == line(CONFIRM_ASK_LINE, "Hindi")


def test_end_call_cannot_record_an_order_that_does_not_exist(store):
    agent = _cart_ready(store, [("Theek hai ji.", [("end_call", {"outcome": "order_placed"})])])
    agent.respond("chalo baad mein")
    assert agent.session.outcome == "callback" and agent.session.order.confirmed_order is None


@pytest.mark.parametrize("text,expected", [
    ("**Order confirmed!** Aapka order number **MO-20231120-001** hai.", True),
    ("Aapka order successfully capture ho gaya hai", True),
    ("Your order has been placed.", True),
    ("आपका ऑर्डर कन्फर्म हो गया है", True),
    ("Kya main ye order place kar doon?", False),
    ("Aapke order mein 15 pieces hain, total 2640. Confirm kar dijiye?", False),
    ("Once your order is confirmed you will get a WhatsApp summary.", False),
    ("Parachute 500 ml 15 pieces, total Rs 2640.", False),
])
def test_order_claim_detection(text, expected):
    assert claims_order_placed(text) is expected


def test_replies_are_speakable():
    from app.agent import speakable
    raw = "**Order Summary**:\n- Parachute Coconut Oil 500 ml – 12 pieces, ₹176 each\n\nTotal: ₹2,112. Yeh theek hai?Ji"
    assert speakable(raw) == ("Order Summary: Parachute Coconut Oil 500 ml – 12 pieces, ₹176 each Total: ₹2,112. "
                              "Yeh theek hai? Ji")
    assert speakable("Saffola Gold 1 litre - 10 pieces") == "Saffola Gold 1 litre - 10 pieces"   # mid-line dash kept


# ------------------------------------------------------------------ G21: unclear speech (CS18)
def test_low_stt_confidence_is_flagged_to_the_model(store):
    agent = make_agent(store, "R064", [("Ji?", [])])
    agent.start()
    agent.respond("parachute paanch sau ke pandrah", stt_confidence=0.31)
    assert "speech recognition unsure" in agent.messages[-2]["content"]
    assert config.SIM_DATE  # config import used


# ------------------------------------------------------------------ CS22: silence handled in code (seen live in the browser)
def test_first_silence_reprompts_without_llm_and_never_ends(store):
    llm = ScriptedLLM([("Dhanyavaad.", [("end_call", {"outcome": "no_response"})])])   # model would hang up
    agent = Agent("R064", llm=llm, store=store, fallback_llm=None)
    agent.start()
    turn = agent.respond("")
    assert turn.text == line(REPROMPT_LINE, "Hindi") and not turn.ended and llm.calls == 0


def test_second_silence_ends_call_with_retry(store):
    agent = make_agent(store, "R064", [])
    agent.start()
    agent.respond("")
    turn = agent.respond("  ")
    s = agent.session
    assert turn.ended and s.outcome == "no_response" and turn.text == line(NO_RESPONSE_END_LINE, "Hindi")
    assert [t["kind"] for t in s.tasks] == ["callback"] and s.tasks[0]["callback_at"].startswith("2026-11-20T10:55")


def test_speech_between_silences_resets_the_count(store):
    agent = make_agent(store, "R064", [("Ji, boliye.", [])])
    agent.start()
    agent.respond("")
    agent.respond("haan ji")
    turn = agent.respond("")
    assert not turn.ended and turn.text == line(REPROMPT_LINE, "Hindi")


def test_voice_calls_use_devanagari_fixed_lines(store):
    agent = Agent("R064", llm=ScriptedLLM([]), store=store, fallback_llm=None, hindi_script="devanagari")
    assert "नमस्ते" in agent.start().text
    assert agent.respond("").text == line(REPROMPT_LINE, "Hindi", "devanagari")


def test_hangup_after_wrong_person_records_wrong_person(store):   # seen live: was recorded as no_response
    agent = make_agent(store, "R064", [("Maaf kijiye, galat number.", [("verify_identity", {"status": "wrong_person"})])])
    agent.start()
    agent.respond("Yeh doosri dukaan hai")
    assert agent.hangup()["outcome"] == "wrong_person"


# ------------------------------------------------------------------ seen in the first full voice call (Chrome)
def test_tool_arguments_written_as_text_are_never_spoken(store):
    agent = _cart_ready(store, [
        ('{ "retailer_utterance": "हां यह सही है" }', []),                          # gpt-oss did this live
        ("", [("confirm_order", {"retailer_utterance": "हां यह सही है"})]),          # after the correction
        ("Order ho gaya ji.", []),
    ])
    turn = agent.respond("हां यह सही है")
    assert "{" not in turn.text and "retailer_utterance" not in turn.text
    assert agent.session.order.confirmed_order is not None


def test_json_twice_falls_back_to_a_holding_line(store):
    agent = _cart_ready(store, [('{"retailer_utterance": "haan"}', []), ('{"sku_id": "P001"}', [])])
    turn = agent.respond("haan")
    assert turn.text == line(HOLDING_LINE, "Hindi") and agent.session.order.confirmed_order is None


def test_call_ends_after_order_unless_agent_asked_something(store):
    agent = _cart_ready(store, [
        ("", [("confirm_order", {"retailer_utterance": "haan"})]),
        ("Order 0001 confirm ho gaya. Dhanyavaad, aapka din shubh rahe.", []),       # goodbye, but no end_call
    ])
    turn = agent.respond("haan confirm")
    assert turn.ended and agent.session.outcome == "order_placed"
    assert turn.text.lower().count("dhanyavaad") == 1


def test_call_stays_open_if_agent_asks_after_order(store):
    agent = _cart_ready(store, [
        ("", [("confirm_order", {"retailer_utterance": "haan"})]),
        ("Order 0001 confirm ho gaya. Kuch aur chahiye?", []),
    ])
    turn = agent.respond("haan confirm")
    assert not turn.ended and agent.session.order.confirmed_order


# ------------------------------------------------------------------ read-back and offers verified from what was SAID
def test_spoken_readback_counts_without_the_summary_tool(store):    # seen live: one extra "is this right?"
    agent = make_agent(store, "R064", [
        ("", [("verify_identity", {"status": "confirmed"}), ("add_or_update_line", {"sku_id": "P018", "quantity": 2})]),
        ("तो आपका ऑर्डर: Nihar Naturals Coconut Oil 500 ml – 2 टुकड़े, कुल ₹296. क्या मैं इसे कन्फर्म कर दूँ?", []),
        ("", [("confirm_order", {"retailer_utterance": "हां जरूर"})]),
        ("Order 0001 ho gaya. Dhanyavaad!", []),
    ])
    agent.start()
    agent.respond("निहार की दो चाहिए")
    assert agent.session.snapshot()["readback_current"]
    agent.respond("हां जरूर")
    assert agent.session.order.confirmed_order["total_value_inr"] == 296


def test_partial_readback_is_not_a_readback(store):
    agent = make_agent(store, "R064", [
        ("", [("verify_identity", {"status": "confirmed"}), ("add_or_update_line", {"sku_id": "P018", "quantity": 2}),
              ("add_or_update_line", {"sku_id": "P001", "quantity": 5})]),
        ("Nihar 500 ml 2 pieces, total ₹1176. Confirm?", []),          # Parachute line missing
        ("", [("confirm_order", {"retailer_utterance": "haan"})]), ("Ji?", []),
    ])
    agent.start()
    agent.respond("nihar 2 aur parachute 5")
    turn = agent.respond("haan")
    assert results(turn, "confirm_order")[0]["error"] == "readback_required"


def test_spoken_cross_sell_is_counted_and_limits_a_second_one(store):
    agent = make_agent(store, "R064", [
        ("", [("verify_identity", {"status": "confirmed"})]),
        ("Ek naya product: Parachute Hair Cream 100 g ke 4 trial pack lenge?", []),   # brief cross-sell, no tool
        ("", [("record_offer", {"offer_type": "cross_sell", "sku_id": "P014", "response": "declined"})]),
        ("Koi baat nahi.", []),
    ])
    agent.start()
    agent.respond("haan boliye")
    assert agent.session.offers["cross_sell"] == 1 and (config.TASKS_DIR / "offers.csv").exists()
    turn = agent.respond("nahi chahiye")
    assert results(turn, "record_offer")[0]["error"] == "offer_limit_reached"
