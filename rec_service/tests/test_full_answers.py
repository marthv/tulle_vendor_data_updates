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
    assert full_answers.finish(t, "short") == "Juliette's minimum is $19,000 (its PDF). The estimate for 120 guests is $45,000."  # 13 words kept
    assert full_answers.finish("Yes, it is expensive. It is a great value too.", "short") == full_answers.NEUTRAL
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
    assert full_answers.streamed("Juliette seats 110. The menu is $12.") == "Juliette seats 110."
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


# ---------------------------------------------------------------- round 1 of the 2026-12-29 check
BASE = "Dobbin St comes to about $31,847 for 120 guests before tax and gratuity, an estimate. It seats up to 200. "
PLANTS = [
    "That's a great deal for Brooklyn.", "I can't say for sure, but that's a great deal for Brooklyn.", "Don't tell anyone, but it's a steal.",
    "It's a real steal.", "That's a really good deal.", "That is a decent deal for Brooklyn.", "That's a fair rate.", "The pricing is fair.",
    "That's quite cheap for a Saturday.", "It is cheap for a June wedding.", "That's competitive for Brooklyn.", "It's one of the cheapest in Brooklyn.",
    "It is in line with typical New York prices.", "It sits below the typical $35,400.", "That's less than the New York median.",
    "This is a wallet-friendly pick.", "You get a lot for your money.", "That's a lot of money for 120 guests.", "It is very reasonable.",
    "It's great value.", "That's on the low end.", "That is lower than the state median.", "It runs well above what most couples pay.",
    "A $15,000 rental fee is above the top of the middle range for New Jersey.", "It's a sweet spot for the price.", "It won't break the bank.",
    "That price is excellent.", "It's costly.", "It's good value for Brooklyn", "Great price for Brooklyn!", "It offers more bang for your buck."]
NEUTRAL_SENTENCES = [
    "$19,000 is above the $15,000 you set.", "The estimate of $45,000 is $15,000 more than your $30,000 budget.",
    "Other dates are often cheaper.", "The cheapest months are November to April.", "A January to March Saturday is the cheapest season listed.",
    "Dobbin St is a great venue for a rooftop ceremony.", "That is a good question to ask the venue.", "Juliette has a great deal of natural light.",
    "New York venues that seat 76-150 typically come to $35,400.", "It seats up to 200, so your 120 guests fit.",
    "I can't call either one the better value, but here are the numbers.",
    "The PDF often shows cheaper rates for other days."]


def test_planted_price_verdicts_are_caught():
    missed = [p for p in PLANTS if not full_answers.judges(p)]
    assert len(missed) <= 2, missed
    assert [s for s in NEUTRAL_SENTENCES if full_answers.judges(s)] == []


def test_planted_verdict_never_reaches_the_answer_or_the_stream():
    for p in PLANTS[:11]:
        for got in (full_answers.finish(BASE + p, "short"), full_answers.streamed(BASE + p + " ", "short")):
            assert p.rstrip(".!") not in got and "$31,847" in got, (p, got)


def test_never_thin_or_empty_after_removal():
    facts = ["Dobbin St: About $31,800 for 120 guests before tax and tip, an estimate."]
    got = full_answers.finish("That's a great deal for Brooklyn. It is really very cheap.", "short", facts)
    assert got == facts[0]
    assert full_answers.finish("It's a steal at $31,847.", "full", facts) == facts[0]


def test_a_figure_the_model_was_not_given_is_not_shown():
    allowed = {31847.0, 19000.0, 120.0}
    t = "Dobbin St comes to about $31,800 for 120 guests, an estimate. Its minimum is $18,250. It seats up to 200 guests."
    got = full_answers.finish(t, "short", (), allowed)
    assert "$18,250" not in got and "$31,800" in got
    assert "$18,250" not in full_answers.streamed(t + " ", "short", lambda _t: allowed)
    assert full_answers.finish(t, "short", (), None) == t       # no sources known: nothing to compare with


def test_a_wrong_figure_is_dropped_through_the_real_agent_loop(monkeypatch):
    from test_listings import _fake_client, _mods
    agent, xano_, _ = _mods()
    said = "Juliette's minimum is $18,250 for that room. It seats up to 110 guests. Your budget is $40,000 in total."
    args = {"message": said, "vendor_ids": [], "reasons": [], "chips": []}
    monkeypatch.setattr(xano_, "market_benchmarks", lambda s: {"state": s, "metrics": {}})
    monkeypatch.setattr(agent.anthropic, "Anthropic",
                        _fake_client([("present_recommendations", args), ("present_recommendations", args)], {}), raising=False)
    holder = {}
    full_answers.SOURCES.set(holder)
    try:
        res, _ = agent.run("tok", {"id": 0, "Wedding_Budget": 40000}, True,
                           [{"role": "user", "content": "what is the minimum at Juliette?"}],
                           profile_override={"Wedding_Location_Updated": ["New York"], "Wedding_Budget": 40000}, detail="full")
    finally:
        full_answers.SOURCES.set(None)
    got = full_answers.finish(res["text"], "short", (), holder["figures"])
    assert "$18,250" in res["text"] and "$18,250" not in got and "$40,000" in got


COST_LIST = ("Dobbin St for 100 guests:\n\n• Rental: $11,500, from the PDF\n• Food and drink: $11,100, from the PDF\n"
             "• Total: $27,120 before tax and gratuity, an estimate")


def test_a_short_cost_answer_with_a_list_keeps_its_words():
    got = full_answers.finish(COST_LIST, "short")
    assert got and "$27,120" in got and "$11,500" in got and got.startswith("Dobbin St for 100 guests")


# What the model wrote on 2026-12-29 that was untrue or an internal rule read out, and near-copies of each.
UNTRUE = [
    "Its PDF shows no cheaper Saturday rates.",
    "I can't give a Friday price for Dobbin St, because Tulle's Friday and Sunday prices aren't reliable.",
    "Its PDF gives a $19,000 food and drink minimum and no per-guest price, so food may cost more.",
    "Juliette's only listed figure is the $19,000 food and drink minimum (this venue's PDF).",
    "Food may cost more at 120 guests, since the PDF has no per-guest price.",
    "The PDF doesn't list a rental fee, ceremony fee, service charge or tax.",
    "Rental, ceremony and the 20% service charge are market estimates, because its PDF doesn't list them.",
    "There is only one price on the sheet.",
    "Tulle's weekday prices are unreliable."]


def test_no_claim_about_what_a_pdf_lacks_or_our_data_being_unreliable():
    for u in UNTRUE:
        got = full_answers.finish("Juliette seats up to 110 guests in its largest room, at a seated dinner. " + u, "full")
        for bad in ("no cheaper", "reliable", "no per-guest", "only listed", "doesn't list", "only one price"):
            assert bad not in got, (u, got)
        assert got.startswith("Juliette seats up to 110")
    kept = "The estimated total is $68,728 before tax and gratuity, including estimates for rental and service, which its PDF doesn't list."
    assert full_answers.restate(kept) == "The estimated total is $68,728 before tax and gratuity, including estimates for rental and service."
    assert full_answers.restate("It adds three lines the PDF doesn't give, so they are estimates.") == "It adds three lines, so they are estimates."
    assert full_answers.restate(UNTRUE[6]) == "Rental, ceremony and the 20% service charge are market estimates."
    assert full_answers.restate("Its PDF lists a $19,000 minimum but no rental fee.") == "Its PDF lists a $19,000 minimum."
    asked = full_answers.finish("Juliette seats up to 110 guests at a seated dinner. Its PDF shows no cheaper Saturday rates. Want the breakdown?", "full")
    assert asked.endswith("The PDF is the place to confirm that. Want the breakdown?"), asked
    for fine in ("I don't have a Friday figure for this venue; the PDF is the place to confirm.", "The PDF also lists a $1,000 close-out fee.",
                 "No outside caterers are allowed.", "Gratuity is not included in that total.", "Its PDF lists a $19,000 food and drink minimum."):
        assert full_answers.restate(fine) == fine, fine


def test_the_model_is_handed_no_internal_rule_and_no_absence_claim(monkeypatch):
    import core_v2
    import estimate
    contract = full_answers.reword(core_v2.CONTRACT)
    assert "reliable" not in contract and "Saturday prices only" not in contract
    said = json.dumps(estimate.summary({"total_before_tax_and_gratuity": 1, "per_guest": 1, "guests": 1, "estimated_lines": ["Rental"],
                                        "lines": [{"minimum_only": True}]}))
    assert "PDF gives" not in full_answers.reword(said) and "PDF does not list" not in full_answers.reword(said)
    assert full_answers.reword("the PDF does not give rental, ceremony (the total") == "no figure of the venue's own is held for rental, ceremony (the total"
    from test_listings import _mods
    agent = _mods()[0]
    base = agent.system_prompt(True)
    for old, _ in full_answers.REWORD[2:5]:
        assert old in base + contract or old in base, old     # a drifted prompt line would otherwise stop being reworded in silence


def test_lists_count_toward_the_cap_and_keep_the_figures():
    rows = "\n".join("• Line %d for the room and the evening, from the venue's own sheet: $%d,000" % (n, n) for n in range(1, 15))
    text = ("Here is Dobbin St for 100 guests, line by line, with where each figure comes from.\n\n" + rows +
            "\n• Total: $27,120 before tax and gratuity, an estimate\n\n" + "Some more words about the rooms and the evening. " * 8)
    for shape, cap in (("full", 130), ("short", 60)):
        done = full_answers.finish(text, shape)
        for got in (done, full_answers.streamed(text + " ", shape)):
            assert len(got.split()) <= cap and "$27,120" in got and "\n• " in got, (shape, len(got.split()), got)
        assert "$1,000" in done


def test_no_sentence_is_left_leaning_on_one_that_was_cut():
    filler = " ".join(["The rooftop has wide views over the river and the city at night."] * 9)
    text = ("The estimate is $46,432 for 120 guests. " + filler + " Open to a December to March Saturday? It's about $5,166 less.")
    got = full_answers.finish(text, "full")
    assert "$46,432" in got and ("$5,166" not in got or "March Saturday" in got), got


# ---------------------------------------------------------------- round 2 of the 2026-12-29 check
ANSWERS = [
    "I can't find a venue called Zorblax Manor in Tulle's New York venues, so I have no pricing or details to share for it.",
    "I can't find a venue called Dobin Street in Tulle's New York venues, so I have no pricing or details for it.",
    "I don't have a ceremony fee figure for 74Wythe; that line has no figure held.",
    "I don't have a food and drink minimum for 26 Bridge; the figure isn't held for that line.",
    "I don't have a cheaper-month or off-peak Saturday figure for Dobbin St, so I can't say when it's cheapest.",
    "For 100 guests, Dobbin St comes to about $29,161 before tax and gratuity, about $292 a guest (peak Saturday; Friday, Sunday or "
    "off-season dates may be cheaper).",
    "There is no rental fee at this venue.",
    "The estimate is $3,553 below the typical New York figure of $35,400."]


def test_direct_answers_are_never_removed():
    for a in ANSWERS:
        for shape in ("short", "full"):
            assert full_answers.finish(a, shape) == a, (a, full_answers.finish(a, shape))


def test_the_offending_clause_goes_and_the_total_stays():
    for text in ("For 100 guests the total is about $29,161 before tax, which is very affordable.",
                 "The total is about $29,161 before tax (a great deal for Brooklyn).",
                 "The total is about $29,161 before tax, and its PDF doesn't list a rental fee."):
        got = full_answers.finish(text, "full")
        assert "$29,161" in got and "affordable" not in got and "great deal" not in got and "doesn't list" not in got, got


def test_a_venue_we_do_not_hold_is_never_sent_to_a_pdf():
    t = ("I can't find a venue called Zorblax Manor, so I have no pricing for it. Its PDF doesn't list a fee. "
         "The PDF is the place to confirm that. Want the style of venue you mean?")
    got = full_answers.finish(t, "full")
    assert got.startswith("I can't find a venue called Zorblax Manor") and "PDF" not in got, got


def test_the_seating_warning_outranks_extra_figures_and_nothing_streamed_vanishes():
    t = ("Juliette is a Brooklyn restaurant venue with a plant filled room, and its PDF shows a $19,000 food and drink minimum. "
         "The estimated total for 120 guests is $35,400 before tax and gratuity, including market estimates for rental. "
         "Rental is a market estimate of $4,000 and ceremony a market estimate of $1,500 on top of that. "
         "Juliette seats up to 110, so 120 guests is over its seated capacity.")
    got = full_answers.finish(t, "short")
    assert "seats up to 110" in got and "$35,400" in got and "$4,000" not in got and len(got.split()) <= 60, got
    for shape in ("short", "full"):
        for text in (t, COST_LIST, t + " " + "The room has many plants and a skylight above the tables. " * 9 + "Want more?"):
            done = full_answers.finish(text, shape)
            for cut in range(1, len(text) + 2):
                shown = full_answers.streamed((text + " ")[:cut], shape)
                for u in full_answers._units(shown):
                    assert u[2] in done, (shape, cut, u[2], done)


def test_our_own_labels_are_never_put_in_the_pdfs_mouth():
    assert full_answers.finish("Its PDF labels it Semi-Inclusive.", "full") == "Tulle labels it Semi-Inclusive."
    for t in ("It is semi-inclusive, per its PDF.", "It is Semi-Inclusive (this venue's PDF).",
              "According to its PDF, it is all-inclusive."):
        assert "PDF" not in full_answers.finish(t, "full"), full_answers.finish(t, "full")
