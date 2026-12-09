"""Central configuration: paths, environment, simulation date and business-rule thresholds.

All thresholds used by the planner, recommender and order engine are defined here.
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
MESSAGES_DIR = OUTPUT_DIR / "messages"            # simulated WhatsApp order summaries
PROMPTS_DIR = BASE_DIR / "app" / "prompts"

# ---------------------------------------------------------------- simulation date
# Every Days_Since_Last_Order in the workbook is measured to 20-Nov-2026 and every inventory
# snapshot is dated 20-Nov-2026, so the simulation runs "as of" that day.
SIM_DATE = date.fromisoformat(os.getenv("SIM_DATE", "2026-11-20"))

# ---------------------------------------------------------------- LLM
LLM_PROVIDER = os.getenv("LLM_PROVIDER", "groq").strip().lower()          # groq | gemini | anthropic
LLM_MODEL = os.getenv("LLM_MODEL", "").strip()                              # empty -> provider default
LLM_FALLBACK_CHAIN = os.getenv("LLM_FALLBACK_CHAIN", "").strip()            # "provider:model,provider:model"
LLM_FALLBACK_PROVIDER = os.getenv("LLM_FALLBACK_PROVIDER", "").strip().lower()  # legacy single fallback
LLM_FALLBACK_MODEL = os.getenv("LLM_FALLBACK_MODEL", "").strip()
LLM_EFFORT = os.getenv("LLM_EFFORT", "low").strip()                         # reasoning effort for voice turns
DEFAULT_MODELS = {
    "groq": "openai/gpt-oss-120b",
    "anthropic": "claude-opus-5-5",
    "gemini": "gemini-3.5-flash-lite",   # default Gemini model for the fallback chain
}
GROQ_API_KEY = os.getenv("GROQ_API_KEY", "")
GROQ_API_KEY_2 = os.getenv("GROQ_API_KEY_2", "")                       # optional; its own rate limits
# optional extra Groq keys GROQ_API_KEY_2 ... GROQ_API_KEY_9 (Groq rate limits are per account/organisation,
# so only keys from different accounts add capacity); duplicates are dropped
GROQ_KEYS = list(dict.fromkeys(k for k in [GROQ_API_KEY] + [os.getenv(f"GROQ_API_KEY_{n}", "").strip()
                                                             for n in range(2, 10)] if k))
# optional extra Gemini keys GEMINI_API_KEY_2 ... GEMINI_API_KEY_9, each with its own rate limits
GEMINI_KEYS = [k for k in [os.getenv("GEMINI_API_KEY", "")] + [os.getenv(f"GEMINI_API_KEY_{n}", "") for n in range(2, 10)]
               if k]
GEMINI_API_KEY = os.getenv("GEMINI_API_KEY", "")
ANTHROPIC_API_KEY = os.getenv("ANTHROPIC_API_KEY", "")

# ---------------------------------------------------------------- voice (text-to-speech)
# Sarvam "Bulbul" speaks 11 Indian languages (incl. Odia, which no browser has). Used by the console where the
# browser has no voice for the call language, or always if chosen in Settings. Empty key -> browser voices only.
SARVAM_API_KEY = os.getenv("SARVAM_API_KEY", "").strip()
SARVAM_TTS_MODEL = os.getenv("SARVAM_TTS_MODEL", "bulbul:v3").strip()
SARVAM_SPEAKER_FEMALE = os.getenv("SARVAM_SPEAKER_FEMALE", "ishita").strip()
SARVAM_SPEAKER_MALE = os.getenv("SARVAM_SPEAKER_MALE", "shubh").strip()
SARVAM_PACE = float(os.getenv("SARVAM_PACE", "1.0"))
SARVAM_TIMEOUT_S = float(os.getenv("SARVAM_TIMEOUT_S", "12"))

# ---------------------------------------------------------------- conversation
AGENT_NAME = os.getenv("AGENT_NAME", "Aarav")                     # male persona
AGENT_NAME_FEMALE = os.getenv("AGENT_NAME_FEMALE", "Ananya")       # female persona
# Persona gender: "female" | "male". The voice console sends the gender of the voice it will speak with,
# so Hindi/Marathi verb forms ("bol rahi hoon" / "bol raha hoon") match the voice.
AGENT_GENDER = os.getenv("AGENT_GENDER", "female").strip().lower()
# Default script for Hindi replies: "roman" (Hinglish in Latin letters) or "devanagari".
# The voice console overrides it per call (Devanagari for speech).
HINDI_SCRIPT = os.getenv("HINDI_SCRIPT", "roman").strip().lower()
MAX_TOOL_ROUNDS_PER_TURN = 8
TURN_TIME_BUDGET_S = float(os.getenv("TURN_TIME_BUDGET_S", "20"))
# Parallel calls on one server process. A call in progress is never dropped to make room: at the limit a new call
# is refused ("all lines busy"). Calls idle this long (the retailer's browser closed) are cleared.
MAX_LIVE_CALLS = int(os.getenv("MAX_LIVE_CALLS", "200"))
SESSION_IDLE_S = float(os.getenv("SESSION_IDLE_S", "900"))
WORKER_THREADS = int(os.getenv("WORKER_THREADS", "256"))   # turns wait on the LLM, so threads are cheap
# Where live calls are kept (app/state.py): "memory" (one server process, the default) or "redis" (several server
# processes share calls, stock reservations and order numbers; a call survives a server crash).
STATE_BACKEND = os.getenv("STATE_BACKEND", "memory").strip().lower()
REDIS_URL = os.getenv("REDIS_URL", "redis://localhost:6379/0")
REDIS_PREFIX = os.getenv("REDIS_PREFIX", "telecaller:")  # after this, no new model request in a turn
HISTORY_TURNS_KEPT = 6           # retailer turns kept in context on free providers (per-minute token limits)
OLD_TOOL_RESULT_CHARS = 240      # older tool results are shortened to this many characters (free providers)

# ---------------------------------------------------------------- business rules
CALLING_HOURS = (10, 19)          # never place or schedule calls outside 10:00-19:00
SAFETY_DAYS = {"default": 3, "Rural / Semi-urban": 5}
SOFT_CAP_MULTIPLIER = 2.5         # order value > 2.5x typical -> re-confirm value with retailer
HARD_CAP_MULTIPLIER = 4.0         # order value > 4x typical  -> hold for human verification
MAX_CROSS_SELL_OFFERS = 1
MAX_UPSELL_OFFERS = 1
MAX_CLARIFICATION_FAILURES = 2    # same slot misunderstood twice -> escalate
BASKET_CHECK_SHARE = 0.6         # order below 60% of the shop's typical value -> ask once if anything else is low
LAPSED_CYCLES = 2.0              # no order for 2 ordering cycles -> the call opens as a win-back
OPEN_COMPLAINT_DAYS = 30         # a complaint logged in the last 30 days is followed up before selling
REPLENISH_TOP_N = 4
PRIORITY_WEIGHTS = {"due": 0.35, "value": 0.25, "opportunity": 0.20, "lapse": 0.10, "stock_fit": 0.10}
CALL_TODAY_CYCLE_RATIO = 0.8      # call if >= 80% of the ordering cycle has elapsed ...
CALL_TODAY_STOCKOUT_SKUS = 2      # ... or if >= 2 top SKUs are estimated to be (nearly) out
STOCKOUT_TRIGGER_MIN_CYCLE = 0.6  #     and at least 60% of the cycle has elapsed (estimate is noisy)
STOCKOUT_COVER_DAYS = 3

for _d in (ORDERS_DIR, TASKS_DIR, CALL_LOGS_DIR, BRIEFS_DIR, MESSAGES_DIR):
    _d.mkdir(parents=True, exist_ok=True)
