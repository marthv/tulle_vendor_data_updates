"""Fix round 3 (2026-12-27): a current plan without the Price Report gets no price figure anywhere, with
REC_BETA_AUDIENCE at its live value "paid", and a price limit stays admitted. Venue names and wording are invented."""
import datetime as dt
import json
import re
import types

import pytest

import agent
import app
import assistant_access
import config
import free_trial
import trial_prices
import xano
from test_free_trial import FREE, SHORT, rows  # noqa: F401

NOW = dt.datetime.now(dt.timezone.utc)
FIGURE = re.compile(r"\$\s?\d|\b\d{1,3}(?:,\d{3})+\b|\b\d+\s?[kK]\b|\d%")
ONE_WEEK = [(2, "1 week")]
NO_PURCHASE = []
FOUR_THEN_ONE = [(200, "4 weeks"), (2, "1 week")]
FOUR_WEEK = [(2, "4 weeks")]
SHORT_ONES = [pytest.param(ONE_WEEK, id="1-week"), pytest.param(NO_PURCHASE, id="no-purchase"),
              pytest.param(FOUR_THEN_ONE, id="expired-4-week-then-1-week")]
VENUE = {"vendor_id": 7, "name": "Alder Hall", "state": "VT", "category": "Venue", "venue_fee_range": [6100, 6100],
         "estimate_total": 32000, "estimate_label": "Roughly $32,000, party of 120", "estimate_guests": 120}
MODEL_SAID = "Alder Hall is $6,100 to rent. All in it comes to $32,000.\n\nWant more like it?"


@pytest.fixture
def account(rows, monkeypatch):
    monkeypatch.setattr(config, "BETA_AUDIENCE", "paid")          # the live setting
    for name in ("PHOTO_FIRST", "DEAD_END_FIXES", "NAMED_VENUE", "ANSWER_NAMED", "CORE_V2", "VENUE_LOG"):
        monkeypatch.setattr(config, name, False)
    monkeypatch.setattr(config, "NAME_LOOKUP", True)
    for name, value in (("profile_of", {}), ("saved_vendor_ids", set()), ("get_messages", []), ("has_attachments", [])):
        monkeypatch.setattr(xano, name, lambda *a, _v=value, **k: _v, raising=False)

    def make(pays):
        assistant_access.clear_cache(), free_trial.reset()
        monkeypatch.setattr(assistant_access, "_log",
                            lambda u: [(NOW - dt.timedelta(days=ago), ty) for ago, ty in pays])
        return dict(SHORT, date_until_access=(NOW + dt.timedelta(days=5 if pays != FOUR_WEEK else 26)).date().isoformat(),
                    total_amount_paid=35)
    return make


def lookup_answer(monkeypatch, user):
    """The real name lookup with a found venue: prices only as the caller asks for them (full)."""
    asked = []

    def find(q, token, full, prefer=()):
        asked.append(full)
        m = dict(VENUE) if full else {k: VENUE[k] for k in ("vendor_id", "name", "state", "category", "venue_fee_range")}
        return {"status": "found", "matches": [m], "pricing": {}, "queries": []}

    monkeypatch.setattr(app, "_find_and_price", find)
    monkeypatch.setattr(app, "_lookup_card", lambda c, p, full, guests, budget, reason="": (
        dict(c, reason=reason) if full else agent._light_card(dict(c, reason=reason)), p))
    monkeypatch.setattr(app, "_submit_usage", lambda r: free_trial.record(r))
    with free_trial.question(user, "How much is Alder Hall?"):
        out = app._lookup_fast("t", user, "How much is Alder Hall?")
    return out, asked


def shown(out):
    return json.dumps([out.get("text"), out.get("cards"), out.get("more_cards"), out.get("chips"), out.get("widgets")])


@pytest.mark.parametrize("pays", SHORT_ONES)
def test_a_named_venue_gives_no_total_to_a_plan_without_the_report(account, monkeypatch, pays):
    user = account(pays)
    assert xano.beta_member(user)                     # the trap: "paid" makes every active plan a full member
    out, asked = lookup_answer(monkeypatch, user)
    assert asked == [False]
    assert not FIGURE.search(shown(out)), shown(out)
    assert trial_prices.ONE in out["text"] and trial_prices.REPORT in out["text"]


def test_a_named_venue_gives_the_full_answer_to_a_four_week_plan(account, monkeypatch):
    out, asked = lookup_answer(monkeypatch, account(FOUR_WEEK))
    assert asked == [True] and "Roughly $32,000, party of 120" in out["text"] and trial_prices.REPORT not in out["text"]


def model_answer(monkeypatch, user, history=(), text="a venue near Dover"):
    """The real _run_guarded with a model that writes figures into everything."""
    def run(token, u, access, messages, **kw):
        return ({"text": MODEL_SAID, "cards": [dict(VENUE, reason="Rental $6,100.")],
                 "more_cards": [dict(VENUE, vendor_id=i) for i in (8, 9, 10)], "chips": [], "widgets": []},
                {"model": "m", "input_tokens": 0, "cache_read_tokens": 0, "cache_write_tokens": 0, "output_tokens": 0,
                 "tool_calls": 0, "latency_ms": 1})
    monkeypatch.setattr(agent, "run", run)
    monkeypatch.setattr(app, "_submit_usage", lambda r: free_trial.record(r))
    with free_trial.question(user, text):
        free_trial.carry_limit(history)
        return app._run_guarded("refine", "t", user, [{"role": "user", "content": text}], history=list(history))


@pytest.mark.parametrize("pays", SHORT_ONES)
def test_a_search_answer_carries_no_figure(account, monkeypatch, pays):
    out = model_answer(monkeypatch, account(pays))
    assert not FIGURE.search(shown(out)), shown(out)
    assert out["text"].index(trial_prices.REPORT) < out["text"].index("Want more like it?")


@pytest.mark.parametrize("pays", SHORT_ONES)
def test_show_3_more_carries_no_figure(account, pays):
    user = account(pays)
    history = [{"role": "assistant", "text": "Here are picks.", "cards": [], "more_cards": [
        dict(VENUE, vendor_id=i) for i in (8, 9, 10)]}]
    with free_trial.question(user):
        out = app._more_reply(history, True)
    assert not FIGURE.search(shown(out)), shown(out)
    assert trial_prices.MANY in out["text"]


def test_four_week_keeps_full_figures_on_search_and_show_3_more(account, monkeypatch):
    user = account(FOUR_WEEK)
    assert "$32,000" in model_answer(monkeypatch, user)["text"]
    with free_trial.question(user):
        out = app._more_reply([{"role": "assistant", "cards": [], "more_cards": [
            dict(VENUE, vendor_id=i) for i in (8, 9, 10)]}], True)
    assert out["cards"][0]["estimate_total"] == 32000 and trial_prices.REPORT not in out["text"]


@pytest.mark.parametrize("pays", SHORT_ONES)
def test_a_follow_up_in_the_same_chat_carries_no_figure(account, monkeypatch, pays):
    user, seen = account(pays), {}
    history = [{"role": "user", "text": "How much is Alder Hall?"}, {"role": "assistant", "text": MODEL_SAID}]
    real = app._run_guarded

    def spy(kind, token, u, msgs, *a, **k):
        seen["msgs"] = msgs
        return real(kind, token, u, msgs, *a, **k)

    monkeypatch.setattr(app, "_run_guarded", spy)
    monkeypatch.setattr(app, "_lookup_fast", lambda *a, **k: None)
    out = model_answer(monkeypatch, user, history, "and what was that all in?")
    assert not FIGURE.search(shown(out)), shown(out)


@pytest.mark.parametrize("pays,priced", [(ONE_WEEK, False), (NO_PURCHASE, False), (FOUR_THEN_ONE, False),
                                         (FOUR_WEEK, True)],
                         ids=["1-week", "no-purchase", "expired-4-week-then-1-week", "4-week"])
def test_a_reopened_chat(account, monkeypatch, pays, priced):
    """A chat whose stored answers hold full figures (made on a 4-week plan), opened on the plan of today."""
    user = account(pays)
    free_trial._TOTAL[user["id"]] = 1
    turns = [{"role": "user", "text": "How much is Alder Hall?"},
             {"role": "assistant", "text": MODEL_SAID, "cards": [dict(VENUE)], "more_cards": [], "chips": [],
              "widgets": []}]
    monkeypatch.setattr(app, "_auth", lambda a: ("t", user))
    monkeypatch.setattr(free_trial, "may_read_chat", lambda u, c: True)
    monkeypatch.setattr(xano, "get_chat", lambda uid, cid: {"id": cid, "title": "t"})
    monkeypatch.setattr(xano, "get_messages", lambda cid: [dict(t) for t in turns])
    out = app.chat_detail(1, "x")
    answer = out["turns"][1]
    assert bool(FIGURE.search(shown(answer))) is priced, shown(answer)
    assert (trial_prices.REPORT in answer["text"]) is not priced


def test_the_printed_block_is_gone_and_stripping_twice_changes_nothing():
    once = trial_prices.pdf_only({"text": MODEL_SAID, "cards": [dict(VENUE)]})
    assert "Printed in" not in once["text"] and trial_prices.pdf_only(once) == once
    assert "price_locked" not in once["cards"][0]


@pytest.mark.parametrize("pays", SHORT_ONES + [pytest.param(None, id="never-paid")])
def test_the_limit_line_is_repeated_on_show_3_more_and_follow_ups(account, pays):
    user = account(pays) if pays is not None else FREE
    free_trial.reset(), assistant_access.clear_cache()
    history = [{"role": "user", "text": "barns under $9,000"}, {"role": "assistant", "text": "Here.", "cards": [],
               "more_cards": [{"vendor_id": i, "name": "Barn %d" % i} for i in range(3)]}]
    with free_trial.question(user):
        assert app._more_reply(history, pays is not None)["text"].startswith(free_trial.LIMIT_LINE)
    free_trial.reset()
    with free_trial.question(user, "any of those with a lawn?"):
        free_trial.carry_limit(history)
        out = free_trial.answer_filters({"text": "Two have one.", "cards": []})
    assert out["text"].startswith(free_trial.LIMIT_LINE)


def test_the_limit_line_is_not_carried_for_a_four_week_plan(account):
    with free_trial.question(account(FOUR_WEEK), "any with a lawn?") as t:
        free_trial.carry_limit([{"role": "user", "text": "barns under $9,000"}])
        assert not t.price_limit


@pytest.mark.parametrize("text", [
    "what works for my budget", "somewhere around 45k", "nothing more than 17,500", "no more than 20k please",
    "20000 max", "max 45k for the whole thing"])
def test_more_ways_of_saying_a_limit(text):
    assert free_trial.has_price_limit(text)


@pytest.mark.parametrize("text", ["no more than 150 guests", "about 150 guests", "a max of 200 people",
                                  "around spring 2027", "nothing more than a lawn and a tent"])
def test_still_not_a_limit(text):
    assert not free_trial.has_price_limit(text)


@pytest.mark.parametrize("pays", SHORT_ONES)
def test_asking_for_the_pdf_itself_carries_no_figure(account, monkeypatch, pays):
    user = account(pays)
    monkeypatch.setattr(config, "DEAD_END_FIXES", True)
    monkeypatch.setattr(app, "_source_venue", lambda *a: (dict(VENUE), "found"))
    monkeypatch.setattr(xano, "primary_pdf", lambda r: {"id": 1})
    monkeypatch.setattr(xano, "pdf_rows", lambda *a: [{"id": 1}])
    monkeypatch.setattr(app, "_lookup_card", lambda c, p, full, *a: (dict(c) if full else agent._light_card(c), p))
    monkeypatch.setattr(app, "_submit_usage", lambda r: free_trial.record(r))
    with free_trial.question(user, "show me the actual pdf"):
        out = app._source_fast("t", user, "show me the actual pdf")
    assert not FIGURE.search(shown(out)), shown(out)
