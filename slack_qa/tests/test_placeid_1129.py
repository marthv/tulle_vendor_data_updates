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
    assert card["status"] == "pending" and ml.BEFORE_FAIL in card["queue_note"]   # open, and says why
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


# ---- part 2 (owner 2026-11-29): "couldn't check" still pauses; plain wording; capitalisation ties don't pause --------------------
def cant_before(L, survivor=None):
    L.chk.before = lambda bid, n, payload: {"ok": False, "cant": True, "text": "couldn't check (no preview from Xano)"}


def test_qa_canary_cant_check_pauses_the_list_and_does_not_drain_it(L):
    """QA 11-29: 3 items whose before-check COULD NOT RUN (Xano down) must pause at the first, not skip all three."""
    l = lst(n=3)
    L.all_rows(l)
    cant_before(L)
    ts = L.post_card(l)
    L.approve(ts, "t-list")
    assert L.ep.payloads == []                                                # nothing sent
    assert [i["status"] for i in L.run()["items"]].count("skipped") == 0, L.run()["items"]
    assert L.store.meta("merge_queue_paused")
    assert L.store.queue_ids()                                                # back at the front of the queue
    msg = str([m for m in L.slack.of("chat.postMessage") + L.slack.of("chat.postBlocks") if "Merge queue paused" in str(m)])
    assert "Paused before" in msg and "Nothing was changed" in msg and "Press Resume" in msg and "the database did not answer" in msg
    assert "V10" in msg or "listed" in msg or "this venue" in msg


def test_before_fail_message_is_plain_and_keeps_the_technical_reason():
    note = ml.before_fail_card_note("Alta Lodge", {"text": "before the merge: FAIL SNAPSHOT x1", "fails": ["SNAPSHOT Place_ID"]})
    head = note.split("_Details:")[0]
    assert head.startswith("Skipped Alta Lodge: nothing was changed.") and "needs a person" in head and "carries on" in head
    assert "SNAPSHOT" not in head and "V1" not in head                       # technical words are behind Details
    assert ml.BEFORE_FAIL in note and "SNAPSHOT" in note
    assert ml.before_fail_reason_of(note).startswith(ml.BEFORE_FAIL + " (")


def test_after_fail_pause_message_names_the_venue_and_the_buttons(L):
    l = lst(n=2)
    L.all_rows(l)
    L.chk.after = lambda bid, n, payload: {"ok": False, "text": "after the merge: FAIL", "fails": ["LEFT_BEHIND x2"], "warns": [], "n_warns": 0}
    ts = L.post_card(l)
    L.approve(ts, "t-list")
    msgs = str([m for m in L.slack.of("chat.postMessage") + L.slack.of("chat.postBlocks") if "Merge queue paused" in str(m)])
    assert "Paused after merging" in msgs and "The merge went through" in msgs and "Undo merge" in msgs and "Resume" in msgs
    assert "still points at the listing that was merged away" in msgs
    assert "Details:" in msgs and "LEFT_BEHIND" in msgs                       # technical text kept, in the context line


TIE = "t11 room 'Ballroom' space_label capitalisation tie (fn54 reads rows unsorted)"


def tie_after(L, warns):
    L.chk.after = lambda bid, n, payload: {"ok": True, "text": "after the merge: ok", "fails": [], "warns": list(warns), "n_warns": len(warns)}


def test_capitalisation_tie_only_does_not_pause_and_is_noted_in_plain_words(L):
    l = lst(n=3)
    L.all_rows(l)
    tie_after(L, [TIE])
    ts = L.post_card(l)
    L.approve(ts, "t-list")
    assert not L.store.meta("merge_queue_paused")
    assert [i["status"] for i in L.run()["items"]] == ["merged", "merged", "merged"]
    notes = [c.get("check_note") for c in L.store.all() if c["status"] == "applied"]
    assert notes and all("differ only in capital letters" in n for n in notes)


@pytest.mark.parametrize("warns", [["t10 multi-year labels: first-year and last-year readings pick differently"],
                                   [TIE, "some other warning"]])
def test_any_other_warning_still_pauses(L, warns):
    l = lst(n=3)
    L.all_rows(l)
    tie_after(L, warns)
    ts = L.post_card(l)
    L.approve(ts, "t-list")
    assert L.store.meta("merge_queue_paused")
    assert [i["status"] for i in L.run()["items"]][0] == "paused"
