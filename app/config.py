"""Central configuration: paths, environment, simulation date and business-rule thresholds.

Every tunable number used by the planner, recommender and order engine lives here so the
business logic stays explainable ("why 2.5x?" -> one place to look and change).
"""
from __future__ import annotations

import os
from datetime import date
from pathlib import Path

from dotenv import load_dotenv

BASE_DIR = Path(__file__).resolve().parent.parent
load_dotenv(BASE_DIR / ".env")

# ---------------------------------------------------------------- paths
DATA_PATH = Path(os.getenv("DATA_PATH", BASE_DIR / "data" / "Marico_Synthetic_Data.xlsx"))
OUTPUT_DIR = Path(os.getenv("OUTPUT_DIR", BASE_DIR / "outputs"))
ORDERS_DIR = OUTPUT_DIR / "orders"
TASKS_DIR = OUTPUT_DIR / "tasks"
CALL_LOGS_DIR = OUTPUT_DIR / "call_logs"
BRIEFS_DIR = OUTPUT_DIR / "call_briefs"
PROMPTS_DIR = BASE_DIR / "app" / "prompts"

# ---------------------------------------------------------------- simulation date
# Every Days_Since_Last_Order in the workbook is measured to 20-Nov-2026 and every inventory
# snapshot is dated 20-Nov-2026, so the simulation runs "as of" that day.
SIM_DATE = date.fromisoformat(os.getenv("SIM_DATE", "2026-11-20"))

# ---------------------------------------------------------------- LLM
LLM_PROVIDER = os.getenv("LLM_PROVIDER", "groq").strip().lower()          # groq | anthropic
LLM_MODEL = os.getenv("LLM_MODEL", "").strip()                              # empty -> provider default
LLM_FALLBACK_CHAIN = os.getenv("LLM_FALLBACK_CHAIN", "").strip()            # "provider:model,provider:model"
LLM_FALLBACK_PROVIDER = os.getenv("LLM_FALLBACK_PROVIDER", "").strip().lower()  # legacy single fallback
LLM_FALLBACK_MODEL = os.getenv("LLM_FALLBACK_MODEL", "").strip()
LLM_EFFORT = os.getenv("LLM_EFFORT", "low").strip()                         # reasoning effort for voice turns
DEFAULT_MODELS = {
    "groq": "openai/gpt-oss-120b",
    "anthropic": "claude-opus-5-5",
    "gemini": "gemini-3.5-flash-lite",   # older 2.5 models are closed to new keys; flash-latest was overloaded
}
GROQ_API_KEY = os.getenv("GROQ_API_KEY", "")
GEMINI_API_KEY = os.getenv("GEMINI_API_KEY", "")
ANTHROPIC_API_KEY = os.getenv("ANTHROPIC_API_KEY", "")

# ---------------------------------------------------------------- conversation
AGENT_NAME = os.getenv("AGENT_NAME", "Aarav")
# Script the agent writes Hindi in. "roman" (Hinglish in Latin letters) reads well in text mode;
# switch to "devanagari" if your TTS voice sounds better with it.
HINDI_SCRIPT = os.getenv("HINDI_SCRIPT", "roman").strip().lower()
MAX_TOOL_ROUNDS_PER_TURN = 8
HISTORY_TURNS_KEPT = 6           # retailer turns kept in context on free providers (8k tokens/min budget)
OLD_TOOL_RESULT_CHARS = 240      # older tool results are shortened to this many characters (free providers)

# ---------------------------------------------------------------- business rules
CALLING_HOURS = (10, 19)          # never place or schedule calls outside 10:00-19:00
SAFETY_DAYS = {"default": 3, "Rural / Semi-urban": 5}
SOFT_CAP_MULTIPLIER = 2.5         # order value > 2.5x typical -> re-confirm value with retailer
HARD_CAP_MULTIPLIER = 4.0         # order value > 4x typical  -> hold for human verification
MAX_CROSS_SELL_OFFERS = 1
MAX_UPSELL_OFFERS = 1
MAX_CLARIFICATION_FAILURES = 2    # same slot misunderstood twice -> escalate
REPLENISH_TOP_N = 4
PRIORITY_WEIGHTS = {"due": 0.35, "value": 0.25, "opportunity": 0.20, "lapse": 0.10, "stock_fit": 0.10}
CALL_TODAY_CYCLE_RATIO = 0.8      # call if >= 80% of the ordering cycle has elapsed ...
CALL_TODAY_STOCKOUT_SKUS = 2      # ... or if >= 2 top SKUs are estimated to be (nearly) out
STOCKOUT_TRIGGER_MIN_CYCLE = 0.6  #     and at least 60% of the cycle has elapsed (estimate is noisy)
STOCKOUT_COVER_DAYS = 3

for _d in (ORDERS_DIR, TASKS_DIR, CALL_LOGS_DIR, BRIEFS_DIR):
    _d.mkdir(parents=True, exist_ok=True)
