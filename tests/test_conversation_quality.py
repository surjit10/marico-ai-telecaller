"""Conversation quality: findings from a live Hindi voice call (R064, 9 Dec).

Counter-offers count as consent, a smaller quantity than asked needs a yes, bracketed asides are not spoken,
one question per turn, and the persona's verb forms match the voice's gender. Scripted model, no API key.
"""
from app.agent import Agent, speakable
from app.language import gendered, one_question, polite_address
from app.llm import ScriptedLLM


def make_agent(store, rid, steps, **kw):
    return Agent(rid, llm=ScriptedLLM(steps), store=store, fallback_llm=None, **kw)


def results(turn, name):
    return [t["result"] for t in turn.tool_trace if t["tool"] == name]


OFFER = "क्या आप इस बार Parachute Coconut Oil 500 ml के 19 पीस लेना चाहेंगे?"


def test_no_with_another_number_is_a_counter_offer(store):
    agent = make_agent(store, "R064", [
        ("", [("verify_identity", {"status": "confirmed"})]), (OFFER, []),
        ("", [("add_or_update_line", {"sku_id": "P001", "quantity": 10, "source": "replenishment"})]), ("ठीक है जी।", []),
    ])
    agent.start()
    agent.respond("हाँ जी")
    turn = agent.respond("मैं नहीं मैं 10 पीस देना चाहता हूं")
    assert results(turn, "add_or_update_line")[0]["ok"]
    assert agent.session.order.cart.lines["P001"].qty_units == 10


def test_no_with_a_number_that_refuses_is_still_a_no(store):
    agent = make_agent(store, "R064", [
        ("", [("verify_identity", {"status": "confirmed"})]), (OFFER, []),
        ("", [("add_or_update_line", {"sku_id": "P001", "quantity": 10})]), ("Theek hai.", []),
    ])
    agent.start()
    agent.respond("हाँ जी")
    turn = agent.respond("नहीं, 10 भी नहीं चाहिए")
    assert results(turn, "add_or_update_line")[0]["error"] == "needs_retailer_consent"
    assert not agent.session.order.cart.lines


def test_fewer_than_asked_needs_a_yes_first(store):
    agent = make_agent(store, "R064", [
        ("", [("verify_identity", {"status": "confirmed"})]), ("Ji, bataiye kya bhejna hai?", []),
        ("", [("add_or_update_line", {"sku_id": "P006", "quantity": 19})]),
        ("Saffola Gold 1 litre ke sirf 19 piece stock mein hain. 19 bhej doon?", []),
    ])
    agent.start()
    agent.respond("हाँ जी")
    turn = agent.respond("सफोला गोल्ड 1 लीटर के 20 लेना चाहता हूं")
    res = results(turn, "add_or_update_line")[0]
    assert res["error"] == "needs_retailer_consent" and "20" in res["message"]
    assert "P006" not in agent.session.order.cart.lines


def test_exact_quantity_with_pack_size_is_added(store):
    agent = make_agent(store, "R064", [
        ("", [("verify_identity", {"status": "confirmed"}),
              ("add_or_update_line", {"sku_id": "P006", "quantity": 15})]), ("Note kar liya ji.", []),
    ])
    agent.start()
    agent.respond("हाँ जी, सफोला गोल्ड 1 लीटर के 15 भेज दो")
    assert agent.session.order.cart.lines["P006"].qty_units == 15


def test_bracketed_asides_are_not_spoken():
    assert speakable("Kaunsa product chahiye? (उदाहरण: Parachute Coconut Oil 500 ml)") == "Kaunsa product chahiye?"
    assert speakable("Ji, bataiye. (रुकी हुई कॉल)") == "Ji, bataiye."


def test_only_the_latest_question_is_asked(store):
    agent = make_agent(store, "R064", [
        ("", [("verify_identity", {"status": "confirmed"}), ("add_or_update_line", {"sku_id": "P001", "quantity": 10})]),
        ("Parachute 500 ml note kar liya. Kuch aur chahiye?", [("get_order_summary", {})]),
        ("Toh Parachute 500 ml 10, total 1,760 rupaye. Confirm kar doon?", []),
    ])
    agent.start()
    turn = agent.respond("haan ji, Parachute 500 ml 10 bhej do")
    assert turn.text.count("?") == 1 and turn.text.endswith("Confirm kar doon?")
    assert "note kar liya" in turn.text


def test_persona_matches_the_voice_gender(store):
    female = make_agent(store, "R064", [], hindi_script="devanagari", agent_gender="female")
    male = make_agent(store, "R064", [], hindi_script="devanagari", agent_gender="male")
    assert "बोल रही हूँ" in female.start().text and female.agent_name != male.agent_name
    assert "बोल रहा हूँ" in male.start().text
    assert "You are a woman." in female.system_prompt() and "You are a man." in male.system_prompt()
    assert gendered("Main baad mein call karta hoon.", "female") == "Main baad mein call karti hoon."


# ------------------------------------------------------------------ second live call (CALL-480f374a)
def test_model_replies_use_the_personas_own_verb_forms(store):
    agent = make_agent(store, "R064", [("धन्यवाद, आपका ऑर्डर कन्फ़र्म है। विवरण व्हाट्सएप पर भेज रहा हूँ।", [])],
                       hindi_script="devanagari", agent_gender="female")
    agent.start()
    assert "भेज रही हूँ" in agent.respond("ठीक है").text
    assert gendered("मैं भेज रही हूँ, बाद में करूँगी।", "male") == "मैं भेज रहा हूँ, बाद में करूँगा।"
    assert gendered("मैं ही हूँ।", "female") == "मैं ही हूँ।"


def test_retailer_is_never_addressed_in_feminine_forms(store):
    agent = make_agent(store, "R064", [
        ("", [("verify_identity", {"status": "confirmed"})]),
        ("क्या आप दो मिनट दे सकती हैं, मैं आज आपका स्टॉक अपडेट कर देती हूँ?", []),
    ], hindi_script="devanagari", agent_gender="female")
    agent.start()
    text = agent.respond("हाँ जी").text
    assert "आप दो मिनट दे सकते हैं" in text and "कर देती हूँ" in text
    assert polite_address("ये चीज़ें अच्छी चल रही हैं।") == "ये चीज़ें अच्छी चल रही हैं।"   # not about the retailer


def test_a_reply_asks_only_its_last_question():
    garbled = ("Nihar 500 ml 9 पीस हो गए। अभी अभी अपने स्टॉक में कोई बड़ा बड़ा ब़े बि? "
               "क्या आप Saffola Gold 1 लीटर के 10 पीस जोड़ना चाहेंगे?")
    assert one_question(garbled) == "Nihar 500 ml 9 पीस हो गए। क्या आप Saffola Gold 1 लीटर के 10 पीस जोड़ना चाहेंगे?"
    assert one_question("Ji, theek hai. Kuch aur chahiye?") == "Ji, theek hai. Kuch aur chahiye?"


# ------------------------------------------------------------------ suggested quantities come from the Brief
def suggestion_turn(store, reply, retailer="हाँ जी"):
    agent = make_agent(store, "R064", [("", [("verify_identity", {"status": "confirmed"})]), (reply, [])],
                       hindi_script="devanagari")
    agent.start()
    return agent.respond(retailer).text


def test_an_invented_suggested_quantity_is_replaced_by_the_briefs(store):
    # R064's Brief suggests 10 Saffola Gold 1 litre; the model said 2
    text = suggestion_turn(store, "क्या आप Saffola Gold 1 लीटर के 2 पीस लेना चाहेंगे?")
    assert "के 10 पीस" in text and "2 पीस" not in text
    # cross-sell: the trial quantity (4 Parachute Hair Cream 100 g)
    assert "के 4 पीस" in suggestion_turn(store, "Parachute Hair Cream 100 g के 6 पीस ट्रायल के लिए ले लेंगे?")


def test_brief_history_stock_and_retailer_numbers_are_kept(store):
    history = "पिछली बार 9 पीस लिए थे, इस बार Parachute Coconut Oil 500 ml के 10 पीस भेज दूँ?"
    assert suggestion_turn(store, history) == history
    short = "Saffola Gold 1 लीटर के 19 पीस ही स्टॉक में हैं, 19 पीस ले लेंगे?"
    assert suggestion_turn(store, short) == short
    own = "Saffola Gold 1 लीटर के 3 पीस, ठीक है?"
    assert suggestion_turn(store, own, retailer="हाँ जी, Saffola 1 लीटर के 3 पीस भेजो") == own


# ------------------------------------------------------------------ identity in code (live run 20261209-111604)
def test_a_clear_yes_confirms_identity_even_if_the_model_skips_the_tool(store):
    # a fallback model answered without calling verify_identity and the call looped on "is this <shop>?"
    agent = make_agent(store, "R064", [("Kya aap do minute de sakte hain?", [])])
    agent.start()
    turn = agent.respond("Haan main hi hoon")
    assert agent.session.identity == "confirmed" and "CALL BRIEF" in agent.system_prompt()
    assert turn.tool_trace[0]["tool"] == "verify_identity" and turn.tool_trace[0]["args"]["by"] == "code"


def test_someone_else_at_the_shop_is_left_to_the_model(store):
    for said in ("Haan, main unka beta hoon", "hello?", "Nahi, galat number hai"):
        agent = make_agent(store, "R064", [("Ji, malik kab milenge?", [])])
        agent.start()
        agent.respond(said)
        assert agent.session.identity == "unverified", said


def test_unsure_speech_does_not_confirm_identity(store):
    agent = make_agent(store, "R064", [("Ji, ek baar phir bataiye?", [])])
    agent.start()
    agent.respond("haan ji", stt_confidence=0.3)
    assert agent.session.identity == "unverified"


def test_a_correction_changes_the_earlier_line_not_the_new_offer(store):
    # CS04 live: "Saffola 10" added, agent offered Parachute 10, retailer said "10 nahi, 15 kar do"
    agent = make_agent(store, "R064", [
        ("Ji, bataiye kya bhejna hai?", []),
        ("", [("add_or_update_line", {"sku_id": "P006", "quantity": 10})]),
        ("Saffola Gold 1 litre 10 note kar liya. Parachute Coconut Oil 500 ml ke 10 pieces bhej doon?", []),
        ("", [("add_or_update_line", {"sku_id": "P001", "quantity": 15})]), ("Ji.", []),
    ])
    agent.start()
    agent.respond("Haan ji")
    agent.respond("Saffola Gold 1 litre ke 10 bhej do")
    turn = agent.respond("Nahi, 10 nahi, 15 kar do")
    assert results(turn, "add_or_update_line")[0]["error"] == "needs_retailer_consent"
    assert "P001" not in agent.session.order.cart.lines


def test_asking_for_a_person_escalates_even_via_a_callback(store):
    # CS10 live: the model booked a callback for "sales wale ko call karne bolo"
    agent = make_agent(store, "R064", [
        ("", [("schedule_callback", {"when_text": "as soon as possible", "reason": "request_human"})]),
        ("Ji, sales team aapko call karegi.", []),
    ])
    agent.start()
    agent.respond("Haan ji")
    agent.respond("Mujhe kisi insaan se baat karni hai, sales wale ko call karne bolo")
    assert {t["kind"] for t in agent.session.tasks} >= {"callback", "escalation"}


def test_competitor_news_is_recorded_even_if_the_model_only_replies(store):
    # CS19 live: the model answered "Dabur ... 20 percent scheme" without log_market_insight
    agent = make_agent(store, "R064", [("Ji, bataiye?", []), ("Theek hai ji, jab zarurat ho bataiyega.", [])])
    agent.start()
    agent.respond("Haan ji")
    turn = agent.respond("Abhi stock full hai. Waise Dabur wale coconut oil pe 20 percent scheme de rahe hain")
    insight = [t for t in agent.session.tasks if t["kind"] == "insight"]
    assert len(insight) == 1 and insight[0]["insight_type"] == "competitor_promotion" and insight[0]["brand"] == "Dabur"
    assert any(t["tool"] == "log_market_insight" for t in turn.tool_trace)


def test_competitor_news_logged_by_the_model_is_not_doubled(store):
    agent = make_agent(store, "R064", [
        ("Ji, bataiye?", []),
        ("", [("log_market_insight", {"insight_type": "competitor_promotion", "brand": "Dabur", "details": "20%"})]),
        ("Dhanyavaad ji, note kar liya.", []),
    ])
    agent.start()
    agent.respond("Haan ji")
    agent.respond("Dabur wale 20 percent scheme de rahe hain")
    assert len([t for t in agent.session.tasks if t["kind"] == "insight"]) == 1
