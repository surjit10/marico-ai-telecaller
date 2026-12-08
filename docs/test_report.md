# Scenario test report

Run: 2026-12-08 19:13 · LLM: `groq:default` (fallback chain `groq:qwen/qwen3.8-27b,gemini:gemini-3.5-flash-lite,groq:openai/gpt-oss-20b`) · sim date 2026-11-20
Scenarios: 6 · fully passing: **5/6** · runs each: 1 · LLM requests: 40 · tokens: 126,576
Agent turn latency (LLM + tools, excludes speech): p50 **7528 ms**, p90 **20125 ms** over 21 turns

Assertions check structured state (cart, order, records, language), not wording. Free-tier rate limits add latency because requests fall back to other models; see the call logs.

| ID | Scenario | Passed runs | Notes |
|---|---|---|---|
| S1 | Hindi to English mid-order | 1/1 | - |
| S2 | Out-of-stock product | 1/1 | - |
| S3 | Complaint about an incorrect previous order, then continue | 1/1 | - |
| S4 | Changes quantity midway (after a box order) | 0/1 | order_placed=False, expected True; order P001=None, expected 15 |
| S5 | 10 boxes instead of 10 pieces | 1/1 | - |
| S6 | Refuses an order but agrees to a callback | 1/1 | - |

Raw results and call logs: `outputs/scenario_runs/20261208-190923/`

## Fix and re-run (2026-12-08 19:16)

**S4 root cause:** the quantity handling was correct (10 boxes × 2 → 20 pieces → changed to 15 pieces), but on
"Haan confirm" the model *said* the order was confirmed and invented an order number without calling
`confirm_order`, so no order existed.

**Fix (code, not prompt):** the agent now checks every reply. If a cart is waiting, no order exists, and the reply
claims one ("order confirmed", "order number …"), the reply is never spoken; the model is told to call
`confirm_order` (whose read-back gates still apply), and if it fails again a safe "shall I place it?" question is
asked. `end_call(order_placed)` without an order is recorded as a callback with the draft kept. Covered by
`tests/test_reliability.py` (replays the exact failing reply). Replies are also stripped of markdown before they
are spoken.

| ID | Scenario | Passed runs | Notes |
|---|---|---|---|
| S4 | Changes quantity midway (after a box order) | 1/1 | order P001 = 15, confirmed, OMS accepted |
| CS01 | Interested retailer (regression check for the new guard) | 1/1 | - |

Fallback chain for the re-run: `groq:qwen/qwen3.8-27b,groq:openai/gpt-oss-20b,gemini:gemini-3.5-flash-lite`
(Gemini moved last: it took up to 24 s per request in the first run). Turn latency p50 3.9 s, p90 9.0 s; the
slow turns were requests that fell through to Gemini after all Groq free-tier models were rate-limited by the
day's testing. Raw results: `outputs/scenario_runs/20261208-191608/`.

**Not yet run live:** CS01–CS23 except CS01 (quota). Run them with a fresh key:
`.venv/bin/python scripts/run_scenarios.py --max-calls 250 --pause 3`.
