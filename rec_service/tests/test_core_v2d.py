"""REC_CORE_V2 fix round (2026-12-12): the reviewer's planted cases (ASSISTANT_V2_FINISH_QA.md) for site help, card ranges, the paragraph
splitter, chips vs the closing question, the international line and the flag-off guarantee. No network, no model."""
import types

import pytest

import config
import core_v2c as c

# ------------------------------------------------------------------ site help: ordinary venue / price questions must NOT fire
VENUE_NEGATIVES = [
    # the reviewer's 9
    "Where can I find a barn venue near Austin for 100 guests?", "where do I find cheap venues in philly",
    "I'm confused about the service charge at the Beekman", "How does it work with the food minimum?",
    "I can't see the price for The Beekman", "We just paid the venue deposit but still need a caterer",
    "I'm stuck between two venues, help", "How does this work if we have 150 guests?", "where do I go from here with my budget?",
    # twenty more
    "Where can I find a photographer near Boston?", "Where can I get married in Tuscany on a small budget?",
    "how do I know if the Beekman is worth it", "How does the service charge work at Crystal Springs?",
    "I'm lost on which venue to pick between Morven and the Boathouse", "I'm confused about whether to book a Friday or a Saturday",
    "stuck on a florist, any ideas near Dallas?", "Can I see the price for a Saturday in June at The Bayview?",
    "I can't decide between two caterers", "we paid a deposit but the venue still has not sent a contract",
    "How do I find a venue that includes catering?", "where do we find affordable venues under $30,000",
    "How does the food minimum work at Leonard's Palazzo?", "Can you help me pick a venue for 120 guests?",
    "how do I use my budget of $40,000 to pick a venue", "what does a venue rental fee usually cover?",
    "I'm stuck with a $20,000 budget, what can we afford?", "Help me find a barn near Nashville", "Where do couples usually find DJs in Chicago?",
    "can't see any venues under 30k in New Jersey", "how does a tasting work at a catering company?",
    "Is the Beekman PDF from 2024?", "What is the cancellation policy for the venue deposit payment?",
]
SITE_POSITIVES = [
    "How do I use this site?", "I'm lost", "how does tulle work", "Where do I find my saved venues?", "Where can I find the pricing PDFs?",
    "I paid but it's still locked", "I just upgraded but still can't see the PDFs", "I can't log in", "How do I contact the Tulle team?",
    "the site is not working", "I'm confused, how does this work", "how do I cancel my plan", "I don't understand how to use this site",
    "where is my budget tracker", "What can this site do?", "help",
]


def test_no_keyword_detector_decides_site_help():
    """12-12 round 2: the keyword detector is gone. The server acts only on the model's own flag, and only on a turn with no venue and no search."""
    import core_v2e as e
    assert not hasattr(c, "is_site_help")
    for q in VENUE_NEGATIVES + SITE_POSITIVES:               # whatever the couple typed, the decision does not read it
        assert e.site_help_applies(False, [], ["present_recommendations"]) is False
    assert e.site_help_applies(True, [], ["present_recommendations"]) is True
    assert e.site_help_applies(True, ["V1"], ["present_recommendations"]) is False        # the model named a venue: ordinary answer
    assert e.site_help_applies(True, [], ["search_venues", "present_recommendations"]) is False     # it searched: ordinary answer
    assert e.site_help_applies("yes", [], []) is False and e.site_help_applies(None, [], []) is False


@pytest.mark.parametrize("model_text", [
    "Open the venue page and tap the pricing PDF button.",                                              # model said nothing about contact
    "Open the PDF button. If it is still broken, reach us at support@tulle.example or use the thumbs-down box under any answer.",
    "Try signing out and back in. You can contact support from the menu.",                               # vague "support", not the route
    "Try refreshing.\n\nWant me to put you in touch with the team?",
])
def test_site_help_reply_always_names_contact_us_and_never_thumbs_down(model_text):
    t = c.finish_site_help(model_text)
    assert "Contact Us" in t and t.endswith(c.SITE_QUESTION)
    assert "thumb" not in t.lower() and "@" not in t
    assert "You can also reach the Tulle team through Contact Us." in t


def test_site_help_reply_is_idempotent_and_override_wins():
    once = c.finish_site_help("Try refreshing.")
    assert c.finish_site_help(once) == once
    t = c.finish_site_help("Try refreshing.", "hello@example.test")
    assert "hello@example.test" in t and "Contact Us" not in t
    assert "Contact Us" in c.site_help_note() and "thumbs-down" in c.site_help_note()      # the note tells the model NOT to mention it
    assert "do not mention" in c.site_help_note().lower()
    for bad in ("You can leave feedback under this answer and the team will get back to you.",
                "Leave feedback below this reply and we will get back to you.",
                "Tap the thumbs down under this answer."):
        out = c.finish_site_help("Try refreshing. " + bad)
        assert "feedback" not in out.lower() and "thumb" not in out.lower() and "Contact Us" in out, bad


# ------------------------------------------------------------------ card ranges: nothing is rewritten any more (round 2); a mismatch is only logged
EST = {"low": 6000, "high": 7000}
CARD_TRAPS = [
    "rental about $6K-$7K; service fee 20-22%; food minimum $20K-$25K",
    "Ceremony fee $1,000-$1,500 on top of rental",
    "Food $85-$120 a head; rental band typical",
    "Food minimum $5K-$7K for 100 guests",
    "Bar package $4K to $6K, rental extra",
    "In-house band $3K-$5K extra",
    "Live band $2,500-$4,000; rental $6K-$7K",
    "Rental $5K-$7K (peak) or $3K-$4K off-peak",
]


@pytest.mark.parametrize("r", CARD_TRAPS)
def test_card_reasons_are_never_changed(r):
    import core_v2e as e
    assert not hasattr(c, "fix_card_ranges")
    e.card_range_mismatches(r, EST)                       # may log; returns a list and never touches r
    assert isinstance(r, str)


def test_card_range_log_flags_only_a_rental_range_that_disagrees():
    import core_v2e as e
    assert e.card_range_mismatches("rental about $5K-$7K band", EST) == [{"range": "$5K-$7K", "band": [6000, 7000]}]
    assert e.card_range_mismatches("In-house band $3K-$5K extra", EST) == []
    assert e.card_range_mismatches("Food minimum $5K-$7K for 100 guests", EST) == []


# ------------------------------------------------------------------ paragraph splitter
ABBREV_PARAS = [
    "Prices start at about $1K-$2K, and St. Ive's food and drink runs below the Georgia average. The rental is $6K. Tax is 8.875%. Plan for tips.",
    "We toured Mt. Hood Lodge for about $1.5K a day. The price is firm. Dr. Smith's venue is cheaper. Inc. fees apply. Ask them.",
    "Doors open at 5 p.m. and the reception ends at 11 p.m. The bar closes at 10 p.m. Buffet is $85 a head. Add 20% service.",
    "J. K. Rowling's old estate is in Edinburgh. It seats 120. Rental is $7,500. Food is $90 a head. Ask about U.S. dollars.",
]


@pytest.mark.parametrize("par", ABBREV_PARAS)
def test_splitter_never_cuts_at_abbreviations_initials_times_or_decimals(par):
    out = c.shape_paragraphs(par, "phone")
    assert " ".join(out.split()) == " ".join(par.split())                       # nothing dropped, nothing reworded
    for chunk in out.split("\n\n"):
        assert chunk[0].isupper() or chunk[0] in "$\"(0123456789", chunk
        assert not chunk.rstrip().endswith(("St.", "Mt.", "Dr.", "Inc.", "a.m.", "p.m.", " J.", " U.S."))
    flat = out.replace("\n\n", "|")
    for ab in ("St.", "Mt.", "Dr.", "Inc.", "a.m.", "p.m.", "J.", "U.S."):
        assert ab + "|" not in flat, (ab, flat)


def test_splitter_keeps_every_number_and_caveat_and_leaves_an_uncuttable_paragraph_alone():
    par = "A costs $5,000. B costs $6,000. C costs $7,000. D costs $8,000 before tax. E is only an estimate. Ask first."
    out = c.shape_paragraphs(par, "phone")
    for must in ("$5,000", "$6,000", "$7,000", "$8,000", "before tax", "only an estimate"):
        assert must in out
    one_sentence = "Tour at 5 p.m. Tour at 6 p.m. Tour at 7 p.m. Tour at 8 p.m. and 9 p.m. Tour at 10 p.m. Ask first."
    assert c.shape_paragraphs(one_sentence, "phone") == one_sentence               # every full stop is inside a time: nothing to cut
    long_one = "It is $6,000 for the rental, and $85 a head for food, and 20% service, and 8.875% tax, so ask for the total before you book."
    assert c.shape_paragraphs(long_one, "phone") == long_one


def test_apply_text_v2_keeps_a_refusal_sentence_that_carries_a_number_or_a_caveat():
    out = c.apply_text_v2("Near St. Ive's it is $90 a head. I can't give exact prices. I can't confirm the cost of the bar, which is typically extra. Ask them.")
    assert "can't give exact prices" not in out                                      # a flat refusal that is NOT the first sentence is still dropped
    assert "typically extra" in out and "$90 a head" in out and "St. Ive's" in out
    # round 3: when the refusal is the FIRST sentence the final guard keeps the reply as the model wrote it
    first = c.apply_text_v2("I can't give exact prices. I can't confirm the cost of the bar, which is typically extra. Near St. Ive's it is $90 a head.")
    assert first.startswith("I can't give exact prices.") and "$90 a head" in first


# ------------------------------------------------------------------ chips match the TYPE of the closing question
PLANTED = [   # (closing question, bad chip, reply text that holds the question)
    ("How many guests are you expecting?", "Show venues under $5,000"),
    ("How many guests are you expecting?", "Any venues with a lake?"),
    ("How many guests are you expecting?", "Around $30,000"),
    ("What month are you thinking of?", "Show decor ideas"),
    ("What month are you thinking of?", "Compare the market rates"),
    ("What month are you thinking of?", "Around 100"),
    ("Which city or area do you want to be closest to?", "Around $30,000"),
    ("Which city or area do you want to be closest to?", "In the cost breakdown"),
    ("What is your budget?", "Venues for 2027"),
    ("What is your budget?", "About 100 guests"),
    ("Want to compare Leonard's Palazzo and Antun's?", "Compare Leonard's Palazzo with The Bayview cost"),
    ("Want to compare Leonard's Palazzo and Antun's?", "No"),
    ("Want to compare these two venues?", "Show decor ideas"),
]


@pytest.mark.parametrize("q,chip", PLANTED)
def test_a_planted_wrong_chip_is_dropped(q, chip):
    text = "Leonard's Palazzo and Antun's are close. " + q
    assert not c.answers_question(chip, q, text=text), (q, chip)
    chips, ids = c.chips_for_question(text, [chip])
    assert chip not in chips, (q, chip, chips)


def test_there_are_thirteen_planted_cases():
    assert len(PLANTED) == 13


@pytest.mark.parametrize("q,chip,ok", [
    ("How many guests are you expecting?", "About 100", True), ("How many guests are you expecting?", "Not sure yet", True),
    ("How many guests are you expecting?", "50-100 guests", True),
    ("What is your budget?", "Around $40,000", True), ("What is your budget?", "Under $30K", True), ("What is your budget?", "Not sure yet", True),
    ("What month are you thinking of?", "June", True), ("What month are you thinking of?", "Spring or summer", True),
    ("What month are you thinking of?", "Not sure yet", True), ("What month are you thinking of?", "Dec", True),
    ("Which city or area do you want to be closest to?", "Near Miami", True), ("Which city or area do you want to be closest to?", "Anywhere is fine", True),
    ("Want to compare these two venues?", "Yes, please", True), ("Want to compare these two venues?", "Compare these venues", True),
])
def test_the_natural_answer_to_each_kind_is_kept(q, chip, ok):
    assert c.answers_question(chip, q, text="Leonard's Palazzo and Antun's. " + q) is ok


def test_a_chip_never_names_a_venue_the_reply_did_not_mention():
    text = "Leonard's Palazzo and Antun's are close in price. Want to compare Leonard's Palazzo and Antun's?"
    chips, _ = c.chips_for_question(text, ["Compare Leonard's Palazzo with The Bayview cost", "Compare Leonard's Palazzo and Antun's"])
    assert chips == ["Compare Leonard's Palazzo and Antun's"]
    # a server step about a venue the reply never named (5540): not offered as a chip and not used to close the reply
    steps = [{"id": "breakdown", "chip": "Cost breakdown for Old westbury gardens"}]
    t5540 = "Leonard's Palazzo is the closest to your budget. Want to see what a smaller guest count would cost?"
    chips, ids = c.chips_for_question(t5540, ["Cost breakdown for Old westbury gardens"], steps=steps)
    assert all("westbury" not in x.lower() for x in chips)
    assert c.ensure_question("Leonard's Palazzo is closest.", steps) == "Leonard's Palazzo is closest."


def test_a_question_followed_by_one_more_sentence_keeps_its_chips():              # msg 4962
    text = "Several states have options. Which state are you leaning toward? I'll search only there."
    assert c.closing_question(text) == "Which state are you leaning toward?"
    chips, ids = c.chips_for_question(text, ["Texas", "New Jersey", "Show decor ideas"])
    assert chips == ["Texas", "New Jersey"]
    assert c.ensure_question(text, [{"id": "area", "chip": "x"}]) == text           # already has its question: nothing appended


def test_a_bare_no_is_never_a_chip_but_a_no_with_a_path_may_be():
    q = "Want to see these side by side?"
    assert not c.answers_question("No", q) and not c.answers_question("No thanks", q) and not c.answers_question("Not now", q)
    chips, _ = c.chips_for_question("Two venues. " + q, ["No"])
    assert chips == []


def test_a_choice_question_takes_one_of_its_options_not_a_yes():
    q = "Do you want a lakefront venue or a barn venue?"
    assert c.question_kind(q) == "choice"
    assert c.answers_question("A lakefront venue", q) and c.answers_question("A barn venue", q)
    assert not c.answers_question("Yes, please", q) and not c.answers_question("Show decor ideas", q)


# ------------------------------------------------------------------ international line
def test_intl_line_scope_is_the_venue_this_turn_is_about():
    venues = [("Villa Tuscany", "International", "V9"), ("The Beekman", "New York", "V1")]
    q = "Is the Beekman PDF from 2024?"
    assert c.scope_states(q, "", venues) == ["New York"]
    base = "Yes, it is from 2024."
    assert c.add_intl_line(base, q, c.scope_states(q, base, venues)) == base          # earlier Tuscany venue in the chat: not this turn's
    q2 = "Is the Villa Tuscany PDF real or translated?"
    out = c.add_intl_line(base, q2, c.scope_states(q2, base, venues))
    assert "privacy law" in out and "can't tell from my data" in out and "original wording" not in out
    assert c.scope_states("is that pdf real", "The Beekman is about $40K.", venues) == ["New York"]
    assert c.scope_states("is that pdf real", "nothing named", venues) == []


def test_intl_line_says_restated_only_when_THAT_venues_document_row_says_so():
    q = "Is the Villa Tuscany PDF real?"
    row = lambda vid, r: '{"venue": {"vendor_id": "%s", "documents": [{"id": 1, "restated": %s}]}}' % (vid, r)
    assert c.restated_for(['{"documents": [{"id": 1}]}', "not json"], ["V9"]) is None             # field absent: nothing breaks
    assert c.restated_for([row("V9", "false")], ["V9"]) is False
    assert c.restated_for([row("V9", "true")], ["V9"]) is True
    assert c.restated_for([row("V1", "true")], ["V9"]) is None                                     # another venue's document says restated: not this one's
    assert c.restated_for(['{"documents": [{"id": 1, "restated": true}]}'], ["V9"]) is None        # a row with no venue attached counts for nobody
    assert "can't tell" in c.add_intl_line("It is real.", q, ["International"], None)
    t = c.add_intl_line("It is real.", q, ["International"], False)
    assert "has not been restated" in t and "can't tell" not in t
    t = c.add_intl_line("It is real.", q, ["International"], True)
    assert "restated version" in t and "privacy law" in t and "can't tell" not in t
    assert "original wording" not in c.INTL_LINE and "original wording" not in c.INTL_NOTE


# ------------------------------------------------------------------ smaller items
def test_budget_tier_claim_is_dropped_whole_never_rewritten():
    import core_v2f as f
    pos = c.budget_position(10000, 10208, 34026, 57845)
    t = "Okay for an off-peak date. The budget covers the minimalist tier at this venue. Next up is food."
    out, d = f.drop_false_tier_claim(t, pos)
    assert out == "Okay for an off-peak date. Next up is food." and len(d) == 1 and "$10,000" not in out
    out2, d2 = f.drop_false_tier_claim("It is an off-peak date. So your $10,000 only covers the leanest tier. Food is extra.", pos)
    assert "only covers the leanest" not in out2 and out2 == "It is an off-peak date. Food is extra." and len(d2) == 1
    keep = "Your $10,000 does not cover even the leanest tier. Food is extra."                  # the TRUE statement stays
    assert f.drop_false_tier_claim(keep, pos) == (keep, [])
    assert f.drop_false_tier_claim("Nothing to fix here.", pos) == ("Nothing to fix here.", [])
    assert f.drop_false_tier_claim("Your $10,000 covers the leanest tier.", c.budget_position(40000, 10208, 34026, 57845)) == ("Your $10,000 covers the leanest tier.", [])   # budget is above it: nothing is false
    assert not hasattr(c, "fix_budget_tier")


def test_estimated_not_included_sentences_are_dropped_whole_never_rewritten():
    import core_v2e as e
    assert not hasattr(c, "fix_estimated_not_included")
    t, d = e.drop_false_not_included("The ceremony isn't included in this total. It seats 150.", ["Ceremony on site"])
    assert t == "It seats 150." and len(d) == 1
    for w in ("Ceremony fee not listed, so it's left out of the figure.", "Ceremony fee not listed so excluded.", "Ceremony fee not listed, not included.",
              "I left the ceremony out of the total.", "This excludes the ceremony.", "The total of $38,000 does not include the ceremony.",
              "Ceremony costs are not part of the estimate, so budget extra."):
        out, d = e.drop_false_not_included("About $35,000 before tax. " + w + " Ask the venue.", ["Ceremony on site"])
        assert w not in out and "About $35,000 before tax." in out and out.endswith("Ask the venue.") and len(d) == 1, (w, out)


def test_compare_from_chat_does_not_claim_saved_venues(monkeypatch):
    import cost_tools
    fx = types.SimpleNamespace(
        PE_CATEGORIES=("Photography", "Entertainment"), venue_quotes=lambda tok, email: [], saved_vendor_ids=lambda u: [],
        vendor_card=lambda v: {"vendor_id": v, "name": "Venue " + v, "category": "Venue"}, venue_pricing=lambda tok, v, paid: {"cost_inputs": None})
    user = {"id": 7, "email": "a@b.co", "Wedding_Guest_Count": 120, "Wedding_Budget": 60000, "Wedding_Location_Updated": ["Texas"]}
    out = cost_tools.run_tool("compare_venues", {}, "tok", user, access=False, xano=fx, extra_ids=["V1", "V2"])
    assert out["from_chat"] and out["widget"]["saved_venue_count"] == 0


def test_entry_ids_are_not_cut_at_twelve_characters():
    for e in ("after_feedback", "compare_follow_up", "compare_pick"):
        tok = c.set_entry(e, 1, "step:breakdown")
        assert c.ENTRY.get()["entry"] == e
        c.ENTRY.reset(tok)
    import app
    assert app.RefineBody(entry="after_feedback").entry == "after_feedback"


# ------------------------------------------------------------------ flag off: run() reaches none of the new code (a test that CAN fail)
import core_v2e as e2

_HOOKS_C = ["width_note", "site_help_note", "finish_site_help", "asks_about_document", "shape_paragraphs", "ensure_question",
            "chips_for_question", "add_intl_line", "scope_venues", "estimated_lines_in", "closing_question", "question_kind"]
_HOOKS_E = ["drop_feedback_route", "drop_internal_terms", "drop_plan_claims", "drop_false_not_included", "drop_capacity_contradictions",
            "drop_unsupported_figures", "card_range_mismatches", "site_help_applies"]
_MODEL_TEXT = ("First sentence here. Second sentence here. Third sentence here. Fourth sentence here. We toured St. Ive's. "
               "The ceremony fee is not listed so not included. Light-detail bands show rental only. You can leave feedback under this answer and someone will reply within a day.")
_USER_ASK = "How do I use this site? Is the source pdf for the venue real?"


def _drive_run(monkeypatch, core_v2_on, present_args=None, detail="full", user=None, evidence=None, ask=None, access=True, run_kw=None):
    """Run agent.run() with a fake model that answers _MODEL_TEXT; returns (result, context_the_model_saw, hooks_called)."""
    import agent
    import progress
    import xano
    monkeypatch.setattr(config, "CORE_V2", core_v2_on)
    monkeypatch.setattr(xano, "saved_vendor_ids", lambda u: [])
    monkeypatch.setattr(xano, "market_benchmarks", lambda *a, **k: {})
    monkeypatch.setattr(xano, "cached_market_benchmarks", lambda *a, **k: {})
    called, seen_ctx = [], []
    for mod, names in ((c, _HOOKS_C), (e2, _HOOKS_E)):
        for name in names:
            real = getattr(mod, name)

            def spy(*a, _n=name, _r=real, **k):
                called.append(_n)
                return _r(*a, **k)
            monkeypatch.setattr(mod, name, spy)
    args = dict(present_args or {})
    args.setdefault("message", _MODEL_TEXT)
    args.setdefault("vendor_ids", [])

    class Msg:
        def __init__(self):
            self.content, self.model, self.stop_reason = [], "fake", "end_turn"
            self.usage = types.SimpleNamespace(input_tokens=1, output_tokens=1)

    class Runner:
        def __init__(self, tools, **kw):
            seen_ctx.append(kw["messages"][0]["content"])
            self.tools = {(getattr(t, "name", None) or t.__name__): t for t in tools}

        def __iter__(self):
            present = self.tools["present_recommendations"]
            fn = present.call if hasattr(present, "call") else present
            fn(**args)
            if args.get("_twice"):
                pass
            yield Msg()

        def generate_tool_call_response(self):
            return None

    class Client:
        def __init__(self):
            self.beta = types.SimpleNamespace(messages=types.SimpleNamespace(tool_runner=lambda **kw: Runner(**kw)))
    monkeypatch.setattr(agent.anthropic, "Anthropic", Client, raising=False)
    progress.reset()
    token = c.WIDTH.set("phone")
    try:
        res, usage = agent.run("tok", user or {"id": 1, "Wedding_Location_Updated": ["Texas"], "Wedding_Guest_Count": 100}, access,
                               [{"role": "user", "content": ask or _USER_ASK}], detail=detail, **(run_kw or {}), progress=progress.start("r-flagoff-%s" % core_v2_on, 1))
    finally:
        c.WIDTH.reset(token)
    return res, seen_ctx[0], called


def test_flag_off_run_reaches_no_new_note_and_no_new_post_processor(monkeypatch):
    res, ctx, called = _drive_run(monkeypatch, False)
    for marker in ("SCREEN:", "SITE HELP", "INTERNATIONAL PDFs", "ESTIMATED", "PLAIN WORDS"):
        assert marker not in ctx, marker
    assert called == [], called                                         # not one core_v2c / core_v2e function was even called
    assert "chip_ids" not in res and "closing_kind" not in res
    assert "Contact Us" not in res["text"] and "privacy law" not in res["text"]
    assert "ceremony fee is not listed so not included" in res["text"]  # nothing was dropped
    assert "Light-detail bands show rental only" in res["text"] and "leave feedback under this answer" in res["text"]


def test_the_same_run_with_the_flag_on_does_call_them_so_the_test_above_can_fail(monkeypatch):
    res, ctx, called = _drive_run(monkeypatch, True)
    assert "SCREEN:" in ctx and "SITE HELP FLAG" in ctx and "INTERNATIONAL PDFs" in ctx and "PLAIN WORDS" in ctx
    for must in ("width_note", "site_help_note", "asks_about_document", "add_intl_line", "shape_paragraphs", "drop_internal_terms", "drop_feedback_route",
                 "site_help_applies"):
        assert must in called, must
    assert "chip_ids" in res
    assert "Light-detail" not in res["text"] and "feedback under this answer" not in res["text"]       # the two sentences were dropped
    assert "Contact Us" not in res["text"]                                                              # the model did NOT flag site help: ordinary answer


def test_site_help_is_acted_on_only_when_the_model_flags_it(monkeypatch):
    res, ctx, called = _drive_run(monkeypatch, True, {"message": "Open the venue page and tap the pdf button.", "site_help": True})
    assert "Contact Us" in res["text"] and res["text"].endswith(c.SITE_QUESTION) and res["chips"] == c.SITE_HELP_CHIPS and res["cards"] == []
    assert "finish_site_help" in called
    res2, _, called2 = _drive_run(monkeypatch, True, {"message": "Open the venue page and tap the pdf button.", "site_help": False})
    assert "Contact Us" not in res2["text"] and "finish_site_help" not in called2


# ------------------------------------------------------------------ found on the final re-run (12-12): three more defects, now pinned
def test_an_estimate_sentence_that_is_already_true_is_left_alone():               # re-run 7522
    import core_v2e as e
    for t in ("That includes a market estimate for the ceremony, which isn't in its PDF.",
              "The total includes a market estimate for the ceremony, which isn't in its PDF. With tax it is about $38,411.",
              "Its rental is estimated because the PDF lists none.",
              "The rental is not included in the food minimum, so add it.",
              "The venue excludes the ceremony fee from its package.",
              "Ceremony fee is not listed in the PDF."):
        assert e.drop_false_not_included(t, ["Ceremony on site", "Rental fee"]) == (t, []), t


def test_the_closing_question_is_not_cut_at_st_dot():                              # re-run 6414: "Ive's and Flat Creek side by side?"
    t = "Forever also puts exact prices here. Want to compare St. Ive's and Flat Creek side by side?"
    assert c.closing_question(t) == "Want to compare St. Ive's and Flat Creek side by side?"
    assert c.closing_question("Mt. Hood Lodge is $5K. Which state are you leaning toward? I'll search only there.") == "Which state are you leaning toward?"
    assert c.closing_question("No question here.") == ""


def test_the_old_figure_in_instead_of_is_not_the_questions_number():              # re-run 7820: chip "venues for 150 guests" for "100 guests instead of 150"
    text = "A minimalist version is about $10,208.\n\nWant to see what venues cost at 100 guests instead of 150?"
    chips, _ = c.chips_for_question(text, ["Show me venues for 150 guests", "Yes, show venues for 100 guests"],
                                    steps=[{"id": "find_venues", "chip": "Show me venues for 150 guests"}])
    assert chips == ["Yes, show venues for 100 guests"]
