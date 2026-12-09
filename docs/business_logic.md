# Business logic (Deliverable C)

How the agent decides **when to call, what to recommend, how much, when to cross-sell and when to escalate**.

All of these decisions are made by **deterministic, unit-tested Python**, not by the language model. The LLM
runs the conversation and calls tools; the rules below sit behind those tools and cannot be talked around.
Every threshold lives in [`app/config.py`](../app/config.py), and every decision carries a **reason code**
that is shown in the call plan and the Call Console.

Simulation date: **20 Nov 2026**. Every `Days_Since_Last_Order` and every inventory snapshot in the workbook is
measured to that day.

---

## 1. When to call: the Call Planner (`app/planner.py`)

Runs as a daily batch → `outputs/call_plan_2026-11-20.csv` (ranked list with reasons) and one call brief per
retailer in `outputs/call_briefs/`.

```mermaid
flowchart TD
    A(["Every retailer, every morning"]) --> DNC{"Do-not-call?"}
    DNC -- yes --> X1["Excluded: DNC"]
    DNC -- no --> REC{"Ordered in the last<br/>max(3, half a cycle) days?"}
    REC -- yes --> X2["Excluded: recent order"]
    REC -- no --> STK{"Any usual product in stock<br/>at its distributor?"}
    STK -- no --> X3["Excluded: nothing to sell"]
    STK -- yes --> DUE{"80% of the ordering cycle passed,<br/>or 2 top products nearly out<br/>and 60% passed?"}
    DUE -- no --> X4["Not due yet"]
    DUE -- yes --> P["CALL, with a priority score 0-100"]
    P --> W["Slotted into the retailer's preferred<br/>calling window, by priority"]
    W --> D["Day's plan on 20 Nov 2026:<br/>50 to call · 33 recent · 14 not due · 3 DNC"]
```

**Hard filters (any one excludes the retailer today):**

| Filter | Rule | Reason code |
|---|---|---|
| Do-not-call | `Do_Not_Call_Flag = Yes`, or a DNC request captured on an earlier call (checked again at dial time) | `EXCLUDED:DNC` |
| Ordered recently | last order less than `max(3, 0.5 × Purchase_Frequency_Days)` days ago | `EXCLUDED:RECENT_ORDER` |
| Nothing to sell | none of the retailer's usual SKUs is in stock at its mapped distributor | `EXCLUDED:NO_STOCK_AT_DISTRIBUTOR` |
| Not due | < 80% of the ordering cycle has passed, and fewer than 2 top SKUs are close to running out | `NOT_DUE_YET` |

**Call today if** `cycle_ratio = days since last order ÷ Purchase_Frequency_Days ≥ 0.8`, **or** at least 2 of the
retailer's top-5 SKUs (by value) have ≤ 3 days of estimated cover left and at least 60% of the cycle has passed.
The depletion estimate is noisy in synthetic data, so on its own it cannot trigger a call early.

**Priority score (0–100)** orders calls within each preferred calling window:

```
Priority = 100 × (0.35·Due + 0.25·Value + 0.20·Opportunity + 0.10·Lapse + 0.10·StockFit)

Due         = min(cycle_ratio, 1.5) / 1.5, +0.2 if top SKUs are at stock-out risk (capped at 1)
Value       = percentile rank of Typical_Order_Value_INR
Opportunity = 0.5·(has a cross-sell) + 0.25·(has an upsell) + 0.25·(workbook cross-sell label validated)
Lapse       = share of SKUs whose last order was smaller than the previous one
StockFit    = share of the recommended basket in stock at the mapped distributor
```

Calls are then **slotted by the retailer's preferred window** (10–12, 12–14, 15–17, 17–19) and by priority
within it. Calls are never placed or scheduled outside 10:00–19:00.

**Result on the data (20 Nov 2026):** 50 retailers to call, 33 excluded as recently ordered, 14 not yet due,
3 excluded as DNC (including R001 "Sharma Traders", the retailer in the brief's sample dialogue).
Example reason string for R064: `NEARLY_DUE(14d/15d) | STOCKOUT_RISK:P003,P001,P006 | XSELL:P016 |
UPSELL:P013->P012 | TREND_DOWN(70% of SKUs) | DIST_OOS:P002`.

**During the day:** "busy, call after 5" creates a callback at the parsed time (`app/timeparse.py`, e.g.
"kal shaam 5 baje" → next day 17:00); a dropped call with an unconfirmed cart creates a callback task; a DNC
request is honoured immediately and on every later plan.

---

## 2. What to recommend (`app/recommender.py`)

Each call starts with a pre-computed **call brief**. The LLM sees it only after the person on the line has
confirmed they are the shop (privacy).

```mermaid
flowchart LR
    H[("The shop's own<br/>purchase history")] --> RP["1. Replenish<br/>top 4 by need, in stock"]
    RP --> ASK{"Asks for an<br/>out-of-stock product?"}
    ASK -- yes --> SUB["2. Offer one substitute<br/>other pack, then sister brand"]
    ASK -- no --> XS
    SUB --> XS["3. One cross-sell<br/>new to the shop, in stock, scored,<br/>learning from past answers"]
    XS --> UP["4. One upsell<br/>bigger pack, only if justified"]
```

1. **Replenishment (the core of the call).** SKUs from the retailer's own history, ranked by
   `need_ratio = days since last order ÷ expected cover days` (ties broken by monthly value). The top 4 **that
   are in stock at the mapped distributor** are discussed first.
2. **Substitute, only when asked for an out-of-stock SKU.** Same product in another pack, then a Marico
   sister brand (e.g. Parachute 200 ml → Nihar Naturals 200 ml). It is *offered*, never added automatically.
   Out-of-stock SKUs cannot be added to an order at all.
3. **One cross-sell (new to the store).** Scored across SKUs the retailer does not buy and the distributor has:
   matches the workbook's `Cross_Sell_Opportunity` label *after validating it against history* (+3),
   a stated preferred brand (+2), a brand they already sell (+1.5), an adjacent category (+1, e.g. coconut oil →
   personal care, edible oil → foods), and penetration among peers in the same segment.
4. **One upsell (pack trade-up), only when justified.** Small pack → bigger pack of the same product, scored
   on: small pack short at the distributor (≤ 15), the retailer's velocity (≥ 8 a month), and ≥ 5% saving per
   ml/g. Offered only if the score reaches 2.

> **Why validate the workbook label?** The `Cross_Sell_Opportunity` labels often contradict purchase history
> (e.g. "trade-up to 500 ml" for a shop that already buys 500 ml). Pitching it as written would sound uninformed,
> so the label is reclassified first (`validate_cross_sell_label`).

---

## 3. How much to recommend

```mermaid
flowchart LR
    M["daily rate =<br/>monthly average ÷ 30"] --> OH["on hand =<br/>last order − daily rate × days since"]
    OH --> Q["suggested =<br/>daily rate × (cycle + safety days) − on hand"]
    Q --> T{"Trend up?"}
    T -- yes --> U["+10%"] --> CL
    T -- no --> CL["Clamp: MOQ ≤ qty ≤ distributor stock"]
    CL --> SAY["Agent anchors on history, then asks;<br/>what the retailer says wins"]
```

```
daily_rate     = Average_Monthly_Quantity_Units / 30
est_on_hand    = max(0, Last_Order_Quantity − daily_rate × Days_Since_Last_Order)
suggested_qty  = ceil( daily_rate × (Purchase_Frequency_Days + safety_days) − on_hand )
                 safety_days = 3 (urban) / 5 (Rural / Semi-urban)
                 +10% if the trend is up (last > previous and last > monthly average)
                 clamped to: MOQ ≤ qty ≤ distributor stock net of reservations
cross-sell trial qty = max(3, 35% of the peer median monthly quantity); ≥ 12 for sachets ≤ ₹30
```

Computed without intermediate rounding: a test recalculates all 1,000 rows with exact fractions and requires an
exact match. The minimum is 1, not 0: a well-stocked SKU still gets the smallest suggestion, ranked last, and the
agent asks about current stock before suggesting anything (91 rows of the data fall in this case).

The agent **anchors on history and then asks**: "Last time you took 9, you usually sell about 16 a month.
Shall I send 10?" What the retailer says about current stock always overrides the estimate.

**Worked example: R064 Mahalaxmi Agency, Parachute 500 ml (P001).** Average 16 a month → 0.53 a day. Last order 9,
32 days ago → estimated on-hand 0. Cycle 15 days + 3 safety days → **10 suggested**. Distributor D007 has 26,
so no clamp.

**Order-value guardrails:** a basket above **2.5×** the shop's `Typical_Order_Value_INR` is read back with the
total stressed; above **4×** the order is accepted but held as `PENDING_HUMAN_VERIFICATION` with a 2-hour review
task.

---

## 4. When to cross-sell

```mermaid
flowchart TD
    S{"Core replenishment captured,<br/>or stocked up but engaged?"} -- no --> N1["Not yet"]
    S -- yes --> C{"Complaint on this call,<br/>or mood negative?"}
    C -- yes --> N2["No offer"]
    C -- no --> O{"Cross-sell already<br/>offered this call?"}
    O -- yes --> N3["Refused by code:<br/>offer_limit_reached"]
    O -- no --> OF["Offer the brief's one cross-sell:<br/>in stock, with a trial quantity"]
    OF --> LOG["Answer logged to offers.csv"] --> L["Tomorrow's cross-sell choice<br/>learns from it"]
```

All of these must be true (system prompt + tool limits):

- The core replenishment is captured, or the retailer is stocked up but still engaged. **Never open with a
  cross-sell.**
- No complaint on this call and the mood is neutral or positive.
- The item is relevant (scored above) and **in stock**.
- At most **1 cross-sell and 1 upsell per call**. A second offer is **refused by code** (`record_offer` returns
  `offer_limit_reached`). A declined offer is logged with the reason and never repeated in the call.

Every offer and response is written to `outputs/tasks/offers.csv` (an offered product that is added to the order
is logged as accepted automatically), and the next day's offers learn from it (`app/learning.py`): each product's
acceptance rate, per segment when there are at least 5 answers, is smoothed towards a 35% prior and added to the
offer's score: `8 × (rate − 0.35)` for the cross-sell, so strong evidence can outweigh a guess such as the workbook
label, and `3 × (rate − 0.35)` for the upsell, so a pack trade-up that shops keep refusing drops below the offer
threshold. With no answered offers the term is 0 and the choice is unchanged. In a simulated market (each product
with its own hidden acceptance rate, 1,000 outlets a day), learning from one day of answers raised cross-sell
acceptance on the next day from 62% to 66% over about 840 offers.

### Basket check

When `get_order_summary` finds the order below **60% of the shop's typical order value** and some of the shop's
usual, in-stock products are missing, it holds the read-back once and tells the agent to ask one light question:
"is anything else running low, for example X or Y?". Whatever the answer, the read-back follows; the question is
asked at most once per call (`OrderSession.basket_gap`, `BASKET_CHECK_SHARE`).

### What the call opens with (`call_focus` in the brief)

```mermaid
flowchart TD
    V(["Identity confirmed"]) --> C{{"Complaint logged on an earlier call<br/>in the last 30 days?"}}
    C -- yes --> F1["Acknowledge it, ask if resolved<br/>no cross-sell or upsell this call"]
    C -- no --> L{{"No order for more than<br/>2 ordering cycles?"}}
    L -- yes --> F2["Win-back: we missed your order,<br/>is everything fine? note any reason"]
    L -- no --> N["Normal call: restock first"]
    F1 --> N
    F2 --> N
```

The planner shows these as `OPEN_COMPLAINT:<id>` and `WIN_BACK(<days>d/<cycle>d)` reasons, and the Call Console
shows them under "Why call today".

---

## 5. When to escalate to a human

```mermaid
flowchart TD
    T(["Retailer turn"]) --> P{"Asks for a person?"}
    P -- yes --> E1["Escalation, 4 h"]
    P -- no --> CO{"Complaint about<br/>a past order?"}
    CO -- yes --> E2["Complaint + escalation, 4 h,<br/>ticket number given"]
    CO -- no --> DS{"Discount, scheme<br/>or credit?"}
    DS -- yes --> E3["Sales team, 24 h,<br/>nothing promised"]
    DS -- no --> AN{"Angry or abusive?"}
    AN -- yes --> E4["Close politely,<br/>urgent escalation, 1 h"]
    AN -- no --> CL{"Same item misunderstood<br/>twice?"}
    CL -- yes --> E5["Offer a callback<br/>from a person, 4 h"]
    CL -- no --> GO["Continue the call"]
```

| Trigger | What the agent does | SLA (code) |
|---|---|---|
| Retailer asks for a person (CS10) | Never blocks it; creates an escalation and promises a callback | 4 h |
| Complaint about a past order (CS06) | Apologises, logs a complaint **and** an escalation, gives the ticket number, then gently asks about today's order | 4 h |
| Discount, scheme or credit request (CS08) | Promises nothing; routes to the sales team | 24 h |
| Speech recognition unsure (CS18) | The turn is flagged to the model; no order line may come from it; asks to repeat | - |
| The same item fails clarification twice | Tool adds an escalation hint; agent offers a callback from a person | 4 h |
| Angry or abusive retailer | Closes politely; urgent escalation | 1 h |
| Order above 4× typical value | Order held for verification | 2 h |
| Wrong person on the line (CS15) | Reveals nothing about the shop; apologises and ends | next attempt |

Escalations are written to `outputs/tasks/escalations.csv` with reason, urgency and SLA, ready for a CRM queue.

---

## 6. Rules the model cannot break

| Rule | Enforced in |
|---|---|
| Only catalogue SKUs; never invent a product | `catalogue.search_products`, `order_state.add_or_update_line` |
| Quantity ≤ distributor stock (net of reservations); stock reserved atomically on confirm | `order_state`, `data_store.reserve` |
| Out-of-stock SKUs cannot be ordered | `order_state` |
| Box/case never converted without the retailer stating pieces per box; a later change without "box" is in pieces | `catalogue.normalise_quantity`, `tools._add_or_update_line` |
| Price = `Distributor_Billing_Price_INR` × quantity, computed in code; MRP is reference only | `order_state` |
| Confirmation only after a full read-back of the **current** cart, and only on the retailer's next turn | `order_state.confirm` |
| The agent never tells a retailer an order exists unless `confirm_order` created it (reply checked in code) | `agent._run_loop`, `language.claims_order_placed` |
| History and prices revealed only after identity is confirmed | `agent.system_prompt`, `tools.execute_tool` |
| Max 1 cross-sell + 1 upsell (an offer is also counted when the agent names the brief's product) | `tools._record_offer`, `agent._note_spoken_offers` |
| A read-back counts only if the summary tool ran or the spoken reply states every line and the total | `agent._note_spoken_readback` |
| One silence never ends a call; two in a row end it and schedule a retry | `agent._silence` |
| A reply never claims an item was added unless it is in the cart | `agent._false_add_claims` |
| A complaint about an earlier order is always logged and escalated (by code if the model does not) | `language.complaint_category`, `agent._run_loop` |
| Only items the retailer asked for or agreed to can enter the order: a new line needs the product named in the retailer's last two turns, or offered by the agent and not refused | `tools._retailer_consented` |
| A "yes" that also asks for a change ("haan, lekin Saffola hata do", "make it 12") does not confirm the order | `order_state.requests_change` |
| A "no" that gives another number ("nahi, 10 bhejo" after "19 bhej doon?") is a counter-offer and adds that number in one step; "10 bhi nahi chahiye" stays a no | `tools._retailer_consented`, `tools.stated_quantities` |
| Fewer than the retailer asked for (typically "only 19 in stock" when they wanted 20) is added only after they say yes | `tools._add_or_update_line` |
| A suggested quantity comes from the Brief: a question offering one Brief product may only name its suggested quantity, last order, monthly average, stock, a quantity already in the order or a number the retailer said; anything else is replaced with the suggestion before it is spoken | `agent._fix_invented_quantities` |
| One question per reply (the latest); bracketed asides are never spoken; the agent's own verb forms match its voice's gender and the retailer is always addressed with the respectful "aap … sakte hain" | `language.one_question`, `agent.speakable`, `language.gendered`, `language.polite_address` |
| Identity needs a spoken yes (or the shop's name) from the person; "hello?" or stock talk is not enough. A clear yes to "is this <shop>?" confirms it in code even if the model skips the tool; someone else at the shop ("main unka beta hoon") or unclear speech is left to the conversation. The call is placed to the shop's own contact ID | `tools._verify_identity`, `language.confirms_identity`, `agent.respond` |
| Order numbers are unique even when two calls confirm at once | `order_state.next_order_id` |
| A turn stops calling further models after a time budget (`TURN_TIME_BUDGET_S`, 20 s) and says a holding line | `agent._chat` |
| Vague amounts ("thoda zyada"), unclear speech, and boxes without a stated box size never become a quantity | `tools._add_or_update_line`, `tools.execute_tool` |
| DNC checked at planning and again at dial time | `planner`, `agent.start` |
| Asking for a person ("kisi insaan se baat karni hai", "sales wale ko bolo") always creates a human escalation, even if the model books a callback | `tools._schedule_callback` |
| Competitor news (a competitor brand with a scheme, price or other remark) is always recorded as a market insight for the sales team | `agent._run_loop` |
