"""Owner/QA 2026-11-29: (A) card links are real Slack links (workspace domain, thread_ts for replies, never cut), (B) merge stats for
the Q&A come from t72 + the list run, (C) the list's progress line is updated after every item."""
import json
import re
from datetime import datetime, timezone

import interactions
import merge_stats as ms
import plain_msgs as pm
from fakes import mention
from test_merge_lists import L, lst, OWNER  # noqa: F401
from test_pdf_dupes import live  # noqa: F401
from test_v2 import RecSlack
from proposals import Store

PARENT = "1795925088.433259"
REAL = ("https://tulletogether.slack.com/archives/C07JML6NMLM/p1795963822462959"
        "?thread_ts=1795925088.433259&cid=C07JML6NMLM")


# --- A1: thread_ts stored and used --------------------------------------------------------------------------------
def test_post_proposal_stores_thread_ts_and_builds_the_real_reply_link(tmp_path):
    slack, store = RecSlack(), Store(tmp_path / "p.json")
    p = store.create("merge", "t", "w", "why", "n", {"survivor": "V1", "losers": ["V2"], "counts": {}}, key="k",
                     plain={"headline": "h", "why": "w", "happens": "z."})
    interactions.post_proposal(slack, store, "C07JML6NMLM", p, thread_ts=PARENT)
    card = store.get(p["id"])
    assert card["thread_ts"] == PARENT and card["ts"] != PARENT
    link = pm.card_link(card, "Calamigos Ranch")
    assert link.startswith("<https://tulletogether.slack.com/archives/C07JML6NMLM/p") and f"?thread_ts={PARENT}&cid=C07JML6NMLM|" in link


def test_top_level_card_has_no_query(tmp_path):
    slack, store = RecSlack(), Store(tmp_path / "p.json")
    p = store.create("merge", "t", "w", "why", "n", {"survivor": "V1", "losers": ["V2"], "counts": {}}, key="k",
                     plain={"headline": "h", "why": "w", "happens": "z."})
    interactions.post_proposal(slack, store, "C07JML6NMLM", p)
    card = store.get(p["id"])
    assert "thread_ts" not in card and "?" not in pm.card_link(card, "X")


def test_domain_comes_from_config_default_tulletogether(monkeypatch):
    c = {"channel": "C07JML6NMLM", "ts": "1795963822.462959", "thread_ts": PARENT}
    assert pm.card_link(c, "X") == f"<{REAL}|Open the X card>"
    monkeypatch.setenv("SLACK_WORKSPACE_DOMAIN", "otherteam")
    assert pm.card_link(c, "X").startswith("<https://otherteam.slack.com/archives/")


def test_old_cards_get_thread_ts_at_read_time_from_the_list_run(tmp_path):
    st = Store(tmp_path / "p.json")
    p = st.create("merge", "t", "w", "why", "n", {"survivor": "V1", "losers": ["V2"], "counts": {}}, key="k",
                  plain={"headline": "h", "why": "w", "happens": "z."})
    st.set_message(p["id"], "C07JML6NMLM", "1795963822.462959")                      # posted before thread_ts was stored
    st.set_meta("merge_list_run", {"name": "n", "channel": "C07JML6NMLM", "thread": PARENT, "items": [{"i": 1, "card": p["id"]}]})
    assert pm.card_link(st.with_thread(st.get(p["id"])), "X").endswith(f"?thread_ts={PARENT}&cid=C07JML6NMLM|Open the X card>")
    other = dict(st.get(p["id"]), id="zzz")                                          # a card the run does not know: no guess
    assert "thread_ts" not in st.with_thread(other)


# --- A2: the link is never cut -------------------------------------------------------------------------------------
def test_link_kept_whole_at_the_limit_even_with_a_70_char_name():
    name = "N" * 70
    link = pm.card_link({"channel": "C07JML6NMLM", "ts": "1795963822.462959", "thread_ts": PARENT}, name)
    fails = [f"{c} x1" for c in ("SNAPSHOT", "COUNTER", "LOCATION", "ARRAY_DUP")]
    text = pm.paused_after(name, {"fails": fails}, [], link)
    assert len(text) > 500                                                                  # the 669-char case from the QA
    cut = pm.cut(text, 500)
    assert len(cut) <= 500 and cut.endswith(link) and re.search(r"<https://[^<>]*\|Open the N+ card>$", cut)


def test_cut_leaves_short_text_and_linkless_text_alone():
    assert pm.cut("short", 600) == "short"
    assert pm.cut("x" * 700, 600) == "x" * 600


def test_pause_message_stored_and_posted_keeps_the_link(L):
    name = "N" * 70
    p = {"id": "c9", "channel": "C07JML6NMLM", "ts": "1795963822.462959", "thread_ts": PARENT}
    link = pm.card_link(p, name)
    L.it._pause(pm.paused_after(name, {"fails": [f"{c} x1" for c in ("SNAPSHOT", "COUNTER", "LOCATION", "ARRAY_DUP")]}, [], link), p,
                "C07JML6NMLM", PARENT)
    stored = L.store.meta("merge_queue_paused")["reason"]
    assert len(stored) <= 600 and stored.endswith(link)
    posted = [m["text"] for m in L.slack.of("chat.postMessage") + L.slack.of("chat.postBlocks") if "Merge queue paused" in str(m)]
    assert posted and all(link in t for t in posted)


# --- B: merge stats --------------------------------------------------------------------------------------------------
NOW = datetime(2026, 11, 29, 18, 0, tzinfo=timezone.utc)


def ms_ms(h, day=29):
    return int(datetime(2026, 11, day, h, 0, tzinfo=timezone.utc).timestamp() * 1000)


def arow(i, merge, survivor, retired, ts, restored=False):
    return {"id": i, "action": "vendor_merge_change", "source": "tulle_bot_merge", "column_name": "merged_into", "target_id": str(retired),
            "old_value": "null", "new_value": json.dumps(survivor), "created_at": ts,
            "note": json.dumps({"merge": merge, "table_id": 11, "restored": restored})}


ROWS = [arow(1, "m1", "V10", 501, ms_ms(9)),                           # today
        arow(2, "m2", "V20", 502, ms_ms(10)), arow(3, "m2", "V20", 503, ms_ms(10)),   # one merge, two retired listings
        arow(4, "m3", "V30", 504, ms_ms(11), restored=True),           # undone
        arow(5, "m4", "V40", 505, ms_ms(12, 25)),                      # 4 days ago
        arow(6, "m5", "V50", 506, ms_ms(12, 1))]                       # last month


def test_compute_counts_incl_restored_rows():
    s = ms.compute(ROWS, NOW)
    assert (s["total"], s["live"], s["undone"]) == (5, 4, 1)
    assert s["listings_retired_live"] == 5 and s["today"] == 2 and s["week"] == 3
    assert [m["merge"] for m in s["latest"]] == ["m3", "m2", "m1", "m4", "m5"]                  # newest first


def test_a_redone_merge_with_one_old_restored_row_is_live():
    rows = [arow(1, "m1", "V10", 501, ms_ms(9), restored=True), arow(2, "m1", "V10", 501, ms_ms(10))]
    s = ms.compute(rows, NOW)
    assert (s["total"], s["live"], s["undone"]) == (1, 1, 0)


def _stats(L, rows=ROWS, names=None):
    calls = []
    m = ms.MergeStats(None, L.store, clock=lambda: NOW, fetch=lambda: (calls.append(1), rows)[1],
                      names=names or (lambda vids, rids: {"V30": "Kept Three", "row504": "Gone Four", "V20": "Kept Two", "row502": "Gone Two"}))
    return m, calls


def test_answer_counts_names_and_time_and_is_cached(L):
    m, calls = _stats(L)
    t = m.answer("how many merges have we made so far?")
    assert "Merges so far: 4" in t and "1 more were undone" in t and "5 ever made" in t and "Today (UTC): 2; last 7 days: 3" in t
    assert "kept Kept Three, retired Gone Four (undone)" in t and "Numbers read 2026-11-29 18:00 UTC" in t
    m.answer("how many merges?")
    assert len(calls) == 1                                                                   # second question served from the cache


def test_read_failure_never_invents_a_number(L):
    def boom():
        raise RuntimeError("down")
    t = ms.MergeStats(None, L.store, clock=lambda: NOW, fetch=boom).answer("how many merges so far")
    assert "could not read" in t and "Merges so far" not in t


def test_the_qa_routes_the_three_merge_questions_to_stats(L, monkeypatch):
    from test_merge_lists import bot_for
    b, slack = bot_for(monkeypatch)
    m, _ = _stats(L)
    b._mstats = m
    b.answer = lambda *a, **k: "WENT TO THE MODEL"
    for q in ("how many merges have we made so far?", "what did the list skip and why?", "where is the merge list up to?"):
        assert b.handle(mention(q, user=OWNER)) == "mergestats:answered", q
    for q in ("merge V1 and V2", "what is the weather", "how many couples signed up"):
        assert b.handle(mention(q, user=OWNER)) != "mergestats:answered", q
    assert "WENT TO THE MODEL" not in str(slack.calls)


def test_list_state_skips_needs_person_paused_remaining(L):
    L.store.set_meta("merge_list_run", {"name": "kate-1129", "channel": "C", "thread": "1.1", "started": "2026-11-29T17:00:00+00:00", "items": [
        {"i": 1, "survivor": "V1", "status": "merged"},
        {"i": 2, "survivor": "V2", "status": "skipped", "reason": "already merged"},
        {"i": 3, "survivor": "V3", "status": "skipped", "reason": "needs a person: price changes"},
        {"i": 4, "survivor": "V4", "status": "paused", "reason": "did not pass", "why": "after-check failed"},
        {"i": 5, "survivor": "V5", "status": "todo"}, {"i": 6, "survivor": "V6", "status": "todo"}]})
    m, _ = _stats(L)
    t = m.answer("what did the merge list skip and why")
    assert "kate-1129" in t and "1 of 6 merged, 2 remaining, 1 paused, 2 skipped" in t and "1 already merged" in t
    assert "Needs a person (1): V3" in t and "Paused at item 4 (V4): after-check failed" in t and "Numbers read" in t


def test_audit_read_is_read_only_and_refuses_an_ignored_filter():
    import merge_audit_ro as ro
    src = open(ro.__file__, encoding="utf-8").read()
    assert len(re.findall(r"\.(post|put|patch|delete)\(", src)) == 1                        # one network call

    class X:
        token, root = "t", "https://x/api:meta/workspace/1"

        class http:
            @staticmethod
            def post(url, json=None, **k):
                class R:
                    status_code = 200
                    @staticmethod
                    def json():
                        return {"items": [{"source": "other", "column_name": "price_change"}], "nextPage": None}   # Xano ignored the column filter
                return R
    try:
        ro.merge_audit_rows(X)
        raise AssertionError("an ignored filter must raise")
    except RuntimeError as e:
        assert "filter was not applied" in str(e)


# --- C: progress line updated after every item ----------------------------------------------------------------------
def test_progress_line_is_updated_after_every_merged_skipped_and_paused_item(L):
    l = lst(n=4)
    L.all_rows(l)
    del L.rows["V21"]                                        # item 2 is skipped (missing)
    L.rows["V31"]["Validated_Data"] = "0"                    # item 3 is skipped (hidden)
    ts = L.post_card(l)
    L.approve(ts, "t-list")
    pts = L.run()["progress_ts"]
    upd = [m["text"] for m in L.slack.of("chat.update") if m["ts"] == pts]
    assert len(upd) >= 3 and all("last updated" in u for u in upd)                           # same message, edited, never re-posted
    assert any("1 of 4 merged" in u for u in upd) and any("skipped" in u for u in upd)
    assert upd[-1].startswith("Merge list t-list: 2 of 4 merged, 0 paused, 2 skipped (last updated ")
    assert len([t for t in L.texts() if t.startswith("Merge list t-list:")]) == 2            # the card line + ONE progress message


def test_progress_line_follows_a_pause(L):
    l = lst(n=3)
    L.all_rows(l)
    real = L.it._pdf_gate
    L.it._pdf_gate = lambda p, *a, **k: "rules:refused" if p["payload"]["survivor"] == "V20" else real(p, *a, **k)
    ts = L.post_card(l)
    L.approve(ts, "t-list")
    pts = L.run()["progress_ts"]
    upd = [m["text"] for m in L.slack.of("chat.update") if m["ts"] == pts]
    assert any("1 paused" in u for u in upd) and "last updated" in upd[-1]


def test_audit_filter_is_single_key_and_source_filtered_in_code():
    """QA 11-29: Xano ignores a two-key search, so only column_name goes to Xano and source is filtered here."""
    import merge_audit_ro as m
    assert list(m.AUDIT_FILTER) == ["column_name|in"]

    class X:
        pass
    rows = [{"column_name": "merged_into", "source": "tulle_bot_merge", "id": 1},
            {"column_name": "merged_into", "source": "manual_fix", "id": 2}]
    orig = m._post
    m._post = lambda xano, t, f, page: {"items": rows, "nextPage": None}
    try:
        got = m.merge_audit_rows(X())
    finally:
        m._post = orig
    assert [r["id"] for r in got] == [1]
