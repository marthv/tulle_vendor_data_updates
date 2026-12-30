"""Owner's marks on the scheduled Slack messages (2026-12-29 evening). All fixtures are made up."""
import datetime as dt
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "slack_qa"))

import config                                        # noqa: E402
import funnels                                       # noqa: E402
import weweb_deploy_notify as deploy                 # noqa: E402
from experiments_engine import alerts, service       # noqa: E402

NOW = int(dt.datetime(2026, 12, 29, 13, 0, tzinfo=dt.timezone.utc).timestamp() * 1000)


@pytest.fixture(autouse=True)
def _env(monkeypatch):
    for k in ("DIGEST_ACTION", "EXP_CALLS_STOP", "MERGE_QUEUE_DM", "DEPLOY_NOTIFY_SKIP_EMPTY"):
        monkeypatch.delenv(k, raising=False)
    monkeypatch.setattr(alerts, "_lock_dates", lambda: {})
    monkeypatch.setattr(alerts, "_plain_names", lambda: {"e0": "A plain thing"})


def _rows(n, review, label="Read it out, then decide"):
    exps = [{"id": f"e{i}", "name": f"Test {i}", "health": "running", "review_date": review,
             "verdict": {"recommend": {"label": label}}} for i in range(n)]
    return {"experiments": exps, "rotation": {"in_rotation": [], "backlog": [f"e{i}" for i in range(n)]}}


def test_weekly_says_what_where_and_what_to_do(monkeypatch):
    monkeypatch.setenv("DIGEST_ACTION", "1")
    s = _rows(2, "2027-01-07")
    s["experiments"][1]["review_date"] = "2026-12-20"
    lines = alerts.format_weekly(s, "2026-12-28").split("\n")
    assert lines[0] == "*Weekly call, 2026-12-28: decide 1 test*"
    assert lines[1] == "• Test 1: was due 12-20. Call: Read it out, then decide"
    assert lines[2] == "• A plain thing: 10 days left, due 01-07. Call: keep running"   # never read before its date


def test_weekly_stops_at_eight_and_counts_the_rest(monkeypatch):
    monkeypatch.setenv("DIGEST_ACTION", "1")
    t = alerts.format_weekly(_rows(11, "2027-01-07"), "2026-12-28")
    assert len([x for x in t.split("\n") if x.startswith("•")]) == 8 and "and 3 more on the dash" in t
    assert "nothing to decide; 11 tests running" in t and len(t) < 3800


@pytest.mark.parametrize("value", ["", "0", "off"])
def test_calls_are_sent_unless_the_stop_switch_is_on(monkeypatch, value):
    monkeypatch.setenv("EXP_CALLS_STOP", value)
    assert not alerts.calls_stopped()


def test_stop_switch_sends_no_calls_and_marks_nothing(monkeypatch, tmp_path):
    monkeypatch.setenv("EXP_CALLS_STOP", "1")
    monkeypatch.setenv("DRY_RUN", "0")
    sent = []
    now = dt.datetime(2026, 12, 29, service.DIGEST_HOURS[0], 5, tzinfo=dt.timezone.utc)
    e = service.Engine(data_dir=str(tmp_path), clock=lambda: now, sender=lambda t: sent.append(t) or {"ok": True}, sync=True)
    e.snapshot = {"generated_at": now.isoformat(), "experiments": [
        {"id": "x", "name": "Due", "health": "needs_call", "verdict": {"recommend": {"label": "Read it out"}}}]}
    assert e.check_digest(now) == "off" and not sent
    monkeypatch.delenv("EXP_CALLS_STOP")
    assert e.check_digest(now) == "sent" and len(sent) == 1


def test_stop_switch_leaves_the_guardrail_alert(monkeypatch, tmp_path):
    monkeypatch.setenv("EXP_CALLS_STOP", "1")
    sent = []
    now = dt.datetime(2026, 12, 29, 14, 0, tzinfo=dt.timezone.utc)
    e = service.Engine(data_dir=str(tmp_path), clock=lambda: now, sender=lambda t: sent.append(t) or {"ok": True}, sync=True)
    e.check_guardrails({"experiments": [{"id": "x", "name": "Bad", "health": "guardrail_breach"}]}, now)
    assert len(sent) == 1 and "Guardrail" in sent[0]


def _ads(monkeypatch, a, b, meta):
    monkeypatch.setenv("DIGEST_ACTION", "1")
    this, _ = funnels.windows(NOW)
    monkeypatch.setattr(funnels, "ad_numbers", lambda u, p, w: a if w == this else b)
    return funnels.build_ads([], [], NOW, meta)


A = {"signups": (17, 17), "payers": (2, 2), "npay": (3, 3), "rev": (170.0, 170.0)}
B = {"signups": (50, 50), "payers": (0, 0), "npay": (0, 0), "rev": (0.0, 0.0)}


def test_ads_is_a_title_and_exactly_six_figures(monkeypatch):
    t = _ads(monkeypatch, A, B, ({"spend": 340.0, "link_clicks": 1}, {"spend": 700.0, "link_clicks": 1}))
    assert t.split("\n")[1:] == [
        "• Spent: $340 (week before $700)", "• Sign-ups: 17 (week before 50)", "• Payments: 3 (week before 0)",
        "• Money made: $170 (week before $0)", "• Cost / sign-up: $20.00 (week before $14.00)",
        "• Revenue / sign-up: $10.00 (week before $0.00)"]


def test_ads_says_why_in_three_words(monkeypatch):
    none = {"signups": (0, 0), "payers": (0, 0), "npay": (0, 0), "rev": (0.0, 0.0)}
    t = _ads(monkeypatch, none, B, ({"spend": 340.0, "link_clicks": 1}, None))
    assert "Cost / sign-up: no ad sign-ups (week before spend not read)" in t and "needs the spend" not in t
    t = _ads(monkeypatch, A, B, funnels.FAILED)
    assert "Spent: Meta not read (week before not read)" in t and "Cost / sign-up: spend not read" in t and "$0" not in t.split("\n")[1]


def test_ads_with_no_spend_is_one_line_and_keeps_money_that_came_in(monkeypatch):
    zero = ({"spend": 0.0, "link_clicks": 0}, {"spend": 113.0, "link_clicks": 9})
    quiet = dict(B, signups=(13, 13))
    t = _ads(monkeypatch, quiet, B, zero)
    assert "\n" not in t and "$0 spent (week before $113)" in t and "13 (week before 50)" in t
    assert "Payments from them: 3, $170." in _ads(monkeypatch, A, B, zero)


def test_ad_payments_are_counted_as_payments_not_people():
    this, _ = funnels.windows(NOW)
    users = [{"id": 1001, "created_at": this[0] + 1, "utm_source": "meta"}]
    pays = [{"Client_Reference_ID": "1001", "Amount": 35, "Time_of_Payment": this[0] + 5} for _ in range(2)]
    n = funnels.ad_numbers(users, pays, this)
    assert n["payers"] == (1, 1) and n["npay"] == (2, 2)


def test_queue_notes_move_to_the_owner_only_when_switched(monkeypatch):
    assert config.queue_note_target("C123", "1.2") == ("C123", "1.2")
    monkeypatch.setenv("MERGE_QUEUE_DM", "1")
    assert config.queue_note_target("C123", "1.2") == (config.owner_user_id(), None)
    assert config.queue_note_target("D999", "1.2") == ("D999", "1.2")


EMPTY = ":package: *Staging updated* (build 9)\n• Behind-the-scenes update only - nothing new to look at on staging."
MIXED = ":package: *Staging updated* (build 9)\n• Inbox page: a button was removed.\n• Behind-the-scenes updates on 3 pages - nothing new to see."


def test_deploy_note_is_skipped_only_when_every_bullet_has_nothing(monkeypatch):
    assert not deploy.skip_note(EMPTY)                      # switch off: posted as today
    monkeypatch.setenv("DEPLOY_NOTIFY_SKIP_EMPTY", "1")
    assert deploy.skip_note(EMPTY) and not deploy.skip_note(MIXED)
    assert not deploy.skip_note(":package: *Staging updated* (build 9)\nSomething odd with no bullet")


@pytest.mark.parametrize("on,posted", [("", 1), ("1", 0)])
def test_a_skipped_note_still_moves_the_snapshot_on(monkeypatch, tmp_path, on, posted):
    monkeypatch.setenv("DEPLOY_NOTIFY_SKIP_EMPTY", on)
    monkeypatch.setattr(deploy, "snapshot_dir", lambda: tmp_path)
    deploy.save(tmp_path / "staging_snapshot.json.gz", {"cv": 8, "entry": "a", "fmt": deploy.FMT})
    monkeypatch.setattr(deploy, "build_id", lambda: ("9:b", 9, "b"))
    monkeypatch.setattr(deploy, "build_snapshot", lambda cv, e: {"cv": 9, "entry": "b", "fmt": deploy.FMT})
    monkeypatch.setattr(deploy, "diff", lambda a, b: {})
    monkeypatch.setattr(deploy, "message", lambda d: EMPTY)
    sent = []
    monkeypatch.setattr(deploy, "post", sent.append)
    assert deploy.main([]) == 0 and len(sent) == posted
    assert deploy.load(tmp_path / "staging_snapshot.json.gz")["cv"] == 9


@pytest.mark.parametrize("on", ["", "1"])
def test_the_queue_finished_line_goes_to_the_dm_when_switched(monkeypatch, on):
    import interactions
    monkeypatch.setenv("MERGE_QUEUE_DM", on)
    meta = {"merge_queue_run": [{"id": "a", "out": "approved:applied", "channel": "C_FB"}]}
    sent = []
    cls = next(v for v in vars(interactions).values() if isinstance(v, type) and "_finished" in vars(v))
    me = cls.__new__(cls)
    me.store = type("S", (), {"meta": lambda s, k: meta.get(k), "set_meta": lambda s, k, v: meta.update({k: v})})()
    me.slack = type("Sl", (), {"post_message": lambda s, c, t, **k: sent.append((c, t))})()
    monkeypatch.setattr(config, "merge_lists", lambda: False)
    me._finished()
    assert sent == [(config.owner_user_id() if on else "C_FB", "Merge queue finished: 1 merged.")]


def test_the_cardless_list_remembers_the_dm_id_so_it_can_be_redrawn(monkeypatch):
    import interactions
    monkeypatch.setenv("MERGE_QUEUE_DM", "1")
    meta, sent = {}, []
    cls = next(v for v in vars(interactions).values() if isinstance(v, type) and "_list_cardless" in vars(v))
    me = cls.__new__(cls)
    me.store = type("S", (), {"meta": lambda s, k: meta.get(k), "set_meta": lambda s, k, v: meta.update({k: v}),
                              "queue_ids": lambda s: ["a"], "get": lambda s, i: {"id": i, "queued": {"channel": "C_FB"}}})()
    me.slack = type("Sl", (), {"post_blocks": lambda s, c, t, b: sent.append(c) or {"ok": True, "ts": "1.2", "channel": "D_OWN"}})()
    me._cardless_blocks = lambda rows: ("x", [])
    me._list_cardless({"channel": "C_FB"})
    assert sent == [config.owner_user_id()] and meta["merge_queue_cardless_msgs"][0]["channel"] == "D_OWN"
