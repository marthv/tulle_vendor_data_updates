"""Phase 1 of the Tulle Bot plan (2026-11-28): every queued merge is checked after it applies; a FAIL, a WARN or a check
that can't run pauses the queue until an approver presses Resume. Also: the 07:50-08:20 UTC quiet window, and the queue
is off unless MERGE_QUEUE=1."""
from datetime import datetime, timezone

import pytest

import cards
import config
import interactions
from test_merge_queue import Ep578, _card, card_text, later, q  # noqa: F401
from test_merge_checks import rec, world  # noqa: F401
from test_pdf_dupes import live  # noqa: F401
from test_v2 import OTHER, OWNER, click

PASS = {"ok": True, "text": "after the merge: PASS", "fails": [], "warns": [], "n_warns": 0}
FAIL = {"ok": False, "text": "after the merge: FAIL LEFT_BEHIND x1", "fails": ["LEFT_BEHIND | t43 | 7"], "warns": [], "n_warns": 0}
WARN = {"ok": True, "text": "after the merge: PASS", "fails": [], "warns": ["t1 row 5 name kept"], "n_warns": 1}


class FakeChecker:
    """Stands in for batch_checker.Checker. `after_for` maps a card id -> its answer (default PASS); the canary forces FAIL."""
    def __init__(self, after_for=None, before=None):
        self.after_for, self.before_ans, self.calls, self.released = after_for or {}, before or {"ok": True, "text": "before"}, [], []

    def before(self, bid, n, payload):
        self.calls.append(("before", n))
        return dict(self.before_ans)

    def after(self, bid, n, payload):
        self.calls.append(("after", n))
        return dict(self.after_for.get(n, PASS))

    def release(self, bid, n):
        self.released.append(n)


@pytest.fixture
def v(q, monkeypatch):                                                    # noqa: F811
    monkeypatch.setenv("MERGE_QUEUE_VERIFY", "1")
    q.chk = FakeChecker()
    q.it._checker = q.chk
    q.resume = lambda user=OWNER, ts="9.9": q.it.handle(click(cards.ACTION_QUEUE_RESUME, "queue", user=user, ts=ts))
    return q


def test_pass_does_not_pause(v):
    for p in v.cards[:3]:
        v.approve(p)
    v.finish()
    assert v.it.pump() == ["approved:applied"] * 3
    assert [c for c in v.chk.calls if c[0] == "after"] == [("after", p["id"]) for p in v.cards[:3]]
    assert v.store.meta("merge_queue_paused") in (None, "")
    assert [c[0] for c in v.ep.calls] == [p["id"] for p in v.cards[:3]]
    assert any("Merge queue finished: 3 merged." == m["text"] for m in v.slack.of("chat.postMessage"))


def test_canary_forced_fail_pauses_the_queue_and_next_merge_never_runs(v):
    v.chk.after_for[v.cards[1]["id"]] = FAIL                               # canary: the 2nd merge fails its check
    for p in v.cards[:4]:
        v.approve(p)
    v.finish()
    assert v.it.pump() == ["approved:applied", "approved:applied:unverified"]
    assert [c[0] for c in v.ep.calls] == [v.cards[0]["id"], v.cards[1]["id"]]       # the 3rd and 4th were NOT sent to Xano
    assert v.store.queue_ids() == [v.cards[2]["id"], v.cards[3]["id"]]
    assert v.store.meta("merge_queue_paused")["card"] == v.cards[1]["id"]
    note = [m for m in v.slack.of("chat.postMessage") + v.slack.of("chat.postBlocks") if "Merge queue paused" in str(m)]
    assert note and "LEFT_BEHIND" in str(note[-1]) and cards.ACTION_QUEUE_RESUME in str(note[-1])
    assert v.it.pump() == [] and len(v.ep.calls) == 2                       # the sweeper's next tick stays paused
    assert not any("Merge queue finished" in m["text"] for m in v.slack.of("chat.postMessage"))


def test_warn_also_pauses(v):
    v.chk.after_for[v.cards[0]["id"]] = WARN
    v.approve(v.cards[0]); v.approve(v.cards[1])
    v.finish()
    assert v.it.pump() == ["approved:applied:unverified"] and len(v.ep.calls) == 1
    assert v.store.meta("merge_queue_paused")


def test_a_check_that_cannot_run_pauses(v):
    v.chk.after_for[v.cards[0]["id"]] = {"ok": False, "cant": True, "text": "couldn't check (it took too long)"}
    v.approve(v.cards[0]); v.approve(v.cards[1])
    v.finish()
    assert v.it.pump() == ["approved:applied:unverified"] and len(v.ep.calls) == 1


def test_a_failed_before_read_pauses_and_nothing_is_sent(v):
    v.chk.before_ans = {"ok": False, "cant": True, "text": "couldn't check (no preview from Xano)"}
    v.approve(v.cards[0])
    v.finish()
    assert v.it.pump() == ["queued:paused"] and v.ep.calls == []
    assert v.store.queue_ids() == [v.cards[0]["id"]] and v.store.meta("merge_queue_paused")


def test_new_approvals_queue_while_paused_and_resume_runs_them(v):
    v.chk.after_for[v.cards[0]["id"]] = FAIL
    v.approve(v.cards[0])
    v.finish()
    v.it.pump()
    assert v.approve(v.cards[1]) == "queued:1" and len(v.ep.calls) == 1      # a fresh Approve is held too
    assert v.resume(user=OTHER) == "denied:not-approver" and v.store.meta("merge_queue_paused")
    assert v.resume() == "queue:resumed"
    assert [c[0] for c in v.ep.calls] == [v.cards[0]["id"], v.cards[1]["id"]]
    assert v.resume() == "noop:not-paused"


def test_flag_off_is_todays_behaviour(v, monkeypatch):
    monkeypatch.setenv("MERGE_QUEUE", "0")
    v.chk.after_for[v.cards[0]["id"]] = FAIL
    v.finish()
    assert v.approve(v.cards[0]) == "approved:applied"                       # direct merge, no queue, no checker
    assert v.chk.calls == [] and v.store.meta("merge_queue_paused") in (None, "")
    assert v.it.pump() == []


def test_queue_is_off_by_default(monkeypatch):
    monkeypatch.delenv("MERGE_QUEUE")
    assert config.merge_queue() is False
    monkeypatch.setenv("MERGE_QUEUE", "1")
    assert config.merge_queue() is True


@pytest.mark.parametrize("hm,blocked", [((7, 49), False), ((7, 50), True), ((8, 5), True), ((8, 19), True), ((8, 20), False), ((9, 45), True)])
def test_new_quiet_window_0750_0820(monkeypatch, hm, blocked):
    monkeypatch.delenv("MERGE_QUIET_WINDOWS")
    assert "07:50-08:20" in config.QUIET_DEFAULT
    why = interactions.quiet_reason(datetime(2026, 11, 28, *hm, tzinfo=timezone.utc))
    assert bool(why) is blocked
    if hm == (8, 5):
        assert "early-morning" in why


def test_queued_merge_waits_through_the_new_window_then_runs(v, monkeypatch):
    monkeypatch.delenv("MERGE_QUIET_WINDOWS")
    v.finish()
    v.it.clock = lambda: datetime(2026, 11, 28, 8, 0, tzinfo=timezone.utc)
    assert v.approve(v.cards[0]) == "queued:1" and v.ep.calls == [] and v.it.pump() == []
    v.it.clock = lambda: datetime(2026, 11, 28, 8, 25, tzinfo=timezone.utc)
    assert v.it.pump() == ["approved:applied"] and len(v.ep.calls) == 1
