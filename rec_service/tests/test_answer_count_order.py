"""Spec 2026-12-27 once-they-arrive: slice 2 (bar 2, the number asked for) and slice 3 (bar 4, venue before the budget
caveat). Venue names are invented."""
import pytest

import agent
import answer_asks as aa


@pytest.mark.parametrize("text,n", [
    ("show me all venues in Ohio", 10), ("can you list all of them", 10), ("all options please", 10), ("All", 10),
    ("give me ten", 10), ("show me 10 venues near Dayton", 10), ("top 5", 5), ("top five barns", 5),
    ("I want 7 options", 7), ("give me 25 venues", 10), ("send me a dozen places", 10), ("can we see 6 more options", 6),
])
def test_asked_count(text, n):
    assert aa.asked_count(text) == n


@pytest.mark.parametrize("text", [
    "any all inclusive orchard venues", "are any of these all-inclusive?", "we have 10 guests", "a budget of 10k", "not at all",
    "wedding on 10/10/2027", "show me 3 orchard venues", "venues for 150 people", "what is included in all of the packages fees",
    "within 10 miles", "all in under $20,000", "show me barns", "we love it all",
])
def test_not_a_count(text):
    assert aa.asked_count(text) == 0


def cards(*ids):
    return [{"vendor_id": i, "name": "V%d" % i, "reason": "r"} for i in ids]


SEEN = {i: {"vendor_id": i, "name": "V%d" % i} for i in range(1, 17)}


def test_top_up_to_the_number_from_the_same_search():
    out = aa.top_up(cards(2, 1, 3), list(range(1, 17)), SEEN, {4}, 10)
    assert [c["vendor_id"] for c in out] == [2, 1, 3, 5, 6, 7, 8, 9, 10, 11]
    assert out[3]["reason"] == ""


def test_top_up_never_invents_cards_for_a_question():
    assert aa.top_up([], [1, 2], SEEN, set(), 10) == []


def test_says_how_many_there_are_when_fewer():
    assert aa.count_line("Here they are.", 6, 10).endswith("That's all 6 I found for this search.")
    assert aa.count_line("Here they are.", 10, 10) == "Here they are."


def test_the_cap_follows_the_number(monkeypatch):
    got, pool, n = agent.trim_picks(cards(*range(1, 8)), [], limit=10)
    assert len(got) == 7 and n == 0
    got, pool, n = agent.trim_picks(cards(*range(1, 8)), [])
    assert len(got) == 3 and n == 4


NAMES = ["Copper Lantern Barn", "The Juniper House"]


def test_venue_comes_before_the_budget_caveat():
    t = ("Nothing fits under $12,000 for 100 guests. The closest is Copper Lantern Barn at $14,500. "
         "A Friday would open more.")
    out = aa.venue_first(t, NAMES)
    assert out.startswith("The closest is Copper Lantern Barn at $14,500.")
    assert sorted(aa.sentences(out)) == sorted(aa.sentences(t))      # order only: nothing added or lost


def test_the_closest_one_leads_and_its_follow_on_travels_with_it():
    t = ("None of these fit $12,000. The Juniper House is the premium pick. The closest is Copper Lantern Barn at "
         "$14,500. It seats 120.")
    assert aa.venue_first(t, NAMES).startswith("The closest is Copper Lantern Barn at $14,500. It seats 120. None")


@pytest.mark.parametrize("t", [
    "Copper Lantern Barn is closest at $14,500. Nothing fits under $12,000.",
    "Nothing fits under $12,000, but Juniper House is closest at $13,000.",
    "Nothing fits under $12,000. But that changes on a Friday.",
    "Here are three garden venues. The Juniper House is one.",
    "",
])
def test_left_alone(t):
    assert aa.venue_first(t, NAMES) == t


def test_instruction_only_for_members():
    assert "closest venue" in aa.context_lines(0, True, "full")
    for d in ("free", "light"):
        assert aa.context_lines(0, True, d) == ""
    assert "10" in aa.context_lines(10, False, "free") and "$" not in aa.context_lines(10, True, "free")
