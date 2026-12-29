"""Faster Assistant (2026-12-28): the screen route, the listed test accounts, and status reading each thing once."""
import threading
import time

import pytest
from fastapi.testclient import TestClient

import app
import assistant_access
import config
import free_trial
import xano

from test_free_trial import FOREVER, FREE, LAPSED, SHORT, ask, rows  # noqa: F401  (rows: the trial switched on)

LISTED = {"id": 601}
VENDOR = {"id": 602, "Wedding_Vendor": True}


@pytest.fixture
def off(rows, monkeypatch):
    """The switch off, one account listed."""
    monkeypatch.setattr(config, "ASSISTANT_FREE_QUESTIONS", 0)
    monkeypatch.setattr(config, "ASSISTANT_FREE_QUESTIONS_PCT", 0)      # listed accounts are forced to the test half
    monkeypatch.setattr(config, "ASSISTANT_FREE_PREVIEW_IDS", frozenset({601}))
    monkeypatch.setattr(config, "KILL_SWITCH", False)
    return rows


def test_no_account_given_means_no_questions(off, monkeypatch):
    assert free_trial.limit(None) == 0
    monkeypatch.setattr(config, "ASSISTANT_FREE_QUESTIONS", 3)
    assert free_trial.limit(None) == 0 and free_trial.limit(FREE["id"]) == 3


@pytest.mark.parametrize("user", [FREE, LAPSED, SHORT, FOREVER, VENDOR, {"id": 603}, {"id": 604, "date_until_access": "2099-01-01"}])
def test_switch_off_leaves_unlisted_accounts_exactly_as_today(off, user):
    assert free_trial.limit(user["id"]) == 0
    assert free_trial.status_override(user) == {} and free_trial.eligible(user) is None
    assert not free_trial.covered(user) and not free_trial.is_open(user) and not free_trial.no_prices(user)
    assert free_trial.event_arm(user["id"]) == "" and free_trial.arm_of(user["id"]) == ""
    assert ask(user) is None and off == []
    assert free_trial.screen(user["id"]) == {"on": False, "half": ""}


def test_listed_account_gets_three_while_off_and_is_labelled_preview(off):
    assert free_trial.screen(601) == {"on": True, "half": "test"}      # nothing says the id is on a list
    got = free_trial.status_override(LISTED)
    assert got["free_trial"] == {"left": 3, "limit": 3} and got["free_q_arm"] == "preview"
    for left in (2, 1, 0):
        assert ask(LISTED)["free_trial"] == {"left": left, "limit": 3}
    with pytest.raises(Exception) as e:
        ask(LISTED)
    assert e.value.status_code == 402
    assert free_trial.event_arm(601) == "preview"


def test_a_listed_vendor_or_forever_gets_nothing(off, monkeypatch):
    monkeypatch.setattr(config, "ASSISTANT_FREE_PREVIEW_IDS", frozenset({602, 504}))
    for user in (VENDOR, FOREVER):
        assert free_trial.eligible(user) is None and free_trial.status_override(user) == {}


@pytest.mark.parametrize("u", ["", "abc", "0", "-5", "601.5", "9" * 40])
def test_screen_bad_ids_are_off(off, u):
    r = TestClient(app.app).get("/rec/screen", params={"u": u})
    assert r.status_code == 200 and r.json() == {"on": False, "half": ""}


def test_screen_reads_nothing_needs_no_login_and_is_never_cached(rows, monkeypatch):
    def boom(*a, **k):
        raise AssertionError("the screen route read something")
    for name in ("verify_user", "user_usage", "_get", "_meta"):
        monkeypatch.setattr(xano, name, boom)
    monkeypatch.setattr(assistant_access, "_log", boom)
    monkeypatch.setattr(config, "ASSISTANT_FREE_QUESTIONS_PCT", 50)
    client, seen = TestClient(app.app), set()
    for uid in range(1000, 1200):
        r = client.get("/rec/screen", params={"u": uid})
        assert r.headers["cache-control"] == "no-store"
        assert r.json() == {"on": True, "half": "test" if free_trial.split(uid) == "free3" else "holdout"}
        seen.add(r.json()["half"])
    assert seen == {"test", "holdout"}
    monkeypatch.setattr(config, "KILL_SWITCH", True)
    assert client.get("/rec/screen", params={"u": 1000}).json()["on"] is False


def test_preflight_is_kept_two_hours():
    r = TestClient(app.app).options("/rec/refine", headers={"Origin": "https://tulletogether.app",
                                                            "Access-Control-Request-Method": "POST"})
    assert r.headers.get("access-control-max-age") == "7200"


def test_status_reads_run_together_and_usage_and_memory_once(rows, monkeypatch):
    calls, live, peak, lock = {}, [0], [0], threading.Lock()

    def slow(name, value):
        def read(*a, **k):
            with lock:
                calls[name] = calls.get(name, 0) + 1
                live[0] += 1
                peak[0] = max(peak[0], live[0])
            time.sleep(0.2)
            with lock:
                live[0] -= 1
            return value
        return read
    monkeypatch.setattr(app, "_auth", lambda a: ("t", FREE))
    monkeypatch.setattr(xano, "user_usage", slow("usage", []))
    monkeypatch.setattr(xano, "get_memory", slow("memory", {"notes": [{"note": "likes barns"}]}))
    monkeypatch.setattr(xano, "has_beta_feedback", slow("feedback", True))
    monkeypatch.setattr(config, "FOREVER_ONLY", False)
    t0 = time.time()
    out = app.status("x")
    took = time.time() - t0
    assert calls == {"usage": 1, "memory": 1, "feedback": 1}, calls
    assert peak[0] >= 3 and took < 0.55, (peak, took)
    assert out["memory_notes"] == ["likes barns"] and out["free_trial"] == {"left": 3, "limit": 3}


def test_a_usage_read_that_fails_still_fails_status(rows, monkeypatch):
    monkeypatch.setattr(app, "_auth", lambda a: ("t", FREE))

    def down(uid):
        raise xano.XanoError("down")
    monkeypatch.setattr(xano, "user_usage", down)
    with pytest.raises(xano.XanoError):
        app.status("x")


def test_someone_elses_chat_history_is_never_used(monkeypatch):
    monkeypatch.setattr(app, "_auth", lambda a: ("t", FOREVER))
    monkeypatch.setattr(xano, "get_chat", lambda uid, cid: None)
    monkeypatch.setattr(xano, "get_messages", lambda cid: [{"role": "user", "text": "theirs"}])
    monkeypatch.setattr(app, "_refine_in_chat", lambda *a, **k: pytest.fail("used a chat that is not theirs"))
    r = TestClient(app.app).post("/rec/refine", json={"chat_id": 9, "message": "hi"}, headers={"Authorization": "Bearer t"})
    assert r.status_code == 404
