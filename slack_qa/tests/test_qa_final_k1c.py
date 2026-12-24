from test_merge_queue import Ep578, _card, card_text, later, q  # noqa: F401
from test_merge_checks import rec, world  # noqa: F401
from test_pdf_dupes import live  # noqa: F401
from test_merge_queue_verify import FakeChecker, PASS, v  # noqa: F401
import cards


def test_K1c_card_redraw_crash_after_merge_applied(v, monkeypatch):
    """A bug in drawing the 'Applied' card (once) after the merge was sent and recorded."""
    first = v.cards[0]["id"]
    v.approve(v.cards[0]); v.approve(v.cards[1])
    v.finish()
    real = cards.render
    st = {"n": 0}

    def flaky(p, *a, **k):
        if p.get("status") == "applied" and p.get("id") == first and st["n"] == 0:
            st["n"] += 1
            raise KeyError("planted render bug")
        return real(p, *a, **k)
    monkeypatch.setattr(cards, "render", flaky)
    for _ in range(4):
        try:
            v.it.sweep(); v.it.pump()
        except KeyError:
            pass
    print("K1c sent", [c[0] for c in v.ep.calls], "after-checks", [c for c in v.it._checker.calls if c[0]=="after"], "paused", v.store.meta("merge_queue_paused"))
    assert [c[0] for c in v.ep.calls] == [first]
