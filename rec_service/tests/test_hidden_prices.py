"""An account without access gets search answers with every price emptied and has_price = yes / no (2026-12-31).
Emptied must read as "held, not shown", never as "no price exists". Paid answers carry no has_price and do not change."""
import copy
import json
import pathlib
import sys

import pytest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
from test_listings import EP119_FLOWERS, _run, _script          # noqa: E402
from test_repeats_and_filters import _search_result, present, venue, world          # noqa: E402,F401
from test_whole_wedding import FREE, ask, leaks, proposal_of, rows_of, w          # noqa: E402,F401

import agent          # noqa: E402
import test_listings          # noqa: E402
import whole_wedding as ww          # noqa: E402
import xano          # noqa: E402


def emptied(it, held=True):
    return dict(it, flt_min_venue_fee=None, flt_max_venue_fee=None, min_fb_min_peak_sat=None, matched_min_price=None,
                matched_max_price=None, flt_fl_est=None, flt_fl_tiers=[], flt_fl_min_eff=None, has_price=held)


def test_the_mark_is_read_in_every_search_shape():
    it = {"Vendor_ID": "V1", "id": 1, "Name": "A", "State": "Texas", "matched_packages": [{"name": "Day", "price": None}]}
    for held in (True, False):
        e = emptied(it, held)
        got = [xano._venue_result({"items": [e]})["venues"][0], xano._pe_item(e, "Photography", "Texas", []),
               xano._listing_item(e, "Flowers", "Texas", [])]
        assert [g.get("price_hidden", False) for g in got] == [held] * 3
    for g in (xano._venue_result({"items": [it]})["venues"][0], xano._pe_item(it, "Photography", "Texas", []),
              xano._listing_item(it, "Flowers", "Texas", [])):
        assert "price_hidden" not in g                                      # a paid answer is exactly as before


@pytest.mark.parametrize("detail", ["full", "light", "free"])       # full: the first seconds after paying
@pytest.mark.parametrize("mark", [True, None])                              # None: Xano's own fallback sends no mark
def test_florists_are_never_said_to_have_no_prices(monkeypatch, detail, mark):
    data = copy.deepcopy(EP119_FLOWERS)
    data["items"] = [emptied(x) if mark else {k: v for k, v in emptied(x).items() if k != "has_price"} for x in data["items"]]
    monkeypatch.setattr(test_listings, "EP119_FLOWERS", data)
    seen = {}
    res, _, _ = _run(monkeypatch, detail, _script(seen))
    s = seen["search"]
    assert "no prices, packages" not in s["note"] and "still being added" not in s["say_this"]
    assert "never say that no prices exist" in s["note"] and s["pricing_held"] is not False
    assert ("pricing" in s["vendors"][0]) == bool(mark)
    assert "price_hidden" not in json.dumps(res["cards"]) and "price_unknown" not in json.dumps(res["cards"])


@pytest.mark.parametrize("detail", ["light", "free"])
def test_a_leftover_no_minimum_does_not_count_as_priced(monkeypatch, detail):
    data = copy.deepcopy(EP119_FLOWERS)
    data["items"] = [dict(emptied(x), flt_fl_no_min=True) for x in data["items"]]
    monkeypatch.setattr(test_listings, "EP119_FLOWERS", data)
    seen = {}
    _run(monkeypatch, detail, _script(seen))
    assert seen["search"]["note"] == agent.FLORIST_LOCKED_NOTE and "no_minimum" not in json.dumps(seen["search"])


@pytest.mark.parametrize("items", ["none listed", "none held"])
def test_nothing_is_called_held_when_nothing_is(monkeypatch, items):
    data = copy.deepcopy(EP119_FLOWERS)
    data["items"] = [] if items == "none listed" else [emptied(x, False) for x in data["items"]]
    data["itemsTotal"] = len(data["items"])
    monkeypatch.setattr(test_listings, "EP119_FLOWERS", data)
    for detail in ("light", "free"):
        out = {}
        _run(monkeypatch, detail, [("search_vendors", {"category": "florist", "states": ["New York"]}),
                                   ("present_recommendations", lambda o: out.update(o) or {
                                       "message": "Nothing yet.", "vendor_ids": [], "reasons": [], "chips": []})])
        s = json.loads(out["search_vendors"])
        assert s["pricing_held"] is False and "NOT SHOWN" not in s["note"]


def test_prompt_and_tools_no_longer_say_florists_have_no_prices():
    p = agent.system_prompt(True)
    assert "follow the note in the search_vendors result (FLORISTS WITH PRICING or FLORISTS, PRICES NOT SHOWN)" in p and agent.FLORIST_LOCKED_NOTE.startswith("FLORISTS, PRICES NOT SHOWN")
    src = pathlib.Path(agent.__file__).read_text(encoding="utf-8")
    assert 'for k in ("florists", "hair_and_makeup"' not in src and "holds NO pricing for them yet - results" not in src


def test_a_hidden_food_minimum_is_not_read_as_zero(world, monkeypatch):          # noqa: F811
    world["venues"] = [dict(venue("V1", fee=None), food_minimum=0, price_hidden=True), venue("V2")]
    script = [("search_venues", {"states": ["New York"]}), present(["V1", "V2"])]
    monkeypatch.setattr(xano, "profile_of", lambda u: {"Wedding_Location_Updated": ["New York"], "Wedding_Budget": 20000})
    r = world["run"](script, detail="light")
    out = _search_result(world["log"])
    assert "Never say one of them fits the budget" in out["minimums_not_checked"]
    assert "price_hidden" not in json.dumps(r[0]["cards"])
    world["venues"] = [venue("V1"), venue("V2")]
    world["run"](script, detail="light")
    assert "minimums_not_checked" not in _search_result(world["log"])


def test_just_paid_but_still_emptied_is_not_missing_from_the_pdf(world, monkeypatch):          # noqa: F811
    monkeypatch.setattr(xano, "venue_pricing", lambda *a: {"guest_minimum": 0, "verdict": "", "lines": [], "cost_inputs": None})
    world["venues"] = [dict(venue("V1", fee=None), price_hidden=True), venue("V2", fee=None)]
    world["run"]([("search_venues", {"states": ["New York"]}), present(["V1", "V2"])])
    rows = {v["vendor_id"]: v["venue_fee_range"] for v in _search_result(world["log"])["venues"]}
    assert rows == {"V1": agent.PRICE_HELD, "V2": "rental not in this venue's PDF"}


def test_photographer_rows_say_held(world):          # noqa: F811
    v = {"vendor_id": "P1", "name": "Jane", "category": "Photography", "packages": [{"name": "Day", "price": None}],
         "price_range": [None, None], "package_count": 1}
    assert agent._pe_row(dict(v, price_hidden=True), None, True)["pricing"] == agent.PRICE_HELD
    assert "pricing" not in agent._pe_row(v, None, True)


@pytest.mark.parametrize("held", [True, False])
def test_whole_wedding_locks_a_hidden_price_and_estimates_a_missing_one(w, held):          # noqa: F811
    mark = {"price_hidden": True} if held else {}
    w.venues = [dict({k: x for k, x in v.items()}, venue_fee_range=[None, None], food_minimum=0, **mark) for v in w.venues]
    w.pe = {k: [dict(v, from_price=None, price_range=[None, None], **mark) for v in vs] for k, vs in w.pe.items()}
    w.listings["Flowers"] = [dict({k: x for k, x in v.items() if k != "florist_pricing"}, **mark) for v in w.listings["Flowers"]]
    out = ask(w, FREE, "Plan my wedding", {"action": "start", "skip": ["area"]})
    rows = rows_of(out)
    for s in ("Venue", "Photography", "Entertainment", "Flowers"):
        assert bool(rows[s].get("locked")) is held, (s, rows[s])
        if held:
            assert rows[s]["badge"] == (ww.REAL_LOCKED if s in ("Photography", "Entertainment") else ww.PRICED_LOCKED)
    assert leaks(out) == []
    assert not held or proposal_of(out)["total"] is None
