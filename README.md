# AI Sales Telecaller for Marico General Trade (prototype)

A voice AI sales agent that calls a General Trade retailer in their language. It makes personalised,
inventory-aware recommendations, captures an explicitly confirmed order, and produces a structured order record
for the distributor's order system.

**Design principle: the LLM handles the conversation; deterministic code owns every business rule.** Stock limits,
prices, catalogue matching, the read-back-then-confirm gate, do-not-call and escalations are enforced in tested
Python, not in the prompt.

## For reviewers

**Slides:** [Solution presentation](docs/slides/Solution_Presentation.pdf) (5 slides: architecture, technology stack,
integrations) · [Scalability approach](docs/slides/Scalability_Approach.pdf) (3 slides: pilot to 5 lakh outlets
called a day, across geographies and languages).

**Demo video (3 min):** [watch on Google Drive](https://drive.google.com/file/d/1kORmAj8wvekT75-vBt2vCqWubN9ZK7oN/view?usp=sharing).
It shows a live call, the order it produces, the sales dashboard and the scale-out plan.

| Evaluation criterion (weight) | What to look at | Evidence |
|---|---|---|
| Working prototype and functional completeness (25%) | Call Console: greeting → identity → restock → one cross-sell / upsell → read-back → explicit yes → order JSON + OMS sync | All 12 capabilities in [requirements_compliance.md](docs/requirements_compliance.md); [Quick start](#quick-start) |
| Conversation quality and naturalness (20%) | 11 languages and Hinglish, colloquial quantities ("do darjan"), one question per turn, Indian voices | 42/42 live scenarios in [test_report.md](docs/test_report.md) |
| Business logic and personalisation (20%) | When to call, what and how much to recommend, when to cross-sell and escalate, learning from answers | Flow diagrams in [business_logic.md](docs/business_logic.md) |
| Technical architecture and integration (15%) | The AI talks, code owns every rule; idempotent order-system sync; shared call state in Redis | [architecture.md](docs/architecture.md) |
| Exception handling and reliability (10%) | The 6 surprise scenarios, misheard numbers, model fallback, a server killed mid-call | 250 tests (`pytest`, no API key); `scripts/crash_demo.py` |
| Commercial thinking and scalability (10%) | Cost per call measured, impact model, capacity to 5 lakh outlets a day, rollout gates | [business_impact.md](docs/business_impact.md), [impact_model.xlsx](docs/impact_model.xlsx), [cost_measured.md](docs/cost_measured.md), [roadmap.md](docs/roadmap.md) |

**A 5-minute tour:** run the [Quick start](#quick-start), open `http://localhost:8000`, pick **R064** and press
**Start call**; say *"haan ji"*, then *"Parachute 500 ml do darjan bhej do"*, then *"haan, confirm kar do"*. Then open the
**Sales dashboard** link. `pytest` checks everything else without an API key.

## How it works

```mermaid
flowchart LR
    D[("Retailers, history,<br/>stock, catalogue")] --> PL["Daily planner<br/>who to call, when, why"]
    PL --> CALL["Voice call in the<br/>retailer's language"]
    CALL <--> AG["AI agent<br/>conversation only"]
    AG <--> RULES["Business rules in code<br/>stock · price · confirm gate"]
    CALL --> OUT["Confirmed order JSON + CSV<br/>tasks · complaints · callbacks"]
    OUT --> DASH["Sales dashboard<br/>KPIs · field intelligence"]
    OUT --> LEARN["Learning loop<br/>offer answers, complaints"]
    LEARN --> PL
```

Full diagrams: [architecture](docs/architecture.md) · [business logic](docs/business_logic.md).

## Quick start

```bash
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt
cp .env.example .env                          # add a free GROQ_API_KEY (console.groq.com)
.venv/bin/python -m pytest                    # unit + scripted-agent + API tests, no API key needed
.venv/bin/uvicorn app.server:app --port 8000  # then open http://localhost:8000 in Chrome
```

In the **Call Console** pick a retailer (R064 is a good start), press **Start call** and talk; allow the
microphone when asked. Typing always works as a fallback.

| Other entry points | Command |
|---|---|
| Today's call plan + call briefs | `.venv/bin/python scripts/run_planner.py` |
| Text-only call in the terminal | `.venv/bin/python scripts/chat_cli.py R064` |
| Live scenario suite (uses LLM quota) | `.venv/bin/python scripts/run_scenarios.py --only S1,S2,S3,S4,S5,S6 --max-calls 80` |
| Impact model workbook | `.venv/bin/python scripts/build_impact_model.py` |
| Sales dashboard: the brief's six KPIs, distributor dispatch list, field intelligence (lost demand, restock alerts, competitors, complaints) | open `http://localhost:8000/dashboard` (also linked from the console) |
| Learning loop: day 2 learns from day 1's cross-sell and upsell answers; open complaints are followed up first, lapsed shops get a win-back call, small orders get one "anything else?" | `.venv/bin/python scripts/run_campaign.py --scale 20 --rpm 0 --latency 0.03 --learn-from outputs/campaign_runs/<day-1 run>` |
| Campaign runner: a whole calling day from the plan, many calls at once, rate limit, retries, callbacks (no API key) | `.venv/bin/python scripts/run_campaign.py --scale 10 --workers 200 --rpm 1200` |
| Measured cost per call from the call logs, projected to 5 lakh calls a day | `.venv/bin/python scripts/cost_report.py` → `docs/cost_measured.md` |
| Crash-recovery demo: two servers share calls in Redis, one is killed mid-turn (no API key) | `docker run -d --rm --name telecaller-redis -p 6379:6379 redis:7-alpine` then `.venv/bin/python scripts/crash_demo.py` |

**Models.** Runs on free tiers by default: Groq `openai/gpt-oss-120b`. When a model hits its free per-minute limit
or returns an error, `LLM_FALLBACK_CHAIN` moves the request to the next model (the same model on the other Groq keys, then Gemini
`gemini-3.5-flash-lite`, Groq `qwen3.8-27b`, Groq `gpt-oss-20b`); a rate-limited model rests until the provider
says it is free again. To use a paid model, set `LLM_PROVIDER=anthropic` and
`ANTHROPIC_API_KEY` in `.env`; nothing else changes. Free-tier limits add latency when requests fall back; a paid
tier removes that.

## What the brief asks for → where it is

| Capability (brief §4) | Where |
|---|---|
| Two-way voice interface | `web/` Call Console (Chrome speech recognition or Groq Whisper; browser voices, Sarvam voice where the browser has none), `app/server.py` |
| Retailer identification | `verify_identity` tool; call brief revealed only after the shop confirms (`app/agent.py`) |
| Preferred language + switching | fixed lines in 11 languages and switch detection in `app/language.py`; `set_language` tool |
| Personalisation, recommendations | `app/recommender.py` (replenish, substitute, 1 cross-sell, 1 upsell, with reasons) |
| Product discovery, pack sizes, colloquial quantities | `app/catalogue.py` ("ek darjan", "chhoti bottle", litres → packs, boxes never guessed) |
| Inventory awareness | `check_inventory`; out-of-stock and over-stock blocked in `app/order_state.py` |
| Validation, read-back, confirmation | `app/order_state.py` (cart versions, read-back gate, atomic stock reservation) |
| Structured order record + OMS integration | `outputs/orders/*.json`, `orders.csv`; idempotent `POST /oms/orders` (`app/oms_mock.py`) |
| Objections, callbacks, complaints, escalation, DNC | tools in `app/tools.py` → `outputs/tasks/*.csv` |
| When to call | `app/planner.py` → `outputs/call_plan_2026-11-20.csv` |

## Deliverables

| | Document |
|---|---|
| A. Working prototype | this repo ([Quick start](#quick-start); runs on free API keys) |
| B. Architecture + scaling to 5 lakh outlets a day | [`docs/architecture.md`](docs/architecture.md) |
| C. Business logic | [`docs/business_logic.md`](docs/business_logic.md) |
| D. Business impact | [`docs/business_impact.md`](docs/business_impact.md), [`docs/impact_model.xlsx`](docs/impact_model.xlsx) |
| E. Future roadmap | [`docs/roadmap.md`](docs/roadmap.md) |
| Slides (submission) | [`docs/slides/`](docs/slides/) |
| Requirements → evidence | [`docs/requirements_compliance.md`](docs/requirements_compliance.md) |
| Tests and data | [`docs/test_report.md`](docs/test_report.md), [`docs/data_audit.md`](docs/data_audit.md) |

## Layout

| Layer | Files | Role |
|---|---|---|
| Data | `app/data_store.py` | Loads the workbook; lookups; inventory ledger with atomic reservations |
| Business logic (no AI) | `app/planner.py`, `app/recommender.py`, `app/catalogue.py`, `app/order_state.py`, `app/timeparse.py` | When to call, what and how much, SKU and unit resolution, order state machine, callback times |
| Bridge | `app/tools.py` | The 15 tools the LLM may call; identity gate; task records |
| AI | `app/llm.py`, `app/agent.py`, `app/language.py`, `app/prompts/system.md` | Provider adapters + fallback chain, conversation loop, languages |
| Voice + API | `app/server.py`, `app/voice/stt.py`, `app/voice/tts.py`, `web/` | Call Console, call API, Whisper STT, Sarvam TTS, mock OMS endpoint |
| Integration | `app/oms_mock.py`, `app/records.py` | Idempotent mock distributor OMS; orders JSON/CSV; task CSVs; call logs |

## Outputs

- `outputs/call_plan_<date>.csv`: ranked calls with reason codes
- `outputs/call_briefs/R0xx.json`: per-retailer recommendations (3 demo samples committed; `run_planner.py` writes all 100)
- `outputs/scenario_runs/<timestamp>/`: live scenario-suite results and call logs behind `docs/test_report.md`
- `outputs/orders/*.json` and `orders.csv`: confirmed orders
- `outputs/tasks/*.csv`: callbacks, complaints, escalations, DNC, market insights, offers
- `outputs/messages/*.txt`: the WhatsApp-style order summary sent to the retailer (simulated)
- `outputs/call_logs/*.jsonl`: every turn, tool call, model, latency and token count

## Assumptions and limitations

- Simulation date 2026-11-20 (the date the data is measured to). Order value uses the distributor billing price;
  MRP is reference only. Box/case sizes are not in the data, so they are always clarified. No delivery dates are
  promised.
- All calls are simulated in the browser; no real numbers are dialled.
- Spoken replies use the browser's voices where it has one for the call language. **Microsoft Edge** has natural
  male and female voices for Hindi, Indian English, Bengali, Tamil, Telugu, Kannada, Malayalam, Marathi and Gujarati;
  Chrome on Linux has Hindi and English only, and no browser has Odia. Where the browser has no voice, the console
  uses the **Sarvam "Bulbul" voice** (`SARVAM_API_KEY` in `.env`; male `shubh`, female `ishita`), fetched through
  `/api/tts` so the key stays on the server. Settings → Voice engine can force Sarvam or browser-only. If Sarvam fails
  or its credit runs out, the console falls back to the browser voice, then to text. Sarvam has no Assamese voice, so
  Assamese calls are shown as text. Speech recognition works in Chrome or Edge; Groq Whisper covers all languages.
- Regional-language fixed lines (greeting, closing) should be reviewed by native speakers before a pilot.

### Cost figures: where ₹7 and ₹23 come from

The slides compare **₹7 vs ₹23 per connected call** (AI vs human). Both are the **base case** of the impact model
([`docs/impact_model.xlsx`](docs/impact_model.xlsx), built by `scripts/build_impact_model.py`; every input is editable).

**₹23.3: human telecaller, per connected call**

| Input | Base case | Basis |
|---|---:|---|
| Fully loaded cost of one in-house telecaller | ₹35,000 a month | Salary plus PF, seat, phone line, supervision, training and attrition (assumption, checked below) |
| Connected calls per telecaller | 60 a day | Assumption |
| Working days | 25 a month | Assumption |
| **Cost per connected call** | **₹35,000 ÷ (60 × 25) = ₹23.3** | |

The ₹23 figure is **deliberately conservative**, so the saving it implies is a floor, not a ceiling:

- **In-house salary:** AmbitionBox reports telecaller salaries in India of about ₹0.2–3.5 lakh a year, based on
  21.6k salaries ([AmbitionBox, Telecaller salary](https://ambitionbox.com/profile/telecaller-salary)). That is at most
  about ₹29k a month before overheads, so ₹35k all-in is a reasonable fully loaded figure.
- **Outsourced telecalling costs far more:** a dedicated call-centre agent in India costs **₹1,00,000–₹2,00,000 a
  month fully loaded**, and voice work costs **₹500–₹1,175 per agent hour**
  ([MyOperator, AI support agent vs outsourced call center, India 2026](https://myoperator.com/blog/ai-support-agent-vs-call-center-india-cost-2026),
  updated 20 Nov 2026). At 60 connected calls a day that is about **₹67–₹133 per connected call**, three to six times
  the ₹23 used here.

**₹7.0: AI telecaller, per connected call (all-in)**

| Part | Base case | ₹ per call |
|---|---|---:|
| Phone line | 2.5 min × ₹0.70 a minute (cloud-telephony list-price range) | 1.75 |
| Speech-to-text | 2.5 min × ₹0.45 a minute (Indian-language STT list-price range) | 1.13 |
| Text-to-speech | about 700 characters of agent speech | 1.70 |
| AI model (LLM) | mid-tier model at the **measured** tokens per call ([`docs/cost_measured.md`](docs/cost_measured.md)) | 0.60 |
| Servers and monitoring | assumption | 0.40 |
| Human escalations | 6% of calls × ₹23 human callback | 1.38 |
| **Total** | | **≈ ₹7.0** |

Only the AI model's token usage is measured from the prototype's calls; vendor prices are list-price ranges to be
confirmed with vendors in the pilot. The model also has a conservative case (₹12.1 vs ₹29.1) and an aggressive case
(₹4.6 vs ₹18.5). Even in the conservative case the AI costs less than half the human per call.
