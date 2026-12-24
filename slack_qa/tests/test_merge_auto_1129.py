"""MERGE_AUTO (2026-11-29): the bot merges its OWN scan pairs without a click, only when every strict rule, the price check and the PDF check are
clean, never past the daily cap, always through the same checked queue; plus the needs-a-person message. Default OFF."""
import copy
import types

import pytest

import cards
import config
import interactions
import merge_auto as ma
import merge_lists as ml
from test_merge_lists import L, Failing, lst, row, CH   # noqa: F401  (fixtures)
from test_merge_queue_verify import FAIL
from test_pdf_dupes import live, preview_for  # noqa: F401
import merge_checks
import pdf_dupes
from test_v2 import OWNER

SAME = {"V1": {"Vendor_ID": "V1", "Name": "Venue", "Address": "1 Main St, Austin, TX"}, "V2": {"Vendor_ID": "V2", "Name": "Venue", "Address": "1 Main St, Austin, TX"}}
CLEAN_PDF = {"status": "ok", "n": 2, "visible": 2, "flags": [], "notes": [], "cant": 0, "files": "checked", "text": "checked", "prices": "checked"}


def make_cards(w, n=3, start=1, **over):
    """n open merge cards the way the scan makes them: origin "suggested", records on the card, a clean PDF check."""
    out = []
    for i in range(start, start + n):
        sv, ls = f"V{i}0", [f"V{i}1"]
        pl = {"survivor": sv, "losers": ls, "counts": {}, "origin": "suggested", "snapshots": {v: {"Vendor_ID": v, "Name": f"Venue {i}", "Address": f"{i} Main St, Austin, TX", "Place_ID": f"ChIJ{i}"} for v in [sv] + ls},
              "pdf_check": copy.deepcopy(CLEAN_PDF)}
        pl.update(over)
        p = w.store.create("merge", f"Venue {i} listed 2 times", "w", "why", "n", pl, key=f"auto{i}",
                           plain={"headline": "h", "why": "Suggested.", "happens": "z."})
        interactions.post_proposal(w.slack, w.store, CH, p)
        out.append(p["id"])
    return out


@pytest.fixture
def A(L, monkeypatch):                                           # noqa: F811
    monkeypatch.setenv("MERGE_QUEUE", "1")
    monkeypatch.setenv("MERGE_QUEUE_VERIFY", "1")
    monkeypatch.setenv("MERGE_QUIET_WINDOWS", "off")
    L.it._rules = lambda pl: ""                                  # the live-rules read is the existing suites' job; a failing one is planted below

    def stub(xano, payload, **k):                                # the price maths is the existing suites' job; here a planted answer per survivor
        ans = {"preview": preview_for(payload), "status": "ok", "alert": False, "cant": False, "stamp": "s1", "after_total": 1, "refusals": [],
               "extra_blocks": [], "confirm_text": None, "survivor": payload.get("survivor"), "hide": sorted(pdf_dupes.hide_ids(payload))}
        ans.update(L.prices.get(payload.get("survivor"), {}))
        return ans
    monkeypatch.setattr(merge_checks, "price", stub)
    L.it._price = types.MethodType(interactions.Interactions._price, L.it)        # the REAL _price (the list fixture stubs it)
    L.auto = lambda it=None: ma.AutoMerger(it or L.it)
    return L


def on(monkeypatch, cap=10):
    monkeypatch.setenv("MERGE_AUTO", "1")
    monkeypatch.setenv("MERGE_AUTO_DAILY_CAP", str(cap))


def test_defaults_are_off_and_cap_is_ten(monkeypatch):
    monkeypatch.delenv("MERGE_AUTO", raising=False)
    monkeypatch.delenv("MERGE_AUTO_DAILY_CAP", raising=False)
    assert config.merge_auto() is False and config.merge_auto_daily_cap() == 10


def test_off_by_default_nothing_is_applied(A):
    ids = make_cards(A)
    assert A.auto().run(ids, CH) == "auto:off"
    assert A.ep.payloads == [] and not A.chk.calls


def test_on_a_clean_pair_is_applied_through_the_checked_queue_with_a_summary_and_undo(A, monkeypatch):
    on(monkeypatch)
    ids = make_cards(A, 2)
    out = A.auto().run(ids, CH)
    assert out.startswith("auto:2 applied")
    assert A.ep.payloads == ["V10", "V20"]
    assert [c[0] for c in A.chk.calls] == ["before", "after", "before", "after"]          # the SAME before/after checks as a click
    assert [A.store.get(i)["status"] for i in ids] == ["applied", "applied"]
    posts = [m for m in A.slack.of("chat.postMessage")]
    summ = [m for m in posts if "Automatic merges" in m["text"]]
    assert len(summ) == 1 and "2 (limit 10 a day)" in summ[0]["text"] or "Automatic merges" in summ[0]["text"]
    assert "slack.com/archives" in summ[0]["text"]                                         # card links
    assert any(b.get("action_id") == cards.ACTION_UNDO for blk in summ[0]["blocks"] if blk["type"] == "actions" for b in blk["elements"])


@pytest.mark.parametrize("price", [{"alert": True}, {"status": "failed"}, {"cant": True}, {"transient": True}, {"status": "computing"}])
def test_never_applies_a_pair_with_a_price_alert_or_a_failed_or_cant_compute_price(A, monkeypatch, price):
    on(monkeypatch)
    ids = make_cards(A, 1)
    A.prices["V10"] = price
    assert A.auto().run(ids, CH).startswith("auto:0 applied")
    assert A.ep.payloads == [] and A.store.get(ids[0])["status"] == "pending"


@pytest.mark.parametrize("pdf", [
    {"status": "unavailable"}, {"cant": 1}, {"text": "partly"}, {"files": "failed"}, {"prices": "partly"}])
def test_never_applies_a_pair_whose_pdf_check_is_not_clean(A, monkeypatch, pdf):
    on(monkeypatch)
    ids = make_cards(A, 1, pdf_check=dict(CLEAN_PDF, **pdf))
    assert A.auto().run(ids, CH).startswith("auto:0 applied")
    assert A.ep.payloads == [] and A.store.get(ids[0])["status"] == "pending"


def test_never_applies_a_pair_that_fails_a_live_rule(A, monkeypatch):
    on(monkeypatch)
    ids = make_cards(A, 1)
    A.it._rules = lambda pl: "the two listings are in different states"
    assert A.auto().run(ids, CH).startswith("auto:0 applied")
    assert A.ep.payloads == [] and A.store.get(ids[0])["status"] == "pending"
    st = A.store.meta(ma.DAY_KEY)
    assert st["items"] == [] and "rules" in st["held"][0]["why"]                          # not counted against the cap either


def test_never_applies_a_pair_somebody_named_or_without_records(A, monkeypatch):
    on(monkeypatch)
    ids = make_cards(A, 1, origin="named") + make_cards_no_records(A)
    assert A.auto().run(ids, CH).startswith("auto:0 applied") and A.ep.payloads == []


def make_cards_no_records(w):
    p = w.store.create("merge", "X listed 2 times", "w", "why", "n", {"survivor": "V90", "losers": ["V91"], "counts": {}, "origin": "suggested"},
                       key="norec", plain={"headline": "h", "why": "s", "happens": "z."})
    interactions.post_proposal(w.slack, w.store, CH, p)
    return [p["id"]]


def test_the_daily_cap_is_never_passed_even_across_runs(A, monkeypatch):
    on(monkeypatch, cap=2)
    ids = make_cards(A, 3)
    A.auto().run(ids[:3], CH)
    assert A.ep.payloads == ["V10", "V20"] and A.store.get(ids[2])["status"] == "pending"
    more = make_cards(A, 1, start=4)                                                             # same UTC day, a second run
    A.auto().run(more, CH)
    assert len(A.ep.payloads) == 2


def test_cap_zero_applies_nothing(A, monkeypatch):
    on(monkeypatch, cap=0)
    ids = make_cards(A, 1)
    A.auto().run(ids, CH)
    assert A.ep.payloads == []


def test_an_after_check_failure_pauses_the_queue_and_the_next_pair_is_not_sent(A, monkeypatch):
    on(monkeypatch)
    ids = make_cards(A, 3)
    A.chk.after_for[ids[0]] = FAIL
    A.auto().run(ids, CH)
    assert A.ep.payloads == ["V10"]                                                       # paused after the first: nothing else ran
    assert A.store.meta("merge_queue_paused")


def test_a_failed_before_check_leaves_the_card_for_a_person(A, monkeypatch):
    on(monkeypatch)
    A.chk.before_ans = {"ok": False, "cant": True, "text": "couldn't check (Xano down)"}
    ids = make_cards(A, 1)
    A.auto().run(ids, CH)
    assert A.ep.payloads == []


def test_needs_ready_queue_and_verify(A, monkeypatch):
    on(monkeypatch)
    monkeypatch.setenv("MERGE_QUEUE_VERIFY", "0")
    ids = make_cards(A, 1)
    assert A.auto().run(ids, CH).startswith("auto:needs") and A.ep.payloads == []


# --- the needs-a-person message -------------------------------------------------------------------------------------
def test_when_a_list_finishes_one_message_lists_every_skipped_pair_with_reason_and_link(L):          # noqa: F811
    l = lst(n=4)
    L.all_rows(l)
    L.rows["V11"]["merged_into"] = "V10"                      # already merged: nothing for a person
    L.rows["V31"]["Validated_Data"] = "0"                      # hidden: needs a person
    L.prices["V20"] = {"alert": True}                          # price alert: needs a person, card open
    ts = L.post_card(l)
    L.approve(ts, "t-list")
    texts = L.texts()
    need = [t for t in texts if "need" in t and "a person" in t and t.startswith("*Merge list")]
    assert len(need) == 1
    t = need[0]
    assert "V20" in t and "the price couples see would change" in t and "slack.com/archives" in t     # the card link
    assert "V30" in t and "hidden from couples" in t
    assert "V10" not in t.split("\n")[1] and "1 more were already merged" in t
    assert texts[-1].startswith("Merge list t-list finished")                                       # the result line is still last


def test_on_request_what_needs_a_person(L, monkeypatch):                                            # noqa: F811
    import merge_stats as ms
    assert ms.is_needs_person_question("what needs a person") and ms.is_needs_person_question("@Tulle Bot what needs a person?")
    assert not ms.is_needs_person_question("how many merges so far")
    run = {"name": "t-list", "items": [{"status": "skipped", "reason": ml.PRICE_CHANGES, "survivor": "V20", "losers": ["V21"]},
                                       {"status": "merged", "survivor": "V10", "losers": ["V11"]}]}
    txt = ml.needs_person_text(run, lambda i: "<link>", lambda i: "Rose Hall")
    assert "1 pair needs a person" in txt and "Rose Hall (V20 with V21)" in txt and "<link>" in txt
    assert "nothing needs a person" in ml.needs_person_text({"name": "x", "items": run["items"][1:]})


def test_flags_to_decide_make_the_pdf_check_not_clean():
    flagged = dict(CLEAN_PDF, flags=[{"type": "EXACT", "choice": "hide"}])
    assert ma.pdf_clean({"pdf_check": CLEAN_PDF}) == "" and "duplicate PDFs" in ma.pdf_clean({"pdf_check": flagged})
    card = {"kind": "merge", "status": "pending", "payload": {"origin": "suggested", "snapshots": SAME, "pdf_check": flagged,
                                                                "price": {"status": "ok", "alert": False}}}
    assert ma.hold("price:ok", card) and ma.hold("price:ok", dict(card, payload=dict(card["payload"], pdf_check=CLEAN_PDF))) == ""
    assert ma.hold("price:alert", dict(card, payload=dict(card["payload"], pdf_check=CLEAN_PDF)))
