"""ep578 hide-only mode (proposed 2026-12-09; the endpoint is NOT updated yet, these tests pin what the bot sends and how it
reads every reply): request body, refusals, the undo, and "never claim a PDF was hidden unless Xano lists it"."""
import pytest

import appliers
import cards
import config
import dup_pdf_proposals as dp
import interactions
from proposals import Store
from test_dup_pdf_proposals import M1, OWNER, RecSlack, mk, on, row
from test_pdf_dupes import Sent
from test_v2 import click

ROWS = [row(1, assign="Primary"), row(2, assign="Supplemental 1")]


@pytest.fixture(autouse=True)
def _live_env(monkeypatch):
    import drive_ro
    from test_dup_pdf_proposals import FakeDrive
    monkeypatch.setattr(drive_ro, "get", lambda: FakeDrive())
    monkeypatch.setenv("XANO_MERGE_URL", "https://x.example/api:g/vendor/merge")
    monkeypatch.setenv("XANO_MERGE_SECRET", "s3cret-for-tests")
    monkeypatch.setenv("PDF_HIDE_DRY_RUN", "0")
    monkeypatch.setattr(dp, "live_rows", lambda vid: ROWS)


def card(tmp_path, monkeypatch):
    on(monkeypatch)
    b, slack, store = mk(ROWS, tmp_path)
    b.poll()
    return slack, store, store.all()[0]


def test_request_body_is_hide_apply_with_no_losers(tmp_path, monkeypatch):
    slack, store, p = card(tmp_path, monkeypatch)
    sent = Sent(monkeypatch, {"status": "applied", "repointed_total": 1, "backup_id": 7, "hide_pdf_ids": ["P2"]})
    res = appliers.pdf_hide(p["payload"], OWNER, p["id"], dry_run=False)
    assert sent.body == {"mode": "hide_apply", "survivor_vendor_id": "V1", "hide_pdf_ids": ["P2"], "proposal_id": p["id"],
                         "approved_by": OWNER, "secret": "s3cret-for-tests"}
    assert "loser_vendor_ids" not in sent.body and "expected_state" not in sent.body
    assert res["ok"] and "Hid P2" in res["text"] and "backup 7" in res["text"]


def test_dry_run_sends_nothing(tmp_path, monkeypatch):
    slack, store, p = card(tmp_path, monkeypatch)
    sent = Sent(monkeypatch, {"status": "applied"})
    monkeypatch.delenv("PDF_HIDE_DRY_RUN")                                  # default = on
    res = appliers.pdf_hide(p["payload"], OWNER, p["id"], dry_run=False)
    assert res["dry_run"] and sent.body is None and "Nothing was written" in res["text"]
    res = appliers.pdf_hide(p["payload"], OWNER, p["id"], dry_run=False, mode="undo")
    assert res["dry_run"] and sent.body is None and "would show again" in res["text"]


@pytest.mark.parametrize("reply", [{"status": "applied", "repointed_total": 1, "backup_id": 7},                 # no hide_pdf_ids
                                   {"status": "applied", "repointed_total": 1, "hide_pdf_ids": []},
                                   {"status": "applied_with_warnings", "hide_pdf_ids": ["P9"],
                                    "warnings": [{"detail": "row 5 changed"}]}])
def test_never_claims_hidden_without_the_endpoint_listing_it(tmp_path, monkeypatch, reply):
    slack, store, p = card(tmp_path, monkeypatch)
    Sent(monkeypatch, reply)
    res = appliers.pdf_hide(p["payload"], OWNER, p["id"], dry_run=False)
    assert res["unknown"] and not res["ok"] and "Hid " not in res["text"] and "didn't confirm" in res["text"]


def test_warnings_are_said_when_hidden(tmp_path, monkeypatch):
    slack, store, p = card(tmp_path, monkeypatch)
    Sent(monkeypatch, {"status": "applied_with_warnings", "hide_pdf_ids": ["P2"], "warnings": [{"detail": "something to look at"}]})
    res = appliers.pdf_hide(p["payload"], OWNER, p["id"], dry_run=False)
    assert res["ok"] and "Hid P2" in res["text"] and "something to look at" in res["text"]


# (endpoint message as the proposed script writes it, text the card must contain, unknown?)
REFUSALS = [
    ("Refused: PDF P2 is not an exact copy of another visible PDF on this listing: it is the only visible copy of its file", "only visible copy", False),
    ("Refused: hiding these would leave no visible Primary PDF", "no visible Primary", False),
    ("Refused: hiding these would leave the survivor with no visible PDF", "leave the listing with none", False),
    ("Refused: PDF P2 does not belong to the survivor", "isn't on these listings", False),
    ("Refused: PDF_ID P2 is on more than one row of this group; cannot tell which to hide", "shares its id", False),
    ("Refused: hide_pdf_ids has a repeated PDF_ID", "listed twice", False),
    ("Refused: nothing to hide: every listed PDF is already hidden", "already hidden", False),
    ("Refused: hide-only takes no loser_vendor_ids", "malformed", False),
    ("Refused: this proposal_id belongs to a merge, not a hide-only request", "belongs to a merge", False),
    ("Refused: at most 10 PDF ids per request", "10 at most", False),
    ("Refused: Another merge already involves one of these records (me1, partial). Finish or undo it first.", "isn't finished", False),
    ("Refused: A later merge or hide involves one of these records. Undo that one first (newest first).", "newest first", False),
    ("Refused: Another merge already involves one of these records (me1, undone_with_warnings). Finish or undo it first.", "isn't finished", False),
    ("Refused: This hide stopped part-way; undo it first with hide_undo.", "part-way", False),
    ("Refused: the listing was merged into V9; hide its PDFs there", "merged into another", False),
    ("Refused: Survivor vendor not found.", "doesn't exist", False),
    ("Refused: Need survivor_vendor_id.", "missing a listing", False),
    ("This proposal was already applied.", "already applied", True),
    ("Invalid or missing secret.", "didn't accept the bot's key", False),
]


@pytest.mark.parametrize("msg,text,unknown", REFUSALS)
def test_every_refusal_is_said_in_plain_words(tmp_path, monkeypatch, msg, text, unknown):
    slack, store, p = card(tmp_path, monkeypatch)
    Sent(monkeypatch, {"code": "ERROR_CODE_INPUT_ERROR", "message": msg}, status=400)
    res = appliers.pdf_hide(p["payload"], OWNER, p["id"], dry_run=False)
    assert not res["ok"] and bool(res["unknown"]) == unknown and text in res["text"], res["text"]
    if not unknown:
        assert "othing was changed" in res["text"] or "nothing was" in res["text"].lower()


def test_old_endpoint_without_the_mode_changes_nothing_and_says_so(tmp_path, monkeypatch):
    slack, store, p = card(tmp_path, monkeypatch)
    Sent(monkeypatch, {"code": "ERROR_CODE_INPUT_ERROR", "message": "mode must be preview, apply, undo or status."}, status=400)
    res = appliers.pdf_hide(p["payload"], OWNER, p["id"], dry_run=False)
    assert not res["ok"] and not res["unknown"] and "doesn't know the hide-only mode" in res["text"]


def test_timeout_is_unknown_not_failed(tmp_path, monkeypatch):
    import requests
    slack, store, p = card(tmp_path, monkeypatch)

    def boom(url, json=None, headers=None, timeout=None):
        raise requests.Timeout()
    monkeypatch.setattr(requests, "post", boom)
    res = appliers.pdf_hide(p["payload"], OWNER, p["id"], dry_run=False)
    assert res["unknown"] and not res["ok"]


def test_stale_group_stops_before_anything_is_sent(tmp_path, monkeypatch):
    slack, store, p = card(tmp_path, monkeypatch)
    sent = Sent(monkeypatch, {"status": "applied"})
    live = [dict(r) for r in ROWS]
    live[1]["Show_PDF"] = False
    monkeypatch.setattr(dp, "live_rows", lambda vid: live)
    res = appliers.pdf_hide(p["payload"], OWNER, p["id"], dry_run=False)
    assert not res["ok"] and sent.body is None and "Nothing was changed" in res["text"]


# --- the undo -----------------------------------------------------------------------------------------------------
def applied_card(tmp_path, monkeypatch):
    slack, store, p = card(tmp_path, monkeypatch)
    Sent(monkeypatch, {"status": "applied", "repointed_total": 1, "backup_id": 7, "hide_pdf_ids": ["P2"]})
    it = interactions.Interactions(slack=slack, store=store)
    assert it.handle(click(cards.ACTION_APPROVE, p["id"], ts=p.get("ts"))) == "approved:applied"
    return slack, store, it, store.get(p["id"])


def test_undo_button_exists_and_sends_hide_undo(tmp_path, monkeypatch):
    slack, store, it, p = applied_card(tmp_path, monkeypatch)
    labels = [e["text"]["text"] for b in cards.render(p)[1] if b["type"] == "actions" for e in b["elements"]]
    assert labels == ["Undo hide"] and cards.validate(cards.render(p)[1]) == []
    sent = Sent(monkeypatch, {"status": "undone", "restored_total": 1, "backup_id": 7})
    assert it.handle(click(cards.ACTION_UNDO, p["id"], ts=p.get("ts"))) == "undo:ok"
    assert sent.body == {"mode": "hide_undo", "survivor_vendor_id": "V1", "proposal_id": p["id"], "approved_by": OWNER,
                         "secret": "s3cret-for-tests"}
    q = store.get(p["id"])
    assert q["status"] == "undone" and "Showing again: 1 PDF" in q["result_text"]
    assert "Hide undone" in cards.outcome_line(q)


def test_undo_with_warnings_and_refusals(tmp_path, monkeypatch):
    slack, store, it, p = applied_card(tmp_path, monkeypatch)
    Sent(monkeypatch, {"code": "X", "message": "A later merge involves one of these records. Undo that one first (newest first)."}, status=400)
    assert it.handle(click(cards.ACTION_UNDO, p["id"], ts=p.get("ts"))) == "undo:failed"
    assert store.get(p["id"])["status"] == "applied"                       # refused: still applied, can try again
    Sent(monkeypatch, {"status": "undone_with_warnings", "restored_total": 0,
                       "warnings": [{"detail": "WPTP PDFs row 2, Show_PDF: changed since the hide; left as is"}]})
    assert it.handle(click(cards.ACTION_UNDO, p["id"], ts=p.get("ts"))) == "undo:ok"
    assert "left as is" in store.get(p["id"])["result_text"]


def test_undo_unknown_reply_is_not_called_undone(tmp_path, monkeypatch):
    slack, store, it, p = applied_card(tmp_path, monkeypatch)
    Sent(monkeypatch, {"status": "brand_new"})
    assert it.handle(click(cards.ACTION_UNDO, p["id"], ts=p.get("ts"))) == "undo:unknown"
    assert store.get(p["id"])["status"] == "unknown"


def test_merge_undo_still_only_for_merges_and_old_buttons_unchanged():
    assert cards.BUTTON_WORDS == {"pdf_hide": ("Hide the extra copy", "Leave as is")}
    assert "Undo merge" not in str(cards.render({"id": "x", "kind": "pdf_hide", "status": "applied", "payload": {}, "title": "t"})[1])


@pytest.mark.parametrize("mode,status", [("apply", "applied_rebuild_failed"), ("undo", "undone_rebuild_failed")])
def test_failed_price_rebuild_is_never_reported_as_done(tmp_path, monkeypatch, mode, status):
    """2026-12-18: hiding also takes the PDF's prices off the listing; if the rebuild fails ep578 says so and the bot must not
    say 'Hid' / 'Showing again'. Not ok, unknown (so the card offers Re-check), names the rebuild that failed."""
    slack, store, p = card(tmp_path, monkeypatch)
    Sent(monkeypatch, {"status": status, "hide_pdf_ids": ["P2"], "restored_total": 1, "rebuild_ok": False,
                       "rebuild_log": [{"fn": "recompute_vendor_filter_aggregates", "ok": False, "error": "boom"},
                                       {"fn": "utils/rebuild_venue_spaces", "ok": True}]})
    res = appliers.pdf_hide(p["payload"], OWNER, p["id"], dry_run=False, mode=mode)
    assert not res["ok"] and res.get("unknown") and "Not finished" in res["text"]
    assert "recompute_vendor_filter_aggregates" in res["text"] and "Hid P2" not in res["text"] and "Showing again" not in res["text"]


# ---- Re-check is a READ (2026-12-18): done only when ep578 status says the price rebuild finished; "Rebuild again" calls hide_rebuild
def _recheck(monkeypatch, tmp_path, reply, hidden=True, dry_run_env="0"):
    slack, store, p = card(tmp_path, monkeypatch)
    monkeypatch.setenv("PDF_HIDE_DRY_RUN", dry_run_env)
    rows = [row(1, assign="Primary"), row(2, assign="Supplemental 1", show=not hidden)] if hidden else ROWS
    monkeypatch.setattr(dp, "live_rows", lambda vid: rows)
    bodies = []

    def post(url, body, headers=None, timeout=None):
        bodies.append(body)
        return {"ok": True, **reply}
    monkeypatch.setattr(appliers, "_post", post)
    return p, bodies


def test_recheck_done_only_when_rebuild_finished(monkeypatch, tmp_path):
    p, bodies = _recheck(monkeypatch, tmp_path, {"status": "applied", "not_finished": False})
    assert dp.status(p["payload"], p["id"])["state"] == "applied"
    assert [b["mode"] for b in bodies] == ["status"]                       # a read: no write mode is ever sent


@pytest.mark.parametrize("reply", [{"status": "applied_rebuild_failed", "not_finished": True},
                                   {"status": "applied", "not_finished": True}, {"status": "applied"}])
def test_recheck_not_finished_is_never_done(monkeypatch, tmp_path, reply):
    p, bodies = _recheck(monkeypatch, tmp_path, reply)
    got = dp.status(p["payload"], p["id"])
    assert got["state"] == "unknown" and "Rebuild again" in got["text"] and [b["mode"] for b in bodies] == ["status"]


def test_recheck_still_visible_never_asks_xano(monkeypatch, tmp_path):
    p, bodies = _recheck(monkeypatch, tmp_path, {}, hidden=False)
    assert dp.status(p["payload"], p["id"])["state"] == "none" and bodies == []


def test_rebuild_again_sends_hide_rebuild_once(monkeypatch, tmp_path):
    p, bodies = _recheck(monkeypatch, tmp_path, {"status": "applied", "not_finished": False})
    assert dp.rebuild(p["payload"], p["id"])["ok"] is True
    assert [b["mode"] for b in bodies] == ["hide_rebuild"] and bodies[0]["proposal_id"] == p["id"]


def test_rebuild_again_reports_a_rebuild_that_did_not_finish(monkeypatch, tmp_path):
    p, _ = _recheck(monkeypatch, tmp_path, {"status": "rebuild_failed", "not_finished": True})
    assert dp.rebuild(p["payload"], p["id"])["ok"] is False


def test_rebuild_again_is_paused_with_hide_cards(monkeypatch, tmp_path):
    p, bodies = _recheck(monkeypatch, tmp_path, {}, dry_run_env="1")
    assert dp.rebuild(p["payload"], p["id"])["ok"] is False and bodies == []


def test_unknown_hide_card_offers_rebuild_again_and_only_hide_cards_do(tmp_path, monkeypatch):
    slack, store, p = card(tmp_path, monkeypatch)

    def actions(q):
        _, blocks = cards.render(q)
        return {e.get("action_id", "").split(":")[0] for b in blocks if b.get("type") == "actions" for e in b["elements"]}
    assert cards.ACTION_REBUILD in actions(dict(p, status="unknown")) and cards.ACTION_RECHECK in actions(dict(p, status="unknown"))
    assert cards.ACTION_REBUILD not in actions(dict(p, status="applied"))
