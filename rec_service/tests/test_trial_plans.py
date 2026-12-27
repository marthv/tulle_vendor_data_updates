"""Free-question trial, fix round 2 (2026-12-27): what each current plan sees, the price-limit line, and a failed save.
Venue names and wording here are invented."""
import datetime as dt

import pytest
from fastapi import HTTPException

import app
import assistant_access
import free_trial
import trial_prices
import xano
from test_free_trial import FREE, FUTURE, LAPSED, SHORT, ask, rows  # noqa: F401

NOW = dt.datetime.now(dt.timezone.utc)


def days(n):
    return (NOW + dt.timedelta(days=n)).date().isoformat()


def plan_for(monkeypatch, pays, until=20, **user):
    monkeypatch.setattr(assistant_access, "_log",
                        lambda u: [(NOW - dt.timedelta(days=ago), ty) for ago, ty in pays])
    return assistant_access.current_plan(dict(SHORT, date_until_access=days(until), **user))


@pytest.mark.parametrize("pays,until,want", [
    ([(2, "4 weeks")], 26, "four_week_plan"),
    ([(2, "1 week")], 5, "one_week_plan"),
    ([(2, "1 week"), (1, "1 week")], 13, "one_week_plan"),           # two weeks bought never make a report plan
    ([(3, "1 week"), (1, "4 weeks")], 33, "four_week_plan"),         # the 4 weeks queued behind the week
    ([(200, "4 weeks"), (2, "1 week")], 5, "one_week_plan"),         # a long-ended 4 weeks does not count
    ([], 5, "no_purchase_plan"),
])
def test_the_plan_rule_is_the_live_access_rule(monkeypatch, pays, until, want):
    assert plan_for(monkeypatch, pays, until) == want


def test_legacy_fifty_dollars_and_an_unreadable_log(monkeypatch):
    assert plan_for(monkeypatch, [], 5, total_amount_paid=60) == "four_week_plan"
    assert plan_for(monkeypatch, [(2, "1 week")], 5, total_amount_paid=70) == "one_week_plan"

    def boom(u):
        raise RuntimeError("x")
    monkeypatch.setattr(assistant_access, "_log", boom)
    assert assistant_access.current_plan(dict(SHORT, date_until_access=days(5))) == "plan_unread"


def use_plan(monkeypatch, ty, until):
    paid_at = dt.datetime(2026, 12, 20, tzinfo=dt.timezone.utc)
    monkeypatch.setattr(assistant_access, "_log", lambda u: [(max(paid_at, NOW - dt.timedelta(days=2)), ty)])
    return dict(SHORT, date_until_access=days(until), total_amount_paid=48)     # a discounted buy, under the old $50


def test_four_week_is_full_one_week_is_printed_free_is_free(rows, monkeypatch):
    four = use_plan(monkeypatch, "4 weeks", 26)
    with free_trial.question(four, "a venue") as t:
        assert t.report and app._detail(False, True) == "full" and app._trial_report(four)
        assert app._trial_agent_args() == {"trial_plan": "report"}
    free_trial.reset(), assistant_access.clear_cache()
    one = use_plan(monkeypatch, "1 week", 5)
    with free_trial.question(one, "a venue") as t:
        assert t.printed and app._detail(False, True) == "light" and not app._trial_report(one)
        assert app._trial_agent_args() == {"trial_plan": "printed"}
    free_trial.reset(), assistant_access.clear_cache()
    for user in (FREE, LAPSED):
        with free_trial.question(user, "a venue") as t:
            assert not t.report and not t.printed and app._detail(False, False) == "free"


def test_show_more_keeps_full_cards_for_four_week_only(rows, monkeypatch):
    seen = {}
    monkeypatch.setattr(app, "_more_remaining", lambda h: [
        {"vendor_id": i, "name": "Venue %d" % i, "venue_fee_range": [4000, 4000]} for i in range(3)])
    monkeypatch.setattr(app, "_active_filters", lambda h: {})
    monkeypatch.setattr(trial_prices, "add", lambda r: dict(r, text=r["text"] + " PRINTED") if seen.get("p") else r)
    four = use_plan(monkeypatch, "4 weeks", 26)
    with free_trial.question(four):
        assert app._more_reply([], True)["cards"][0]["venue_fee_range"] == [4000, 4000]
    free_trial.reset(), assistant_access.clear_cache()
    seen["p"] = True
    with free_trial.question(use_plan(monkeypatch, "1 week", 5)):
        out = app._more_reply([], True)
    assert "venue_fee_range" not in out["cards"][0] and "PRINTED" in out["text"]


def test_neither_short_plan_is_told_prices_need_forever(rows, monkeypatch):
    said = ("Here are two. The exact prices for these come with Forever. Full prices are in each PDF.")
    for ty, until in (("4 weeks", 26), ("1 week", 5)):
        free_trial.reset(), assistant_access.clear_cache()
        with free_trial.question(use_plan(monkeypatch, ty, until), "how much"):
            assert "Forever" not in free_trial.answer_filters({"text": said, "cards": []})["text"]
    free_trial.reset()
    with free_trial.question(FREE, "how much"):
        assert "Forever" in free_trial.answer_filters({"text": said, "cards": []})["text"]


def test_budget_placement_is_kept_only_for_the_report_plan(rows, monkeypatch):
    said = {"text": "Alder Hall is over your budget. Birch Barn is in your budget.", "cards": []}
    with free_trial.question(use_plan(monkeypatch, "4 weeks", 26), "which fit"):
        assert free_trial.answer_filters(said)["text"] == said["text"]
    free_trial.reset(), assistant_access.clear_cache()
    with free_trial.question(use_plan(monkeypatch, "1 week", 5), "which fit"):
        assert free_trial.answer_filters(said)["text"] == ""


def test_printed_figures_come_from_one_space_and_add_no_total():
    d = {"spaces": [{"space": "Loft", "Pricing_Year": "2027", "Admin_Service_Fee": 22},
                    {"space": "Hall|Lawn", "Pricing_Year": "2027", "Venue_Fee_on_a_Peak_Season_Saturday": 6100,
                     "Per_Person_Food_and_Beverage_on_a_Peak_Season_Saturday": 140}]}
    s = trial_prices.line("Alder Hall", d)
    assert s == ("• Alder Hall (Hall, 2027 pricing): venue fee $6,100 on a peak-season Saturday; "
                 "food and drink $140 per guest at peak; service charge 22%.")
    assert "total" not in s and trial_prices.line("Empty", {"spaces": [{"space": "x"}]}) == ""


def test_a_space_with_no_year_is_not_dropped_as_older():
    d = {"spaces": [{"space": "", "Pricing_Year": "2027", "Base_Menu_Fee_Per_Person": 200},
                    {"space": "Hall", "Venue_Fee_on_a_Peak_Season_Saturday": 6100, "Venue_Fee_on_Lowest_Saturday": 5000},
                    {"space": "Old", "Pricing_Year": "2024", "Venue_Fee_on_a_Peak_Season_Saturday": 1,
                     "Venue_Fee_on_Lowest_Saturday": 1, "Ceremony_Fee": 1}]}
    s = trial_prices.line("Alder Hall", d)
    assert "$6,100" in s and "2027" not in s and "$1 " not in s


def test_printed_block_goes_before_a_closing_question(monkeypatch):
    monkeypatch.setattr(xano, "venue_details", lambda vid, with_amounts: {
        "spaces": [{"Venue_Fee_on_a_Peak_Season_Saturday": 6100}]})
    out = trial_prices.add({"text": "Alder Hall fits.\n\nWant more like it?", "cards": [
        {"vendor_id": 1, "name": "Alder Hall", "price_band": {"label": "about $20K-$25K all-in for 100 guests"}}]})
    assert out["text"].index("$6,100") < out["text"].index("Want more") and trial_prices.NOTE in out["text"]
    assert "price_band" not in out["cards"][0]


@pytest.mark.parametrize("text", [
    "Barn venues in Vermont under $5,000", "Anything near Dover under 15k?", "Which of these fits 20k",
    "vineyards with less than 150 a head, max $12000 total", "somewhere we can do for 8000 or less",
    "our budget is 25,000, what works", "what can we afford with 9 grand", "venues within my budget"])
def test_a_price_limit_is_admitted_after_the_filters(rows, text):
    for user in (FREE, LAPSED):
        free_trial.reset()
        with free_trial.question(user, text):
            out = free_trial.answer_filters({"text": "Yes, Tulle has 3 venues.", "cards": []})
        assert out["text"].startswith(free_trial.LIMIT_LINE) and out["text"].endswith("3 venues.")


@pytest.mark.parametrize("text", ["barn venues for under 150 guests in Vermont", "venues for spring 2027",
                                  "a budget friendly garden", "Alder Hall", "within 30 miles of Dover"])
def test_no_line_without_a_price_limit(rows, text):
    with free_trial.question(FREE, text):
        assert free_trial.answer_filters({"text": "Here are 3.", "cards": []})["text"] == "Here are 3."


def test_older_chats_lose_bare_amounts():
    assert free_trial.strip_bare_figures("It was 21,450 then. Food ran 32 thousand. It seats 200. Lovely lawn.") \
        == "It seats 200. Lovely lawn."


def test_a_failed_save_uses_no_question(rows, monkeypatch):
    events, store = [], xano.log_usage
    monkeypatch.setattr(free_trial, "_event", lambda uid, name, props: events.append(name))

    def down(r):
        raise RuntimeError("down")

    def answer():
        with free_trial.question(FREE, "a venue") as t:
            app._submit_usage(dict(app._gate("refine", FREE, 0)[5], status="ok"))
            return t.left()

    monkeypatch.setattr(xano, "log_usage", down)
    for _ in range(3):
        with pytest.raises(HTTPException) as e:
            answer()
        assert e.value.status_code == 502
    assert not events
    monkeypatch.setattr(xano, "log_usage", store)
    assert [answer(), answer(), answer()] == [2, 1, 0] and events == ["rec_free_trial_question"] * 3
