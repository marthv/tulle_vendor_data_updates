"""REC_CORE_V2 (2026-12-10): the deterministic parts of the Assistant's new core behaviour. No network, no model."""
import importlib

import pytest

import agent
import app
import config
import core_v2


@pytest.fixture
def on(monkeypatch):
    monkeypatch.setattr(config, "CORE_V2", True)


# ---- the flag and the prompt ---------------------------------------------------------------------------------------------
def test_flag_default_off():
    assert config.CORE_V2 is False


def test_flag_off_prompt_has_no_contract(monkeypatch):
    monkeypatch.setattr(config, "CORE_V2", False)
    t = agent.system_prompt(True)
    assert "HOW YOU ANSWER" not in t
    assert "get this couple to open the pricing PDF" in t        # today's text is untouched


def test_contract_leads_and_pushy_rules_are_gone(on):
    t = agent.system_prompt(True)
    assert t.startswith("HOW YOU ANSWER")
    for gone in ("has failed", "2-3 sentences (about 60 words", "no generic advice a search engine would give",
                 "Every reply ends with at least one chip from this ladder", "EVERY message ends with exactly one specific next question"):
        assert gone not in t
    assert "OPEN-ENDED REPLIES" not in t and "ANSWER FIRST (this OVERRIDES" not in t      # superseded by the contract
    assert "never claim a sheet or Tulle lacks something" in t


def test_accuracy_and_paywall_rules_kept(on):
    t = agent.system_prompt(True)
    for kept in ("Never invent a vendor, a price", "ONE SET OF NUMBERS", "DETAIL LEVEL", "peak-season Saturday", "FIT VERDICTS",
                 "Tulle does not yet track"):
        assert kept in t.replace("PEAK-SEASON SATURDAY", "peak-season Saturday") or kept in t


def test_edits_fail_loudly_on_drift():
    with pytest.raises(RuntimeError):
        core_v2.apply_edits("a prompt that no longer has the old lines")


# ---- intent ------------------------------------------------------------------------------------------------------------
@pytest.mark.parametrize("text,kind", [
    ("Show me venues in Boston that have ballrooms", "search"),
    ("any venues with a germanic vibe", "search"),
    ("Compare The Hanford Garden with nestldown", "compare"),
    ("how far ahead should we book a caterer", "advice"),
    ("what does a minimalist wedding look like?", "advice"),
    ("how much should we budget for flowers", "budget"),
    ("how much is a wedding at the plaza", "howmuch"),
    ("what is the promo code", "offtopic"),
    ("thanks", "other"),
    ("under $40k near Austin", "search"),
])
def test_intent(text, kind):
    assert core_v2.intent(text) == kind


# ---- no card without data -------------------------------------------------------------------------------------------------
def test_advice_question_gets_no_cards():
    assert core_v2.cards_allowed("how far ahead should we book a caterer", lambda n: False, ["Venue A"]) is False


def test_advice_question_naming_a_venue_keeps_that_card():
    assert core_v2.cards_allowed("what should we ask the Boathouse about its ceremony fee", lambda n: n == "The Boathouse", ["The Boathouse"])


def test_search_question_keeps_cards():
    assert core_v2.cards_allowed("show me venues near Austin", lambda n: False, ["A", "B"]) is True


# ---- next steps: eligibility ----------------------------------------------------------------------------------------------
CARDS = [{"name": "A Hall", "estimate_total": 31000}, {"name": "B Barn", "estimate_total": 36000}]


def ids(steps):
    return [s["id"] for s in steps]


def test_full_with_two_priced_cards_offers_breakdown_then_compare():
    assert ids(core_v2.search_steps(CARDS, "full", 100, 0)) == ["breakdown", "compare", "guests"]


def test_free_couple_gets_no_price_step():
    s = core_v2.search_steps(CARDS, "free", 100, 0)
    assert ids(s) == ["compare"]
    assert "breakdown" not in ids(s) and "guests" not in ids(s)


def test_no_cards_no_step():
    assert core_v2.search_steps([], "full", 100, 0) == []


def test_one_card_has_nothing_to_compare():
    assert "compare" not in ids(core_v2.search_steps(CARDS[:1], "full", 100, 0))


def test_unpriced_cards_never_offer_a_cost_step():
    s = core_v2.search_steps([{"name": "A"}, {"name": "B"}], "full", 100, 0)
    assert ids(s) == ["compare"]


def test_missing_guest_count_is_the_question():
    assert ids(core_v2.search_steps(CARDS, "full", 0, 0)) == ["compare", "guests_missing"]


def test_a_step_already_offered_in_the_chat_is_skipped():
    hist = [{"role": "assistant", "chips": ["Cost breakdown for A Hall"]}]
    assert ids(core_v2.search_steps(CARDS, "full", 100, 0, hist)) == ["compare", "guests"]


def test_steps_never_frame_price_as_good_or_tell_to_spend_less():
    import re
    bad = re.compile(r"\b(cheaper|cheapest|better|best|worth|save|deal|value|too expensive|spend less)\b", re.I)
    for detail in ("full", "light", "free"):
        for g in (0, 100):
            for s in core_v2.search_steps(CARDS, detail, g, 40000) + core_v2.context_steps("budget", detail, g, 40000, ["Texas"]):
                assert not bad.search(s["hint"] + " " + s["chip"]), s


def test_context_steps_need_a_known_state():
    assert core_v2.context_steps("advice", "full", 100, 0, []) == []
    s = core_v2.context_steps("budget", "full", 100, 40000, ["Texas"])
    assert ids(s) == ["wedding_total", "find_venues"]
    assert "40" not in s[1]["hint"]         # the couple's own number is never repeated back as a target


def test_steps_line_none_says_no_question_no_chips():
    assert "no question and no chips" in core_v2.steps_line([])
    assert "offer exactly the FIRST one" in core_v2.steps_line([{"id": "x", "hint": "h", "chip": "c"}])


def test_context_for_search_points_at_the_tool_result():
    text, steps = core_v2.context("search", "full", 100, 0, ["Texas"], [])
    assert "next_steps" in text and steps is None


# ---- lookup guard ---------------------------------------------------------------------------------------------------------
@pytest.mark.parametrize("text", ["In Tuscany only", "Le Force DJ in dallas texas", "is nestldown all inclusive", "no further north than Davie",
                                  "what about the Surrey?", "exclude NYC"])
def test_not_a_venue_name(text):
    assert core_v2.not_a_name(text)


@pytest.mark.parametrize("text", ["The Biltmore", "oheka castle", "Amway grand", "Look up parque ridley"])
def test_real_names_still_look_up(text):
    assert not core_v2.not_a_name(text)


# ---- free mode stays intact -----------------------------------------------------------------------------------------------
def test_free_leak_finds_dollar_figures():
    assert core_v2.free_leak("It starts around $12,500.", [], []) == ["$12,500."] or core_v2.free_leak("It starts around $12,500.", [], [])
    assert core_v2.free_leak("Fits 100 guests and your budget.", [{"reason": "seats 120"}], ["Compare these venues"]) == []


def test_chips_v2_free_drops_money_chip_and_does_not_top_up(on):
    out = {"price_locked": True, "chips": ["Cheaper options", "Compare these venues"]}
    assert app._chips_v2(out) == ["Compare these venues"]
    assert app._chips_v2({"price_locked": True, "chips": ["Cheaper options"]}) == []


def test_chips_v2_no_generic_top_up_and_cap(on):
    assert app._chips_v2({"chips": []}) == []
    assert len(app._chips_v2({"chips": ["a", "b", "c", "d", "e"]})) == 3


def test_chips_v2_dedupes_against_the_chat(on):
    hist = [{"role": "assistant", "chips": ["Compare these venues"]}]
    assert app._chips_v2({"chips": ["Compare these venues", "Cost breakdown for A"]}, hist) == ["Cost breakdown for A"]


def test_chips_v2_keeps_lookup_chips(on):
    out = {"lookup": {"status": "best"}, "chips": ["Hall A", "Hall B", "Hall C", "Hall D"]}
    assert app._chips_v2(out) == ["Hall A", "Hall B", "Hall C", "Hall D"]


def test_open_ended_no_longer_clears_chips_or_questions_when_v2_is_on(on):
    out = {"text": "Here is the answer, which is long enough to keep. Want to see the breakdown?", "chips": ["Cost breakdown for A"]}
    assert app._open_ended(out)["chips"] == ["Cost breakdown for A"]
    assert out["text"].endswith("breakdown?")


def test_open_ended_flag_off_still_clears(monkeypatch):
    monkeypatch.setattr(config, "CORE_V2", False)
    monkeypatch.setattr(config, "OPEN_ENDED", True)
    out = {"text": "Here is the answer, which is long enough to keep. Want to see the breakdown?", "chips": ["x"]}
    assert app._open_ended(out)["chips"] == []


def test_generic_tail_is_stripped_only_when_content_remains():
    t = "Spring weddings usually book 12 to 14 months ahead at popular venues. Let me know if there is anything else I can help with!"
    assert core_v2.strip_generic_tail(t) == "Spring weddings usually book 12 to 14 months ahead at popular venues."
    assert core_v2.strip_generic_tail("Anything else?") == "Anything else?"


def test_area_is_a_step_only_when_missing_and_comes_after_the_data_steps():
    s = core_v2.search_steps(CARDS, "full", 100, 0, area_missing=True)
    assert ids(s) == ["breakdown", "compare", "guests", "area"]
    assert "area" not in ids(core_v2.search_steps(CARDS, "full", 100, 0))


def test_state_only_prompt_no_longer_forces_the_area_question(on):
    t = agent.system_prompt(True)
    assert "make your ONE closing question which city or area" not in t
    assert 'only when next_steps offers the "area" step' in t


@pytest.mark.parametrize("text", ["im looking for a bar tender", "Show me venues", "any venues in Texas", "we want something rustic"])
def test_a_request_sentence_is_not_a_venue_name(text):
    assert core_v2.not_a_name(text)
