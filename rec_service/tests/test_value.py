"""value.py and guard_model.py (owner 2026-12-29): switches off by default, the free answer's checks, the pieces' pure rules."""
import types

import config
import free_mode
import free_trial
import full_answers
import guard_model
import value


def test_every_switch_is_off_and_every_list_empty():
    for name in ("FREE_VALUE", "PAGE_SURFACE", "FOREVER_SHAPE", "NUDGE", "FAST_START", "GUARD_MODEL"):
        assert not getattr(config, name) and not getattr(config, name + "_PREVIEW_IDS")
    user = {"id": 5}
    assert not any(f(user) for f in (value.free_on, value.page_on, value.shape_on, value.nudge_on, value.fast_on))


def test_free_value_only_for_counted_questions_with_no_plan(monkeypatch):
    monkeypatch.setattr(config, "FREE_VALUE", True)
    t = lambda plan, auto=False: types.SimpleNamespace(plan=plan, auto=auto)
    assert value.applies_free({"id": 1}, t("free")) and value.applies_free({"id": 1}, t("lapsed_plan"))
    assert not value.applies_free({"id": 1}, t("four_week_plan"))
    assert not value.applies_free({"id": 1}, t("free", True))
    assert not value.applies_free({"id": 1}, None)


def test_preview_id_gets_three_questions(monkeypatch):
    monkeypatch.setattr(config, "FREE_VALUE_PREVIEW_IDS", frozenset({42}))
    monkeypatch.setattr(config, "ASSISTANT_FREE_QUESTIONS", 0)
    assert free_trial.limit(42) == 3 and free_trial.limit(43) == 0


def test_model_sentences_with_price_rank_or_pointer_are_dropped():
    bad = ["It costs about $31,000.", "Expect thirty thousand dollars.", "It is one of the cheaper options.",
           "It is very popular.", "Open the pricing PDF to see more.", "It is a great value.", "The rental is 11500.",
           "Yes, it is over 20k.", "Use Discovery to find more."]
    for s in bad:
        assert value.clean_model(s, [200, 120]) == [], s
    assert value.clean_model("It seats up to 200, so your 120 guests fit.", [200, 120]) == ["It seats up to 200, so your 120 guests fit."]


def test_compare_lines_have_no_amount():
    f = {"name": "A", "seats": 200, "catering": "you can bring an outside caterer", "outdoor_ceremony": True,
         "town": "Brooklyn", "state": "New York", "style": "Waterfront, Tented", "covers": ["food and drink", "the rental"]}
    out = value.compare_lines([f, dict(f, name="B", seats=None)])
    assert out.count("Prices are in Forever.") == 2 and "$" not in out and not free_mode.has_amount(out)


def test_price_questions():
    for q in ("roughly how much?", "is it over 20k?", "which is cheaper?", "what's the minimum?",
              "is it more than ten thousand, yes or no?", "which is the best value?"):
        assert value.PRICE_Q.search(q), q


def test_nudge_at_most_once():
    cards = [{"name": "A"}, {"name": "B"}]
    first = value.nudge("Here.", "compare them", cards, [])
    assert value.NUDGE_SAVE in first
    assert value.nudge("Here.", "compare them", cards, [{"role": "assistant", "text": first}]) == "Here."
    assert value.nudge("Here.", "compare them", [], []) == "Here."


def test_page_fields_ignored_when_off():
    value.set_page({"id": 1}, "venue", "V1", ["V1", "V2"])
    assert value.page() == {}


def test_guard_marks_drop_a_sentence_and_wrong_marks_are_ignored(monkeypatch):
    plant, date = "It is money well spent.", "Fridays are often cheaper."
    text = "Dobbin St seats up to 200 guests with a rooftop terrace and a courtyard. %s %s" % (plant, date)
    monkeypatch.setattr(guard_model, "mark", lambda s, d="": ({plant: "verdict", date: "verdict"},
                                                             {"ms": 1, "cost_usd": 0, "ok": True}))
    full_answers.GUARD.set(True)
    try:
        out = full_answers.finish(text, "full")
    finally:
        full_answers.GUARD.set(False)
    assert plant not in out and date in out


def test_guard_failure_is_todays_word_list(monkeypatch):
    def boom(payload):
        raise TimeoutError()
    monkeypatch.setattr(guard_model, "_call", boom)
    marked, stats = guard_model.mark(["A sentence."])
    assert marked is None and not stats["ok"]


def test_only_positive_records_are_stated():
    blank = [{"outdoor_ceremony": False, "catering": "", "included_in_rental": []}]
    for s in ("There's no outdoor ceremony space.", "You can bring an outside caterer.", "Its rental covers food and drink.",
              "The package includes a ceremony.", "The spaces are all indoors."):
        assert not value.supported(s, blank), s
    assert value.supported("I don't have anything on an outdoor ceremony space.", blank)
    assert value.supported("Catering is in-house, with no outside caterer.", [{"catering": "catering is in-house (no outside caterer)"}])


def test_a_name_is_taken_only_in_full(monkeypatch):
    rows = [{"vendor_id": "1", "name": "Bowery Barn", "state": "Wisconsin"}, {"vendor_id": "2", "name": "Bowery Hotel", "state": "New York"},
            {"vendor_id": "3", "name": "Sunset Ranch", "state": "Hawaii"}, {"vendor_id": "4", "name": "Knotting Hills", "state": "Missouri"}]
    monkeypatch.setattr(value, "_search", lambda token, term: rows)
    ids = lambda q, states=(): [c["vendor_id"] for c in value.find_named("", q, states=states)]
    assert ids("how much is The Bowery Hotel?") == ["2"]
    assert ids("can we do a sunset ceremony?") == [] and ids("what does Knotting Hill Place cost?") == []
    assert ids("how much is Bowery Hotel", ["Texas"]) == ["2"]     # the only one of that name: location never rules it out


def test_the_guard_takes_out_the_judgement_and_nothing_else():
    assert full_answers.unjudge("The $146,430 total is eye-watering.") == "The total is $146,430."
    assert full_answers.unjudge("The total is $167,860, priced at its 250-guest minimum.") == "The total is $167,860, priced at its 250-guest minimum."
    assert full_answers.unjudge("That includes an eye-watering $12,000 rental and tax is extra.") == "That includes a $12,000 rental and tax is extra."


def test_blank_fields_are_never_findings():
    blank = [{"Additional_Fees": "Not listed", "FB_Spend_Min_Type": "Not listed", "Months__Highest_Pricing": "Not listed",
              "Outside_Ceremony_Space": "N/A", "Guest_Min_Highest_Sat": 0}]
    assert value.findings("A", "", blank) == []
    assert value.pick_fact("how much?", [{"name": "A", "findings": [], "seats": 200}], 120) == ("", "")

def test_a_tapped_prompt_is_answered_like_typed_only_with_the_page_switch(monkeypatch):
    import app
    user = {"id": 7, "forever_access_purchased": True}
    monkeypatch.setattr(config, "FULL_ANSWERS", True)
    full_answers.ENTRY.set("starter")
    msgs = [{"role": "user", "content": "What does it include?"}]
    assert app._answer_shape("refine", user, msgs, True, True) == ""
    monkeypatch.setattr(config, "PAGE_SURFACE", True)
    assert app._answer_shape("refine", user, msgs, True, True) == "short"
    full_answers.ENTRY.set(None)


def test_named_beats_compare_beats_page_and_old_compare_is_dropped(monkeypatch):
    monkeypatch.setattr(config, "PAGE_SURFACE", True)
    monkeypatch.setattr(value, "card_for", lambda v: {"vendor_id": v, "name": v})
    value.set_page({"id": 1}, "venue", "V3", ["V1", "V2"])
    assert value.page_cards([{"vendor_id": "V9"}]) == ([], "")
    assert value.page_cards([])[1] == "compare"                                    # compare open now
    value.settle([{"role": "assistant", "cards": [{"vendor_id": "V1"}, {"vendor_id": "V2"}]}])
    cards, kind = value.page_cards([])
    assert kind == "venue" and cards[0]["vendor_id"] == "V3"                        # the old pair is dropped
    value.set_page({"id": 1}, "", "", [])


def test_amounts_without_a_dollar_sign():
    for s in ("4.5k", "Saturdays: 9500", "ninety-five hundred on Saturdays", "4,500 for the room", "95pp"):
        assert value.amount_like(s), s
    for s in ("It seats up to 200.", "The newest is for 2027.", "Built in 1920 with 22 ft ceilings."):
        assert not value.amount_like(s), s


def test_finding_comes_from_the_document_and_holds_no_amount():
    found = value.findings("A", "Loft space. In-house bar service is required. Rental from 9500 is required.",
                           [{"Additional_Fees": "Day of Coordinator", "Pricing_Year": "2027", "Guest_Min_Highest_Sat": 80}])
    text = " ".join(s for _, s in found)
    assert "bar service is required" in text and "Day of Coordinator" in text and "80 guests" in text and "9500" not in text
    assert value.pick_finding("how small can we go, guests?", found).count("80 guests") == 1


def test_a_permitted_caterer_is_not_a_limit():
    assert not value.limits_cater("In-house bar service required but outside catering permitted.")
    assert value.limits_cater("Required use of two approved caterers.") and value.limits_cater("Elegant rooms with in-house catering.")
