"""The two written gaps of MERGE_QUEUE_KEEP_GOING (QA_SLICE5_ROUND2, objections 1 and 2), and an exhaustive kill-and-recover run:
no merge is sent twice without a person's press. In memory and on a temp disk only: no Xano, no Slack, no network."""
import os
import time

import pytest

from test_keep_going_round2_1226 import Died, Dying, boot, die
from test_keep_going_suite_1226 import (BEFORE_CANT, CH, SMALL, Chk, _no_network, kg, on, paused,  # noqa: F401
                                        switch, tick)
from test_pdf_dupes import live  # noqa: F401
from test_v2 import OWNER

HALF = {"ok": False, "partial": True, "dry_run": False, "text": "Stopped half-way.", "result": {}}
BUSY = {"ok": False, "busy": True, "dry_run": False, "text": "Another merge is running. Nothing was written."}
SAME = {"stamp": "s2"}


def _resume(w):
    return w.it.resume_command(OWNER, CH, None, "9.9")


def _cut_after_send(w, forget=()):
    """Pump until the card is stored as half done, then the process dies. `forget`: meta keys an older version never wrote."""
    disk = {}
    with pytest.MonkeyPatch.context() as mp:
        real = w.store.transition

        def transition(pid, frm, to, *a, **k):
            got = real(pid, frm, to, *a, **k)
            if to == "partial":
                disk["at"] = w.store.path.read_bytes()
                raise Died()
            return got
        mp.setattr(w.store, "transition", transition)
        with pytest.raises(Died):
            w.it.pump()
    w.store.path.write_bytes(disk["at"])
    boot(w, Chk())
    for key in forget:
        w.store._data["meta"].pop(key, None)
    w.store._save()


def _as_old_code(w, pid):
    """What the code before the send mark left behind: no send mark, no send time in the turn marker."""
    w.store._data["meta"].pop("merge_queue_sent", None)
    w.store._data["proposals"][pid]["checking"].pop("decided_at", None)
    w.store._save()


# --- gap 1: cut under the older code, then the new code with the switch on -------------------------------------------------------------
def test_gap1_half_done_without_a_send_mark_is_not_sent_again(kg, on):
    first, second = kg.add(1), kg.add(2)
    kg.queue([first, second])
    kg.ep.result[first] = dict(HALF)
    _cut_after_send(kg)
    _as_old_code(kg, first)
    kg.ep.result.clear()
    kg.it.sweep()
    kg.it.pump()
    assert kg.ep.sent == [first], f"sent again with nobody pressing anything: {kg.ep.sent}"
    assert paused(kg)


def test_gap1_a_resume_of_a_half_done_merge_cut_under_the_older_code_is_not_sent_again(kg, on):
    first = kg.add(1)
    kg.queue([first])
    kg.ep.result[first] = dict(HALF)
    kg.it.pump()
    assert kg.store.get(first)["status"] == "partial"
    kg.it._approve(kg.store.get(first), OWNER, CH, None)          # a person presses Resume merge: it waits behind the pause
    assert kg.ep.sent == [first]
    with pytest.MonkeyPatch.context() as mp:
        disk, real = {}, kg.store.transition

        def transition(pid, frm, to, *a, **k):
            got = real(pid, frm, to, *a, **k)
            if to == "partial":
                disk["at"] = kg.store.path.read_bytes()
                raise Died()
            return got
        mp.setattr(kg.store, "transition", transition)
        with pytest.raises(Died):
            _resume(kg)                                           # the second send, pressed by a person
    kg.store.path.write_bytes(disk["at"])
    boot(kg, Chk())
    _as_old_code(kg, first)
    kg.ep.result.clear()
    kg.it.sweep()
    kg.it.pump()
    assert kg.ep.sent == [first, first], f"sent again with nobody pressing anything: {kg.ep.sent}"
    assert paused(kg)


def test_a_sent_merge_that_recheck_calls_not_recorded_is_not_sent_again_by_itself(kg, on):
    """Died between the send and the stored answer; a person presses Re-check and the server says nothing is recorded. The card
    still carries the marker of that turn: the recovery must not take it for "never sent" and send it."""
    first, second = kg.add(1), kg.add(2)
    kg.queue([first, second])
    _die_in_send(kg, kg.it.pump)
    boot(kg, Chk())
    kg.it.sweep()
    _to_unknown(kg, first)
    kg.it.store.transition(first, {"unknown"}, "pending", OWNER)  # what Re-check does with "none"
    kg.it.store.set_meta("merge_queue_paused", "")                # the person had resumed for the other cards
    kg.it.store.set_meta("merge_queue_sent", second)              # and another card has had its turn since
    kg.it.sweep()
    kg.it.pump()
    assert kg.ep.sent == [first], f"sent again with nobody pressing anything: {kg.ep.sent}"
    assert paused(kg)


# --- gap 2: the price moved a little on the turn that was cut ---------------------------------------------------------------------------
@pytest.mark.parametrize("new", [SAME, SMALL], ids=["no change for couples", "small change"])
def test_gap2_resume_finishes_a_half_done_merge_after_the_price_moved(kg, on, new):
    first, second = kg.add(1), kg.add(2)
    kg.queue([first, second])
    kg.prices[kg.sv(first)] = new
    kg.ep.result[first] = dict(HALF)
    _cut_after_send(kg)
    kg.ep.result.clear()
    kg.it.sweep()
    assert paused(kg) and kg.ep.sent == [first]
    assert _resume(kg) == "queue:resumed"
    assert kg.ep.sent == [first, first, second], f"Resume did not finish the half-done merge: {kg.ep.sent}"
    assert kg.store.get(first)["status"] == "applied"
    assert "was not merged" not in str(kg.store.get(first).get("queue_note") or "").lower()


def test_gap2_switch_turned_off_before_the_restart_resume_still_finishes(kg, on, monkeypatch):
    first = kg.add(1)
    kg.queue([first])
    kg.prices[kg.sv(first)] = SAME
    kg.ep.result[first] = dict(HALF)
    _cut_after_send(kg)
    monkeypatch.delenv("MERGE_QUEUE_KEEP_GOING")
    kg.ep.result.clear()
    kg.it.sweep()
    assert paused(kg)
    _resume(kg)
    assert kg.ep.sent == [first, first] and kg.store.get(first)["status"] == "applied"


# --- exhaustive: kill at every store write and every send, then recover, in every order ------------------------------------------------
def _scenario(kg, kind):
    first, second = kg.add(1), kg.add(2)
    kg.queue([first, second])
    if kind == "half":
        kg.ep.result[first] = dict(HALF)
    elif kind == "cant-check":
        kg.chk.before_for = {first: [BEFORE_CANT, {"ok": True, "text": "fine"}]}
    elif kind == "price-moved-half":
        kg.ep.result[first] = dict(HALF)
        kg.prices[kg.sv(first)] = SAME
    elif kind == "busy":
        kg.ep.busy_once = {first}
    elif kind == "unknown":
        kg.ep.result[first] = {"ok": False, "unknown": True, "text": "no answer", "result": {}}
    return first, second


def _kill_at(kg, k, fn):
    """Run fn; the process dies at its k-th kill point: just after a store write, or just after a send left the bot and before
    its answer is stored. False = fn finished first."""
    n, disk = [0], {}

    def point():
        n[0] += 1
        if n[0] == k:
            disk["at"] = kg.store.path.read_bytes()
            raise Died()

    with pytest.MonkeyPatch.context() as mp:
        real_save, ep = kg.store._save, kg.it.apply_fns["merge"]

        def save():
            for attempt in range(20):            # Windows: a scanner can hold the state file for a moment (WinError 5)
                try:
                    real_save()
                    break
                except PermissionError:
                    if attempt == 19:
                        raise
                    time.sleep(0.05)
            point()

        def send(*a, **kw):
            got = ep(*a, **kw)
            point()
            return got
        mp.setattr(kg.store, "_save", save)
        kg.it.apply_fns = {"merge": send}
        try:
            fn()
        except Died:
            pass
        finally:
            kg.it.apply_fns = {"merge": ep}
    if disk:
        kg.store.path.write_bytes(disk["at"])
        return True
    return False


def _die_in_send(kg, fn):
    disk, ep = {}, kg.it.apply_fns["merge"]

    def send(*a, **kw):
        ep(*a, **kw)
        disk["at"] = kg.store.path.read_bytes()
        raise Died()
    kg.it.apply_fns = {"merge": send}
    with pytest.raises(Died):
        fn()
    kg.store.path.write_bytes(disk["at"])


def _to_unknown(kg, pid):
    """What the start-up sweep does once a card has sat on "Applying" for long enough."""
    if kg.store.get(pid)["status"] == "applying":
        kg.store.sweep_stale(-1)


class BusyEp:
    """The endpoint stand-in, plus a "busy, nothing was written" first answer for the cards in busy_once."""
    def __init__(self, ep):
        self.ep, self.sent, self.result, self.busy_once = ep, ep.sent, ep.result, set()

    def __call__(self, payload, user, pid, mode="apply", dry_run=True):
        if pid in self.busy_once:
            self.busy_once.discard(pid)
            return dict(BUSY)                                     # nothing was written: not counted as a send
        return self.ep(payload, user, pid, mode, dry_run)


# GAPS_FULL=1 puts the second death at every kill point (tens of minutes); the suite takes a few of them
FULL = os.environ.get("GAPS_FULL") == "1"
SECOND_DEATHS = (0, 1, 2, 4, 7)
KINDS = ["ok", "half", "cant-check", "price-moved-half", "busy", "unknown"]


def _quiet(kg):
    """Only what the bot does by itself: the start-up sweep, stuck cards turning unknown, the pump, the clock."""
    for d in (0, 125, 305, 905):
        if d:
            tick(kg, d)
        kg.store.sweep_stale(-1)
        kg.it.sweep()
        kg.it.pump()


def _recheck_all(kg, says):
    """A person presses Re-check on every unknown card (not an approval of anything)."""
    kg.it.status_fns = {"merge": lambda p: {"state": says, "text": f"check says {says}"}}
    for p in kg.store.all():
        if p.get("status") == "unknown":
            kg.it._recheck(p, OWNER, CH, None)


@pytest.mark.parametrize("verify", ["1", "0"], ids=["checks-on", "checks-off"])
@pytest.mark.parametrize("says", ["none", "partial", "applied"])
@pytest.mark.parametrize("kind", KINDS)
@pytest.mark.parametrize("going", ["on", "off"], ids=["keep-on", "keep-off"])
def test_no_merge_is_sent_twice_without_a_press(kg, on, monkeypatch, going, kind, verify, says):
    """A death at every kill point, then a second death at every kill point after the restart. What runs afterwards: only what
    the bot does by itself, then a person's Re-check of unknown cards, then by itself again. Nobody approves or resumes anything
    after the first death, so each card may be sent once at most."""
    monkeypatch.setenv("MERGE_QUEUE_VERIFY", verify)
    monkeypatch.setenv("XANO_MERGE_RECHECK_GRACE", "0")
    if going == "off":
        monkeypatch.delenv("MERGE_QUEUE_KEEP_GOING", raising=False)
    ep = BusyEp(kg.ep)
    kg.ep = ep
    kg.it.apply_fns = {"merge": ep}
    first, second = _scenario(kg, kind)
    start_disk, start_prices = kg.store.path.read_bytes(), dict(kg.prices)
    start_before = dict(kg.chk.before_for)
    busy = set(ep.busy_once)

    def process(chk):
        boot(kg, chk)

    def everything():
        _quiet(kg)
        _recheck_all(kg, says)
        _quiet(kg)

    def reset():
        kg.store.path.write_bytes(start_disk)
        kg.prices.clear()
        kg.prices.update(start_prices)
        ep.sent.clear()
        ep.busy_once = set(busy)
        chk = Chk()
        chk.before_for = {k: list(v) if isinstance(v, list) else v for k, v in start_before.items()}
        process(chk)

    bad, runs = [], 0
    for k1 in range(1, 80):
        reset()
        if not _kill_at(kg, k1, everything):
            break
        disk, sent, still_busy = kg.store.path.read_bytes(), list(ep.sent), set(ep.busy_once)
        for k2 in (range(0, 80) if FULL else SECOND_DEATHS):
            kg.store.path.write_bytes(disk)
            ep.sent[:] = sent
            ep.busy_once = set(still_busy)
            process(kg.chk)
            died = _kill_at(kg, k2, everything) if k2 else False
            if died:
                process(kg.chk)
            everything()
            runs += 1
            if len(ep.sent) != len(set(ep.sent)):
                bad.append((k1, k2, list(ep.sent)))
            if k2 and not died:
                break
    assert runs > 20, runs
    assert bad == [], f"{len(bad)} of {runs} runs sent a merge twice, first: {bad[:4]}"
