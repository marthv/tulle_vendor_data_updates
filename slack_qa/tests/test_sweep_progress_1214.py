"""Sweep progress (2026-12-14): heartbeat logs, a few progress messages to the requester, a failed group is skipped, cards known as they are made,
SWEEP_RESUME adopts a cut-off sweep's cards. None of it changes a merge rule. Builder's own tests; an independent reviewer writes theirs."""
import logging
import types

import pytest

import config
import dedupe
import dedupe_sweep as ds
from test_dedupe_sweep_1213 import S, mk, CH, OWNER  # noqa: F401
from test_merge_lists import L, Failing, lst, row  # noqa: F401
from test_pdf_dupes import live  # noqa: F401
from test_merge_auto_1129 import A, CLEAN_PDF, on  # noqa: F401


class FakeSlack:
    def __init__(self):
        self.sent = []

    def post_message(self, channel, text, **k):
        self.sent.append((channel, text))
        return {"ok": True}


class Clock:
    def __init__(self):
        self.t = 1_000_000.0

    def __call__(self):
        return self.t


@pytest.fixture
def clock(monkeypatch):
    c = Clock()
    monkeypatch.setattr(ds, "_now", c)
    return c


def test_flags_defaults(monkeypatch):
    for k in ("SWEEP_PROGRESS", "SWEEP_PROGRESS_DM", "SWEEP_RESUME"):
        monkeypatch.delenv(k, raising=False)
    assert config.sweep_progress() is True and config.sweep_progress_dm() is True and config.sweep_resume() is False
    monkeypatch.setenv("SWEEP_DM_MAX", "9999")
    assert config.sweep_dm_max() == config.SWEEP_DM_MAX_CEILING


def test_start_message_has_total_and_estimate(clock):
    sl = FakeSlack()
    p = ds.Progress(sl, "U1", "sw1")
    p.start(275, 120)
    ch, text = sl.sent[0]
    assert ch == "U1" and "120 new groups" in text and "275" in text and "estimate" in text.lower()


def test_start_nothing_new_and_unknown(clock):
    sl = FakeSlack()
    ds.Progress(sl, "U1", "a").start(50, 0)
    ds.Progress(sl, "U1", "b").start(50, None)
    assert "nothing new" in sl.sent[0][1] and "no estimate" in sl.sent[1][1]


def test_no_requester_means_no_message(clock):
    sl = FakeSlack()
    p = ds.Progress(sl, "", "sw")
    p.start(5, 5)
    p.finish("x")
    assert sl.sent == []


def test_heartbeat_log_every_n(clock, caplog):
    caplog.set_level(logging.INFO, logger="slack_qa.dedupe_sweep")
    p = ds.Progress(FakeSlack(), "U1", "sw", dm=False, log_every=5)
    for i in range(0, 21):
        clock.t += 10
        p.tick("check", i, 20)
    beats = [r.message for r in caplog.records if "done" in r.message and "of 20" in r.message]
    assert len(beats) == 4                       # 5, 10, 15, 20
    assert "left in this step" in beats[1]


def test_messages_are_few_and_throttled(clock):
    sl = FakeSlack()
    p = ds.Progress(sl, "U1", "sw", minutes=10, max_dm=3)
    p.start(100, 100)
    for i in range(0, 101):
        clock.t += 30                            # 100 items over 50 minutes
        p.tick("check", i, 100)
    progress_msgs = [m for m in sl.sent[1:]]
    assert 1 <= len(progress_msgs) <= 3          # capped; start counted separately
    p.finish("Nothing found: x")
    assert "Nothing found" in sl.sent[-1][1] and len(sl.sent) <= 5


def test_final_message_always_sent_even_over_cap(clock):
    sl = FakeSlack()
    p = ds.Progress(sl, "U1", "sw", max_dm=0)
    p.tick("check", 1, 10)
    p.finish("Nothing found.")
    assert sl.sent and "Nothing found" in sl.sent[-1][1]


def test_eta_uses_measured_speed(clock):
    p = ds.Progress(FakeSlack(), "U1", "sw", dm=False)
    p.tick("check", 0, 100)
    clock.t += 600
    p.tick("check", 10, 100)                     # 60 s each -> 90 left = 90 min
    assert "at the speed so far" in p.eta() and ("90 minutes" in p.eta() or "1.5 hours" in p.eta())


def test_progress_callback_never_raises(clock):
    class Boom:
        def post_message(self, *a, **k):
            raise RuntimeError("slack down")
    p = ds.Progress(Boom(), "U1", "sw")
    p.start(5, 5)
    p.finish("x")
    p("build", 1, 5)
    p("card", 1, 5, "p1")


def test_sweep_run_sends_final_nothing_found_and_start(S, monkeypatch):
    monkeypatch.setenv("SWEEP_PROGRESS_DM", "1")
    monkeypatch.setattr(ds, "Progress", ds.Progress)
    sent = []
    S.slack_post = S.slack.post_message
    monkeypatch.setattr(S.slack, "post_message", lambda ch, text, **k: (sent.append((ch, text)), {"ok": True})[1], raising=False)
    S.sweep()
    to_user = [t for c, t in sent if c == OWNER]
    assert any("Duplicate sweep started" in t for t in to_user)
    assert any("Nothing found" in t for t in to_user)


def test_progress_off_changes_nothing(S, monkeypatch):
    monkeypatch.setenv("SWEEP_PROGRESS", "0")
    S.add(1)
    out = S.sweep()
    assert out.startswith("sweep:dry")


# ---- scan: a failed group is skipped only under a sweep; cards reported as made ----------------------------------------------------
def _groups(n):
    rows, groups = {}, []
    for i in range(n):
        rows[i * 2 + 1] = i
    return rows


def test_scan_skips_a_failing_group_only_with_progress(monkeypatch):
    calls = {"n": 0}
    store = types.SimpleNamespace(
        meta=lambda k, d=0: d, set_meta=lambda *a: None, handled_keys=lambda k: set(),
        create=lambda *a, **k: {"id": f"p{calls['n']}"})
    rows = [{"id": 1, "Vendor_ID": "V1"}, {"id": 2, "Vendor_ID": "V2"}, {"id": 3, "Vendor_ID": "V3"}, {"id": 4, "Vendor_ID": "V4"}]
    monkeypatch.setattr(dedupe, "find_groups", lambda r: [{"ids": [1, 2], "rules": []}, {"ids": [3, 4], "rules": []}])
    monkeypatch.setattr(dedupe.RefIndex, "build", lambda self, w, rowids=None: None)

    def bp(g, byid, refs, **k):
        calls["n"] += 1
        if g["ids"][0] == 1:
            raise RuntimeError("boom")
        return {"title": "t", "what": "w", "why": "y", "next_steps": "n", "payload": {}, "touches": "", "key": "k", "plain": {}}
    monkeypatch.setattr(dedupe, "build_proposal", bp)
    xano = types.SimpleNamespace()
    with pytest.raises(RuntimeError):
        dedupe.scan(xano, store, mode="weekly", max_cards=10, vendor_rows=rows)
    events = []
    calls["n"] = 0
    res = dedupe.scan(xano, store, mode="weekly", max_cards=10, vendor_rows=rows, progress=lambda *a: events.append(a))
    assert len(res["proposals"]) == 1
    kinds = [e[0] for e in events]
    assert "error" in kinds and "card" in kinds and kinds.count("build") >= 2


# ---- SWEEP_RESUME -------------------------------------------------------------------------------------------------------------------
def test_startup_without_resume_puts_cut_off_cards_away_and_with_resume_keeps_them(S, monkeypatch):
    p = mk(S, 1)
    ds.begin(S.store, "swOLD")
    ds.save_review(S.store, "swOLD", created=[p["id"]], t=ds._now())
    monkeypatch.delenv("SWEEP_RESUME", raising=False)
    assert ds.startup(S.store) == 1 and S.store.get(p["id"])["status"] == "post_failed"
    q = mk(S, 2)
    ds.begin(S.store, "swOLD2")
    S.store.set_meta(ds.RUN_KEY, {"id": "swOLD2", "status": "running", "t": ds._now()})
    ds.save_review(S.store, "swOLD2", created=[q["id"]], t=ds._now())
    monkeypatch.setenv("SWEEP_RESUME", "1")
    assert ds.startup(S.store) == 0 and S.store.get(q["id"])["status"] == "pending"


def test_adopt_cut_off_takes_pending_unposted_and_closes_entry(S, monkeypatch):
    monkeypatch.setenv("SWEEP_RESUME", "1")
    a, b = mk(S, 1), mk(S, 2)
    ds.save_review(S.store, "swOLD", created=[a["id"], b["id"]], t=ds._now())
    S.store.void_unposted([b["id"]], "x")
    got = ds.adopt_cut_off(S.store, "swNEW", set())
    assert [g["id"] for g in got] == [a["id"]]
    assert "swOLD" not in (S.store.meta(ds.REVIEWS_KEY) or {})


def test_adopt_ignores_old_entries_and_posted(S, monkeypatch):
    monkeypatch.setenv("SWEEP_RESUME", "1")
    a = mk(S, 1)
    ds.save_review(S.store, "swOLD", created=[a["id"]], t=ds._now() - 3600 * 30)
    assert ds.adopt_cut_off(S.store, "swNEW", set()) == []
