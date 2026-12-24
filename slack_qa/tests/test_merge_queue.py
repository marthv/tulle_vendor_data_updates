"""Merge approval queue (owner 2026-11-28: "the fact that these are one at a time is not ideal").

Approve while a merge or undo is running (in this bot, or ep578's lock refusal) -> the card is queued, then run one by one
in approval order, each re-checked against live data at its turn exactly as a click would be."""
from datetime import datetime, timezone

import pytest

import appliers
import cards
import config
import interactions
from proposals import Store
from test_merge_checks import rec, world  # noqa: F401
from test_pdf_dupes import live  # noqa: F401
from test_v2 import OTHER, OWNER, RecSlack, click

BUSY = {"ok": False, "dry_run": False, "unknown": True, "busy": True, "text": appliers.RUNNING_TEXT, "result": {}}


class Ep578:
    """Stands in for appliers.merge: records the order of real calls; `busy` answers with ep578's lock refusal."""
    def __init__(self):
        self.calls, self.busy = [], 0

    def __call__(self, payload, user, pid, mode="apply", dry_run=True):
        if self.busy:
            self.busy -= 1
            return dict(BUSY)
        dry_run = dry_run or config.merge_dry_run()
        self.calls.append((pid, mode, dry_run))
        return {"ok": True, "dry_run": dry_run, "text": "Repointed 1 rows.", "result": {}}


def _card(store, slack, n):
    p = store.create("merge", f"t{n}", "w", "why", "n", {"survivor": f"V{n}a", "losers": [f"V{n}b"], "counts": {}},
                     key=f"k{n}", plain={"headline": f"h{n}", "why": "Asked for in Slack.", "happens": "z."})
    interactions.post_proposal(slack, store, "CDEDUPE", p)
    return store.get(p["id"])


@pytest.fixture
def q(live, tmp_path):                                                    # noqa: F811
    class Q:
        pass
    w = Q()
    w.store, w.slack, w.ep = Store(), RecSlack(), Ep578()
    w.it = interactions.Interactions(slack=w.slack, store=w.store, apply_fns={"merge": w.ep}, sweep=False)
    w.running = _card(w.store, w.slack, 0)
    w.store._data["proposals"][w.running["id"]]["status"] = "applying"     # another approver's merge is running
    w.cards = [_card(w.store, w.slack, n) for n in range(1, 6)]
    w.approve = lambda p, user=OWNER: w.it.handle(click(cards.ACTION_APPROVE, p["id"], user=user, ts=p["ts"]))
    w.cancel = lambda p, user=OWNER: w.it.handle(click(cards.ACTION_QUEUE_CANCEL, p["id"], user=user, ts=p["ts"]))
    w.get = lambda p: w.store.get(p["id"])

    def finish():                                                       # the running merge ends
        w.store.transition(w.running["id"], {"applying"}, "applied", OTHER)
    w.finish = finish
    return w


def later(q, seconds):
    from datetime import timedelta
    t = datetime.now(timezone.utc) + timedelta(seconds=seconds)
    q.it.clock = lambda: t


def card_text(it, p):
    it._refresh(p)
    return str(it.slack.of("chat.update")[-1]["blocks"])


def test_five_approved_while_one_runs_all_run_in_order_with_no_refusals(q):
    assert [q.approve(p) for p in q.cards] == [f"queued:{n}" for n in range(1, 6)]
    assert q.ep.calls == []                                             # nothing sent to Xano while the other one runs
    assert all(q.get(p)["status"] == "queued" for p in q.cards)
    txt = card_text(q.it, q.get(q.cards[2]))
    assert "Queued (position 3) - will run automatically" in txt and "tb_queue_cancel" in txt
    assert "Approve and apply" not in txt and cards.validate(cards.render(q.get(q.cards[2]))[1]) == []
    assert q.it.pump() == []                                            # still running: waits
    q.finish()
    assert q.it.pump() == ["approved:applied"] * 5
    assert [c[0] for c in q.ep.calls] == [p["id"] for p in q.cards] and all(c[2] is False for c in q.ep.calls)
    assert all(q.get(p)["status"] == "applied" and q.get(p)["decided_by"] == OWNER for p in q.cards)
    done = [m["text"] for m in q.slack.of("chat.postMessage") if "Merge queue finished" in m["text"]]
    assert done == ["Merge queue finished: 5 merged."]
    assert q.store.queue_ids() == [] and q.it.pump() == []              # posted once


def test_ep578_lock_refusal_queues_instead_of_failing(q):
    q.finish()                                                          # the bot sees nothing running...
    q.ep.busy = 1                                                       # ...but Xano is busy with a merge from elsewhere
    assert q.approve(q.cards[0]) == "queued:1:busy"
    assert q.approve(q.cards[1]) == "queued:2"                          # behind it, never sent while others wait
    assert q.get(q.cards[0])["status"] == "queued" and q.ep.calls == []
    assert any("Xano is running another merge, so nothing was written" in m["text"]
               for m in q.slack.of("chat.postEphemeral"))
    assert q.it.pump() == []                                            # Xano is asked again after a minute, not at once
    later(q, 61)
    assert q.it.pump() == ["approved:applied", "approved:applied"]
    assert [c[0] for c in q.ep.calls] == [q.cards[0]["id"], q.cards[1]["id"]]


def test_still_busy_at_its_turn_keeps_its_place(q):
    q.approve(q.cards[0])
    q.approve(q.cards[1])
    q.finish()
    q.ep.busy = 1
    assert q.it.pump() == ["queued:1:busy"]                             # first again, the queue waits for the next tick
    assert q.store.queue_ids() == [q.cards[0]["id"], q.cards[1]["id"]]
    later(q, 61)
    assert q.it.pump() == ["approved:applied", "approved:applied"]


def test_busy_refusal_is_only_ep578s_nothing_written_lock():
    msg = "Another merge or undo is running right now (me1). Nothing was written. Wait for it to finish, then press Re-check."
    assert appliers.is_busy_refusal({"ok": False, "http": 400, "error": msg}, "me2")
    assert not appliers.is_busy_refusal({"ok": False, "http": 400, "error": msg}, "me1")      # it's this card running
    assert not appliers.is_busy_refusal({"ok": False, "unknown": True, "error": "ReadTimeout"}, "me2")
    assert not appliers.is_busy_refusal({"ok": False, "http": 400, "error": "This merge is already running."}, "me2")
    assert not appliers.is_busy_refusal({"ok": True, "status": "running"}, "me2")


def test_restart_mid_queue_resumes_in_order(q, tmp_path):
    for p in q.cards[:3]:
        q.approve(p)
    q.finish()
    q.ep.busy = 0
    # first one runs, then the process dies: a new store + Interactions read proposals.json from the volume
    q.store._data["queue"] = q.store._data["queue"][:1]                  # even a half-written order list is re-hydrated
    q.store._save()
    store2 = Store()
    it2 = interactions.Interactions(slack=q.slack, store=store2, apply_fns={"merge": q.ep}, sweep=False)
    assert store2.queue_ids() == [p["id"] for p in q.cards[:3]]
    assert it2.pump() == ["approved:applied"] * 3
    assert [c[0] for c in q.ep.calls] == [p["id"] for p in q.cards[:3]]


def test_restart_while_a_queued_merge_was_applying_never_reruns_it(q):
    q.approve(q.cards[0])
    q.approve(q.cards[1])
    q.finish()
    st = q.store._data
    st["proposals"][q.cards[0]["id"]]["status"] = "applying"            # its turn came, then the process died mid-merge
    st["queue"] = [q.cards[1]["id"]]
    st["proposals"][q.cards[0]["id"]]["status_at"] = "2026-01-01T00:00:00+00:00"
    q.store._save()
    store2 = Store()
    it2 = interactions.Interactions(slack=q.slack, store=store2, apply_fns={"merge": q.ep}, sweep=True)
    assert store2.get(q.cards[0]["id"])["status"] == "unknown"           # Re-check, as before; never re-sent
    assert it2.pump() == [] and q.ep.calls == []                         # QA 11-28: an unknown card blocks the queue until Re-check
    store2._data["proposals"][q.cards[0]["id"]]["status"] = "applied"     # (what Re-check does once Xano confirms it)
    assert it2.pump() == ["approved:applied"]
    assert [c[0] for c in q.ep.calls] == [q.cards[1]["id"]]


@pytest.mark.parametrize("at,label,until", [((9, 45), "nightly rebuild", (10, 0)), ((14, 12), "hourly sync", (14, 20))])
def test_quiet_window_waits_then_runs(q, monkeypatch, at, label, until):
    monkeypatch.delenv("MERGE_QUIET_WINDOWS")                           # the defaults
    q.finish()
    q.it.clock = lambda: datetime(2026, 11, 28, *at, tzinfo=timezone.utc)
    assert q.approve(q.cards[0]) == "queued:1" and q.ep.calls == []
    assert any(label in m["text"] for m in q.slack.of("chat.postEphemeral"))
    assert q.it.pump() == []
    assert label in card_text(q.it, q.get(q.cards[0]))                   # the card says what it's waiting for
    q.it.clock = lambda: datetime(2026, 11, 28, *until, tzinfo=timezone.utc)
    assert q.it.pump() == ["approved:applied"] and len(q.ep.calls) == 1


def test_hold_waits(q, monkeypatch):
    q.finish()
    monkeypatch.setenv("MERGE_HOLD", "PDF batch running")
    assert q.approve(q.cards[0]) == "queued:1" and q.it.pump() == []
    monkeypatch.delenv("MERGE_HOLD")
    assert q.it.pump() == ["approved:applied"]


def test_cancel_takes_it_out(q):
    for p in q.cards[:3]:
        q.approve(p)
    assert q.cancel(q.cards[0], user=OTHER) == "denied:not-approver" and q.get(q.cards[0])["status"] == "queued"
    assert q.cancel(q.cards[0]) == "queue:cancelled"
    c0 = q.get(q.cards[0])
    assert c0["status"] == "pending" and "Taken out of the merge queue" in c0["queue_note"]
    assert "Approve and apply" in str(cards.render(c0)[1]) and "Taken out" in str(cards.render(c0)[1])
    assert q.store.queue_position(q.cards[1]["id"]) == 1
    assert q.cancel(q.cards[0]) == "noop:pending"
    q.finish()
    assert q.it.pump() == ["approved:applied"] * 2
    assert [c[0] for c in q.ep.calls] == [q.cards[1]["id"], q.cards[2]["id"]]


def test_only_approvers_can_queue(q):
    assert q.approve(q.cards[0], user=OTHER) == "denied:not-approver" and q.store.queue_ids() == []


def test_dry_run_merges_are_never_queued(q, monkeypatch):
    monkeypatch.setenv("DEDUPE_DRY_RUN", "1")
    assert q.approve(q.cards[0]) == "approved:dry_run" and q.store.queue_ids() == []


def test_queue_off_keeps_the_old_behaviour(q, monkeypatch):
    monkeypatch.setenv("MERGE_QUEUE", "0")
    assert q.approve(q.cards[0]) == "approved:applied"                  # ep578's own lock is the guard, as before


def test_double_click_queues_once(q):
    assert q.approve(q.cards[0]) == "queued:1"
    assert q.approve(q.get(q.cards[0])).startswith("noop") and q.store.queue_ids() == [q.cards[0]["id"]]


# --- a pair that changed between approve and run: re-checked live at its turn, never applied --------------------------
def _block_world(world):                                                    # noqa: F811
    r = world.store.create("merge", "r", "w", "why", "n", {"survivor": "V8", "losers": ["V9"], "counts": {}}, key="r")
    world.store._data["proposals"][r["id"]]["status"] = "applying"
    return lambda: world.store.transition(r["id"], {"applying"}, "applied", OTHER)


def test_price_changed_while_queued_needs_a_recheck(world):                 # noqa: F811
    finish = _block_world(world)
    assert world.approve() == "queued:1" and world.sent.body is None
    world.answer = rec(200, alert=True, stamp="s2")                         # what couples would see moved meanwhile
    finish()
    out = world.it.pump()
    assert out == ["recheck-needed:price:moved"] and world.sent.body is None
    p = world.get()
    assert p["status"] == "pending" and "Needs a re-check" in p["queue_note"] and "price couples would see" in \
        p["queue_note"]
    body = str(cards.render(p)[1])
    assert "Needs a re-check" in body and "Approve and apply" in body
    done = [m["text"] for m in world.slack.of("chat.postMessage") if "Merge queue finished" in m["text"]]
    assert done == ["Merge queue finished: 0 merged, 1 needs a re-check."]
    assert world.approve() == "approved:applied"                            # seen again and approved: goes ahead


def test_listing_changed_while_queued_needs_a_recheck(world):               # noqa: F811
    finish = _block_world(world)
    assert world.approve() == "queued:1"
    world.x.tables[11] = [r for r in world.x.tables[11] if r["Vendor_ID"] != "V2"]     # the duplicate is gone
    finish()
    assert world.it.pump() == ["recheck-needed:rules:refused"] and world.sent.body is None
    assert "doesn't exist any more" in world.get()["queue_note"]


def test_unchanged_pair_runs_with_the_card_the_approver_saw(world):         # noqa: F811
    finish = _block_world(world)
    assert world.approve() == "queued:1"
    finish()
    assert world.it.pump() == ["approved:applied"] and world.sent.body["hide_pdf_ids"] == ["P2"]
    assert world.sent.body["mode"] == "apply" and "expected_state" in world.sent.body
