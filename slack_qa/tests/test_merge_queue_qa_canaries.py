"""Independent QA canaries (not written by the builder). Each asserts the behaviour the PLAN requires; a failure = a gap."""
import collections

import cards
import merge_checker
from test_merge_queue import Ep578, _card, card_text, later, q  # noqa: F401
from test_merge_checks import rec, world  # noqa: F401
from test_pdf_dupes import live  # noqa: F401
from test_merge_queue_verify import FakeChecker, PASS, v  # noqa: F401
from test_v2 import OWNER, click


class Ep578Outcome(Ep578):
    """Ep578 whose answer for chosen card ids is partial / unknown."""
    def __init__(self, outcome_for):
        super().__init__()
        self.outcome_for = outcome_for

    def __call__(self, payload, user, pid, mode="apply", dry_run=True):
        self.calls.append((pid, mode, dry_run))
        o = self.outcome_for.get(pid)
        if o == "partial":
            return {"ok": False, "partial": True, "dry_run": False, "text": "merge stopped part-way", "result": {}}
        if o == "unknown":
            return {"ok": False, "unknown": True, "dry_run": False, "text": "can't tell whether it ran", "result": {}}
        return {"ok": True, "dry_run": False, "text": "Repointed 1 rows.", "result": {}}


def _swap_ep(v, ep):
    v.ep = ep
    v.it.apply_fns = {"merge": ep}


# C1: a queued merge that stops PART-WAY (the Sarah P. Duke case) must pause the queue
def test_C1_partial_merge_pauses_queue(v):
    _swap_ep(v, Ep578Outcome({v.cards[0]["id"]: "partial"}))
    v.approve(v.cards[0]); v.approve(v.cards[1])
    v.finish()
    out = v.it.pump()
    print("C1 pump:", out, "sent:", [c[0] for c in v.ep.calls], "paused:", v.store.meta("merge_queue_paused"))
    assert v.store.meta("merge_queue_paused"), "partial merge did not pause the queue"
    assert len(v.ep.calls) == 1, "the next merge was sent after a partial one"


# C2: a queued merge whose outcome is UNKNOWN must pause the queue
def test_C2_unknown_merge_pauses_queue(v):
    _swap_ep(v, Ep578Outcome({v.cards[0]["id"]: "unknown"}))
    v.approve(v.cards[0]); v.approve(v.cards[1])
    v.finish()
    out = v.it.pump()
    print("C2 pump:", out, "sent:", [c[0] for c in v.ep.calls])
    assert v.store.meta("merge_queue_paused"), "unknown-outcome merge did not pause the queue"
    assert len(v.ep.calls) == 1


# C3: with the queue ON and nothing running, a direct Approve must still be checked after it applies
def test_C3_direct_merge_is_checked(v):
    v.finish()                                     # nothing running, queue empty
    out = v.approve(v.cards[0])
    print("C3 out:", out, "checker calls:", v.chk.calls)
    assert ("after", v.cards[0]["id"]) in v.chk.calls, "a direct (unqueued) merge was never checked"


# C4: a direct merge that is BAD must stop merges queued behind it
def test_C4_bad_direct_merge_stops_queue(v):
    from test_merge_queue_verify import FAIL
    v.chk.after_for[v.cards[0]["id"]] = FAIL
    v.finish()
    v.approve(v.cards[0])                           # runs directly
    v.approve(v.cards[1])
    v.it.pump()
    print("C4 sent:", [c[0] for c in v.ep.calls])
    assert len(v.ep.calls) == 1, "a merge ran after a bad unchecked merge"


# C5: the real checker's report for a CLEAN merge, as batch_checker runs it (no --full manifest)
def test_C5_clean_merge_report_has_a_warning(v):
    R = merge_checker.Rep()
    merge_checker.outside(R, {"manifest": None}, {"manifest": None}, lambda t: {}, lambda t: {})
    ans = merge_checker._report(R, "after the merge")
    print("C5 real clean report:", ans)
    v.chk.after_for[v.cards[0]["id"]] = ans
    v.approve(v.cards[0]); v.approve(v.cards[1])
    v.finish()
    out = v.it.pump()
    print("C5 pump:", out, "paused:", bool(v.store.meta("merge_queue_paused")))
    assert not v.store.meta("merge_queue_paused"), "a clean merge pauses the queue (every merge will)"


# C6: while a queued merge is in its after-check (status already 'applied'), a fresh Approve must NOT merge at once
def test_C6_click_during_after_check_waits(v):
    seen = {}
    orig = v.chk.after

    def after(bid, n, payload):
        if n == v.cards[0]["id"]:
            seen["click"] = v.approve(v.cards[4])
            seen["sent_during"] = [c[0] for c in v.ep.calls]
        return orig(bid, n, payload)
    v.chk.after = after
    v.approve(v.cards[0])
    v.finish()
    v.it.pump()
    print("C6 click during after-check:", seen)
    assert v.cards[4]["id"] not in seen["sent_during"], "a merge ran while the previous one was still being checked"


# C7 canary-of-the-canary: the builder's own FAIL canary still fails when verify is OFF (proves those tests can fail)
def test_C7_builder_canary_detects_missing_verify(v, monkeypatch):
    from test_merge_queue_verify import FAIL
    monkeypatch.setenv("MERGE_QUEUE_VERIFY", "0")
    v.chk.after_for[v.cards[1]["id"]] = FAIL
    for p in v.cards[:4]:
        v.approve(p)
    v.finish()
    v.it.pump()
    # with verify off, all 4 are sent: the builder's canary assertion (only 2 sent) would fail -> good
    assert len(v.ep.calls) == 4


# ---- builder's regression tests for the QA 11-28 fixes (the QA canaries above are the independent ones) ----
FIXED = "no --full manifest on both sides: changes to rows that reference neither listing were NOT checked"


def test_fixed_warning_alone_does_not_pause_but_any_other_warn_does(v):
    v.chk.after_for[v.cards[0]["id"]] = {"ok": True, "text": "PASS", "fails": [], "warns": [FIXED], "n_warns": 1}
    v.chk.after_for[v.cards[1]["id"]] = {"ok": True, "text": "PASS", "fails": [], "warns": [FIXED, "t1 row 5 name kept"], "n_warns": 2}
    v.chk.after_for[v.cards[2]["id"]] = {"ok": True, "text": "PASS", "fails": [], "warns": [FIXED + " (changed)"], "n_warns": 1}
    for p in v.cards[:4]:
        v.approve(p)
    v.finish()
    out = v.it.pump()
    assert out == ["approved:applied", "approved:applied:unverified"]            # 1st passes, 2nd pauses, 3rd/4th never sent
    assert len(v.ep.calls) == 2 and v.store.meta("merge_queue_paused")["card"] == v.cards[1]["id"]


def test_inexact_fixed_warning_text_pauses(v):
    v.chk.after_for[v.cards[0]["id"]] = {"ok": True, "text": "PASS", "fails": [], "warns": [FIXED + " (changed)"], "n_warns": 1}
    v.approve(v.cards[0]); v.finish(); v.it.pump()
    assert v.store.meta("merge_queue_paused")


def test_error_outcome_pauses(v):
    class Fail(Ep578Outcome):
        def __call__(self, payload, user, pid, mode="apply", dry_run=True):
            self.calls.append((pid, mode, dry_run))
            return {"ok": False, "dry_run": False, "text": "refused by xano", "result": {}}
    _swap_ep(v, Fail({}))
    v.approve(v.cards[0]); v.approve(v.cards[1]); v.finish(); v.it.pump()
    assert v.store.meta("merge_queue_paused") and len(v.ep.calls) == 1


def test_partial_card_blocks_queue_even_after_resume(v):
    _swap_ep(v, Ep578Outcome({v.cards[0]["id"]: "partial"}))
    v.approve(v.cards[0]); v.approve(v.cards[1]); v.finish(); v.it.pump()
    v.resume()
    assert v.it.pump() == [] and len(v.ep.calls) == 1                           # the half-done card still blocks
    assert "half-done" in v.it._wait_reason()


def test_restart_mid_check_pauses_queue(v):
    v.store.set_meta("merge_queue_verifying", {"card": v.cards[0]["id"], "at": "2026-11-28T10:00:00+00:00"})
    v.approve(v.cards[1])                                                       # stale note from a dead process
    v.it.pump()
    assert v.store.meta("merge_queue_paused") and v.ep.calls == []
    assert not v.store.meta("merge_queue_verifying")


def test_verifying_note_cleared_after_normal_run(v):
    v.approve(v.cards[0]); v.finish(); v.it.pump()
    assert not v.store.meta("merge_queue_verifying") and not v.it._verifying_local


def test_resume_is_recorded_and_posted(v):
    v.chk.after_for[v.cards[0]["id"]] = {"ok": False, "text": "FAIL", "fails": ["x"], "warns": [], "n_warns": 0}
    v.approve(v.cards[0]); v.finish(); v.it.pump()
    v.resume()
    r = v.store.meta("merge_queue_resumed")
    assert r["by"] == OWNER and r["card"] == v.cards[0]["id"]
    assert any("resumed by" in str(m) for m in v.slack.of("chat.postMessage"))


def test_idle_first_merge_is_checked_before_and_after(v):
    v.finish()
    v.approve(v.cards[0])
    assert v.chk.calls == [("before", v.cards[0]["id"]), ("after", v.cards[0]["id"])]
