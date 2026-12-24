"""QA round 3 (2026-11-28): a restart while a merge is being checked. (1) the last/only merge cut off mid-check is announced
by the sweeper, not on the next Approve; (2) the pre-check window shows "Checking before merge" with no Cancel and a restart
in it keeps the approval and says so."""
import cards
import interactions
from test_merge_queue import Ep578, _card, card_text, later, q  # noqa: F401
from test_merge_checks import rec, world  # noqa: F401
from test_pdf_dupes import live  # noqa: F401
from test_merge_queue_verify import FakeChecker, PASS, v  # noqa: F401
from test_v2 import OWNER, click


def _restart(v):
    """A new process: same stored cards and notes, nothing held in memory."""
    return interactions.Interactions(slack=v.slack, store=v.store, apply_fns={"merge": v.ep}, sweep=False, checker=FakeChecker())


def _thread_posts(v, card):
    return [m for m in v.slack.of("chat.postMessage") if m.get("thread_ts") == card["ts"]]


def test_canary_restart_during_after_check_of_the_only_merge_is_announced_without_another_approve(v):
    v.finish()
    c = v.cards[0]
    v.store.transition(c["id"], {"pending"}, "applying", OWNER)
    v.store.transition(c["id"], {"applying"}, "applied", OWNER, result_text="Repointed 1 rows.")
    v.store.set_meta("merge_queue_verifying", {"card": c["id"], "at": "2026-11-28T10:00:00+00:00"})   # cut off mid after-check
    it2 = _restart(v)
    assert it2.sweep() == []                                          # the sweeper alone: no queue, no click
    assert v.store.meta("merge_queue_paused"), "nobody was told the last merge was never checked"
    assert not v.store.meta("merge_queue_verifying")
    assert any("don't know whether it came out right" in str(m) for m in _thread_posts(v, c)), "no note in the card's thread"
    txt = card_text(it2, v.store.get(c["id"]))
    assert "Not checked" in txt
    assert it2.pump() == [] and v.ep.calls == []


def test_not_checked_line_clears_when_resumed(v):
    v.finish()
    c = v.cards[0]
    v.store.transition(c["id"], {"pending"}, "applying", OWNER)
    v.store.transition(c["id"], {"applying"}, "applied", OWNER)
    v.store.set_meta("merge_queue_verifying", {"card": c["id"], "at": "x"})
    _restart(v).sweep()
    v.it.handle(click(cards.ACTION_QUEUE_RESUME, "queue", user=OWNER, ts="9.9"))
    assert not v.store.meta("merge_queue_paused") and "Not checked" not in card_text(v.it, v.store.get(c["id"]))


class Spy(FakeChecker):
    """Looks at the card (and lets a restart-recovery sweep run) while the pre-merge check is in progress."""
    def __init__(self, v):
        super().__init__()
        self.v, self.seen = v, None

    def before(self, bid, n, payload):
        blocks = str(cards.render(self.v.store.get(n))[1])
        self.v.it.sweep()                                              # a live check must not be mistaken for a dead one
        self.seen = (blocks, dict(self.v.store.meta("merge_queue_paused") or {}))
        return super().before(bid, n, payload)


def test_card_says_checking_with_no_cancel_during_the_pre_check_and_a_live_sweep_leaves_it_alone(v):
    spy = Spy(v)
    v.it._checker = spy
    v.approve(v.cards[0])
    v.finish()
    assert v.it.pump() == ["approved:applied"]
    blocks, paused = spy.seen
    assert "Checking before merge" in blocks and "tb_queue_cancel" not in blocks and "Approve and apply" not in blocks
    assert "Queued (position" not in blocks
    assert not paused, "a live pre-check was treated as a dead one"
    assert "checking" not in v.store.get(v.cards[0]["id"])


def test_canary_restart_in_the_pre_check_window_keeps_the_approval_and_says_so(v):
    c = v.cards[0]
    v.approve(c)
    v.finish()
    v.store.dequeue(c["id"], checking=True)                            # the pump took it off the queue ...
    v.store.set_meta("merge_queue_verifying", {"card": c["id"], "at": "x"})   # ... and the process died before it was sent
    assert v.store.get(c["id"])["status"] == "pending"
    it2 = _restart(v)
    it2.sweep()
    got = v.store.get(c["id"])
    assert got["status"] == "queued" and "checking" not in got, "the approval was lost on restart"
    assert v.store.queue_ids()[0] == c["id"]
    assert v.store.meta("merge_queue_paused") and not v.store.meta("merge_queue_verifying")
    assert any("approval is kept" in str(m) for m in _thread_posts(v, c))
    assert it2.pump() == [] and v.ep.calls == []                       # nothing merged while paused
    assert "tb_queue_cancel" in card_text(it2, got)                    # Cancel works again
    v.it.handle(click(cards.ACTION_QUEUE_RESUME, "queue", user=OWNER, ts="9.9"))
    assert [c2[0] for c2 in v.ep.calls] == [c["id"]] and v.store.get(c["id"])["status"] == "applied"


def test_restart_in_pre_check_window_of_the_last_queued_card_without_verifying_note(v):
    c = v.cards[0]
    v.approve(c)
    v.finish()
    v.store.dequeue(c["id"], checking=True)                            # marker only
    _restart(v).sweep()
    assert v.store.get(c["id"])["status"] == "queued" and v.store.meta("merge_queue_paused")
