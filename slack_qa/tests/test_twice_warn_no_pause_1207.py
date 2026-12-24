"""Owner 2026-12-07: "the survivor is now on 2+ cards" after a passing merge is a note on the card, not a pause.
Planted bad cases: the same warning next to a real failure still pauses; any other warning still pauses."""
import os, sys
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import interactions

TW = "t43 message 6972: the survivor is now on 2+ cards"


class _Store:
    def __init__(self): self.notes = []
    def set_check_note(self, pid, note): self.notes.append(note); return {"id": pid}
    def with_thread(self, p): return p


class _It:
    def __init__(self, r): self.r, self.store, self.paused, self.refreshed = r, _Store(), [], 0
    def _check(self, when, p): return self.r
    def _refresh(self, p): self.refreshed += 1
    def _pause(self, reason, p, chan, thread, detail=""): self.paused.append((reason, detail))


def _run(r):
    it = _It(r)
    ok = interactions.Interactions._verify_after(it, {"id": "p1", "title": "Oak Grove", "payload": {}}, "C1", "1.1")
    return ok, it


def test_pass_with_only_the_twice_warning_carries_on_and_notes_it():
    ok, it = _run({"ok": True, "text": "after the merge: PASS", "warns": [TW], "n_warns": 1})
    assert ok is True and it.paused == []
    assert len(it.store.notes) == 1 and "twice" in it.store.notes[0] and it.refreshed == 1


def test_another_warning_still_pauses():
    ok, it = _run({"ok": True, "text": "after the merge: PASS", "warns": [TW, "t11 row 5: price changed"], "n_warns": 2})
    assert ok is False and len(it.paused) == 1 and "price changed" in it.paused[0][1]


def test_a_failed_check_still_pauses_even_with_the_twice_warning():
    ok, it = _run({"ok": False, "text": "after the merge: FAIL", "fails": ["COUPLE_DATA t43 9 cards.vendor_idx"], "warns": [TW], "n_warns": 1})
    assert ok is False and len(it.paused) == 1


def test_more_warnings_than_listed_still_pauses():
    ok, it = _run({"ok": True, "text": "after the merge: PASS", "warns": [TW], "n_warns": 25})
    assert ok is False
