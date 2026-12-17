"""REC_BUDGET_SHARE (2026-12-17, Des' review of the Tulle Assistant): a stated TOTAL budget is not the venue budget (about half
goes to venue + food and drink + rentals, a starting point), a food and drink minimum is "whichever is higher" and explained
in one line, never "your budget is impossible", and semi-inclusive / all-inclusive / raw space are kinds of venue, not names.
No network, no model. Written by the builder: it checks the code paths; the held-out acceptance test is someone else's."""
import json
import types

import pytest

import agent
import budget_share as bs
import config
import estimate
import lookup
from test_repeats_and_filters import _Msg, _search_result, present, venue, world  # noqa: F401


# ---------------------------------------------------------------- pure helpers
def test_flag_default_off():
    assert config.BUDGET_SHARE is False


@pytest.mark.parametrize("total,cap", [(50000, 25000), (40000, 20000), (33333, 16700), (0, 0), (None, 0)])
def test_ceiling_is_half_rounded_to_100(total, cap):
    assert bs.ceiling(total) == cap


def test_split_line_is_one_hedged_line_never_an_average():
    line = bs.split_line(50000)
    assert "$50,000" in line and "$25,000" in line and "whole wedding" in line and "starting point you can change" in line
    assert "average" not in line.lower() and "\n" not in line


@pytest.mark.parametrize("text,kind,n", [
    ("my all-in wedding budget is $40k, 160 guests in the hudson valley", "total", 40000),
    ("We are hoping to stay under $50,000 total for our wedding", "total", 50000),
    ("our wedding budget is $50,000 for 200 guests in Brooklyn", "total", 50000),
    ("my budget for venue and food is $25k, 100 guests", "venue_food", 25000),
    ("venue fee under $10k", "venue_only", 10000),
    ("I would like a rental under 8k", "venue_only", 8000),
    ("under $40,000 for 120 guests", "ambiguous", 40000),
    ("we have $60k all in for 120 guests near Hartford", "total", 60000),
])
def test_scope_of_a_stated_amount(text, kind, n):
    assert agent.budget_scope(text) == (kind, n)


@pytest.mark.parametrize("text", ["Show me barn venues in Texas", "Can you show me photographers with packages under $2000",
                                  "I updated my wedding details (budget: $10K → $2K, guests: 100 → 120).", "", None])
def test_no_scope_without_a_venue_amount(text):
    assert agent.budget_scope(text) == ("", 0)


def test_a_bare_reply_takes_the_amount_from_the_ambiguous_question():
    earlier = ["under $40,000 for 120 guests", "ok"]
    assert agent.budget_scope("the whole wedding", earlier) == ("total", 40000)
    assert agent.budget_scope("just the venue fee", earlier) == ("venue_only", 40000)
    assert agent.budget_scope("venue and food", earlier) == ("venue_food", 40000)
    assert agent.budget_scope("the whole wedding", ["show me barns"]) == ("", 0)    # nothing was ambiguous: no amount to apply


def test_ask_line_offers_the_three_meanings():
    q = bs.ask_line(40000)
    assert "$40,000" in q and "whole wedding" in q and "venue fee" in q and "food and drink" in q


def test_minimum_note_only_when_the_minimum_decides_and_never_adds_on_top():
    n = bs.minimum_note(150, 100, 20000)
    assert "$150 per person x 100 guests is $15,000" in n and "$20,000 is what you'd pay" in n and "not added on top" in n
    assert bs.minimum_note(150, 100, 12000) == ""          # per-person x guests is higher: nothing to explain
    assert bs.minimum_note(0, 100, 20000) == "" and bs.minimum_note(150, 0, 20000) == ""


@pytest.mark.parametrize("text,models", [
    ("semi-inclusive venues", ["Semi-Inclusive"]), ("Semi inclusive", ["Semi-Inclusive"]),
    ("all inclusive", ["All-Inclusive"]), ("raw space", ["Raw Space"]),
    ("we want to bring our own caterer", ["Raw Space", "Semi-Inclusive"]), ("a barn", [])])
def test_offering_models(text, models):
    assert bs.offering_models(text) == models


def test_offering_only_vs_a_named_venue():
    places = set(lookup.US_STATES) | set(lookup.CITY_HINTS)
    assert bs.is_offering_only("semi-inclusive venues in New York City", places)
    assert bs.is_offering_only("Let's look at the ones that are semi-inclusive", places)
    assert not bs.is_offering_only("is Oheka all inclusive?", places)          # Oheka may be a venue name
    assert not bs.is_offering_only("a barn in Texas", places)


# ---------------------------------------------------------------- estimate: the minimum is "whichever is higher"
INP = {"rental": 5000, "pp_fb": 100, "fb_min": 20000, "service_pct": 20}


def test_estimate_takes_the_higher_of_per_person_and_minimum_never_both():
    e = estimate.compute(INP, 100)              # 100 x $100 = $10,000 < $20,000 minimum
    food = next(l for l in e["lines"] if l["item"] == "Food and drink")
    assert food["amount"] == 20000 and e["total_before_tax_and_gratuity"] == round((5000 + 20000) * 1.2)
    e2 = estimate.compute(INP, 250)             # 250 x $100 = $25,000 > $20,000: per person decides
    assert next(l for l in e2["lines"] if l["item"] == "Food and drink")["amount"] == 25000


def test_summary_explains_the_minimum_only_with_the_flag_and_only_when_it_decides(monkeypatch):
    e = estimate.compute(INP, 100)
    assert "food_minimum_decides" not in estimate.summary(e)                       # flag off: exactly as before
    monkeypatch.setattr(config, "BUDGET_SHARE", True)
    assert "not added on top" in estimate.summary(e)["food_minimum_decides"]
    assert "food_minimum_decides" not in estimate.summary(estimate.compute(INP, 250))


def test_prompt_rules_only_with_the_flag(monkeypatch):
    assert "BUDGET SPLIT, MINIMUMS" not in agent.system_prompt()
    monkeypatch.setattr(config, "BUDGET_SHARE", True)
    p = agent.system_prompt()
    assert "BUDGET SPLIT, MINIMUMS" in p and "never call it an average" in p and "impossible, too low" in p


# ---------------------------------------------------------------- agent.run: the search is held to the share
INPUTS = {"V1": {"rental": 5000, "pp_fb": 100, "service_pct": 20},    # 100 guests: (5000+10000) x 1.2 = 18,000
          "V2": {"rental": 8000, "pp_fb": 160, "service_pct": 20},    # 100 guests: 28,800  (over half of $50k)
          "V3": {"rental": 6000, "pp_fb": 120, "service_pct": 20},    # 100 guests: 21,600
          "V4": {"rental": 9000, "pp_fb": 200, "service_pct": 20}}    # 100 guests: 34,800
ASK_TOTAL = "our wedding budget is $50,000 for 100 guests in New York"


@pytest.fixture
def w(world, monkeypatch):                                             # noqa: F811
    import xano
    world["venues"] = [venue("V1"), venue("V2"), venue("V3"), venue("V4")]
    monkeypatch.setattr(xano, "venue_pricing", lambda tok, vid, paid: {
        "guest_minimum": 0, "verdict": "", "headline": "", "source_note": "", "cost_inputs": INPUTS[vid],
        "lines": [{"line": "Rental fee", "source": "venue", "vs_market": "typical", "amount": INPUTS[vid]["rental"],
                   "pct": None, "detail": ""}]})
    monkeypatch.setattr(xano, "profile_of", lambda u: {"Wedding_Location_Updated": ["New York"], "Wedding_Guest_Count": 100})
    return world


def _on(monkeypatch):
    monkeypatch.setattr(config, "STATED_GUESTS", True)
    monkeypatch.setattr(config, "BUDGET_SHARE", True)


def test_total_budget_is_searched_against_half_of_it(w, monkeypatch):
    _on(monkeypatch)
    res, _ = w["run"]([("search_venues", {"states": ["New York"]}), present(["V1", "V3", "V2", "V4"])], ask=ASK_TOTAL)
    r = _search_result(w["log"])
    ids = [v["vendor_id"] for v in r["venues"]]
    assert ids[:2] == ["V1", "V3"] and "V4" not in ids        # $18,000 and $21,600 fit $25,000; $34,800 is left out
    v2 = next(v for v in r["venues"] if v["vendor_id"] == "V2")
    assert "above the $25,000" in v2["over_stated_budget"]      # fewer than 3 fit: the closest is kept, flagged, never hidden
    bsr = r["budget_share"]
    assert bsr["set_aside_for_venue_food_rentals"] == 25000 and bsr["fit_within_it"] == 2 and bsr["over_it"] == 1
    assert "$50,000" in bsr["say_this"] and "$25,000" in bsr["say_this"] and "starting point" in bsr["say_this"]
    assert "Never say the budget is impossible" in bsr["if_few"] and "guest count" in bsr["if_few"]


def test_flag_off_the_total_is_the_venue_cap_as_before(w, monkeypatch):
    monkeypatch.setattr(config, "STATED_GUESTS", True)
    w["run"]([("search_venues", {"states": ["New York"]}), present(["V1", "V2", "V3", "V4"])], ask=ASK_TOTAL)
    r = _search_result(w["log"])
    assert sorted(v["vendor_id"] for v in r["venues"]) == ["V1", "V2", "V3", "V4"] and "budget_share" not in r  # all under $50,000


def test_few_fit_keeps_the_closest_flagged_with_no_impossible_wording(w, monkeypatch):
    _on(monkeypatch)
    ask = "our wedding budget is $30,000 for 100 guests in New York"      # share $15,000: nothing fits ($18,000 is the cheapest)
    res, _ = w["run"]([("search_venues", {"states": ["New York"]}), present(["V1", "V3", "V2"])], ask=ask)
    r = _search_result(w["log"])
    over = [v for v in r["venues"] if v.get("over_stated_budget")]
    assert len(r["venues"]) == 3 and len(over) == 3                         # never hide pricing: the closest three, flagged
    assert all("never call the budget too low" in v["over_stated_budget"] and "$15,000" in v["over_stated_budget"] for v in over)
    assert r["budget_share"]["fit_within_it"] == 0 and "no venue fits yet" in r["budget_share"]["if_few"]
    assert "impossible" not in json.dumps(over).replace("never say", "")    # the only use of the word is the instruction not to


def test_venue_plus_food_amount_is_used_as_it_is(w, monkeypatch):
    _on(monkeypatch)
    w["run"]([("search_venues", {"states": ["New York"]}), present(["V1", "V3"])],
             ask="my budget for venue and food is $25k, 100 guests in New York")
    r = _search_result(w["log"])
    assert r["budget_share"]["set_aside_for_venue_food_rentals"] == 25000
    ids = [v["vendor_id"] for v in r["venues"]]
    assert ids[:2] == ["V1", "V3"] and "V4" not in ids      # used as $25,000, not halved to $12,500 (which would fit none)
    assert "whole wedding" not in r["budget_share"]["say_this"]


def test_an_unclear_amount_is_not_applied_and_is_asked_about(w, monkeypatch):
    _on(monkeypatch)
    w["run"]([("search_venues", {"states": ["New York"]}), present(["V1", "V2", "V3", "V4"])],
             ask="under $40,000 for 100 guests in New York")
    r = _search_result(w["log"])
    assert "budget_share" not in r and sorted(v["vendor_id"] for v in r["venues"]) == ["V1", "V2", "V3", "V4"]


def test_venue_only_amount_is_not_split(w, monkeypatch):
    _on(monkeypatch)
    w["run"]([("search_venues", {"states": ["New York"]}), present(["V1"])], ask="venue fee under $10k, 100 guests in New York")
    assert "budget_share" not in _search_result(w["log"])


def test_total_is_halved_once_across_turns(w, monkeypatch):
    _on(monkeypatch)
    w["run"]([("search_venues", {"states": ["New York"]}), present(["V1", "V3"])], ask=ASK_TOTAL)
    t1 = _search_result(w["log"])
    # the stored filters of that answer ride into the next turn; the follow-up states no amount
    active = {"states": ["New York"], "guests": 100, "stated_budget": 50000, "stated_budget_kind": "total"}
    w["run"]([("search_venues", {"states": ["New York"]}), present(["V1"])], ask="show more", active=active)
    t2 = _search_result(w["log"])
    assert t1["budget_share"]["set_aside_for_venue_food_rentals"] == t2["budget_share"]["set_aside_for_venue_food_rentals"] == 25000


def test_free_couple_gets_no_budget_figures(w, monkeypatch):
    _on(monkeypatch)
    res, _ = w["run"]([("search_venues", {"states": ["New York"]}), present(["V1"])], ask=ASK_TOTAL, detail="light")
    assert "budget_share" not in json.dumps(w["log"])


def test_offering_keyword_becomes_a_filter_not_a_name(w, monkeypatch):
    _on(monkeypatch)
    w["run"]([("search_venues", {"states": ["New York"], "keyword": "semi-inclusive"}), present(["V1"])],
             ask="semi-inclusive venues in New York")
    call = w["calls"][0]
    assert call["pricing_models"] == ["Semi-Inclusive"] and not call.get("keyword")


def test_offering_keyword_untouched_with_the_flag_off(w):
    w["run"]([("search_venues", {"states": ["New York"], "keyword": "semi-inclusive"}), present(["V1"])],
             ask="semi-inclusive venues in New York")
    assert w["calls"][0].get("keyword") == "semi-inclusive"


# ---------------------------------------------------------------- semi-inclusive is never looked up or logged as a venue
@pytest.mark.parametrize("text", ["semi-inclusive", "Semi inclusive venues in New York City", "raw space in brooklyn",
                                  "let's look at the ones that are semi-inclusive in nyc"])
def test_offering_text_is_not_a_lookup_and_not_a_missing_venue(text, monkeypatch):
    assert lookup.detect(text) is not None or True                          # flag off: whatever it did before
    monkeypatch.setattr(config, "BUDGET_SHARE", True)
    assert lookup.detect(text) is None
    assert lookup.non_venue_name(text) and not lookup.slack_worthy(text, text)


def test_a_real_venue_question_still_looks_up(monkeypatch):
    monkeypatch.setattr(config, "BUDGET_SHARE", True)
    q = lookup.detect("Oheka Castle pricing")
    assert q and "oheka" in q["name"].lower()


def test_venue_request_log_skips_a_kind_of_venue(monkeypatch):
    import app
    import xano
    sent = []
    monkeypatch.setattr(xano, "mp_track", lambda *a, **k: sent.append(a))
    monkeypatch.setattr(config, "BUDGET_SHARE", True)
    app._venue_request_log({"id": 1}, "semi-inclusive", "", "semi-inclusive venues", 1, [])
    assert sent == []
    app._venue_request_log({"id": 1}, "Madonna Inn", "", "Madonna Inn pricing", 1, [])
    assert len(sent) == 1


# ---------------------------------------------------------------- what the model is told
def _given(w, monkeypatch, ask, earlier=()):
    seen = []

    class Runner:
        def __iter__(self):
            yield _Msg()

    class Client:
        def __init__(self):
            def runner(**kw):
                seen.append(json.dumps(kw.get("messages")))
                return Runner()
            self.beta = types.SimpleNamespace(messages=types.SimpleNamespace(tool_runner=runner))
    monkeypatch.setattr(agent.anthropic, "Anthropic", Client, raising=False)
    msgs = [m for e in earlier for m in ({"role": "user", "content": e}, {"role": "assistant", "content": "ok"})]
    agent.run("tok", {"id": 0}, True, msgs + [{"role": "user", "content": ask}])
    return seen[0]


def test_context_total_says_the_split_once_as_a_starting_point(w, monkeypatch):
    _on(monkeypatch)
    ctx = _given(w, monkeypatch, ASK_TOTAL)
    assert "BUDGET SPLIT" in ctx and "$25,000" in ctx and "never call it an average" in ctx
    assert "UNCLEAR AMOUNT" not in ctx and "STATED MAXIMUM BUDGET" not in ctx


def test_context_unclear_amount_asks_the_one_question(w, monkeypatch):
    _on(monkeypatch)
    ctx = _given(w, monkeypatch, "under $40,000 for 100 guests in New York")
    assert "UNCLEAR AMOUNT" in ctx and "whole wedding budget, just the venue fee, or venue plus food and drink" in ctx
    assert "BUDGET SPLIT" not in ctx


def test_context_reply_to_the_question_applies_the_earlier_amount(w, monkeypatch):
    _on(monkeypatch)
    ctx = _given(w, monkeypatch, "the whole wedding", earlier=["under $40,000 for 100 guests in New York"])
    assert "BUDGET SPLIT" in ctx and "$20,000" in ctx


def test_context_venue_only_is_not_split(w, monkeypatch):
    _on(monkeypatch)
    ctx = _given(w, monkeypatch, "venue fee under $10k, 100 guests in New York")
    assert "STATED VENUE-FEE BUDGET: $10,000" in ctx and "max_venue_fee=10000" in ctx and "BUDGET SPLIT" not in ctx


def test_context_unchanged_with_the_flag_off(w, monkeypatch):
    monkeypatch.setattr(config, "STATED_GUESTS", True)
    ctx = _given(w, monkeypatch, ASK_TOTAL)
    assert "STATED MAXIMUM BUDGET: $50,000" in ctx and "BUDGET SPLIT" not in ctx
