"""Owner 2026-12-07: a waiting card must say where the paused queue stalled and carry the Resume button.
Planted bad cases: a queued card with NO pause must not show either; a pending card must not show Resume."""
import os, sys
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import cards

STALL = {"reason": "Paused in merge list kate-1129 at item 108 (The Inn at Longshore). <https://x.slack.com/archives/C1/p1|Open the The Inn at Longshore card>",
         "detail": "Details: queued behind another one whose result is not known (Waterville Valley Resort). <https://x.slack.com/archives/C1/p2|Open the Waterville Valley Resort card>",
         "card": "c1", "at": "2026-11-30T20:31:57+00:00"}


def _card(**kw):
    p = {"id": "p42", "kind": "merge", "status": "queued", "title": "Ritz", "payload": {"winner": 2496, "losers": [2497]},
         "queued": {"user": "U1"}, "queue_pos": 42, "queue_wait": "the queue is paused until an approver presses Resume (a merge failed its check)"}
    p.update(kw)
    return p


def _flat(blocks):
    import json
    return json.dumps(blocks)


def _action_ids(blocks):
    return [e.get("action_id") for b in blocks if b.get("type") == "actions" for e in b.get("elements", [])]


def test_stalled_queue_card_says_where_and_has_resume():
    _text, blocks = cards.render(_card(queue_stalled=STALL))
    ids = _action_ids(blocks)
    assert cards.ACTION_QUEUE_RESUME in ids and cards.ACTION_QUEUE_CANCEL in ids
    assert len(ids) == len(set(ids))                       # Slack refuses a card with a repeated action_id
    flat = _flat(blocks)
    assert "Where it stalled" in flat and "Waterville Valley Resort" in flat and "The Inn at Longshore" in flat
    assert "p2|Open the Waterville Valley Resort card>" in flat      # the link survives whole
    assert "2026-11-30 20:31 UTC" in flat


def test_queued_card_without_a_pause_has_no_resume_and_no_stall_note():
    _text, blocks = cards.render(_card(queue_stalled=None, queue_wait=""))
    assert cards.ACTION_QUEUE_RESUME not in _action_ids(blocks)
    assert "Where it stalled" not in _flat(blocks)


def test_pending_card_never_shows_resume_even_if_the_field_leaks():
    _text, blocks = cards.render(_card(status="pending", queue_stalled=STALL))
    assert cards.ACTION_QUEUE_RESUME not in _action_ids(blocks)
