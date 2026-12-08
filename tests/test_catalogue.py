from app.catalogue import normalise_quantity, parse_spoken_quantity, search_products


def skus(store, q):
    return {c["sku_id"] for c in search_products(store, q)["candidates"]}


def test_small_parachute_bottle_is_ambiguous(store):          # CS12
    res = search_products(store, "Parachute small bottle")
    assert {c["sku_id"] for c in res["candidates"]} == {"P002", "P004", "P005"}
    assert res["needs_clarification"]


def test_exact_and_alias_matches(store):
    assert skus(store, "Parachute 500 ml") == {"P001"}
    assert skus(store, "nariyal tel 500") == {"P001", "P018"}      # two brands -> ask which
    assert skus(store, "Saffola 5 litre") == {"P007"}
    assert skus(store, "Saffola Gold") == {"P006", "P007"}
    assert skus(store, "masala oats") == {"P011"}
    assert skus(store, "Livon serum") == {"P012", "P013"}
    assert skus(store, "Set Wet deo") == {"P015"}


def test_unknown_product_returns_no_candidates(store):
    res = search_products(store, "Dettol soap")
    assert res["candidates"] == [] and res["needs_clarification"]


def test_box_is_never_guessed(store):                            # CS07 / S5
    p = store.product("P001")
    assert normalise_quantity(p, 10, "box")["needs_clarification"]
    stated = normalise_quantity(p, 10, "box", pieces_per_box=24)
    assert stated["ok"] and stated["units"] == 240


def test_units(store):
    assert normalise_quantity(store.product("P001"), 1, "dozen")["units"] == 12
    assert normalise_quantity(store.product("P006"), 10, "litre")["units"] == 10     # rule from the workbook README
    assert normalise_quantity(store.product("P007"), 10, "litre")["units"] == 2      # 2 x 5 L
    assert normalise_quantity(store.product("P007"), 7, "litre")["needs_clarification"]
    assert normalise_quantity(store.product("P010"), 2, "kg")["units"] == 2
    assert normalise_quantity(store.product("P001"), 2.5, "piece")["needs_clarification"]


def test_spoken_quantities():                                     # CS11 + colloquial
    assert parse_spoken_quantity("ek darjan")["quantity"] == 12
    assert parse_spoken_quantity("do darjan")["quantity"] == 24
    assert parse_spoken_quantity("aadha darjan")["quantity"] == 6
    assert parse_spoken_quantity("15 bhej do")["quantity"] == 15
    assert parse_spoken_quantity("das bhej do")["quantity"] == 10
    assert parse_spoken_quantity("2 box")["needs_clarification"]
    assert parse_spoken_quantity("thoda zyada")["needs_clarification"]
    assert parse_spoken_quantity("a few more than last time")["needs_clarification"]
    assert parse_spoken_quantity("das-baarah")["needs_clarification"]
