"""GATE, written by the checker BEFORE the fix (spec 2026-12-26-tulle-bot-tools, slice 5). In memory only: no Xano, no Slack, no network.

The fault, on db8b90d: a merge is sent and stops half done. The bot dies after "partial" is stored on the card and before the queue has
finished pausing. On the next start-up _recover_restart (1) posts "Nothing was changed", which is false, and (2) puts the card back in the
queue as if it had been "pending", so Resume can turn it into an ordinary open card and send the next merge.

Two instants of death are tried, because the card on disk looks the same in both (status "partial", marker "checking" still there):
  before-pause  just after "partial" is stored, no pause stored yet
  during-pause  the pause is stored, and its note is being posted

What must hold (each test name starts with its letter)
  A  the pause note after the restart is true: not "nothing was changed"; says half done; points to Resume and Undo
  B  the card stays half done through the restart, Resume, and Cancel; never an ordinary open card
  C  switch ON, Resume, before-check fails: paused, next merge not sent, card half done with Undo
  D  switch ON, Resume, before-check passes: sent once more, not twice, and checked afterwards
  E  switch OFF: paused, nothing sent (as on main), and the note is the true one
  F  controls, green before and after the fix: nothing-sent restarts keep today's wording; a card that was already half done when its turn
     began behaves as on db8b90d

"Half done" below means: status "partial", or waiting in the queue with "partial" as the status it goes back to.

TWO WRONG FIXES this gate must catch (each was really applied to a scratch copy and run)
  1. Only the note is changed to a half-done wording; the card is still queued as if it had been "pending".
     20 of 32 still red: all of B and C. (A, D, E and F are green.)
  2. The card is put back as "partial" but the queue is not paused (`if keep: continue` for it too), note untouched.
     12 of 32 still red: A, one of B, C (the card's words and the pause), D (sent again with nobody pressing Resume), E's note.
Not enough either: a true note plus "put it back as partial". 6 still red, all in C: when the before-check of a half-done card fails,
_approve_inner writes "Skipped ...: nothing was changed" on it and stores no pause. A trial fix that also handles that passes all 32.
"""
import re

import pytest

import cards
from test_keep_going_round2_1226 import Died, Dying, boot, die
from test_keep_going_suite_1226 import (BEFORE_FAIL, BEFORE_PAIR, CH, SWITCH, Chk, _no_network, kg, on, pause_posts,  # noqa: F401
                                        paused, switch)
from test_pdf_dupes import live, press  # noqa: F401
from test_v2 import OWNER

HALF = {"ok": False, "partial": True, "dry_run": False, "text": "Stopped half-way.", "result": {}}
FALSE_NOTE = re.compile(r"nothing (was|has been) changed", re.I)
BOTH_DEATHS = pytest.mark.parametrize("death", ["before-pause", "during-pause"])
SWITCHES = pytest.mark.parametrize("value", [None, "1"], ids=["switch-off", "switch-on"])


# --- helpers --------------------------------------------------------------------------------------------------------------------------
def _run_until_death(w, death):
    """Pump until the process dies at the chosen instant; the disk is put back to exactly how it was then."""
    disk = {}

    def kill():
        disk["at"] = w.store.path.read_bytes()
        raise Died()

    with pytest.MonkeyPatch.context() as mp:
        if death == "before-pause":
            real = w.store.transition

            def transition(pid, frm, to, *a, **k):
                got = real(pid, frm, to, *a, **k)
                if to == "partial":
                    kill()
                return got
            mp.setattr(w.store, "transition", transition)
        else:
            real_post = w.slack.post_blocks

            def post_blocks(chan, text, *a, **k):
                if "Merge queue paused" in text:
                    kill()
                return real_post(chan, text, *a, **k)
            mp.setattr(w.slack, "post_blocks", post_blocks)
        with pytest.raises(Died):
            w.it.pump()
    w.store.path.write_bytes(disk["at"])


def _cut_half_done(kg, death):
    """Card 1 was sent and is half done when the bot dies; card 2 waits behind it. A new process has started and swept once."""
    first, second = kg.add(1), kg.add(2)
    kg.queue([first, second])
    kg.ep.result[first] = dict(HALF)
    _run_until_death(kg, death)
    kg.ep.result.clear()
    boot(kg, Chk())
    got = kg.store.get(first)                                       # the planted state is the one described above
    assert kg.ep.sent == [first] and got["status"] == "partial" and got.get("checking"), got["status"]
    assert bool(paused(kg)) is (death == "during-pause")
    kg.it.sweep()
    return first, second


def _resume(kg):
    return kg.it.resume_command(OWNER, CH, None, "9.9")


def _half_done(kg, pid):
    p = kg.store.get(pid)
    return p["status"] == "partial" or (p["status"] == "queued" and (p.get("queued") or {}).get("was") == "partial")


def _buttons(kg, pid):
    return [e["action_id"] for b in cards.render(kg.store.get(pid))[1] if b["type"] == "actions" for e in b["elements"]]


def _card_words(kg, pid):
    return str(cards.render(kg.store.get(pid))[1])


def _assert_half_done_with_undo(kg, pid):
    p = kg.store.get(pid)
    assert p["status"] == "partial", f"the half-done merge is now {p['status']!r}"
    assert cards.ACTION_UNDO in _buttons(kg, pid), "no Undo merge on a half-done merge"
    assert not FALSE_NOTE.search(_card_words(kg, pid)), "the card says nothing was changed, but the merge is half done"


def _assert_true_note(kg):
    reason = str(paused(kg).get("reason") or "")
    assert reason, "no pause is stored"
    posts = [str(m) for m in pause_posts(kg)]
    assert posts, "no pause note was posted"
    for text in posts + [reason]:
        assert not FALSE_NOTE.search(text), f"the note says nothing was changed, but the merge is half done: {text[:300]}"
    for text in (posts[-1], reason):
        low = text.lower()
        assert "half" in low, f"the note does not say the merge is half done: {text[:300]}"
        assert "resume" in low and "undo" in low, f"the note does not point to Resume and Undo: {text[:300]}"


# =====================================================================================================================================
# A. the note is true
# =====================================================================================================================================
@BOTH_DEATHS
def test_a_the_note_after_the_restart_says_half_done_not_nothing_was_changed(kg, on, death):
    _cut_half_done(kg, death)
    _assert_true_note(kg)


# =====================================================================================================================================
# B. the card stays half done
# =====================================================================================================================================
@SWITCHES
@BOTH_DEATHS
def test_b_the_card_is_still_half_done_after_the_restart(kg, monkeypatch, value, death):
    switch(monkeypatch, value)
    first, _second = _cut_half_done(kg, death)
    p = kg.store.get(first)
    assert _half_done(kg, first), f"status {p['status']!r}, goes back to {(p.get('queued') or {}).get('was')!r}"
    assert not FALSE_NOTE.search(_card_words(kg, first))


@BOTH_DEATHS
def test_b_a_resume_whose_send_is_refused_leaves_it_half_done(kg, on, death):
    first, second = _cut_half_done(kg, death)
    kg.ep.result[first] = {"ok": False, "dry_run": False, "text": "Xano refused.", "result": {}}
    _resume(kg)
    _assert_half_done_with_undo(kg, first)
    assert second not in kg.ep.sent


@SWITCHES
@BOTH_DEATHS
def test_b_taking_it_out_of_the_queue_leaves_it_half_done(kg, monkeypatch, value, death):
    switch(monkeypatch, value)
    first, second = _cut_half_done(kg, death)
    if kg.store.get(first)["status"] == "queued":
        press(kg.it, kg.store.get(first), cards.ACTION_QUEUE_CANCEL)
    _assert_half_done_with_undo(kg, first)
    assert second not in kg.ep.sent


# =====================================================================================================================================
# C. switch ON, Resume, the before-check fails
# =====================================================================================================================================
BAD_BEFORE = pytest.mark.parametrize("before", [BEFORE_FAIL, BEFORE_PAIR], ids=["check-fails", "pair-cannot-be-checked"])


@BAD_BEFORE
@BOTH_DEATHS
def test_c_the_next_merge_is_not_sent(kg, on, death, before):
    first, second = _cut_half_done(kg, death)
    kg.chk.before_for = {first: before}
    _resume(kg)
    kg.it.pump()                                                    # and not on the sweeper's next tick either
    assert kg.ep.sent == [first], "a merge was sent although the one before it is half done"
    assert kg.store.queue_ids()[-1:] == [second], "the merge behind it lost its place"


@BAD_BEFORE
@BOTH_DEATHS
def test_c_the_card_is_still_half_done_with_undo(kg, on, death, before):
    first, _second = _cut_half_done(kg, death)
    kg.chk.before_for = {first: before}
    _resume(kg)
    _assert_half_done_with_undo(kg, first)


@BOTH_DEATHS
def test_c_the_queue_is_paused(kg, on, death):
    first, _second = _cut_half_done(kg, death)
    kg.chk.before_for = {first: BEFORE_FAIL}
    _resume(kg)
    assert paused(kg), "no pause is stored after the Resume of a half-done merge failed its check"
    assert not FALSE_NOTE.search(str(paused(kg).get("reason"))), paused(kg).get("reason")


# =====================================================================================================================================
# D. switch ON, Resume, the before-check passes
# =====================================================================================================================================
@BOTH_DEATHS
def test_d_nothing_is_sent_until_resume_then_once_and_it_is_checked(kg, on, death):
    first, second = _cut_half_done(kg, death)
    for _ in range(3):
        kg.it.sweep()
        assert kg.it.pump() == []
    assert kg.ep.sent == [first] and paused(kg), "sent again with nobody pressing Resume"
    _resume(kg)
    assert kg.ep.sent == [first, first, second], "the half-done merge must be sent once more, then the next one"
    assert kg.chk.count("before", first) == 1 and kg.chk.count("after", first) == 1
    assert kg.chk.calls.index(("after", first)) < kg.chk.calls.index(("before", second))
    assert [kg.store.get(p)["status"] for p in (first, second)] == ["applied", "applied"] and not paused(kg)


# =====================================================================================================================================
# E. switch OFF
# =====================================================================================================================================
@BOTH_DEATHS
def test_e_switch_off_it_pauses_and_sends_nothing(kg, monkeypatch, death):
    switch(monkeypatch, None)
    first, second = _cut_half_done(kg, death)
    for _ in range(3):
        kg.it.sweep()
        assert kg.it.pump() == []
    assert paused(kg).get("card") == first and kg.ep.sent == [first] and kg.chk.calls == []
    assert second in kg.store.queue_ids()


@BOTH_DEATHS
def test_e_switch_off_the_note_is_true_too(kg, monkeypatch, death):
    switch(monkeypatch, None)
    _cut_half_done(kg, death)
    _assert_true_note(kg)


# =====================================================================================================================================
# F. controls: green on db8b90d, and they must stay green
# =====================================================================================================================================
def _die_in_before_check(kg):
    dying = Dying(kg.store, "before")
    kg.it._checker = dying
    die(kg, dying, kg.it.pump)
    boot(kg, Chk())
    kg.it.sweep()


@SWITCHES
def test_f_nothing_was_sent_keeps_the_nothing_was_changed_wording(kg, monkeypatch, value):
    switch(monkeypatch, value)
    first, second = kg.add(1), kg.add(2)
    kg.queue([first, second])
    for _ in range(4 if value else 1):                              # switch on: three silent tries, the 4th restart asks a person
        assert not paused(kg)
        _die_in_before_check(kg)
    assert paused(kg).get("card") == first and kg.ep.sent == []
    assert "nothing was changed" in paused(kg)["reason"].lower() and "half" not in paused(kg)["reason"].lower()
    assert "nothing was changed" in str(pause_posts(kg)[-1]).lower()
    assert kg.store.get(first)["queued"]["was"] == "pending" and kg.store.queue_ids() == [first, second]


@SWITCHES
def test_f_a_card_already_half_done_when_its_turn_began_behaves_as_before(kg, monkeypatch, value):
    switch(monkeypatch, value)
    first = kg.add(1)
    kg.queue([first])
    kg.ep.result[first] = dict(HALF)
    assert kg.it.pump() == ["approved:partial"] and paused(kg)      # half done and paused, with no restart
    kg.ep.result.clear()
    kg.approve(first)                                               # "Resume merge" on the card: it waits, the queue is paused
    assert kg.store.get(first)["queued"]["was"] == "partial"
    dying = Dying(kg.store, "before")
    kg.it._checker = dying
    die(kg, dying, lambda: _resume(kg))                             # Resume the queue; the bot dies in the before-check
    boot(kg, Chk())
    kg.it.sweep()
    assert kg.ep.sent == [first] and _half_done(kg, first) and kg.store.queue_ids() == [first]
    assert bool(paused(kg)) is (value is None)                      # off: pause; on: nothing new was sent, so no pause
    if paused(kg):
        _resume(kg)
    else:
        kg.it.pump()
    assert kg.ep.sent == [first, first] and kg.store.get(first)["status"] == "applied" and kg.chk.count("after", first) == 1


# #####################################################################################################################################
# ADDED after the independent check of the first fix (QA_SLICE5_2026-12-26.md), by the checker, before the fix round. The 32 above are
# unchanged. H to K hold the check's objections 1 to 4; L pins its objection 5, which was accepted as wanted behaviour.
# #####################################################################################################################################
import interactions  # noqa: E402
from test_keep_going_suite_1226 import BEFORE_CANT  # noqa: E402

DENIES = re.compile(r"nothing (was|has been) (changed|merged)|not merged\b.*ordinary card", re.I | re.S)
CARRIES_ON = re.compile(r"(queue|list) carries on", re.I)


def _settle(kg):
    for _ in range(3):
        kg.it.sweep()
        kg.it.pump()


def _cut_again(kg, pid, death):
    """The card is first in line and half done. Resume is pressed, it is sent again, stops half-way again, and the bot dies again.
    A new process has started and swept once. The endpoint would now answer well, so a send nobody asked for shows as a merge."""
    kg.ep.result[pid] = dict(HALF)
    before = len(kg.ep.sent)
    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(kg.it, "pump", lambda *a, **k: [])               # Resume clears the pause; the pump after it is the one that is cut
        _resume(kg)
    _run_until_death(kg, death)
    kg.ep.result.clear()
    boot(kg, Chk())
    assert kg.ep.sent[before:].count(pid) == 1 and kg.store.get(pid)["status"] == "partial"
    kg.it.sweep()


def _assert_waits_for_a_person(kg, pid, sent):
    _settle(kg)
    assert kg.ep.sent == sent, "a merge was sent with nobody pressing Resume"
    assert paused(kg), "the queue is not paused"
    assert _half_done(kg, pid), kg.store.get(pid)["status"]
    assert not FALSE_NOTE.search(str(paused(kg))), f"the note says nothing was changed: {paused(kg).get('reason')}"
    assert not FALSE_NOTE.search(str(pause_posts(kg)[-1]))


# =====================================================================================================================================
# H. cut again after a Resume (objection 1). On main it pauses in every case, but its note is the false one.
# =====================================================================================================================================
@SWITCHES
@BOTH_DEATHS
def test_h_cut_resume_cut_again_waits_for_a_person(kg, monkeypatch, value, death):
    switch(monkeypatch, value)
    first, _second = _cut_half_done(kg, "before-pause")
    _cut_again(kg, first, death)
    _assert_waits_for_a_person(kg, first, [first, first])


@SWITCHES
@BOTH_DEATHS
def test_h_already_half_done_then_sent_again_and_cut_waits_for_a_person(kg, monkeypatch, value, death):
    switch(monkeypatch, value)
    first = kg.add(1)
    kg.queue([first])
    kg.ep.result[first] = dict(HALF)
    assert kg.it.pump() == ["approved:partial"] and paused(kg)      # half done with no restart
    kg.approve(first)                                               # "Resume merge" on its card: it waits in the paused queue
    second = kg.add(2)
    kg.approve(second)
    assert kg.store.queue_ids() == [first, second]
    _cut_again(kg, first, death)
    _assert_waits_for_a_person(kg, first, [first, first])


@pytest.mark.xfail(strict=False, reason="on main too; not this slice")
def test_h_known_two_deaths_in_a_row_switch_off(kg, monkeypatch):
    """on main too; not this slice. Switch off: a second death between the re-queue and the stored pause loses the pause."""
    switch(monkeypatch, None)
    first, second = kg.add(1), kg.add(2)
    kg.queue([first, second])
    kg.ep.result[first] = dict(HALF)
    _run_until_death(kg, "before-pause")
    kg.ep.result.clear()
    boot(kg, Chk())
    disk = {}

    def kill(*a, **k):
        disk["at"] = kg.store.path.read_bytes()
        raise Died()
    monkeypatch.setattr(kg.it, "_pause", kill)
    with pytest.raises(Died):
        kg.it.sweep()
    kg.store.path.write_bytes(disk["at"])
    boot(kg, Chk())
    _settle(kg)
    assert kg.ep.sent == [first], "sent again with nobody pressing Resume"


# =====================================================================================================================================
# I. what the note tells the person to press can be pressed (objection 2)
# =====================================================================================================================================
@SWITCHES
@BOTH_DEATHS
def test_i_the_undo_the_note_asks_for_can_be_reached(kg, monkeypatch, value, death):
    switch(monkeypatch, value)
    first, _second = _cut_half_done(kg, death)
    buttons = _buttons(kg, first)
    for text in (str(paused(kg).get("reason")), str(pause_posts(kg)[-1])):
        low = text.lower()
        if "undo" not in low or cards.ACTION_UNDO in buttons:
            continue
        assert cards.ACTION_QUEUE_CANCEL in buttons and 0 <= low.find("cancel") < low.find("undo"), \
            f"the note says Undo, the card has only {buttons}, and the note does not say Cancel first: {text[:300]}"


# =====================================================================================================================================
# J. the details line is true (objection 4)
# =====================================================================================================================================
@SWITCHES
@BOTH_DEATHS
def test_j_the_details_do_not_say_the_restart_was_in_the_pre_merge_check(kg, monkeypatch, value, death):
    switch(monkeypatch, value)
    _cut_half_done(kg, death)
    for text in (str(paused(kg).get("detail")), str(pause_posts(kg)[-1])):
        assert not re.search(r"during the pre-?merge check", text, re.I), text[:400]


# =====================================================================================================================================
# K. no text denies a merge that was sent and is half done (objection 3). All four texts are false on main too.
# =====================================================================================================================================
def _assert_nothing_denies_it(kg, pid, said_from):
    """The card, the stored pause, and everything said in Slack since `said_from` (messages before that belong to earlier steps)."""
    said = [m for m in kg.slack.of("chat.postMessage") + kg.slack.of("chat.postEphemeral") if id(m) not in said_from]
    for text in [_card_words(kg, pid), str(paused(kg))] + [str(m) for m in said]:
        hit = DENIES.search(text)
        assert not hit, f"a text denies the half-done merge: ...{text[max(0, hit.start() - 80):hit.end() + 80]}..."
    assert _half_done(kg, pid)


def _said(kg):
    return {id(m) for m in kg.slack.of("chat.postMessage") + kg.slack.of("chat.postEphemeral")}


@SWITCHES
def test_k_a_cancel_does_not_say_nothing_was_merged(kg, monkeypatch, value):                             # false on main too
    switch(monkeypatch, value)
    first, _second = _cut_half_done(kg, "before-pause")
    before = _said(kg)
    press(kg.it, kg.store.get(first), cards.ACTION_QUEUE_CANCEL)
    _assert_nothing_denies_it(kg, first, before)


@SWITCHES
def test_k_b_a_pair_that_cannot_be_checked(kg, monkeypatch, value):                                      # false on main too
    switch(monkeypatch, value)
    first, second = _cut_half_done(kg, "before-pause")
    before = _said(kg)
    kg.chk.before_for = {first: BEFORE_PAIR}
    _resume(kg)
    _assert_nothing_denies_it(kg, first, before)
    assert kg.store.queue_ids()[-1:] == [second] and second not in kg.ep.sent
    assert not CARRIES_ON.search(_card_words(kg, first)), "the card says the queue carries on, but it stands still"


@SWITCHES
@pytest.mark.parametrize("before_answer", [BEFORE_FAIL, BEFORE_CANT], ids=["check-fails", "check-cannot-run"])
def test_k_c_a_check_that_fails_or_cannot_run(kg, monkeypatch, value, before_answer):                    # false on main too
    switch(monkeypatch, value)
    first, second = _cut_half_done(kg, "before-pause")
    before = _said(kg)
    kg.chk.before_for = {first: before_answer}
    _resume(kg)
    _assert_nothing_denies_it(kg, first, before)
    assert paused(kg) and second not in kg.ep.sent


@SWITCHES
def test_k_d_an_automatic_approval_refused_at_its_turn(kg, monkeypatch, value):                          # false on main too
    switch(monkeypatch, value)
    first, second = _cut_half_done(kg, "before-pause")
    with kg.store._lock:                                            # the same card, approved by the bot itself
        kg.store._data["proposals"][first]["queued"]["user"] = cards.AUTO_USER
        kg.store._save()
    monkeypatch.setattr(interactions.Interactions, "_auto_switched_off", lambda self, p: "")
    monkeypatch.setattr(interactions.Interactions, "_live_identity", lambda self, pl: "one of the listings is not in the database any more.")
    before = _said(kg)
    _resume(kg)
    _assert_nothing_denies_it(kg, first, before)
    assert kg.ep.sent == [first] and second in kg.store.queue_ids()


# =====================================================================================================================================
# L. control, accepted behaviour (objection 5): green before the fix round, and it must stay green
# =====================================================================================================================================
def test_l_switch_on_a_check_that_cannot_run_pauses_a_half_done_card_at_once(kg, on):
    first, second = _cut_half_done(kg, "before-pause")
    kg.chk.before_for = {first: BEFORE_CANT}
    _resume(kg)
    assert paused(kg), "a half-done merge whose check cannot run must pause at once, not wait for a retry"
    assert not kg.store.meta("merge_queue_retry_at") and kg.chk.count("before", first) == 1
    _settle(kg)
    assert kg.ep.sent == [first] and kg.chk.count("before", first) == 1 and second in kg.store.queue_ids()
    _assert_half_done_with_undo(kg, first)
