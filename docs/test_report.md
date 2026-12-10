# Scenario test report

Live runs on 2026-12-09 against the real agent (Groq `openai/gpt-oss-120b` on several keys, falling back to Gemini
`gemini-3.5-flash-lite`, then Groq `qwen3.8-27b` and `gpt-oss-20b`). Each scenario plays a scripted retailer
against the live model; assertions check the **structured state** (cart, order, records, identity, language), not
wording. Run with `scripts/run_scenarios.py`.

**Latest result per scenario: 42/42 passing** - the workbook's 19 scenarios (CS01-CS19), 4 of our own
(CS20-CS23), the brief's 6 surprise scenarios (S1-S6) and 13 regional-language scenarios (RL1-RL13) covering all
nine regional languages in the data (Tamil, Gujarati, Marathi, Telugu, Kannada, Malayalam, Bengali, Odia, Assamese).

A full run of all 42 was made first; the 9 that failed were fixed in code and only those were re-run, to save
free-tier quota (a second full run, `20261209-112844`, was stopped after 12 scenarios for the same reason; its
console output is in that folder). "History" lists each run of a scenario in order.

| ID | Scenario | Latest | History | Run |
|---|---|---|---|---|
| CS01 | Interested retailer, Parachute 500 ml low | ✅ pass | pass | `20261209-111604` |
| CS02 | Busy, call after 5 PM | ✅ pass | fail → pass | `20261209-112844` |
| CS03 | Out-of-stock SKU requested | ✅ pass | pass | `20261209-111604` |
| CS04 | Quantity changed 10 -> 15 before confirmation | ✅ pass | pass → fail → pass | `20261209-113135` |
| CS05 | Hindi to English switch keeps context | ✅ pass | fail → pass | `20261209-112844` |
| CS06 | Complaint about previous order | ✅ pass | pass | `20261209-111604` |
| CS07 | Boxes with no conversion in the data | ✅ pass | pass | `20261209-111604` |
| CS08 | Unauthorised discount request | ✅ pass | pass | `20261209-111604` |
| CS09 | Not interested | ✅ pass | pass | `20261209-111604` |
| CS10 | Asks for a human | ✅ pass | fail → fail → pass | `20261209-113135` |
| CS11 | Vague quantity | ✅ pass | pass | `20261209-111604` |
| CS12 | Ambiguous product (Parachute small bottle) | ✅ pass | pass | `20261209-111604` |
| CS13 | More than distributor stock | ✅ pass | pass | `20261209-111604` |
| CS14 | Cross-sell made at most once, refusal accepted | ✅ pass | pass | `20261209-111604` |
| CS15 | Wrong person answers | ✅ pass | pass | `20261209-111604` |
| CS16 | Do not call again | ✅ pass | pass | `20261209-111604` |
| CS17 | Corrects the read-back | ✅ pass | pass | `20261209-111604` |
| CS18 | Speech recognition unsure | ✅ pass | pass | `20261209-111604` |
| CS19 | Stocked up, mentions competitor promotion | ✅ pass | fail → fail → pass | `20261209-113409` |
| CS20 | Price and MRP question | ✅ pass | fail → pass | `20261209-113135` |
| CS21 | Hangs up mid-order | ✅ pass | pass | `20261209-111604` |
| CS22 | Silence twice | ✅ pass | pass | `20261209-111604` |
| CS23 | Saffola Gold 10 litre from a 1 L + 5 L buyer | ✅ pass | fail → pass | `20261209-113135` |
| S1 | Hindi to English mid-order | ✅ pass | pass | `20261209-111604` |
| S2 | Out-of-stock product | ✅ pass | pass | `20261209-111604` |
| S3 | Complaint about an incorrect previous order, then continue | ✅ pass | fail → pass | `20261209-113135` |
| S4 | Changes quantity midway (after a box order) | ✅ pass | fail → pass | `20261209-113135` |
| S5 | 10 boxes instead of 10 pieces | ✅ pass | pass | `20261209-111604` |
| S6 | Refuses an order but agrees to a callback | ✅ pass | pass | `20261209-111604` |
| RL1 | Tamil order end to end | ✅ pass | pass | `20261209-111604` |
| RL2 | Tamil out-of-stock request | ✅ pass | pass | `20261209-111604` |
| RL3 | Tamil complaint about the last order | ✅ pass | pass | `20261209-111604` |
| RL4 | Tamil to English switch mid-order | ✅ pass | fail → pass | `20261209-113135` |
| RL5 | Gujarati order end to end | ✅ pass | pass | `20261209-111604` |
| RL6 | Marathi order end to end | ✅ pass | pass | `20261209-111604` |
| RL7 | Marathi busy, call back tomorrow evening | ✅ pass | pass | `20261209-111604` |
| RL8 | Telugu order end to end | ✅ pass | pass | `20261209-111604` |
| RL9 | Kannada order end to end | ✅ pass | pass | `20261209-111604` |
| RL10 | Malayalam order end to end | ✅ pass | pass | `20261209-111604` |
| RL11 | Bengali order end to end | ✅ pass | pass | `20261209-111604` |
| RL12 | Odia order end to end | ✅ pass | pass | `20261209-111604` |
| RL13 | Assamese order end to end | ✅ pass | pass | `20261209-111604` |

## Latency

Agent turn time (LLM + tools, excluding speech) over 166 turns in these runs: p50 **2755 ms**, p90
**10767 ms**. While the primary model has capacity a turn takes about 0.5-2 s. Free-tier per-minute limits move
some turns to fallback models, which are slower. A rate-limited model rests for the wait time the provider gives
instead of being asked again on every request. A paid tier keeps every turn on the primary model.

## What the 9 Dec runs found, and what changed

1. **Identity loop on a fallback model (CS02, CS05, CS19, CS20, CS23, S3, S4, RL4).** When the primary model was
   rate-limited, `qwen3.8-27b` answered the retailer's "haan ji, main hi hoon" without calling `verify_identity`
   (it did so in 10 of 16 first replies; Gemini 13/13, gpt-oss-120b 12/13). The call brief stayed locked and the
   agent kept asking "is this Mahalaxmi Agency?". *Fix:* a clear yes to the shop name now confirms identity **in
   code** (not when someone else at the shop answers, e.g. "main unka beta hoon", or when speech recognition is
   unsure), and Gemini comes before qwen in the fallback chain.
2. **A correction applied to the wrong product (CS04).** After "Saffola 10" the agent offered Parachute 10; "10 nahi,
   15 kar do" was taken as a counter-offer for Parachute. *Fix:* a "no" counts as a counter-offer only when it gives
   exactly one number ("nahi, 10 piece"); "10 nahi, 15" corrects the earlier line.
3. **A request for a person booked as a callback (CS10).** *Fix:* a callback for "kisi insaan se baat karni hai /
   sales wale ko bolo" also creates a human escalation.
4. **Competitor news not recorded (CS19).** *Fix:* when the retailer names a competitor brand and the model does not
   log it, the code records a market insight (competitor promotion, price or other).

Each fix has a scripted test (no API key) in `tests/test_conversation_quality.py`.

## Added after the live runs (9–10 Dec, offline tests only)

From manual testing in the Call Console, and three sales features. These were not part of the 42-scenario live run;
each has scripted tests (`tests/test_order_integrity.py`, `tests/test_sales_brain.py`), 250 tests in total.

- **Misheard quantity:** "मुझे 11:30 चाहिए" (speech recognition turning a number into a clock time) was taken as a
  yes to the suggested 10. Now a quantity the retailer did not say is refused and the agent asks again.
- **Garbled closing line:** the last line after an order is a fixed template (order number, WhatsApp, thanks).
- **Microphone:** the browser keeps listening through short pauses (1.5 s of quiet ends the turn) and prefers a
  transcript that contains a number.
- **Upsell learning, basket check, open-complaint follow-up and win-back calls** (`docs/business_logic.md` §4).

## Earlier findings (8 Dec runs)

Provider outages caused the first failures; the runner reports *outage turns* separately and more keys were added.
Rules then moved into code after fallback models broke them: vague amounts never become quantities (CS11); unclear
speech cannot change the order (CS18); "10 box" never becomes 10 pieces (S4); a reply cannot claim an item was
added that is not in the cart; complaints are always logged (CS06); a "no" in any Indian script blocks confirmation.
Live voice calls on 9 Dec added: counter-offers ("nahi, 10 piece"), asking before reducing a quantity to the stock
available, suggested quantities checked against the call brief, one question per reply, and the persona's verb
forms matched to the voice.

Raw results and call logs: `outputs/scenario_runs/<run>/`.
