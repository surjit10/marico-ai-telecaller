"""Parse spoken callback requests ("kal shaam 5 baje", "after 5 PM", "2 ghante baad") into a datetime.

Always lands inside calling hours (config.CALLING_HOURS); if the time has passed it moves to the
next day. Ambiguous bare hours like "5" are read as business hours (5 -> 17:00).
"""
from __future__ import annotations

import re
from datetime import datetime, time, timedelta

from app import config

TOMORROW = ("kal", "tomorrow", "naalai", "nalai", "udya", "udyā", "repu", "kaal", "aagami")
DAY_AFTER = ("parso", "parson", "day after")
PERIOD_DEFAULTS = [  # (words, default hour, is_afternoon)
    (("subah", "morning", "kaalai", "savare", "sakal"), 10, False),
    (("dopahar", "afternoon", "noon", "lunch"), 13, True),
    (("shaam", "sham", "evening", "saanjh", "maalai", "sanje", "sandhya"), 17, True),
    (("raat", "night", "iravu"), 18, True),
]


def window_start(window: str) -> int:
    m = re.match(r"(\d{1,2})", window or "")
    return int(m.group(1)) if m else config.CALLING_HOURS[0]


def parse_callback_time(text: str, now: datetime, window: str = "") -> dict:
    t = text.lower()
    open_h, close_h = config.CALLING_HOURS
    base_day = now.date()
    explicit_day = False
    if any(w in t for w in DAY_AFTER):
        base_day += timedelta(days=2); explicit_day = True
    elif any(re.search(rf"\b{w}\b", t) for w in TOMORROW):
        base_day += timedelta(days=1); explicit_day = True

    rel = re.search(r"(\d+)\s*(ghante|ghanta|hour|hours|hrs|hr|minute|minutes|min|mins)", t)
    if rel:
        n = int(rel.group(1))
        dt = now + (timedelta(minutes=n) if rel.group(2).startswith("min") else timedelta(hours=n))
        note = f"relative: {rel.group(0)}"
    else:
        hour = minute = None
        period = next(((h, pm) for words, h, pm in PERIOD_DEFAULTS if any(w in t for w in words)), None)
        m = re.search(r"\b(\d{1,2})[:.](\d{2})\b", t) or re.search(r"\b(\d{1,2})\s*(baje|bje|pm|am|o'?clock|mani|vajta)?\b", t)
        if m:
            hour = int(m.group(1))
            second = m.group(2) if m.lastindex and m.lastindex >= 2 else None
            minute = int(second) if second and second.isdigit() else 0
            is_am = " am" in f" {t}" or re.search(r"\d\s*am\b", t)
            if hour < 12 and not is_am and ((period and period[1]) or "pm" in t or hour <= 7):
                hour += 12
        elif period:
            hour, minute = period[0], 0
        elif explicit_day:
            hour, minute = window_start(window), 0
        else:                                   # "baad mein" / "later" with no time
            dt = now + timedelta(hours=2)
            hour = None
        if hour is not None:
            dt = datetime.combine(base_day, time(min(hour, 23), minute or 0), tzinfo=now.tzinfo)
            if dt <= now and not explicit_day:
                dt += timedelta(days=1)
        note = "parsed"

    # clamp into calling hours
    if dt.hour < open_h:
        dt = dt.replace(hour=open_h, minute=0)
        note += "; moved to opening hour"
    elif dt.hour >= close_h:
        dt = (dt + timedelta(days=1)).replace(hour=max(open_h, window_start(window)), minute=0)
        note += "; after calling hours -> next day"
    return {"callback_at": dt.isoformat(timespec="minutes"), "note": note}
