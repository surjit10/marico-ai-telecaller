# Product and technology architecture (Deliverable B)

The diagrams below are Mermaid flowcharts; GitHub draws them in place.

**Contents:** [1. Design principle](#1-the-design-principle) · [2. Prototype architecture](#2-prototype-architecture-as-built)
· [3. Components](#3-components) · [4. One turn](#4-one-turn-step-by-step) · [5. A call from start to end](#5-a-call-from-start-to-end)
· [6. Reliability](#6-reliability-by-design) · [7. The daily loop](#7-the-daily-operating-loop) · [8. Scaling to 5 lakh a day](#8-scaling-to-5-lakh-outlets-called-in-a-day)

## 1. The design principle

**The language model runs the conversation; deterministic code owns every business rule.**

```mermaid
flowchart LR
    R(["Retailer speaks"]) --> LLM["Language model<br/>understands, phrases, picks the next tool"]
    LLM -- "tool call" --> T{"15 tools<br/>the only bridge"}
    T --> C["Tested Python<br/>catalogue · stock · prices · cart<br/>read-back gate · records"]
    C -- "data, or an error<br/>with an instruction" --> LLM
    LLM --> G["Checks on the reply<br/>before it is spoken"]
    G --> S(["Agent speaks"])
```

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

```mermaid
flowchart TB
    subgraph B["Browser"]
        CON["Call Console<br/>mic, speaker, live panels,<br/>scenario checks"]
        DASH["Sales dashboard<br/>KPIs, dispatch,<br/>field intelligence"]
    end

    subgraph SRV["FastAPI server · app/server.py"]
        API["Call API: start, turn, hang up<br/>turn_id, one turn at a time per call"]
        AG["Agent · app/agent.py<br/>session, language switch,<br/>reply checks, time budget"]
        TOOLS["15 tools · app/tools.py"]
        BRAIN["Sales brain, no AI<br/>catalogue + unit parser · order state machine<br/>recommender · planner · learning"]
        STORE[("Data store<br/>workbook in memory,<br/>stock reservations")]
        REC[("Records<br/>orders · tasks · call logs")]
        OMS["Mock distributor OMS<br/>/oms/orders, idempotent"]
        AN["Analytics · app/analytics.py<br/>read-only"]
    end

    subgraph EXT["External services, free tiers"]
        LLMS["LLM chain<br/>Groq gpt-oss-120b on every key<br/>→ Gemini → qwen → gpt-oss-20b"]
        STT["Groq Whisper<br/>speech-to-text"]
        TTS["Sarvam Bulbul<br/>text-to-speech"]
    end

    REDIS[("Redis, optional<br/>shared call state")]

    CON -- "retailer text + confidence" --> API
    API --> AG
    AG <--> LLMS
    AG --> TOOLS --> BRAIN --> STORE
    TOOLS --> REC
    TOOLS --> OMS
    CON -. audio clip .-> STT
    CON -. reply text .-> TTS
    API -. shared state, optional .-> REDIS
    DASH --> AN --> REC
```

Before any call, a batch step builds the day: the **planner** decides who to call and when, the **recommender**
decides what and how much, and both are saved as `outputs/call_plan_<date>.csv` and one call brief per retailer.

## 3. Components

| Layer | Prototype | Why this choice | Production path |
|---|---|---|---|
| **Voice interface** | Browser Call Console, hands-free turn-taking, barge-in (headset), typed fallback | Runs on any laptop; no telephony needed for a simulated call (brief: calls must be simulated) | Telephony via a CPaaS/SIP provider with streaming audio (e.g. Pipecat / LiveKit Agents style pipeline) |
| **Speech-to-text** | Chrome Web Speech API in the call's locale; **Groq Whisper** option that auto-detects language and returns a confidence | Free; Whisper handles language switches that a fixed-locale recogniser cannot | Streaming Indian-language STT (vendor or self-hosted), per-language accuracy tests |
| **Text-to-speech** | Browser voice by locale; where the browser has none (Odia everywhere; Bengali, Tamil … in Chrome), **Sarvam Bulbul** through `/api/tts` (key on the server, repeated lines cached, falls back to the browser voice, then text). The persona follows the voice: female Ananya ("bol rahi hoon"), male Aarav ("bol raha hoon") | Free and instant; Sarvam fills the gaps | Natural Indian voices, cached audio for fixed phrases |
| **Language model** | Groq `openai/gpt-oss-120b` with tool calling; automatic fallback across keys and models; provider switch by `.env` | Fast, free tier; adapters avoid vendor lock-in | An LLM gateway: model routing by task, caching, rate limiting, evaluation-gated releases |
| **Conversation logic** | Short system prompt + live state note each turn; progressive disclosure; 15 tools; fixed greeting/closing lines in 11 languages; language-switch detection in code | Rules in code are testable; small prompts are cheap and fast | Same pattern; versioned prompt/policy registry; language packs |
| **Recommendation engine** | Rule-based, explainable scores and formulas, plus a **learning loop**: yesterday's cross-sell answers move today's cross-sell choice (see `business_logic.md`) | Transparent, works on small data, improves with use | Propensity models trained on pilot outcomes, A/B tested against the rules |
| **Data integration** | Excel workbook loaded into typed in-memory tables; atomic stock reservations | 100 retailers / 20 SKUs fit in memory | Retailer-360 store fed by DMS/SFA/ERP; near-real-time distributor inventory service |
| **Order integration** | Order JSON + CSV; `POST /oms/orders` mock OMS, idempotent on `idempotency_key`, retried 3×; WhatsApp-style order summary to the retailer (simulated) | Shows the integration contract and closes the loop with the retailer | Adapters per distributor DMS (API / SFTP / order inbox); WhatsApp Business API |
| **Call state** | In the server process (default), or in **Redis** (`STATE_BACKEND=redis`) so several servers share calls | Redis lets any server take any turn and survive a crash | Redis cluster for live calls; a database as the system of record |
| **Sales dashboard** | `/dashboard`: the brief's six KPIs, distributor dispatch list, field intelligence (lost demand, restock alerts, competitors, complaints) | Shows the agent as a sales channel, measured | BI on the event stream, per region and distributor |

## 4. One turn, step by step

```mermaid
sequenceDiagram
    autonumber
    actor R as Retailer
    participant C as Call Console
    participant S as Server
    participant A as Agent
    participant M as Language model
    participant T as Tools and sales brain

    R->>C: speaks ("Parachute 500 ml ke 15 bhej do")
    C->>S: POST /api/turn (text, confidence, turn_id)
    S->>A: respond()
    A->>A: language switch check, state note
    A->>M: prompt + call brief (after identity) + last turns
    M->>T: add_or_update_line(P001, 15)
    T-->>M: ok, or an error with an instruction (e.g. only 10 in stock)
    M->>T: get_order_summary()
    T-->>M: lines and total, computed in code
    M-->>A: reply text
    A->>A: reply checks (no false order claim, one question,<br/>quantities from the brief, polite address)
    A-->>S: reply + cart + tool trace
    S-->>C: JSON
    C->>R: speaks the reply (browser voice or Sarvam), then listens
```

On confirmation (`confirm_order`), stock is reserved, the order is written, posted to the distributor OMS and a
WhatsApp-style summary is prepared for the retailer.

## 5. A call from start to end

```mermaid
stateDiagram-v2
    [*] --> Greeting: dial (DNC checked again)
    Greeting --> Identity: "Is this Gupta Stores?"
    Identity --> WrongPerson: someone else / wrong number
    WrongPerson --> [*]: reveals nothing, ends
    Identity --> Discovery: yes / shop name
    Discovery --> Cart: items and quantities
    Discovery --> Callback: busy, "call at 5"
    Discovery --> Escalated: complaint or asks for a person
    Cart --> Cart: changes, alternatives, one cross-sell, one upsell
    Cart --> Readback: full read-back of the current cart
    Readback --> Cart: "no" or "yes, but change…"
    Readback --> Confirmed: clear yes on the next turn
    Confirmed --> [*]: order to OMS, WhatsApp summary
    Callback --> [*]: callback task at the parsed time
    Escalated --> Discovery: complaint logged, then today's order
    Escalated --> [*]: human callback task with SLA
    Discovery --> NoResponse: silence twice
    NoResponse --> [*]: retry scheduled
```

## 6. Reliability by design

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
- **No invented confirmations:** a reply that claims an order ("order confirmed", "order ho gaya", "order number …",
  and the same in the regional languages) while no order exists is never spoken; the model is corrected and must
  call `confirm_order`, or a safe re-ask is used. Only `confirm_order` creates an order.
- **Latency masking and measurement:** if the agent needs more than about 1.2 s, the console speaks a short filler
  in the call's language ("जी, एक सेकंड…"). Each turn shows recognition time, agent time, network time and when the
  voice starts, so the end-of-speech to agent-voice delay is measured, not guessed.
- **Silence and echo:** the first silence gets a fixed re-prompt (no model call); a second ends the call and
  schedules a retry. Speech-recognition failures are never treated as silence. A phrase that repeats the end of
  the agent's own sentence right after it spoke is ignored as speaker echo.
- **Model failure:** rate limits, connection errors and malformed tool calls fall through to the next model:

```mermaid
flowchart LR
    Q["model request"] --> K1{"gpt-oss-120b<br/>on each Groq key"}
    K1 -- ok --> OK(["reply"])
    K1 -- "rate limit / error<br/>(that key rests)" --> G{"Gemini<br/>flash-lite"}
    G -- ok --> OK
    G -- error --> Q2{"qwen"} -- ok --> OK
    Q2 -- error --> S2{"gpt-oss-20b"} -- ok --> OK
    S2 -- error --> H(["short holding line;<br/>an order just placed is always confirmed"])
```

- **Unclear speech:** low-confidence turns are flagged so no order line can come from them (CS18).
- **Dropped call:** an unconfirmed cart is never placed; a callback task is created instead (CS21).
- **Every call is logged** turn by turn (text, tool calls, latency, tokens, model used) in `outputs/call_logs/`.
- **Tests:** 249 automated tests with a scripted or stand-in model (no API key), plus a live scenario suite of 42
  scenarios (the workbook's 19, 4 of our own, the brief's 6 surprise scenarios and 13 in the nine regional
  languages of the data) - see `docs/test_report.md`.

## 7. The daily operating loop

The agent is a sales channel, not only a dialler: every day's calls feed the next day's plan, the distributors
and the sales team.

```mermaid
flowchart TB
    DATA[("Retailer, purchase,<br/>stock and preference data")] --> PLAN["Planner: who to call today,<br/>in which window, in what order"]
    PLAN --> BRIEF["Recommender: what and how much,<br/>one cross-sell, one upsell"]
    BRIEF --> Q["Campaign queue<br/>per calling window"]
    Q --> RL{"Rate limiter<br/>model capacity left?"}
    RL -- "wait" --> RL
    RL -- "go" --> DIAL{"Retailer<br/>answers?"}
    DIAL -- "no" --> RETRY["Retry: +45 min in the window,<br/>else next window, else next day"]
    RETRY -- "under 3 attempts" --> Q
    RETRY -- "3rd attempt missed" --> FIELD["Hand to field sales rep"]
    DIAL -- "yes" --> CALL["AI call"]
    CALL --> ORD["Order → distributor OMS<br/>+ WhatsApp summary"]
    CALL --> CB["Callback at the<br/>retailer's time"] --> Q
    CALL --> ESC["Escalation / complaint<br/>to a person, with SLA"]
    CALL --> OFF["Cross-sell answers"]
    OFF --> LEARN["Learning loop:<br/>acceptance by product and segment"] --> BRIEF
    ORD --> DASH["Sales dashboard:<br/>KPIs, distributor dispatch list"]
    CALL --> INTEL["Field intelligence: lost demand,<br/>competitors, complaints"]
    DATA --> ALERT["Restock alerts:<br/>shops due today whose usual<br/>product is out at their distributor"]
    INTEL --> ALERT
```

| Piece | Where | Evidence |
|---|---|---|
| Campaign runner (queue, rate limit, retries, callbacks) | `scripts/run_campaign.py`, `app/ratelimit.py` | 500 outlets: 808 dials, 184 calls at once in one process, 397 orders; calls stall when the model budget is too small |
| Learning loop | `app/learning.py` → `recommender.pick_cross_sell`, `pick_upsell`, `call_focus` | Simulated market, 1,000 outlets: next-day cross-sell acceptance 62% → 66%; refused upsells drop out; open complaints followed up first |
| Sales dashboard and field intelligence | `app/analytics.py`, `/dashboard` | Live scenario runs: 42 orders from 138 calls, ₹7 per order measured; ~₹1.5 lakh a month of sales at risk from distributor stock gaps |

---

## 8. Scaling to 5 lakh outlets called in a day

### 8.1 What the number means

5 lakh calls a day × 26 working days ≈ **1.3 crore calls a month** - enough to call a General Trade universe of
roughly 55–60 lakh outlets about twice a month.

### 8.2 Capacity maths (calling-window mix taken from the workbook)

```
Retailers by preferred window: 17-19 → 40%, 12-14 → 29%, 15-17 → 19%, 10-12 → 12%
Peak window 17:00-19:00: 40% × 5,00,000 = 2,00,000 calls in 120 minutes
Average connected call ≈ 2.5 minutes
Peak concurrent calls  = 2,00,000 × 2.5 / 120 ≈ 4,200
+ unanswered attempts and retries (~1.3 attempts per outlet) → plan for ~4,500–5,000 concurrent channels
Connected minutes per day ≈ 12.5 lakh
Lever: moving 20–25% of evening-window outlets to 15:00–17:00 (with consent) cuts the peak to ~3,400 channels
```

**What the prototype measured** (stand-in model, no API quota; `scripts/run_campaign.py`):

| Measured | Value | At the 5-lakh peak |
|---|---|---|
| Model requests per connected call | ~6 | 2,00,000 ÷ 120 min × 6 ≈ **10,000 model requests a minute**: the budget to buy and to enforce |
| Calls in progress at once, one server process | 184 | 4,200 ÷ 184 ≈ **23 processes** behind a load balancer |
| Cost per connected call, mid-size open model | ~₹2.1–2.3 | ≈ ₹11.5 lakh a day; a human telecaller costs ~₹23 a call (`docs/cost_measured.md`) |

The limit at scale is **provider capacity** (model, speech, telephony), not servers. The campaign runner shows
this: when the rate limit is set below what the peak needs, calls stall.

### 8.3 Production architecture

```mermaid
flowchart TB
    subgraph DATA["Data and planning (nightly + intraday)"]
        FEEDS["DMS / SFA / ERP feeds"] --> R360[("Retailer-360<br/>+ feature store")]
        STOCK["Distributor stock feeds"] --> INV["Inventory service<br/>reservations, freshness SLA"]
        R360 --> PLANNER["Call planner"] --> SCHED["Campaign scheduler<br/>per window, language, distributor"]
        CONSENT["Consent + DNC registry"] --> SCHED
    end

    subgraph VOICE["Real-time call path"]
        SCHED -- "call jobs" --> QUEUE[["Queue"]]
        QUEUE --> W["Stateless voice-agent workers, autoscaled<br/>VAD → streaming STT → dialogue manager + tools → streaming TTS"]
        PHONE(["Retailer phone"]) <--> CPAAS["CPaaS / SIP<br/>multi-carrier, compliant numbering"] <--> MEDIA["Media gateway<br/>streaming audio"] <--> W
        W <--> GW["LLM gateway<br/>routing, caching, fallbacks,<br/>shared rate limits"]
        W <--> REDIS[("Redis<br/>live call state")]
    end

    subgraph AFTER["After the call"]
        W --> BUS[["Event bus"]]
        BUS --> ORDERS["Order service<br/>system of record"] --> DMSA["Distributor adapters<br/>API / SFTP / order inbox"]
        BUS --> WA["WhatsApp order summary"]
        BUS --> DESK["Escalation desk<br/>CRM, warm transfer"]
        BUS --> BI["Analytics, QA on 100% of calls,<br/>A/B tests, learning"]
        W --> INV
    end
    BI -. learned weights .-> PLANNER
```

The prototype's modules map directly onto this: `planner` → call planner, `recommender` + `learning` → feature
store and recommendation service, `order_state`/`tools` → dialogue manager and order service, `oms_mock` →
distributor adapters, `data_store.reserve` / `state.reserve` → inventory service, `run_campaign` + `ratelimit` →
campaign scheduler and LLM gateway quotas, `state` → Redis call state, `analytics` → BI.

### 8.4 Scaling along each dimension the brief names

| Dimension | Challenge | Design response |
|---|---|---|
| Retailer base (100 → lakhs) | Throughput and the evening peak | Stateless workers, queues per window, briefs precomputed overnight, ~5,000 concurrent channels, rate limits per provider |
| Geographies | Regional prices, schemes, assortment, seasonality | Region config (catalogue, prices, rules); region-level recommendation models |
| Languages (10 in the data) | STT/TTS quality differs; code-mixing | One **language pack** per language (prompt, lexicon, voices, fixed lines, test set), released only when it passes its scenario suite; human fallback |
| Distributor networks | Different DMS systems; stock accuracy | Adapter interface; inventory freshness SLA; reservations; order inbox for distributors without APIs; restock alerts from lost demand |
| Operations | Escalations and quality | Human desk sized for ~5–8% of calls; automated QA on every call; field rep after 3 missed attempts |
| Cost | Per-minute charges at volume | Model routing, prompt and phrase caching, committed-use pricing, self-hosted speech for the largest languages |

### 8.5 Reliability at scale

**Built and demonstrated: shared call state (`STATE_BACKEND=redis`, `app/state.py`).** The servers keep no call
in memory: after every turn the call (conversation, cart, read-back and identity state) is saved to Redis, so the
next turn can go to any server behind the load balancer, and a call survives a server crash.

```mermaid
sequenceDiagram
    autonumber
    participant C as Console
    participant A as Server A
    participant B as Server B
    participant RD as Redis

    C->>A: turn 2 "ek darjan bhej do" (turn_id 2)
    A->>RD: take the call's lock (renewed while working)
    A->>A: adds 12 to the cart in memory
    Note over A: Server A crashes mid-turn
    C->>B: same turn again (turn_id 2)
    B->>RD: wait for the lock: A's expires within 5 s
    B->>RD: load the call as saved after turn 1
    B->>B: run turn 2 once: cart = 12
    B->>RD: save call + reply to turn 2 (one transaction)
    B-->>C: reply
    C->>B: turn 2 sent twice by mistake
    B->>RD: reply to turn 2 already saved
    B-->>C: same reply, tools not run again (cart still 12)
```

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
confirmed order goes to a database (the system of record); Redis holds only live calls, for an hour. Call logs
and task rows can repeat a line when a turn is replayed after a crash; orders and stock cannot.

Beyond the prototype: multiple carriers and speech vendors with failover; graceful degradation (shorter flows when
the model is slow, a WhatsApp order link when speech fails); per-language canary releases; dashboards by language,
distributor and model version.

### 8.6 Rollout

```mermaid
flowchart LR
    P["Pilot<br/>2 distributors · 2 languages<br/>~2,000 outlets · 300–500 calls/day"]
    RG["Regional<br/>5–6 languages<br/>~50,000 calls/day"]
    N["National<br/>10+ languages<br/>5,00,000 calls/day"]
    P -- "gate: conversion and order value vs control,<br/>complaint rate, cost per order" --> RG
    RG -- "gate: per-language quality,<br/>distributor integration, desk capacity" --> N
```

See [`roadmap.md`](roadmap.md) for what each stage needs, [`business_impact.md`](business_impact.md) for the
impact model, and [`cost_measured.md`](cost_measured.md) for measured cost per call.
