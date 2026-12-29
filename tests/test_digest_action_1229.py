"""DIGEST_ACTION=1 (owner 2026-12-29): every scheduled message leads with the one thing to do, at most three lines of
change, a link; one line when there is nothing to act on. Off = today's text. All fixtures are made up."""
import datetime as dt
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "slack_qa"))

import daily_brief                                   # noqa: E402
import experiments_brief                             # noqa: E402
from experiments_engine import alerts                # noqa: E402

NOW = int(dt.datetime(2026, 12, 29, 13, 0, tzinfo=dt.timezone.utc).timestamp() * 1000)


@pytest.fixture
def brief(monkeypatch):
    monkeypatch.setattr(daily_brief, "payments", lambda t, n: {"rev24": 500.0, "n24": 9, "rev7": 400.0})
    monkeypatch.setattr(daily_brief, "signups", lambda t, n: (140, 108.0))
    monkeypatch.setattr(daily_brief, "rec_line", lambda t: ("", []))
    monkeypatch.setattr(experiments_brief, "engine_recorded", lambda ids, reg, http=None: set())
    for k in ("BRIEF_MODE", "DIGEST_ACTION"):
        monkeypatch.delenv(k, raising=False)

    def run(due, health=""):
        monkeypatch.setenv("DIGEST_ACTION", "1")
        monkeypatch.setattr(experiments_brief, "due_calls", lambda reg, today: due)
        return daily_brief.compose("t", health, NOW)
    return run


def test_daily_leads_with_the_call(brief):
    t = brief([(3, "Alpha test", "a"), (0, "Beta test", "b")])
    lines = t.split("\n")
    assert lines[0] == "*Tulle daily, Tue Dec 29: decide “Alpha test” (3 days past its date)*"
    assert len([x for x in lines if x.startswith("•")]) == 3 and "Beta test" in t and "Experiments tab" in lines[-1]


def test_daily_puts_a_fault_before_a_call(brief):
    t = brief([(3, "Alpha test", "a")], health=":red_circle: *Search*")
    assert t.split("\n")[0].startswith("*Tulle daily, Tue Dec 29: check: Endpoint health")


def test_daily_is_one_line_when_there_is_nothing_to_do(brief):
    t = brief([])
    assert "\n" not in t and "nothing to do" in t and "$500" in t and "140 sign-ups" in t


def _snap(label, n=1):
    exps = [{"id": f"e{i}", "name": f"Test {i}", "health": "needs_call", "reason": "Review date passed",
             "verdict": {"recommend": {"label": label}}} for i in range(n)]
    return {"experiments": exps, "rotation": {"in_rotation": ["e0"], "backlog": [f"e{i}" for i in range(1, n)]}}


def test_calls_dm_is_short(monkeypatch):
    monkeypatch.setenv("DIGEST_ACTION", "1")
    t = alerts.format_calls(_snap("Read it out, then decide", 5), [f"e{i}" for i in range(5)])
    assert t.startswith("*Decide: Test 0* (Read it out, then decide)") and len(t.split("\n")) <= 5 and "3 more" not in t[:10]
    assert alerts.format_calls(_snap("x"), []) is None


def test_weekly_call_is_one_line_when_every_test_should_keep_running(monkeypatch):
    monkeypatch.setenv("DIGEST_ACTION", "1")
    t = alerts.format_weekly(_snap("Keep running (54 days left)", 4), "2026-12-28")
    assert "\n" not in t and "nothing to decide" in t and "4 tests" in t


def test_weekly_call_names_only_what_needs_a_decision(monkeypatch):
    monkeypatch.setenv("DIGEST_ACTION", "1")
    s = _snap("Keep running (54 days left)", 6)
    s["experiments"][2]["verdict"]["recommend"]["label"] = "Read it out, then decide"
    t = alerts.format_weekly(s, "2026-12-28")
    assert "decide 1 test" in t and "Test 2" in t and "Test 3" not in t and len(t.split("\n")) <= 3


def test_off_is_todays_text(monkeypatch):
    monkeypatch.delenv("DIGEST_ACTION", raising=False)
    assert "in rotation (max" in alerts.format_weekly(_snap("Keep running", 2), "2026-12-28")
    assert "new call" in alerts.format_calls(_snap("x"), ["e0"])
