"""Reliability checks: model failures, unit handling, language switching, reply checks and silence.

All tests use a scripted model (no API key).
"""
import pytest

from app import config
from app.agent import Agent
from app.language import (gendered, ASK_AGAIN_LINE, CLOSING_LINE, CONFIRM_ASK_LINE, GREETINGS, HOLDING_LINE, NO_RESPONSE_END_LINE,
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


# ------------------------------------------------------------------ box units and stock limits
def test_quantity_change_after_box_order_is_pieces(store):           # S4: quantity change after a box order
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


def test_box_unit_allowed_when_retailer_said_box(store):            # S5
    agent = make_agent(store, "R064", [
        ("", [("verify_identity", {"status": "confirmed"})]), ("Ji.", []),
        ("", [("add_or_update_line", {"sku_id": "P001", "quantity": 10, "unit": "box", "pieces_per_box": 2})]),
        ("Theek hai.", []),
    ])
    agent.start()
    agent.respond("haan")
    turn = agent.respond("Parachute 500 ml 10 box, ek box mein 2 piece")
    assert results(turn, "add_or_update_line")[0]["ok"]


def test_exceeds_stock_in_boxes_gives_box_numbers(store):           # box counts are computed in code
    from app.order_state import OrderSession
    order = OrderSession(store, "R064", "T1")               # D007 has 26 x P001
    res = order.add_or_update_line("P001", 15, "box", pieces_per_box=2)
    assert res["error"] == "exceeds_stock" and res["available"] == 26
    assert res["available_full_boxes"] == 13 and "13 full boxes" in res["message"]


# ------------------------------------------------------------------ language switching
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


def test_language_switch_is_recorded_without_the_model(store):     # S1
    agent = make_agent(store, "R064", [
        ("", [("verify_identity", {"status": "confirmed"}), ("add_or_update_line", {"sku_id": "P006", "quantity": 10})]),
        ("Sure, I have noted it.", []),        # the model forgets set_language
    ])
    agent.start()
    agent.respond("haan, Saffola Gold 10 bhej do")
    turn = agent.respond("Can we please continue in English now?")
    assert agent.session.language == "English" and turn.state["language"] == "English"
    assert agent.session.order.cart.lines["P006"].qty_units == 10


def test_every_data_language_has_fixed_lines(store):                 # every language in the data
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


# ------------------------------------------------------------------ LLM failures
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
    agent.respond("haan, Parachute 500 ml 5 bhej do")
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


def test_order_number_always_spoken_when_order_placed(store):     # model ends the call without any text
    agent = make_agent(store, "R064", [
        ("", [("verify_identity", {"status": "confirmed"}), ("add_or_update_line", {"sku_id": "P001", "quantity": 5})]),
        ("", [("get_order_summary", {})]),
        ("Parachute 500 ml 5 pieces, total 880. Confirm?", []),
        ("", [("confirm_order", {"retailer_utterance": "yes"}), ("end_call", {"outcome": "order_placed"})]),
    ])
    agent.start()
    agent.respond("haan, Parachute 500 ml 5 bhej do")
    turn = agent.respond("Yes, confirm it")
    ref = agent.session.order.confirmed_order["order_id"][-4:]
    assert ref in turn.text and turn.ended and turn.text.lower().count("dhanyavaad") == 1   # one goodbye only


# ------------------------------------------------------------------ replies claiming an order that does not exist
def _cart_ready(store, steps):
    agent = make_agent(store, "R064", [
        ("", [("verify_identity", {"status": "confirmed"}), ("add_or_update_line", {"sku_id": "P001", "quantity": 15})]),
        ("", [("get_order_summary", {})]),
        ("Parachute 500 ml 15 pieces, total 2,640. Confirm karoon?", []),
        *steps,
    ])
    agent.start()
    agent.respond("Haan ji, Parachute 500 ml 15 bhej do")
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
    # the plain "order ho gaya" in the call languages (found by the parallel-call load test)
    ("Order ho gaya ji. Dhanyavaad!", True),
    ("आपका ऑर्डर हो गया है।", True),
    ("तुमची ऑर्डर झाली आहे.", True),
    ("আপনার অর্ডার হয়ে গেছে।", True),
    ("તમારો ઓર્ડર થઈ ગયો છે.", True),
    ("మీ ఆర్డర్ అయింది.", True),
    ("ನಿಮ್ಮ ಆರ್ಡರ್ ಆಗಿದೆ.", True),
    ("ନିଜର ଅର୍ଡର ହୋଇଗଲା।", True),
    ("Kya order ho gaya?", False),
    ("Order ho gaya?", False),
    ("पिछली बार जो ऑर्डर हो गया था उसमें 5 कम आए", False),
    ("Order nahi hua abhi.", False),
    ("ऑर्डर झाली नाही.", False),
    ("Order mein Parachute add ho gaya, aur kuch?", False),
    ("আপনার অর্ডার কনফার্ম করব?", False),
])
def test_order_claim_detection(text, expected):
    assert claims_order_placed(text) is expected


def test_replies_are_speakable():
    from app.agent import speakable
    raw = "**Order Summary**:\n- Parachute Coconut Oil 500 ml – 12 pieces, ₹176 each\n\nTotal: ₹2,112. Yeh theek hai?Ji"
    assert speakable(raw) == ("Order Summary: Parachute Coconut Oil 500 ml – 12 pieces, ₹176 each Total: ₹2,112. "
                              "Yeh theek hai? Ji")
    assert speakable("Saffola Gold 1 litre - 10 pieces") == "Saffola Gold 1 litre - 10 pieces"   # mid-line dash kept


# ------------------------------------------------------------------ unclear speech (CS18)
def test_low_stt_confidence_is_flagged_to_the_model(store):
    agent = make_agent(store, "R064", [("Ji?", [])])
    agent.start()
    agent.respond("parachute paanch sau ke pandrah", stt_confidence=0.31)
    assert "speech recognition unsure" in agent.messages[-2]["content"]
    assert config.SIM_DATE


# ------------------------------------------------------------------ silence (CS22)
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
    assert turn.ended and s.outcome == "no_response" and turn.text == gendered(line(NO_RESPONSE_END_LINE, "Hindi"),
                                                                                agent.gender)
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


def test_hangup_after_wrong_person_records_wrong_person(store):   # outcome stays wrong_person
    agent = make_agent(store, "R064", [("Maaf kijiye, galat number.", [("verify_identity", {"status": "wrong_person"})])])
    agent.start()
    agent.respond("Yeh doosri dukaan hai")
    assert agent.hangup()["outcome"] == "wrong_person"


# ------------------------------------------------------------------ tool arguments as text; ending after an order
def test_tool_arguments_written_as_text_are_never_spoken(store):
    agent = _cart_ready(store, [
        ('{ "retailer_utterance": "हां यह सही है" }', []),                          # tool arguments emitted as text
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


# ------------------------------------------------------------------ read-back and offers detected from the reply text
def test_spoken_readback_counts_without_the_summary_tool(store):    # no summary tool call
    agent = make_agent(store, "R064", [
        ("", [("verify_identity", {"status": "confirmed"}), ("add_or_update_line", {"sku_id": "P018", "quantity": 2})]),
        ("तो आपका ऑर्डर: Nihar Naturals Coconut Oil 500 ml – 2 टुकड़े, कुल ₹296. क्या मैं इसे कन्फर्म कर दूँ?", []),
        ("", [("confirm_order", {"retailer_utterance": "हां जरूर"})]),
        ("Order 0001 ho gaya. Dhanyavaad!", []),
    ])
    agent.start()
    agent.respond("हाँ जी, निहार की दो चाहिए")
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
    agent.respond("haan, nihar 2 aur parachute 5")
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


# ------------------------------------------------------------------ rules the fallback model broke in the full run
def test_vague_amount_cannot_become_a_quantity(store):              # CS11
    agent = make_agent(store, "R064", [
        ("", [("verify_identity", {"status": "confirmed"})]), ("Ji.", []),
        ("", [("add_or_update_line", {"sku_id": "P001", "quantity": 19})]), ("Kitne pieces bhejoon?", []),
        ("", [("add_or_update_line", {"sku_id": "P001", "quantity": 15})]), ("15 kar diye.", []),
    ])
    agent.start()
    agent.respond("haan ji")
    turn = agent.respond("Parachute 500 ml pichhli baar se thoda zyada bhej dena")
    assert results(turn, "add_or_update_line")[0]["error"] == "needs_clarification"
    assert not agent.session.order.cart.lines
    agent.respond("15 bhej do")
    assert agent.session.order.cart.lines["P001"].qty_units == 15


@pytest.mark.parametrize("text,vague", [
    ("thoda zyada bhej dena", True), ("a few more than last time", True), ("थोड़ा ज़्यादा भेज देना", True),
    ("thoda zyada, 15 bhej do", False), ("jitna hai utna bhej do", False), ("ek darjan bhej do", False),
    ("दस भेज दो", False), ("haan bhej do", False),
])
def test_vague_detection(text, vague):
    from app.catalogue import vague_without_number
    assert vague_without_number(text) is vague


def test_low_confidence_turn_cannot_change_or_confirm_the_order(store):   # CS18
    agent = make_agent(store, "R064", [
        ("", [("verify_identity", {"status": "confirmed"})]), ("Ji.", []),
        ("", [("add_or_update_line", {"sku_id": "P001", "quantity": 10})]), ("Dobara bataiye?", []),
        ("", [("add_or_update_line", {"sku_id": "P001", "quantity": 15})]), ("15 note kiye.", []),
    ])
    agent.start()
    agent.respond("haan ji")
    turn = agent.respond("parachute paanch ... pandrah", stt_confidence=0.32)
    assert results(turn, "add_or_update_line")[0]["error"] == "unclear_speech"
    assert not agent.session.order.cart.lines
    agent.respond("Parachute 500 ml ke pandrah pieces", stt_confidence=0.94)
    assert agent.session.order.cart.lines["P001"].qty_units == 15


@pytest.mark.parametrize("said", ["Parachute 500 ml 10 box bhej do", "पैराशूट के 10 बॉक्स भेज दो"])
def test_boxes_never_become_pieces_silently(store, said):            # S4 / S5
    agent = make_agent(store, "R064", [
        ("", [("verify_identity", {"status": "confirmed"})]), ("Ji.", []),
        ("", [("add_or_update_line", {"sku_id": "P001", "quantity": 10, "unit": "piece"})]),
        ("Ek box mein kitne piece?", []),
        ("", [("add_or_update_line", {"sku_id": "P001", "quantity": 10, "unit": "box", "pieces_per_box": 2})]),
        ("20 pieces.", []),
    ])
    agent.start()
    agent.respond("haan ji")
    turn = agent.respond(said)
    assert results(turn, "add_or_update_line")[0]["error"] == "needs_clarification"
    assert not agent.session.order.cart.lines
    agent.respond("ek box mein 2 piece")
    assert agent.session.order.cart.lines["P001"].qty_units == 20


# ------------------------------------------------------------------ replies claiming an addition that did not happen (CS05)
def test_claimed_addition_is_corrected_into_a_real_one(store):
    agent = make_agent(store, "R064", [
        ("", [("verify_identity", {"status": "confirmed"}), ("add_or_update_line", {"sku_id": "P001", "quantity": 10})]),
        ("Okay, I have added 5 pieces of Saffola Gold 1 litre to your order.", []),           # no tool call
        ("", [("add_or_update_line", {"sku_id": "P006", "quantity": 5})]),                     # after the correction
        ("Saffola Gold 1 litre, 5 pieces added.", []),
    ])
    agent.start()
    turn = agent.respond("Yes, Parachute 500 ml 10, and please also add 5 Saffola Gold 1 litre")
    assert agent.session.order.cart.lines["P006"].qty_units == 5
    assert "Saffola Gold 1 litre, 5 pieces added." in turn.text


def test_repeated_false_addition_asks_the_retailer_again(store):
    agent = make_agent(store, "R064", [
        ("", [("verify_identity", {"status": "confirmed"})]),
        ("Maine Saffola Gold 1 litre ke 5 jod diye.", []),
        ("Ji, Saffola Gold 1 litre 5 add kar diye.", []),
    ])
    agent.start()
    turn = agent.respond("Saffola Gold 1 litre 5 bhej do")
    assert turn.text == line(ASK_AGAIN_LINE, "Hindi") and not agent.session.order.cart.lines


def test_suggestion_of_a_new_product_is_not_a_false_addition(store):
    llm = ScriptedLLM([
        ("", [("verify_identity", {"status": "confirmed"}), ("add_or_update_line", {"sku_id": "P001", "quantity": 10})]),
        ("I have added Parachute 500 ml, 10 pieces. Would you also like Saffola Gold 1 litre?", []),
    ])
    agent = Agent("R064", llm=llm, store=store, fallback_llm=None)
    agent.start()
    turn = agent.respond("Haan, Parachute 500 ml 10 bhej do")
    assert llm.calls == 2 and "Would you also like Saffola Gold 1 litre?" in turn.text


# ------------------------------------------------------------------ complaints are always recorded (CS06)
CS06 = "Pichhli baar Parachute 500 ml 9 manga tha, sirf 6 aaye. Yeh theek nahi hai"


def test_unlogged_complaint_is_corrected(store):
    agent = make_agent(store, "R064", [
        ("", [("verify_identity", {"status": "confirmed"})]), ("Ji, boliye.", []),
        ("Maaf kijiye, is baar 10 bhej dete hain?", []),                                         # pushes an order
        ("", [("log_complaint", {"category": "wrong_quantity", "details": "9 ordered, 6 received"})]),
        ("Maaf kijiye, shikayat darj ho gayi. Aaj ka order bhi lenge?", []),
    ])
    agent.start()
    agent.respond("haan ji")
    turn = agent.respond(CS06)
    kinds = [t["kind"] for t in agent.session.tasks]
    assert "complaint" in kinds and "escalation" in kinds and "10 bhej dete" not in turn.text


def test_complaint_is_logged_by_code_if_the_model_never_does(store):
    agent = make_agent(store, "R064", [
        ("", [("verify_identity", {"status": "confirmed"})]), ("Ji, boliye.", []),
        ("Maaf kijiye, is baar 10 bhej dete hain?", []), ("Theek hai, 10 bhej doon?", []),
    ])
    agent.start()
    agent.respond("haan ji")
    turn = agent.respond(CS06)
    complaint = next(t for t in agent.session.tasks if t["kind"] == "complaint")
    assert complaint["category"] == "wrong_quantity" and complaint["task_id"] in turn.text


@pytest.mark.parametrize("text,category", [
    (CS06, "wrong_quantity"),
    ("Pichhli baar galat maal aaya tha, Parachute ki jagah Nihar bhej diya", "wrong_product"),
    ("do bottle tooti hui thi", "damaged"),
    ("पिछली बार सिर्फ 6 आए थे", "wrong_quantity"),
    ("order abhi tak nahi aaya", "delivery_delay"),
    ("Nahi, yeh galat number hai", None),
    ("mujhe samajh nahi aaya, dobara boliye", None),
    ("Abhi stock full hai. Waise Dabur wale 20 percent scheme de rahe hain", None),
    ("Nahi, 10 nahi, 15 kar do", None),
])
def test_complaint_detection(text, category):
    from app.language import complaint_category
    assert complaint_category(text) == category


def test_second_groq_key_extends_the_fallback_chain(monkeypatch):
    from app import llm
    monkeypatch.setattr(config, "LLM_PROVIDER", "groq")
    monkeypatch.setattr(config, "LLM_MODEL", "")
    monkeypatch.setattr(config, "GROQ_KEYS", ["k1", "k2"])
    monkeypatch.setattr(config, "LLM_FALLBACK_CHAIN", "groq:qwen/qwen3.8-27b,groq:openai/gpt-oss-20b")
    chain = [(m.provider, m.model) for m in llm.make_fallback_chain()]
    assert chain == [("groq#2", "openai/gpt-oss-120b"),               # primary model on the second key first
                     ("groq", "qwen/qwen3.8-27b"), ("groq#2", "qwen/qwen3.8-27b"),
                     ("groq", "openai/gpt-oss-20b"), ("groq#2", "openai/gpt-oss-20b")]


def test_extra_gemini_keys_extend_the_fallback_chain(monkeypatch):
    from app import llm
    monkeypatch.setattr(config, "LLM_PROVIDER", "groq")
    monkeypatch.setattr(config, "GROQ_KEYS", ["k1"])
    monkeypatch.setattr(config, "GEMINI_KEYS", ["g1", "g2", "g3"])
    monkeypatch.setattr(config, "LLM_FALLBACK_CHAIN", "groq:openai/gpt-oss-20b,gemini:gemini-3.5-flash-lite")
    chain = [m.provider for m in llm.make_fallback_chain()]
    assert chain == ["groq", "gemini", "gemini#2", "gemini#3"]


# ------------------------------------------------------------------ native-script safety words, WhatsApp summary
@pytest.mark.parametrize("utterance,negative", [
    ("नहीं, अभी नहीं", True), ("रुको, गलत है", True), ("இல்லை, வேண்டாம்", True),
    ("ના, હમણાં નહીં", True), ("नको, थांबा", True), ("हाँ, कन्फर्म कर दो", False), ("ஆமாம், உறுதி செய்யுங்க", False),
])
def test_negative_words_in_indian_scripts(utterance, negative):
    from app.order_state import is_negative
    assert is_negative(utterance) is negative


def test_devanagari_no_blocks_confirmation(store):
    from app.order_state import OrderSession
    order = OrderSession(store, "R064", "T1")
    order.add_or_update_line("P001", 5)
    order.summary()
    order.retailer_turns += 1
    assert order.confirm("नहीं, अभी नहीं")["error"] == "no_explicit_yes"


def test_confirmed_order_gets_a_whatsapp_summary(store):
    agent = _cart_ready(store, [("", [("confirm_order", {"retailer_utterance": "haan"})]), ("Order ho gaya.", [])])
    agent.respond("haan confirm")
    order = agent.session.order.confirmed_order
    note = order["notification"]
    assert note["channel"] == "whatsapp" and note["status"] == "SIMULATED"
    assert order["order_id"] in note["text"] and "Rs 2,640" in note["text"]
    assert (config.MESSAGES_DIR / f"{order['order_id']}.txt").exists()


@pytest.mark.parametrize("text,category", [
    ("போன தடவை குறைவாக வந்தது", "wrong_quantity"), ("मागच्या वेळी कमी आले", "wrong_quantity"),
    ("ગયા વખતે ખોટો માલ આવ્યો", "wrong_product"), ("எனக்கு ஒரு புகார் இருக்கு", "other"),
    ("ஆமாம், பத்து அனுப்புங்க", None), ("હા, દસ મોકલો", None),
])
def test_regional_complaint_detection(text, category):
    from app.language import complaint_category
    assert complaint_category(text) == category
