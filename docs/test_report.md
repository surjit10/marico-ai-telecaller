# Scenario test report

Live runs on 2026-12-08 against the real agent (Groq `openai/gpt-oss-120b` with fallback to other Groq models and
Gemini; free tier). Every scenario is scripted retailer speech; assertions check **structured state** (cart, order,
records, language), not the agent's wording. Scenarios: the workbook's 19 (CS01–CS19), 4 additional (CS20–CS23) and
the case brief's 6 surprise scenarios (S1–S6).

**Latest result per scenario: 29/29 passing.** Agent turn latency over these runs (LLM + tools, excluding
speech): p50 **3077 ms**, p90 **11647 ms** over 87 turns.

| ID | Scenario | Latest | History (oldest → latest) | Outage turns | Run |
|---|---|---|---|---|---|
| CS01 | Interested retailer, Parachute 500 ml low | ✅ pass | pass | - | `20261208-195124` |
| CS02 | Busy, call after 5 PM | ✅ pass | pass | - | `20261208-195124` |
| CS03 | Out-of-stock SKU requested | ✅ pass | pass | - | `20261208-195124` |
| CS04 | Quantity changed 10 -> 15 before confirmation | ✅ pass | fail → fail → pass | 1 | `20261208-201543` |
| CS05 | Hindi to English switch keeps context | ✅ pass | fail → fail → pass | 0 | `20261208-201543` |
| CS06 | Complaint about previous order | ✅ pass | fail → fail → pass | 0 | `20261208-201543` |
| CS07 | Boxes with no conversion in the data | ✅ pass | fail → pass | 0 | `20261208-200559` |
| CS08 | Unauthorised discount request | ✅ pass | pass | - | `20261208-195124` |
| CS09 | Not interested | ✅ pass | pass | - | `20261208-195124` |
| CS10 | Asks for a human | ✅ pass | pass | - | `20261208-195124` |
| CS11 | Vague quantity | ✅ pass | fail → pass | 0 | `20261208-200559` |
| CS12 | Ambiguous product (Parachute small bottle) | ✅ pass | fail → fail → pass | 0 | `20261208-201543` |
| CS13 | More than distributor stock | ✅ pass | fail → pass | 0 | `20261208-200559` |
| CS14 | Cross-sell made at most once, refusal accepted | ✅ pass | pass | - | `20261208-195124` |
| CS15 | Wrong person answers | ✅ pass | pass | - | `20261208-195124` |
| CS16 | Do not call again | ✅ pass | fail → pass | 0 | `20261208-200559` |
| CS17 | Corrects the read-back | ✅ pass | fail → pass | 0 | `20261208-201129` |
| CS18 | Speech recognition unsure | ✅ pass | fail → pass | 0 | `20261208-201129` |
| CS19 | Stocked up, mentions competitor promotion | ✅ pass | fail → fail → pass | 1 | `20261208-201543` |
| CS20 | Price and MRP question | ✅ pass | fail → pass | 0 | `20261208-201129` |
| CS21 | Hangs up mid-order | ✅ pass | pass | - | `20261208-195124` |
| CS22 | Silence twice | ✅ pass | pass | - | `20261208-195124` |
| CS23 | Saffola Gold 10 litre from a 1 L + 5 L buyer | ✅ pass | fail → pass | 0 | `20261208-200559` |
| S1 | Hindi to English mid-order | ✅ pass | fail → pass | 0 | `20261208-201129` |
| S2 | Out-of-stock product | ✅ pass | fail → pass | 0 | `20261208-201129` |
| S3 | Complaint about an incorrect previous order, then continue | ✅ pass | pass | - | `20261208-195124` |
| S4 | Changes quantity midway (after a box order) | ✅ pass | fail → pass | 0 | `20261208-201129` |
| S5 | 10 boxes instead of 10 pieces | ✅ pass | pass | - | `20261208-195124` |
| S6 | Refuses an order but agrees to a callback | ✅ pass | pass | - | `20261208-195124` |

## What the runs found, and what changed

1. **Provider outages (main cause of the first run's failures).** In the first full run every failure had at least
   one turn where all models were unavailable (free-tier rate limits plus Gemini "503 high demand"). The agent
   correctly asked the retailer to repeat; the test script now simulates that repeat and reports *outage turns*
   separately. A second Groq key was added to the fallback chain.
2. **Rules now enforced in code** after fallback models broke them: a vague amount ("thoda zyada") never becomes a
   quantity (CS11); a low-confidence speech turn cannot change or confirm the order (CS18); "10 box" never becomes
   10 pieces (S4); a reply cannot claim an item was added that is not in the cart (CS05); a complaint about an
   earlier order is always logged, by code if the model does not (CS06).
3. **Test isolation.** CS16 correctly put R064 on the do-not-call list; the runner now resets that list between
   scenarios so later scenarios are not blocked.

Runs were made with successive code versions during the fixes; the 123 automated tests (scripted model, no API key)
cover every rule above. Raw results and call logs: `outputs/scenario_runs/<run>/`.
