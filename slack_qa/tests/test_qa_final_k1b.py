from test_merge_queue import Ep578, _card, card_text, later, q  # noqa: F401
from test_merge_checks import rec, world  # noqa: F401
from test_pdf_dupes import live  # noqa: F401
from test_merge_queue_verify import FakeChecker, PASS, v  # noqa: F401


def test_K1b_store_write_error_after_merge_sent(v, monkeypatch):
    """The store write that records 'applied' fails once (disk/IO), i.e. the merge WAS sent but the bot crashed."""
    first = v.cards[0]["id"]
    real = v.store.transition
    state = {"n": 0}

    def flaky(pid, frm, to, *a, **k):
        if to in ("applied",) and state["n"] == 0:
            state["n"] += 1
            raise OSError("planted: disk write failed")
        return real(pid, frm, to, *a, **k)
    for c in v.cards[:2]:
        try:
            v.approve(c)
        except OSError:
            pass
    v.finish()
    monkeypatch.setattr(v.store, "transition", flaky)
    for _ in range(4):
        try:
            v.it.sweep(); v.it.pump()
        except OSError:
            pass
    print("K1b sent", [c[0] for c in v.ep.calls], "first status", v.store.get(first)["status"], "paused", v.store.meta("merge_queue_paused"))
    assert [c[0] for c in v.ep.calls] == [first]
