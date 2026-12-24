"""Auto-merge finish (owner 2026-11-29, QA findings 5-7): an unbreakable daily cap, auto-merge only from the scheduler, an Undo for EVERY auto-merge,
the under-10% headline price rule, merge lists that pick themselves up after a restart, and how an automatic approval reads on a card."""
import threading
import types

import pytest

import cards
import config
import interactions
import merge_auto as ma
import merge_lists as ml
from proposals import Store
from test_merge_auto_1129 import A, CH, CLEAN_PDF, make_cards, on  # noqa: F401
from test_merge_lists import L, lst, live                                   # noqa: F401


# --- 1. the cap ------------------------------------------------------------------------------------------------------
def test_cap_two_never_gives_more_than_two_with_a_stale_writeback_in_between(A, monkeypatch):
    on(monkeypatch, cap=2)
    ids = make_cards(A, 5)
    A.auto().run(ids[:2], CH)
    stale = A.store.meta(ma.DAY_KEY)
    A.auto().refresh()                                                      # the sweeper: must not touch the count
    assert A.store.meta(ma.DAY_KEY)["items"] == stale["items"]
    A.auto().run(ids[2:], CH)
    assert len(A.ep.payloads) == 2 and len(A.store.meta(ma.DAY_KEY)["items"]) == 2


def test_a_refresh_that_overlaps_a_pass_cannot_erase_the_count(A, monkeypatch):
    on(monkeypatch, cap=2)
    ids = make_cards(A, 4)
    A.auto().run(ids[:1], CH)                                               # a summary exists now
    real = A.slack.update_message
    seen = []

    def during_update(*a, **k):                                             # a second pass lands while the sweeper is mid-redraw
        if not seen:
            seen.append(1)
            A.auto().run(ids[1:2], CH)
        return real(*a, **k)
    monkeypatch.setattr(A.slack, "update_message", during_update)
    A.store.get(ids[0])                                                     # force a changed message: pretend its state moved
    A.auto()._update(lambda st: st["msgs"][0].update(last="x"))
    A.auto().refresh()
    A.auto().run(ids[2:], CH)
    assert len(A.store.meta(ma.DAY_KEY)["items"]) <= 2 and len(A.ep.payloads) <= 2


def test_the_claim_is_atomic_under_many_threads():
    store = Store.__new__(Store)
    meta = {}
    it = types.SimpleNamespace(store=types.SimpleNamespace(meta=lambda k, d=None: meta.get(k, d), set_meta=lambda k, v: meta.__setitem__(k, v)))
    got = []

    def go(n):
        a = ma.AutoMerger(it)
        got.append(a._claim(f"p{n}", f"V{n}", [], 2))
    ts = [threading.Thread(target=go, args=(n,)) for n in range(40)]
    [t.start() for t in ts]
    [t.join() for t in ts]
    assert got.count("") == 2 and len(meta[ma.DAY_KEY]["items"]) == 2


def test_two_passes_at_once_never_pass_the_cap(A, monkeypatch):
    on(monkeypatch, cap=2)
    ids = make_cards(A, 8)
    ts = [threading.Thread(target=lambda c=c: A.auto().run(c, CH)) for c in (ids[:4], ids[4:])]
    [t.start() for t in ts]
    [t.join() for t in ts]
    assert len(A.ep.payloads) <= 2 and len(A.store.meta(ma.DAY_KEY)["items"]) <= 2


# --- 2. only the scheduler -------------------------------------------------------------------------------------------
def _bot(monkeypatch):
    import dedupe
    import scheduler
    monkeypatch.setenv("DEDUPE_CHANNEL", "CDEDUPE")
    monkeypatch.setenv("MERGE_AUTO", "1")
    calls = []
    slack = types.SimpleNamespace(post_message=lambda *a, **k: {"ok": True, "ts": "1.0"})
    bot = types.SimpleNamespace(xano=types.SimpleNamespace(enabled=True), store=object(), slack=slack, auto_merge=lambda *a: calls.append(a))
    monkeypatch.setattr(dedupe, "scan", lambda *a, **k: {"proposals": [{"id": "p1"}], "groups": 1, "note": ""})
    monkeypatch.setattr(interactions, "post_proposal", lambda *a, **k: {"ok": True})
    return scheduler, bot, calls


def test_a_persons_scan_posts_cards_but_never_auto_merges(monkeypatch):
    scheduler, bot, calls = _bot(monkeypatch)
    assert scheduler.run_dedupe(bot, mode="weekly", max_cards=5) == "dedupe:weekly:1/1"
    assert calls == []


def test_the_nightly_scheduler_pass_does_auto_merge(monkeypatch):
    scheduler, bot, calls = _bot(monkeypatch)
    assert scheduler.run_dedupe(bot, mode="nightly", auto=True).endswith(":1/1")
    assert len(calls) == 1 and calls[0][0] == ["p1"]


def test_the_scheduler_tick_asks_for_auto(monkeypatch):
    import scheduler
    from datetime import datetime, timezone
    seen = []
    monkeypatch.setattr(scheduler, "run_dedupe", lambda bot, now=None, mode=None, max_cards=None, auto=False: seen.append(auto) or "x")
    monkeypatch.setattr(scheduler, "due", lambda *a: True)
    monkeypatch.setenv("DEDUPE_CHANNEL", "C1")
    bot = types.SimpleNamespace(store=types.SimpleNamespace(set_meta=lambda *a: None, meta=lambda *a, **k: None))
    scheduler.Scheduler(bot, clock=lambda: datetime(2026, 11, 30, 3, tzinfo=timezone.utc)).tick()
    assert seen == [True]


# --- 3. an Undo for every auto-merge ---------------------------------------------------------------------------------
def test_every_auto_merge_has_an_undo_split_over_messages(A, monkeypatch):
    on(monkeypatch, cap=25)
    ids = make_cards(A, 13)
    A.auto().run(ids, CH)
    assert len(A.ep.payloads) == 13
    summ = [m for m in A.slack.of("chat.postMessage") if "Automatic merges" in m["text"]]
    assert len(summ) == 2
    undo = [b for m in summ for blk in m["blocks"] if blk["type"] == "actions" for b in blk["elements"] if b.get("action_id") == cards.ACTION_UNDO]
    assert sorted(b["value"] for b in undo) == sorted(ids)
    assert all(len(m["text"]) <= 2900 and len(m["blocks"]) <= 50 for m in summ)


# --- 4. the headline price rule ---------------------------------------------------------------------------------------
def _price(A, sv, **ans):
    A.prices[sv] = ans


@pytest.mark.parametrize("head,applied", [([9.9], True), ([-9.9, 3.0], True), ([10.0], False), ([-10.0], False), ([2.0, 11.5], False), ([None], False)])
def test_a_price_alert_is_merged_only_when_every_headline_change_is_under_ten_percent(A, monkeypatch, head, applied):
    on(monkeypatch)
    ids = make_cards(A, 1)
    _price(A, "V10", alert=True, kinds=["opening price"], headline=head, confirm_text="Note: x. Continue with the merge?")
    A.auto().run(ids, CH)
    assert (A.ep.payloads == ["V10"]) is applied
    assert A.store.get(ids[0])["status"] == ("applied" if applied else "pending")


@pytest.mark.parametrize("ans", [
    {"alert": True, "kinds": ["hand-reviewed rule"], "headline": [1.0]},
    {"alert": True, "kinds": ["price shown or not"], "headline": [None]},
    {"alert": True, "kinds": ["can't compute"], "headline": [], "cant": True},
    {"alert": True, "kinds": ["room"], "headline": [1.0], "status": "failed"},
    {"alert": True, "kinds": ["room"], "headline": [1.0], "transient": True},
    {"alert": True, "kinds": ["room"], "headline": [1.0], "refusals": ["Xano would refuse"]},
    {"alert": True},                                                         # an alert that does not say how big: never
])
def test_a_price_alert_that_is_not_a_small_headline_change_is_never_merged(A, monkeypatch, ans):
    on(monkeypatch)
    ids = make_cards(A, 1)
    _price(A, "V10", **ans)
    A.auto().run(ids, CH)
    assert A.ep.payloads == [] and A.store.get(ids[0])["status"] == "pending"


def test_the_ten_percent_limit_is_an_env_setting(A, monkeypatch):
    on(monkeypatch)
    monkeypatch.setenv("MERGE_AUTO_MAX_PRICE_PCT", "5")
    assert config.merge_auto_max_price_pct() == 5
    ids = make_cards(A, 1)
    _price(A, "V10", alert=True, kinds=["room"], headline=[6.0])
    A.auto().run(ids, CH)
    assert A.ep.payloads == []


def _side(total, kind="venue", visible=True, guests=100):
    return {"total": total, "kind": kind, "visible": visible, "text": f"${total}", "guests": guests, "all_spaces": {}, "space_key": None,
            "by_guests": {g: total for g in (100, 50, 150, 200)}, "rows": [], "space": "Ballroom"}


def _headline(now1, now2, after):
    import price_impact as pi
    out = {"now": {"V1": _side(now1), "V2": _side(now2)}, "after": _side(after), "_why": [], "notes": []}
    pi._reasons(out, lambda t, v: [], "V1", ["V2"])
    return out


def test_price_impact_records_the_headline_change_per_listing():
    out = _headline(10000, 10990, 10000)               # V2 moves -9.0%: a note at most, never a headline alert
    assert out["headline"] == [0.0, pytest.approx(-9.0, abs=0.01)] and not [k for k, _ in out["_why"] if k == "opening price"]
    out = _headline(10000, 20000, 10000)               # V2 moves -50%: an opening-price alert and a big number
    assert any(abs(h) >= 10 for h in out["headline"]) and any(k == "opening price" for k, _ in out["_why"])


def test_a_price_that_appears_or_disappears_is_a_none_in_the_headline_list():
    import price_impact as pi
    out = {"now": {"V1": _side(10000), "V2": _side(0, "none", False)}, "after": _side(10000), "_why": [], "notes": []}
    pi._reasons(out, lambda t, v: [], "V1", ["V2"])
    assert out["headline"] == [0.0] and not out["_why"]            # a hidden loser nobody saw is no change for couples
    out = {"now": {"V1": _side(0, "none", False), "V2": _side(0, "none", False)}, "after": _side(10000), "_why": [], "notes": []}
    pi._reasons(out, lambda t, v: [], "V1", ["V2"])
    assert None in out["headline"] and any(k == "price shown or not" for k, _ in out["_why"])


def test_the_card_answer_carries_kinds_and_headline():
    import inspect
    import merge_checks
    src = inspect.getsource(merge_checks._compute_price if hasattr(merge_checks, "_compute_price") else merge_checks)
    assert '"kinds": list(r.get("kinds")' in src and '"headline": [' in src


# --- 5. merge lists pick themselves up --------------------------------------------------------------------------------
def _stuck(L, monkeypatch, n=3):
    l = lst(n=n)
    L.all_rows(l)
    monkeypatch.setenv("MERGE_HOLD", "a PDF batch is running")
    ts = L.post_card(l)
    L.approve(ts, "t-list")
    assert L.ep.calls == []
    return ts


def test_a_running_list_resumes_by_itself_after_a_restart_with_a_note_and_skips_merged_pairs(L, monkeypatch):
    _stuck(L, monkeypatch)
    L.rows["V21"]["merged_into"] = "V20"                                    # merged by hand while the bot was down
    it2 = L.build(store=Store(L.store.path))
    it2.lists.booted = False
    it2.lists.kick()                                                        # the sweeper before the warm-up: does nothing
    assert it2.store.queue_ids() and L.ep.calls == [] and not any("Picked up again" in t for t in L.texts())
    monkeypatch.delenv("MERGE_HOLD")
    assert it2.lists.resume_after_restart() == "resumed"
    it2.pump()
    it2.lists.step()
    assert "Picked up again after a restart." in L.texts()
    assert L.ep.payloads == ["V10", "V30"]                                  # V20 was already merged: skipped, never sent
    assert it2.store.meta(ml.RUN_KEY)["finished"]


def test_a_list_paused_before_the_restart_stays_paused(L, monkeypatch):
    L.ep.fail = {"V10"}
    l = lst(n=3)
    L.all_rows(l)
    L.approve(L.post_card(l), "t-list")                                     # V10 fails: the list and queue pause
    sent = list(L.ep.payloads)
    it2 = L.build(store=Store(L.store.path))
    it2.lists.booted = False
    assert it2.lists.resume_after_restart() == "paused"
    assert it2.lists.booted and L.ep.payloads == sent and not any("Picked up again" in t for t in L.texts())


def test_no_active_list_means_nothing_to_resume(L):
    assert L.it.lists.resume_after_restart() == "idle"


def test_resending_the_list_command_for_a_running_list_resumes_it_instead_of_busy(L, monkeypatch):
    ts = _stuck(L, monkeypatch)
    monkeypatch.delenv("MERGE_HOLD")
    it2 = L.build(store=Store(L.store.path))
    assert L.approve(ts, "t-list", it=it2) == "list:resumed"
    it2.pump()
    it2.lists.step()
    assert L.ep.payloads == ["V10", "V20", "V30"] and "Picked up again after a restart." in L.texts()
    assert any("picked it up again" in str(m) for m in L.slack.of("chat.postEphemeral"))


def test_a_different_list_is_still_busy_while_one_runs(L, monkeypatch):
    _stuck(L, monkeypatch)
    l2 = lst("other", 1)
    L.all_rows(l2)
    assert L.approve(L.post_card(l2), "other") == "list:busy"


# --- 6. how an automatic approval reads ------------------------------------------------------------------------------
def test_an_automatic_approval_reads_as_merged_automatically_not_a_person():
    p = {"status": "applied", "decided_by": cards.AUTO_USER, "result_text": "3 rows moved."}
    t = cards.outcome_line(p)
    assert "Merged automatically by Tulle Bot (passed every check)" in t and "<@" not in t and "Approved by" not in t
    assert "Approved by <@U1>" in cards.outcome_line({"status": "applied", "decided_by": "U1", "result_text": "x"})
    q = cards.outcome_line({"status": "queued", "queued": {"user": cards.AUTO_USER}, "decided_by": None})
    assert "Merged automatically by Tulle Bot (passed every check)" in q and "<@" not in q
    assert "<@" not in cards.outcome_line({"status": "applying", "decided_by": cards.AUTO_USER})
    u = cards.outcome_line({"status": "undone", "decided_by": cards.AUTO_USER, "undo_by": "U2", "result_text": "ok"})
    assert "undone by <@U2>" in u and "first merged automatically by Tulle Bot (passed every check)" in u


def test_qa_fix_empty_headline_and_other_kinds_are_held(monkeypatch):
    """QA 11-29: an alert with no headline numbers, or any alert kind besides the headline price, stays a card."""
    import merge_auto, merge_lists as ml
    def card(kinds, head):
        return {"payload": {"price": {"kinds": kinds, "headline": head}}}
    monkeypatch.setattr(ml.ListRunner, "price_hold", staticmethod(lambda priced, p: ml.PRICE_CHANGES))
    if True:
        assert merge_auto.price_ok("price:alert", card(["search filter"], [])) != ""
        assert merge_auto.price_ok("price:alert", card(["opening price"], [])) != ""
        assert merge_auto.price_ok("price:alert", card(["room"], [0.0])) != ""
        assert merge_auto.price_ok("price:alert", card(["own figures or estimate"], [0.0])) != ""
        assert merge_auto.price_ok("price:alert", card(["opening price"], [5.0])) == ""
        assert merge_auto.price_ok("price:alert", card(["opening price"], [10.0])) != ""


def test_a_pair_stuck_paused_inside_the_list_is_released_by_resume():
    """Owner 2026-11-29: queue not paused, one list item 'paused' -> the list sat still. release_paused_items puts it back to todo."""
    import merge_lists as ml

    class Store:
        def __init__(self):
            self.m = {ml.RUN_KEY: {"name": "k", "channel": "C", "thread": "1.1", "progress_ts": None,
                                   "items": [{"i": 1, "status": "merged"}, {"i": 2, "status": "paused"}, {"i": 3, "status": "todo"}]}}
        def meta(self, k):
            return self.m.get(k)
        def set_meta(self, k, v):
            self.m[k] = v

    class Slack:
        def post_message(self, *a, **k):
            return {"ts": "2.2"}
        def update_message(self, *a, **k):
            return {"ok": True}

    import datetime as dt
    class It:
        store, slack = Store(), Slack()
        clock = staticmethod(lambda: dt.datetime(2026, 11, 29, tzinfo=dt.timezone.utc))
    r = ml.ListRunner.__new__(ml.ListRunner)
    r.it = It
    assert r.release_paused_items("U1") == 1
    assert [i["status"] for i in It.store.m[ml.RUN_KEY]["items"]] == ["merged", "todo", "todo"]
    It.store.m["merge_queue_paused"] = {"card": "x"}
    It.store.m[ml.RUN_KEY]["items"][1]["status"] = "paused"
    assert r.release_paused_items("U1") == 0           # a real queue pause still needs the queue Resume


def test_list_merges_small_headline_change_only_when_switched_on(monkeypatch):
    """Owner 2026-11-29: with MERGE_LIST_SMALL_PRICE_OK=1 a list follows the auto-merge price rule (<10% headline, no other kind)."""
    import config, merge_auto, merge_lists as ml
    monkeypatch.setattr(ml.ListRunner, "price_hold", staticmethod(lambda priced, p: ml.PRICE_CHANGES))
    small = {"payload": {"price": {"kinds": ["opening price"], "headline": [4.0]}}}
    big = {"payload": {"price": {"kinds": ["opening price"], "headline": [12.0]}}}
    room = {"payload": {"price": {"kinds": ["room"], "headline": [0.0]}}}
    assert merge_auto.price_ok("price:alert", small) == ""
    assert merge_auto.price_ok("price:alert", big) != ""
    assert merge_auto.price_ok("price:alert", room) != ""
    monkeypatch.setenv("MERGE_LIST_SMALL_PRICE_OK", "1")
    assert config.merge_list_small_price_ok() is True
    monkeypatch.delenv("MERGE_LIST_SMALL_PRICE_OK")
    assert config.merge_list_small_price_ok() is False
