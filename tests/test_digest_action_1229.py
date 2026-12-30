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
    import bnpl_watch
    monkeypatch.setattr(bnpl_watch, "fetch_ep30_failures", lambda t: (5, []))          # no live read in a test
    monkeypatch.setattr(experiments_brief, "engine_recorded", lambda ids, reg, http=None: set())
    import ab_report
    import rec_watch
    monkeypatch.setattr(ab_report, "block", lambda t, n: "")
    monkeypatch.setattr(rec_watch, "railway_section", lambda t: (["ok"], "ok", ":large_green_circle:"))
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
    assert t.split("\n")[0].endswith("nothing to decide; 4 tests running.") and t.count("keep running") == 4


def test_weekly_call_names_only_what_needs_a_decision(monkeypatch):
    monkeypatch.setenv("DIGEST_ACTION", "1")
    s = _snap("Keep running (54 days left)", 6)
    s["experiments"][2]["verdict"]["recommend"]["label"] = "Read it out, then decide"
    s["experiments"][2]["review_date"] = "2026-12-20"
    t = alerts.format_weekly(s, "2026-12-28")
    assert "decide 1 test*" in t and "Test 2" in t.split("\n")[1] and t.count("Call: keep running") == 5


def test_off_is_todays_text(monkeypatch):
    monkeypatch.delenv("DIGEST_ACTION", raising=False)
    assert "in rotation (max" in alerts.format_weekly(_snap("Keep running", 2), "2026-12-28")
    assert "new call" in alerts.format_calls(_snap("x"), ["e0"])


# --- check of 62bd979 ------------------------------------------------------------------------------------------------
LOCKED = {"experiments": [{"id": "s", "name": "Locked test", "status": "live", "review_date": "2026-12-26",
                           "start_date": "2026-12-24", "launch_lock": {"settings": {"read_date": "2027-01-07"}}}]}


@pytest.mark.parametrize("setting", ["0", "1"])
def test_a_locked_test_is_not_due_before_its_read_date(monkeypatch, setting):
    monkeypatch.setenv("DIGEST_ACTION", setting)
    assert experiments_brief.due_calls(LOCKED, "2026-12-29") == []
    assert not any("overdue" in x for x in experiments_brief.calls(LOCKED, "2026-12-29")[0])
    assert [d[0] for d in experiments_brief.due_calls(LOCKED, "2027-01-08")] == [1]


@pytest.mark.parametrize("broken", ["assistant", "search", "scoreboard", "empty registry", "health"])
def test_daily_never_says_nothing_to_do_after_a_failed_read(brief, monkeypatch, tmp_path, broken):
    import ab_report
    import rec_watch

    def boom(*a, **k):
        raise RuntimeError("down")
    health = ""
    monkeypatch.setattr(rec_watch, "railway_section", lambda t: (["ok"], "ok", ":large_green_circle:"))
    monkeypatch.setattr(ab_report, "block", lambda t, n: "")
    if broken == "assistant":
        monkeypatch.setattr(daily_brief, "rec_line", boom)
    elif broken == "search":
        monkeypatch.setattr(rec_watch, "railway_section", lambda t: (["x"], ":warning: Railway search: unavailable", None))
    elif broken == "scoreboard":
        monkeypatch.setattr(ab_report, "block", lambda t, n: ":warning: _A/B scoreboard failed: down_")
    elif broken == "empty registry":
        p = tmp_path / "r.json"
        p.write_text('{"experiments": []}', encoding="utf-8")
        monkeypatch.setattr(experiments_brief, "REGISTRY", str(p))
    else:
        health = ":warning: *Endpoint health report could not run*: down"
    t = brief([], health=health)
    assert "nothing to do" not in t and "could not" in t.split("\n")[0]


def test_team_accounts_are_not_counted(monkeypatch):
    ids = [40349, 7, 99000001, 99000002, 35514, 118]
    now = NOW
    rows = [{"id": i, "created_at": now - 3600_000} for i in ids] + [{"id": 1001, "created_at": now - 3600_000}]
    rows += [{"id": 2000 + d, "created_at": now - d * 86400_000 - 3600_000} for d in range(1, 10)]
    rows.sort(key=lambda r: r["created_at"])
    monkeypatch.setattr(daily_brief, "_get", lambda *a, **k: {"items": rows, "pageTotal": 1})
    assert daily_brief.signups("t", now)[0] == 1


def test_weekly_call_lists_only_what_is_due(monkeypatch):
    monkeypatch.setenv("DIGEST_ACTION", "1")
    s = _snap("Read it out, then decide", 6)
    for r in s["experiments"]:
        r["review_date"] = "2027-01-23"
    s["experiments"][0]["review_date"] = "2026-12-20"
    s["experiments"][1].update(review_date="2026-12-20", read_date="2027-01-07")      # locked later
    s["experiments"][2]["health"] = "guardrail_breach"                                # must stop, whatever its date
    s["experiments"][3].update(review_date="2026-12-20", decision_pending=True)       # already decided
    t = alerts.format_weekly(s, "2026-12-28")
    assert "decide 2 tests" in t and "Test 0" in t and "Test 2" in t and "Test 3" not in t   # decided in the dash
    assert all(x.endswith("keep running") for x in t.split("\n")[3:-1])


# --- re-check of dcb6b80 ---------------------------------------------------------------------------------------------
@pytest.mark.parametrize("setting", ["0", "1"])
def test_the_decide_message_waits_for_the_locked_date(monkeypatch, setting):
    monkeypatch.setenv("DIGEST_ACTION", setting)
    s = _snap("Read it out, then decide", 2)
    for r in s["experiments"]:
        r["review_date"] = "2000-01-01"
    monkeypatch.setattr(alerts, "_lock_dates", lambda: {"e0": "2999-01-01", "e1": None})
    if setting == "0":                                           # switch off: as on main, the lock changes nothing
        assert alerts.call_ids(s) == ["e0", "e1"]
        return
    assert alerts.call_ids(s) == ["e1"]                          # not marked as sent, so it is sent when the day comes
    t = alerts.format_calls(s, ["e0", "e1"])
    assert "Test 1" in t and "Test 0" not in t
    monkeypatch.setattr(alerts, "_lock_dates", lambda: {"e0": "2000-01-07", "e1": "2999-01-01"})
    assert alerts.call_ids(s) == ["e0"]


def test_weekly_call_leaves_out_keep_running(monkeypatch):
    monkeypatch.setenv("DIGEST_ACTION", "1")
    s = _snap("Keep running (25 days left)", 2)
    for r in s["experiments"]:
        r["review_date"] = "2026-12-20"
    s["experiments"][1]["verdict"]["recommend"]["label"] = "Read it out, then decide"
    t = alerts.format_weekly(s, "2026-12-28")
    assert "decide 1 test*" in t and "Test 1" in t.split("\n")[1] and "Test 0: was due 12-20. Call: keep running" in t


@pytest.mark.parametrize("setting,asked", [("0", ["e0", "e1"]), ("1", ["e1"])])
def test_the_decide_message_leaves_out_keep_running(monkeypatch, setting, asked):
    monkeypatch.setenv("DIGEST_ACTION", setting)
    s = _snap("Keep running (25 days left)", 2)
    s["experiments"][1]["verdict"]["recommend"]["label"] = "Read it out, then decide"
    monkeypatch.setattr(alerts, "_lock_dates", lambda: {})
    assert alerts.call_ids(s) == asked


def test_the_team_account_38764_is_left_out_of_purchases(monkeypatch):
    import bnpl_watch
    rows = [{"Client_Reference_ID": str(i), "Amount": 5, "Time_of_Payment": NOW - 3600_000} for i in (38764, 1001)]
    monkeypatch.setattr(bnpl_watch, "fetch_payments", lambda t, since: rows)
    assert daily_brief.payments("t", NOW)["n24"] == 1
