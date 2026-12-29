"""REC_FULL_ANSWERS (owner 2026-12-29): short by default, fuller when asked, price never judged, off by default."""
import json
import os

import config
import full_answers
import progress
import xano

LIST = json.load(open(os.path.join(os.path.dirname(__file__), "..", "evals", "full_answers_questions.json"), encoding="utf-8"))["questions"]


def test_off_by_default():
    assert config.FULL_ANSWERS is False or os.environ.get("REC_FULL_ANSWERS") == "1"
    assert full_answers.block() == ""


def test_preview_list_turns_it_on_for_those_accounts_only(monkeypatch):
    monkeypatch.setattr(config, "FULL_ANSWERS", False)
    monkeypatch.setattr(config, "FIRST_WORDS", False)
    monkeypatch.setattr(config, "FULL_ANSWERS_PREVIEW_IDS", frozenset(), raising=False)
    assert not full_answers.on_for({"id": 7}) and not full_answers.first_words_for({"id": 7})
    monkeypatch.setattr(config, "FULL_ANSWERS_PREVIEW_IDS", config._int_set(" 7, x,"), raising=False)
    monkeypatch.setattr(config, "FIRST_WORDS_PREVIEW_IDS", config._int_set("9"), raising=False)
    assert full_answers.on_for({"id": 7}) and full_answers.on_for({"id": "7"}) and not full_answers.on_for({"id": 8})
    assert not full_answers.on_for(None) and not full_answers.on_for({})
    assert full_answers.first_words_for({"id": 9}) and not full_answers.first_words_for({"id": 7})
    monkeypatch.setattr(config, "FULL_ANSWERS", True)
    assert full_answers.on_for({"id": 8})


def test_shape_rule_on_the_replay_list():
    got = [(x["q"], x["expect"], full_answers.shape_for(x["q"], "typed")) for x in LIST]
    assert len(got) >= 30
    misses = [g for g in got if g[1] != g[2]]
    # the known misses, listed so a change to the rule shows up: asks for detail in words the rule does not hold
    assert sorted(m[0] for m in misses) == ["how does Dobbin St work for a wedding", "what should I know about Dobbin St"]


def test_tapped_starts_and_other_routes_keep_todays_form():
    assert full_answers.shape_for("Which venues fit our guest count and area?", "starter") == ""
    assert full_answers.shape_for("tell me more", "chip") == "full"
    assert full_answers.shape_for("tell me about Juliette", None) == ""


def test_price_judging_words():
    bad = ["It is on the expensive side.", "That is a good value.", "It sits at the higher end for California.",
           "Juliette comes out around the middle of the New York range.", "Its rental is above average for the state.",
           "This is pretty affordable.", "It is a mid-range choice.", "That is a great deal.", "Dobbin St is cheaper.",
           "It costs more than most Brooklyn venues.", "The fee is very high."]
    ok = ["The rental is $12,500 on a peak-season Saturday.", "Other dates are often cheaper.", "The cheapest months are November to April.",
          "New York venues that seat 76-150 typically come to $35,400.", "I can't say whether it is expensive without your budget.",
          "Juliette seats up to 110, so 120 guests is over its capacity.", "It has a high ceiling and lower terrace.",
          "The middle half runs $23,400 to $57,400."]
    assert [s for s in bad if not full_answers.judges(s)] == []
    assert [s for s in ok if full_answers.judges(s)] == []


def test_judging_sentence_is_removed_and_fallback():
    t = "Juliette's minimum is $19,000 (its PDF). That is expensive. The estimate for 120 guests is $45,000."
    assert full_answers.finish(t, "short") == "Juliette's minimum is $19,000 (its PDF). The estimate for 120 guests is $45,000."
    assert full_answers.finish("Yes, it is expensive. It is a great value too.", "short") is None
    assert full_answers.finish("- Rental: $1\n- Food: $2", "short") is None
    listed = "Here is Dobbin St for 120 guests.\n\n• Rental: $11,500, from the PDF\n• Food and drink: $13,320, from the PDF\nThat is a great deal."
    assert full_answers.finish(listed, "full") == listed.replace("\nThat is a great deal.", "")
    assert full_answers.finish("", "full") is None and full_answers.finish("Hello there friend.", "") is None


def test_short_cut_keeps_opening_estimate_label_and_whole_sentences():
    t = ("Juliette seats up to 110 guests at a seated dinner in its largest room. " + "The room has many plants and a skylight above the tables. " * 4
         + "The total of $45,000 is a Tulle estimate before tax. Want the line-by-line cost?")
    out = full_answers.finish(t, "short")
    assert out.startswith("Juliette seats up to 110") and "estimate" in out and len(out.split()) <= full_answers.SHORT_MAX
    assert out.endswith((".", "?"))


def test_full_has_at_most_three_paragraphs_and_the_word_cap():
    t = "\n\n".join(["This paragraph has exactly eight words in it."] * 6)
    out = full_answers.finish(t, "full")
    assert out.count("\n\n") == 2
    long = "\n\n".join(["Ten words are in this sentence to fill the space." * 1] * 30)
    assert len(full_answers.finish(long, "full").split()) <= full_answers.FULL_MAX


def test_streamed_words_are_whole_sentences_that_pass():
    assert full_answers.streamed("Juliette seats 110. It is very expensive. The estim") == "Juliette seats 110."
    assert full_answers.streamed("Juliette sea") == ""


def test_progress_carries_full_only_when_asked():
    progress.reset()
    t = progress.start("abc12345", 7)
    t.text("It is pricey. x")
    assert "full" not in progress.get("abc12345", 7)
    t.full_answer(full_answers.streamed)
    t.text("Seats 110. It is very expensive. ")
    got = progress.get("abc12345", 7)
    assert got["full"] is True and got["text"] == "Seats 110."


def test_reopened_mark_is_never_a_card():
    turn = xano.parse_message_row({"id": 1, "role": "assistant", "content": "x", "cards": [{"meta": "full", "shape": "full"}], "chips": []})
    assert turn["full_answer"] is True and turn["cards"] == []
