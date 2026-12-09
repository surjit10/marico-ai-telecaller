# Requirements compliance

How each requirement in the case brief is met, and the evidence for it. "Tests" are automated tests with a
scripted model (`pytest`, no API key); "Live" refers to scenario runs against the real model
([`test_report.md`](test_report.md)).

**Summary:** all twelve functional capabilities, all five deliverables and all six surprise scenarios are covered.
The open points are listed in section 6.

## 1. Functional requirements (brief §4)

| Capability | How it is met | Evidence | Status |
|---|---|---|---|
| Voice interaction | Browser Call Console: speech recognition (Chrome Web Speech, or Groq Whisper with language detection), spoken replies (browser voices; Sarvam voice where the browser has none, e.g. Odia), hands-free turn-taking, barge-in, echo guard, typed fallback | `web/`, `app/server.py`, `app/voice/stt.py`, `app/voice/tts.py`; tests `test_server.py`, `test_tts.py` | ✅ |
| Retailer identification | The call is placed to the shop's own contact ID; the person must say yes (or the shop name) before history and prices enter the prompt | `app/tools.py:_verify_identity`, `app/language.py:confirms_identity`; tests `test_hello_does_not_confirm_identity`, `test_same_name_shops_are_told_apart_by_the_number_dialled`; live CS15 | ✅ |
| Language adaptation | Greets in the retailer's preferred language (fixed lines for all 10 data languages and English); switches mid-call, detected in code | `app/language.py`; live CS05, S1, RL1–RL13 (all 10 data languages) | ✅ |
| Personalisation | Call brief from purchase history: last order, usual volume, trend, suggested quantity, with reasons | `app/recommender.py`, `outputs/call_briefs/` | ✅ |
| Product discovery | Closed 20-SKU catalogue with colloquial matching ("chhoti bottle", "nariyal tel") | `app/catalogue.py`; tests `test_catalogue.py`; live CS12 | ✅ |
| Recommendations | Replenishment, one validated cross-sell and one justified trade-up per call | `app/recommender.py`; live CS14 | ✅ |
| Inventory awareness | Stock of the mapped distributor checked before suggesting or adding; out-of-stock items blocked with alternatives | `app/order_state.py`; live CS03, CS13, S2 | ✅ |
| Order capture | Products, packs, quantities incl. dozens, litres and boxes (box size always clarified); only products the retailer named or agreed to enter the order | `app/catalogue.py`, `app/tools.py`; tests `test_item_the_retailer_never_asked_for_is_refused`; live CS07, S5 | ✅ |
| Order validation | Catalogue SKU, whole quantity ≥ MOQ and ≤ stock, enforced in code | `app/order_state.py`; tests `test_order_state.py` | ✅ |
| Order confirmation | Full read-back of the current cart; confirmation only on the retailer's next turn; a "no" in any script or a "yes, but change…" does not confirm | `app/order_state.py`; tests `test_yes_but_does_not_confirm`; live CS01, CS17 | ✅ |
| Structured output | Order JSON with retailer ID, distributor ID, SKU, quantity, value, confirmation status; CSV; idempotent `POST /oms/orders`; WhatsApp-style summary to the retailer (simulated) | `outputs/orders/`, `outputs/messages/`, `app/oms_mock.py` | ✅ |
| Exception handling | Objections, callbacks, complaints, do-not-call, human escalation with SLAs, silence and dropped calls | `app/tools.py`; live CS02, CS06, CS09, CS10, CS16, CS21, CS22 | ✅ |

## 2. Mission bullets (brief Part B)

| The agent should | Where |
|---|---|
| Initiate an outbound conversation | Planner selects who and when; agent opens with a templated greeting |
| Identify the retailer and establish context | Identity gate, then the call brief; an open complaint from an earlier call is followed up first, and a shop that stopped ordering gets a win-back opening |
| Communicate in the preferred language | Section 1 |
| Understand stock and replenishment needs | Asks about current stock per item; suggested quantity anchored on history |
| Recommend based on purchase history | Section 1 |
| Handle product, price and pack questions | `search_products`, `check_inventory` (billing price and MRP); live CS20 |
| Understand colloquial quantities | "ek darjan", "das-baarah", litres, boxes; vague amounts are clarified (CS11) |
| Cross-sell and upsell | At most one each per call, recorded with the response; both learn from earlier answers (`app/learning.py`): offers shops keep refusing drop out |
| Capture and summarise the order | Cart + read-back; a small order (< 60% of the shop's usual value) gets one "anything else running low?" first |
| Seek explicit confirmation | Confirmation gate; negative replies are rejected |
| Generate a structured order record | Section 1 |
| Escalate when it cannot handle a query | `escalate_to_human` with reason and SLA |

## 3. Surprise scenarios (brief §6)

| Scenario | Live result | Mechanism |
|---|---|---|
| Hindi → English switch | ✅ S1, CS05 | Switch detected in code; cart kept |
| Out-of-stock product | ✅ S2, CS03 | Blocked in code; one in-stock alternative offered |
| Complaint about a previous order | ✅ S3, CS06 | Complaint + escalation always recorded |
| Quantity changed midway | ✅ S4, CS04, CS17 | Lines are set, not added; any change needs a new read-back |
| "10 boxes" instead of 10 pieces | ✅ S5, CS07 | Box size never guessed; boxes never silently become pieces |
| Refuses but agrees to a callback | ✅ S6, CS02 | Spoken time parsed into a callback task ("kal shaam 5 baje" → next day 17:00) |

## 4. Deliverables (brief §5)

| Deliverable | Document |
|---|---|
| A. Working prototype | This repository; Call Console at `http://localhost:8000` |
| B. Architecture + scaling to 5 lakh outlets a day | [`architecture.md`](architecture.md) |
| C. Business logic | [`business_logic.md`](business_logic.md) |
| D. Business impact | [`business_impact.md`](business_impact.md), [`impact_model.xlsx`](impact_model.xlsx) |
| E. Future roadmap | [`roadmap.md`](roadmap.md) |

## 5. Data-use principles (brief Part C)

| Principle | How |
|---|---|
| Use the Retailer_Master distributor mapping for stock | All stock checks use the retailer's mapped distributor |
| Never accept quantities above Available_Stock_Units | Enforced in `order_state`; stock reserved atomically on confirmation |
| Distributor_Billing_Price_INR for order value; MRP as reference | Order value computed in code from the billing price |
| Simulated calls with synthetic contacts | No real numbers are dialled |

## 6. Open points

| Point | Impact | Mitigation |
|---|---|---|
| LLM capacity on free tiers | Rate limits and provider overload cause slower turns or a "please repeat" | Fallback across models and up to nine Groq keys (only keys from separate accounts add capacity); rate-limited models rest instead of being retried each turn; a paid tier removes this |
| Voice quality depends on the browser | Chrome provides Hindi; regional voices vary by machine | Sarvam voice fills languages the browser lacks (not Assamese); Groq Whisper for recognition in all languages |
| Regional fixed lines | Written without native-speaker review | Review before any pilot |
| Live scenario runs | Free-tier models: when limits are hit, turns fall back to slower models | See `docs/test_report.md` for the clean run of all 42 scenarios on the final code |
