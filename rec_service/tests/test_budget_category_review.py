"""Independent review cases for the category-budget change. Run from rec_service/tests/. A case passes when the behaviour is correct.
End to end through agent.run (scripted model, stubbed Xano, $70,000 profile); no network, no model."""
import pytest

import budget_share
from test_budget_category_carry import AT_15, AT_35, Chat, calls_it_profile, fitting, stated_earlier, w  # noqa: F401
from test_repeats_and_filters import world  # noqa: F401

W, V, F = "whole_wedding", "venue_food_drink", "venue_fee_only"


def share(c):
    return c.sr.get("budget_share") or {}


# 1 + 2: a genuine whole or venue figure keeps its limit: (message, amount, covers, limit searched against)
KEPT = [
    # finding 1: comma after the figure
    ("Our total budget is $30,000, flowers and photos matter most. Which venues fit?", 30000, W, 15000),
    ("our wedding budget is $50,000, band and open bar are musts", 50000, W, 25000),
    ("our total budget is $40,000, DJ already booked, show me venues", 40000, W, 20000),
    ("$20,000, catering included, for the venue", 20000, V, 20000),
    # finding 2: venue-with-catering and lists
    ("looking for venues with catering for 25k", 25000, V, 25000),
    ("Venue with catering around $25,000", 25000, V, 25000),
    ("barn venue with in-house catering under 25k", 25000, V, 25000),
    ("venues with live music under 30k", 30000, V, 30000),
    ("40k for music, food and venue", 40000, V, 40000),
    ("We have 40k for flowers and everything else", 40000, W, 20000),
    ("40k for photography, flowers, dj, venue, everything", 40000, W, 20000),
    # new in 9fdc8d1: "X and Y for <category>" is two figures, not a range
    ("our whole wedding budget is 60k and 10k is for photography", 60000, W, 30000),
    ("our total is $60,000 and $10,000 for flowers, which venues fit?", 60000, W, 30000),
    # new in 9fdc8d1: "total" after a whole-wedding figure
    ("a wedding with great food and photography for 30k total, which venues fit?", 30000, W, 15000),
]


@pytest.mark.parametrize("msg,amt,covers,cap", KEPT, ids=["k%d" % i for i in range(len(KEPT))])
def test_genuine_figure_keeps_its_limit(w, msg, amt, covers, cap):
    c = Chat(w).say(msg, amt, covers)
    assert (share(c).get("amount_stated"), share(c).get("searched_against")) == (amt, cap), share(c)
    assert c.res["search_filters"].get("stated_budget") == amt


def test_venue_fee_limit_survives_catering_separate(w):
    c = Chat(w).say("venue budget is $20,000, catering separate. Which venues fit?", 20000, F)
    assert any(x.get("max_venue_fee") == 20000 for x in c.calls)


# 3: a year is not money
@pytest.mark.parametrize("msg", ["October 2027, photography is important to us. any venues?",
                                 "wedding 2027 photographers and venues in Austin?"])
def test_a_year_is_not_a_budget(w, msg):
    c = Chat(w).say(msg)
    assert not share(c) and "2,027" not in str(c.sr)
    c.say("show me more")
    assert not share(c)


# 4: a category figure never becomes a venue or wedding budget
CATEGORY = [
    ("which venues fit if I spend 30k on really nice florals", 30000),
    ("venues that fit if florals are 30k", 30000),
    ("photo budget is 20k, what venues fit", 20000),
    ("which venues fit if we do 10k for photos", 10000),
    ("photographer quoted us $6,500, which venues fit", 6500),
    ("which venues fit, 30k for a great photographer", 30000),
    ("florals 30k budget, which venues fit?", 30000),
    ("venues that fit with a photography budget of 20k total", 20000),
    ("venues that fit if we spend between 20k and 30k on florals", 20000),
    # new in 9fdc8d1: the list check reads the next clause as part of the list
    ("we want to spend 30k on florals, venue ideas?", 30000),
    ("$5,000 for a DJ, venue options in New York?", 5000),
    ("10k on flowers and everything else on the venue, what fits?", 10000),
]


@pytest.mark.parametrize("msg,amt", CATEGORY, ids=["c%d" % i for i in range(len(CATEGORY))])
def test_category_figure_searches_on_the_profile(w, msg, amt):
    c = Chat(w).say(msg, amt, W)
    assert fitting(c) == AT_35, share(c)
    assert c.res["search_filters"].get("stated_budget") != amt


# 5: true sentences stay, false claims go
TRUE = ["I searched at about half of your profile budget, $35,000, for venue, food and drink.",
        "Half your profile budget ($35,000) goes to the venue.",
        "Against your profile budget, $62,400 is most of it.",
        "Under your profile budget: $32,400 at V32 and $33,600 at V34.",
        "Your $70,000 profile budget covers both."]


@pytest.mark.parametrize("words", TRUE, ids=["t%d" % i for i in range(len(TRUE))])
def test_true_sentence_is_left_alone(w, words):
    assert Chat(w).say("show me venues", reply=words).res["text"] == words


FALSE = ["I searched against your $40,000 profile budget.",
         "I searched at about half of your $40,000 profile budget, $20,000.",       # new in 9fdc8d1
         "That is half of your profile budget of $40,000."]                         # new in 9fdc8d1


@pytest.mark.parametrize("words", FALSE, ids=["f%d" % i for i in range(len(FALSE))])
def test_carried_figure_is_not_called_the_profile_budget(w, words):
    c = stated_earlier(w).say("show me more", reply=words)
    assert not calls_it_profile(c.res["text"], 40000), c.res["text"]


def test_canary_the_checker_catches_the_false_claim():
    assert calls_it_profile(FALSE[0], 40000) and calls_it_profile(FALSE[1], 40000) and calls_it_profile(FALSE[2], 40000)
