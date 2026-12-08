"""REC_STATED_GUESTS, round 2 (2026-12-08): a named-venue lookup prices at the guest count the message states or the chat
carries; a stated total budget is carried to "Show more"; the guest-count and total-budget detectors do not fire on
sleeping counts, rental caps, other vendors or quoted answers. No network, no model."""
import json
import sys
import pathlib

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
import pytest  # noqa: E402

import agent  # noqa: E402
import config  # noqa: E402
import xano  # noqa: E402
from test_name_lookup import env, ask  # noqa: E402,F401
from test_stated_guests import w, INPUTS, total  # noqa: E402,F401
from test_repeats_and_filters import world  # noqa: E402,F401
from test_repeats_and_filters import _search_result, present, venue  # noqa: E402,F401

INP = {"rental": 5000, "pp_fb": 150, "service_pct": 20}
LOOKUP_PRICING = {"vendor_id": "V2173", "headline": "", "guest_minimum": 0, "verdict": "", "source_note": "",
                  "lines": [{"line": "Rental fee", "detail": "x", "source": "venue", "vs_market": "typical",
                             "amount": 5000, "pct": None}], "cost_inputs": INP}


def _card(j):
    return j["cards"][0]


@pytest.fixture
def lk(env, monkeypatch):
    monkeypatch.setattr(xano, "venue_pricing", lambda tok, vid, full: dict(LOOKUP_PRICING, vendor_id=vid))
    monkeypatch.setattr(xano, "profile_of", lambda u: {"Wedding_Guest_Count": 100, "Wedding_Budget": 60000})
    return env


def test_lookup_flag_off_prices_at_profile_count_even_when_message_states_one(lk):
    j = ask("how much is Oheka Castle for 120 guests")
    assert _card(j)["estimate_guests"] == 100 and "for 100 guests" in _card(j)["estimate_label"]


def test_lookup_on_prices_at_the_stated_count(lk, monkeypatch):
    monkeypatch.setattr(config, "STATED_GUESTS", True)
    j = ask("how much is Oheka Castle for 120 guests")
    assert _card(j)["estimate_guests"] == 120 and "for 120 guests" in _card(j)["estimate_label"]
    assert _card(j)["estimate_total"] == agent.estimate.compute(INP, 120)["total_before_tax_and_gratuity"]


def test_lookup_on_uses_the_count_the_chat_carries(lk, monkeypatch):
    monkeypatch.setattr(config, "STATED_GUESTS", True)
    lk["history"] = [{"role": "assistant", "text": "x", "cards": [], "filters": {"states": ["New York"], "guests": 90}}]
    j = ask("oheka castle")
    assert _card(j)["estimate_guests"] == 90
    j = ask("oheka castle for 130 guests")          # a new count in the message beats the carried one
    assert _card(j)["estimate_guests"] == 130


def test_lookup_off_ignores_carried_count(lk):
    lk["history"] = [{"role": "assistant", "text": "x", "cards": [], "filters": {"guests": 90}}]
    assert _card(ask("oheka castle"))["estimate_guests"] == 100


def test_lookup_on_free_couple_still_gets_no_figures(lk, monkeypatch):
    monkeypatch.setattr(config, "STATED_GUESTS", True)
    lk["forever"] = lk["access"] = False
    j = ask("how much is Oheka Castle for 120 guests")
    assert "estimate_label" not in _card(j) and "estimate_total" not in _card(j) and "venue_fee_range" not in _card(j)


# ---------------------------------------------------------------- B: the stated budget survives to "Show more"

def test_stated_budget_is_stored_and_carried(w, monkeypatch):
    monkeypatch.setattr(config, "STATED_GUESTS", True)
    res, _ = w["run"]([("search_venues", {"states": ["New York"]}), present(["V1", "V3"])],
                      ask="Show me venues under $40,000 for 120 guests")
    assert res["search_filters"]["stated_budget"] == 40000
    w["venues"] = [venue("V1"), venue("V2"), venue("V3"), venue("V4")]
    w["run"]([("search_venues", {"states": ["New York"]}), present(["V1"])], ask="show me more options",
             active={"states": ["New York"], "guests": 120, "stated_budget": 40000})
    r = _search_result(w["log"])
    assert "V2" not in [v["vendor_id"] for v in r["venues"]]          # V2 is over $40,000 at 120 guests


def test_carried_budget_off_changes_nothing(w):
    w["run"]([("search_venues", {"states": ["New York"]}), present(["V1", "V2"])], ask="show me more options",
             active={"states": ["New York"], "guests": 120, "stated_budget": 40000})
    assert "V2" in [v["vendor_id"] for v in _search_result(w["log"])["venues"]]


def test_fewer_than_three_left_keeps_the_closest_marked_over(w, monkeypatch):
    monkeypatch.setattr(config, "STATED_GUESTS", True)
    res, _ = w["run"]([("search_venues", {"states": ["New York"]}), present(["V1", "V2", "V3"])],
                      ask="Show me venues under $30,000 for 120 guests")
    r = _search_result(w["log"])
    ids = [v["vendor_id"] for v in r["venues"]]
    over = [v for v in r["venues"] if v.get("over_stated_budget")]
    assert len(ids) >= 3 and over                                      # nothing silently vanished
    assert all(total(v["vendor_id"], 120) > 30000 for v in over)


# ---------------------------------------------------------------- detectors on real typed questions

@pytest.mark.parametrize("text", [
    "more options that also include onsite accommodations for at least 50 people",
    "a venue that holds 300 people", "capacity of 300 people", "rooms to sleep 40 guests",
    "wedding party of 12 people",
])
def test_not_a_guest_count(text):
    assert agent.stated_guest_count(text) == 0


@pytest.mark.parametrize("text,n", [("less than 100 people", 100), ("max 120 guests", 120), ("minimum of 25 guests", 25),
                                    ("under $40,000 for 120 guests", 120)])
def test_still_a_guest_count(text, n):
    assert agent.stated_guest_count(text) == n


@pytest.mark.parametrize("text", [
    "Venue fee less than 5k international venue", "castle venue in dallas texas under $7,000",
    "inland empire venue under 5,000", "I would like to see venues that are under $3,000",
    "Can you show venues under $4000?", "looking for a farm venue in pennsylvania or virginia for under $7,000",
    "Can you show me photographers with packages under $2000", "Can you show me caters for my guest count under $2000",
    "Vendors in the dmv under $5000",
    "give the cost breakdown - Wadsworth Mansion is the cheapest at about $26,820 for 100 guests, but its PDF lists only "
    "the $7,000 rental, so food, ceremony and service are estimates. Next is Squantum at about $41,205",
    "I updated my wedding details (budget: $10K → $2K, guests: 100 → 120).",
])
def test_not_an_all_in_budget(text):
    assert agent.stated_total_budget(text) == 0


@pytest.mark.parametrize("text,n", [
    ("under $40,000 for 120 guests", 40000), ("Okay my budget is 40k for max 120 guests", 40000),
    ("Show me all-inclusive venues for 120 guests under $30k in Brooklyn", 30000),
    ("We are hoping to stay under $50,000 total for our wedding", 50000),
    ("i want around 150 people for around 45k", 45000),
    ("wedding in north texas under 12000 for everything", 12000),
    ("venues like morningside inn in maryland for 175 people under $9000", 9000),
])
def test_is_an_all_in_budget(text, n):
    assert agent.stated_total_budget(text) == n
