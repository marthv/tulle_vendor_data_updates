"""Reviewed merge lists (owner 2026-11-29): "@Tulle Bot merge list <name>" -> one card -> Approve list -> every merge runs
through the existing checked queue, one at a time, and the list stops at the first non-pass.

Planted bad cases: a merge that fails mid-list (the next one must never be sent), pairs already merged / missing / hidden /
chained (skipped, never sent), a non-approver (refused), the flag off (the command does not exist), a restart mid-list."""
import json
from datetime import datetime, timedelta, timezone

import pytest

import cards
import config
import interactions
import merge_lists as ml
from fakes import mention
from proposals import Store
from test_merge_queue import Ep578
from test_merge_queue_verify import FakeChecker
from test_pdf_dupes import live  # noqa: F401
from test_v2 import OTHER, OWNER, RecSlack, click
from test_vendor_actions import make_bot

CH = "CDEDUPE"


def row(v, **kw):
    return dict({"id": int(v[1:]), "Vendor_ID": v, "Validated_Data": "1", "merged_into": ""}, **kw)


def lst(name="t-list", n=3):
    return {"name": name, "source": "Kate sheet, tier 1", "merges": [
        {"group": i, "survivor": f"V{i}0", "losers": [f"V{i}1"]} for i in range(1, n + 1)]}


class Failing(Ep578):
    """ep578 stand-in: the merge whose survivor is in `fail` answers with an error, the rest succeed."""
    def __init__(self, fail=()):
        super().__init__()
        self.fail, self.payloads = set(fail), []

    def __call__(self, payload, user, pid, mode="apply", dry_run=True):
        self.payloads.append(payload["survivor"])
        if payload["survivor"] in self.fail:
            return {"ok": False, "dry_run": False, "text": "Xano said no.", "result": {}}
        return super().__call__(payload, user, pid, mode=mode, dry_run=dry_run)


@pytest.fixture
def L(live, tmp_path, monkeypatch):                                          # noqa: F811
    monkeypatch.setenv("MERGE_LISTS", "1")
    monkeypatch.setenv("MERGE_QUEUE_VERIFY", "1")
    d = tmp_path / "lists"
    d.mkdir()
    monkeypatch.setattr(ml, "LIST_DIR", d)
    w = type("W", (), {})()
    w.dir, w.rows, w.made, w.prices = d, {}, [], {}
    w.write = lambda data: (d / f"{data['name']}.json").write_text(json.dumps(data), encoding="utf-8")
    w.store, w.slack, w.ep, w.chk = Store(), RecSlack(), Failing(), FakeChecker()

    def build(store=None, rows_fn=None):
        store = store or w.store

        def proposer(vendors, ev, channel, thread, say, survivor_vid=""):      # stands in for Bot._propose_merge
            sv = str(vendors[0]["Vendor_ID"])
            ls = [str(v["Vendor_ID"]) for v in vendors[1:]]
            w.made.append((sv, ls))
            p = store.create("merge", f"t{sv}", "w", "why", "n", {"survivor": sv, "losers": ls, "counts": {}},
                             key=f"k{sv}", plain={"headline": "h", "why": "Asked for in Slack.", "happens": "z."})
            interactions.post_proposal(w.slack, store, channel, p, thread_ts=thread)
            return "merge:proposed"
        it = interactions.Interactions(slack=w.slack, store=store, apply_fns={"merge": w.ep}, sweep=False,
                                       list_proposer=proposer, checker=w.chk,
                                       list_lookup=rows_fn or (lambda vids: {v: w.rows[v] for v in vids if v in w.rows}))
        it.lists.async_kick = False
        def price(pid, *a, **k):                         # the price maths is the existing suites' job; here it is a planted answer per survivor
            sv = store.get(pid)["payload"]["survivor"]
            ans = dict({"status": "ok", "alert": False, "cant": False}, **w.prices.get(sv, {}))
            store.set_price(pid, ans)
            return "price:" + ("alert" if ans.get("alert") else "ok")
        it._price = price
        return it
    w.build = build
    w.it = build()
    w.all_rows = lambda l: w.rows.update({v: row(v) for m in l["merges"] for v in [m["survivor"]] + m["losers"]})

    def post_card(l):
        w.write(l)
        t, b = ml.card_blocks(l, 0)
        res = w.slack.post_blocks(CH, t, b)
        return res["ts"]
    w.post_card = post_card
    w.approve = lambda ts, name, user=OWNER, it=None: (it or w.it).handle(click(cards.ACTION_LIST_APPROVE, name, user=user, ts=ts))
    w.resume = lambda user=OWNER: w.it.handle(click(cards.ACTION_QUEUE_RESUME, "queue", user=user, ts="9.9"))
    w.texts = lambda: [m["text"] for m in w.slack.of("chat.postMessage")]
    w.run = lambda: w.store.meta(ml.RUN_KEY)
    return w


# --- loader ---------------------------------------------------------------------------------------------------------
def test_the_kate_list_loads_and_validates():
    d = ml.load_list("kate-1129")
    assert d["name"] == "kate-1129" and len(d["merges"]) == 189 and d["source"]
    assert sum(len(m["losers"]) for m in d["merges"]) == 190


def test_unknown_list_is_a_clear_error_naming_the_known_ones():
    with pytest.raises(ml.ListError) as e:
        ml.load_list("kate-9999")
    assert "kate-9999" in str(e.value) and "kate-1129" in str(e.value)
    with pytest.raises(ml.ListError):
        ml.load_list("../state")


@pytest.mark.parametrize("mutate,why", [
    (lambda d: d.update(name="other"), "name"),
    (lambda d: d.update(merges=[]), "non-empty"),
    (lambda d: d["merges"][0].update(survivor="X1"), "vendor ID"),
    (lambda d: d["merges"][0].update(losers=[]), "losers"),
    (lambda d: d["merges"][0].update(losers=["V1", "V2", "V3", "V4"]), "losers"),
    (lambda d: d["merges"][1].update(survivor=d["merges"][0]["survivor"]), "twice"),
    (lambda d: d.update(source=""), "source"),
    (lambda d: d.update(source_url="http://x"), "source_url"),
])
def test_bad_lists_are_refused(L, mutate, why):
    d = lst()
    mutate(d)
    L.dir.joinpath("t-list.json").write_text(json.dumps(d), encoding="utf-8")
    with pytest.raises(ml.ListError) as e:
        ml.load_list("t-list")
    assert why in str(e.value)


def test_command_parse():
    assert ml.parse_command("merge list kate-1129") == "kate-1129"
    assert ml.parse_command("Merge List Kate-1129.") == "kate-1129"
    assert ml.parse_command("merge Rose Hall and Rose Hall Barn") is None


# --- the command and the card ---------------------------------------------------------------------------------------
def bot_for(monkeypatch, flag=True):
    if flag:
        monkeypatch.setenv("MERGE_LISTS", "1")
    monkeypatch.setenv("MERGE_QUEUE_VERIFY", "1")
    b, slack, store = make_bot()
    return b, slack


def test_flag_off_means_the_command_is_unknown(L, monkeypatch):
    monkeypatch.delenv("MERGE_LISTS")
    L.write(lst())
    b, slack = bot_for(monkeypatch, flag=False)
    b.answer = lambda *a, **k: "answered"                      # unknown command: it falls through to ordinary Q&A
    out = b.handle(mention("merge list t-list", user=OWNER))
    assert not str(out).startswith("mergelist:")
    assert not [m for m in slack.of("chat.postMessage") if "Approve list" in str(m)]


def test_flag_off_also_stops_a_click(L, monkeypatch):
    ts = L.post_card(lst())
    monkeypatch.delenv("MERGE_LISTS")
    assert L.approve(ts, "t-list") == "list:off" and L.run() is None and L.ep.calls == []


def test_non_approver_cannot_post_the_card_or_approve_it(L, monkeypatch):
    L.write(lst())
    b, slack = bot_for(monkeypatch)
    assert b.handle(mention("merge list t-list", user=OTHER)) == "mergelist:denied"
    assert [m["text"] for m in slack.of("chat.postMessage")][-1].endswith("Only approvers can start a merge list.")
    assert len(slack.of("chat.postMessage")) == 1
    ts = L.post_card(lst())
    assert L.approve(ts, "t-list", user=OTHER) == "denied:not-approver"
    assert L.run() is None and L.ep.calls == []


def test_command_posts_one_card_with_name_count_source_and_approve_button(L, monkeypatch):
    L.write(dict(lst(), source_url="https://example.com/sheet"))
    b, slack = bot_for(monkeypatch)
    assert b.handle(mention("merge list t-list", user=OWNER)) == "mergelist:posted"
    posts = slack.of("chat.postMessage")
    assert len(posts) == 1
    blocks = posts[0]["blocks"]
    body = str(blocks)
    assert "t-list" in body and "3 merges" in body and "https://example.com/sheet" in body and "Already merged" in body or "could not read" in body
    assert cards.ACTION_LIST_APPROVE in body and cards.validate(blocks) == []


def test_unknown_name_says_so(L, monkeypatch):
    b, slack = bot_for(monkeypatch)
    assert b.handle(mention("merge list nope", user=OWNER)) == "mergelist:unknown"
    assert "don't have a merge list called `nope`" in slack.of("chat.postMessage")[-1]["text"]


def test_not_ready_without_the_after_check(L, monkeypatch):
    L.write(lst())
    monkeypatch.setenv("MERGE_QUEUE_VERIFY", "0")
    b, slack = bot_for(monkeypatch)
    monkeypatch.setenv("MERGE_QUEUE_VERIFY", "0")
    assert b.handle(mention("merge list t-list", user=OWNER)) == "mergelist:not-ready"
    ts = L.post_card(lst())
    assert L.approve(ts, "t-list") == "list:not-ready" and L.run() is None


# --- approval runs the list through the existing queue ---------------------------------------------------------------
def test_approving_the_list_merges_every_pair_one_at_a_time_checked_before_and_after(L):
    l = lst(n=4)
    L.all_rows(l)
    ts = L.post_card(l)
    assert L.approve(ts, "t-list") == "list:approved"
    assert L.ep.payloads == ["V10", "V20", "V30", "V40"]                         # in list order, one after another
    ids = [p["id"] for p in L.store.all() if p["kind"] == "merge"]
    assert all(L.store.get(i)["status"] == "applied" for i in ids) and len(ids) == 4
    assert [c[0] for c in L.chk.calls] == ["before", "after"] * 4                  # the safety path ran for each, in turn
    assert L.store.meta("merge_queue_paused") in (None, "")
    assert L.texts()[1] .startswith("Merge list t-list: 0 of 4 merged, 0 paused")            # the first post is the list card itself
    upd = [m for m in L.slack.of("chat.update") if "of 4 merged" in m["text"]]
    assert upd[-1]["text"].startswith("Merge list t-list: 4 of 4 merged, 0 paused")
    assert L.texts()[-1] == "Merge list t-list finished: 4 merged, 0 skipped, 0 paused."
    assert not any("Merge queue finished" in t for t in L.texts())                  # no per-item "queue finished" noise
    assert "Approved by" in str(L.slack.of("chat.update")[0]["blocks"])


def test_a_second_click_while_running_or_after_finishing_does_not_double_merge(L):
    l = lst(n=2)
    L.all_rows(l)
    ts = L.post_card(l)
    L.approve(ts, "t-list")
    n = len(L.ep.calls)
    L.approve(ts, "t-list")
    # every pair is now merged for real: the live read says so, so the second run can only skip
    for m in l["merges"]:
        L.rows[m["losers"][0]]["merged_into"] = m["survivor"]
    L.approve(ts, "t-list")
    assert len(L.ep.calls) == n


def test_a_failure_mid_list_pauses_and_nothing_after_it_is_sent(L):
    l = lst(n=4)
    L.all_rows(l)
    L.ep.fail = {"V20"}
    ts = L.post_card(l)
    L.approve(ts, "t-list")
    assert L.ep.payloads == ["V10", "V20"]                                         # V30 and V40 never reached Xano
    assert L.store.meta("merge_queue_paused")
    assert L.it.lists.step() == "paused" and L.ep.payloads == ["V10", "V20"]        # the sweeper's next tick stays stopped
    run = L.run()
    assert [i["status"] for i in run["items"]] == ["merged", "paused", "todo", "todo"]
    assert [m for m in L.slack.of("chat.update") if m["text"].startswith("Merge list t-list: 1 of 4 merged, 1 paused")]
    assert any("Merge queue paused" in str(m) for m in L.slack.of("chat.postMessage"))
    assert not any("finished" in t and "t-list" in t for t in L.texts())

    L.ep.fail = set()                                                                # an approver looks, then Resume: the rest go
    assert L.resume() == "queue:resumed"
    assert L.ep.payloads == ["V10", "V20", "V30", "V40"]
    assert L.texts()[-1] == "Merge list t-list finished: 3 merged, 0 skipped, 1 paused."


def test_a_failed_after_check_stops_the_list_too(L):
    l = lst(n=3)
    L.all_rows(l)
    first = {}
    orig = L.chk.after

    def after(bid, n, payload):
        first.setdefault("n", n)
        return {"ok": False, "text": "after the merge: FAIL", "fails": ["LEFT_BEHIND"], "warns": [], "n_warns": 0} \
            if payload["survivor"] == "V10" else orig(bid, n, payload)
    L.chk.after = after
    ts = L.post_card(l)
    L.approve(ts, "t-list")
    assert L.ep.payloads == ["V10"]
    assert [i["status"] for i in L.run()["items"]] == ["paused", "todo", "todo"]
    assert L.store.meta("merge_queue_paused")["card"]


def test_a_gate_refusal_pauses_the_list_and_sends_nothing_more(L):
    l = lst(n=3)
    L.all_rows(l)
    real = L.it._pdf_gate
    L.it._pdf_gate = lambda p, *a, **k: "rules:refused" if p["payload"]["survivor"] == "V20" else real(p, *a, **k)
    ts = L.post_card(l)
    L.approve(ts, "t-list")
    assert L.ep.payloads == ["V10"]
    assert [i["status"] for i in L.run()["items"]] == ["merged", "paused", "todo"]
    assert L.store.meta("merge_queue_paused")


def test_already_merged_missing_hidden_and_chained_pairs_are_skipped_not_sent(L):
    l = lst(n=6)
    L.all_rows(l)
    L.rows["V11"]["merged_into"] = "V10"                    # 1: already merged into the survivor
    del L.rows["V21"]                                        # 2: a listing is gone
    L.rows["V31"]["Validated_Data"] = "0"                    # 3: hidden from couples
    L.rows["V41"]["merged_into"] = "V999"                    # 4: merged somewhere else (chained)
    ts = L.post_card(l)
    L.approve(ts, "t-list")
    assert L.ep.payloads == ["V50", "V60"] and [m[0] for m in L.made] == ["V50", "V60"]    # no card was even made for the skips
    st = [(i["status"], i.get("reason")) for i in L.run()["items"]]
    assert st == [("skipped", "already merged"), ("skipped", "missing"), ("skipped", "hidden"), ("skipped", "chained"),
                  ("merged", None), ("merged", None)]
    last = L.texts()[-1]
    assert last.startswith("Merge list t-list finished: 2 merged, 4 skipped (")
    for w in ("already merged", "missing", "hidden", "chained"):
        assert f"1 {w}" in last
    assert last.endswith("0 paused.")


def test_a_merged_survivor_or_hidden_survivor_skips_the_whole_pair(L):
    l = lst(n=2)
    L.all_rows(l)
    L.rows["V10"]["merged_into"] = "V77"
    L.rows["V20"]["Validated_Data"] = "0"
    ts = L.post_card(l)
    L.approve(ts, "t-list")
    assert L.ep.calls == [] and [i["reason"] for i in L.run()["items"]] == ["chained", "hidden"]


def test_the_check_reads_live_data_at_the_items_turn_not_at_approval(L):
    l = lst(n=2)
    L.all_rows(l)
    ts = L.post_card(l)
    reads = []

    def rows_fn(vids):
        reads.append(list(vids))
        if "V20" in vids:                                    # someone merged the 2nd pair while the 1st was running
            L.rows["V21"]["merged_into"] = "V20"
        return {v: L.rows[v] for v in vids if v in L.rows}
    L.it = L.build(rows_fn=rows_fn)
    L.approve(ts, "t-list")
    assert reads == [["V10", "V11"], ["V20", "V21"]]         # one live read per item, each at its own turn
    assert L.ep.payloads == ["V10"] and L.run()["items"][1]["reason"] == "already merged"


def test_live_read_failing_pauses_after_three_tries_and_never_merges_blind(L):
    l = lst(n=2)
    L.all_rows(l)
    ts = L.post_card(l)

    def boom(vids):
        raise RuntimeError("xano down")
    L.it = L.build(rows_fn=boom)
    L.approve(ts, "t-list")
    for _ in range(4):
        L.it.lists.step()
    assert L.ep.calls == [] and L.run()["items"][0]["status"] == "paused" and L.store.meta("merge_queue_paused")


def test_a_second_list_cannot_start_while_one_is_running(L):
    l = lst(n=2)
    L.all_rows(l)
    L.ep.fail = {"V10"}
    ts = L.post_card(l)
    L.approve(ts, "t-list")                                  # stops on the failure: still active
    l2 = lst("other", 1)
    L.all_rows(l2)
    ts2 = L.post_card(l2)
    L.approve(ts2, "other")
    assert L.run()["name"] == "t-list"
    assert any("already running" in str(m) for m in L.slack.of("chat.postEphemeral"))


# --- restart safety -------------------------------------------------------------------------------------------------
def test_a_restart_mid_list_carries_on_where_it_stopped(L, monkeypatch):
    l = lst(n=3)
    L.all_rows(l)
    monkeypatch.setenv("MERGE_HOLD", "a PDF batch is running")      # the first card is approved but has to wait in the queue
    ts = L.post_card(l)
    L.approve(ts, "t-list")
    assert L.ep.calls == [] and L.store.queue_ids()
    it2 = L.build(store=Store(L.store.path))                           # the process restarts: new objects, same files
    assert it2.lists.step() == "waiting" and L.ep.calls == []
    monkeypatch.delenv("MERGE_HOLD")
    it2.pump()
    assert it2.lists.step() == "finished"
    assert L.ep.payloads == ["V10", "V20", "V30"]                        # each exactly once
    assert it2.store.meta(ml.RUN_KEY)["finished"]


def test_a_restart_that_cut_off_a_merge_pauses_the_list_it_never_resends(L):
    l = lst(n=3)
    L.all_rows(l)
    L.ep.fail = set()
    ts = L.post_card(l)
    L.approve(ts, "t-list")
    # rewind: item 2 was "applying" when the process died, and the list had not noticed
    st = Store(L.store.path)
    run = st.meta(ml.RUN_KEY)
    run["finished"] = False
    for i in run["items"][1:]:
        i["status"] = "todo"
        i.pop("reason", None)
    run["items"][1].update(status="active", approved=True)
    cid = run["items"][1]["card"]
    st._data["proposals"][cid]["status"] = "applying"
    st._data["proposals"][cid]["status_at"] = (datetime.now(timezone.utc) - timedelta(hours=2)).isoformat()
    st.set_meta(ml.RUN_KEY, run)
    st.set_meta("merge_queue_paused", "")
    sent = len(L.ep.calls)
    it2 = L.build(store=st)
    it2.sweep()                                                           # start-up: the cut-off merge becomes "unknown"
    it2.lists.step()
    assert len(L.ep.calls) == sent                                        # nothing was re-sent
    assert [i["status"] for i in st.meta(ml.RUN_KEY)["items"]] == ["merged", "paused", "todo"]
    assert st.meta("merge_queue_paused")


# --- owner 2026-11-29: a price-changing merge never goes through a list --------------------------------------------------
def test_an_alert_item_is_skipped_and_the_next_clean_item_merges(L):
    l = lst(n=3)
    L.all_rows(l)
    L.prices = {"V20": {"alert": True, "confirm_text": "Price alert: the price changes 14%. Merge anyway?"}}
    ts = L.post_card(l)
    L.approve(ts, "t-list")
    assert L.ep.payloads == ["V10", "V30"]                                    # V20 never reached Xano; V30 still merged
    st = [(i["status"], i.get("reason")) for i in L.run()["items"]]
    assert st == [("merged", None), ("skipped", ml.PRICE_CHANGES), ("merged", None)]
    assert not L.store.meta("merge_queue_paused")                             # a skip is not a pause
    assert [c for c in L.store.all() if c["payload"]["survivor"] == "V20"][0]["status"] == "pending"   # card left open for a person
    last = L.texts()[-1]
    assert last.startswith("Merge list t-list finished: 2 merged, 1 skipped (1 needs a person: price changes), 0 paused.")
    assert "Needs a person, not merged (1): V20 (price changes)" in last


@pytest.mark.parametrize("ans", [
    {"status": "failed", "alert": True, "cant": True},
    {"cant": True},
    {"transient": True},
    {"status": "computing"},
])
def test_failed_or_cant_compute_prices_are_skipped_as_could_not_be_checked(L, ans):
    l = lst(n=2)
    L.all_rows(l)
    L.prices = {"V10": ans}
    ts = L.post_card(l)
    L.approve(ts, "t-list")
    assert L.ep.payloads == ["V20"]
    assert [(i["status"], i.get("reason")) for i in L.run()["items"]] == [("skipped", ml.PRICE_UNKNOWN), ("merged", None)]
    assert "V10 (price could not be checked)" in L.texts()[-1]


def test_no_price_answer_at_all_is_not_a_pass(L):
    l = lst(n=2)
    L.all_rows(l)
    L.it._price = lambda *a, **k: "price:superseded"
    ts = L.post_card(l)
    L.approve(ts, "t-list")
    assert L.ep.calls == [] and [i["reason"] for i in L.run()["items"]] == [ml.PRICE_UNKNOWN] * 2


def test_the_list_card_states_the_price_rule_up_front():
    t, b = ml.card_blocks(lst(), 0)
    assert "price check is an alert" in str(b) and "never merged by this list" in str(b)


# --- QA 11-29 #2: a card in another thread's pre-check is not a failure -------------------------------------------------
@pytest.mark.parametrize("how", ["checking", "inflight", "verifying"])
def test_settle_waits_while_the_card_is_in_another_threads_precheck(L, how):
    l = lst(n=1)
    L.all_rows(l)
    ts = L.post_card(l)
    run, _ = L.it.lists.start(l, OWNER, CH, ts)
    item = run["items"][0]
    L.it.lists._start_item = lambda *a, **k: "next"
    item.update(status="active", approved=True)
    cid = L.store.create("merge", "tx", "w", "why", "n", {"survivor": "V10", "losers": ["V11"], "counts": {}}, key="kx",
                         plain={"headline": "h", "why": "w", "happens": "z."})["id"]
    item["card"] = cid
    if how == "checking":
        L.store._data["proposals"][cid]["checking"] = {"at": "now", "entry": {}}
    elif how == "inflight":
        L.it._inflight.add(cid)
    else:
        L.it._verifying_local.add(cid)
    assert L.it.lists._settle(run, item) == "wait"
    assert item["status"] == "active" and not L.store.meta("merge_queue_paused")


# --- 2026-11-29: a restart leaves the active item's card stale; the list must continue or pause visibly, never wait silently ----
@pytest.fixture
def S(L, monkeypatch):
    """One-pair list, approved while the queue is held (card queued, item active+approved), then 'restarted' with the card left in
    `status` and a stale 'checking' marker. Returns (new Interactions, store, card id, set_state)."""
    l = lst(n=1)
    L.all_rows(l)
    monkeypatch.setenv("MERGE_HOLD", "a PDF batch is running")
    ts = L.post_card(l)
    L.approve(ts, "t-list")
    assert L.ep.calls == []
    monkeypatch.delenv("MERGE_HOLD")
    cid = L.run()["items"][0]["card"]

    def restart(status, unknown_from="applying", age_min=60):
        st = Store(L.store.path)
        c = st._data["proposals"][cid]
        old = (datetime.now(timezone.utc) - timedelta(minutes=age_min)).isoformat()
        c.update(status=status, status_at=old, decided_at=old, checking={"at": old, "entry": {}})
        c.pop("queued", None)
        st._data["queue"] = []
        if status == "unknown":
            c["unknown_from"] = unknown_from
        st._save()
        it2 = L.build(store=st)
        return it2, st
    L.restart, L.cid = restart, cid
    return L


def test_restart_mid_check_stale_marker_continues(S):
    it2, st = S.restart("applied")                          # the merge landed and its after-check was cut off
    assert it2.lists.step() == "finished"
    assert st.meta(ml.RUN_KEY)["items"][0]["status"] == "merged"
    assert not st.get(S.cid).get("checking") and S.ep.calls == []


def test_restart_mid_apply_that_landed_counts_merged_and_is_not_resent(S):
    S.rows["V11"]["merged_into"] = "V10"                    # the live listing shows it merged
    it2, st = S.restart("applying")
    assert it2.lists.step() == "finished"
    assert st.meta(ml.RUN_KEY)["items"][0]["status"] == ml.UNCHECKED       # the after-check never ran: not a clean "merged"
    assert S.ep.calls == [] and not st.get(S.cid).get("checking")
    assert st.get(S.cid)["status"] == "applied"
    assert str(st.get(S.cid).get("check_note")).startswith("Not checked:")
    assert "after-check not completed" in ml.result_text(st.meta(ml.RUN_KEY))
    assert "1 merged, after-check not completed" in ml.progress_text(st.meta(ml.RUN_KEY)).replace("0 of 1 merged, ", "1 ")


def test_restart_mid_apply_that_did_not_land_reruns_through_the_checks(S):
    it2, st = S.restart("applying")
    it2.status_fns = {"merge": lambda p: {"state": "none", "text": "No merge recorded."}}
    assert it2.lists.step() == "finished"                  # re-approved once: price check, queue, before/after checks, then merged
    item = st.meta(ml.RUN_KEY)["items"][0]
    assert item["status"] == "merged"
    assert [c[1] for c in S.ep.calls] == ["apply"]         # sent exactly once, and only now
    assert st.get(S.cid)["status"] == "applied"


def test_restart_mid_apply_recheck_says_applied_counts_merged(S):
    it2, st = S.restart("applying")
    it2.status_fns = {"merge": lambda p: {"state": "applied", "text": "Recorded."}}
    assert it2.lists.step() == "finished"
    assert st.meta(ml.RUN_KEY)["items"][0]["status"] == "merged" and S.ep.calls == []


def test_restart_mid_apply_partial_is_a_visible_pause_with_a_link_and_nothing_resent(S):
    it2, st = S.restart("applying")
    it2.status_fns = {"merge": lambda p: {"state": "partial", "text": "Half done."}}
    assert it2.lists.step() != "waiting"
    item = st.meta(ml.RUN_KEY)["items"][0]
    assert item["status"] == "paused" and st.meta("merge_queue_paused") and S.ep.calls == []
    assert any("Paused in merge list" in t for t in S.texts())


def test_unreadable_listings_after_a_restart_wait_a_few_tries_then_pause_visibly(S):
    def boom(vids):
        raise RuntimeError("xano down")
    it2, st = S.restart("unknown")
    it2.lists._lookup = boom
    assert [it2.lists.step(), it2.lists.step()] == ["waiting", "waiting"]
    it2.lists.step()
    assert st.meta(ml.RUN_KEY)["items"][0]["status"] == "paused" and S.ep.calls == []
    assert any("Paused in merge list" in t for t in S.texts())


def test_a_card_queued_behind_an_unknown_one_is_a_visible_pause_not_a_silent_wait(S):
    other = S.store.create("merge", "tz", "w", "why", "n", {"survivor": "V90", "losers": ["V91"], "counts": {}}, key="kz",
                           plain={"headline": "h", "why": "w", "happens": "z."})["id"]
    S.store._data["proposals"][other]["status"] = "unknown"
    S.store._save()
    it2 = S.build(store=Store(S.store.path))
    assert it2.lists.step() != "waiting"
    assert it2.store.meta(ml.RUN_KEY)["items"][0]["status"] == "paused"
    assert any("queued behind another one" in str(m) or "Paused in merge list" in t for m in S.slack.of("chat.postMessage") for t in [m["text"]])


def test_the_same_item_waiting_over_ten_minutes_posts_one_still_waiting_line(S, monkeypatch):
    monkeypatch.setenv("MERGE_HOLD", "a PDF batch is running")
    it = S.it
    assert it.lists.step() == "waiting"                                   # first wait stamps the start time
    run = it.store.meta(ml.RUN_KEY)
    run["items"][0]["wait_since"] = (it.clock() - timedelta(minutes=11)).isoformat(timespec="seconds")
    it.store.set_meta(ml.RUN_KEY, run)
    n0 = len([t for t in S.texts() if "Still waiting on" in t])
    assert it.lists.step() == "waiting" and it.lists.step() == "waiting"
    notes = [t for t in S.texts() if "Still waiting on" in t]
    assert len(notes) == n0 + 1 and "Still waiting on" in notes[-1]


# --- 2026-11-29 QA follow-ups: an unchecked merge is not a clean "merged"; the status check answers before the listings ----------
def test_a_cut_off_after_check_is_counted_as_merged_unchecked_in_both_lines_whatever_the_boot_order(S):
    it2, st = S.restart("applied")
    st.set_meta("merge_queue_verifying", {"card": S.cid, "at": "2026-11-29T00:00:00+00:00"})   # the after-check was cut off
    assert it2.lists.step() == "finished"                   # list steps BEFORE any start-up sweep ran
    run = st.meta(ml.RUN_KEY)
    assert run["items"][0]["status"] == ml.UNCHECKED
    assert st.meta("merge_queue_paused") and str(st.get(S.cid)["check_note"]).startswith("Not checked:")
    assert "0 of 1 merged, 1 merged, after-check not completed" in ml.progress_text(run)
    assert "0 merged, 1 merged, after-check not completed" in ml.result_text(run)


def test_a_partial_status_is_never_overridden_by_the_listings(S):
    S.rows["V11"]["merged_into"] = "V10"                    # the listings show merged ...
    it2, st = S.restart("applying")
    it2.status_fns = {"merge": lambda p: {"state": "partial", "text": "Half done."}}   # ... but ep578 says partial
    assert it2.lists.step() != "waiting"
    assert st.meta(ml.RUN_KEY)["items"][0]["status"] == "paused" and st.get(S.cid)["status"] == "partial"
    assert st.meta("merge_queue_paused") and S.ep.calls == []


def test_status_none_with_listings_merged_pauses_and_never_resends(S):
    S.rows["V11"]["merged_into"] = "V10"
    it2, st = S.restart("applying")
    it2.status_fns = {"merge": lambda p: {"state": "none", "text": "No merge recorded."}}
    assert it2.lists.step() != "waiting"
    assert st.meta(ml.RUN_KEY)["items"][0]["status"] == "paused" and S.ep.calls == []


def test_status_unknown_and_listings_not_merged_is_a_visible_pause(S):
    it2, st = S.restart("applying")
    it2.status_fns = {"merge": lambda p: {"state": "unknown", "text": "cannot tell"}}
    assert it2.lists.step() != "waiting"
    assert st.meta(ml.RUN_KEY)["items"][0]["status"] == "paused" and S.ep.calls == []


def test_status_applied_after_a_cut_off_after_check_is_unchecked_not_merged(S):
    it2, st = S.restart("applying")
    st.set_meta("merge_queue_verifying", {"card": S.cid, "at": "2026-11-29T00:00:00+00:00"})
    it2.status_fns = {"merge": lambda p: {"state": "applied", "text": "Recorded."}}
    assert it2.lists.step() == "finished"
    assert st.meta(ml.RUN_KEY)["items"][0]["status"] == ml.UNCHECKED and S.ep.calls == []
