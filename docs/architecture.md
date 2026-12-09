# Product and technology architecture (Deliverable B)

## 1. The design principle

**The language model runs the conversation; deterministic code owns every business rule.**

| The LLM does | Tested Python does |
|---|---|
| Understands code-mixed speech, intent, corrections and tone | Identifies the retailer and controls what may be revealed |
| Extracts product, pack and quantity mentions ("ek darjan", "chhoti bottle") | Resolves them against the closed 20-SKU catalogue |
| Chooses the next tool to call | Checks and reserves distributor stock |
| Phrases replies in the retailer's language | Computes prices and totals |
| Handles objections, empathy and small talk | Runs the cart, the read-back → confirm gate and all records |

The result: a model that misbehaves can make the conversation worse, but it **cannot** place an order above stock,
invent a SKU or price, confirm without a read-back, or reveal a shop's history to the wrong person. Each of these is
covered by an automated test.

## 2. Prototype architecture (as built)

```
 Browser · Call Console (web/)                                        Operator view, Chrome on localhost
 ┌────────────────────────────────────────────────────────────────────────────────────────────────────┐
 │ mic ─► speech-to-text: Web Speech API (locale follows call language)  OR  audio clip ─► /api/stt     │
 │ speaker ◄─ text-to-speech: speechSynthesis by locale; Sarvam MP3 via /api/tts where no voice exists │
 │ live panels: call brief · transcript · cart + read-back state · order JSON · tool trace + latency   │
 └───────────────┬──────────────────────────────────────────────────────────────▲────────────────────┘
                 │ POST /api/turn {text, stt confidence}                          │ reply text + state JSON
 ┌───────────────▼──────────────────────────────────────────────────────────────┴────────────────────┐
 │ FastAPI (app/server.py)     /api/stt → Groq Whisper (app/voice/stt.py) · /api/tts → Sarvam (tts.py) │
 │   Agent (app/agent.py): per-call session, language switch detection, token budget, fallback chain   │
 │     │  LLM adapters (app/llm.py): Groq gpt-oss-120b → Gemini → qwen → gpt-oss-20b; Anthropic option  │
 │     ▼  15 tools (app/tools.py) - the ONLY bridge from the model to business logic                    │
 │   Sales brain, no AI: catalogue + unit parser · order state machine · recommender · planner          │
 │   Data store (app/data_store.py): workbook → typed lookups + thread-safe stock reservation ledger     │
 │   Records: orders JSON/CSV · task CSVs · per-call JSONL logs · mock distributor OMS (idempotent)     │
 └────────────────────────────────────────────────────────────────────────────────────────────────────┘
  Batch before calls: Planner (who/when) + Recommender (what/how much) → call plan CSV + call briefs
```

## 3. Components

| Layer | Prototype | Why this choice | Production path |
|---|---|---|---|
| **Voice interface** | Browser Call Console, hands-free turn-taking, barge-in (headset), typed fallback | Runs on any laptop; no telephony needed for a simulated call (brief: calls must be simulated) | Telephony via a CPaaS/SIP provider with streaming audio (e.g. Pipecat / LiveKit Agents style pipeline) |
| **Speech-to-text** | Chrome Web Speech API in the call's locale; **Groq Whisper** option that auto-detects language and returns a confidence | Free; Whisper handles language switches that a fixed-locale recogniser cannot | Streaming Indian-language STT (vendor or self-hosted), per-language accuracy tests |
| **Text-to-speech** | Browser `speechSynthesis`, voice picked by locale; where the browser has no voice for the language (Odia everywhere; Bengali, Tamil … in Chrome), Sarvam "Bulbul" through the server (`/api/tts`, key server-side, repeated lines cached, falls back to browser voice then text). Hindi written in Devanagari for voice calls. The agent's persona follows the voice: a female voice speaks as Ananya ("bol rahi hoon"), a male one as Aarav ("bol raha hoon"), set per call by the console | Free and instant | Natural Indian voices (vendor TTS), cached audio for fixed phrases (greeting, closing) |
| **Language model** | Groq `openai/gpt-oss-120b` with tool calling; automatic fallback to other models on rate limits/errors; provider switch by `.env` | Fast, free tier; adapters avoid vendor lock-in | An LLM gateway: model routing by task, caching, rate limiting, evaluation-gated releases |
| **Conversation logic** | Short system prompt + live state note each turn; progressive disclosure; 15 tools; templated greeting/closing in 11 languages; code-level language-switch detection | Rules in code are testable; small prompts are cheap and fast | Same pattern; versioned prompt/policy registry; language packs |
| **Recommendation engine** | Rule-based, explainable scores and formulas (see `business_logic.md`) | Transparent, works on small synthetic data | Propensity models trained on pilot outcomes, A/B tested against the rules |
| **Data integration** | Excel workbook loaded into typed in-memory tables; atomic stock reservations | 100 retailers / 20 SKUs fit in memory | Retailer-360 store fed by DMS/SFA/ERP; near-real-time distributor inventory service |
| **Order integration** | Structured order JSON + CSV; `POST /oms/orders` mock OMS, idempotent on `idempotency_key`, retried 3×; a WhatsApp-style order summary for the retailer (simulated, saved in `outputs/messages/`) | Shows the integration contract and closes the loop with the retailer | Adapters per distributor DMS (API / SFTP / order inbox); WhatsApp Business API |

## 4. One turn, step by step

1. The browser hears the retailer and sends text (+ recognition confidence) to `/api/turn`.
2. Code checks for an unambiguous language switch (other script, explicit request, or a full English sentence)
   and updates the session language before the model runs.
3. The model receives a short prompt, the call brief (only after identity is confirmed), the last 6 turns and a
   one-line **state note** (language, cart, total, read-back status, offers made).
4. The model calls tools. Tools validate everything and return either data or an error with an instruction
   (e.g. `exceeds_stock: only 26 available = 13 boxes of 2`).
5. The reply is returned with the updated cart and tool trace; the browser speaks it in the call's voice and
   listens again.
6. On confirmation the order is written, stock is reserved, and the order is posted to the OMS.

## 5. Reliability by design

- **Consent and identity in code:** a product enters the order only if the retailer named it or said yes to the
  agent's offer; a "yes" that also asks for a change does not confirm; identity needs a spoken yes to the shop name,
  on a call placed to that shop's own contact ID. Order numbers stay unique across simultaneous calls, and each
  turn has a time budget so fallbacks cannot keep the retailer waiting.
- **Read-back gate:** `confirm_order` fails unless the *current* cart version was read back and the retailer has
  spoken since. Any change makes the read-back stale.
- **Checks on what is actually said:** a read-back counts only if a summary was produced or the reply itself states
  every line and the total; raw JSON/tool arguments are never spoken; markdown is stripped; the brief's cross-sell
  or upsell is counted the moment it is offered, so the one-offer limit holds even if the model forgets to log it.
  A reply that says an item was added when it is not in the cart is never spoken, and a complaint about an
  earlier order is always recorded: if the model does not log it, the code does. Every reply is also normalised
  before it is spoken: one question per turn, bracketed asides removed, suggested quantities checked against the
  Brief, and the persona's own verb forms and the respectful address to the retailer enforced.
- **Latency masking and measurement:** if the agent needs more than about 1.2 s, the console speaks a short filler
  in the call's language ("जी, एक सेकंड…"). Each turn shows recognition time, agent time, network time and when the
  voice starts, so the end-of-speech to agent-voice delay is measured, not guessed.
- **Silence and echo:** the first silence gets a fixed re-prompt (no model call); a second ends the call and
  schedules a retry. Speech-recognition failures are never treated as silence. In the browser, a phrase that
  repeats the end of the agent's own sentence right after it spoke is ignored as speaker echo.
- **No invented confirmations:** a reply that claims an order ("order confirmed", "order number …") while no order
  exists is never spoken; the model is corrected and must call `confirm_order`, or a safe re-ask is used. Only
  `confirm_order` creates an order, and `end_call` cannot record one that does not exist.
- **Model failure:** rate limits, connection errors and malformed tool calls fall through to the next model
  (the primary model on every key first, then smaller models). A rate-limited model rests for the wait time the
  provider gives (at most 60 s) instead of being asked again on every request, so turns go straight to a model that
  can answer; if all fail the agent says a short holding line. If an order was just placed, the retailer always hears the
  order number.
- **Unclear speech:** low-confidence turns are flagged so no order line can come from them (CS18).
- **Dropped call:** an unconfirmed cart is never placed; a callback task is created instead (CS21).
- **Every call is logged** turn by turn (text, tool calls, latency, tokens, model used) in `outputs/call_logs/`.
- **Tests:** 200 automated tests with a scripted model (no API key) plus a live scenario suite of 42 scenarios
  (the workbook's 19, 4 of our own, the brief's 6 surprise scenarios and 13 in the nine regional languages of the
  data) - see `docs/test_report.md`.

---

## 6. Scaling to 5 lakh outlets called in a day

### 6.1 What the number means

5 lakh calls a day × 26 working days ≈ **1.3 crore calls a month** - enough to call a General Trade universe of
roughly 55–60 lakh outlets about twice a month.

### 6.2 Capacity maths (calling-window mix taken from the workbook)

```
Retailers by preferred window: 17-19 → 40%, 12-14 → 29%, 15-17 → 19%, 10-12 → 12%
Peak window 17:00-19:00: 40% × 5,00,000 = 2,00,000 calls in 120 minutes
Average connected call ≈ 2.5 minutes
Peak concurrent calls  = 2,00,000 × 2.5 / 120 ≈ 4,200
+ unanswered attempts and retries (~1.3 attempts per outlet) → plan for ~4,500–5,000 concurrent channels
Connected minutes per day ≈ 12.5 lakh
Lever: moving 20–25% of evening-window outlets to 15:00–17:00 (with consent) cuts the peak to ~3,400 channels
```

### 6.3 Production architecture

```
 DMS / SFA / ERP feeds ─► Retailer-360 + feature store ─► Call Planner (nightly + intraday) ─► Campaign scheduler
 Distributor stock feeds ─► Inventory service (reservations, freshness SLA)                  (per window, language, distributor)
 Consent + DNC registry · versioned prompt/policy registry · language packs                            │ call jobs
                                                                                                          ▼
 Retailer phone ◄─► CPaaS / SIP (multi-carrier, compliant numbering) ◄─► media gateway (streaming audio)
                                                                                                          ▼
     Stateless voice-agent workers (autoscaled): VAD → streaming STT → dialogue manager + tools → streaming TTS
     LLM gateway (routing, caching, fallbacks, quotas) · session state in Redis · events on a message bus
                                                                                                          ▼
 Order service → distributor DMS adapters (API / SFTP / order inbox) · WhatsApp order summary
 Escalation desk (CRM, warm transfer) · analytics · automated QA on 100% of calls · A/B framework
```

The prototype's modules map directly onto this: `planner` → Call Planner, `recommender` → feature store +
recommendation service, `order_state`/`tools` → dialogue manager + order service, `oms_mock` → DMS adapters,
`data_store.reserve` → inventory service.

### 6.4 Scaling along each dimension the brief names

| Dimension | Challenge | Design response |
|---|---|---|
| Retailer base (100 → lakhs) | Throughput and the evening peak | Stateless workers, queues per window, briefs precomputed overnight, ~5,000 concurrent channels |
| Geographies | Regional prices, schemes, assortment, seasonality | Region config (catalogue, prices, rules); region-level recommendation models |
| Languages (10 in the data) | STT/TTS quality differs; code-mixing | One **language pack** per language (prompt, lexicon, voices, fixed lines, test set), released only when it passes its scenario suite; human fallback |
| Distributor networks | Different DMS systems; stock accuracy | Adapter interface; inventory freshness SLA; reservations; order inbox for distributors without APIs |
| Operations | Escalations and quality | Human desk sized for ~5–8% of calls; automated QA on every call |
| Cost | Per-minute charges at volume | Model routing, phrase caching, committed-use pricing, self-hosted speech for the largest languages |

### 6.5 Reliability at scale

**Built and demonstrated: shared call state (`STATE_BACKEND=redis`, `app/state.py`).** The servers keep no call
in memory: after every turn the call (conversation, cart, read-back and identity state) is saved to Redis, so the
next turn can go to any server behind the load balancer, and a call survives a server crash. Everything that must
happen exactly once is enforced in Redis rather than in one process:

| Risk with several servers | Guard |
|---|---|
| A turn is retried after a crash or a double send, and "add 12" runs twice | Each turn carries a `turn_id`; the reply is saved with the call in one transaction, and a repeated `turn_id` is answered from it without running the tools again |
| Two servers work on the same call at once | A per-call lock in Redis, renewed every 1.7 s while the turn runs; a crashed holder's lock expires within 5 s |
| Two servers sell the same last units | Stock reserved by one atomic Redis script (all lines or none), at most once per call, so a replayed confirmation reserves nothing new |
| Duplicate or clashing order numbers | One order number per call (`HSETNX`), from a shared counter; the order system already rejects a repeated idempotency key |

`scripts/crash_demo.py` runs two server processes on one Redis, kills one in the middle of a turn, and finishes the
call on the other: 12 items in the cart (not 24), one order, stock reserved once. `tests/test_shared_state.py`
covers the same guarantees with an in-memory Redis. Without Redis (`STATE_BACKEND=memory`, the default) a single
process runs as before, refusing new calls at `MAX_LIVE_CALLS` rather than dropping live ones. In production the
confirmed order goes to a database (the system of record); Redis holds only live calls, for an hour.


Multiple carriers and speech vendors with failover; graceful degradation (shorter flows when the model is slow,
a WhatsApp order link when speech fails); atomic stock reservations; idempotent orders; per-language canary
releases; dashboards by language, distributor and model version.

### 6.6 Rollout volumes

| Stage | Scope | Calls/day |
|---|---|---|
| Pilot | 2 distributors, 2 languages, ~2,000 outlets | 300–500 |
| Regional | 5–6 languages | ~50,000 |
| National | 10+ languages | **5,00,000** |

See [`roadmap.md`](roadmap.md) for what each stage needs, and [`business_impact.md`](business_impact.md) for cost
per call and impact.
