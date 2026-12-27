"""The free-question trial (owner 2026-12-27): off by default; 3 per account without Forever, then today's lock."""
import datetime as dt
import time

import pytest
from fastapi import HTTPException

import app
import assistant_access
import config
import free_trial
import xano

PAST, FUTURE = "2020-01-01T00:00:00Z", "2099-01-01T00:00:00Z"
FREE = {"id": 501}
LAPSED = {"id": 502, "date_until_access": PAST}
SHORT = {"id": 503, "date_until_access": FUTURE}
FOREVER = {"id": 504, "forever_access_purchased": True}


@pytest.fixture
def rows(monkeypatch):
    store = []
    free_trial.reset()
    assistant_access.clear_cache()
    monkeypatch.setattr(config, "ASSISTANT_FREE_QUESTIONS", 3)
    monkeypatch.setattr(config, "ASSISTANT_FREE_QUESTIONS_PCT", 100)   # the split has its own tests below
    monkeypatch.setattr(config, "ASSISTANT_MEMBERS_ONLY", True)
    monkeypatch.setattr(config, "ASSISTANT_FOREVER_ONLY", True)
    monkeypatch.setattr(config, "ASSISTANT_FOREVER_ONLY_FROM", "2026-12-14T00:00:00Z")
    monkeypatch.setattr(assistant_access, "_log", lambda u: [(dt.datetime(2026, 12, 20, tzinfo=dt.timezone.utc), "4 weeks")])
    monkeypatch.setattr(xano, "user_usage", lambda uid: [r for r in store if r["user_id"] == uid])
    monkeypatch.setattr(xano, "log_usage", lambda r: store.append(dict(r, created_at=int(time.time() * 1000))))
    monkeypatch.setattr(xano, "spend_today", lambda: (0, 0))
    monkeypatch.setattr(xano, "mp_track", lambda *a: None)
    return store


def ask(user, text="a venue near Austin", status="ok", **extra):
    with free_trial.question(user, text) as t:
        if t is None:
            return None
        base = app._gate("refine", user, 0)[5]
        row = dict(base, status=status, **extra)
        free_trial.record(row)
        xano.log_usage(row)
        return app._counters("refine", False, [], True, True, False)


def locked(user):
    with pytest.raises(HTTPException) as e:
        ask(user)
    return e.value


def test_off_by_default_changes_nothing(rows, monkeypatch):
    monkeypatch.setattr(config, "ASSISTANT_FREE_QUESTIONS", 0)
    assert ask(FREE) is None and free_trial.status_override(FREE) == {} and not free_trial.covered(FREE)
    assert app._assistant_refuse(FREE, "refine")["reason"] == assistant_access.MEMBERS_ONLY


@pytest.mark.parametrize("user", [FREE, LAPSED, SHORT])
def test_three_then_todays_lock_with_its_own_reason(rows, user):
    assert [ask(user)["questions_left"] for _ in range(3)] == [2, 1, 0]
    e = locked(user)
    assert e.status_code == 402 and e.detail["reason"] == "assistant_free_used" and e.detail["assistant_locked"]
    free_trial.reset()                      # a restart or another device: the rows still count
    assert locked(user).status_code == 402


def test_forever_and_vendor_untouched(rows):
    assert ask(FOREVER) is None and ask({"id": 9, "Wedding_Vendor": True}) is None


def test_old_errors_clarifications_do_not_count_and_auto_is_capped(rows):
    rows.extend({"user_id": 501, "kind": "refine", "status": "ok"} for _ in range(20))
    ask(FREE, status="error")
    ask(FREE, tools="lookup:not_found")
    auto = "I updated my wedding details (guests 90). Refresh my picks with the new details."
    for _ in range(3):
        assert ask(FREE, auto)["questions_left"] == 3
    assert ask(FREE, auto)["questions_left"] == 2       # the 4th one counts


def test_third_and_fourth_at_once_only_one_answers(rows):
    ask(FREE), ask(FREE)
    with free_trial.question(FREE, "third") as t:
        assert t
        with pytest.raises(HTTPException) as e:
            with free_trial.question(FREE, "fourth"):
                pass
        assert e.value.status_code == 409
    assert ask(FREE)["questions_left"] == 0              # the held one failed: the slot came back


def test_prices_follow_what_the_account_already_sees(rows):
    with free_trial.question(FREE, "x"):
        assert app._detail(False, False) == "free"
    with free_trial.question(SHORT, "x"):
        assert app._detail(False, True) == "light"


def test_status_not_locked_while_questions_remain(rows):
    s = free_trial.status_override(FREE)
    assert s["assistant_locked"] is False and s["paywall"] is False and s["questions_left"] == 3
    ask(FREE), ask(FREE), ask(FREE)
    assert free_trial.status_override(FREE) == {"free_q_arm": "free3", "free_trial": {"left": 0, "limit": 3}}


def test_spend_cap_and_unreadable_count(rows, monkeypatch):
    monkeypatch.setattr(xano, "spend_today", lambda: (0, config.FREE_DAILY_USD))
    assert locked(FREE).status_code == 503
    monkeypatch.setattr(xano, "user_usage", lambda uid: (_ for _ in ()).throw(RuntimeError("down")))
    assert ask(FREE) is None                             # no free question: today's refusal applies


def test_the_routes(rows, monkeypatch):
    from fastapi.testclient import TestClient

    def fake_refine(token, user, body, background, tracker):
        base = app._gate("refine", user, 0)[5]          # the real gate, inside the real route
        app._submit_usage(dict(base, status="ok"))
        return {"text": "ok", **app._counters("refine", False, [], True, True, False)}
    monkeypatch.setattr(app, "_auth", lambda a: ("t", FREE))
    monkeypatch.setattr(app, "_refine", fake_refine)
    monkeypatch.setattr(app, "_submit_usage", lambda r: (free_trial.record(r), xano.log_usage(r)))
    monkeypatch.setattr(app.sheet_log, "event", lambda *a, **k: None)
    c = TestClient(app.app)
    got = [c.post("/rec/refine", json={"message": "q", "messages": []}) for _ in range(4)]
    assert [r.status_code for r in got] == [200, 200, 200, 402]
    assert got[3].json()["detail"]["reason"] == "assistant_free_used"
    assert c.post("/rec/tool", json={"tool": "estimate_cost"}).json()["assistant_locked"]      # used up: today's card
    free_trial.reset(), rows.clear()
    r = c.post("/rec/tool", json={"tool": "estimate_cost"}).json()
    assert r["widgets"] == [] and "assistant_locked" not in r
    monkeypatch.setattr(config, "ASSISTANT_FREE_QUESTIONS", 0)
    assert c.post("/rec/refine", json={"message": "q", "messages": []}).status_code == 402
    assert c.post("/rec/tool", json={"tool": "estimate_cost"}).json()["assistant_locked"]


def test_the_split_is_stable_and_near_half(monkeypatch):
    monkeypatch.setattr(config, "ASSISTANT_FREE_QUESTIONS_PCT", 50)
    ids = range(500_000, 502_000)          # made-up ids
    halves = [free_trial.split(i) for i in ids]
    assert halves == [free_trial.split(i) for i in ids]
    assert 920 <= halves.count(free_trial.ARM_TEST) <= 1080


def test_the_holdout_keeps_todays_lock_and_is_tagged(rows, monkeypatch):
    user = dict(FREE)
    monkeypatch.setattr(config, "ASSISTANT_FREE_QUESTIONS_PCT", 0)      # everyone is the comparison half
    assert free_trial.eligible(user) is None
    assert free_trial.status_override(user) == {"free_q_arm": "holdout"}
    assert free_trial.arm_of(user["id"]) == "holdout"
