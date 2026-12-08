"""Build docs/impact_model.xlsx (live Excel formulas) and print the same numbers computed in Python.

Every input is an ASSUMPTION, shown in blue in the workbook and labelled with its basis. Change an input in
Excel and every result recalculates. Three cases: conservative / base / aggressive.

Run:  .venv/bin/python scripts/build_impact_model.py
"""
from __future__ import annotations

import re
import sys
from pathlib import Path

from openpyxl import Workbook
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.utils import get_column_letter

ROOT = Path(__file__).resolve().parent.parent
OUT = ROOT / "docs" / "impact_model.xlsx"
CASES = ["Conservative", "Base", "Aggressive"]

# (key, label, values for the 3 cases | formula over {keys}, number format, basis / note)
INPUTS = [
    ("Call economics (per connected call)", None, None, None),
    ("call_min", "Connected call length (minutes)", [3.0, 2.5, 2.2], "0.0", "Prototype target < 3 min"),
    ("tel_min", "Telephony, ₹ per minute", [1.0, 0.7, 0.4], "0.00", "CPaaS outbound list-price range - verify with vendors"),
    ("stt_min", "Speech-to-text, ₹ per minute", [0.49, 0.45, 0.38], "0.00", "Indian-language STT list-price range - verify"),
    ("tts_call", "Text-to-speech, ₹ per call", [2.1, 1.7, 1.4], "0.00", "~700 characters of agent speech per call - verify"),
    ("llm_call", "LLM, ₹ per call", [3.0, 0.6, 0.2], "0.00", "Large / mid / small model tier at measured tokens per call - verify prices"),
    ("infra_call", "Infrastructure & monitoring, ₹ per call", [0.5, 0.4, 0.3], "0.00", "Assumption"),
    ("esc_rate", "Calls escalated to a human", [0.08, 0.06, 0.05], "0%", "Assumption; measure in pilot"),
    ("esc_cost", "Cost of one human callback, ₹", [25, 23, 20], "0", "≈ human cost per connected call"),
    ("Human telecaller baseline", None, None, None),
    ("human_month", "Fully loaded telecaller cost, ₹ per month", [40000, 35000, 30000], "#,##0", "Salary + seat, telephony, supervision, attrition - assumption"),
    ("human_calls_day", "Connected calls per telecaller per day", [55, 60, 65], "0", "Assumption"),
    ("work_days", "Working days per month", [25, 25, 25], "0", "Assumption"),
    ("Conversion and order value", None, None, None),
    ("conv_ai", "Orders per connected call - AI", [0.35, 0.40, 0.45], "0%", "Timed to retailer's cycle; measure in pilot"),
    ("conv_human", "Orders per connected call - human", [0.35, 0.35, 0.35], "0%", "Assumption: baseline"),
    ("connect", "Dials that connect", [0.65, 0.70, 0.75], "0%", "Calls placed in the retailer's preferred window"),
    ("aov", "Average order value, ₹", [2500, 2500, 2500], "#,##0", "Typical small outlet; workbook median ₹5,946 is skewed to large outlets"),
    ("aov_uplift", "Order-value uplift (cross-sell / trade-up)", [0.03, 0.05, 0.07], "0%", "One relevant offer per call"),
    ("recovered", "Sales recovered (fewer stock-outs, steadier cadence)", [0.02, 0.03, 0.04], "0%", "Assumption"),
    ("cm", "Contribution margin on incremental sales", [0.30, 0.35, 0.40], "0%", "Assumption - replace with Marico's figure"),
    ("Volume", None, None, None),
    ("outlets", "Outlets in the business case", [100000, 100000, 100000], "#,##0", "Per 1 lakh outlets"),
    ("calls_per_outlet", "Calls per outlet per month", [2, 2, 2], "0", "Twice a month"),
    ("daily_calls", "Calls per day at national scale", [500000, 500000, 500000], "#,##0", "Brief: 5 lakh outlets a day"),
    ("days_month", "Calling days per month", [26, 26, 26], "0", "Assumption"),
]
CALCS = [
    ("Cost per call and per order", None, None, None),
    ("ai_call", "AI cost per connected call, ₹",
     "{call_min}*({tel_min}+{stt_min})+{tts_call}+{llm_call}+{infra_call}+{esc_rate}*{esc_cost}", "0.0", ""),
    ("human_call", "Human cost per connected call, ₹", "{human_month}/({human_calls_day}*{work_days})", "0.0", ""),
    ("ai_order", "AI cost per order, ₹", "{ai_call}/{conv_ai}", "0.0", ""),
    ("human_order", "Human cost per order, ₹", "{human_call}/{conv_human}", "0.0", ""),
    ("saving", "Cost per order saved vs human", "1-{ai_order}/{human_order}", "0%", ""),
    ("Business case per 1 lakh outlets per month", None, None, None),
    ("conversations", "Connected conversations", "{outlets}*{calls_per_outlet}*{connect}", "#,##0", ""),
    ("orders", "Orders", "{conversations}*{conv_ai}", "#,##0", ""),
    ("gmv", "Order value through the channel, ₹", "{orders}*{aov}", "#,##0", ""),
    ("incremental", "Incremental sales, ₹", "{gmv}*({aov_uplift}+{recovered})", "#,##0", ""),
    ("contribution", "Incremental contribution, ₹", "{incremental}*{cm}", "#,##0", ""),
    ("ai_month", "AI variable cost, ₹", "{conversations}*{ai_call}", "#,##0", "Excludes unanswered dials"),
    ("roi", "Contribution ÷ AI cost (×)", "{contribution}/{ai_month}", "0.0", "Before fixed costs"),
    ("National scale: 5 lakh calls a day", None, None, None),
    ("scale_calls", "Calls per month", "{daily_calls}*{days_month}", "#,##0", ""),
    ("scale_ai", "AI cost per month, ₹ crore", "{scale_calls}*{ai_call}/10000000", "0.0", ""),
    ("scale_heads", "Telecallers needed for the same volume", "{daily_calls}/{human_calls_day}", "#,##0", ""),
    ("scale_human", "Human team cost per month, ₹ crore", "{scale_heads}*{human_month}/10000000", "0.0", ""),
]


def compute() -> dict[str, list[float]]:
    vals: dict[str, list[float]] = {r[0]: r[2] for r in INPUTS if r[2] is not None}
    for key, _, formula, *_ in CALCS:
        if formula is None:
            continue
        vals[key] = [eval(re.sub(r"\{(\w+)\}", lambda m: repr(vals[m.group(1)][i]), formula))  # noqa: S307
                     for i in range(len(CASES))]
    return vals


def build() -> Path:
    wb = Workbook()
    ws = wb.active
    ws.title = "Impact model"
    bold, blue = Font(bold=True), Font(color="1F4FB4")
    head_fill = PatternFill("solid", fgColor="E8EEF4")
    ws.append(["AI telecaller - impact model (all inputs are assumptions; blue cells are editable)"])
    ws["A1"].font = Font(bold=True, size=13)
    ws.append(["", *CASES, "Basis / note"])
    for c in range(1, 6):
        ws.cell(row=2, column=c).font = bold
    rows: dict[str, int] = {}
    for key, label, values, fmt, *note in [*INPUTS, *CALCS]:
        if label is None:                       # section header
            ws.append([key])
            r = ws.max_row
            ws.cell(row=r, column=1).font = bold
            for c in range(1, 6):
                ws.cell(row=r, column=c).fill = head_fill
            continue
        ws.append([label])
        r = ws.max_row
        rows[key] = r
        for i in range(len(CASES)):
            col = get_column_letter(2 + i)
            cell = ws.cell(row=r, column=2 + i)
            if isinstance(values, list):
                cell.value, cell.font = values[i], blue
            else:
                cell.value = "=" + re.sub(r"\{(\w+)\}", lambda m: f"{col}{rows[m.group(1)]}", values)
            cell.number_format = fmt
        ws.cell(row=r, column=5, value=(note[0] if note else ""))
    ws.column_dimensions["A"].width = 46
    for col in "BCD":
        ws.column_dimensions[col].width = 15
    ws.column_dimensions["E"].width = 70
    ws.freeze_panes = "B3"
    for row in ws.iter_rows(min_row=3):
        row[4].alignment = Alignment(wrap_text=False)
    OUT.parent.mkdir(exist_ok=True)
    wb.save(OUT)
    return OUT


def main() -> None:
    path = build()
    vals = compute()
    print(f"Wrote {path.relative_to(ROOT)}")
    for key, label, formula, *_ in CALCS:
        if formula is None:
            print(f"\n[{key}]")
            continue
        print(f"  {label:45} " + "  ".join(f"{v:>14,.2f}" for v in vals[key]))


if __name__ == "__main__":
    sys.exit(main())
