# Business impact assessment (Deliverable D)

How the AI telecaller moves the six things the brief names: **retailer engagement, calling productivity, order
conversion, average order value, assortment penetration and cost per order.**

All figures are **illustrative assumptions** to be validated in a pilot. The full model, with live formulas and
three cases, is [`impact_model.xlsx`](impact_model.xlsx) (rebuild with `scripts/build_impact_model.py`).
Change any blue input and every result recalculates.

## 1. What changes, KPI by KPI

| KPI | How the agent moves it | Pilot measure | Illustrative target |
|---|---|---|---|
| **Retailer engagement** | Every due outlet is called every cycle, in its preferred window and language, by an agent that remembers its last order; open complaints are followed up before selling, and lapsed shops get a win-back call | % of outlets contacted per cycle; answer rate; retailer CSAT | Coverage from ~60% to > 90% |
| **Calling productivity** | Capacity follows demand (the 17:00–19:00 peak holds 40% of outlets); no fatigue | Connected calls per ₹ | 3–4× human |
| **Order conversion** | The planner calls when a retailer is due or close to a stock-out; a suggested quantity anchored on history; one-tap read-back and confirm | Orders per connected call | +5 percentage points |
| **Average order value** | One relevant cross-sell and one justified pack trade-up per call, only from in-stock items, both learning from answers; one "anything else?" when an order is well below the shop's usual | Order value; lines per order | +3–7% |
| **Assortment penetration** | White-space SKUs offered as small trial packs, scored on preferred brands and peer penetration | Distinct SKUs per outlet (workbook baseline: 10 of 20) | +1 SKU per outlet per quarter |
| **Cost per order** | Variable cost of a few rupees per call; humans handle only escalations | ₹ per order | 60–80% lower |
| *Guardrails (must not worsen)* | Read-back + confirm, stock-capped orders, DNC honoured, escalation on complaints | Disputes, returns, complaints, opt-outs | Disputes < 1%, opt-outs < 2% |

The agent also produces data a human telecaller rarely records: structured complaints, competitor promotions
(`market_insights.csv`), offer acceptance with reasons (`offers.csv`), and callback times.

## 2. Cost per call and per order

| ₹ | Conservative | Base | Aggressive |
|---|---:|---:|---:|
| AI cost per connected call (telephony, speech, LLM, infra, human escalations) | 12.1 | **7.0** | 4.6 |
| Human cost per connected call (fully loaded, ~60 connected calls a day) | 29.1 | **23.3** | 18.5 |
| AI cost per order | 34.5 | **17.4** | 10.3 |
| Human cost per order | 83.1 | **66.7** | 52.8 |
| **Cost per order saved** | 59% | **74%** | 81% |

The biggest swing factor is the LLM tier (₹0.2–3 per call). The prototype's measured usage is ~3–5k input tokens
per model request and roughly 6–12 requests per call (see `docs/test_report.md` and `outputs/call_logs/`).
Speech and telephony prices are list-price ranges and must be confirmed with vendors.

## 3. Business case per 1 lakh outlets per month (base case)

```
1,00,000 outlets × 2 calls × 70% connect         = 1,40,000 conversations
× 40% order conversion                            =   56,000 orders
× ₹2,500 average order (small-outlet assumption)  = ₹14.0 crore through the channel
× (5% order-value uplift + 3% recovered sales)    = ₹1.12 crore incremental sales
× 35% contribution margin (assumption)            = ₹39 lakh incremental contribution
AI variable cost: 1,40,000 × ₹7.0                 = ₹9.7 lakh
→ ~4× contribution over variable AI cost, before fixed costs (1.1× conservative, 10.7× aggressive)
```

## 4. At national scale: 5 lakh calls a day

| Per month (1.3 crore calls) | Conservative | Base | Aggressive |
|---|---:|---:|---:|
| AI variable cost | ₹15.7 cr | **₹9.0 cr** | ₹6.0 cr |
| Telecallers needed for the same volume | 9,100 | **8,300** | 7,700 |
| Human team cost | ₹36.4 cr | **₹29.2 cr** | ₹23.1 cr |

The bigger point is not replacing telecallers: a team of 8,000+ for this volume is impractical to hire, train and
manage. **The AI channel makes twice-a-month contact with every outlet feasible**, and frees the sales force for
relationships, merchandising and new outlets.

## 5. How the pilot proves it

- **Scope:** 2 distributors × 2 language clusters (e.g. Hindi belt and Tamil Nadu), ~2,000 outlets, 8–10 weeks.
- **Design:** randomise outlets into AI calling vs. business as usual, stratified by segment, outlet type and
  distributor; 2-week burn-in, then compare.
- **Go / no-go:** conversion ≥ human; order value +3% or more; disputes < 1%; opt-outs < 2%; cost per order ≤ 40%
  of human.
- **Quality loop:** automated review of every call, human review of a sample, weekly prompt/policy releases.

## 6. Key assumptions to validate

Connect rate, AI conversion vs. human, average order value of a typical outlet, contribution margin on incremental
sales, vendor prices for telephony/speech/LLM, and the escalation rate. Each is an input cell in
`impact_model.xlsx`.
