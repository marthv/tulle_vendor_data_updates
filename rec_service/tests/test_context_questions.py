"""REC_CONTEXT_QUESTIONS: the closing question the CODE adds (area, then style). Mechanics only; default off."""
import pytest

import agent
import config
import context_questions as cq
import xano
from test_repeats_and_filters import _search_result, present, venue, world  # noqa: F401

AREA_RX = r"Which part of New York are you hoping to be near - Manhattan, Brooklyn, Long Island or the Hudson Valley\?$"
SEARCH = ("search_venues", {"states": ["New York"]})


@pytest.fixture
def w(world, monkeypatch):                                             # noqa: F811
    world["venues"] = [venue("V1"), venue("V2")]
    return world


def on(monkeypatch):
    monkeypatch.setattr(config, "CONTEXT_QUESTIONS", True)


def go(w, msg="Here are two venues.", messages=None, ask="venues in new york", active=None, script=None):
    res, usage = w["run"](script or [SEARCH, present(["V1"], msg=msg)], ask=ask, messages=messages, active=active)
    return res["text"], usage


def test_the_area_question_is_the_exact_wording():
    assert cq.area_question(["New York"]) == ("Which part of New York are you hoping to be near - Manhattan, Brooklyn, Long Island "
                                              "or the Hudson Valley?")
    assert cq.area_question(["Texas", "Ohio"]).startswith("Which part of Texas or Ohio are you hoping to be near - ")


def test_off_by_default_changes_nothing(w):
    text, usage = go(w)
    assert text == "Here are two venues." and "area_question_added" not in usage


def test_state_only_location_gets_one_area_question_last(w, monkeypatch):
    on(monkeypatch)
    text, usage = go(w)
    assert text.startswith("Here are two venues.") and cq.area_question(["New York"]) == text.split("\n\n")[-1]
    assert text.count("?") == 1 and usage["area_question_added"] is True


def test_a_different_closing_question_is_replaced_and_the_models_own_area_question_is_kept(w, monkeypatch):
    on(monkeypatch)
    text, _ = go(w, msg="Here are two venues. Want to see Fridays?")
    assert "Fridays" not in text and text.count("?") == 1 and text.endswith("Hudson Valley?")
    own = "Here are two venues. Which part of New York do you want to be near?"
    text, usage = go(w, msg=own)
    assert text == own and "area_question_added" not in usage


@pytest.mark.parametrize("case", ["profile_city", "active_city", "named_area", "statewide", "asked_before", "no_cards",
                                  "city_search", "international"])
def test_it_does_not_fire_when_an_area_is_known_or_the_search_was_statewide(w, monkeypatch, case):
    on(monkeypatch)
    kw = {}
    if case == "profile_city":
        _area_known(monkeypatch)
    elif case == "active_city":
        kw["active"] = {"city": "Albany", "states": ["New York"]}
    elif case == "named_area":
        kw["messages"] = [{"role": "user", "content": "venues near Brooklyn please"}]
    elif case == "statewide":
        kw["messages"] = [{"role": "user", "content": "anywhere in New York is fine"}]
    elif case == "asked_before":
        kw["messages"] = [{"role": "user", "content": "venues"}, {"role": "assistant", "content": "x. " + cq.area_question(["New York"])},
                          {"role": "user", "content": "show me more"}]
    elif case == "no_cards":
        kw["script"] = [("present_recommendations", {"message": "No venue to show.", "vendor_ids": [], "reasons": [], "chips": []})]
    elif case == "city_search":
        w["geo"]["Albany"] = (42.6, -73.7, "Albany, New York")
        kw["script"] = [("search_venues", {"states": ["New York"], "city": "Albany"}), present(["V1"])]
    elif case == "international":
        monkeypatch.setattr(xano, "profile_of", lambda u: {"Wedding_Location_Updated": ["International"]})
    text, usage = go(w, **kw)
    assert "area_question_added" not in usage and "hoping to be near" not in text


def test_the_pure_check_skips_notes_and_the_pages_own_area_question():
    base = dict(profile={}, states=["New York"], known_area="", active={}, searches=[], messages=[], notes=[], user_context="",
                profile_questions=[], cards=[{"name": "V1"}])
    assert cq.area_applies(**base)
    assert not cq.area_applies(**dict(base, notes=["Wants to stay near: Albany"]))
    assert not cq.area_applies(**dict(base, user_context="Wants to stay near: Albany"))
    assert not cq.area_applies(**dict(base, profile_questions=[{"id": "area"}]))
    assert not cq.area_applies(**dict(base, cards=[]))
    assert not cq.area_applies(**dict(base, known_area="Albany, New York"))
    # real profiles carry only the STATE (Wedding_Location_Updated): a stray Wedding_Location field is not evidence of a city,
    # and a state name in any city slot never is one
    assert cq.area_applies(**dict(base, profile={"Wedding_Location": "Albany"}))
    assert cq.area_applies(**dict(base, active={"city": "New York"}, known_area="New York"))
    assert not cq.area_applies(**dict(base, active={"city": "Albany"}))


def test_the_unclear_budget_question_has_priority_and_a_reply_never_ends_with_two(w, monkeypatch):
    import budget_share as bs
    monkeypatch.setattr(config, "STATED_GUESTS", True)
    monkeypatch.setattr(config, "BUDGET_SHARE", True)
    on(monkeypatch)
    text, usage = go(w, script=[("search_venues", {"states": ["New York"], "budget_amount": 15000, "budget_covers": "unclear"}),
                                present(["V1"], msg="Here is a venue.")], ask="our budget is like 15")
    assert text.endswith(bs.ask_line(15000)) and text.count("?") == 1
    assert "area_question_added" not in usage and usage["unclear_budget_question_added"] is True


# ---------------------------------------------------------------- style: after the answer, once per chat, never with the area question
def _area_known(monkeypatch):
    """The couple's chosen area, as a real request carries it: known_area (the profile has only the state - no city field)."""
    orig = agent.run
    monkeypatch.setattr(agent, "run", lambda *a, **k: orig(*a, known_area="Albany, New York", **k))


def test_the_style_question_is_the_exact_wording():
    assert cq.STYLE_QUESTION == "What feel are you picturing for the day - rustic, elegant, modern, or something else?"


def test_style_is_asked_after_the_answer_when_no_vibe_is_known(w, monkeypatch):
    on(monkeypatch)
    _area_known(monkeypatch)
    text, usage = go(w)
    assert text.startswith("Here are two venues.") and text.endswith(cq.STYLE_QUESTION) and text.count("?") == 1
    assert usage["style_question_added"] is True and "area_question_added" not in usage


def test_area_goes_first_then_style_on_the_next_reply_and_never_both(w, monkeypatch):
    on(monkeypatch)
    text, usage = go(w)
    assert text.endswith("Hudson Valley?") and "style_question_added" not in usage and text.count("?") == 1
    msgs = [{"role": "user", "content": "venues in new york"}, {"role": "assistant", "content": text},
            {"role": "user", "content": "Brooklyn"}]
    text2, usage2 = go(w, messages=msgs)
    assert text2.endswith(cq.STYLE_QUESTION) and text2.count("?") == 1 and usage2["style_question_added"] is True


@pytest.mark.parametrize("case", ["profile_vibes", "profile_custom", "chat_words", "style_search", "asked_before", "model_asked_before",
                                  "no_cards", "off"])
def test_style_does_not_fire_when_a_style_is_known_asked_or_there_is_no_answer(w, monkeypatch, case):
    on(monkeypatch)
    prof = {"Wedding_Location_Updated": ["New York"], "Wedding_Location": "Albany"}
    kw = {}
    if case == "profile_vibes":
        prof["wedding_vibes"] = ["Rustic"]
    elif case == "profile_custom":
        prof["venue_customization"] = "a quiet garden"
    elif case == "chat_words":
        kw["messages"] = [{"role": "user", "content": "we love something rustic"}]
    elif case == "style_search":
        kw["script"] = [("search_venues", {"states": ["New York"], "vibes": ["Waterfront"]}), present(["V1"])]
    elif case == "asked_before":
        kw["messages"] = [{"role": "user", "content": "venues"}, {"role": "assistant", "content": "x. " + cq.STYLE_QUESTION},
                          {"role": "user", "content": "show me more"}]
    elif case == "model_asked_before":
        kw["messages"] = [{"role": "user", "content": "venues"}, {"role": "assistant", "content": "x. What vibe are you after?"},
                          {"role": "user", "content": "show me more"}]
    elif case == "no_cards":
        kw["script"] = [("present_recommendations", {"message": "Nothing to show.", "vendor_ids": [], "reasons": [], "chips": []})]
    elif case == "off":
        monkeypatch.setattr(config, "CONTEXT_QUESTIONS", False)
    monkeypatch.setattr(xano, "profile_of", lambda u: dict(prof))
    text, usage = go(w, **kw)
    assert "style_question_added" not in usage and cq.STYLE_QUESTION not in text


def test_a_models_own_style_question_is_kept_and_a_different_closing_question_is_replaced(w, monkeypatch):
    on(monkeypatch)
    _area_known(monkeypatch)
    own = "Here are two venues. What vibe are you going for?"
    text, usage = go(w, msg=own)
    assert text == own and "style_question_added" not in usage
    text, usage = go(w, msg="Here are two venues. Want to see Fridays?")      # the model's useful question stays; style is asked later
    assert text.endswith("Want to see Fridays?") and usage.get("style_question_deferred") is True and text.count("?") == 1
    text, usage = go(w, msg="Here are two venues.")
    assert text.endswith(cq.STYLE_QUESTION)


def test_the_budget_question_beats_style_too(w, monkeypatch):
    import budget_share as bs
    monkeypatch.setattr(config, "STATED_GUESTS", True)
    monkeypatch.setattr(config, "BUDGET_SHARE", True)
    on(monkeypatch)
    _area_known(monkeypatch)
    text, usage = go(w, script=[("search_venues", {"states": ["New York"], "budget_amount": 15000, "budget_covers": "unclear"}),
                                present(["V1"], msg="Here is a venue.")], ask="our budget is like 15")
    assert text.endswith(bs.ask_line(15000)) and text.count("?") == 1 and "style_question_added" not in usage


# ---------------------------------------------------------------- re-test round (12-19): the model's OWN area question follows the same rules
@pytest.mark.parametrize("q", ["Which city or area of New York do you want to be close to?",
                               "Which part of New York do you want to be near: Manhattan only, Brooklyn, or the Hudson Valley?",
                               "Which part of Chicago, or which suburbs, do you want to be close to?"])
def test_the_pure_area_question_check_reads_any_wording(q):
    assert cq.is_area_question(q) and not cq.is_area_question("Want to see Fridays?") and not cq.is_area_question("Which part do you like.")
    text, gone = cq.drop_area_question("Here are venues. " + q)
    assert gone and text == "Here are venues."
    text, gone = cq.drop_area_question("Para one.\n\n" + q)
    assert gone and text == "Para one."
    assert cq.drop_area_question("Here are venues. Want Fridays?") == ("Here are venues. Want Fridays?", False)


@pytest.mark.parametrize("case", ["profile_borough", "city_in_search", "city_in_chat", "asked_before_other_words", "active_city"])
def test_the_models_own_area_question_is_dropped_when_the_area_is_known(w, monkeypatch, case):
    on(monkeypatch)
    own = "Here are two venues. Which city or area of New York do you want to be close to?"
    kw = {"msg": own}
    if case == "profile_borough":
        _area_known(monkeypatch)
    elif case == "city_in_search":
        w["geo"]["Albany"] = (42.6, -73.7, "Albany, New York")
        kw["script"] = [("search_venues", {"states": ["New York"], "city": "Albany"}), present(["V1"], msg=own)]
    elif case == "city_in_chat":
        kw["messages"] = [{"role": "user", "content": "venues in brooklyn for 100 guests"}]
    elif case == "asked_before_other_words":
        kw["messages"] = [{"role": "user", "content": "venues"},
                          {"role": "assistant", "content": "Some venues. Which city or area of New York do you want to be close to?"},
                          {"role": "user", "content": "what about for 80 guests instead?"}]
    elif case == "active_city":
        kw["active"] = {"city": "Albany", "states": ["New York"]}
    text, usage = go(w, **kw)
    assert "close to" not in text and usage.get("area_question_dropped") is True and "Here are two venues." in text


def test_the_models_own_area_question_stays_when_the_area_is_not_known(w, monkeypatch):
    on(monkeypatch)
    own = "Here are two venues. Which city or area of New York do you want to be close to?"
    text, usage = go(w, msg=own)
    assert text == own and "area_question_dropped" not in usage


def test_the_drop_does_nothing_with_the_flag_off(w):
    own = "Here are two venues. Which city or area of New York do you want to be close to?"
    import xano as _x
    text, usage = go(w, msg=own, messages=[{"role": "user", "content": "venues in brooklyn"}])
    assert text == own
