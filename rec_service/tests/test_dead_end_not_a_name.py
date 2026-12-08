"""REC_DEAD_END_FIXES (2026-12-08): a missed lookup that is evidently not a venue name goes to the model, with no canned
"We don't have ... yet" reply and no add-request (Mixpanel rec_venue_request / Slack). Real venue names we do not have
keep today's reply and request. Flag off: nothing changes. Offline: Xano and the model are stubbed; how the live model
answers these messages is NOT tested here."""
import sys
import pathlib
import time

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent))
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
import pytest  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

import app  # noqa: E402
import config  # noqa: E402
import dead_ends  # noqa: E402
import lookup  # noqa: E402
from test_name_lookup import env, settle  # noqa: E402,F401

NOT_NAMES = [
    "houston and serounding areas", "Overnight accommodations", "And one with a rooftop?", "Halal food", "Ceremony only",
    "Only gardens and nature please", "what about hotel buyout?", "is that inclusive?", "It's stupid", "Not new york",
    "nevermind - disregard", "pricing", "estate multi day", "mutiday estate venue", "im looking for a bar tender",
    "Stick to the Miami area, no further north than Davie. No further south than Homestead.",
    "The cities include Davie, Miramar, Pembroke Pines, Hialeah, Miami, Hollywood, Wynwood, dor...",
    "gluten free wedding cake in philadelphia", "Murrells inlet", "Algonquin Illinois", "Texas city"]

REAL_NAMES = [
    "Casa Cipriani", "Waldorf nyc", "Beatnik chicago", "penn ryn estata", "lbj wildflower center", "Rosewood Bermuda",
    "Crest hollow", "madonna inn", "fox theatre atl", "Park savoy", "Elkin estate", "Skylands manor",
    "Inn at Millrace Pond", "Holly Hedge Estate", "Villa Apolloni", "do you have pricing for the public hotel NYC?",
    "show me the pricing for the sapphire estate in sharon massachusetts", "bohemia manor farm",
    "Standard club johns creek", "Water works", "Blue sky", "Lamb hill"]


@pytest.fixture
def on(monkeypatch):
    monkeypatch.setattr(config, "DEAD_END_FIXES", True)


@pytest.fixture
def nothing_found(env, monkeypatch):
    env["search"] = lambda t: []          # the database has none of these
    return env


def ask(text):
    r = TestClient(app.app).post("/rec/refine", json={"chat_id": 9, "message": text})
    assert r.status_code == 200, r.text
    return r.json()


def requests_sent(env):
    time.sleep(0.15)                       # the request log runs from the pool after the response
    return [e for e, _ in env["mp"] if e == "rec_venue_request"], list(env["slack"])


@pytest.mark.parametrize("text", NOT_NAMES)
def test_not_a_name_goes_to_the_model_with_no_request(on, nothing_found, text):
    j = ask(text)
    assert nothing_found["model"] == 1 and j["text"] == "model picks", j["text"]
    assert "We don't have" not in j["text"] and j.get("venue_request") is None
    assert requests_sent(nothing_found) == ([], [])


@pytest.mark.parametrize("text", REAL_NAMES)
def test_real_venue_names_keep_the_canned_reply_and_the_request(on, nothing_found, text):
    j = ask(text)
    assert nothing_found["model"] == 0, j["text"]
    assert "We don't have" in j["text"] or "couldn't find a venue called" in j["text"], j["text"]
    assert j["venue_request"] is not None
    settle(nothing_found, "mp", 1)
    mp, slack = requests_sent(nothing_found)
    assert mp == ["rec_venue_request"]


@pytest.mark.parametrize("text", ["Algonquin Illinois", "Murrells inlet", "pricing", "estate multi day",
                                  "Texas city", "gluten free wedding cake in philadelphia"])
def test_flag_off_nothing_changes(nothing_found, monkeypatch, text):
    monkeypatch.setattr(config, "DEAD_END_FIXES", False)
    def boom(*a, **k):
        raise AssertionError("dead_ends.not_a_name ran with the flag off")
    monkeypatch.setattr(dead_ends, "not_a_name", boom)
    j = ask(text)
    # same as before this change: whatever the old code does (canned reply for the ones detect lets through)
    assert isinstance(j["text"], str)


def test_flag_off_pinned_canned_reply(nothing_found, monkeypatch):
    monkeypatch.setattr(config, "DEAD_END_FIXES", False)
    j = ask("Algonquin Illinois")
    assert "We don't have" in j["text"] and nothing_found["model"] == 0 and j["venue_request"] is not None


def test_a_venue_we_do_have_is_still_answered(on, env):
    """The rule runs only after a miss: a found venue with a place-like name is still shown."""
    env["search"] = lambda t: [{"vendor_id": "V9", "name": "Algonquin", "state": "Illinois", "address": "Algonquin, IL",
                                "google_name": "Algonquin"}]
    j = ask("Algonquin Illinois")
    assert env["model"] == 0 and j["lookup"]["status"] in ("found", "best", "elsewhere")


def test_bare_helper_cases():
    q = lookup.detect("Algonquin Illinois")
    assert dead_ends.not_a_name("Algonquin Illinois", q)
    q = lookup.detect("Bear brook nj")
    assert not dead_ends.not_a_name("Bear brook nj", q)          # abbreviation: may be a venue, kept
    q = lookup.detect("do you have pricing for the public hotel NYC?")
    assert not dead_ends.not_a_name("do you have pricing for the public hotel NYC?", q)
    assert not dead_ends.not_a_name("x", None)
