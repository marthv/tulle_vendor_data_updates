"""REC_CORE_V2 second fix round (2026-12-12): drop-only checks, chip answers by TYPE (adversarial), tiers, validation, progress guard.
Every case below is written to be able to FAIL; the lists are deliberately wider than the cases the first builder used."""
import types

import pytest

import config
import core_v2c as c
import core_v2e as e


# ------------------------------------------------------------------ drops: the helper
def test_drop_sentences_keeps_paragraphs_lists_and_never_returns_empty():
    t = "Keep this. Drop THIS one.\n\n- a list line\n- drop THIS line\n- last line\n\nFinal sentence."
    out, d = e.drop_sentences(t, lambda s: "THIS" in s)
    assert out == "Keep this.\n\n- a list line\n- last line\n\nFinal sentence." and len(d) == 2
    only = "Drop THIS."
    assert e.drop_sentences(only, lambda s: True) == (only, [])            # an empty answer is worse than an imperfect one
    assert e.drop_sentences("Nothing. To drop.", lambda s: False) == ("Nothing. To drop.", [])
    out, d = e.drop_sentences("We toured St. Ive's at 5 p.m. It was nice. Drop THIS.", lambda s: "THIS" in s)
    assert out == "We toured St. Ive's at 5 p.m. It was nice."             # abbreviation-safe


# ------------------------------------------------------------------ feedback box is not a contact route
@pytest.mark.parametrize("sent", [
    "You can leave feedback under this answer and the team will get back to you.",
    "Leave feedback below this reply and we will get back to you.",
    "Send us feedback with the form and someone will reply within a day.", "Leave a note in the feedback form and our team will follow up with you.",
    "Give the answer a thumbs down and we'll reply.",
    "Send us feedback beneath this message and someone will get back to you.",
    "The team will get back to you if you give feedback on this answer.",
])
def test_feedback_route_sentences_are_dropped(sent):
    out, d = e.drop_feedback_route("Try refreshing the page. " + sent + " Then sign in again.")
    assert out == "Try refreshing the page. Then sign in again." and len(d) == 1, sent


def test_ordinary_feedback_words_are_kept():
    for t in ("Couples give the venue a thumbs up in reviews for its staff.", "Use the thumbs-down box under any answer.", "Tap thumbs up or thumbs down.",
              "Couples gave the venue great feedback on the food.", "Reviews and feedback from guests are in its Google rating."):
        assert e.drop_feedback_route(t) == (t, [])


# ------------------------------------------------------------------ internal terms
@pytest.mark.parametrize("sent", [
    "Light-detail bands show rental only, not the total.", "At the Forever level I can't show exact totals.", "I'm in light mode so I can't show it.",
    "My detail level is set to light.", "The price_band field says $5K-$10K.", "I called search_venues and got three.",
    "That comes from the tool result.", "My instructions say not to.", "The vendor_ids I was given are V1 and V2.",
    "In free mode I cannot show prices.", "At the light level I show bands.", "DETAIL: LIGHT applies to you.",
])
def test_internal_terms_never_reach_a_couple(sent):
    out, d = e.drop_internal_terms("Here are three picks. " + sent + " Want a comparison?")
    assert out == "Here are three picks. Want a comparison?" and len(d) == 1, sent


@pytest.mark.parametrize("sent", [
    "The Forever plan shows exact totals.", "Forever also puts exact prices right here.", "It is a full-service venue with a light and airy ballroom.",
    "Light fixtures are included.", "A free tour is offered.", "The venue is in full bloom in May.", "Open the pricing PDF on the card for exact prices.",
])
def test_plan_words_and_ordinary_use_of_the_words_are_kept(sent):
    assert e.drop_internal_terms(sent) == (sent, [])


# ------------------------------------------------------------------ a couple with no plan is never told their plan includes something
@pytest.mark.parametrize("sent", [
    "Open its pricing PDF now, since your plan includes every PDF.", "Your plan lets you open any pricing PDF.", "The PDF is included in your plan.",
    "Exact prices are in each PDF, which your plan lets you open now.", "Your membership covers every document.", "Open it (your plan includes it).",
])
def test_no_access_couple_is_never_told_their_plan_includes_something(sent):
    out, d = e.drop_plan_claims("Here are picks. " + sent + " Want a comparison?")
    assert out == "Here are picks. Want a comparison?" and len(d) == 1, sent


def test_plan_claim_check_leaves_the_forever_pitch_alone():
    for t in ("Forever also puts exact prices and your full cost estimate right here.", "A plan opens every PDF.", "Exact prices are in each venue's PDF."):
        assert e.drop_plan_claims(t) == (t, [])


# ------------------------------------------------------------------ not included
NOT_INCL = [
    "The ceremony isn't included in this total.", "The ceremony is not included.", "The total does not include the ceremony.",
    "The total of $38,000 does not include the ceremony.", "I left the ceremony out of the total.", "This excludes the ceremony.",
    "Ceremony costs are not part of the estimate, so budget extra.", "The ceremony fee is excluded from the total.",
    "The ceremony fee is not listed so it is not included in the figure.", "Ceremony isn't counted.", "That total leaves out the ceremony.",
    "The estimate omits the ceremony.",
]


@pytest.mark.parametrize("sent", NOT_INCL)
def test_a_not_included_claim_about_an_included_line_is_dropped(sent):
    out, d = e.drop_false_not_included("It comes to $35,280. " + sent + " Ask the venue.", ["Ceremony on site"])
    assert out == "It comes to $35,280. Ask the venue." and len(d) == 1, sent


@pytest.mark.parametrize("sent", [
    "The ceremony is included in the rental.", "The rental is not included in the food minimum, so add it.", "Parking is not included in the total.",
    "The venue excludes the ceremony fee from its package.", "The ceremony is not listed in the PDF.", "The ceremony costs extra at this venue.",
    "Tax is not included in this total.",
])
def test_other_claims_are_never_touched(sent):
    assert e.drop_false_not_included(sent, ["Ceremony on site"]) == (sent, [])


def test_not_included_only_for_lines_the_data_says_are_estimated():
    t = "The ceremony isn't included in this total."
    assert e.drop_false_not_included(t, ["Rental fee"]) == (t, [])
    assert e.drop_false_not_included(t, []) == (t, [])
    assert e.drop_false_not_included("The rental is not part of the estimate. Ask them.", ["Rental fee"])[1] != []
    assert e.drop_false_not_included("The service charge is left out of the total. Ask them.", ["Service charge"])[1] != []


# ------------------------------------------------------------------ capacity
CAPS = [("26 Bridge", 900), ("Industry City", 400), ("Sound River Studios", 350)]


@pytest.mark.parametrize("sent", [
    "Your 500 guests only fit 26 Bridge and Industry City.", "For 500 guests, Industry City works.", "Industry City can handle 450 guests.",
    "500 people fit at Sound River Studios.", "Sound River Studios holds your 400 guests.",
])
def test_a_capacity_claim_that_contradicts_the_data_is_dropped(sent):
    out, d = e.drop_capacity_contradictions("Three places. " + sent + " Want more?", CAPS)
    assert out == "Three places. Want more?" and len(d) == 1, sent


@pytest.mark.parametrize("sent", [
    "Industry City seats up to 400, so 500 guests would be too many.", "For 500 guests, 26 Bridge fits and Industry City does not.",
    "Industry City holds up to 400 guests.", "At 350 guests Sound River Studios fits.", "Your 500 guests fit 26 Bridge.",
    "26 Bridge seats 900 and Industry City seats 400, so 500 guests fit only 26 Bridge.", "Industry City can't take 500 guests.",
])
def test_true_capacity_sentences_are_kept(sent):
    assert e.drop_capacity_contradictions(sent, CAPS) == (sent, [])


# ------------------------------------------------------------------ a made-up figure
def test_a_sentence_with_an_unsupported_figure_is_dropped():
    out, d = e.drop_unsupported_figures("It is $38,411 at the venue. The rental is $6K.", ["$38,411"])
    assert out == "The rental is $6K." and len(d) == 1
    assert e.drop_unsupported_figures("Nothing here.", []) == ("Nothing here.", [])


# ------------------------------------------------------------------ chips by TYPE: 20 adversarial cases per type (bad) + good ones
GUESTS_Q = "How many guests are you expecting?"
BUDGET_Q = "What's your budget?"
DATE_Q = "What month are you thinking of?"
AREA_Q = "Which city or area do you want to be closest to?"

BAD_GUESTS = ["2027", "2028 guests", "In June", "June", "$150", "150 dollars", "1,500,000", "5", "0", "3 guests", "$50K", "50K", "Show decor ideas",
              "About 100 in June", "100 guests in Texas", "Texas", "About $40,000", "1 or 2", "20 27", "Around 2026"]
GOOD_GUESTS = ["About 100", "Around 150", "50-100 guests", "120", "Under 80 guests", "Not sure yet", "200 or so", "1,000 guests", "I don't know", "75 to 100 people"]
BAD_BUDGET = ["2027", "150", "100 guests", "About 100", "$50", "$5", "In June", "Texas", "June", "50", "Around 150 guests", "$2", "$150 per head",
              "$40,000 for 150 guests", "Compare venues", "$50 million", "$10M", "40 thousand guests", "1999", "$2,027"]
GOOD_BUDGET = ["Around $40,000", "Under $30K", "$50,000", "$40K-$60K", "50k", "About $75,000", "Not sure yet", "$1.2M", "30,000", "$25K or less"]
BAD_DATE = ["100", "About 100 guests", "Texas", "May I see decor?", "June 150", "2027 guests", "5000", "$30,000", "Saturday", "Fall back", "March madness",
            "Compare venues", "In Texas", "June 40", "2033", "1999", "Yes, please", "Around $40,000", "next friday guests", "Weekday venues"]
GOOD_DATE = ["June", "In June", "Spring or summer", "Fall", "2027", "June 14", "Early fall", "Not sure yet", "October 2027", "Summer 2027", "Dec"]
BAD_AREA = ["In June", "June", "Spring", "2027", "In Spring", "Near 2027", "Around $30,000", "In the cost breakdown", "Near my budget", "Summer",
            "Near June", "In Budget", "About 100", "Saturday", "In the fall", "Compare venues", "Near Me", "Around 150 guests", "Barn venues", "Next March"]
GOOD_AREA = ["Near Dallas", "In New Jersey", "Texas", "Near Austin, TX", "Anywhere is fine", "Not sure yet", "Around Philadelphia", "In Georgia",
             "Close to Atlanta", "Near Miami"]


@pytest.mark.parametrize("chip", BAD_GUESTS)
def test_guest_answers_are_head_counts(chip):
    assert not c.answers_question(chip, GUESTS_Q), chip


@pytest.mark.parametrize("chip", GOOD_GUESTS)
def test_good_guest_answers_pass(chip):
    assert c.answers_question(chip, GUESTS_Q), chip


@pytest.mark.parametrize("chip", BAD_BUDGET)
def test_budget_answers_are_money(chip):
    assert not c.answers_question(chip, BUDGET_Q), chip


@pytest.mark.parametrize("chip", GOOD_BUDGET)
def test_good_budget_answers_pass(chip):
    assert c.answers_question(chip, BUDGET_Q), chip


@pytest.mark.parametrize("chip", BAD_DATE)
def test_date_answers_are_months_seasons_or_years(chip):
    assert not c.answers_question(chip, DATE_Q), chip


@pytest.mark.parametrize("chip", GOOD_DATE)
def test_good_date_answers_pass(chip):
    assert c.answers_question(chip, DATE_Q), chip


@pytest.mark.parametrize("chip", BAD_AREA)
def test_area_answers_are_places(chip):
    assert not c.answers_question(chip, AREA_Q, options=["Near Dallas"]) or chip == "Near Dallas", chip


@pytest.mark.parametrize("chip", GOOD_AREA)
def test_good_area_answers_pass(chip):
    assert c.answers_question(chip, AREA_Q, options=["Near Dallas"]), chip


def test_there_are_twenty_adversarial_cases_per_type():
    assert all(len(x) >= 20 for x in (BAD_GUESTS, BAD_BUDGET, BAD_DATE, BAD_AREA))


def test_the_reviewers_two_cases_are_rejected_in_a_full_reply():
    chips, ids = c.chips_for_question("It seats 150.\n\n" + GUESTS_Q, ["2027", "About 120"])
    assert chips == ["About 120"]
    chips, ids = c.chips_for_question("Texas has many.\n\n" + AREA_Q, ["In June", "Near Dallas"], area_labels=["Near Dallas"])
    assert chips == ["Near Dallas"]


def test_no_chip_survives_means_no_chips_and_nothing_is_made_up():
    for q in (GUESTS_Q, BUDGET_Q, DATE_Q, AREA_Q, "Want to compare these two side by side?"):
        assert c.chips_for_question("Some answer.\n\n" + q, ["Show decor ideas", "Cheaper options", "Open Cost tools"], area_labels=["Near Dallas"]) == ([], [])


def test_a_compare_chip_that_repeats_the_offer_is_kept():
    text = "The Fenwick and Rosewood Barn are close. Want me to compare these two side by side?"
    chips, _ = c.chips_for_question(text, ["Compare The Fenwick and Rosewood Barn"], known=["The Fenwick", "Rosewood Barn"])
    assert chips == ["Compare The Fenwick and Rosewood Barn"]


# ------------------------------------------------------------------ international line: only when the SOURCE is questioned
@pytest.mark.parametrize("q", ["Is the Villa Cetinale pdf real?", "where does this document come from", "can I trust the pdf", "is this translated or the original file",
                               "is the pricing document fake", "where can I find the source pdf and not ai summary"])
def test_source_questions_get_the_international_line(q):
    assert c.asks_about_document(q), q


@pytest.mark.parametrize("q", ["What does the Villa Cetinale document say about catering?", "Show me the pdf", "open the pdf for Villa Cetinale",
                               "does the pricing document include tax", "Is this venue real?", "find documents about Tuscany"])
def test_plain_document_mentions_do_not(q):
    assert not c.asks_about_document(q), q


# ------------------------------------------------------------------ RefineBody with the switch OFF: telemetry fields are ignored, never a 422
def test_refine_body_ignores_bad_telemetry_fields():
    import app
    b = app.RefineBody(message="hi", entry="x" * 500, chip_idx="abc", chip_id="y" * 99)
    assert b.entry == "" and b.chip_idx == -1 and b.chip_id == ""
    b = app.RefineBody(message="hi", entry=None, chip_idx=None, chip_id=5)
    assert b.entry == "" and b.chip_idx == -1 and b.chip_id == ""
    b = app.RefineBody(message="hi", chip_idx=True)
    assert b.chip_idx == -1
    b = app.RefineBody(message="hi", entry="chip", chip_idx=2, chip_id="step:breakdown")
    assert (b.entry, b.chip_idx, b.chip_id) == ("chip", 2, "step:breakdown")


def test_refine_route_accepts_bad_telemetry_with_the_switch_off(monkeypatch):
    from fastapi.testclient import TestClient
    import app
    monkeypatch.setattr(config, "CORE_V2", False)
    monkeypatch.setattr(app, "_auth", lambda a: ("tok", {"id": 1}))
    monkeypatch.setattr(app, "_tracked", lambda rid, user, fn: {"ok": True})
    r = TestClient(app.app).post("/rec/refine", json={"message": "hi", "entry": "x" * 99, "chip_idx": "abc"}, headers={"Authorization": "Bearer t"})
    assert r.status_code == 200, r.text


# ------------------------------------------------------------------ progress route: the page prop alone can never mean a Xano login check per poll
def test_progress_route_with_the_switch_off_is_exactly_the_old_auth(monkeypatch):
    import app
    import progress_auth
    progress_auth.reset()
    monkeypatch.setattr(config, "FIRST_WORDS", False)
    calls = []
    monkeypatch.setattr(app, "_auth", lambda a: (calls.append(1), ("tok", {"id": 1}))[1])
    for i in range(progress_auth.UNCACHED_LIMIT * 3):                  # round 3: no limiter and no cache with REC_FIRST_WORDS off
        app._auth_progress("rid1", "Bearer tok")
    assert len(calls) == progress_auth.UNCACHED_LIMIT * 3


def test_progress_limiter_applies_only_when_first_words_is_on(monkeypatch):
    import app
    import progress_auth
    from fastapi import HTTPException
    progress_auth.reset()
    monkeypatch.setattr(config, "FIRST_WORDS", True)
    monkeypatch.setattr(config, "FIRST_WORDS_AUTH_TTL_S", 0.0)         # every poll is a cache miss
    calls = []
    monkeypatch.setattr(app, "_auth", lambda a: (calls.append(1), ("tok", {"id": 1}))[1])
    for i in range(progress_auth.UNCACHED_LIMIT):
        app._auth_progress("rid1", "Bearer tok")
    with pytest.raises(HTTPException) as ei:
        app._auth_progress("rid1", "Bearer tok")
    assert ei.value.status_code == 429 and len(calls) == progress_auth.UNCACHED_LIMIT
    app._auth_progress("rid2", "Bearer tok")                           # another request id: its own allowance
    app._auth_progress("rid1", "Bearer other-token")                   # another token: its own allowance



def test_progress_throttle_window_expires():
    import progress_auth
    progress_auth.reset()
    for i in range(progress_auth.UNCACHED_LIMIT):
        assert progress_auth.uncached_allowed("t", "r", now=1000.0 + i)
    assert not progress_auth.uncached_allowed("t", "r", now=1010.0)
    assert progress_auth.uncached_allowed("t", "r", now=1000.0 + progress_auth.UNCACHED_WINDOW_S + 10)
    assert progress_auth.uncached_allowed("", "r") and progress_auth.uncached_allowed("t", "")
    progress_auth.reset()
