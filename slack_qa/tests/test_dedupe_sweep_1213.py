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
    monkeypatch.setenv("DEDUPE_SWEEP_PAUSE", "0")
    monkeypatch.setenv("SWEEP_PROGRESS_DM", "0")                   # progress messages have their own tests (test_sweep_progress_1214.py)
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
    assert len([b for b in bs if b["action_id"].startswith(cards.ACTION_SWEEP_ONE)]) == 4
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


# ---- round 3 review (F1-F7) ------------------------------------------------------------------------------------------------------
def rv_of(S):
    return list(S.store.meta(ds.REVIEWS_KEY).items())[0]


def all_text(S):
    out = []
    for m in S.slack.of("chat.postMessage"):
        out.append(m.get("text") or "")
        for b in m.get("blocks") or []:
            if b["type"] == "section":
                out.append(b["text"]["text"])
    return "\n".join(out)


def test_f1_every_row_shows_both_listings_the_price_note_and_the_pdf_note(S, monkeypatch):
    go(monkeypatch)
    S.add(1, name="St. Mary's", name2="St. Mark's")
    S.prices["V20"] = {"alert": True, "status": "ok", "kinds": ["opening price"], "headline": [15.0], "refusals": []}
    S.add(2)
    S.add(3, pdf=dict(CLEAN_PDF, cant=1))
    S.sweep()
    t = all_text(S)
    for needle in ("St. Mary&#39;s", "St. Mark", "V10", "V11", "1 Main St, Austin, TX", "Price: moves +15%", "Price: no change for couples", "PDFs: 2 visible, no likely duplicates, 1 pair(s) could not be told apart"):
        assert needle.replace("&#39;", "'") in t.replace("&#39;", "'") or needle in t, needle


def test_f1_a_row_that_cannot_show_both_names_has_no_approve_button(S, monkeypatch):
    go(monkeypatch)
    pid = S.add(1, name2=" ")
    S.sweep()
    assert [b for b in buttons(S) if b["action_id"].startswith(cards.ACTION_SWEEP_ONE)] == []
    assert "no Approve button" in all_text(S)
    sid, rv = rv_of(S)
    assert S.it.handle(click(cards.ACTION_SWEEP_ONE, pid, user=OWNER, ts="1.1")) == "sweep:one:skipped" and S.ep.payloads == []


def test_f2_a_price_that_moved_after_the_list_is_refused_on_both_presses_and_in_approve_all(S, monkeypatch):
    go(monkeypatch)
    a = S.add(1, pdf=dict(CLEAN_PDF, cant=1))
    b = S.add(2, pdf=dict(CLEAN_PDF, cant=1))
    S.sweep()
    sid, rv = rv_of(S)
    S.prices["V10"] = {"alert": True, "status": "ok", "kinds": ["opening price"], "headline": [42.0], "refusals": [], "stamp": "s2"}      # moved AFTER the list was posted
    assert S.it.handle(click(cards.ACTION_SWEEP_ONE, a, user=OWNER, ts="1.1")) == "sweep:one:skipped"
    assert S.it.handle(click(cards.ACTION_SWEEP_ONE, a, user=OWNER, ts="1.1")) == "sweep:one:skipped"        # pressing twice must not merge it
    assert S.ep.payloads == []
    S.prices["V20"] = {"alert": True, "status": "ok", "kinds": ["opening price"], "headline": [42.0], "refusals": [], "stamp": "s2"}
    out = S.it.handle(click(cards.ACTION_SWEEP_ALL, f"{sid}|pdf", user=OWNER, ts="1.1"))
    assert out == "sweep:all:0:2:0" or out.startswith("sweep:all:0:"), out
    assert S.ep.payloads == []


def test_f2_a_pdf_choice_the_list_did_not_show_is_never_applied(S, monkeypatch):
    go(monkeypatch)
    flag = {"type": "EXACT", "choice": "keep", "keep_pdf_id": "K1", "hide_pdf_id": "H1", "hide": {"label": "Rate sheet"}, "keep": {"label": "Rate sheet"}, "n": 1, "confidence": "high"}
    pid = S.add(1, pdf=dict(CLEAN_PDF, flags=[flag]))
    S.sweep()
    sid, rv = rv_of(S)
    S.store.set_pdf_choice(pid, 1, "hide", OWNER)                                               # a default hide appears after the list was posted
    assert S.store.get(pid)["payload"]["pdf_check"]["flags"][0]["choice"] == "hide"
    assert S.it.handle(click(cards.ACTION_SWEEP_ONE, pid, user=OWNER, ts="1.1")) == "sweep:one:skipped"
    assert S.ep.payloads == [] and "PDF choices" in " ".join(S.texts() + [m.get("text", "") for m in S.slack.of("chat.postEphemeral")])


def test_f2_a_pair_the_list_says_will_hide_a_pdf_shows_it_and_is_approve_one_only(S, monkeypatch):
    go(monkeypatch)
    flag = {"type": "EXACT", "choice": "hide", "keep_pdf_id": "K1", "hide_pdf_id": "H1", "hide": {"label": "Rate sheet 2026"}, "keep": {"label": "Rate sheet 2026"}, "n": 1, "confidence": "high"}
    S.add(1, pdf=dict(CLEAN_PDF, flags=[flag]))
    S.add(2, pdf=dict(CLEAN_PDF, flags=[flag]))
    S.sweep()
    assert "WILL HIDE: Rate sheet 2026" in all_text(S)
    assert [b for b in buttons(S) if b["action_id"] == cards.ACTION_SWEEP_ALL] == []


def test_f3_approve_all_comes_from_what_the_pair_passed_not_from_the_words(S, monkeypatch):
    go(monkeypatch)
    S.add(1, name="St. Mary's", name2="St. Mark's")                    # fails identity
    S.add(2)
    S.prices["V20"] = {"status": "ok", "cant": True}                   # price could not be checked
    S.add(3, pdf=dict(CLEAN_PDF, cant=1))                              # passed identity and price; PDF only
    monkeypatch.setattr(ds, "group_of", lambda why: "pdf")             # every reason now reads like a PDF one
    S.sweep()
    sid, rv = rv_of(S)
    gs = rv["groups"]
    assert gs["pdf"]["all"] is True and len(gs["pdf"]["pids"]) == 1
    assert gs["pdf_one"]["all"] is False and len(gs["pdf_one"]["pids"]) == 2
    assert S.it.handle(click(cards.ACTION_SWEEP_ALL, f"{sid}|pdf_one", user=OWNER, ts="1.1")) == "sweep:all-refused"


def test_f3_a_pair_whose_checks_crashed_is_approve_one_only(S, monkeypatch):
    go(monkeypatch)
    S.add(1)
    S.add(2)
    real = S.it._rules
    S.it._rules = lambda pl: (_ for _ in ()).throw(RuntimeError("boom")) if pl.get("survivor") == "V10" else real(pl)
    S.sweep()
    sid, rv = rv_of(S)
    assert rv["groups"]["other_one"]["all"] is False and len(rv["groups"]["other_one"]["pids"]) == 1
    assert "could not be checked" in all_text(S)


def test_f4_dedupe_sweep_max_has_a_ceiling_of_50_in_code(monkeypatch):
    monkeypatch.setenv("DEDUPE_SWEEP_MAX", "500")
    assert config.dedupe_sweep_max() == 50
    monkeypatch.setenv("DEDUPE_SWEEP_MAX", "7")
    assert config.dedupe_sweep_max() == 7


def test_f5_startup_puts_away_the_unposted_cards_of_a_cut_off_sweep(S, monkeypatch):
    go(monkeypatch)
    ids = [S.add(i, pdf=dict(CLEAN_PDF, cant=1)) for i in (1, 2)]
    S.store.set_meta(ds.RUN_KEY, {"id": "swX", "status": "running", "t": 1})
    S.store.set_meta(ds.REVIEWS_KEY, {"swX": {"groups": {}, "created": ids, "posted": False, "t": ds._now()}})
    assert ds.startup(S.store) == 2
    assert {S.store.get(i)["status"] for i in ids} == {"post_failed"}
    assert S.store.meta(ds.RUN_KEY)["status"] == "interrupted"


def test_f5_an_expired_list_puts_its_unposted_cards_away(S, monkeypatch):
    go(monkeypatch)
    ids = [S.add(i, pdf=dict(CLEAN_PDF, cant=1)) for i in (1, 2)]
    S.store.set_meta(ds.REVIEWS_KEY, {"old": {"groups": {}, "created": ids, "posted": True, "t": ds._now() - ds.EXPIRE_S - 5}})
    ds.save_review(S.store, "new", created=[])
    assert {S.store.get(i)["status"] for i in ids} == {"post_failed"} and "old" not in S.store.meta(ds.REVIEWS_KEY)


def test_f5_the_review_is_saved_as_it_is_built_and_an_error_stays_an_error(S, monkeypatch):
    go(monkeypatch)
    ids = [S.add(1), S.add(2)]
    saw = []
    def boom(*a, **k):
        saw.append(list(S.store.meta(ds.REVIEWS_KEY).values())[0]["created"])           # already saved before the first check
        raise RuntimeError("x")
    monkeypatch.setattr(S.it, "_price", boom)
    S.sweep()
    assert saw and saw[0] == ids
    assert S.store.meta(ds.RUN_KEY)["status"] == "done"
    # a failure outside the per-pair checks must leave "error"
    S.store.set_meta(ds.RUN_KEY, {"id": "z", "status": "done", "t": 0})
    monkeypatch.setattr(ds, "_run", lambda *a, **k: (_ for _ in ()).throw(RuntimeError("late")))
    assert ds.run(S.bot, S.it, CH, None, OWNER) == "sweep:error"
    assert S.store.meta(ds.RUN_KEY)["status"] == "error"


def test_f5_a_dry_run_does_not_move_the_nightly_scan_marker(S, monkeypatch):
    S.store.set_meta("dedupe_max_id", 5)
    S.add(1)
    monkeypatch.setattr(dedupe, "scan", lambda *a, **k: (S.store.set_meta("dedupe_max_id", 999), {"proposals": list(S.cards), "groups": 1})[1])
    S.sweep()                                                         # DEDUPE_SWEEP_MAX unset = dry run
    assert S.store.meta("dedupe_max_id") == 5


def test_f6_pause_between_checks_yielding_to_a_click_and_the_running_claim_is_refreshed(S, monkeypatch):
    go(monkeypatch)
    monkeypatch.setenv("DEDUPE_SWEEP_PAUSE", "2")
    for i in (1, 2, 3):
        S.add(i, pdf=dict(CLEAN_PDF, cant=1))
    slept, stamps, ticks = [], [], iter(range(1000, 2000))
    monkeypatch.setattr(ds, "_now", lambda: next(ticks))
    real = S.it._price
    def price(*a, **k):
        stamps.append(S.store.meta(ds.RUN_KEY)["t"])
        return real(*a, **k)
    monkeypatch.setattr(S.it, "_price", price)
    def sleep(sec):
        slept.append(sec)
        ds._PEOPLE = 0                                                # the person's click finishes during the first wait
    monkeypatch.setattr(ds, "_sleep", sleep)
    ds._PEOPLE = 1                                                    # a person's click is being handled when the sweep starts
    S.sweep()
    assert slept[0] == 0.5 and slept.count(2.0) == 3                  # waited for the person first, then 2 s after each of the 3 checks
    assert stamps == sorted(stamps) and len(set(stamps)) == 3          # the running claim is refreshed before every check


def test_f6_a_person_click_marks_the_sweep_to_wait(S, monkeypatch):
    seen = []
    S.it.handle = lambda payload: seen.append(ds._PEOPLE) or "x"
    assert S.it.handle_safe({}) == "x" and seen == [1] and ds._PEOPLE == 0


def test_f7_a_group_is_capped_at_five_messages_and_the_rest_waits(S, monkeypatch):
    go(monkeypatch)
    ids = [S.add(i, pdf=dict(CLEAN_PDF, cant=1)) for i in range(1, 71)]
    S.sweep()
    sid, rv = rv_of(S)
    g = rv["groups"]["pdf"]
    assert len(g["pids"]) == 50 and g["more"] == 20 and len(g["msgs"]) == 5
    msgs = [m for m in S.slack.of("chat.postMessage") if any(b["type"] == "actions" for b in (m.get("blocks") or []))]
    assert len(msgs) == 5
    assert "20 more waiting" in all_text(S) and "20 of them did not fit" in all_text(S)
    away = [i for i in ids if S.store.get(i)["status"] == "post_failed"]
    assert len(away) == 20                                              # the pairs that did not fit can be suggested again
    out = S.it.handle(click(cards.ACTION_SWEEP_ALL, f"{sid}|pdf", user=OWNER, ts="1.1"))
    assert out.startswith("sweep:all:") and len(S.ep.payloads) <= 50      # Approve all never reaches the pairs that were not shown


# ---- round 4 leftovers (L1-L3) ---------------------------------------------------------------------------------------------------
def test_l1_an_exception_partway_puts_the_sweeps_unposted_cards_away(S, monkeypatch):
    go(monkeypatch)
    ids = [S.add(1, pdf=dict(CLEAN_PDF, cant=1)), S.add(2, pdf=dict(CLEAN_PDF, cant=1))]
    monkeypatch.setattr(ds, "summary_text", lambda *a, **k: (_ for _ in ()).throw(RuntimeError("summary")))
    assert S.sweep() == "sweep:error"
    assert S.store.meta(ds.RUN_KEY)["status"] == "error"
    assert {S.store.get(i)["status"] for i in ids} == {"post_failed"}


def test_l1_startup_cleans_a_run_left_in_error_and_lists_never_fully_posted(S, monkeypatch):
    go(monkeypatch)
    a, b = S.add(1, pdf=dict(CLEAN_PDF, cant=1)), S.add(2, pdf=dict(CLEAN_PDF, cant=1))
    S.store.set_meta(ds.RUN_KEY, {"id": "swE", "status": "error", "t": 1})
    S.store.set_meta(ds.REVIEWS_KEY, {"swE": {"groups": {}, "created": [a], "posted": True, "t": ds._now()},
                                      "swN": {"groups": {}, "created": [b], "posted": False, "t": ds._now()}})
    assert ds.startup(S.store) == 2
    assert {S.store.get(a)["status"], S.store.get(b)["status"]} == {"post_failed"} and S.store.meta(ds.REVIEWS_KEY) == {}


def test_l2_with_the_switch_off_startup_puts_away_every_unposted_sweep_card_and_closes_the_lists(S, monkeypatch):
    go(monkeypatch)
    ids = [S.add(1, pdf=dict(CLEAN_PDF, cant=1)), S.add(2, pdf=dict(CLEAN_PDF, cant=1))]
    S.sweep()
    assert S.store.meta(ds.REVIEWS_KEY)
    monkeypatch.delenv("DEDUPE_SWEEP")
    assert ds.startup(S.store) == 2
    assert {S.store.get(i)["status"] for i in ids} == {"post_failed"} and S.store.meta(ds.REVIEWS_KEY) == {}


def test_l3_counting_a_click_never_waits_for_the_sweep_lock_and_put_away_is_one_write(S, monkeypatch):
    import threading
    got = []
    with ds._LOCK:                                                    # the sweep lock is held (a long clean-up)
        t = threading.Thread(target=lambda: (ds.person_click().__enter__(), got.append(ds._PEOPLE), ds.person_click().__exit__()))
        t.start()
        t.join(2)
        assert not t.is_alive() and got                               # the click was counted without it
    ds._PEOPLE = 0
    ids = [S.add(i, pdf=dict(CLEAN_PDF, cant=1)) for i in range(1, 8)]
    saves = []
    real = S.store._save
    monkeypatch.setattr(S.store, "_save", lambda: (saves.append(1), real())[1])
    assert ds.put_away(S.store, ids, "x") == 7 and len(saves) == 1


def test_a_mention_counts_as_a_persons_action_for_the_yield():
    import bot as botmod
    seen = []
    b = botmod.Bot.__new__(botmod.Bot)
    b.handle = lambda payload: seen.append(ds._PEOPLE) or "x"
    assert b.handle_safe({}) == "x" and seen == [1] and ds._PEOPLE == 0
