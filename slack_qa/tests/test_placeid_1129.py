"""Alta Lodge (2026-11-29): V17994's Place_ID had a leading space. dedupe stripped it ("same place") but merge_checker.precheck compared
raw strings and refused on every Resume. Identity strings are cleaned the same way everywhere; a before-check failure inside a
merge list skips the item (card stays open) instead of pausing; an after-check failure still pauses."""
import pytest

import dedupe
import ident
import merge_checker as mc
import merge_lists as ml
from test_merge_lists import FakeChecker, L, lst, row  # noqa: F401
from test_pdf_dupes import live  # noqa: F401

PID = "ChIJ-arC-fVwUocRaTxEq3UaK54"


def rec11(v, pid, **kw):
    r = {"id": int(v[1:]), "Vendor_ID": v, "Name": "Alta Lodge", "Category": "Venue", "Validated_Data": "1", "merged_into": "",
         "Place_ID": pid, "Address": "10230 E Hwy 210, Alta, UT", "lat": 40.58, "lng": -111.63, "Coordinates": None}
    r.update(kw)
    return r


def batch(pa, pb):
    return {"S": "V111", "L": ["V17994"], "rid": {"V111": 111, "V17994": 17994},
            "tables": {"11": {"111": rec11("V111", pa), "17994": rec11("V17994", pb)}, "10": {}}}


@pytest.fixture(autouse=True)
def no_derived(monkeypatch):
    monkeypatch.setattr(mc, "derived", lambda R, B, v: None)         # derived-count staleness is not what is tested here


@pytest.mark.parametrize("junk", [" ", "\u00a0", "\u200b", "\ufeff", "\t", " \u200b "])
def test_alta_lodge_leading_space_passes_precheck(junk):
    R = mc.precheck(batch(PID, junk + PID))
    assert not [f for f in R.f if "Place_ID" in str(f)], R.f


def test_a_genuinely_different_place_id_still_fails():
    R = mc.precheck(batch(PID, "ChIJ-SOMETHING-ELSE-0000000000"))
    assert [f for f in R.f if "Place_ID" in str(f) and "SNAPSHOT" in str(f)], R.f


def test_clean_helper_and_dedupe_agree():
    for junk in (" ", "\u00a0", "\u200b", "\ufeff", "\n"):
        assert ident.clean(junk + PID + junk) == PID
        assert dedupe.place_id({"Place_ID": junk + PID}) == PID
    assert ident.clean(None) == "" and ident.clean("a b") == "a b"            # inner characters untouched
    assert dedupe.domain("\u200b www.altalodge.com ") == "altalodge.com"
    assert dedupe.norm("\u200bAlta  Lodge") == dedupe.norm("Alta Lodge")


def fail_before(L, survivor):
    orig = L.chk.before
    L.chk.before = lambda bid, n, payload: ({"ok": False, "text": "before the merge: FAIL SNAPSHOT x1", "fails": ["Place_ID"]}
                                            if payload["survivor"] == survivor else orig(bid, n, payload))


def test_list_skips_a_before_fail_item_and_carries_on(L):
    l = lst(n=3)
    L.all_rows(l)
    fail_before(L, "V20")
    ts = L.post_card(l)
    L.approve(ts, "t-list")
    assert L.ep.payloads == ["V10", "V30"]                                    # V20 never sent; V30 still merged
    items = L.run()["items"]
    assert [i["status"] for i in items] == ["merged", "skipped", "merged"]
    assert items[1]["reason"].startswith(ml.BEFORE_FAIL + " (") and "SNAPSHOT" in items[1]["reason"]
    assert not L.store.meta("merge_queue_paused")
    assert not L.store.queue_ids()                                            # not re-queued at the front
    card = [c for c in L.store.all() if c["payload"]["survivor"] == "V20"][0]
    assert card["status"] == "pending" and card["queue_note"].startswith(ml.BEFORE_FAIL)   # open, and says why
    assert "0 paused" in L.texts()[-1]


def test_list_after_fail_still_pauses(L):
    l = lst(n=3)
    L.all_rows(l)
    L.chk.after = lambda bid, n, payload: {"ok": False, "text": "after the merge: FAIL", "fails": ["LEFT_BEHIND"], "warns": [], "n_warns": 0}
    ts = L.post_card(l)
    L.approve(ts, "t-list")
    assert L.ep.payloads == ["V10"]
    assert [i["status"] for i in L.run()["items"]] == ["paused", "todo", "todo"]
    assert L.store.meta("merge_queue_paused")
