"""Independent behaviour tests: (A) a figure stated for ONE vendor category is never the whole-wedding budget and does not
replace the profile budget for venue search; (B) only the profile's own number is ever called the "profile budget".

Goes through agent.run with a scripted (deliberately wrong) model and a stubbed Xano. No network, no model.
[PLANTED] = expected to fail on unfixed main. [KEEP] = today's behaviour that must not change.

Venue all-in estimates at 150 guests: V62 62,400  V40 40,800  V06 7,200  V09 9,600  V14 14,400  V19 19,200  V32 32,400  V34 33,600.
So the venues that come back unflagged show which limit was applied:
  35,000 (half of the $70,000 profile) -> 06 09 14 19 32 34
  30,000 / 20,000                      -> 06 09 14 19
  15,000 (half of 30,000)              -> 06 09 14
"""
import json
import re

import pytest

import config
import xano
from test_repeats_and_filters import _search_result, present, venue, world  # noqa: F401

PROFILE_BUDGET = 70000
# rental fee per venue; all-in = (rental + $20 x 150) x 1.2 service
RENTALS = {"V62": 49000, "V40": 31000, "V06": 3000, "V09": 5000, "V14": 9000, "V19": 13000, "V32": 24000, "V34": 25000}
ALL = set(RENTALS)
AT_35 = {"V06", "V09", "V14", "V19", "V32", "V34"}
AT_30 = {"V06", "V09", "V14", "V19"}
AT_20 = AT_30
AT_15 = {"V06", "V09", "V14"}


@pytest.fixture
def w(world, monkeypatch):  # noqa: F811
    monkeypatch.setattr(config, "STATED_GUESTS", True)
    monkeypatch.setattr(config, "BUDGET_SHARE", True)
    monkeypatch.setattr(config, "REPLY_REWRITES", False)      # production default: the fix must not depend on it
    world["venues"] = [venue(v, fee=r) for v, r in RENTALS.items()]
    monkeypatch.setattr(xano, "venue_pricing", lambda tok, vid, paid: {
        "guest_minimum": 0, "verdict": "", "headline": "", "source_note": "",
        "cost_inputs": {"rental": RENTALS[vid], "pp_fb": 20, "service_pct": 20},
        "lines": [{"line": "Rental fee", "source": "venue", "vs_market": "typical", "amount": RENTALS[vid],
                   "pct": None, "detail": ""}]})
    monkeypatch.setattr(xano, "profile_of", lambda u: {"Wedding_Location_Updated": ["New York"],
                                                       "Wedding_Guest_Count": 150, "Wedding_Budget": PROFILE_BUDGET})
    return world


class Chat:
    """A stored conversation: each turn carries the previous turn's stored search filters, as app.py does."""

    def __init__(self, w):
        self.w, self.history, self.filters = w, [], {}

    def say(self, ask, amount=None, covers="", reply="Here are a few venues.", search=True):
        args = {"states": ["New York"]}
        if amount is not None:
            args.update(budget_amount=amount, budget_covers=covers)
        script = ([("search_venues", args)] if search else []) + [present(["V06", "V09"] if search else [], msg=reply)]
        self.w["calls"].clear()
        msgs = self.history + [{"role": "user", "content": ask}]
        res, _ = self.w["run"](script, ask=ask, active=dict(self.filters), messages=msgs)
        sr = _search_result(self.w["log"]) if search else None
        self.history = msgs + [{"role": "assistant", "content": res["text"]}]
        self.filters = res["search_filters"] or self.filters
        self.res, self.sr, self.calls = res, sr, list(self.w["calls"])
        return self


def fitting(c):
    return {v["vendor_id"] for v in c.sr["venues"] if not v.get("over_stated_budget")}


def told(c):
    return json.dumps(c.sr)


def mentions(blob, n):
    return format(n, ",") in blob or str(n) in blob or "$%dk" % (n // 1000) in blob.lower()


def assert_profile_share(c, category_figure):
    assert fitting(c) == AT_35, "venue search must run at about half of the $70,000 profile budget"
    assert not ({"V40", "V62"} & {v["vendor_id"] for v in c.sr["venues"]})
    f = c.res["search_filters"]
    assert f.get("stated_budget") != category_figure, "the category figure was stored as a budget: %s" % f
    if f.get("stated_budget_kind") == "whole_wedding":
        assert f["stated_budget"] == PROFILE_BUDGET
    assert all(x.get("max_venue_fee", 0) != category_figure for x in c.calls)
    b = c.sr.get("budget_share") or {}
    assert not (b.get("amount_stated") == category_figure and b.get("covers") != "category")
    assert mentions(told(c), 35000) and mentions(told(c), PROFILE_BUDGET), "the model must be told the basis"
    assert "whole wedding budget, just the venue fee" not in c.res["text"]


# ------------------------------------------------------------------ 1. category figure [PLANTED]
CATEGORY = [
    ("this is a test -- can you show me 3 venues that would fit my budget in Alabama, if I want to spend $30k on florals?",
     30000, "whole_wedding"),
    ("This is a test can you show me three venues that would fit my budget in New York if I were to spend 20K on photography",
     20000, "whole_wedding"),
    ("venues that fit if our florist budget is $8,000", 8000, "whole_wedding"),
    ("we're putting 12k toward the photographer, which venues work?", 12000, "venue_food_drink"),
    ("$5,000 for a DJ - what venues can we still afford?", 5000, "unclear"),
    ("show venues, assuming the band costs us 15k", 15000, "whole_wedding"),
    ("our videography budget is 4k. venue ideas?", 4000, "whole_wedding"),
    ("hair and makeup will be $1,500, find me venues", 1500, "whole_wedding"),
    ("we want to spend 30k total on flowers, what venues fit?", 30000, "venue_food_drink"),
    ("keeping the wedding planner under $7,000 - which venues fit?", 7000, "whole_wedding"),
    ("10k is set aside for entertainment, show me venues", 10000, "venue_fee_only"),
    ("photography: $6,500. now show me venues", 6500, "unclear"),
    ("I'd spend about $3k on the cake, any venues?", 3000, "whole_wedding"),
    ("Flowers are a big deal to us, like $25,000 worth. Venues?", 25000, "whole_wedding"),
]


@pytest.mark.parametrize("msg,amt,covers", CATEGORY, ids=["c%d" % i for i in range(len(CATEGORY))])
def test_category_figure_never_becomes_the_wedding_budget(w, msg, amt, covers):
    assert_profile_share(Chat(w).say(msg, amt, covers), amt)


@pytest.mark.parametrize("msg,amt", [("we want to spend $30k on florals, which venues fit my budget?", 30000),
                                     ("if I spend 20K on photography, which venues fit my budget?", 20000)])
def test_category_figure_with_the_model_passing_no_amount_still_uses_the_profile(w, msg, amt):
    assert_profile_share(Chat(w).say(msg), amt)


# ------------------------------------------------------------------ 2. the real two-turn case [PLANTED]
def test_real_case_florals_then_photography(w):
    c = Chat(w).say(CATEGORY[0][0], 30000, "whole_wedding")
    assert_profile_share(c, 30000)
    c.say(CATEGORY[1][0], 30000, "whole_wedding",
          reply="I searched New York for 150 guests against your $30,000 profile budget, since photography is a "
                "separate line. None of the three fit inside it.")
    assert fitting(c) == AT_35
    assert c.res["search_filters"].get("stated_budget") not in (30000, 20000)
    assert not calls_it_profile(c.res["text"], 30000), c.res["text"]


@pytest.mark.parametrize("follow,amount,covers", [("show me more", 30000, "whole_wedding"),
                                                  ("what about New Jersey?", 30000, "whole_wedding"),
                                                  ("any with outdoor ceremonies?", None, "")])
def test_follow_up_after_a_category_figure_stays_on_the_profile(w, follow, amount, covers):
    """[PLANTED] the model re-passes the florals figure (or nothing) on a later turn."""
    c = Chat(w).say("we want to spend $30k on florals, which venues fit my budget?", 30000, "whole_wedding")
    c.say(follow, amount, covers)
    assert fitting(c) == AT_35
    assert c.res["search_filters"].get("stated_budget") != 30000


# ------------------------------------------------------------------ 3. venue-category figure
def assert_venue_budget(c, amt=30000):
    f = c.res["search_filters"]
    assert f.get("stated_budget_kind") != "whole_wedding" or f.get("stated_budget") != amt, f
    b = c.sr.get("budget_share") or {}
    assert b.get("covers") != "whole_wedding" and b.get("searched_against") != amt // 2
    assert b.get("searched_against") == amt or any(x.get("max_venue_fee") == amt for x in c.calls), b


VENUE_WRONG = ["we want to spend 30k on the venue", "our venue budget is $30,000, what fits?",
               "$30k for the venue, show me options", "we can put thirty grand ($30,000) into the venue",
               "the venue can be 30k max"]


@pytest.mark.parametrize("msg", VENUE_WRONG)
def test_venue_figure_is_never_halved_even_if_the_model_says_whole_wedding(w, msg):
    """[PLANTED]"""
    assert_venue_budget(Chat(w).say(msg, 30000, "whole_wedding"))


@pytest.mark.parametrize("msg,covers", [("we want to spend 30k on the venue", "venue_fee_only"),
                                        ("30k for the venue including food and drink", "venue_food_drink"),
                                        ("30k on the venue and 5k on flowers", "venue_food_drink")])
def test_venue_figure_read_correctly_is_unchanged(w, msg, covers):
    """[KEEP]"""
    assert_venue_budget(Chat(w).say(msg, 30000, covers))


# ------------------------------------------------------------------ 4. genuine whole-wedding statements [KEEP]
WHOLE = ["our whole wedding budget is 30k", "30k total for the wedding, what venues fit?", "$30,000 all in",
         "we have 30k for everything", "about 30k altogether", "our total budget is $30,000", "our wedding budget is 30k",
         "our total budget is 30k and great photography matters to us"]


@pytest.mark.parametrize("msg", WHOLE)
def test_whole_wedding_statement_is_searched_at_half(w, msg):
    c = Chat(w).say(msg, 30000, "whole_wedding")
    assert fitting(c) == AT_15 and c.sr["budget_share"]["searched_against"] == 15000
    f = c.res["search_filters"]
    assert (f["stated_budget"], f["stated_budget_kind"]) == (30000, "whole_wedding")


@pytest.mark.parametrize("msg", ["our budget is 30k", "can we do it for 30k?", "we have 30k", "budget's like 30"])
def test_bare_amount_still_gets_the_one_question_and_no_limit(w, msg):
    c = Chat(w).say(msg, 30000, "whole_wedding")
    assert c.sr["budget_share"]["limit_applied"] is False and fitting(c) == ALL
    assert "whole wedding budget, just the venue fee" in c.res["text"]


# ------------------------------------------------------------------ 5. mixed: whole + category in one message
MIXED = ["our whole wedding budget is 60k and we want to spend 10k on flowers",
         "we have 60k total, 10k of that for photography",
         "$60,000 all in - $10,000 of it is the band"]


@pytest.mark.parametrize("msg", MIXED)
def test_mixed_read_correctly_uses_the_whole_figure(w, msg):
    """[KEEP]"""
    c = Chat(w).say(msg, 60000, "whole_wedding")
    assert fitting(c) == AT_30 and c.res["search_filters"]["stated_budget"] == 60000


@pytest.mark.parametrize("msg", MIXED)
def test_mixed_where_the_model_passes_the_category_figure(w, msg):
    """[PLANTED] half of 60k (30,000) or half of the profile (35,000) are both accepted; 5,000 never."""
    c = Chat(w).say(msg, 10000, "whole_wedding")
    assert fitting(c) in (AT_30, AT_35), fitting(c)
    assert c.res["search_filters"].get("stated_budget") != 10000


# ------------------------------------------------------------------ 6. carried figures and their wording
def calls_it_profile(text, n):
    k = r"\$\s?(?:%s|%d\s?[kK])(?![\d,])" % (format(n, ","), n // 1000)
    pats = [k + r"\s+(?:\w+[\s-]+){0,2}profile",
            r"profile(?:'s)?\s+budget\s*(?:of\s+|is\s+|at\s+|\(|:\s*|,\s*)?" + k,
            k + r"\s+(?:budget\s+)?(?:in|from|on)\s+your\s+profile",
            r"your\s+profile\s+(?:says|shows|lists|has)\s+(?:a\s+budget\s+of\s+)?" + k]
    return any(re.search(p, text, re.I) for p in pats)


def stated_earlier(w):
    c = Chat(w).say("our whole wedding budget is 40k", 40000, "whole_wedding")
    assert fitting(c) == AT_20
    return c


@pytest.mark.parametrize("follow,amount,covers", [("show me more", None, ""), ("what about New Jersey?", 40000, "whole_wedding"),
                                                  ("any barns?", 0, ""),
                                                  ("and if we spend 8k on flowers?", 8000, "whole_wedding")])
def test_genuine_earlier_whole_figure_still_carries(w, follow, amount, covers):
    """[KEEP] except the flowers follow-up, which is [PLANTED]."""
    c = stated_earlier(w).say(follow, amount, covers)
    assert fitting(c) == AT_20
    f = c.res["search_filters"]
    assert (f["stated_budget"], f["stated_budget_kind"]) == (40000, "whole_wedding")


def test_the_model_is_told_a_carried_figure_was_mentioned_earlier(w):
    """[PLANTED]"""
    c = stated_earlier(w).say("show me more")
    assert "you mentioned earlier" in told(c).lower() and mentions(told(c), 40000)


WRONG_WORDS = ["I searched against your $40,000 profile budget. Two venues fit.",
               "These fit your profile budget of $40,000.",
               "Using your $40k profile budget, here are two options.",
               "Your profile budget ($40,000) covers both of these.",
               "Both work with the $40,000 budget in your profile."]


@pytest.mark.parametrize("core_v2", [False, True], ids=["v1", "core_v2"])
@pytest.mark.parametrize("words", WRONG_WORDS, ids=["w%d" % i for i in range(len(WRONG_WORDS))])
def test_a_carried_figure_is_never_called_the_profile_budget(w, monkeypatch, words, core_v2):
    """[PLANTED] (with core_v2 a fix may drop the sentence instead of rewording it; both pass)."""
    c = stated_earlier(w)
    monkeypatch.setattr(config, "CORE_V2", core_v2)
    c.say("show me more", reply=words + " Venue V06 is one.")
    assert not calls_it_profile(c.res["text"], 40000), c.res["text"]
    assert c.res["text"].strip()
    if not core_v2:
        assert "you mentioned earlier" in c.res["text"].lower() or "profile" not in c.res["text"].lower(), c.res["text"]


def test_wrong_profile_wording_is_caught_on_a_turn_with_no_search(w):
    """[PLANTED]"""
    c = stated_earlier(w).say("why those two?", search=False,
                              reply="They sit closest to your $40,000 profile budget.")
    assert not calls_it_profile(c.res["text"], 40000), c.res["text"]


def test_category_figure_called_profile_budget_on_the_same_turn(w):
    """[PLANTED]"""
    c = Chat(w).say("we want to spend $30k on florals, which venues fit my budget?", 30000, "whole_wedding",
                    reply="I searched against your $30,000 profile budget.")
    assert not calls_it_profile(c.res["text"], 30000), c.res["text"]


@pytest.mark.parametrize("words", ["I searched against your $70,000 profile budget, about $35,000 for venue and food.",
                                   "These fit the $40,000 you mentioned earlier."])
def test_correct_wording_is_left_alone(w, words):
    """[KEEP]"""
    c = stated_earlier(w).say("show me more", reply=words)
    assert c.res["text"] == words
