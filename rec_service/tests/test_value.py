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
