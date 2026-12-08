"""REC_GUESTS_TO_TOOLS (2026-12-08): the guest count the couple STATED in the chat goes to the page as one field,
`stated_guests`, so Compare and Cost open at it. Off = responses unchanged. No network, no model."""
import json

import pytest

import agent
import app
import config
from test_stated_guests import w, ASK, SCRIPT  # noqa: F401
from test_repeats_and_filters import world  # noqa: F401


def test_flag_default_off():
    assert config.GUESTS_TO_TOOLS is False


def test_off_nothing_added_or_stored(w, monkeypatch):
    monkeypatch.setattr(config, "STATED_GUESTS", True)
    res, _ = w["run"](SCRIPT, ask=ASK)
    assert "stated_guests" not in res["search_filters"]
    assert "stated_guests" not in app._public(res)


def test_off_is_byte_identical_to_a_run_that_never_heard_of_it(w, monkeypatch):
    monkeypatch.setattr(config, "STATED_GUESTS", True)
    a, _ = w["run"](SCRIPT, ask=ASK)
    assert json.dumps(app._public(a), sort_keys=True, default=str).count("stated_guests") == 0


def test_on_field_present_with_the_stated_number(w, monkeypatch):
    monkeypatch.setattr(config, "STATED_GUESTS", True)
    monkeypatch.setattr(config, "GUESTS_TO_TOOLS", True)
    res, _ = w["run"](SCRIPT, ask=ASK)
    assert res["search_filters"]["stated_guests"] == 120
    assert app._public(res)["stated_guests"] == 120
    assert "search_filters" not in app._public(res)      # still server-side only


def test_on_absent_when_none_stated(w, monkeypatch):
    monkeypatch.setattr(config, "STATED_GUESTS", True)
    monkeypatch.setattr(config, "GUESTS_TO_TOOLS", True)
    res, _ = w["run"](SCRIPT, ask="Show me venues")
    assert "stated_guests" not in app._public(res)


def test_on_a_model_passed_count_is_not_a_stated_one(w, monkeypatch):
    monkeypatch.setattr(config, "STATED_GUESTS", True)
    monkeypatch.setattr(config, "GUESTS_TO_TOOLS", True)
    res, _ = w["run"]([("search_venues", {"states": ["New York"], "guests": 100}), SCRIPT[1]], ask="Show me venues")
    assert "stated_guests" not in app._public(res)


@pytest.mark.parametrize("text", ["onsite accommodations for at least 50 people", "hotel with rooms to sleep 50 people",
                                  "100-150 guests", "I updated my wedding details (guests: 90 -> 100).", "1 guest"])
def test_on_not_a_wedding_size_gives_no_field(w, monkeypatch, text):
    monkeypatch.setattr(config, "STATED_GUESTS", True)
    monkeypatch.setattr(config, "GUESTS_TO_TOOLS", True)
    res, _ = w["run"](SCRIPT, ask=text)
    assert "stated_guests" not in app._public(res)


def test_on_followup_carries_it_and_a_new_count_replaces_it(w, monkeypatch):
    monkeypatch.setattr(config, "STATED_GUESTS", True)
    monkeypatch.setattr(config, "GUESTS_TO_TOOLS", True)
    act = {"states": ["New York"], "guests": 120, "stated_guests": 120}
    res, _ = w["run"](SCRIPT, ask="show me more options", active=act)
    assert app._public(res)["stated_guests"] == 120
    res, _ = w["run"](SCRIPT, ask="actually 90 guests", active=act)
    assert app._public(res)["stated_guests"] == 90


def test_on_refresh_message_drops_it(w, monkeypatch):
    monkeypatch.setattr(config, "STATED_GUESTS", True)
    monkeypatch.setattr(config, "GUESTS_TO_TOOLS", True)
    res, _ = w["run"](SCRIPT, ask="I updated my wedding details (guests: 90 -> 100).",
                      active={"states": ["New York"], "guests": 90, "stated_guests": 90})
    assert "stated_guests" not in app._public(res)


def test_on_a_carried_count_the_search_moved_away_from_is_dropped(w, monkeypatch):
    monkeypatch.setattr(config, "STATED_GUESTS", True)
    monkeypatch.setattr(config, "GUESTS_TO_TOOLS", True)
    res, _ = w["run"]([("search_venues", {"states": ["New York"], "guests": 80}), SCRIPT[1]], ask="what about for 80",
                      active={"states": ["New York"], "guests": 120, "stated_guests": 120})
    assert "stated_guests" not in app._public(res)


def test_on_free_couple_gets_only_their_own_number(w, monkeypatch):
    monkeypatch.setattr(config, "STATED_GUESTS", True)
    monkeypatch.setattr(config, "GUESTS_TO_TOOLS", True)
    res, _ = w["run"](SCRIPT, ask=ASK, detail="free")
    pub = app._public(res)
    assert pub["stated_guests"] == 120
    assert "estimate" not in json.dumps({k: v for k, v in pub.items() if k != "cards"})


def test_clean_guests_bounds():
    assert agent._clean_guests("120") == 120 and agent._clean_guests(1) == 0 and agent._clean_guests(5000) == 0
    assert agent._clean_guests(None) == 0 and agent._clean_guests("x") == 0


def test_carry_helper_for_lookup_answers(monkeypatch):
    out = {"text": "t", "cards": []}
    app._carry_stated_guests(out, "what does Oheka cost for 120 guests", [])
    assert "stated_guests" not in out                     # off
    monkeypatch.setattr(config, "STATED_GUESTS", True)
    monkeypatch.setattr(config, "GUESTS_TO_TOOLS", True)
    app._carry_stated_guests(out, "what does Oheka cost for 120 guests", [])
    assert app._public(out)["stated_guests"] == 120
    out = {"text": "t", "cards": []}
    app._carry_stated_guests(out, "and Oheka?", [{"role": "assistant", "filters": {"stated_guests": 150}}])
    assert app._public(out)["stated_guests"] == 150
    out = {"text": "t", "cards": []}
    app._carry_stated_guests(out, "accommodations for at least 50 people", [])
    assert "stated_guests" not in app._public(out)
