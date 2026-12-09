"""Data layer: loads the synthetic workbook once and serves typed lookups.

All data is held in memory (100 retailers, 20 SKUs) with a thread-safe ledger for stock reservations.
In production this would be backed by a retailer-360 store and an inventory service behind the same
interface (see docs/architecture.md).
"""
from __future__ import annotations

import csv
import threading
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

import pandas as pd

from app import config

REQUIRED_COLUMNS = {
    "Retailer_Master": ["Retailer_ID", "Retailer_Name", "City", "State", "Preferred_Language", "Outlet_Type",
                        "Retailer_Segment", "Distributor_ID", "Synthetic_Contact_ID", "Estimated_Monthly_Sales_INR"],
    "Product_Master": ["SKU_ID", "Brand", "Product_Name", "Pack_Size", "Category", "MRP_INR",
                       "Distributor_Billing_Price_INR", "Selling_Unit", "MOQ_Units"],
    "Purchase_History": ["Transaction_ID", "Retailer_ID", "SKU_ID", "Order_Date", "Last_Order_Quantity_Units",
                         "Previous_Order_Quantity_Units", "Average_Monthly_Quantity_Units", "Days_Since_Last_Order"],
    "Distributor_Inventory": ["Distributor_ID", "SKU_ID", "Available_Stock_Units", "Stock_Status", "Last_Updated"],
    "Retailer_Preferences": ["Retailer_ID", "Preferred_Calling_Window", "Preferred_Language", "Preferred_Brands",
                             "Purchase_Frequency_Days", "Typical_Order_Value_INR", "Cross_Sell_Opportunity",
                             "Do_Not_Call_Flag"],
    "Call_Scenarios": ["Scenario_ID", "Scenario_Name", "Retailer_Statement_or_Setup", "Expected_Agent_Behaviour",
                       "Pass_Criteria"],
}


def parse_pack_size(pack: str) -> tuple[float, str]:
    """'500 ml' -> (500, 'ml'); '1 litre' -> (1000, 'ml'); '1 kg' -> (1000, 'g'); '40 g' -> (40, 'g')."""
    text = str(pack).strip().lower()
    num = float("".join(ch for ch in text if ch.isdigit() or ch == "."))
    if "litre" in text or "liter" in text or text.endswith(" l"):
        return num * 1000, "ml"
    if "kg" in text:
        return num * 1000, "g"
    if "ml" in text:
        return num, "ml"
    return num, "g"


@dataclass(frozen=True)
class Product:
    sku_id: str
    brand: str
    name: str
    pack_size: str
    category: str
    mrp: int
    price: int            # distributor billing price (used for order value)
    selling_unit: str
    moq: int
    size_base: float      # ml or g
    size_unit: str        # "ml" | "g"

    @property
    def is_liquid(self) -> bool:
        return self.size_unit == "ml"

    @property
    def label(self) -> str:
        return f"{self.name} {self.pack_size}"

    def to_dict(self) -> dict:
        return {"sku_id": self.sku_id, "product": self.name, "brand": self.brand, "pack_size": self.pack_size,
                "category": self.category, "price_inr": self.price, "mrp_inr": self.mrp,
                "margin_per_unit_inr": self.mrp - self.price, "selling_unit": self.selling_unit, "moq": self.moq}


class DataStore:
    """Read-only master data, a stock reservation ledger and the runtime DNC list."""

    def __init__(self, path: Path = config.DATA_PATH):
        if not Path(path).exists():
            raise FileNotFoundError(f"Workbook not found at {path}. Copy Marico_Synthetic_Data.xlsx into data/.")
        sheets = pd.read_excel(path, sheet_name=None)
        for sheet, cols in REQUIRED_COLUMNS.items():
            if sheet not in sheets:
                raise ValueError(f"Sheet '{sheet}' missing from workbook")
            missing = [c for c in cols if c not in sheets[sheet].columns]
            if missing:
                raise ValueError(f"Sheet '{sheet}' is missing columns {missing}")
        self.frames = sheets
        self._lock = threading.Lock()

        # products
        self.products: dict[str, Product] = {}
        for r in sheets["Product_Master"].itertuples(index=False):
            size, unit = parse_pack_size(r.Pack_Size)
            self.products[str(r.SKU_ID)] = Product(
                sku_id=str(r.SKU_ID), brand=str(r.Brand), name=str(r.Product_Name), pack_size=str(r.Pack_Size),
                category=str(r.Category), mrp=int(r.MRP_INR), price=int(r.Distributor_Billing_Price_INR),
                selling_unit=str(r.Selling_Unit), moq=int(r.MOQ_Units), size_base=size, size_unit=unit)

        # retailers (master + preferences merged)
        prefs = sheets["Retailer_Preferences"].set_index("Retailer_ID")
        self.retailers: dict[str, dict] = {}
        self.contact_index: dict[str, str] = {}
        for r in sheets["Retailer_Master"].itertuples(index=False):
            rid = str(r.Retailer_ID)
            p = prefs.loc[rid]
            self.retailers[rid] = {
                "retailer_id": rid, "name": str(r.Retailer_Name), "city": str(r.City), "state": str(r.State),
                "language": str(r.Preferred_Language), "outlet_type": str(r.Outlet_Type),
                "segment": str(r.Retailer_Segment), "distributor_id": str(r.Distributor_ID),
                "contact_id": str(r.Synthetic_Contact_ID), "est_monthly_sales_inr": int(r.Estimated_Monthly_Sales_INR),
                "calling_window": str(p["Preferred_Calling_Window"]),
                "preferred_language_pref_sheet": str(p["Preferred_Language"]),
                "preferred_brands": [b.strip() for b in str(p["Preferred_Brands"]).split(",") if b.strip()],
                "purchase_frequency_days": int(p["Purchase_Frequency_Days"]),
                "typical_order_value_inr": int(p["Typical_Order_Value_INR"]),
                "cross_sell_label": str(p["Cross_Sell_Opportunity"]),
                "dnc_flag": str(p["Do_Not_Call_Flag"]).strip().lower() == "yes",
            }
            self.contact_index[str(r.Synthetic_Contact_ID)] = rid

        # purchase history
        self.history: dict[str, list[dict]] = {rid: [] for rid in self.retailers}
        for r in sheets["Purchase_History"].itertuples(index=False):
            self.history[str(r.Retailer_ID)].append({
                "sku_id": str(r.SKU_ID), "order_date": str(r.Order_Date)[:10],
                "last_qty": int(r.Last_Order_Quantity_Units), "prev_qty": int(r.Previous_Order_Quantity_Units),
                "avg_monthly_qty": int(r.Average_Monthly_Quantity_Units),
                "days_since": int(r.Days_Since_Last_Order)})

        # inventory snapshot + ledger
        self._stock: dict[tuple[str, str], int] = {}
        self.stock_status: dict[tuple[str, str], str] = {}
        for r in sheets["Distributor_Inventory"].itertuples(index=False):
            key = (str(r.Distributor_ID), str(r.SKU_ID))
            self._stock[key] = int(r.Available_Stock_Units)
            self.stock_status[key] = str(r.Stock_Status)
        self._reserved: dict[tuple[str, str], int] = {}

        self.runtime_dnc: set[str] = self._load_runtime_dnc()

    # ------------------------------------------------------------------ lookups
    def retailer(self, retailer_id: str) -> dict:
        if retailer_id not in self.retailers:
            raise KeyError(f"Unknown retailer {retailer_id}")
        return self.retailers[retailer_id]

    def retailer_by_contact(self, contact_id: str) -> dict | None:
        rid = self.contact_index.get(contact_id)
        return self.retailers.get(rid) if rid else None

    def product(self, sku_id: str) -> Product | None:
        return self.products.get(str(sku_id).strip().upper())

    def retailer_history(self, retailer_id: str) -> list[dict]:
        return self.history.get(retailer_id, [])

    def is_dnc(self, retailer_id: str) -> bool:
        return self.retailer(retailer_id)["dnc_flag"] or retailer_id in self.runtime_dnc

    # ------------------------------------------------------------------ inventory
    def available(self, distributor_id: str, sku_id: str) -> int:
        key = (distributor_id, sku_id)
        shared = _shared_state()
        reserved = shared.reserved(distributor_id, sku_id) if shared else self._reserved.get(key, 0)
        return max(0, self._stock.get(key, 0) - reserved)

    def stock_label(self, distributor_id: str, sku_id: str) -> str:
        qty = self.available(distributor_id, sku_id)
        if qty == 0:
            return "Out of stock"
        return "Low stock" if qty <= 15 else "Available"

    def reserve(self, distributor_id: str, lines: dict[str, int], owner: str | None = None) -> tuple[bool, dict[str, int]]:
        """Atomically reserve all lines or none. Returns (ok, shortfalls {sku: available}).

        With STATE_BACKEND=redis the reservation is made in Redis (shared by every server process) and at most once
        per owner (the call), so a replayed confirmation reserves nothing new."""
        shared = _shared_state()
        if shared and owner:
            stock = {sku: self._stock.get((distributor_id, sku), 0) for sku in lines}
            return shared.reserve(distributor_id, lines, stock, owner)
        with self._lock:
            short = {sku: self.available(distributor_id, sku)
                     for sku, qty in lines.items() if qty > self.available(distributor_id, sku)}
            if short:
                return False, short
            for sku, qty in lines.items():
                key = (distributor_id, sku)
                self._reserved[key] = self._reserved.get(key, 0) + qty
            return True, {}

    def reset_reservations(self) -> None:
        with self._lock:
            self._reserved.clear()

    # ------------------------------------------------------------------ DNC persistence
    @staticmethod
    def _load_runtime_dnc() -> set[str]:
        path = config.TASKS_DIR / "dnc_updates.csv"
        if not path.exists():
            return set()
        with path.open(newline="", encoding="utf-8") as f:
            return {row["retailer_id"] for row in csv.DictReader(f) if row.get("retailer_id")}

    def add_runtime_dnc(self, retailer_id: str) -> None:
        self.runtime_dnc.add(retailer_id)


def _shared_state():
    from app import state
    return state.shared()


@lru_cache(maxsize=1)
def get_store() -> DataStore:
    return DataStore()
