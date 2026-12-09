"""Writes the structured outputs of a call: orders (JSON + flat CSV) and task records (CSV)."""
from __future__ import annotations

import csv
import json
import threading
from pathlib import Path

from app import config

_lock = threading.Lock()

TASK_FILES = {
    "callback": ("callbacks.csv", ["task_id", "created_at", "call_id", "retailer_id", "retailer_name",
                                   "callback_at", "requested_text", "reason"]),
    "complaint": ("complaints.csv", ["task_id", "created_at", "call_id", "retailer_id", "retailer_name",
                                     "category", "details", "reference", "escalation_id"]),
    "escalation": ("escalations.csv", ["task_id", "created_at", "call_id", "retailer_id", "retailer_name",
                                       "reason", "urgency", "sla_hours", "details"]),
    "dnc": ("dnc_updates.csv", ["task_id", "created_at", "call_id", "retailer_id", "retailer_name", "reason"]),
    "insight": ("market_insights.csv", ["task_id", "created_at", "call_id", "retailer_id", "retailer_name",
                                        "insight_type", "brand", "details"]),
    "offer": ("offers.csv", ["task_id", "created_at", "call_id", "retailer_id", "retailer_name",
                             "offer_type", "sku_id", "response", "reason"]),
}
ORDER_CSV_FIELDS = ["order_id", "created_at", "retailer_id", "distributor_id", "sku_id", "product", "pack_size",
                    "qty_units", "unit_price_inr", "line_value_inr", "source", "order_total_inr", "status",
                    "oms_ref"]


def _append_csv(path: Path, fields: list[str], row: dict) -> None:
    new = not path.exists()
    with path.open("a", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, fieldnames=fields, extrasaction="ignore")
        if new:
            writer.writeheader()
        writer.writerow(row)


def write_task(kind: str, row: dict) -> None:
    filename, fields = TASK_FILES[kind]
    with _lock:
        _append_csv(config.TASKS_DIR / filename, fields, row)


def write_order(order: dict) -> Path:
    path = config.ORDERS_DIR / f"{order['order_id']}.json"
    with _lock:
        replay = path.exists()          # the same order written again (a retried turn): no second CSV row
        path.write_text(json.dumps(order, indent=2, ensure_ascii=False), encoding="utf-8")
        for line in ([] if replay else order["lines"]):
            _append_csv(config.ORDERS_DIR / "orders.csv", ORDER_CSV_FIELDS, {
                **line, "order_id": order["order_id"], "created_at": order["created_at"],
                "retailer_id": order["retailer_id"], "distributor_id": order["distributor_id"],
                "order_total_inr": order["total_value_inr"], "status": order["confirmation"]["status"],
                "oms_ref": order.get("oms_sync", {}).get("oms_ref", "")})
    return path


def order_summary_message(order: dict) -> str:
    """WhatsApp-style order summary sent to the retailer after confirmation (simulated: saved, not sent)."""
    lines = [f"Marico order {order['order_id']} confirmed",
             f"Shop: {order['retailer_name']} ({order['retailer_id']}) | Distributor: {order['distributor_id']}"]
    for ln in order["lines"]:
        lines.append(f"- {ln['product']} {ln['pack_size']} x {ln['qty_units']} = Rs {ln['line_value_inr']:,}")
    lines.append(f"Total: Rs {order['total_value_inr']:,} (distributor billing price)")
    if order["confirmation"]["status"] != "CONFIRMED":
        lines.append("Status: a sales colleague will verify this order before dispatch.")
    lines.append("Reply HELP to speak to the sales team.")
    return "\n".join(lines)


def write_message(order: dict) -> dict:
    text = order_summary_message(order)
    path = config.MESSAGES_DIR / f"{order['order_id']}.txt"
    with _lock:
        path.write_text(text, encoding="utf-8")
    return {"channel": "whatsapp", "status": "SIMULATED", "to": order["retailer_id"], "text": text}


def append_call_log(call_id: str, event: dict) -> None:
    with _lock:
        with (config.CALL_LOGS_DIR / f"{call_id}.jsonl").open("a", encoding="utf-8") as f:
            f.write(json.dumps(event, ensure_ascii=False, default=str) + "\n")
