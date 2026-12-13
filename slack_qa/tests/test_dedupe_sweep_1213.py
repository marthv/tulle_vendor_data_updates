"""Duplicate sweep (DEDUPE_SWEEP, owner 2026-12-13): DEFINITE = every rule the automatic merge needs; UNSURE = a grouped review list; default OFF and
a dry run. Planted bad pairs must never be DEFINITE; the limit cannot be passed by two sweeps or a restart; an after-check failure pauses it."""
import copy
import types

import pytest

import cards
import config
import dedupe
import dedupe_sweep as ds
import interactions
import merge_auto as ma
import xano_search
from test_merge_lists import L, Failing, lst, row  # noqa: F401
from test_pdf_dupes import live  # noqa: F401
from test_merge_auto_1129 import A, CH, CLEAN_PDF, on  # noqa: F401
from test_merge_queue_verify import FAIL
from test_v2 import OWNER, OTHER, click


def mk(w, i, name=None, name2=None, pdf=None, **over):
    """An open, UNPOSTED merge card the way the sweep's scan makes them."""
    sv, ls = f"V{i}0", [f"V{i}1"]
    nm = name or f"Venue {i}"
    snaps = {sv: {"Vendor_ID": sv, "Name": nm, "Address": f"{i} Main St, Austin, TX", "Place_ID": f"ChIJ{i}"},
             ls[0]: {"Vendor_ID": ls[0], "Name": name2 or nm, "Address": f"{i} Main St, Austin, TX", "Place_ID": f"ChIJ{i}"}}
    pl = {"survivor": sv, "losers": ls, "counts": {}, "origin": "suggested", "snapshots": snaps, "pdf_check": copy.deepcopy(pdf or CLEAN_PDF)}
    pl.update(over)
    p = w.store.create("merge", f"{nm} listed 2 times", "w", "why", "n", pl, key=f"sw{i}", plain={"headline": "h", "why": "Suggested.", "happens": "z."})
    return p


@pytest.fixture
def S(A, monkeypatch):                                            # noqa: F811
    monkeypatch.setenv("DEDUPE_SWEEP", "1")
    A.cards, A.held = [], []
    A.bot = types.SimpleNamespace(xano=types.SimpleNamespace(rows=lambda t: ([], False)))
    monkeypatch.setattr(dedupe, "find_groups_held", lambda rows: ([], A.held))
    monkeypatch.setattr(dedupe, "scan", lambda *a, **k: {"proposals": list(A.cards), "groups": len(A.cards) + len(A.held)})

    def live(x, t, c, v):                                         # the live rows = the card's own records unless a test changes them
        out = []
        for p in A.store.all():
            for vid, snap in ((p.get("payload") or {}).get("snapshots") or {}).items():
                if vid in v and t == 11:
                    out.append(A.live.get(vid, snap))
        return out
    A.live = {}
    monkeypatch.setattr(xano_search, "search", live)
    A.add = lambda *a, **k: (A.cards.append(mk(A, *a, **k)), A.cards[-1]["id"])[1]
    A.sweep = lambda: ds.run(A.bot, A.it, CH, None, OWNER)
    A.texts = lambda: [m["text"] for m in A.slack.of("chat.postMessage")]
    A.mergeable = lambda: monkeypatch.setenv("MERGE_AUTO", "1")
    return A


def go(monkeypatch, mx=10, cap=50):
    monkeypatch.setenv("MERGE_AUTO", "1")
    monkeypatch.setenv("MERGE_AUTO_DAILY_CAP", str(cap))
    monkeypatch.setenv("DEDUPE_SWEEP_MAX", str(mx))


# ---- flag off ---------------------------------------------------------------------------------------------------------------------
def test_flag_off_the_command_does_not_exist_and_nothing_runs(S, monkeypatch):
    monkeypatch.delenv("DEDUPE_SWEEP", raising=False)
    assert config.dedupe_sweep() is False and config.dedupe_sweep_max() == 0
    assert ds.command(object(), "@Tulle Bot sweep duplicates", {"channel": "C", "user": OWNER}) is None
    S.add(1)
    assert ds.run(S.bot, S.it, CH, None) == "sweep:off" and S.ep.payloads == []
    assert S.it.handle(click(cards.ACTION_SWEEP_ONE, "x", user=OWNER, ts="1.1")) == "sweep:off"


def test_non_approver_cannot_start_it(S):
    bot = types.SimpleNamespace(post=lambda *a, **k: None, sweep_start=lambda *a: pytest.fail("started"))
    assert ds.command(bot, "sweep duplicates", {"channel": "C", "user": "UNOBODY", "ts": "1"}) == "sweep:denied"


# ---- dry run ----------------------------------------------------------------------------------------------------------------------
def test_dry_run_is_the_default_and_merges_nothing(S, monkeypatch):
    monkeypatch.setenv("MERGE_AUTO", "1")                           # everything ready except DEDUPE_SWEEP_MAX
    ids = [S.add(i) for i in (1, 2, 3)]
    S.add(4, name="Venue 4", name2="Vanue 4")                      # planted: not definite
    assert S.sweep().startswith("sweep:dry:3:1")
    assert S.ep.payloads == [] and not S.chk.calls
    assert [S.store.get(i)["status"] for i in ids] == ["post_failed"] * 3          # put away, so the next scan finds them again
    t = " ".join(S.texts())
    assert "DRY RUN" in t and "Would merge now: 3" in t and "Waiting for a person: 1" in t and "Held back by the scan with no card: 0" in t


def test_junk_or_missing_max_fails_closed(S, monkeypatch):
    for v in ("", "abc", "-5", "0"):
        monkeypatch.setenv("DEDUPE_SWEEP_MAX", v)
        assert config.dedupe_sweep_max() == 0
    monkeypatch.setenv("MERGE_AUTO", "1")
    monkeypatch.setenv("DEDUPE_SWEEP_MAX", "abc")
    S.add(1)
    S.sweep()
    assert S.ep.payloads == []


@pytest.mark.parametrize("missing", ["MERGE_AUTO", "DEDUPE_DRY_RUN", "MERGE_QUEUE"])
def test_a_missing_switch_makes_it_a_dry_run_that_says_why(S, monkeypatch, missing):
    go(monkeypatch)
    if missing == "DEDUPE_DRY_RUN":
        monkeypatch.setenv("DEDUPE_DRY_RUN", "1")
    else:
        monkeypatch.delenv(missing, raising=False) if missing == "MERGE_AUTO" else monkeypatch.setenv(missing, "0")
    S.add(1)
    S.sweep()
    assert S.ep.payloads == [] and "DRY RUN" in " ".join(S.texts())


# ---- DEFINITE vs UNSURE -----------------------------------------------------------------------------------------------------------
def test_planted_bad_pairs_are_never_definite_and_land_in_the_right_group(S, monkeypatch):
    go(monkeypatch)
    good = S.add(1)
    bad_name = S.add(2, name="St. Mary's", name2="St. Mark's")                                        # different businesses, similar names
    bad_price = S.add(3)
    S.prices["V30"] = {"alert": True, "status": "ok", "kinds": ["opening price"], "headline": [12.0], "refusals": []}   # 12% move
    bad_pdf = S.add(4, pdf=dict(CLEAN_PDF, cant=1))             # PDF check with a flag
    bad_files = S.add(5, pdf=dict(CLEAN_PDF, files="none"))
    flagged = S.add(6, pdf=dict(CLEAN_PDF, flags=[{"type": "EXACT", "choice": "hide"}]))              # a PDF flag for a person to decide
    S.sweep()
    assert S.ep.payloads == ["V10"]                                                                    # ONLY the good pair was sent
    for pid in (bad_name, bad_price, bad_pdf, bad_files, flagged):
        assert S.store.get(pid)["status"] == "pending"
    g = S.store.meta(ds.REVIEWS_KEY)
    groups = list(g.values())[0]["groups"]
    assert groups["identity"]["pids"] == [bad_name] and groups["price_moves"]["pids"] == [bad_price]
    assert sorted(groups["pdf"]["pids"]) == sorted([bad_pdf, bad_files])
    assert groups["identity"]["all"] is False and groups["price_moves"]["all"] is False and groups["pdf"]["all"] is True


def test_a_pair_failing_the_live_rules_is_unsure(S, monkeypatch):
    go(monkeypatch)
    S.add(1)
    S.it._rules = lambda pl: "this pair no longer passes the scan's checks (state)"
    S.sweep()
    assert S.ep.payloads == []
    assert list(S.store.meta(ds.REVIEWS_KEY).values())[0]["groups"]["rules"]["pids"]


def test_summary_states_merged_waiting_by_group_and_held_back(S, monkeypatch):
    go(monkeypatch, mx=5)
    S.held = [{"ids": ["1", "2"], "reason": "name"}, {"ids": ["3", "4"], "reason": "mixed_category"}, {"ids": ["5", "6"], "reason": "name"}]
    S.add(1)
    S.add(2, name="St. Mary's", name2="St. Mark's")
    S.sweep()
    t = [x for x in S.texts() if "Duplicate sweep" in x][0]
    assert "Merged: 1" in t and "Waiting for a person: 1" in t and "match closely enough" in t
    assert "Held back by the scan with no card: 3" in t and "2 different names" in t and "1 different categories" in t
    assert "DEDUPE_SWEEP_MAX=5" in t or "daily limit" in t                                          # says which limit applied


# ---- limits -----------------------------------------------------------------------------------------------------------------------
def test_per_sweep_limit_and_the_over_limit_pairs_are_put_away(S, monkeypatch):
    go(monkeypatch, mx=2)
    ids = [S.add(i) for i in (1, 2, 3)]
    S.sweep()
    assert S.ep.payloads == ["V10", "V20"] and S.store.get(ids[2])["status"] == "post_failed"
    assert "over today's limit" in " ".join(S.texts())


def test_the_daily_cap_from_config_is_respected_and_only_a_higher_sweep_max_raises_it(S, monkeypatch):
    go(monkeypatch, mx=5, cap=2)                                                                     # sweep max above the cap: explicit, replaces it
    assert ds.allowance(S.it, 5)[0] == 5 and "replaces" in ds.allowance(S.it, 5)[1]
    go(monkeypatch, mx=5, cap=50)
    assert ds.allowance(S.it, 5)[0] == 5
    go(monkeypatch, mx=100, cap=50)
    assert ds.day_cap(100) == 100 and ds.day_cap(30) == 50
    go(monkeypatch, mx=30, cap=50)
    S.store.set_meta(ma.DAY_KEY, {"day": ma.AutoMerger(S.it).clock().strftime("%Y-%m-%d"), "items": [{"id": f"x{i}"} for i in range(45)], "held": [], "msgs": []})
    n, why = ds.allowance(S.it, 30)
    assert n == 5 and "daily limit of 50" in why and "45" in why                                    # the nightly merges already used 45 of 50


def test_two_sweeps_cannot_pass_the_limit_and_a_restart_does_not_reset_it(S, monkeypatch):
    go(monkeypatch, mx=2)
    for i in (1, 2, 3):
        S.add(i)
    S.sweep()
    assert S.ep.payloads == ["V10", "V20"]
    S.cards.clear()
    S.add(4)
    S.add(5)
    S.store.set_meta(ds.RUN_KEY, {})                                                                 # a restart: only the stored counts survive
    S.sweep()
    assert S.ep.payloads == ["V10", "V20"] and ds.sweep_claimed(S.store, ma.AutoMerger(S.it).clock().strftime("%Y-%m-%d")) == 2


def test_a_second_sweep_while_one_runs_is_refused(S, monkeypatch):
    go(monkeypatch)
    assert ds.begin(S.store, "a") == "" and ds.begin(S.store, "b")
    S.add(1)
    assert S.sweep() == "sweep:busy" and S.ep.payloads == []
    ds.end(S.store, "a")
    assert ds.begin(S.store, "c") == ""


def test_the_claim_is_stored_before_the_click(S, monkeypatch):
    go(monkeypatch, mx=3)
    pid = S.add(1)
    seen = {}
    real = S.it._approve

    def spy(p, *a, **k):
        seen["claimed"] = ds.sweep_claimed(S.store, ma.AutoMerger(S.it).clock().strftime("%Y-%m-%d"))
        return real(p, *a, **k)
    S.it._approve = spy
    S.sweep()
    assert seen["claimed"] == 1


def test_an_after_check_failure_pauses_the_sweep(S, monkeypatch):
    go(monkeypatch, mx=5)
    ids = [S.add(i) for i in (1, 2, 3)]
    S.chk.after_for[ids[0]] = FAIL
    S.sweep()
    assert S.ep.payloads == ["V10"] and S.store.meta("merge_queue_paused")
    assert S.store.get(ids[2])["status"] == "pending"


def test_a_queued_sweep_item_is_not_applied_after_the_sweep_flag_goes_off(S, monkeypatch):
    go(monkeypatch)
    pid = S.add(1)
    S.store.set_meta(ds.PIDS_KEY, [pid])
    monkeypatch.delenv("DEDUPE_SWEEP")
    assert S.it._approve(S.store.get(pid), cards.AUTO_USER, CH, None, "", queued={}) == "skipped:auto-off" and S.ep.payloads == []


# ---- the review list --------------------------------------------------------------------------------------------------------------
def review(S, monkeypatch):
    go(monkeypatch)
    S.add(1, name="St. Mary's", name2="St. Mark's")                                                  # identity
    S.add(2)
    S.prices["V20"] = {"alert": True, "status": "ok", "kinds": ["opening price"], "headline": [15.0], "refusals": []}   # price move
    S.add(3, pdf=dict(CLEAN_PDF, cant=1))
    S.add(4, pdf=dict(CLEAN_PDF, cant=1))
    S.sweep()
    return list(S.store.meta(ds.REVIEWS_KEY).items())[0]


def buttons(S):
    out = []
    for m in S.slack.of("chat.postMessage"):
        for b in m.get("blocks") or []:
            if b["type"] == "actions":
                out += b["elements"]
    return out


def test_identity_and_price_groups_have_approve_one_only_and_the_pdf_group_has_a_confirmed_approve_all(S, monkeypatch):
    sid, rv = review(S, monkeypatch)
    bs = buttons(S)
    alls = [b for b in bs if b["action_id"] == cards.ACTION_SWEEP_ALL]
    assert [b["value"] for b in alls] == [f"{sid}|pdf"]
    assert "2" in alls[0]["confirm"]["title"]["text"] and "PDF check" in alls[0]["confirm"]["text"]["text"]       # the count and the reason, before anything queues
    assert len([b for b in bs if b["action_id"] == cards.ACTION_SWEEP_ONE]) == 4
    assert S.it.handle(click(cards.ACTION_SWEEP_ALL, f"{sid}|identity", user=OWNER, ts="1.1")) == "sweep:all-refused"
    assert S.it.handle(click(cards.ACTION_SWEEP_ALL, f"{sid}|price_moves", user=OWNER, ts="1.1")) == "sweep:all-refused"
    assert S.ep.payloads == []                                                                         # nothing from the unsure groups merged yet


def test_nothing_in_the_review_list_merges_without_a_click_and_only_approvers_click(S, monkeypatch):
    sid, rv = review(S, monkeypatch)
    assert S.ep.payloads == []
    pid = rv["groups"]["identity"]["pids"][0]
    assert S.it.handle(click(cards.ACTION_SWEEP_ONE, pid, user=OTHER, ts="1.1")).startswith("denied")
    assert S.ep.payloads == []
    assert S.it.handle(click(cards.ACTION_SWEEP_ONE, pid, user=OWNER, ts="1.1")) == "sweep:one:merged"
    assert S.ep.payloads == ["V10"] and [c[0] for c in S.chk.calls] == ["before", "after"]            # the same checked queue


def test_approve_all_runs_each_pair_through_the_checks_and_skips_a_changed_pair(S, monkeypatch):
    sid, rv = review(S, monkeypatch)
    a, b = rv["groups"]["pdf"]["pids"]
    S.live["V41"] = dict(S.store.get(b)["payload"]["snapshots"]["V41"], Name="Something Else Now")     # the live row changed since the sweep
    out = S.it.handle(click(cards.ACTION_SWEEP_ALL, f"{sid}|pdf", user=OWNER, ts="1.1"))
    assert out == "sweep:all:1:1:0"
    assert S.ep.payloads == ["V30"] and S.store.get(b)["status"] == "pending"
    assert "changed since the sweep" in " ".join(S.texts())


def test_approve_all_stops_when_the_queue_pauses(S, monkeypatch):
    sid, rv = review(S, monkeypatch)
    a, b = rv["groups"]["pdf"]["pids"]
    S.chk.after_for[a] = FAIL
    out = S.it.handle(click(cards.ACTION_SWEEP_ALL, f"{sid}|pdf", user=OWNER, ts="1.1"))
    assert S.ep.payloads == ["V30"] and out.endswith(":1") and S.store.get(b)["status"] == "pending"


def test_dismiss_group_rejects_and_merges_nothing(S, monkeypatch):
    sid, rv = review(S, monkeypatch)
    assert S.it.handle(click(cards.ACTION_SWEEP_DISMISS, f"{sid}|pdf", user=OWNER, ts="1.1")) == "sweep:dismissed:2"
    assert S.ep.payloads == [] and {S.store.get(p)["status"] for p in rv["groups"]["pdf"]["pids"]} == {"rejected"}


def test_approve_one_on_a_pair_no_longer_pending_is_refused(S, monkeypatch):
    sid, rv = review(S, monkeypatch)
    pid = rv["groups"]["pdf"]["pids"][0]
    S.store.transition(pid, {"pending"}, "rejected", OWNER)
    S.it.handle(click(cards.ACTION_SWEEP_ONE, pid, user=OWNER, ts="1.1"))
    assert S.ep.payloads == []
