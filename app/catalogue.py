"""Catalogue resolver and unit/quantity normaliser.

The LLM passes what the retailer said ("Parachute chhoti bottle", "Saffola 5 litre"); this module
maps it onto the closed 20-SKU catalogue and returns candidates. It never invents a product.
Units are normalised deterministically: dozen -> x12, litre -> packs, box/case/carton -> clarify.
"""
from __future__ import annotations

import math
import re

from app.data_store import DataStore, Product

BRANDS = {
    "parachute": "Parachute", "saffola": "Saffola", "livon": "Livon", "nihar": "Nihar",
    "setwet": "Set Wet", "set wet": "Set Wet",
}
# words in the retailer's speech -> tokens that appear in product names / categories
ALIASES = {
    "nariyal": "coconut", "naariyal": "coconut", "tel": "oil", "tail": "oil", "thengai": "coconut",
    "ennai": "oil", "deo": "deodorant", "deodrant": "deodorant", "gel": "gel", "cream": "cream",
    "serum": "serum", "oats": "oats", "jai": "oats", "honey": "honey", "shahad": "honey", "shehad": "honey",
    "peanut": "peanut", "butter": "butter", "masala": "masala", "gold": "gold", "active": "active",
    "jasmine": "jasmine", "chameli": "jasmine", "aloe": "aloe", "aloevera": "aloe", "advanced": "advansed",
    "advansed": "advansed", "hair": "hair", "naturals": "naturals", "cooking": "edible", "khana": "edible",
}
SMALL_WORDS = {"small", "chhota", "chhoti", "chota", "choti", "chinna", "lahan", "nanu", "smallest", "mini"}
BIG_WORDS = {"big", "bada", "badi", "large", "periya", "motha", "mothi", "biggest", "jumbo"}
LIQUID_WORDS = {"bottle", "botal", "oil", "tel", "pouch", "jar"}

DOZEN_WORDS = {"dozen", "dozens", "darjan", "darzan", "darjen", "dazan"}
HALF_DOZEN_PATTERNS = ("aadha darjan", "adha darjan", "half dozen", "aadha dozen")
CASE_WORDS = {"box", "boxes", "case", "cases", "carton", "cartons", "peti", "petti", "dabba", "dabbe",
              "crate", "crates", "packet of", "bundle"}
PIECE_WORDS = {"piece", "pieces", "pc", "pcs", "unit", "units", "nos", "bottle", "bottles", "pack", "packs",
               "packet", "packets", "pouch", "pouches", "sachet", "sachets", "jar", "jars", "tin", "tins", "botal"}
LITRE_WORDS = {"litre", "litres", "liter", "liters", "ltr", "l", "kg"}
VAGUE_WORDS = {"few", "thoda", "thode", "thodi", "kuch", "zyada", "jyada", "more", "some", "baaki", "aur",
               "kam", "around", "approx", "lagbhag", "jitna", "utna", "same"}


def _tokens(text: str) -> list[str]:
    return re.findall(r"[a-z]+|\d+(?:\.\d+)?", text.lower().replace("-", " "))


def _size_in_query(text: str) -> float | None:
    """Return a size in ml/g mentioned in the query, if any ('500', '500ml', '1 litre', '5 l', '1kg')."""
    m = re.search(r"(\d+(?:\.\d+)?)\s*(ml|l\b|ltr|litre|liter|kg|g\b|gm|gram)?", text.lower())
    if not m:
        return None
    num, unit = float(m.group(1)), (m.group(2) or "").strip()
    if unit in {"l", "ltr", "litre", "liter", "kg"}:
        return num * 1000
    if not unit and num <= 10:      # "1 litre" said as "1", "5" -> treat small numbers as litres/kg
        return num * 1000
    return num


def search_products(store: DataStore, query: str, limit: int = 3) -> dict:
    """Fuzzy-match a spoken product reference. Returns candidates and whether clarification is needed."""
    q = query.lower()
    toks = set(_tokens(q))
    joined = " ".join(_tokens(q))
    brand = next((BRANDS[b] for b in BRANDS if b in joined.replace(" ", "") or b in joined), None)
    size = _size_in_query(q)
    words = {ALIASES.get(t, t) for t in toks}
    want_small = bool(toks & SMALL_WORDS)
    want_big = bool(toks & BIG_WORDS)
    want_liquid = bool(toks & LIQUID_WORDS)

    scored: list[tuple[float, Product]] = []
    for p in store.products.values():
        name_toks = set(_tokens(f"{p.name} {p.category}"))
        score = 0.0
        if brand:
            if p.brand != brand:
                continue
            score += 3
        overlap = words & name_toks
        score += 2 * len(overlap - {"oil"}) + (1 if "oil" in overlap else 0)
        if size is not None:
            if abs(p.size_base - size) < 1e-6:
                score += 3
            else:
                score -= 2
        if want_liquid and not p.is_liquid:
            score -= 3
        if score > 0:
            scored.append((score, p))

    if not scored:
        return {"query": query, "candidates": [], "needs_clarification": True,
                "message": "No matching product in the Marico catalogue. Ask the retailer to name the brand and pack."}

    best = max(s for s, _ in scored)
    top = [p for s, p in scored if s == best]
    if want_small or want_big:
        pick = min if want_small else max
        target = pick(p.size_base for p in top)
        top = [p for p in top if p.size_base == target]
    top.sort(key=lambda p: (p.brand, p.size_base, p.sku_id))
    cands = [p.to_dict() for p in top[:limit]]
    return {
        "query": query,
        "candidates": cands,
        "needs_clarification": len(top) > 1,
        "message": ("Several packs match; ask which one (name the options briefly)." if len(top) > 1
                    else "Single match."),
    }


def normalise_quantity(product: Product, quantity: float, unit: str = "piece",
                       pieces_per_box: int | None = None) -> dict:
    """Convert (quantity, unit) to selling units of `product`. Never guesses a case size.

    Returns {"ok": True, "units": int, "note": str} or {"ok": False, "needs_clarification": True, "message": str}.
    """
    u = (unit or "piece").strip().lower()
    if quantity is None or (isinstance(quantity, float) and math.isnan(quantity)):
        return {"ok": False, "needs_clarification": True, "message": "Quantity missing - ask for a number."}
    if quantity <= 0:
        return {"ok": False, "needs_clarification": True, "message": "Quantity must be positive."}

    if u in DOZEN_WORDS:
        units, note = quantity * 12, f"{quantity:g} dozen = {quantity * 12:g} pieces"
    elif u in CASE_WORDS:
        if not pieces_per_box:
            return {"ok": False, "needs_clarification": True,
                    "message": ("Pack-per-box conversion is not in our data. Do NOT guess: ask the retailer how many "
                                "pieces they want, or how many pieces are in one box.")}
        units, note = quantity * pieces_per_box, (f"{quantity:g} box x {pieces_per_box} pieces (retailer-stated) "
                                                   f"= {quantity * pieces_per_box:g} pieces - read this back")
        if abs(units - round(units)) <= 1e-6:
            return {"ok": True, "units": int(round(units)), "note": note, "pieces_per_box": int(pieces_per_box)}
    elif u in LITRE_WORDS:
        if not product.is_liquid and u != "kg":
            return {"ok": False, "needs_clarification": True, "message": "Litres given for a non-liquid product."}
        litres_per_pack = product.size_base / 1000
        if litres_per_pack <= 0:
            return {"ok": False, "needs_clarification": True, "message": "Cannot convert litres for this pack."}
        packs = quantity / litres_per_pack
        if abs(packs - round(packs)) > 1e-6:
            return {"ok": False, "needs_clarification": True,
                    "message": f"{quantity:g} litres does not fit {product.pack_size} packs - ask how many packs."}
        units, note = packs, f"{quantity:g} litres = {round(packs)} x {product.pack_size}"
    elif u in PIECE_WORDS or u == "":
        units, note = quantity, ""
    else:
        return {"ok": False, "needs_clarification": True, "message": f"Unknown unit '{unit}' - ask for pieces."}

    if abs(units - round(units)) > 1e-6:
        return {"ok": False, "needs_clarification": True, "message": "Quantity is not a whole number of packs."}
    return {"ok": True, "units": int(round(units)), "note": note}


def is_vague_quantity(text: str) -> bool:
    """True for phrases like 'a few more than last time' / 'thoda zyada' that must be clarified (CS11)."""
    toks = set(_tokens(text))
    return bool(toks & VAGUE_WORDS) and not any(t.isdigit() for t in toks)


def parse_spoken_quantity(text: str) -> dict:
    """Small helper for tests/UI: 'ek darjan' -> 12, '2 box' -> clarify, '15' -> 15, 'thoda zyada' -> clarify."""
    t = text.lower().strip()
    if any(p in t for p in HALF_DOZEN_PATTERNS):
        return {"ok": True, "quantity": 6, "unit": "piece"}
    toks = _tokens(t)
    num_words = {"ek": 1, "one": 1, "do": 2, "two": 2, "teen": 3, "three": 3, "char": 4, "chaar": 4, "four": 4,
                 "paanch": 5, "panch": 5, "five": 5, "chhe": 6, "che": 6, "six": 6, "saat": 7, "seven": 7,
                 "aath": 8, "eight": 8, "nau": 9, "nine": 9, "das": 10, "ten": 10, "gyarah": 11, "barah": 12,
                 "baarah": 12, "twelve": 12, "pandrah": 15, "fifteen": 15, "bees": 20, "twenty": 20,
                 "pachees": 25, "pachchis": 25, "tees": 30, "thirty": 30, "chalis": 40, "pachaas": 50, "fifty": 50}
    # "do" means 2 only at the start ("do darjan"); otherwise it is the verb in "bhej do"
    found: list[float] = []
    for i, tok in enumerate(toks):
        if re.fullmatch(r"\d+(?:\.\d+)?", tok):
            found.append(float(tok))
        elif tok in num_words and (tok != "do" or i == 0):
            found.append(float(num_words[tok]))
    if len(found) >= 2 and not (set(toks) & DOZEN_WORDS):
        return {"ok": False, "needs_clarification": True, "quantity": None, "unit": None,
                "message": "Range given (e.g. 'das-baarah') - ask for one number."}
    number = found[0] if found else None
    if set(toks) & CASE_WORDS:
        return {"ok": False, "needs_clarification": True, "quantity": number, "unit": "box"}
    if set(toks) & DOZEN_WORDS:
        return {"ok": True, "quantity": (number or 1) * 12, "unit": "piece"}
    if number is None or is_vague_quantity(t):
        return {"ok": False, "needs_clarification": True, "quantity": None, "unit": None}
    return {"ok": True, "quantity": number, "unit": "piece"}
