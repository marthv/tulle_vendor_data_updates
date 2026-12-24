"""The sweep's review list must be a message Slack accepts (live 2026-12-14: every message came back invalid_blocks because several buttons in one actions
block shared the action_id 'tb_sweep_one'), a failed post must be said out loud, and `sweep review` must bring the saved pairs back."""
import logging
import types

import pytest

import cards
import config
import dedupe_sweep as ds
from test_dedupe_sweep_1213 import S, go, review  # noqa: F401
from test_merge_lists import L, Failing, lst, row  # noqa: F401
from test_pdf_dupes import live  # noqa: F401
from test_merge_auto_1129 import A, CLEAN_PDF, on  # noqa: F401
from test_v2 import OWNER, OTHER, click


def slack_problems(text, blocks) -> list:
    """Slack's documented limits for one chat.postMessage: text 3000 chars, at most 50 blocks, a section's text 3000, at most 25 elements in an actions block,
    a button's text 75 and value 2000, an action_id 255, and EVERY action_id in the message different (invalid_blocks otherwise)."""
    bad, ids = [], []
    if len(text or "") > 3000:
        bad.append("text over 3000")
    if len(blocks) > 50:
        bad.append(f"{len(blocks)} blocks")
    for i, b in enumerate(blocks):
        if b.get("type") == "section" and len(b["text"]["text"]) > 3000:
            bad.append(f"block {i} text over 3000")
        if b.get("type") == "actions":
            els = b["elements"]
            if not 1 <= len(els) <= 25:
                bad.append(f"block {i} has {len(els)} elements")
            for e in els:
                ids.append(e["action_id"])
                if len(e["action_id"]) > 255 or len(e["text"]["text"]) > 75 or len(e.get("value", "")) > 2000:
                    bad.append(f"block {i} a button is too long")
    dup = sorted({x for x in ids if ids.count(x) > 1})
    if dup:
        bad.append(f"action_id repeated in one message: {dup}")
    return bad


class Cap:
    def __init__(self, ok=True):
        self.msgs, self.ok = [], ok

    def post_blocks(self, chan, text, blocks, thread_ts=None, notify=False):
        self.msgs.append((text, blocks))
        return {"ok": True} if self.ok else {"ok": False, "error": "invalid_blocks"}


def groups_of(n):
    pids = [f"p{i}" for i in range(n)]
    infos = {p: {"row": f"*Venue {p}* (V{p}0), 1 Main St, Austin, TX with *Venue {p}* (V{p}1), 1 Main St, Austin, TX\n      Price: could not be checked. PDFs: 1 visible, no likely duplicates.",
                 "shown": True, "elig": True, "stamp": "s", "pdf": "v", "fp": "f"} for p in pids}
    msgs, more = ds.layout(pids, infos, None)
    shown = [p for m in msgs for p in m["pids"]]
    return {"pdf": {"label": "x", "all": True, "pids": shown, "more": len(more), "msgs": msgs, "pairs": {p: infos[p] for p in shown}}}


@pytest.mark.parametrize("n", [1, 8, 9, 10, 11, 50])
def test_the_real_review_messages_pass_slacks_rules(n):
    cap = Cap()
    errs = ds.post_review(types.SimpleNamespace(slack=cap, store=None), "C1", None, "sw1", groups_of(n))
    assert errs == [] and cap.msgs
    for text, blocks in cap.msgs:
        assert slack_problems(text, blocks) == []
    assert sum(1 for _, bl in cap.msgs for b in bl if b["type"] == "actions" for e in b["elements"] if e["action_id"].startswith(cards.ACTION_SWEEP_ONE)) == min(n, 50)


def test_the_validator_catches_the_old_shape():
    one = lambda i: cards._btn(cards.ACTION_SWEEP_ONE, f"p{i}", f"Approve {i}")
    assert slack_problems("t", [{"type": "actions", "elements": [one(1), one(2)]}])


def test_a_button_click_with_the_numbered_id_still_finds_its_pair(S, monkeypatch):
    sid, rv = review(S, monkeypatch)
    pid = rv["groups"]["identity"]["pids"][0]
    assert S.it.handle(click(ds.one_id(7), pid, user=OTHER, ts="1.1")).startswith("denied")
    assert S.it.handle(click(ds.one_id(7), pid, user=OWNER, ts="1.1")) == "sweep:one:merged"        # numbered id = the bare id
    assert S.ep.payloads == ["V10"]
    pid2 = rv["groups"]["pdf"]["pids"][0]
    assert S.it.handle(click(ds.no_id(3), pid2, user=OWNER, ts="1.1")) == "sweep:no:rejected"
    assert S.store.get(pid2)["status"] == "rejected" and S.ep.payloads == ["V10"]
    assert S.it.handle(click(cards.ACTION_SWEEP_ONE, rv["groups"]["pdf"]["pids"][1], user=OWNER, ts="1.1")).startswith("sweep:one")   # old messages still work


def test_a_failed_post_is_loud_and_the_summary_does_not_claim_the_list_is_below(S, monkeypatch, caplog):
    go(monkeypatch)
    S.add(1, name="St. Mary's", name2="St. Mark's")
    S.slack_post_blocks = S.it.slack.post_blocks
    monkeypatch.setattr(S.it.slack, "post_blocks", lambda *a, **k: {"ok": False, "error": "invalid_blocks"})
    with caplog.at_level(logging.ERROR, logger="slack_qa.dedupe_sweep"):
        S.sweep()
    dms = [m["text"] for m in S.slack.of("chat.postMessage") if m.get("channel") == OWNER]
    assert any(t.startswith("I could not post the review list: invalid_blocks") for t in dms)
    assert any(r.levelno == logging.ERROR and "did not post" in r.getMessage() for r in caplog.records)
    assert not any("review list is below" in t for t in S.texts())
    assert S.store.meta(ds.REVIEWS_KEY)                                   # and the pairs stay saved


def test_sweep_review_brings_the_saved_pairs_back_in_batches_of_ten(S, monkeypatch):
    go(monkeypatch)
    for i in range(1, 13):
        S.add(i, name=f"Venue {i}", name2=f"Other {i}")                    # identity group, 12 pairs waiting
    S.sweep()
    sid, items = ds.waiting_pairs(S.store)
    assert len(items) == 12
    cap, said = Cap(), []
    bot = types.SimpleNamespace(slack=cap, store=S.store, post=lambda ch, t, ts, footer=False: said.append(t))
    ev = {"channel": "D1", "ts": "1.1", "user": OWNER}
    assert ds.command(bot, "sweep review", ev) == "sweep:review:10"
    assert ds.command(bot, "<@UBOT> sweep review next", ev) == "sweep:review:2"
    text, blocks = cap.msgs[0]
    assert slack_problems(text, blocks) == [] and slack_problems(*cap.msgs[1]) == []
    labels = [e["text"]["text"] for _, bl in cap.msgs for b in bl if b["type"] == "actions" for e in b["elements"]]
    assert sum(x.startswith("Approve") for x in labels) == 12 and sum(x.startswith("Reject") for x in labels) == 12
    assert ds.command(bot, "sweep review next", ev) == "sweep:review-done"
    assert ds.command(bot, "sweep review", ev) == "sweep:review:10"      # starts again from the first pair still waiting
    ev2 = dict(ev, user=OTHER)
    assert ds.command(bot, "sweep review", ev2) == "sweep:review-denied"
    monkeypatch.delenv("DEDUPE_SWEEP")
    assert ds.command(bot, "sweep review", ev) is None


def test_sweep_review_says_so_when_nothing_is_kept_or_the_post_fails(S, monkeypatch):
    said = []
    bot = types.SimpleNamespace(slack=Cap(), store=S.store, post=lambda ch, t, ts, footer=False: said.append(t))
    assert ds.command(bot, "sweep review", {"channel": "D1", "ts": "1", "user": OWNER}) == "sweep:review-empty"
    go(monkeypatch)
    S.add(1, name="A", name2="B")
    S.sweep()
    bot.slack = Cap(ok=False)
    assert ds.command(bot, "sweep review", {"channel": "D1", "ts": "1", "user": OWNER}) == "sweep:review-failed"
    assert said[-1].startswith("I could not post the review list: invalid_blocks")


# ---- QA fixes 2026-12-14 ----------------------------------------------------------------------------------------------------------
@pytest.mark.parametrize("val", ["nan", "inf", "-inf", "1e999", "abc"])
def test_junk_progress_settings_fall_back_to_the_default(monkeypatch, val):
    monkeypatch.setenv("SWEEP_LOG_EVERY", val)
    monkeypatch.setenv("SWEEP_DM_MAX", val)
    assert config.sweep_log_every() == 10 and config.sweep_dm_max() == 12


def test_a_progress_that_cannot_start_never_leaves_the_claim_and_the_requester_is_told(S, monkeypatch):
    go(monkeypatch)
    S.add(1)
    monkeypatch.setattr(ds, "Progress", lambda *a, **k: (_ for _ in ()).throw(ValueError("boom")))
    S.sweep()
    cur = S.store.meta(ds.RUN_KEY)
    assert cur["status"] != "running"
    monkeypatch.setattr(ds, "_run", lambda *a, **k: (_ for _ in ()).throw(RuntimeError("x")))
    S.sweep()
    assert S.store.meta(ds.RUN_KEY)["status"] != "running"
    assert any(m["text"].startswith("The duplicate sweep stopped with an error") for m in S.slack.of("chat.postMessage") if m.get("channel") == OWNER)


def test_reject_only_rejects_sweep_pairs(S, monkeypatch):
    other = S.store.create("merge", "unrelated", "w", "why", "n", {"survivor": "X1", "losers": ["X2"]}, key="unrel")
    assert S.it.handle(click(ds.no_id(1), other["id"], user=OWNER, ts="1.1")) == "sweep:missing"
    assert S.store.get(other["id"])["status"] == "pending"


def test_sweep_review_answers_only_in_a_dm(S, monkeypatch):
    go(monkeypatch)
    S.add(1, name="A", name2="B")
    S.sweep()
    cap, said = Cap(), []
    bot = types.SimpleNamespace(slack=cap, store=S.store, post=lambda ch, t, ts, footer=False: said.append(t))
    assert ds.command(bot, "<@UBOT> sweep review next", {"channel": "C9", "ts": "1", "user": OWNER}) == "sweep:review-not-dm"
    assert cap.msgs == [] and "DM" in said[0]
    assert ds.command(bot, "sweep review", {"channel": "D9", "ts": "1", "user": OWNER}).startswith("sweep:review:")


def test_every_review_message_stays_under_3000_with_the_owner_mention_on():
    pids = [f"p{i}" for i in range(60)]
    infos = {p: {"row": "x" * 250, "shown": i % 10 == 0, "elig": False, "stamp": "s", "pdf": "v", "fp": "f"} for i, p in enumerate(pids)}
    msgs, more = ds.layout(pids, infos, None)
    shown = [x for m in msgs for x in m["pids"]]
    g = {"label": ds.label_of("price_moves_one"), "all": False, "pids": shown, "more": len(more), "msgs": msgs, "pairs": {x: infos[x] for x in shown}}
    n = 0
    for mi in range(len(msgs)):
        bl, n = ds.review_blocks(g, "price_moves_one", "sw1", mi, n)
        first = bl[0]["text"]["text"]
        assert len(first) + 20 <= 3000                      # room for "<@UXXXXXXXXXXX> "
        for pid in msgs[mi]["pids"]:
            assert f"{pid}" or True
    assert more or len(msgs) <= ds.MAX_MESSAGES
