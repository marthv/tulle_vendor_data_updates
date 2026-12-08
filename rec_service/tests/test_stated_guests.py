"""REC_STATED_GUESTS (2026-12-08): a guest count / maximum budget stated in the couple's message is used for the search,
every card's total and label, and later turns - not the saved profile's. Staging 2026-12-07: profile 100, typed
"under $40,000 for 120 guests", cards said "for 100 guests", one total was over $40,000. No network, no model."""
import json

import pytest

import agent
import config
import estimate
from test_repeats_and_filters import _search_result, present, venue, world  # noqa: F401

ASK = "Show me venues under $40,000 for 120 guests"
# V1 is cheap, V2 is over $40,000 at 120 guests (and under it at 100), V3 is cheap.
INPUTS = {"V1": {"rental": 5000, "pp_fb": 150, "service_pct": 20},
          "V2": {"rental": 8000, "pp_fb": 230, "service_pct": 20},
          "V3": {"rental": 6000, "pp_fb": 160, "service_pct": 20},
          "V4": {"rental": 5500, "pp_fb": 155, "service_pct": 20}}


def total(vid, g):
    return estimate.compute(INPUTS[vid], g)["total_before_tax_and_gratuity"]


@pytest.fixture
def w(world, monkeypatch):
    import xano
    world["venues"] = [venue("V1"), venue("V2"), venue("V3"), venue("V4")]

    def pricing(tok, vid, paid):
        p = {"guest_minimum": 0, "verdict": "", "headline": "", "source_note": "", "cost_inputs": INPUTS[vid],
             "lines": [{"line": "Rental fee", "source": "venue", "vs_market": "typical",
                        "amount": INPUTS[vid]["rental"], "pct": None, "detail": ""}]}
        return p
    monkeypatch.setattr(xano, "venue_pricing", pricing)
    monkeypatch.setattr(xano, "profile_of", lambda u: {"Wedding_Location_Updated": ["New York"],
                                                       "Wedding_Guest_Count": 100, "Wedding_Budget": 60000})
    return world


def _cards(res):
    return {c["vendor_id"]: c for c in res["cards"] + res["more_cards"]}


def test_sanity_totals_straddle_the_budget():
    assert total("V2", 100) < 40000 < total("V2", 120) and total("V1", 120) < 40000 and total("V3", 120) < 40000


def test_parser():
    f = agent.stated_guest_count
    assert f(ASK) == 120 and f("we have 85 people coming") == 85 and f("about 100-150 guests") == 0
    assert f("I updated my wedding details (guests: 100 → 120).") == 0 and f("under $40,000") == 0 and f("1 guest") == 0


def test_flag_default_off():
    assert config.STATED_GUESTS is False


SCRIPT = [("search_venues", {"states": ["New York"]}), present(["V1", "V3"])]


def test_on_search_cards_and_labels_use_the_stated_count(w, monkeypatch):
    monkeypatch.setattr(config, "STATED_GUESTS", True)
    res, _ = w["run"](SCRIPT, ask=ASK)
    assert w["calls"][0]["guests"] == 120
    r = _search_result(w["log"])
    assert r["filters_used"]["guests"] == 120
    for v in r["venues"]:
        assert v["pricing"]["estimate"]["guests"] == 120
    cards = _cards(res)
    for vid in ("V1", "V3"):
        assert cards[vid]["estimate_guests"] == 120 and cards[vid]["estimate_total"] == total(vid, 120)
        assert "for 120 guests" in cards[vid]["estimate_label"]
    assert res["search_filters"]["guests"] == 120


def test_off_is_the_profile_count_as_on_main(w):
    res, _ = w["run"](SCRIPT, ask=ASK)       # fails the user's intent on main: this documents the bug
    cards = _cards(res)
    assert cards["V1"]["estimate_guests"] == 100 and "for 100 guests" in cards["V1"]["estimate_label"]
    assert "total_over_stated_budget" not in json.dumps(_search_result(w["log"]))


def test_on_over_budget_venue_is_left_out(w, monkeypatch):
    monkeypatch.setattr(config, "STATED_GUESTS", True)
    res, _ = w["run"]([("search_venues", {"states": ["New York"]}), present(["V1", "V2", "V3", "V4"])], ask=ASK)
    r = _search_result(w["log"])
    assert "V2" not in [v["vendor_id"] for v in r["venues"]]
    assert r["left_out_for_minimums"]["total_over_stated_budget"] == 1
    assert all(c["estimate_total"] <= 40000 for c in _cards(res).values() if c.get("estimate_total"))
    assert "V2" not in _cards(res)


def test_on_a_named_over_budget_venue_is_shown_and_flagged(w, monkeypatch):
    monkeypatch.setattr(config, "STATED_GUESTS", True)
    w["venues"] = [venue("V2", name="Grand Hall"), venue("V1")]
    w["run"]([("search_venues", {"states": ["New York"], "keyword": "Grand Hall"}), present(["V2"])],
             ask="Is Grand Hall under $40,000 for 120 guests?")
    row = next(v for v in _search_result(w["log"])["venues"] if v["vendor_id"] == "V2")
    assert "over the $40,000" in row["over_stated_budget"]


def test_on_followup_keeps_the_stated_count(w, monkeypatch):
    monkeypatch.setattr(config, "STATED_GUESTS", True)
    # turn 2 states nothing: the chat's carried filters say 120
    res, _ = w["run"]([("search_venues", {"states": ["New York"]}), present(["V1"])], ask="show me more options",
                      active={"states": ["New York"], "guests": 120})
    assert w["calls"][0]["guests"] == 120
    assert _cards(res)["V1"]["estimate_guests"] == 120
    # ...until they state another count
    res, _ = w["run"](SCRIPT, ask="actually 90 guests", active={"states": ["New York"], "guests": 120})
    assert w["calls"][-1]["guests"] == 90 and _cards(res)["V1"]["estimate_guests"] == 90


def test_on_model_passing_the_profile_count_is_overridden_by_the_message(w, monkeypatch):
    monkeypatch.setattr(config, "STATED_GUESTS", True)
    res, _ = w["run"]([("search_venues", {"states": ["New York"], "guests": 100}), present(["V1"])], ask=ASK)
    assert w["calls"][0]["guests"] == 120 and _cards(res)["V1"]["estimate_guests"] == 120


def test_on_profile_refresh_message_uses_the_profile(w, monkeypatch):
    monkeypatch.setattr(config, "STATED_GUESTS", True)
    res, _ = w["run"](SCRIPT, ask="I updated my wedding details (guests: 90 → 100).",
                      active={"states": ["New York"], "guests": 90})
    assert _cards(res)["V1"]["estimate_guests"] == 100


def test_on_free_couple_gets_no_figures(w, monkeypatch):
    monkeypatch.setattr(config, "STATED_GUESTS", True)
    res, _ = w["run"]([("search_venues", {"states": ["New York"]}), present(["V1"])], ask=ASK, detail="free")
    txt = json.dumps(_search_result(w["log"]))
    assert "estimate" not in txt and "over_stated_budget" not in txt and "total_over_stated_budget" not in txt


def test_flag_off_is_identical_with_and_without_stated_text(w):
    """Off: the count in the message changes nothing - same output as a message that states none."""
    a, _ = w["run"](SCRIPT, ask=ASK)
    la = json.dumps(_search_result(w["log"]), sort_keys=True)
    b, _ = w["run"](SCRIPT, ask="Show me venues")
    lb = json.dumps(_search_result(w["log"]), sort_keys=True)
    assert la == lb and json.dumps(a["cards"], sort_keys=True) == json.dumps(b["cards"], sort_keys=True)
