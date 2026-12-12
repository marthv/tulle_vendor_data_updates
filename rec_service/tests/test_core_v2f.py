"""12-12 round 3: the final guard, the deleted phrase-match removers, REC_FREE_PRICING under V2, card drops, diagnostics, and the small items.
Deterministic: no network, no model. The reviewer's reproductions are the stored sentences."""
import asyncio
import json

import pytest

import config
import core_v2c as c
import core_v2e as e
import core_v2f as f
import free_mode
from test_core_v2d import _drive_run


# ------------------------------------------------------------------ B1 / B2: the reviewer's reproductions no longer lose the answer
def test_seen_filler_and_day_price_removers_are_gone():
    import core_v2b
    for name in ("drop_seen_filler", "drop_day_prices", "hedge_absence"):
        assert not hasattr(core_v2b, name)
    assert not hasattr(c, "fix_budget_tier")


def test_fonthill_reply_keeps_the_sentence_that_names_the_venue(monkeypatch):
    model = ("Fonthill Castle Weddings in Doylestown, about 26 miles from Philadelphia, is the only castle I found within 50 miles, and you've already seen it. "
             "It seats up to 250 and offers a pond, creek or springhouse ceremony. Want to see its cost breakdown?")
    res, ctx, called = _drive_run(monkeypatch, True, {"message": model})
    assert res["text"].startswith("Fonthill Castle Weddings in Doylestown") and "you've already seen it" in res["text"] and "It seats up to 250" in res["text"]


@pytest.mark.parametrize("model", [
    "Oak Hall, which you have already seen, is still the best fit at about $18,000 for 120 guests.",
    "For 100 guests it comes to about $35,280 before tax and gratuity; Friday and Sunday dates are often cheaper.",
    "It comes to about $35,280 before tax. Friday and Sunday dates are often cheaper. Ask the venue to confirm.",
])
def test_reviewer_cases_survive_every_drop_check(model):
    """The reviewer's two empty replies: with the phrase-match removers deleted, every remaining check leaves them as written (the agent-level
    path cannot be used for a "$" figure with a fake model: the existing figure guard bounces a figure found in no tool result)."""
    t = model
    for fn in (e.drop_feedback_route, e.drop_internal_terms, e.drop_plan_claims):
        t = fn(t)[0]
    t = e.drop_capacity_contradictions(t, [("Oak Hall", 200)])[0]
    t = e.drop_false_not_included(t, ["ceremony"])[0]
    assert t == model and t.strip()
    assert f.guard(model, t, None, ["Oak Hall"]) == (model, "")


# ------------------------------------------------------------------ the guard
BASE = "Fonthill Castle seats 250. It has a pond for the ceremony. Rentals start low. Ask about weekdays."


def test_guard_accepts_a_reply_that_lost_a_sentence_it_could_spare():
    out, code = f.guard(BASE, "Fonthill Castle seats 250. It has a pond for the ceremony. Ask about weekdays.", None, ["Fonthill Castle"])
    assert code == "" and "Rentals" not in out


def test_guard_restores_when_the_first_sentence_goes():
    out, code = f.guard(BASE, "It has a pond for the ceremony. Rentals start low. Ask about weekdays.", None, ["Fonthill Castle"])
    assert code == "first" and out == BASE


def test_guard_restores_when_more_than_a_third_goes():
    out, code = f.guard(BASE, "Fonthill Castle seats 250. Ask about weekdays.", None, ["Fonthill Castle"])
    assert code == "over_third" and out == BASE
    out, code = f.guard("One. Two. Three. Four. Five. Six.", "One. Two. Three. Four.", None)
    assert code == "" and out == "One. Two. Three. Four."          # exactly a third: allowed
    assert f.guard("One. Two. Three. Four. Five. Six.", "One. Two. Three.", None)[1] == "over_third"


def test_guard_restores_an_empty_reply_and_one_that_lost_the_venue():
    assert f.guard(BASE, "", None)[1] == "empty"
    assert f.guard(BASE, "   ", None)[1] == "empty"
    base = "It seats 250 and has a pond. Fonthill Castle is the only castle in range. Rentals start low. Ask about weekdays. Want its breakdown?"
    out, code = f.guard(base, "It seats 250 and has a pond. Rentals start low. Ask about weekdays. Want its breakdown?", None, ["Fonthill Castle"])
    assert code == "venue_name" and out == base


def test_guard_removes_only_hard_rule_violations_when_it_falls_back():
    hard = lambda t: e.drop_internal_terms(t)[0]
    base = "Light-detail bands show rental only. Fonthill seats 250. It has a pond. Ask about weekdays."
    out, code = f.guard(base, "It has a pond.", hard, ["Fonthill"])
    assert code != "" and "Light-detail" not in out and out.startswith("Fonthill seats 250.") and "Ask about weekdays." in out
    # a hard-rule sentence that processing removed never counts against the processors
    assert f.guard(base, "Fonthill seats 250. It has a pond. Ask about weekdays.", hard, ["Fonthill"])[1] == ""


def test_guard_never_returns_empty_even_for_a_one_sentence_reply():
    one = "Oak Hall, which you have already seen, is still the best fit at about $18,000 for 120 guests."
    assert f.guard(one, "", None)[0] == one


def test_every_drop_function_leaves_a_single_sentence_alone():
    one = "Light-detail bands show rental only."
    assert e.drop_internal_terms(one) == (one, [])          # the existing never-empty rule of drop_sentences


# ------------------------------------------------------------------ feedback promises
@pytest.mark.parametrize("s", ["Send us feedback with the form and someone will reply within a day.",
                               "Leave a note in the feedback form and our team will follow up with you.",
                               "Use the thumbs-down box and the team will get back to you.",
                               "You can leave feedback under this answer and someone will reply."])
def test_a_feedback_box_reply_promise_is_dropped(s):
    out, d = e.drop_feedback_route("Try refreshing the page. " + s + " Then sign in again.")
    assert out == "Try refreshing the page. Then sign in again." and len(d) == 1


@pytest.mark.parametrize("s", ["Couples give the venue a thumbs up in reviews for its staff.", "Past couples left great feedback on the food.",
                               "Tap the thumbs-down if an answer was wrong.", "The team replied to every review on Google."])
def test_a_sentence_with_no_promise_survives(s):
    t = "Try refreshing the page. " + s + " Then sign in again."
    assert e.drop_feedback_route(t) == (t, [])


# ------------------------------------------------------------------ budget tier: drop only, on the data
def test_false_tier_claim_is_dropped_only_when_the_budget_is_below_the_tier():
    pos = c.budget_position(10000, 10208, 34026, 57845)
    t = "Okay for a Friday. Your $10,000 budget covers the minimalist tier. Next is food."
    assert f.drop_false_tier_claim(t, pos) == ("Okay for a Friday. Next is food.", ["Your $10,000 budget covers the minimalist tier."])
    ok = c.budget_position(15000, 10208, 34026, 57845)
    assert f.drop_false_tier_claim(t, ok) == (t, [])


# ------------------------------------------------------------------ closing question checks
def test_a_closing_question_naming_a_venue_never_shown_is_dropped():
    text = "Nassau Inn seats 120 guests and fits the budget you gave.\n\nWant to compare Nassau Inn and Morven Museum & Garden side by side?"
    cand = ["Nassau Inn", "Morven Museum & Garden", "Princeton Airport Hangar"]          # venues in THIS turn's tool results
    out, why = f.drop_bad_closing_question(text, ["Nassau Inn", "How about Princeton?"], 100, cand)
    assert why == "unseen_venue" and out == "Nassau Inn seats 120 guests and fits the budget you gave."
    out, why = f.drop_bad_closing_question(text, ["Nassau Inn", "Morven Museum & Garden"], 100, cand)  # it WAS shown
    assert why == "" and out == text
    out, why = f.drop_bad_closing_question(text, ["Nassau Inn", "earlier the couple said: what about Morven Museum & Garden?"], 100, cand)
    assert why == ""
    place = "Nassau Inn seats 120.\n\nWant a whole-wedding estimate for 100 guests in New York?"
    assert f.drop_bad_closing_question(place, ["Nassau Inn"], 100, cand)[1] == ""                       # a place is never an unshown venue
    assert f.drop_bad_closing_question(text, ["Nassau Inn"], 100, [])[1] == ""                          # not a venue from the data: left alone


def test_a_closing_question_offering_a_different_guest_count_is_dropped():
    text = "At 100 guests Hilltop fits.\n\nWant to see Florida venues for 150 guests that fit the budget you named?"
    out, why = f.drop_bad_closing_question(text, ["Hilltop"], 100)
    assert why == "guest_count" and out == "At 100 guests Hilltop fits."
    assert f.drop_bad_closing_question(text, ["Hilltop"], 150)[1] == ""                                   # the couple's own count
    what_if = "At 100 guests Hilltop fits.\n\nWhat if we invite 130 guests?"
    assert f.drop_bad_closing_question(what_if, ["Hilltop"], 100)[1] == ""                                 # a stated what-if stays
    assert f.drop_bad_closing_question(text, ["Hilltop"], 0)[1] == ""                                      # no stated count: nothing to contradict


def test_a_reply_that_is_only_a_question_is_never_emptied():
    q = "Want to compare Nassau Inn and Morven Museum & Garden side by side?"
    assert f.drop_bad_closing_question(q, [], 100) == (q, "")


# ------------------------------------------------------------------ chips on a yes / no question
def test_a_value_chip_is_not_a_yes_no_answer():
    q = "Want to see what a whole New York wedding for 100 guests typically costs?"
    assert c.question_kind(q) == "yesno"
    assert not c.answers_question("About 100 guests", q, "yesno")
    assert not c.answers_question("$30,000", q, "yesno")
    assert not c.answers_question("In June", q, "yesno")
    assert c.answers_question("Yes, show me", q, "yesno")
    assert c.answers_question("Show the whole wedding cost", q, "yesno")


# ------------------------------------------------------------------ site-help flag: the instruction is stated once, the same way, in both places
def test_site_help_instruction_is_decided_first_and_has_no_when_unsure_escape():
    assert "DECIDE THIS FIRST" in c.SITE_HELP_DEF and "When unsure" not in c.SITE_HELP_DEF
    import agent
    import inspect
    src = inspect.getsource(agent)
    assert "decide this BEFORE any search" in src and "When unsure, false" not in src


# ------------------------------------------------------------------ rule of thumb: logged when unlabelled
def test_unlabelled_rule_of_thumb_is_logged_and_never_changed():
    s = "Your $80,000 budget would normally put $32,000-$40,000 toward venue plus food."
    assert f.unlabelled_rule_of_thumb(s) == [s]
    assert f.unlabelled_rule_of_thumb("As a rule of thumb, venue plus food is 40-50% of the budget.") == []
    assert "rule of thumb" in c.PLAIN_WORDS_NOTE


# ------------------------------------------------------------------ ?vw= junk
@pytest.mark.parametrize("v", ["²", "٣٤", "éè", "①", "9" * 400, "-5", "1e3", " ", "phone\x00", "%", "../../", "\ud800"])
def test_width_class_never_raises(v):
    assert c.width_class(v) in ("", "phone", "desktop")


def test_a_junk_vw_is_ignored_inside_the_middleware_and_keeps_the_other_parameters():
    import app
    import photo_first
    import xano
    seen = {}

    async def inner(scope, receive, send):
        seen["surface"], seen["pf"], seen["vw"] = xano.SURFACE.get(), photo_first.REQ.get(), c.WIDTH.get()

    mw = app._UserAgentToSheetLog(inner)
    for qs in (b"surface=chat&photo_first=1&vw=%C2%B2", b"surface=chat&photo_first=1&vw=" + "²".encode("latin-1", "ignore"),
               b"surface=chat&photo_first=1&vw=\xff\xfe", b"surface=chat&photo_first=1&vw=phone"):
        seen.clear()
        asyncio.run(mw({"type": "http", "headers": [], "query_string": qs}, None, None))
        assert seen["surface"] == "chat" and seen["pf"] is True, (qs, seen)
        assert seen["vw"] == ("phone" if qs.endswith(b"phone") else ""), (qs, seen)


# ------------------------------------------------------------------ B4: diagnostics are ids and counts only
def test_diag_carries_no_free_text():
    d = f.diag(cards_dropped=True, cards_reason="no_search_advice", dropped={"internal_terms": 2, "x": 0}, site_help=True, fallback_guard="first")
    assert d["cards_dropped"] is True and d["dropped"] == {"internal_terms": 2} and d["fallback_guard"] == "first"
    flat = json.dumps(d)
    assert all(isinstance(v, (bool, int, str, dict)) for v in d.values())
    assert "Fonthill" not in flat
    p = f.diag_props(d)
    assert p["v2_cards_reason"] == "no_search_advice" and p["v2_dropped"] == {"internal_terms": 2} and p["v2_fallback_guard"] == "first"
    assert f.diag_props(None) == {}


def test_a_real_run_records_the_diagnostics_and_stores_them_hidden(monkeypatch):
    model = "Light-detail bands show rental only. Fonthill seats 250 and has a pond. Want to see its cost breakdown?"
    res, ctx, called = _drive_run(monkeypatch, True, {"message": model})
    d = res["v2_diag"]
    assert d["dropped"].get("internal_terms") == 1 and d["fallback_guard"] == "" and d["site_help"] is False and d["cards_dropped"] is False
    import app
    stored = app._stored_cards(res)
    assert {"meta": "v2diag", "diag": d} in stored
    import xano
    row = {"role": "assistant", "content": "x", "cards": stored, "chips": []}
    assert xano.parse_message_row(row)["cards"] == []                         # the reader never sees it as a card
    assert "v2_diag" not in app._public(res)


def test_the_guard_firing_is_logged(monkeypatch):
    model = "Fonthill seats 250. The ceremony fee is not listed so not included. Light-detail bands show rental only. Ask about weekdays."
    monkeypatch.setattr(e, "drop_internal_terms", lambda t: (t, []))
    res, ctx, called = _drive_run(monkeypatch, True, {"message": model})
    assert "v2_diag" in res


def test_flag_off_has_no_diag_and_stores_nothing_new(monkeypatch):
    res, ctx, called = _drive_run(monkeypatch, False)
    assert "v2_diag" not in res
    import app
    assert not any(isinstance(x, dict) and x.get("meta") == "v2diag" for x in app._stored_cards(res))


# ------------------------------------------------------------------ B3: free pricing under V2, every value of REC_FREE_PRICING
V2_REPLY = ("Several NYC venues seat 150: Wythe Hotel, Central Park Boathouse and Rule of Thirds are all-inclusive, so food and rentals sit under one roof.\n\n"
            "Want a whole-wedding cost estimate for 150 guests in New York?")


@pytest.mark.parametrize("value", ["light", "none", "", "anything"])
def test_every_value_of_free_pricing_gives_a_correct_v2_reply(monkeypatch, value):
    import app
    monkeypatch.setattr(config, "FREE_PRICING", value)
    monkeypatch.setattr(config, "FREE_DAILY_MODE", True)
    monkeypatch.setattr(config, "CORE_V2", True)
    detail = app._detail(False, False)
    assert detail == ("light" if value == "light" else "free")
    res, ctx, called = _drive_run(monkeypatch, True, {"message": V2_REPLY, "chips": ["Yes, show me", "All-inclusive venues"]}, detail=detail,
                                  user={"id": 11, "forever_access_purchased": False, "date_until_access": None, "Wedding_Guest_Count": 150},
                                  access=False, ask="Which NYC venues seat 150?", run_kw={"price_question": True})
    out = free_mode.sanitize_result(res, v2=True, planning=True) if detail == "free" else res
    if detail == "free":
        out["text"] = c.apply_text_v2(out["text"])                              # the price_q branch of app._refine
    text = out["text"]
    sents = f.sentence_list(text)
    assert text.rstrip().endswith("?"), text                                     # the reply ends on its closing question
    assert c.closing_question(text) and "Want a whole-wedding cost estimate for 150 guests in New York?" in sents[-1]
    assert not f._FOREVER.search(sents[0]), text                                 # the upsell never opens the reply
    assert text.startswith("Several NYC venues seat 150")                        # the answer comes first
    for chip in out["chips"]:                                                    # no generic top-up chips: each chip answers the question
        assert chip not in free_mode.TOPUPS, out["chips"]
    assert text.count("Forever") <= 1
    if detail == "free":
        assert "pricing PDF" in text and text.index("pricing PDF") < text.index("Want a whole-wedding")     # the PDF pointer is before the question


def test_free_mode_v2_never_puts_the_generic_topups_back_and_flag_off_still_does(monkeypatch):
    res = {"text": V2_REPLY, "cards": [], "chips": [], "widgets": [], "more_cards": []}
    v2 = free_mode.sanitize_result(dict(res), v2=True)
    old = free_mode.sanitize_result(dict(res))
    assert v2["chips"] == [] and set(old["chips"]) <= set(free_mode.TOPUPS) and old["chips"]
    assert old["text"].rstrip().endswith("see exactly what they charge.")      # the old order (pointer after the question) is unchanged with the flag off


def test_free_mode_v2_keeps_the_question_last_and_the_pdf_pointer_before_it():
    t, removed = free_mode.sanitize_text_v2(V2_REPLY)
    assert t.endswith("Want a whole-wedding cost estimate for 150 guests in New York?")
    assert "Open the pricing PDF on each card" in t.split("\n\n")[0] and removed == 0


def test_free_mode_v2_moves_a_leading_upsell_after_the_answer():
    t = ("Forever unlocks the exact prices in every PDF and here, so you can compare cost directly.\n\n"
         "The Cotton Gin at Mill Creek is the one confirmed to work for your guest count. Which city or area do you want to be close to?")
    out, _ = free_mode.sanitize_text_v2(t)
    assert out.startswith("The Cotton Gin") and out.rstrip().endswith("close to?") and "Forever unlocks" in out
    assert f.upsell_after_answer(out) == out                                    # idempotent


def test_a_closing_question_that_talks_price_is_removed_by_the_hard_rule_and_the_reply_still_stands():
    t = "Three venues seat 150 and have a lake view, including Wythe Hotel and Rule of Thirds.\n\nWant to see which one costs under $20,000?"
    out, removed = free_mode.sanitize_text_v2(t)
    assert removed >= 1 and "$20,000" not in out and out.startswith("Three venues seat 150") and "pricing PDF" in out


def test_upsell_reorder_leaves_text_with_nothing_else_alone():
    only = "Forever unlocks the exact prices in every PDF.\n\nWhich city do you want to be close to?"
    assert f.upsell_after_answer(only) == only


def test_apply_text_v2_places_the_nudge_before_the_question_and_never_first():
    out = c.apply_text_v2("Wythe Hotel seats 150 and is all-inclusive. Want its cost breakdown?")
    s = f.sentence_list(out)
    assert s[0].startswith("Wythe Hotel") and s[-1] == "Want its cost breakdown?" and any("Forever" in x for x in s)
