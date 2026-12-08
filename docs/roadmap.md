# Future roadmap: prototype to production (Deliverable E)

## Where the prototype stands

| Built and tested | Needed for production |
|---|---|
| End-to-end call in a browser: voice in/out, 11 languages of fixed lines, code-level language switching | Real telephony with streaming audio, natural Indian voices, per-language accuracy testing |
| Planner, recommender, order engine and guardrails on the synthetic workbook | Live feeds from DMS/SFA/ERP and distributor stock; a retailer-360 store |
| Mock OMS with an idempotent contract | Adapters to each distributor's DMS, or an order inbox |
| Logs, task records and a scenario suite | Monitoring, automated QA on every call, an A/B framework |
| Free-tier models with automatic fallback | Paid model capacity behind an LLM gateway with routing and quotas |

## Phases

| Phase | Timeline | What's needed | Exit criterion |
|---|---|---|---|
| **0. Foundations** | Weeks 0–4 | Data integration (retailer master, history, live distributor stock); consent and DNC registry; telecom compliance for automated calls; call-recording consent and privacy notices; telephony and speech vendor selection; 2 language packs; security review; QA framework | One distributor's live data flowing; compliance sign-off |
| **1. Controlled pilot** | Weeks 4–12 | A/B pilot on ~2,000 outlets (see `business_impact.md`); human escalation desk; daily QA; distributor order inbox; sales-team playbook (AI handles routine replenishment; salespeople focus on relationships, merchandising and new outlets) | Go/no-go metrics met |
| **2. Regional scale** | Months 3–6 | 5–6 languages, ~50,000 calls a day; inventory reservations in the live system; WhatsApp companion (order summary, catalogue, payment link); recommender v2 trained on pilot outcomes; A/B platform | Cost per order and dispute rate hold at 25× volume |
| **3. National scale** | Months 6–12 | 10+ languages, **5 lakh calls a day**; multiple carriers with failover; self-hosted speech for the largest languages; model routing; 24×7 operations; schemes and credit with human approval; incentives so distributor salespeople are not undercut | Stable at peak (~5,000 concurrent calls) |

## Workstreams across all phases

- **Data and integration:** DMS/SFA/ERP feeds, stock freshness SLA, distributor adapters.
- **AI quality and evaluation:** per-language scenario suites (the prototype's 29 scenarios are the seed),
  automated call review, release gates for prompts and models.
- **Telephony and compliance:** number series and registration for automated calls, consent capture, DNC sync,
  call-recording retention under the DPDP Act. Rules on automated/AI voice calls are changing, so legal review
  is needed before go-live.
- **Operations and people:** escalation desk sizing (~5–8% of calls), distributor onboarding, retailer education.
- **Security and privacy:** progressive disclosure (already in the prototype), data minimisation in prompts,
  access controls, audit logs.
- **Governance:** a written policy on what the agent may promise (no discounts, credit or delivery dates
  without approval), and a versioned prompt and policy registry.

## Biggest risks and mitigations

| Risk | Mitigation |
|---|---|
| Speech recognition quality in regional languages and noisy shops | Language packs released only after passing their test set; confidence-based repeat/escalate; WhatsApp fallback |
| Wrong orders damaging trust | Code-enforced read-back and confirmation, stock caps, value holds, WhatsApp summary after every order |
| Retailers rejecting a bot | Disclose it is an AI; human on request at any time; respect calling windows and DNC |
| Stale distributor stock | Reservation at confirm time; freshness SLA; "stock changed" handling already in the order engine |
| Channel conflict with distributor salespeople | Incentive design and clear split of responsibilities |
