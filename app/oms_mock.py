"""Mock distributor Order Management System.

Demonstrates the integration contract: JSON order in, OMS reference out, idempotent on
`idempotency_key` (a retried POST never creates a duplicate order). The same function backs the
HTTP endpoint POST /oms/orders in server.py.
"""
from __future__ import annotations

import json
import threading

from app import config

_LEDGER = config.ORDERS_DIR / "oms_ledger.json"
_lock = threading.Lock()
REQUIRED_FIELDS = ("order_id", "idempotency_key", "retailer_id", "distributor_id", "lines", "total_value_inr",
                   "confirmation")


def _load() -> dict:
    if _LEDGER.exists():
        return json.loads(_LEDGER.read_text(encoding="utf-8"))
    return {}


def submit_order(order: dict) -> dict:
    missing = [f for f in REQUIRED_FIELDS if f not in order]
    if missing:
        return {"status": "REJECTED", "http_status": 422, "error": f"missing fields {missing}"}
    for line in order["lines"]:
        if line.get("qty_units", 0) <= 0:
            return {"status": "REJECTED", "http_status": 422, "error": f"invalid quantity on {line.get('sku_id')}"}
    with _lock:
        ledger = _load()
        key = order["idempotency_key"]
        if key in ledger:
            return {**ledger[key], "duplicate": True, "http_status": 200}
        ref = f"{order['distributor_id']}-SO-{len(ledger) + 1:05d}"
        status = "ACCEPTED" if order["confirmation"]["status"] == "CONFIRMED" else "ON_HOLD"
        ledger[key] = {"status": status, "oms_ref": ref, "order_id": order["order_id"]}
        _LEDGER.write_text(json.dumps(ledger, indent=2), encoding="utf-8")
        return {**ledger[key], "duplicate": False, "http_status": 201}
