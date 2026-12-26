"""2026-12-26, read-only reproduction of why the merge queue halts (spec 2026-12-21-tulle-bot-acts, bar line 1).

Written BEFORE any fix: every test here passes on unchanged main (adf5db5) and shows one way that a single pair stops
every merge behind it until a person presses Resume. Nothing here is a wish; it is today's behaviour, written down.

  H1  a pair fails its BEFORE check (nothing was sent): the whole queue pauses, the same pair goes back to the FRONT,
      and every Resume fails on it again. The pairs behind it never run.
  H2  the BEFORE check cannot run once (Xano slow): same pause, same loop until a person presses Resume.
  H3  the bot restarts during a BEFORE check (nothing was sent): the queue pauses. Every push to main restarts the bot.
  H4  the price answer differs from the one stored on the card: the pair is not merged and waits for a new Approve.
      The queue carries on, but a run of such cards ends "0 merged" (the 2026-12-22 runs: 4 of 5 outcomes).
  H5  one AFTER check that warns or fails (the merge was applied): the queue pauses and the rest wait for a person.
"""
import cards
import interactions
import merge_checks
from test_merge_queue import Ep578, _card, card_text, later, q  # noqa: F401
from test_merge_checks import rec, world  # noqa: F401
from test_pdf_dupes import live  # noqa: F401
from test_merge_queue_verify import FAIL, WARN, FakeChecker, v  # noqa: F401
from test_v2 import OWNER, click

import pytest


@pytest.fixture(autouse=True)
def _switch_off(monkeypatch):
    monkeypatch.delenv("MERGE_QUEUE_KEEP_GOING", raising=False)      # this file is today's behaviour: the new switch is off


BEFORE_FAIL = {"ok": False, "text": "before the merge: FAIL (a row is already on the kept listing)", "fails": ["DUP | t43 | 7"]}
BEFORE_CANT = {"ok": False, "cant": True, "text": "couldn't check (ReadTimeout)"}


class PerCard(FakeChecker):
    """before answers per card id; anything not listed passes."""
    def __init__(self, before_for):
        super().__init__()
        self.before_for = before_for

    def before(self, bid, n, payload):
        self.calls.append(("before", n))
        return dict(self.before_for.get(n, {"ok": True, "text": "before"}))


def _paused(v):  # noqa: F811
    return v.store.meta("merge_queue_paused") or {}


def test_h1_one_before_check_failure_stops_every_merge_behind_it_and_resume_loops(v):  # noqa: F811
    bad, good1, good2 = v.cards[0], v.cards[1], v.cards[2]
    v.chk = PerCard({bad["id"]: BEFORE_FAIL})
    v.it._checker = v.chk
    for p in (bad, good1, good2):
        v.approve(p)
    v.finish()
    assert v.it.pump() == ["queued:paused"]
    assert _paused(v).get("card") == bad["id"]
    assert v.store.queue_ids() == [bad["id"], good1["id"], good2["id"]]      # the failed pair is FIRST again
    assert v.ep.calls == []                                                 # nothing sent, for any of the three
    for _ in range(3):                                                      # three Resumes: the same pair, the same pause
        assert v.resume() == "queue:resumed"
        assert _paused(v).get("card") == bad["id"]
        assert v.store.queue_ids()[0] == bad["id"]
    assert v.ep.calls == []                                                 # the two good pairs never ran
    assert [c for c in v.chk.calls if c[1] != bad["id"]] == []              # ...and were never even checked


def test_h2_a_check_that_cannot_run_once_pauses_until_a_person_resumes(v):  # noqa: F811
    slow, good = v.cards[0], v.cards[1]
    v.chk = PerCard({slow["id"]: BEFORE_CANT})
    v.it._checker = v.chk
    v.approve(slow); v.approve(good)
    v.finish()
    assert v.it.pump() == ["queued:paused"] and v.ep.calls == []
    v.chk.before_for.clear()                                                # Xano is fine again a minute later...
    later(v, 600)
    assert v.it.pump() == [] and v.ep.calls == []                           # ...but nothing runs by itself, however long it waits
    assert v.resume() == "queue:resumed"                                    # only a person's press restarts it
    assert [c[0] for c in v.ep.calls] == [slow["id"], good["id"]]


def test_h3_a_restart_during_a_before_check_pauses_the_queue_though_nothing_was_sent(v):  # noqa: F811
    c, nxt = v.cards[0], v.cards[1]
    v.approve(c); v.approve(nxt)
    v.finish()
    v.store.dequeue(c["id"], checking=True)                                 # the pump took it for its pre-check, then the process died
    it2 = interactions.Interactions(slack=v.slack, store=v.store, apply_fns={"merge": v.ep}, sweep=False, checker=FakeChecker())
    it2.sweep()
    assert v.store.meta("merge_queue_paused"), "a restart in the pre-check did not pause"
    assert v.store.queue_ids() == [c["id"], nxt["id"]]                      # approval kept, but...
    assert it2.pump() == [] and v.ep.calls == []                            # ...both wait for a person


def test_h4_a_changed_price_answer_bounces_the_pair_to_a_person_and_merges_nothing(v, monkeypatch):  # noqa: F811
    seen = []
    monkeypatch.setattr(interactions.Interactions, "_pdf_gate",
                        lambda self, p, user, chan, thread, block_id: (seen.append(p["id"]) or "price:moved") if seen.count(p["id"]) >= 1
                        or seen.append(p["id"]) else None)
    # the first look (the click) passes, the look at its turn says the price answer changed
    a, b = v.cards[0], v.cards[1]
    v.approve(a); v.approve(b)
    v.finish()
    out = v.it.pump()
    assert out == ["recheck-needed:price:moved", "recheck-needed:price:moved"]
    assert v.ep.calls == [] and not v.store.meta("merge_queue_paused")      # not a pause, but nothing merged
    assert v.get(a)["status"] == "pending" and "Needs a re-check" in card_text(v.it, v.get(a))
    done = [m["text"] for m in v.slack.of("chat.postMessage") if "Merge queue finished" in m["text"]]
    assert done == ["Merge queue finished: 0 merged, 2 need a re-check."]


def test_h4b_moved_is_true_for_any_difference_however_small():
    old = {"cant": False, "stamp": "abc", "alert": False}
    assert merge_checks.moved(old, dict(old, stamp="abd"))                  # no size, no direction: any change bounces
    assert merge_checks.moved({"cant": True, "stamp": "failed", "after_total": None}, {"cant": False, "stamp": "abc"})   # 12-22: stored "can't compute"


def test_h5_one_after_check_warning_stops_the_rest(v):  # noqa: F811
    v.chk.after_for[v.cards[0]["id"]] = WARN
    for p in v.cards[:4]:
        v.approve(p)
    v.finish()
    assert v.it.pump() == ["approved:applied:unverified"]
    assert len(v.ep.calls) == 1 and len(v.store.queue_ids()) == 3           # three approved merges wait for a person
