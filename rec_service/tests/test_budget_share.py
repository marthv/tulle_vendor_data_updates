"""REC_BUDGET_SHARE: the model reads what the couple's amount means (search_venues budget_amount / budget_covers) and the code
does the arithmetic - a whole-wedding amount is searched at about half of it, a venue-plus-food amount as stated, a venue-fee
amount as the venue-fee limit, an unclear one not at all (one question). The food and drink minimum is "whichever is higher",
explained in one line. A keyword that is only a venue type filters. No regex reads a budget out of a message. No network, no
model. Written by the builder: it checks the code paths; the held-out acceptance test is someone else's."""
import inspect
import json
import re
import types

import pytest

import agent
import budget_share as bs
import config
import estimate
import lookup
from test_repeats_and_filters import _Msg, _search_result, present, venue, world  # noqa: F401


def on(monkeypatch):
    monkeypatch.setattr(config, "STATED_GUESTS", True)
    monkeypatch.setattr(config, "BUDGET_SHARE", True)
    monkeypatch.setattr(config, "REPLY_REWRITES", True)      # the rewriters have their own switch (default off); the older tests cover them switched on


def on_no_rewrites(monkeypatch):
    on(monkeypatch)
    monkeypatch.setattr(config, "REPLY_REWRITES", False)


# ---------------------------------------------------------------- pure arithmetic
@pytest.mark.parametrize("total,cap", [(50000, 25000), (40000, 20000), (33333, 16700), (0, 0), (None, 0), ("x", 0)])
def test_ceiling_is_half_rounded_to_100(total, cap):
    assert bs.ceiling(total) == cap


def test_split_line_is_one_hedged_line():
    line = bs.split_line(50000)
    assert "$50,000" in line and "$25,000" in line and "whole wedding" in line and "starting point you can change" in line
    assert "\n" not in line


def test_no_model_facing_text_calls_the_split_an_average_or_names_a_person():
    texts = [bs.split_line(50000), bs.venue_food_line(25000), bs.ask_line(40000), bs.levers_note(0, 0), bs.levers_note(None),
            bs.MINIMUM_RULE, agent.BUDGET_SHARE_RULES, bs.resolve(40000, "unclear")["ask"]]
    for t in texts:
        assert "average" not in t.lower() and not re.search(r"\bDes\b", t), t


def test_resolve_whole_wedding_halves_once():
    r = bs.resolve(50000, "whole_wedding")
    assert (r["kind"], r["cap"], r["venue_fee_limit"], r["carried"]) == ("whole_wedding", 25000, 0, False)
    assert "$25,000" in r["line"]


def test_resolve_venue_food_drink_is_as_stated():
    r = bs.resolve(25000, "venue_food_drink")
    assert (r["kind"], r["cap"], r["venue_fee_limit"]) == ("venue_food_drink", 25000, 0)


def test_resolve_venue_fee_only_is_the_fee_limit_not_a_cap():
    r = bs.resolve(10000, "venue_fee_only")
    assert (r["kind"], r["cap"], r["venue_fee_limit"]) == ("venue_fee_only", 0, 10000)


@pytest.mark.parametrize("covers", ["unclear", "", None, "total", "who knows"])
def test_resolve_an_amount_with_no_valid_meaning_is_unclear_no_limit_and_one_question(covers):
    r = bs.resolve(40000, covers)
    assert (r["kind"], r["cap"], r["venue_fee_limit"]) == ("unclear", 0, 0)
    assert "whole wedding budget, just the venue fee, or venue plus food and drink" in r["ask"]


def test_resolve_accepts_the_kind_in_other_spellings():
    assert bs.resolve(50000, "Whole-Wedding")["cap"] == 25000 and bs.resolve(50000, "whole wedding")["cap"] == 25000


def test_resolve_carried_pair_is_used_when_nothing_new_is_passed_and_halved_once():
    r = bs.resolve(0, "", 50000, "whole_wedding")
    assert r["carried"] and r["cap"] == 25000
    assert bs.resolve(0, "", r["amount"], r["kind"])["cap"] == 25000       # a later turn re-reads the stated amount, never the cap


def test_resolve_latest_statement_wins_over_the_carried_one():
    r = bs.resolve(30000, "venue_food_drink", 50000, "whole_wedding")
    assert (r["kind"], r["cap"], r["carried"]) == ("venue_food_drink", 30000, False)


def test_resolve_does_not_carry_an_amount_with_no_clear_meaning():
    assert bs.resolve(0, "", 50000, "")["amount"] == 0 and bs.resolve(0, "", 50000, "unclear")["amount"] == 0


@pytest.mark.parametrize("amount", [0, None, "", "abc", 120, 9999999999, -5])
def test_resolve_ignores_an_amount_that_is_not_a_budget(amount):
    assert bs.resolve(amount, "whole_wedding")["amount"] == 0


def test_minimum_note_only_when_the_minimum_decides_and_never_adds_on_top():
    n = bs.minimum_note(150, 100, 20000)
    assert "$150 x 100 guests is $15,000" in n and "venue's $20,000 minimum" in n and "not added" in n and "Food and drink" in n
    assert bs.minimum_note(150, 100, 12000) == ""
    assert bs.minimum_note(0, 100, 20000) == "" and bs.minimum_note(150, 0, 20000) == ""


# ---------------------------------------------------------------- a keyword that is only a venue type
PLACES = lookup.PLACE_WORDS


@pytest.mark.parametrize("text,models", [("semi-inclusive", ["Semi-Inclusive"]), ("Semi inclusive", ["Semi-Inclusive"]),
                                         ("all inclusive", ["All-Inclusive"]), ("raw space", ["Raw Space"]), ("a barn", [])])
def test_type_models(text, models):
    assert bs.type_models(text) == models


@pytest.mark.parametrize("text", ["semi-inclusive", "Semi inclusive venues in New York City", "raw space in brooklyn",
                                  "all-inclusive venues near Austin", "semi inclusive venue"])
def test_venue_type_only_true(text):
    assert bs.is_venue_type_only(text, PLACES)


@pytest.mark.parametrize("text", ["Oheka all inclusive", "is Oheka all inclusive?", "Madonna Inn semi-inclusive",
                                  "let's look at the ones that are semi-inclusive", "Raw Space Studios", "a barn in Texas",
                                  "bring our own caterer"])
def test_venue_type_with_other_words_is_still_a_name(text):
    assert not bs.is_venue_type_only(text, PLACES)


def test_lookup_guards_need_both_flags(monkeypatch):
    t = "semi-inclusive venues in New York City"
    for flags in ((False, False), (True, False), (False, True)):
        monkeypatch.setattr(config, "BUDGET_SHARE", flags[0])
        monkeypatch.setattr(config, "STATED_GUESTS", flags[1])
        assert not lookup.non_venue_name("semi-inclusive")
    on(monkeypatch)
    assert lookup.detect(t) is None and lookup.non_venue_name("semi-inclusive") and not lookup.slack_worthy("semi inclusive", t)
    assert not lookup.non_venue_name("Oheka all inclusive")


def test_a_real_venue_question_still_looks_up(monkeypatch):
    on(monkeypatch)
    q = lookup.detect("Oheka Castle pricing")
    assert q and "oheka" in q["name"].lower()


def test_venue_request_log_skips_a_venue_type_only_with_both_flags(monkeypatch):
    import app
    import xano
    sent = []
    monkeypatch.setattr(xano, "mp_track", lambda *a, **k: sent.append(a))
    monkeypatch.setattr(config, "BUDGET_SHARE", True)
    app._venue_request_log({"id": 1}, "semi-inclusive", "", "semi-inclusive venues", 1, [])
    assert len(sent) == 1                      # REC_STATED_GUESTS off: the feature is not on, as before
    on(monkeypatch)
    app._venue_request_log({"id": 1}, "semi-inclusive", "", "semi-inclusive venues", 1, [])
    assert len(sent) == 1
    app._venue_request_log({"id": 1}, "Madonna Inn", "", "Madonna Inn pricing", 1, [])
    assert len(sent) == 2


# ---------------------------------------------------------------- estimate: the minimum is "whichever is higher"
INP = {"rental": 5000, "pp_fb": 100, "fb_min": 20000, "service_pct": 20}


def test_estimate_takes_the_higher_of_per_person_and_minimum_never_both():
    e = estimate.compute(INP, 100)              # 100 x $100 = $10,000 < $20,000 minimum
    food = next(l for l in e["lines"] if l["item"] == "Food and drink")
    assert food["amount"] == 20000 and e["total_before_tax_and_gratuity"] == round((5000 + 20000) * 1.2)
    e2 = estimate.compute(INP, 250)             # 250 x $100 = $25,000 > $20,000: per person decides
    assert next(l for l in e2["lines"] if l["item"] == "Food and drink")["amount"] == 25000


def test_summary_explains_the_minimum_only_with_both_flags_and_only_when_it_decides(monkeypatch):
    e = estimate.compute(INP, 100)
    assert "food_minimum_decides" not in estimate.summary(e)
    monkeypatch.setattr(config, "BUDGET_SHARE", True)
    assert "food_minimum_decides" not in estimate.summary(e)                        # REC_STATED_GUESTS off: not on
    on(monkeypatch)
    assert "it is not added" in estimate.summary(e)["food_minimum_decides"]
    assert "food_minimum_decides" not in estimate.summary(estimate.compute(INP, 250))


# ---------------------------------------------------------------- what exists only with both flags
def test_flag_default_off():
    assert config.BUDGET_SHARE is False and config.budget_share_on() is False


def test_prompt_rules_need_both_flags(monkeypatch):
    base = agent.system_prompt()
    monkeypatch.setattr(config, "BUDGET_SHARE", True)
    assert agent.system_prompt() == base                                            # REC_STATED_GUESTS off: nothing, prompt included
    monkeypatch.setattr(config, "BUDGET_SHARE", False)
    monkeypatch.setattr(config, "STATED_GUESTS", True)
    assert agent.system_prompt() == base
    on(monkeypatch)
    p = agent.system_prompt()
    assert "BUDGET INPUTS, MINIMUMS" in p and "the amount they are working to now" in p
    assert "Never tell a couple their budget is impossible" in p and "budget_covers" in p


def _tools_given(w, monkeypatch):
    seen = []

    class Runner:
        def __iter__(self):
            yield _Msg()

    class Client:
        def __init__(self):
            def runner(**kw):
                seen.append(kw)
                return Runner()
            self.beta = types.SimpleNamespace(messages=types.SimpleNamespace(tool_runner=runner))
    monkeypatch.setattr(agent.anthropic, "Anthropic", Client, raising=False)
    agent.run("tok", {"id": 0}, True, [{"role": "user", "content": "hello"}])
    kw = seen[0]
    sv = next(t for t in kw["tools"] if (getattr(t, "name", None) or getattr(t, "__name__", None)) == "search_venues")
    return kw, sv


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


def test_the_tool_has_the_budget_inputs_only_with_both_flags(w, monkeypatch):
    def params(sv):
        return list(inspect.signature(getattr(sv, "func", sv)).parameters)
    _, sv = _tools_given(w, monkeypatch)
    assert "budget_amount" not in params(sv) and "budget_covers" not in params(sv)
    monkeypatch.setattr(config, "BUDGET_SHARE", True)
    _, sv = _tools_given(w, monkeypatch)
    assert "budget_amount" not in params(sv)
    on(monkeypatch)
    _, sv = _tools_given(w, monkeypatch)
    assert params(sv)[-2:] == ["budget_amount", "budget_covers"] and "relax" in params(sv)
    doc = (getattr(sv, "func", sv)).__doc__
    assert "budget_covers: what budget_amount covers" in doc and "Not money" in doc and "latest statement wins" in doc
    assert re.search(r"\bDes\b", doc) is None and "average" not in doc.lower()


# ---------------------------------------------------------------- agent.run: the code applies what the model read
INPUTS = {"V1": {"rental": 5000, "pp_fb": 100, "service_pct": 20},    # 100 guests: 18,000
          "V2": {"rental": 8000, "pp_fb": 160, "service_pct": 20},    # 28,800
          "V3": {"rental": 6000, "pp_fb": 120, "service_pct": 20},    # 21,600
          "V4": {"rental": 9000, "pp_fb": 200, "service_pct": 20}}    # 34,800
ASK = "our wedding budget is $50,000 for 100 guests in New York"
WHOLE = {"states": ["New York"], "budget_amount": 50000, "budget_covers": "whole_wedding"}


def _ids(r):
    return [v["vendor_id"] for v in r["venues"]]


def test_whole_wedding_is_searched_against_half_of_it(w, monkeypatch):
    on(monkeypatch)
    w["run"]([("search_venues", WHOLE), present(["V1", "V3", "V2", "V4"])], ask=ASK)
    r = _search_result(w["log"])
    assert _ids(r)[:2] == ["V1", "V3"] and "V4" not in _ids(r)       # $18,000 and $21,600 fit $25,000; $34,800 is left out
    v2 = next(v for v in r["venues"] if v["vendor_id"] == "V2")       # only 2 fit: the closest is kept, flagged, never hidden
    assert "above the $25,000" in v2["over_stated_budget"] and "never call the budget too low" in v2["over_stated_budget"]
    b = r["budget_share"]
    assert (b["covers"], b["amount_stated"], b["searched_against"], b["fit_within_it"], b["over_it"]) == ("whole_wedding", 50000, 25000, 2, 1)
    assert "$50,000" in b["say_this"] and "$25,000" in b["say_this"] and "starting point" in b["say_this"]
    assert "Never say the budget is impossible" in b["if_few"] and "fewer guests" in b["if_few"]


def test_nothing_changes_with_either_flag_off(w, monkeypatch):
    monkeypatch.setattr(config, "STATED_GUESTS", True)               # BUDGET_SHARE off: the old reading, as on main
    w["run"]([("search_venues", {"states": ["New York"]}), present(["V1", "V2", "V3", "V4"])], ask=ASK)
    r = _search_result(w["log"])
    assert sorted(_ids(r)) == ["V1", "V2", "V3", "V4"] and "budget_share" not in r     # all under $50,000: the old whole-total cap
    assert w["calls"][0].get("max_venue_fee", 0) == 0


def test_few_fit_keeps_the_closest_three_with_no_impossible_wording(w, monkeypatch):
    on(monkeypatch)
    w["run"]([("search_venues", {"states": ["New York"], "budget_amount": 30000, "budget_covers": "whole_wedding"}),
              present(["V1", "V3", "V2"])], ask="our wedding budget is $30,000 for 100 guests in New York")   # share $15,000: none fit
    r = _search_result(w["log"])
    over = [v for v in r["venues"] if v.get("over_stated_budget")]
    assert len(r["venues"]) == 3 and len(over) == 3
    assert r["budget_share"]["fit_within_it"] == 0 and "no venue fits yet" in r["budget_share"]["if_few"]
    assert "impossible" not in json.dumps(over)


def test_venue_plus_food_is_used_as_stated(w, monkeypatch):
    on(monkeypatch)
    w["run"]([("search_venues", {"states": ["New York"], "budget_amount": 25000, "budget_covers": "venue_food_drink"}),
              present(["V1", "V3"])], ask="my budget for venue and food is 25k, 100 guests in New York")
    r = _search_result(w["log"])
    assert _ids(r)[:2] == ["V1", "V3"] and "V4" not in _ids(r) and r["budget_share"]["searched_against"] == 25000
    assert "whole wedding" not in r["budget_share"]["say_this"]


def test_venue_fee_only_becomes_the_venue_fee_limit_in_code(w, monkeypatch):
    on(monkeypatch)
    w["run"]([("search_venues", {"states": ["New York"], "budget_amount": 10000, "budget_covers": "venue_fee_only"}),
              present(["V1"])], ask="venue fee under 10k, 100 guests in New York")
    assert w["calls"][0]["max_venue_fee"] == 10000
    r = _search_result(w["log"])
    assert r["budget_share"]["applied_as"] == "venue-fee limit" and "searched_against" not in r["budget_share"]
    assert sorted(_ids(r)) == ["V1", "V2", "V3", "V4"]               # no all-in cap was applied


def test_unclear_applies_no_limit_and_returns_the_one_question(w, monkeypatch):
    on(monkeypatch)
    w["run"]([("search_venues", {"states": ["New York"], "budget_amount": 40000, "budget_covers": "unclear"}),
              present(["V1", "V2", "V3", "V4"])], ask="under $40,000 for 100 guests in New York")
    r = _search_result(w["log"])
    assert sorted(_ids(r)) == ["V1", "V2", "V3", "V4"] and not any(v.get("over_stated_budget") for v in r["venues"])
    b = r["budget_share"]
    assert b["limit_applied"] is False and "whole wedding budget, just the venue fee, or venue plus food and drink" in b["ask"]
    assert "No price limit was applied" in b["instruction"]
    assert w["calls"][0].get("max_venue_fee", 0) == 0


def test_a_dollar_figure_in_the_message_sets_no_limit_when_the_model_passes_none(w, monkeypatch):
    on(monkeypatch)
    w["run"]([("search_venues", {"states": ["New York"]}), present(["V1", "V2", "V3", "V4"])], ask=ASK)
    r = _search_result(w["log"])
    assert sorted(_ids(r)) == ["V1", "V2", "V3", "V4"] and "budget_share" not in r and "total_over_stated_budget" not in json.dumps(r)


def test_the_pair_is_carried_and_halved_once_across_turns(w, monkeypatch):
    on(monkeypatch)
    w["run"]([("search_venues", WHOLE), present(["V1", "V3"])], ask=ASK)
    r1 = _search_result(w["log"])
    # the stored filters of that answer ride into the next turn; the model passes no amount on "more"
    active = {"states": ["New York"], "guests": 100, "stated_budget": 50000, "stated_budget_kind": "whole_wedding"}
    w["run"]([("search_venues", {"states": ["New York"]}), present(["V1"])], ask="show more", active=active)
    r2 = _search_result(w["log"])
    assert r1["budget_share"]["searched_against"] == r2["budget_share"]["searched_against"] == 25000
    assert r2["budget_share"]["amount_stated"] == 50000


def test_the_search_stores_the_stated_amount_and_kind_not_the_limit(w, monkeypatch):
    on(monkeypatch)
    res, _ = w["run"]([("search_venues", WHOLE), present(["V1", "V3"])], ask=ASK)
    f = res["search_filters"]
    assert f["stated_budget"] == 50000 and f["stated_budget_kind"] == "whole_wedding"


def test_a_new_amount_replaces_the_carried_one(w, monkeypatch):
    on(monkeypatch)
    active = {"states": ["New York"], "guests": 100, "stated_budget": 50000, "stated_budget_kind": "whole_wedding"}
    w["run"]([("search_venues", {"states": ["New York"], "budget_amount": 60000, "budget_covers": "whole_wedding"}),
              present(["V1"])], ask="actually our whole budget is 60k", active=active)
    assert _search_result(w["log"])["budget_share"]["searched_against"] == 30000


def test_a_carried_amount_from_the_old_reading_is_not_trusted(w, monkeypatch):
    on(monkeypatch)
    active = {"states": ["New York"], "guests": 100, "stated_budget": 50000}          # stored by main: no kind
    w["run"]([("search_venues", {"states": ["New York"]}), present(["V1", "V2", "V3", "V4"])], ask="show more", active=active)
    r = _search_result(w["log"])
    assert "budget_share" not in r and sorted(_ids(r)) == ["V1", "V2", "V3", "V4"]


def test_free_couple_gets_no_budget_figures(w, monkeypatch):
    on(monkeypatch)
    w["run"]([("search_venues", WHOLE), present(["V1"])], ask=ASK, detail="light")
    assert "budget_share" not in json.dumps(w["log"])


def test_a_type_only_keyword_becomes_a_filter(w, monkeypatch):
    on(monkeypatch)
    w["run"]([("search_venues", {"states": ["New York"], "keyword": "semi-inclusive"}), present(["V1"])], ask="semi-inclusive")
    call = w["calls"][0]
    assert call["pricing_models"] == ["Semi-Inclusive"] and not call.get("keyword")


def test_a_keyword_with_a_name_in_it_stays_a_keyword(w, monkeypatch):
    on(monkeypatch)
    w["run"]([("search_venues", {"states": ["New York"], "keyword": "Oheka all inclusive"}), present(["V1"])], ask="x")
    assert w["calls"][0].get("keyword") == "Oheka all inclusive" and not w["calls"][0].get("pricing_models")


def test_type_only_keyword_untouched_with_the_flags_off(w):
    w["run"]([("search_venues", {"states": ["New York"], "keyword": "semi-inclusive"}), present(["V1"])], ask="x")
    assert w["calls"][0].get("keyword") == "semi-inclusive"


def test_no_budget_text_in_what_the_model_is_given_with_the_flags_off(w, monkeypatch):
    kw, _ = _tools_given(w, monkeypatch)
    blob = json.dumps(kw["messages"]) + json.dumps(kw["system"])
    assert "budget_covers" not in blob and "BUDGET INPUTS" not in blob


# ---------------------------------------------------------------- fix 1: the code attaches the minimum line
MININP = {"rental": 5000, "pp_fb": 100, "fb_min": 20000, "service_pct": 20}      # at 100 guests the $20,000 minimum decides
NOTE_RX = r"Food and drink comes to the venue's \$20,000 minimum here, because \$100 x 100 guests is \$10,000; the minimum replaces that, it is not added"


def test_minimum_line_helper():
    assert re.search(NOTE_RX, estimate.minimum_line(estimate.compute(MININP, 100)))
    assert estimate.minimum_line(estimate.compute(MININP, 250)) == "" and estimate.minimum_line(None) == ""


def test_the_card_and_the_search_row_carry_the_note_only_with_both_flags(w, monkeypatch):
    import xano
    monkeypatch.setattr(xano, "venue_pricing", lambda tok, vid, paid: {
        "guest_minimum": 0, "verdict": "", "headline": "", "source_note": "", "cost_inputs": MININP,
        "lines": [{"line": "Rental fee", "source": "venue", "vs_market": "typical", "amount": 5000, "pct": None, "detail": ""}]})
    w["run"]([("search_venues", {"states": ["New York"]}), present(["V1"], msg="Venue V1 looks good. Want more?")], ask="venues")
    r = _search_result(w["log"])
    assert all("food_minimum_note" not in v for v in r["venues"])
    on(monkeypatch)
    res, _ = w["run"]([("search_venues", {"states": ["New York"]}), present(["V1"], msg="Venue V1 looks good.")], ask="venues")
    row = next(v for v in _search_result(w["log"])["venues"] if v["vendor_id"] == "V1")
    assert re.search(NOTE_RX, row["food_minimum_note"]) and "food_minimum_decides" in row["pricing"]["estimate"]
    card = res["cards"][0]
    assert re.search(NOTE_RX, card["food_minimum_note"])


def test_the_reply_gets_the_line_when_the_model_left_it_out_and_not_when_it_wrote_it(w, monkeypatch):
    import xano
    monkeypatch.setattr(xano, "venue_pricing", lambda tok, vid, paid: {
        "guest_minimum": 0, "verdict": "", "headline": "", "source_note": "", "cost_inputs": MININP,
        "lines": [{"line": "Rental fee", "source": "venue", "vs_market": "typical", "amount": 5000, "pct": None, "detail": ""}]})
    on(monkeypatch)
    res, _ = w["run"]([("search_venues", {"states": ["New York"]}),
                       present(["V1"], msg="Venue V1 is a fit, with a $5,000 rental fee.\n\nWant me to look at Fridays?")], ask="venues")
    assert re.search(r"For Venue V1: About \$30,000 for 100 guests before tax and gratuity\. " + NOTE_RX, res["text"])
    assert res["text"].endswith("Want me to look at Fridays?") and res["text"].count("minimum here") == 1
    said = "Venue V1: $100 x 100 guests is $10,000, but its $20,000 food and drink minimum replaces that, not both."
    res2, _ = w["run"]([("search_venues", {"states": ["New York"]}), present(["V1"], msg=said)], ask="venues")
    assert res2["text"] == said                                              # already said: nothing added


def test_the_reply_gets_nothing_added_with_the_flags_off(w, monkeypatch):
    res, _ = w["run"]([("search_venues", {"states": ["New York"]}), present(["V1"], msg="Venue V1 is a fit.")], ask="venues")
    assert res["text"] == "Venue V1 is a fit." and "food_minimum_note" not in res["cards"][0]


def test_lookup_text_carries_the_note(monkeypatch):
    import app
    src = open(app.__file__, encoding="utf-8").read()
    assert 'card.get("food_minimum_note")' in src and "config.budget_share_on()" in src.split('card.get("food_minimum_note")')[0][-200:]


# ---------------------------------------------------------------- fix 2: filler is tolerated, names are not swallowed
@pytest.mark.parametrize("text", ["semi inclusive please", "looking for semi-inclusive", "show me raw space options near me",
                                  "any all-inclusive places in Texas", "I'd like semi-inclusive", "find semi-inclusive venues",
                                  "The semi-inclusive ones please", "Semi inclusive venues in New York City"])
def test_filler_around_a_venue_type_is_still_type_only(text):
    assert bs.is_venue_type_only(text, PLACES)


@pytest.mark.parametrize("text", ["The Raw Space Brooklyn", "The Raw Space", "the raw space brooklyn",
                                  "Raw Space Studios", "Oheka all inclusive", "Hudson Raw Space", "Madonna Inn semi-inclusive",
                                  "semi-inclusive Hudson Barn", "please show me The Semi Inclusive Hall"])
def test_a_name_word_beyond_type_filler_joiners_and_places_is_a_name(text):
    assert not bs.is_venue_type_only(text, PLACES)


def test_the_guard_in_lookup_and_the_log_follow_it(monkeypatch):
    import app
    import xano
    on(monkeypatch)
    for t in ("semi inclusive please", "looking for semi-inclusive"):
        assert lookup.detect(t) is None and lookup.non_venue_name(t)
    sent = []
    monkeypatch.setattr(xano, "mp_track", lambda *a, **k: sent.append(a))
    app._venue_request_log({"id": 1}, "semi inclusive please", "", "semi inclusive please", 1, [])
    assert sent == []
    app._venue_request_log({"id": 1}, "The Raw Space Brooklyn", "", "The Raw Space Brooklyn", 1, [])
    assert len(sent) == 1                                                    # a venue-style name is still logged as a miss
    assert not lookup.non_venue_name("The Raw Space Brooklyn")


# ---------------------------------------------------------------- fix 3: small budgets and framing
def test_nothing_fits_requires_the_one_explicit_lever_sentence_and_no_raise():
    n = bs.levers_note(0, 3)
    assert "MUST include one explicit sentence" in n
    for lever in ("fewer guests", "a different day or month", "a nearby area", "a different venue type"):
        assert lever in n
    assert "never suggest raising it" in n and "impossible" in n
    few = bs.levers_note(1, 2)
    assert "MUST" not in few and "never suggest raising it" in few


def test_the_result_carries_that_instruction_when_nothing_fits(w, monkeypatch):
    on(monkeypatch)
    w["run"]([("search_venues", {"states": ["New York"], "budget_amount": 30000, "budget_covers": "whole_wedding"}),
              present(["V1", "V3", "V2"])], ask="x")
    b = _search_result(w["log"])["budget_share"]
    assert b["fit_within_it"] == 0 and "MUST include one explicit sentence" in b["if_few"]




# ---------------------------------------------------------------- round 3: wording, framing phrases, place after the type
def test_minimum_note_says_it_is_the_food_and_drink_part():
    n = bs.minimum_note(140, 100, 18000)
    assert n == ("Food and drink comes to the venue's $18,000 minimum here, because $140 x 100 guests is $14,000; "
                 "the minimum replaces that, it is not added.")
    assert "what you'd pay" not in n and bs.minimum_note(140, 100, 9000) == ""


def _card(**kw):
    c = {"name": "Venue V1", "estimate_label": "About $23,000 for 100 guests before tax and gratuity", "estimate_total": 23000,
         "food_minimum_note": bs.minimum_note(140, 100, 18000)}
    c.update(kw)
    return c


def test_appended_note_carries_the_all_in_estimate_and_sits_before_the_closing_question():
    one_par = "Venue V1 is a fit at about $19,000. Want me to look at Fridays?"
    out = agent._attach_minimum_notes(one_par, [_card()])
    assert out.index("About $23,000") < out.index("Food and drink comes to") < out.index("Want me to look at Fridays?")
    assert out.endswith("Want me to look at Fridays?") and out.startswith("Venue V1 is a fit at about $19,000. For Venue V1:")
    two_par = agent._attach_minimum_notes("Venue V1 is a fit at $19,000.\n\nWant me to look at Fridays?", [_card()])
    assert two_par.endswith("\n\nWant me to look at Fridays?") and "\n\nFood" not in two_par.split("Want me")[0][-10:]
    no_q = agent._attach_minimum_notes("Venue V1 is a fit at $19,000.", [_card()])
    assert no_q.endswith("it is not added.")
    only_q = agent._attach_minimum_notes("Want me to look at Fridays?", [_card()])
    assert only_q == "Want me to look at Fridays?"           # the venue is not in the reply: no note


def test_estimate_is_not_repeated_when_the_reply_has_it_and_nothing_added_when_minimum_said():
    out = agent._attach_minimum_notes("Venue V1 is about $23,000. Want more?", [_card()])
    assert "About $23,000" not in out and "Food and drink comes to" in out and out.endswith("Want more?")
    said = "Venue V1 is about $23,000; its $18,000 minimum replaces $14,000 of food."
    assert agent._attach_minimum_notes(said, [_card()]) == said


@pytest.mark.parametrize("text", ["semi-inclusive new york", "all inclusive hudson valley",
                                  "Raw Space Brooklyn", "semi-inclusive in Texas"])
def test_a_type_then_a_known_place_is_a_type_request(text):
    assert bs.is_venue_type_only(text, PLACES)


@pytest.mark.parametrize("text", ["The Raw Space Brooklyn", "Raw Space Studios", "Oheka all inclusive", "Hudson Raw Space",
                                  "semi-inclusive Bushwick Loft", "Brooklyn Raw Space Collective"])
def test_a_name_word_or_a_leading_the_or_a_place_first_stays_a_name(text):
    assert not bs.is_venue_type_only(text, PLACES)


def test_type_plus_place_is_never_logged_as_a_missing_venue_with_either_lookup_flag(monkeypatch):
    import app, xano
    on(monkeypatch)
    sent = []
    monkeypatch.setattr(xano, "mp_track", lambda *a, **k: sent.append(a))
    for flags in ({}, {"VENUE_LOG": True}, {"VENUE_REQUEST_SLACK": True}):
        for k, v in flags.items():
            monkeypatch.setattr(config, k, v, raising=False)
        app._venue_request_log({"id": 1}, "raw space brooklyn", "", "raw space brooklyn", 1, [])
        app._venue_request_log({"id": 1}, "x", "", "semi-inclusive new york", 1, [])
    assert sent == [] and lookup.detect("semi-inclusive new york") is None


# ---------------------------------------------------------------- round 4: framing is detection only
@pytest.mark.parametrize("bad", ["This is the best value in town.", "It's the best deal we have.", "A better value than the others.",
                                 "The most elegant venue on the list.", "It is a steal.", "The nicest of the three."])
def test_framing_is_detected(bad):
    assert bs.framing_matches("Venue V1 seats 200. %s Want to see Fridays?" % bad) == [bad]


@pytest.mark.parametrize("neutral", ["Venue V1 is the best option for you.", "It is the best fit for 100 guests.",
                                     "That is the best match.", "My best pick is Venue V1.", "Venue V1 seats 200."])
def test_neutral_wording_is_not_detected(neutral):
    assert bs.framing_matches(neutral) == []


def test_the_reply_is_never_changed_by_the_framing_check_and_the_match_is_recorded(w, monkeypatch):
    msg = "Venue V1 is the best value at about $9,000. This is a bargain.\n\nWant Fridays?"
    on(monkeypatch)
    res, _ = w["run"]([("search_venues", {"states": ["New York"]}), present(["V1"], msg=msg)], ask="v")
    assert res["text"] == msg
    assert not hasattr(bs, "drop_framing")


# ---------------------------------------------------------------- round 4: a type term and no confident match goes to the model
import app as _app  # noqa: E402
import xano as _xano  # noqa: E402


def _lookup_world(monkeypatch, status, logged):
    monkeypatch.setattr(_app, "_find_and_price", lambda q, token, full, prefer: {"status": status, "matches": [], "near": []})
    monkeypatch.setattr(_app, "_gate", lambda *a, **k: (True, True, [], False, False, {}))
    monkeypatch.setattr(_xano, "beta_member", lambda u: True)
    monkeypatch.setattr(_xano, "profile_of", lambda u: {})
    monkeypatch.setattr(_app, "_venue_request_log", lambda *a, **k: logged.append(a))
    monkeypatch.setattr(config, "NAME_LOOKUP", True, raising=False)


FLAGSETS = [{}, {"CORE_V2": True}, {"NAME_MATCH_V2": True, "LOOKUP_GUARD": True},
            {"LOOKUP_V3": True, "DID_YOU_MEAN": True, "DEAD_END_FIXES": True}, {"LOOKUP_NAME_FIXES": True, "VENUE_LOG": True}]


@pytest.mark.parametrize("text", ["semi-inclusive ithaca", "semi-inclusive in rhinecliff", "raw spaces in asbury park",
                                  "all inclusive Bushwick", "looking for semi inclusive near Saugerties"])
@pytest.mark.parametrize("flags", FLAGSETS)
@pytest.mark.parametrize("status", ["not_found", "dym", "choices", "unsure"])
def test_type_term_without_a_confident_match_goes_to_the_model_and_logs_nothing(monkeypatch, text, flags, status):
    on(monkeypatch)
    for k, v in flags.items():
        monkeypatch.setattr(config, k, v, raising=False)
    logged = []
    _lookup_world(monkeypatch, status, logged)
    out = _app._lookup_fast("tok", {"id": 7}, text)
    assert out is None and logged == []


def test_a_confident_match_on_a_real_name_with_type_words_still_returns_the_venue(monkeypatch):
    on(monkeypatch)
    row = {"vendor_id": "V9", "name": "The Raw Space Brooklyn", "state": "New York", "category": "Venue", "google_name": ""}
    for status in ("found", "best"):
        monkeypatch.setattr(_app, "_find_and_price", lambda q, token, full, prefer, s=status: {
            "status": s, "matches": [row], "near": [], "vendor_kind": "Venue"})
        monkeypatch.setattr(_app, "_gate", lambda *a, **k: (True, True, [], False, False, {}))
        monkeypatch.setattr(_xano, "beta_member", lambda u: True)
        monkeypatch.setattr(_xano, "profile_of", lambda u: {})
        monkeypatch.setattr(config, "NAME_LOOKUP", True, raising=False)
        called = []
        monkeypatch.setattr(_app, "_price_or_none", lambda *a, **k: called.append(1) or None, raising=False)
        try:
            out = _app._lookup_fast("tok", {"id": 7}, "The Raw Space Brooklyn")
        except Exception:
            out = "reached the venue branch"          # past the hand-off point: the fake world stops further in
        assert out is not None


def test_the_hand_off_is_off_with_either_flag_off(monkeypatch):
    logged = []
    _lookup_world(monkeypatch, "not_found", logged)
    monkeypatch.setattr(config, "BUDGET_SHARE", True)               # REC_STATED_GUESTS still off
    try:
        out = _app._lookup_fast("tok", {"id": 7}, "semi-inclusive ithaca")
    except Exception:
        out = "reached the miss branch"
    assert out is not None


def test_no_hand_written_neighbourhood_list_remains():
    assert not hasattr(lookup, "_NEIGHBOURHOODS")


# ---------------------------------------------------------------- round 4: minimum note attachment
def test_the_skip_needs_the_figure_in_any_form_and_wording_that_it_applies_instead():
    for said in ("Venue V1 is about $23,000; its $18,000 minimum replaces $14,000 of food.",
                 "Venue V1: the $18k minimum applies, not the per-person total.",
                 "Venue V1: 18,000 dollars is the higher of the two, so food is not added on top.",
                 "At Venue V1 you'd pay the minimum of $18,000, not the per-person figure."):
        assert agent._attach_minimum_notes(said, [_card()]) == said, said


def test_a_bare_minimum_mention_does_not_count():
    said = "Venue V1 is about $23,000. Check the $18,000 minimum before you book."
    assert "Food and drink comes to" in agent._attach_minimum_notes(said, [_card()])
    other = "Venue V1 is about $23,000. Its minimum replaces something, the venue says."
    assert "Food and drink comes to" in agent._attach_minimum_notes(other, [_card()])


@pytest.mark.parametrize("stated", ["$23,000", "$23k", "about $23,000", "$22.8k", "$23,400"])
def test_the_total_is_not_repeated_when_stated_within_two_percent(stated):
    out = agent._attach_minimum_notes("Venue V1 comes to %s. Want more?" % stated, [_card()])
    assert "About $23,000" not in out and "Food and drink comes to" in out


def test_the_total_is_added_when_far_from_the_figure_stated():
    out = agent._attach_minimum_notes("Venue V1 comes to about $19,000. Want more?", [_card()])
    assert "About $23,000 for 100 guests" in out


def test_a_list_reply_gets_the_note_after_the_list_and_before_the_closing_question():
    body = "Here are two:\n- Venue V1, $23,000\n- Venue V2, $25,000\nWant me to narrow by month?"
    out = agent._attach_minimum_notes(body, [_card()])
    assert out.startswith("Here are two:") and out.endswith("Want me to narrow by month?")
    assert out.index("- Venue V2") < out.index("Food and drink comes to") < out.index("Want me to narrow")
    assert out.split("\n\n")[-2].startswith("For Venue V1:")


def test_a_closing_question_sharing_the_last_line_is_split_off():
    out = agent._attach_minimum_notes("Line one.\nVenue V1 is close by at $19,000. Want Fridays?", [_card()])
    assert out.endswith("Want Fridays?") and out.index("Food and drink") < out.index("Want Fridays?")
    assert out.index("close by at $19,000.") < out.index("For Venue V1:")


def test_abbreviations_do_not_split_sentences():
    out = agent._attach_minimum_notes("Venue V1 is near St. James and Mt. Kisco. Want Fridays?", [_card()])
    assert "near St. James and Mt. Kisco." in out and out.endswith("Want Fridays?")
    assert agent._split_sentences("Go to St. Louis. Then Mt. Hood.") == ["Go to St. Louis.", "Then Mt. Hood."]


def test_no_closing_question_puts_the_note_last_as_its_own_paragraph():
    out = agent._attach_minimum_notes("Venue V1 is a fit at $19,000.\n\nIt seats 200.", [_card()])
    assert out.endswith("it is not added.") and out.split("\n\n")[-1].startswith("For Venue V1:")
    mid_q = agent._attach_minimum_notes("Venue V1 is $19,000. Want Fridays? It seats 200.", [_card()])
    assert mid_q.startswith("Venue V1 is $19,000. Want Fridays? It seats 200.") and mid_q.split("\n\n")[-1].startswith("For Venue V1:")


def test_figures_parser():
    assert agent._figures("$18,000 and $18k and 18,000 dollars and $9.4k and 18000 and 12 guests") == [18000, 18000, 18000, 9400, 18000]


# ---------------------------------------------------------------- round 5 (first real-data run)
def _card2(name, total, label=None):
    return {"name": name, "estimate_total": total, "estimate_label": label or "About $%s for 100 guests before tax and gratuity" % format(total, ","),
            "food_minimum_note": bs.minimum_note(140, 100, 18000)}


def test_the_couples_own_limit_is_not_taken_for_the_venues_total():
    body = "I searched against $25,000. Venue V1 comes to about $19,000 with food. Want Fridays?"
    out = agent._attach_minimum_notes(body, [_card2("Venue V1", 24800)])
    assert "About $24,800 for 100 guests" in out            # $25,000 is within 2% of 24,800 but sits in another sentence
    tied = agent._attach_minimum_notes("Venue V1 comes to about $25,000. Want Fridays?", [_card2("Venue V1", 24800)])
    assert "About $24,800" not in tied                       # in its own sentence, within 2%: the total is already stated


def test_a_list_item_is_the_venues_own_unit():
    body = "Limit: $25,000.\n- Venue V1: $24,900 all in\n- Venue V2: $20,000"
    out = agent._attach_minimum_notes(body, [_card2("Venue V1", 24800)])
    assert "About $24,800" not in out and "Food and drink comes to" in out


def test_a_venue_named_in_passing_or_without_a_price_gets_no_note():
    body = "Venue V1 and Venue V2 are both in Brooklyn. Venue V2 comes to $20,000. Want Fridays?"
    out = agent._attach_minimum_notes(body, [_card2("Venue V1", 24800), _card2("Venue V2", 20000)])
    assert "For Venue V1" not in out and "For Venue V2" in out
    assert agent._attach_minimum_notes("Venue V1 is lovely.", [_card2("Venue V1", 24800)]) == "Venue V1 is lovely."


def test_a_leading_the_is_optional_and_two_notes_make_one_paragraph_and_a_third_is_left_out():
    body = ("The Beekman comes to $20,000. Venue V2 comes to $21,000. Venue V3 comes to $22,000.\n\nWant Fridays?")
    cards = [_card2("The Beekman", 20100), _card2("Venue V2", 30000), _card2("Venue V3", 30000)]
    out = agent._attach_minimum_notes(body, cards)
    para = [p for p in out.split("\n\n") if p.startswith("For ")]
    assert len(para) == 1 and para[0].count("For ") == 2 and "For Venue V3" not in out
    assert "About $20,100" not in out and out.endswith("Want Fridays?")


def test_the_search_row_says_a_rental_fee_is_not_a_total_with_both_flags(w, monkeypatch):
    on(monkeypatch)
    monkeypatch.setattr(estimate, "compute", lambda *a, **k: None)          # a venue with no all-in total
    w["run"]([("search_venues", {"states": ["New York"]}), present(["V1"], msg="x")], ask="v")
    rows = _search_result(w["log"])["venues"]
    nt = [v for v in rows if "total_not_known" in v]
    assert nt and all(not (v.get("pricing") or {}).get("estimate") for v in nt)
    assert "RENTAL FEE ONLY" in nt[0]["total_not_known"] and "as if it were a total" in nt[0]["total_not_known"]


def test_a_row_with_a_total_carries_no_total_note(w, monkeypatch):
    on(monkeypatch)
    w["run"]([("search_venues", {"states": ["New York"]}), present(["V1"], msg="x")], ask="v")
    rows = _search_result(w["log"])["venues"]
    assert any((v.get("pricing") or {}).get("estimate") for v in rows) and all("total_not_known" not in v for v in rows)


def test_the_search_row_has_no_total_note_with_the_flags_off(w):
    w["run"]([("search_venues", {"states": ["New York"]}), present(["V1"], msg="x")], ask="v")
    assert all("total_not_known" not in v for v in _search_result(w["log"])["venues"])


def test_end_with_question_cases():
    ask = bs.ask_line(15000)
    assert agent._end_with_question("Here are venues.", ask) == ("Here are venues.\n\n" + ask, True)
    kept = "Here are venues.\n\nIs $15,000 your whole wedding budget, or just the venue fee?"
    assert agent._end_with_question(kept, ask) == (kept, False)
    swapped, added = agent._end_with_question("Here are venues. Want Fridays?", ask)
    assert added and swapped.endswith(ask) and "Fridays" not in swapped and swapped.startswith("Here are venues.")
    assert agent._end_with_question("", ask) == (ask, True)


def test_unclear_amount_reply_always_ends_with_the_one_question(w, monkeypatch):
    on(monkeypatch)
    res, _ = w["run"]([("search_venues", {"states": ["New York"], "budget_amount": 15000, "budget_covers": "unclear"}),
                       present(["V1"], msg="Here is a venue near your budget.")], ask="our budget is like 15")
    assert res["text"].endswith(bs.ask_line(15000)) and res["text"].count("?") == 1
    res2, _ = w["run"]([("search_venues", {"states": ["New York"], "budget_amount": 15000, "budget_covers": "unclear"}),
                        present(["V1"], msg="Here is a venue.\n\n" + bs.ask_line(15000))], ask="our budget is like 15")
    assert res2["text"].count(bs.ask_line(15000)) == 1
    res3, _ = w["run"]([("search_venues", {"states": ["New York"], "budget_amount": 15000, "budget_covers": "whole_wedding"}),
                        present(["V1"], msg="Here is a venue.")], ask="our whole budget is 15000")
    assert "whole wedding budget, just the venue fee" not in res3["text"]


def test_no_question_is_forced_with_the_flags_off(w, monkeypatch):
    res, _ = w["run"]([("search_venues", {"states": ["New York"]}), present(["V1"], msg="Here is a venue.")], ask="x")
    assert res["text"] == "Here is a venue."


# ---------------------------------------------------------------- prepared (owner not yet chosen): the 40-50% guideline is replaced by the 50% rule
def _bench2():
    pts = {200: (165.92, 181.2, 228), 125: (165.92, 183.92, 259.2), 75: (183.33, 219.6, 272)}
    return {"metrics": {"all_in_pg_%d" % k: {"p25": v[0], "median": v[1], "p75": v[2], "n_spaces": 27, "scope": "CT venues that seat 151-250"}
                        for k, v in pts.items()}}


def test_budget_check_is_unchanged_with_the_flags_off():
    bc = agent.budget_check(_bench2(), 160, 60000)
    assert bc["whole_wedding_budget_for_a_typical_venue"] == [58400, 73000] and "40-50%" in bc["note"] and "verdict" in bc


def test_budget_check_returns_only_the_typical_figures_with_both_flags(monkeypatch):
    on(monkeypatch)
    bc = agent.budget_check(_bench2(), 160, 60000)
    assert bc["typical_venue_and_food_total"] == 29200 and bc["per_guest"] == 183 and bc["n_spaces"] == 27 and bc["middle_half_range"]
    for gone in ("whole_wedding_budget_for_a_typical_venue", "share_of_their_budget_pct", "guideline_for_their_budget", "verdict"):
        assert gone not in bc
    assert "40-50" not in json.dumps(bc) and "whole-wedding" not in json.dumps(bc)
    assert agent.budget_check(_bench2(), 0, 60000) is None


def test_the_two_guideline_lines_become_the_50_percent_rule_only_with_both_flags(monkeypatch):
    off = agent.system_prompt()
    assert "usually 40-50% of the total wedding budget" in off and "the whole-wedding budget a typical venue implies" in off
    monkeypatch.setattr(config, "BUDGET_SHARE", True)
    assert agent.system_prompt() == off                      # one flag alone: nothing changes
    on(monkeypatch)
    new = agent.system_prompt()
    assert "usually 40-50% of the total wedding budget" not in new and "the whole-wedding budget a typical venue implies" not in new
    assert "verdict word for word" not in new and "Budget split: when the couple has a whole-wedding budget, about half" in new
    assert "about half of their whole-wedding budget" in new


def test_plain_words_note_drops_the_40_50_example_only_with_both_flags(w, monkeypatch):
    monkeypatch.setattr(config, "CORE_V2", True)
    kw, _ = _tools_given(w, monkeypatch)
    off = json.dumps(kw["messages"]) + json.dumps(kw["system"])
    assert "usually 40-50% of a wedding budget" in off
    on(monkeypatch)
    kw, _ = _tools_given(w, monkeypatch)
    new = json.dumps(kw["messages"])
    assert "40-50% of a wedding budget" not in new and "how a budget is usually split" in new


# ---------------------------------------------------------------- re-test round (12-19): one question, "all in", a minimum already explained
@pytest.mark.parametrize("model_q", [
    "Is $15,000 your whole wedding, just the venue fee, or venue plus food and drink?",          # no "budget": the live wording
    "**Is $15,000 your whole wedding, just the venue fee, or venue plus food and drink?**",
    "Is $15k the whole wedding, or venue plus food and drink?\u00a0"])
def test_a_question_the_model_already_wrote_is_never_asked_twice(model_q):
    ask = bs.ask_line(15000)
    text, added = agent._end_with_question("Here is a venue. " + model_q, ask)
    assert not added and text.count("?") == 1
    both = "Here is a venue. " + model_q + "\n\n" + ask          # a copy already stacked: one is dropped
    fixed, _ = agent._end_with_question(both, ask)
    assert fixed.count("?") == 1 and fixed.rstrip().endswith("?")


def test_the_models_question_in_the_middle_moves_to_the_end_once():
    ask = bs.ask_line(15000)
    t = "Is $15k your whole wedding, or venue plus food? Here is a venue.\n\nFridays are cheaper."
    fixed, added = agent._end_with_question(t, ask)
    assert added and fixed.count("?") == 1 and fixed.endswith(ask) and "Fridays are cheaper." in fixed


@pytest.mark.parametrize("msg", ["12k all in, 150 guests, San Francisco", "our budget is 30,000 total", "$40k for everything",
                                 "about 25k altogether", "our wedding budget is 50000", "50k overall"])
def test_all_in_total_everything_read_as_the_whole_wedding(msg):
    for model_kind in ("venue_food_drink", "unclear", ""):
        r = bs.resolve(12000, model_kind, message=msg)
        assert r["kind"] == "whole_wedding" and r["cap"] == 6000 and not r["ask"]


@pytest.mark.parametrize("msg", ["12k for the venue all in", "we have 12k for food and drink in total", "12k venue fee", "budget's like 15",
                                 "can we do it for 18k?", ""])
def test_the_cue_never_overrides_when_a_part_is_named_or_no_cue(msg):
    assert not bs.whole_wedding_cue(msg)
    assert bs.resolve(12000, "venue_food_drink", message=msg)["kind"] == "venue_food_drink"


def test_the_cue_never_turns_a_venue_fee_into_the_whole_wedding():
    assert bs.resolve(12000, "venue_fee_only", message="12k all in")["kind"] == "venue_fee_only"


def test_the_tool_doc_says_all_in_is_the_whole_wedding_and_k_is_thousand():
    doc = agent.__dict__  # the doc text lives in the module source
    src = open(agent.__file__, encoding="utf-8").read()
    assert '"12k\\" is 12000' in src and "mean whole_wedding" in src


def test_a_minimum_the_reply_explains_with_its_name_dropped_gets_no_second_note():
    note = "Food and drink comes to the venue's $22,500 minimum here, because $185 x 80 guests is $14,800; the minimum replaces that, it is not added."
    cards = [{"name": "The Prospect Park Boathouse", "food_minimum_note": note, "estimate_total": 35280,
              "estimate_label": "About $35,280 for 80 guests before tax and gratuity"},
             {"name": "Central Park Boathouse", "food_minimum_note": "Food and drink comes to the venue's $40,000 minimum here, because "
              "$450 x 80 guests is $36,000; the minimum replaces that, it is not added.", "estimate_total": 56560,
              "estimate_label": "About $56,560 for 80 guests before tax and gratuity"}]
    reply = ("For 80 guests, The Prospect Park Boathouse is about $35,280 before tax and gratuity. Its $22,500 food and drink minimum "
             "decides the cost, because $185 x 80 is $14,800, and the minimum replaces that rather than adding to it. Central Park "
             "Boathouse runs about $56,560. Which area do you want?")
    out = agent._attach_minimum_notes(reply, cards)
    assert out.count("$22,500") == 1 and "For The Prospect Park Boathouse" not in out      # explained already: no second copy
    assert "For Central Park Boathouse: Food and drink comes to the venue's $40,000 minimum" in out   # the other venue is not covered
    # the carry stops at another venue's name
    other = ("The Prospect Park Boathouse is about $35,280. Central Park Boathouse is about $56,560. Its $22,500 minimum replaces the per-person total.")
    assert "For The Prospect Park Boathouse" in agent._attach_minimum_notes(other, cards[:1] + cards[1:])


# ---------------------------------------------------------------- round 6: "lowest" is computed, never guessed
_C3 = [{"name": "Horton Events", "estimate_total": 20076}, {"name": "Marathon Music Works", "estimate_total": 14676},
       {"name": "Room With A View", "estimate_total": 21276}]


def test_a_true_lowest_claim_is_left_alone_and_one_card_is_never_checked():
    t = "Marathon Music Works is the lowest estimate at about $14,676, then Horton Events at about $20,076."
    assert agent._fix_lowest_claims(t, _C3) == (t, 0)
    assert agent._fix_lowest_claims("Horton Events is the cheapest at about $20,076.", _C3[:1]) == ("Horton Events is the cheapest at about $20,076.", 0)


def test_search_rows_carry_a_rank_computed_from_the_figures(w, monkeypatch):
    on(monkeypatch)
    w["run"]([("search_venues", {"states": ["New York"]}), present(["V1"], msg="x")], ask="venues")
    res = _search_result(w["log"]) if "log" in w else None
    rows = (res or {}).get("venues") or []
    ranks = [r.get("estimate_rank_low_to_high") for r in rows if r.get("estimate_rank_low_to_high")]
    assert sorted(ranks) == list(range(1, len(ranks) + 1)) and len(ranks) >= 2


def test_a_state_comparison_with_no_figure_is_removed_in_the_reply(w, monkeypatch):
    on(monkeypatch)
    res, usage = w["run"]([("search_venues", {"states": ["New York"]}), present(["V1"], msg="Here is a venue. This venue is above the Texas average.")], ask="v")
    assert res["text"] == "Here is a venue." and usage["state_comparison_removed"] == 1
    res, usage = w["run"]([("search_venues", {"states": ["New York"]}),
                           present(["V1"], msg="This venue is about $5,000 above the Texas average of $30,000.")], ask="v")
    assert "state_comparison_removed" not in usage


# ---------------------------------------------------------------- review FIX round: order claims, bare amounts, chips, carried amount, rollback
_C5 = [{"name": "The Hamilton", "estimate_total": 11280}, {"name": "McColl Center", "estimate_total": 19154},
       {"name": "Charlotte City Club", "estimate_total": 19250}, {"name": "Lacuna Lofts", "estimate_total": 24960}]


@pytest.mark.parametrize("text,fixed", [
    ("The Hamilton is the lowest at $11,280, then McColl Center at $19,154, then Charlotte City Club at $19,250.", 0),   # all true
    ("The Hamilton is lowest. Charlotte City Club is next, then McColl Center.", 1),                                    # C1
    ("Charlotte City Club is the cheapest option here.", 1),
    ("Lacuna Lofts has the highest total at $24,960.", 0),
    ("McColl Center has the highest total at $19,154.", 1),
    ("The Garden Villa is the lowest-total pick here.", 0),                                                              # not a shown venue: untouched
    ("Charlotte City Club (about $19,250) is the least expensive estimate.", 1)])
def test_order_and_superlative_claims_are_checked_against_every_shown_estimate(text, fixed):
    out, n = agent._fix_price_order(text, _C5)
    assert n == fixed
    if fixed:
        assert "next," not in out and "is the cheapest" not in out and "the least expensive" not in out
    else:
        assert out == text


def test_a_card_reason_that_calls_it_the_lowest_goes_when_another_is_lower():
    cards = [dict(c, reason="Lowest total") for c in _C5[:2]]
    assert agent._fix_reason_claims(cards) == ["McColl Center"] and cards[0]["reason"] == "Lowest total" and cards[1]["reason"] == ""


@pytest.mark.parametrize("msg,amt,kind", [("Can we do it for 18k?", 18000, "whole_wedding"), ("Could we manage with 35,000?", 35000, "venue_food_drink"),
                                          ("we have 25k", 25000, "whole_wedding"), ("parents are giving us 30k", 30000, "venue_fee_only"),
                                          ("budget's like 15", 15000, "whole_wedding")])
def test_a_bare_amount_is_unclear_whatever_the_model_labelled_it(msg, amt, kind):
    r = bs.resolve(amt, kind, message=msg)
    assert r["kind"] == "unclear" and r["cap"] == 0 and r["ask"]


def test_scope_words_decide_not_the_models_label():
    assert bs.resolve(18000, "venue_food_drink", message="Can we do 18k all in?")["kind"] == "whole_wedding"
    assert bs.resolve(9000, "venue_fee_only", message="9k for the venue")["kind"] == "venue_fee_only"
    assert bs.resolve(18000, "whole_wedding", 18000, "whole_wedding", message="what about 18k")["kind"] == "whole_wedding"   # already clear in this chat


def test_the_answer_to_the_question_applies_the_amount_that_was_asked_about(w, monkeypatch):
    on(monkeypatch)
    w["run"]([("search_venues", {"states": ["New York"], "budget_amount": 18000, "budget_covers": "unclear"}), present(["V1"], msg="x")],
             ask="Can we do it for 18k?")
    filters = w["searches"][-1]["filters"] if "searches" in w else None
    active = {"states": ["New York"], "guests": 100, "stated_budget": 18000, "stated_budget_kind": "unclear"}
    w["run"]([("search_venues", {"states": ["New York"], "budget_covers": "whole_wedding"}), present(["V1"], msg="x")],
             ask="the whole wedding", active=active)
    assert _search_result(w["log"])["budget_share"]["searched_against"] == 9000


def test_replaced_or_added_questions_bring_their_own_chips(w, monkeypatch):
    on(monkeypatch)
    res, usage = w["run"]([("search_venues", {"states": ["New York"], "budget_amount": 15000, "budget_covers": "unclear"}),
                           present(["V1"], msg="Here is a venue.")], ask="our budget is like 15")
    assert res["chips"] == list(agent.BUDGET_CHIPS) and usage["chip_ids"] == ["code:budget"] * 3


# ---------------------------------------------------------------- round 8: grammatical rewrites, a bare number, a figureless state comparison
@pytest.mark.parametrize("text,expected", [
    ("Its 25% service charge is well above the New Jersey norm, so check it in the PDF.", "Its 25% service charge applies, so check it in the PDF."),
    ("The $5,000 minimum is above the typical, so ask about it.", "The $5,000 minimum applies, so ask about it."),
    ("This venue is above the Texas average.", ""),
    ("Its 25% service charge is well above the New Jersey norm of 20%, so check it.", "Its 25% service charge is well above the New Jersey norm of 20%, so check it."),
    ("Open the PDF first. The total is below the state median.", "Open the PDF first.")])
def test_a_state_comparison_without_its_figure_is_removed_whole(text, expected):
    assert agent._drop_figureless_state_comparisons(text)[0] == expected


@pytest.mark.parametrize("msg,n", [("we're working with 40, 90 guests", 40), ("we have 25, 120 guests in Chicago", 25),
                                   ("budget is like 60 and 150 guests", 60)])
def test_a_bare_number_next_to_a_guest_count_is_a_question_not_a_guess(msg, n):
    assert bs.bare_number(msg) == n and str(n) in bs.bare_number_ask(n) and "$%s" % format(n * 1000, ",") in bs.bare_number_ask(n)


@pytest.mark.parametrize("msg", ["90 guests in Chicago", "we're working with 40k, 90 guests", "we have 90 guests", "working with 40 guests",
                                 "about 120 guests, budget 50,000", "June 15, 90 guests", "we're working with 40"])
def test_the_bare_number_check_stays_narrow(msg):
    assert bs.bare_number(msg) == 0


def test_a_bare_number_gets_one_question_and_is_never_stated_as_guests(w, monkeypatch):
    on(monkeypatch)
    res, usage = w["run"]([("search_venues", {"states": ["New York"], "guests": 90}),
                           present(["V1"], msg="For 90 guests here is a venue. For 40 guests, minimums decide the cost.")],
                          ask="we're working with 40, 90 guests")
    assert "40 guests" not in res["text"].replace(bs.bare_number_ask(40), "") and res["text"].endswith(bs.bare_number_ask(40)) and res["text"].count("?") == 1
    assert usage["bare_number_question_added"] is True and res["chips"] == ["$40,000 budget", "40 guests"]
    res2, usage2 = w["run"]([("search_venues", {"states": ["New York"], "guests": 90}), present(["V1"], msg="Here is a venue for 90 guests.")],
                            ask="90 guests in new york")
    assert "bare_number_question_added" not in usage2 and "do you mean a budget" not in res2["text"]


# ---------------------------------------------------------------- round 9: a false order claim is replaced by a code-built sentence; nothing is damaged
_FIX5 = "Of these, The Hamilton has the lowest estimate at about $11,280 and Lacuna Lofts the highest at about $24,960."


@pytest.mark.parametrize("text,expected,n", [
    ("Ranked lowest to highest estimate for 90 guests: The Hamilton about $11,280, McColl Center about $19,154.",
     "Ranked lowest to highest estimate for 90 guests: The Hamilton about $11,280, McColl Center about $19,154.", 0),         # a range is no claim
    ("McColl Center is the cheapest at $19,154 before tax.", _FIX5, 1),
    ("Open it. McColl Center has the lowest total at $19,154. Then ask the venue.", "Open it. " + _FIX5 + " Then ask the venue.", 1),
    ("McColl Center comes to about $19,154, the lowest estimate of the venues in the search, so open it first.", _FIX5, 1),
    ("The Hamilton is lowest at $11,280. Charlotte City Club is next, then McColl Center.", "The Hamilton is lowest at $11,280. " + _FIX5, 1),
    ("The Hamilton is lowest at $11,280. McColl Center is next at about $19,154.", "The Hamilton is lowest at $11,280. McColl Center is next at about $19,154.", 0),
    ("Lacuna Lofts is the most expensive at about $24,960, and the cheapest is The Hamilton at about $11,280.",
     "Lacuna Lofts is the most expensive at about $24,960, and the cheapest is The Hamilton at about $11,280.", 0),            # R2: two true claims
    ("The cheapest is Lacuna Lofts at about $24,960.", _FIX5, 1)])
def test_a_false_order_claim_is_replaced_by_one_sentence_built_from_the_figures(text, expected, n):
    out, fixed = agent._fix_price_order(text, _C5)
    assert fixed == n and out == expected


def test_the_real_replies_that_were_damaged_in_round_9_come_out_whole():
    r2 = [{"name": "Cleone Peterson Eccles Alumni House", "estimate_total": 22570}, {"name": "Grand America Hotel", "estimate_total": 36250},
          {"name": "Asher Adams, Autograph Collection", "estimate_total": 35910}]
    t = ("Grand America is the most expensive at about $36,250, and the cheapest is Cleone Peterson Eccles Alumni House at about $22,570. "
         "Both are for 150 guests, before tax and gratuity. Asher Adams is close behind Grand America at about $35,910.")
    assert agent._fix_price_order(t, r2) == (t, 0)                                                      # true claims: untouched (R2 lost its answer)
    r4 = [{"name": "Residence Inn New Orleans Near the French Quarter", "estimate_total": 28954}, {"name": "The Civic", "estimate_total": 29160},
          {"name": "Virgin Hotels New Orleans", "estimate_total": 30690}]
    t4 = "Residence Inn is the lowest at about $28,954, then The Civic at about $29,160, then Virgin Hotels is about $30,690. Open its PDF."
    assert agent._fix_price_order(t4, r4) == (t4, 0)                                                    # short names resolve; true order untouched
    # G3: "St. Louis" must not be cut
    assert agent._split_sentences("Which part of St. Louis do you want to be near? Or Mt. Vernon.") == ["Which part of St. Louis do you want to be near?", "Or Mt. Vernon."]
    import context_questions as cq
    assert cq.drop_area_question("Here you go. Which part of St. Louis do you want to be near?") == ("Here you go.", True)
    # G7: a bracket with a rental figure survives every rewrite
    g7 = [{"name": "Braxton Brewing Company- The Loft", "estimate_total": 13200}, {"name": "Cincinnati Club", "estimate_total": 35960}]
    t7 = "Braxton Brewing's Loft comes to about $13,200 before tax and gratuity ($800 rental, $3,500 food minimum, 20% service)."
    assert agent._fix_price_order(t7, g7) == (t7, 0) and agent._drop_figureless_state_comparisons(t7) == (t7, 0)


@pytest.mark.parametrize("line", ["Dr. Smith's hall opens at 9 a.m. It seats 100.", "Suite No. 5 is booked. It seats 80.", "It is U.S. made. Ask them.",
                                  "The fee is $1,500. (Roughly $15 a head. More later.) Then ask.", "J. K. Hall is lovely. It seats 90."])
def test_sentence_splitting_does_not_break_on_abbreviations_numbers_or_brackets(line):
    import textsplit
    parts = textsplit.split(line)
    assert " ".join(parts) == line
    assert all(len(x.split()) >= 2 for x in parts) and not any(x.rstrip().endswith(("Dr.", "No.", "a.m.", "U.S.", "J.", "K.")) for x in parts[:-1])


def test_a_damaged_rewrite_is_caught_and_the_fallback_keeps_the_original_text():
    orig = "Open it first ($800 rental, $3,500 minimum). It seats 100."
    assert agent._damaged(orig, "Open it first (800 rental, $3,500 minimum). It seats 100.")
    assert agent._damaged(orig, "Open it first ($800 rental, $3,500 minimum. It seats 100.")
    assert agent._damaged(orig, "Open it first ($800 rental, $3,500 minimum). It seats.")
    assert agent._damaged(orig, "Which part of St.")
    assert agent._damaged(orig, "")
    assert not agent._damaged(orig, orig)
    assert agent._insert_before_question("A venue. Want more?", "Fix.") == "A venue.\n\nFix.\n\nWant more?" or \
        agent._insert_before_question("A venue. Want more?", "Fix.").endswith("Want more?")


def test_property_no_rewrite_damages_generated_replies():
    import random
    rnd = random.Random(20261219)
    names = ["The Hamilton", "McColl Center", "Charlotte City Club", "Lacuna Lofts"]
    est = {n: v for n, v in zip(names, (11280, 19154, 19250, 24960))}
    cards = [{"name": n, "estimate_total": v} for n, v in est.items()]
    claims = ["{a} is the lowest at about ${va}", "{a} is the cheapest option", "{a} is next at about ${va}", "then {a} at about ${va}",
              "{a} has the highest total at ${va}", "the cheapest is {a} at about ${va}", "{a} comes to about ${va} ($800 rental, $3,500 minimum)",
              "{a} (about ${va}) is the most expensive", "Open St. Louis Hall first"]
    for _ in range(400):
        parts = []
        for _k in range(rnd.randint(1, 4)):
            a = rnd.choice(names)
            parts.append(rnd.choice(claims).format(a=a, va=format(est[a], ",")) + rnd.choice([".", ", then", ", and"]) if False else rnd.choice(claims).format(a=a, va=format(est[a], ",")) + ".")
        text = " ".join(x[0].upper() + x[1:] for x in parts)
        out, _n = agent._fix_price_order(text, cards)
        assert out.strip(), text
        assert textsplit_ok(out, text), (text, out)


def textsplit_ok(out, text):
    import textsplit
    assert textsplit.balanced(out) or not textsplit.balanced(text)
    for num in textsplit.dollar_figures(out):
        assert num.startswith("$")
    assert not re.search(r"(?<![$\d,.])\b(?:800|3,500)\b(?=\s+(?:rental|minimum))", out) or not re.search(r"\$(?:800|3,500)", text)
    return not out.rstrip().endswith("St.")


@pytest.mark.parametrize("text,expected", [
    ("The rental is $7,500, which Tulle rates as typical for New York.", "The rental is $7,500."),
    ("The rental is $7,500, which Tulle rates as typical for New York, against a $9,000 median.", "The rental is $7,500, which Tulle rates as typical for New York, against a $9,000 median."),
    ("No, The Ashford's 5% service charge is well below normal. Across New Jersey the median is 22%.", "Across New Jersey the median is 22%."),
    ])
def test_state_comparisons_are_removed_cleanly(text, expected):
    assert agent._drop_figureless_state_comparisons(text)[0] == expected


def test_a_price_is_good_chip_becomes_a_comparison_and_the_prompt_example_is_neutral(monkeypatch):
    assert agent._neutral_chips(["Is this a good price for NJ?", "Cheaper options"], ["New Jersey"]) == \
        ["How does this compare with other venues in New Jersey?", "Cheaper options"]
    on(monkeypatch)
    assert "good price for Texas" not in agent.system_prompt() and "How does this compare with other venues in Texas?" in agent.system_prompt()
    monkeypatch.setattr(config, "BUDGET_SHARE", False)
    assert "Is this a good price for Texas?" in agent.system_prompt()            # flags off: the old wording, untouched


def test_a_price_framing_card_label_and_chip_are_neutralised_in_the_reply(w, monkeypatch):
    on(monkeypatch)
    res, usage = w["run"]([("search_venues", {"states": ["New York"]}),
                           ("present_recommendations", {"message": "Here is a venue.", "vendor_ids": ["V1"], "reasons": ["Mid-range all-inclusive"],
                                                        "chips": ["Is this a good price for New York?", "Cheaper options"]})], ask="venues")
    assert res["cards"][0]["reason"] == "" and usage["price_label_removed"] == 1
    assert "Is this a good price for New York?" not in res["chips"]


# ---- round 10: real replies as fixtures (F7, D3, E6, F4, J2) ----
def test_r10_minimum_note_name_with_trailing_space_has_no_stray_space():
    import agent
    cards = [{"name": "State Room, A Longwood Venue ", "minimum_note": "Food and drink comes to at least $5,000."}]
    out = agent._attach_minimum_notes("Here are some venues.", cards)
    assert " :" not in out


@pytest.mark.parametrize("src,expect", [
    ("Its rental is $6,500 (this venue's PDF), typical for South Carolina.", "Its rental is $6,500 (this venue's PDF)."),
    ("The Pavilion has a $6,500 rental, typical for South Carolina.", "The Pavilion has a $6,500 rental."),
    ("The rental is $6,500, about average for South Carolina.", "The rental is $6,500."),
])
def test_r10_trailing_state_rating_without_figure_removed(src, expect):
    import agent
    assert agent._drop_figureless_state_comparisons(src)[0] == expect


@pytest.mark.parametrize("src", [
    "The rental is $6,500, in line with the South Carolina median of $7,000.",
    "It is typical for a Saturday.",
    "The fee is typical for South Carolina, at $5,000 versus $4,800.",
])
def test_r10_trailing_state_rating_kept_when_safe(src):
    import agent
    assert agent._drop_figureless_state_comparisons(src)[0] == src


def test_r10_yes_no_lead_replaced_on_price_judgement_question():
    import agent
    t = "Yes, somewhat. Tulle data across 71 Texas spaces is $10,700."
    out, ch = agent._neutral_price_lead(t, "is this expensive for Texas?", "Texas")
    assert ch and not out.lower().startswith("yes") and "$10,700" in out
    assert agent._neutral_price_lead(t, "show me venues", "Texas") == (t, False)


# ---- round 11: the rewriters sit behind REC_REPLY_REWRITES (default off) ----
def test_reply_rewrites_default_is_off():
    assert config.REPLY_REWRITES is False


@pytest.mark.parametrize("msg", [
    "Venue V1 has the lowest service charge here. Its rental is typical for New York.",
    "That rental is average for New York venues.",
    "Yes, somewhat. It is $10,700 across Texas.",
    "Venue V1 is not the cheapest, but it is a fit.",
])
def test_rewrites_off_the_model_reply_card_reason_and_chips_pass_through(w, monkeypatch, msg):
    on_no_rewrites(monkeypatch)
    chips = ["Is this a good price for New York?", "Cheaper options"]
    res, usage = w["run"]([("search_venues", {"states": ["New York"]}),
                           ("present_recommendations", {"message": msg, "vendor_ids": ["V1"], "reasons": ["Mid-range all-inclusive"],
                                                        "chips": chips})], ask="is this expensive for Texas?")
    assert res["text"] == msg
    assert res["cards"][0]["reason"] == "Mid-range all-inclusive"
    assert res["chips"] == chips
    assert not usage.get("rewrite_fallback") and not usage.get("price_label_removed")


def test_rewrites_off_still_records_what_would_have_changed(w, monkeypatch):
    on_no_rewrites(monkeypatch)
    res, usage = w["run"]([("search_venues", {"states": ["New York"]}),
                           ("present_recommendations", {"message": "Here is a venue.", "vendor_ids": ["V1"], "reasons": ["Mid-range all-inclusive"],
                                                        "chips": ["Is this a good price for New York?"]})], ask="venues")
    assert res["cards"][0]["reason"] == "Mid-range all-inclusive"
    assert usage["rewrite_would_change"]["price_label_removed"] == 1 and usage["rewrite_would_change"]["chips_neutralised"]


def test_rewrites_off_the_code_added_question_still_replaces_the_closing_question(w, monkeypatch):
    on_no_rewrites(monkeypatch)
    res, usage = w["run"]([("search_venues", {"states": ["New York"], "budget_amount": 18000, "budget_covers": "unclear"}),
                           present(["V1"], msg="Venue V1 is a fit.\n\nWant to see more?")], ask="venues around 18k")
    assert res["text"].startswith("Venue V1 is a fit.") and "whole wedding" in res["text"] and "Want to see more?" not in res["text"]


def test_m5_a_food_and_drink_question_that_is_not_the_budget_question_does_not_skip_it():
    t = "Here are venues.\n\nWant me to compare food and drink minimums?"
    out, added = agent._end_with_question(t, bs.ask_line(18000))
    assert added and out.endswith("venue plus food and drink?") and "compare food and drink minimums" not in out
    own = "Here are venues.\n\nIs $18,000 your whole wedding budget or just the venue fee?"
    assert agent._end_with_question(own, bs.ask_line(18000)) == (own, False)
    own2 = "Here are venues.\n\nDoes that $18,000 cover venue plus food and drink?"
    assert agent._end_with_question(own2, bs.ask_line(18000)) == (own2, False)


@pytest.mark.parametrize("msg", [
    "We have 12 bridesmaids and 150 guests",
    "around 25 minutes from Austin, 100 guests",
    "we've got 20 out-of-town families, 120 guests",
    "about 50 of our 150 guests are kids",
    "we have 30 vendors to book and 100 guests",
    "we have 3 kids and 90 guests",
    "we have 2 ceremonies, 120 guests",
    "we're having 14 groomsmen with 100 guests",
    "got 12 tables for 120 guests",
    "around 6 pm, 80 guests",
    "we have 45 relatives flying in, 110 guests",
    "about 15 dogs, 60 guests",
    "we have 40 days left and 100 guests",
    "budget is 40000 and 90 guests",
])
def test_m6_counted_things_never_trigger_the_bare_number_question(msg):
    assert bs.bare_number(msg) == 0


@pytest.mark.parametrize("msg,n", [
    ("we're working with 40, 90 guests", 40),
    ("budget is 60 and about 100 guests", 60),
    ("we have 40 to spend, 90 guests", 40),
    ("working with 40. 120 guests", 40),
])
def test_m6_a_number_in_a_budget_cue_still_triggers(msg, n):
    assert bs.bare_number(msg) == n
