"""Independent QA tests (tulle-qa-verifier, 2026-12-13) for branch sweep-progress-1214. Written without reading the branch's own 1214 tests' assertions.
Each test states the claim it checks."""
import logging
import math
import re
import types

import pytest

import cards
import config
import dedupe
import dedupe_sweep as ds
import interactions
from test_dedupe_sweep_1213 import S, go  # noqa: F401
from test_merge_lists import L, Failing, lst, row  # noqa: F401
from test_pdf_dupes import live  # noqa: F401
from test_merge_auto_1129 import A, CLEAN_PDF, on  # noqa: F401
from test_v2 import OWNER, OTHER, click


# ---- my own Slack validator (Block Kit limits, documented) -------------------------------------------------------------------
def problems(text, blocks, mention_len=0):
    bad = []
    if len(text or "") + mention_len > 3000:
        bad.append("fallback text > 3000")
    if len(blocks) > 50:
        bad.append("> 50 blocks")
    ids = []
    for i, b in enumerate(blocks):
        if b["type"] == "section":
            t = b["text"]["text"] if i else b["text"]["text"]
            extra = mention_len if i == 0 else 0
            if len(t) + extra > 3000:
                bad.append(f"section {i} {len(t) + extra} chars")
        elif b["type"] == "actions":
            if not (1 <= len(b["elements"]) <= 25):
                bad.append(f"actions {i} has {len(b['elements'])}")
            for e in b["elements"]:
                ids.append(e["action_id"])
                if len(e["action_id"]) > 255 or len(e["text"]["text"]) > 75 or len(e.get("value") or "") > 2000:
                    bad.append("button over a limit")
    if len(ids) != len(set(ids)):
        bad.append("duplicate action_id")
    return bad


def posted_blocks(S):
    return [(m.get("text"), m["blocks"]) for m in S.slack.of("chat.postMessage") if m.get("blocks")]


def review_msgs(S):
    return [(t, b) for t, b in posted_blocks(S) if (t or "").startswith("Duplicate review")]


def approve_buttons_with_rows(blocks):
    """[(number on button, pid value, row text of that number)] using the section text in the same message."""
    text = "\n".join(b["text"]["text"] for b in blocks if b["type"] == "section")
    out = []
    for b in blocks:
        if b["type"] != "actions":
            continue
        for e in b["elements"]:
            m = re.match(r"(Approve|Reject) (\d+)$", e["text"]["text"])
            if not m:
                continue
            k = int(m.group(2))
            rm = re.search(rf"(?m)^{k}\. (.*)$", text)
            out.append((m.group(1), k, e["action_id"], e["value"], rm.group(1) if rm else None))
    return out


# ---- claim 1: valid blocks for any number of pairs, and every click routes to the right pair ----------------------------------
@pytest.mark.parametrize("n", [1, 2, 9, 10, 11, 25, 26, 49, 50, 51, 63])
def test_q1_any_number_of_pairs_valid_and_routed(S, monkeypatch, n):
    go(monkeypatch)
    pids = [S.add(i, name=f"Venue {i}", name2=f"Other {i}") for i in range(1, n + 1)]    # identity group: all wait for a person
    S.sweep()
    msgs = review_msgs(S)
    assert msgs, "no review list posted"
    for t, bl in msgs:
        assert problems(t, bl, mention_len=16) == [], problems(t, bl, 16)
    seen = []
    calls = []
    monkeypatch.setattr(ds, "_one", lambda it, p, *a, **k: (calls.append(p["id"]), ("skipped", "qa"))[1])
    for t, bl in msgs:
        for kind, k, aid, val, rowtext in approve_buttons_with_rows(bl):
            assert kind == "Approve"
            p = S.store.get(val)
            assert rowtext is not None and f"({p['payload']['survivor']})" in rowtext, (k, val, rowtext)   # the button's pair IS the row with its number
            before = len(calls)
            out = S.it.handle(click(aid, val, user=OWNER, ts="1.1"))
            assert out == "sweep:one:skipped" and calls[before:] == [val]
            seen.append(val)
    assert len(seen) == len(set(seen))
    assert set(seen) <= set(pids)
    assert len(seen) == min(n, ds.MAX_MESSAGES * ds.PER_MESSAGE)


def test_q1_sweep_review_batches_route_approve_and_reject_to_their_own_pair(S, monkeypatch):
    go(monkeypatch)
    pids = [S.add(i, name=f"Venue {i}", name2=f"Other {i}") for i in range(1, 24)]
    S.sweep()
    got = []

    class Cap:
        def post_blocks(self, chan, text, blocks, thread_ts=None, notify=False):
            got.append((text, blocks))
            return {"ok": True}
    bot = types.SimpleNamespace(slack=Cap(), store=S.store, post=lambda *a, **k: None)
    ev = {"channel": "D1", "ts": "1.1", "user": OWNER}
    assert ds.command(bot, "sweep review", ev) == "sweep:review:10"
    assert ds.command(bot, "sweep review next", ev) == "sweep:review:10"
    assert ds.command(bot, "sweep review next", ev) == "sweep:review:3"
    vals = []
    for t, bl in got:
        assert problems(t, bl) == []
        rows = approve_buttons_with_rows(bl)
        for kind, k, aid, val, rowtext in rows:
            p = S.store.get(val)
            assert rowtext and f"({p['payload']['survivor']})" in rowtext
            vals.append((kind, val))
    assert sorted({v for _, v in vals}) == sorted(pids)                               # every waiting pair shown once, across batches
    # Reject routes to that pair only, never merges
    kind, k, aid, val, _ = [r for r in approve_buttons_with_rows(got[1][1]) if r[0] == "Reject"][4]
    out = S.it.handle(click(aid, val, user=OWNER, ts="9.9"))
    assert out == "sweep:no:rejected" and S.store.get(val)["status"] == "rejected" and S.ep.payloads == []
    assert sum(S.store.get(p)["status"] == "rejected" for p in pids) == 1


def test_q1_old_bare_action_ids_still_work_or_fail_safe(S, monkeypatch):
    go(monkeypatch)
    a = S.add(1, name="Venue 1", name2="Other 1")
    S.sweep()
    calls = []
    monkeypatch.setattr(ds, "_one", lambda it, p, *x, **k: (calls.append(p["id"]), ("skipped", "qa"))[1])
    assert S.it.handle(click("tb_sweep_one", a, user=OWNER, ts="1.1")) == "sweep:one:skipped" and calls == [a]   # an OLD message's button
    assert S.it.handle(click("tb_sweep_one", "nope", user=OWNER, ts="1.1")) == "sweep:missing"                    # unknown pair: nothing
    assert S.it.handle(click("tb_sweep_oneX", a, user=OWNER, ts="1.1")).startswith("ignored")                     # look-alike id: ignored
    assert S.it.handle(click("tb_sweep_one:", a, user=OWNER, ts="1.1")) == "sweep:one:skipped"                    # empty suffix still the pair in value
    assert calls == [a, a]


def test_q1_non_approver_clicks_change_nothing(S, monkeypatch):
    go(monkeypatch)
    a = S.add(1, name="Venue 1", name2="Other 1")
    S.sweep()
    for aid in (ds.one_id(1), ds.no_id(1), "tb_sweep_one"):
        assert S.it.handle(click(aid, a, user=OTHER, ts="1.1")).startswith("denied")
    assert S.store.get(a)["status"] == "pending" and S.ep.payloads == []


# ---- claim 2: a failed post is reported; the summary never claims a list that was not posted -----------------------------------
@pytest.mark.parametrize("fail_from", [0, 1])
def test_q2_failed_or_partly_failed_post_is_told_to_the_requester(S, monkeypatch, fail_from):
    go(monkeypatch)
    monkeypatch.setenv("SWEEP_PROGRESS_DM", "1")
    for i in range(1, 16):
        S.add(i, name=f"Venue {i}", name2=f"Other {i}")                     # 15 pairs -> 2 review messages
    real = S.it.slack.post_blocks
    n = [0]

    def pb(*a, **k):
        n[0] += 1
        if n[0] > fail_from:
            return {"ok": False, "error": "invalid_blocks"}
        return real(*a, **k)
    monkeypatch.setattr(S.it.slack, "post_blocks", pb)
    S.sweep()
    to_owner = [m["text"] for m in S.slack.of("chat.postMessage") if m.get("channel") == OWNER]
    assert any("could not post the review list" in t for t in to_owner)
    assert any("did NOT post" in t for t in to_owner)
    chan_text = " ".join(m["text"] for m in S.slack.of("chat.postMessage") if m.get("channel") != OWNER)
    assert "the review list is below" not in chan_text


def test_q2_post_that_raises_is_caught_and_reported(S, monkeypatch):
    go(monkeypatch)
    S.add(1, name="Venue 1", name2="Other 1")

    def boom(*a, **k):
        raise TimeoutError("slack down")
    monkeypatch.setattr(S.it.slack, "post_blocks", boom)
    out = S.sweep()
    assert out.startswith("sweep:live")
    assert any("could not post the review list" in m["text"] for m in S.slack.of("chat.postMessage"))


# ---- claim 3: `sweep review` access -------------------------------------------------------------------------------------------
def test_q3_review_denied_to_non_approvers_anywhere(S, monkeypatch):
    go(monkeypatch)
    S.add(1, name="Venue 1", name2="Other 1")
    S.sweep()
    posted = []
    bot = types.SimpleNamespace(slack=types.SimpleNamespace(post_blocks=lambda *a, **k: posted.append(a) or {"ok": True}), store=S.store,
                                post=lambda *a, **k: None)
    for ch in ("D1", "C123"):
        assert ds.command(bot, "sweep review", {"channel": ch, "ts": "1", "user": OTHER}) == "sweep:review-denied"
        assert ds.command(bot, "sweep review", {"channel": ch, "ts": "1", "user": ""}) == "sweep:review-denied"
    assert posted == []


def test_q3_FINDING_review_is_not_dm_only(S, monkeypatch):
    """The claim said 'only to an allowed user in a DM'. The code checks the approver list only: an approver's mention in a channel posts the list there."""
    go(monkeypatch)
    S.add(1, name="Venue 1", name2="Other 1")
    S.sweep()
    posted = []
    bot = types.SimpleNamespace(slack=types.SimpleNamespace(post_blocks=lambda ch, *a, **k: posted.append(ch) or {"ok": True}), store=S.store,
                                post=lambda *a, **k: None)
    said = []
    bot.post = lambda ch, t, ts, footer=False: said.append(t)
    assert ds.command(bot, "<@UBOT> sweep review", {"channel": "CPUBLIC", "ts": "1", "user": OWNER}) == "sweep:review-not-dm"      # fixed 2026-12-14
    assert posted == [] and said and "DM" in said[0]


def test_q3_approve_from_review_runs_the_same_checked_path(S, monkeypatch):
    """A pair whose live listing changed since the sweep is skipped from a `sweep review` Approve exactly as from the original list."""
    go(monkeypatch)
    a = S.add(1, name="Venue 1", name2="Other 1")
    S.sweep()
    got = []
    bot = types.SimpleNamespace(slack=types.SimpleNamespace(post_blocks=lambda ch, t, bl, **k: got.append(bl) or {"ok": True}), store=S.store,
                                post=lambda *a, **k: None)
    ds.command(bot, "sweep review", {"channel": "D1", "ts": "1", "user": OWNER})
    aid = [e for b in got[0] if b["type"] == "actions" for e in b["elements"] if e["text"]["text"].startswith("Approve")][0]["action_id"]
    snap = dict(S.store.get(a)["payload"]["snapshots"]["V10"], Address="999 Other Rd")
    S.live["V10"] = snap
    assert S.it.handle(click(aid, a, user=OWNER, ts="1.1")) == "sweep:one:skipped" and S.ep.payloads == []
    seen = {}
    orig = ds._one

    def spy(it, p, user, chan, thread, info):
        seen["info"] = info
        return orig(it, p, user, chan, thread, info)
    monkeypatch.setattr(ds, "_one", spy)
    S.live.clear()
    S.it.handle(click(aid, a, user=OWNER, ts="1.1"))
    assert seen["info"] is ds._info_for(S.it, a) or seen["info"] == ds._info_for(S.it, a)     # same stamped record as the list


# ---- claim 3b (scope): Reject works on any pending proposal id, not only sweep pairs ----------------------------------------------
def test_q3b_FINDING_reject_button_is_not_limited_to_sweep_pairs(S, monkeypatch):
    go(monkeypatch)
    other = S.store.create("merge", "unrelated card", "w", "why", "n", {"survivor": "X1", "losers": ["X2"]}, key="unrel")
    out = S.it.handle(click(ds.no_id(1), other["id"], user=OWNER, ts="1.1"))
    assert out == "sweep:missing" and S.store.get(other["id"])["status"] == "pending"      # fixed 2026-12-14: only sweep pairs


# ---- claim 4: progress cannot change decisions; resume default off -----------------------------------------------------------
@pytest.mark.parametrize("mode", ["off", "on", "on_dm_raises"])
def test_q4_progress_never_changes_the_outcome(S, monkeypatch, mode):
    go(monkeypatch)
    if mode == "off":
        monkeypatch.setenv("SWEEP_PROGRESS", "0")
    else:
        monkeypatch.setenv("SWEEP_PROGRESS", "1")
        monkeypatch.setenv("SWEEP_PROGRESS_DM", "1")
        monkeypatch.setenv("SWEEP_LOG_EVERY", "1")
        monkeypatch.setenv("SWEEP_DM_MINUTES", "1")
    if mode == "on_dm_raises":
        real = S.it.slack.post_message

        def pm(ch, *a, **k):
            if ch == OWNER:
                raise RuntimeError("dm down")
            return real(ch, *a, **k)
        monkeypatch.setattr(S.it.slack, "post_message", pm)
    ids = [S.add(i) for i in (1, 2, 3)] + [S.add(4, name="Venue 4", name2="Other 4"), S.add(5, name="St. Mary's", name2="St. Mark's")]
    out = S.sweep()
    assert out == "sweep:live:3:2"
    assert sorted(S.ep.payloads) == ["V10", "V20", "V30"]
    assert [S.store.get(i)["status"] for i in ids[3:]] == ["pending", "pending"]


def test_q4_resume_default_off_and_cut_off_cards_put_away(S, monkeypatch):
    monkeypatch.delenv("SWEEP_RESUME", raising=False)
    assert config.sweep_resume() is False
    p = S.add(1)
    S.store.set_meta(ds.RUN_KEY, {"id": "swX", "status": "running", "t": ds._now()})
    S.store.set_meta(ds.REVIEWS_KEY, {"swX": {"groups": {}, "created": [p], "posted": False, "t": ds._now()}})
    ds.startup(S.store)
    assert S.store.get(p)["status"] != "pending" and "swX" not in (S.store.meta(ds.REVIEWS_KEY) or {})


@pytest.mark.parametrize("var,val", [("SWEEP_LOG_EVERY", "nan"), ("SWEEP_DM_MAX", "nan"), ("SWEEP_LOG_EVERY", "inf"), ("SWEEP_DM_MAX", "inf")])
def test_q4_FINDING_junk_env_must_not_leave_the_sweep_claim_stuck(S, monkeypatch, var, val):
    go(monkeypatch)
    monkeypatch.setenv(var, val)
    S.add(1)
    try:
        S.sweep()
    except Exception:  # noqa: BLE001
        pass
    cur = S.store.meta(ds.RUN_KEY)
    assert not (isinstance(cur, dict) and cur.get("status") == "running"), "claim left 'running': next sweep refused for 6 h"


# ---- claim 5: a failing group no longer aborts; failures are counted and reported ----------------------------------------------
def test_q5_failing_group_skipped_and_counted(monkeypatch):
    from proposals import Store
    store = Store()                                   # STATE_DIR is a fresh tmp dir (conftest)
    rows = [{"id": i, "Vendor_ID": f"V{i}"} for i in range(1, 7)]
    monkeypatch.setattr(dedupe, "find_groups", lambda r: [{"ids": [1, 2]}, {"ids": [3, 4]}, {"ids": [5, 6]}])

    class R:
        def __init__(self, *a, **k):
            self.pdf_names, self.pages_used = {}, 0

        def build(self, *a, **k):
            pass
    monkeypatch.setattr(dedupe, "RefIndex", R)

    def bp(g, *a, **k):
        if g["ids"] == [3, 4]:
            raise KeyError("boom")
        return {"title": "t", "what": "w", "why": "y", "next_steps": "n", "payload": {"survivor": f"V{g['ids'][0]}"}, "touches": [],
                "key": f"k{g['ids'][0]}", "plain": {}}
    monkeypatch.setattr(dedupe, "build_proposal", bp)
    prog = ds.Progress(types.SimpleNamespace(post_message=lambda *a, **k: None), "", "swT", dm=False)
    res = dedupe._scan(None, store, "weekly", 10, 1, 0, rows, prog)
    assert len(res["proposals"]) == 2 and prog.errors == 1 and prog.cards_built == 2
    with pytest.raises(KeyError):
        dedupe._scan(None, store, "weekly", 10, 1, 0, [dict(r) for r in rows], None)    # no progress (nightly scan): still stops, as before


def test_q5_failures_appear_in_the_final_message(S, monkeypatch):
    go(monkeypatch)
    monkeypatch.setenv("SWEEP_PROGRESS_DM", "1")
    S.add(1, name="Venue 1", name2="Other 1")
    real_scan = dedupe.scan

    def scan(*a, **k):
        k["progress"]("error", 1, 2)
        return real_scan(*a, **k)
    monkeypatch.setattr(dedupe, "scan", scan)
    S.sweep()
    to_owner = [m["text"] for m in S.slack.of("chat.postMessage") if m.get("channel") == OWNER]
    assert any("1 pair(s) could not be built and were skipped" in t for t in to_owner)


# ---- notify mention on a near-full section ---------------------------------------------------------------------------------------
def test_q6_longest_review_section_still_fits_after_the_mention_is_added():
    label_key = "price_moves_one"
    infos = {}
    pids = [f"p{i}" for i in range(60)]
    for p in pids:
        infos[p] = {"row": "x" * 270, "shown": False, "elig": False, "stamp": "s", "pdf": "v", "fp": "f"}   # not-shown rows add a note layout() does not count
    msgs, more = ds.layout(pids, infos, None)
    shown = [x for m in msgs for x in m["pids"]]
    g = {"label": ds.label_of(label_key), "all": False, "pids": shown, "more": len(more), "msgs": msgs, "pairs": {x: infos[x] for x in shown}}
    n = 0
    worst = 0
    for mi in range(len(msgs)):
        bl, n = ds.review_blocks(g, label_key, "sw1", mi, n)
        worst = max(worst, len(bl[0]["text"]["text"]))
    assert worst + 16 <= 3000, worst
