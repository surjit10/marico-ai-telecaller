# Data audit - Marico synthetic workbook

## Fixed simulation date
- **Finding:** Order_Date + Days_Since_Last_Order = 2026-11-20 for all rows; inventory Last_Updated = 2026-11-20.
- **How the agent handles it:** Simulation runs as of 2026-11-20.

## Do-Not-Call retailers
- **Finding:** R001 Sharma Traders (Jaipur), R025 Ganesh Daily Needs (Ahmedabad), R082 Patel Super Store (Lucknow) - R001 'Sharma Traders' matches the brief's sample 'Sharma ji' call.
- **How the agent handles it:** Excluded by the planner and blocked again at call start.

## Non-unique retailer names
- **Finding:** 42 retailers share 20 names; same name AND city: Friends Kirana Store (Bhubaneswar), City Traders (Hyderabad).
- **How the agent handles it:** Each call is placed to the shop's own Synthetic_Contact_ID (a call can be started from the contact ID), so same-name shops are never confused; the person must still say yes to the shop name before anything is disclosed.

## Purchase history is a summary table
- **Finding:** Rows per retailer: [10]; one row per retailer-SKU. SKU penetration 43%-57%.
- **How the agent handles it:** Use last/previous/average for trend and reorder maths; 50% assortment = cross-sell headroom.

## Cross-sell labels contradict history
- **Finding:** 59 retailers are tagged with a cross-sell/trade-up target they already buy (e.g. all 'Saffola Oats cross-sell' retailers already buy oats).
- **How the agent handles it:** Each label is re-validated against history (replenish / trade_up / new_to_store) before pitching.

## Stated preference differs from behaviour
- **Finding:** 32 retailers list a preferred brand they never bought.
- **How the agent handles it:** Used as a positive cross-sell signal.

## Stock contention
- **Finding:** 16 distributor-SKU pairs out of stock, 43 low (1-15); 80 history lines point at an SKU that is out of stock at the mapped distributor.
- **How the agent handles it:** Live stock check, atomic reservation at confirmation, substitutes offered, never above stock.

## Pricing and units
- **Finding:** Billing price / MRP = [0.8] for every SKU (uniform 20% retailer margin); MOQ values [1]; no box/case size column.
- **How the agent handles it:** Margin used as a pitch fact; 'box/peti/carton' always clarified, never converted.

## Depletion signal is noisy
- **Finding:** 509 of 1000 lines are estimated to be already empty.
- **How the agent handles it:** Used for ranking only; the agent asks the retailer about current stock.

## Calling windows
- **Finding:** 17:00-19:00: 40%, 12:00-14:00: 29%, 15:00-17:00: 19%, 10:00-12:00: 12%.
- **How the agent handles it:** Capacity sized for the evening peak; calls slotted inside each retailer's window.

## Documentation vs data
- **Finding:** Workbook README says 100 inventory rows and 20 scenarios; actual 200 rows and 19 scenarios.
- **How the agent handles it:** Noted; own scenarios CS20-CS23 added.
