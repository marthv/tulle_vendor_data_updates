"""Fixes from the independent review of the automatic merge (owner 2026-12-13): M1 identity bar, M2 PDF files/text must be "checked",
M3 queued automatic merges re-check the switch, M4 price cap 10 and NaN held, D1 undo read-back. Own tests, written for this change."""
import copy

import pytest

import cards
import config
import dedupe
import interactions
import merge_auto as ma
import xano_search
from test_merge_lists import L, Failing, lst, row  # noqa: F401
from test_merge_auto_1129 import A, CH, CLEAN_PDF, make_cards, on          # noqa: F401  (fixtures)
from test_pdf_dupes import live                                               # noqa: F401
from test_v2 import OWNER


def card(snaps, pdf=CLEAN_PDF):
    return {"kind": "merge", "status": "pending", "payload": {"origin": "suggested", "snapshots": snaps, "pdf_check": copy.deepcopy(pdf),
                                                              "price": {"status": "ok", "alert": False}}}


def two(a, b):
    return {"V1": dict(a, Vendor_ID="V1"), "V2": dict(b, Vendor_ID="V2")}


ST = "12 Church Rd, Austin, TX 78701"


# ---- M1 -----------------------------------------------------------------------------------------------------------------------
@pytest.mark.parametrize("a,b", [
    ({"Name": "St. Mary's", "Address": ST, "Place_ID": "ChIJabc"}, {"Name": "St. Mark's", "Address": ST, "Place_ID": "ChIJabc"}),     # shared Place_ID, one letter apart
    ({"Name": "St. John's", "Address": ST, "Place_ID": "ChIJabc"}, {"Name": "St. Joan's", "Address": "99 Other Ave, Austin, TX", "Place_ID": "ChIJabc"}),
    ({"Name": "St. Mary's Chapel", "Address": ST}, {"Name": "St. Mark's Chapel", "Address": ST}),                                       # same street, close spelling
])
def test_m1_close_spelling_two_businesses_is_never_automatic(a, b):
    assert dedupe.strict_identity(list(two(a, b).values()))
    assert ma.hold("price:ok", card(two(a, b)))


def test_m1_same_name_or_contained_name_with_same_street_or_place_id_passes():
    assert dedupe.strict_identity(list(two({"Name": "The Ivory Room", "Address": ST}, {"Name": "Ivory Room", "Address": "12 Church Road, Austin, TX"}).values())) == ""
    assert dedupe.strict_identity(list(two({"Name": "Hotel 1857", "Place_ID": "ChIJx"}, {"Name": "Hotel 1857 Events", "Place_ID": "ChIJx"}).values())) == ""
    assert ma.hold("price:ok", card(two({"Name": "Hotel 1857", "Place_ID": "ChIJx"}, {"Name": "Hotel 1857 Events", "Place_ID": "ChIJx"}))) == ""


def test_m1_same_name_but_no_shared_street_or_place_id_is_not_automatic():
    assert dedupe.strict_identity(list(two({"Name": "Grand Hall", "Address": ST, "Place_ID": "A1"}, {"Name": "Grand Hall", "Address": "5 Elm St, Dallas, TX", "Place_ID": "B2"}).values()))
    assert dedupe.strict_identity(list(two({"Name": "Grand Hall"}, {"Name": "Grand Hall"}).values()))


def test_m1_a_person_may_still_approve_what_the_scan_rules_allow():
    a = {"Name": "St. Mary's", "Address": ST, "Place_ID": "ChIJabc", "_lat": 30.0, "_lng": -97.0}
    assert dedupe.strict_identity([a, dict(a, Name="St. Mark's")])             # not automatic ...
    assert not dedupe.name_conflict("St. Mary's", "St. Mark's")                # ... but the scan's own rule is unchanged (a card may still be made and clicked)


def test_m1_a_fuzzy_pair_in_the_run_stays_a_card(A, monkeypatch):               # noqa: F811
    on(monkeypatch)
    ids = make_cards(A, 1)
    p = A.store.get(ids[0])
    p["payload"]["snapshots"]["V11"]["Name"] = "Venue 2"
    A.store._data["proposals"][ids[0]]["payload"]["snapshots"]["V11"]["Name"] = "Vanue 1"
    assert ma.AutoMerger(A.it).run(ids, CH).startswith("auto:0 applied") and A.ep.payloads == []
    assert A.store.get(ids[0])["status"] == "pending"


# ---- M2 -----------------------------------------------------------------------------------------------------------------------
@pytest.mark.parametrize("k", ["files", "text"])
def test_m2_files_or_text_none_is_not_clean(k):
    assert ma.pdf_clean({"pdf_check": dict(CLEAN_PDF, **{k: "none"})})
    assert ma.pdf_clean({"pdf_check": CLEAN_PDF}) == ""
    assert ma.pdf_clean({"pdf_check": dict(CLEAN_PDF, prices="none")}) == ""     # no prices to read is not a failure


# ---- M4 -----------------------------------------------------------------------------------------------------------------------
def test_m4_price_cap_is_never_above_ten_and_nan_is_held(monkeypatch):
    monkeypatch.setenv("MERGE_AUTO_MAX_PRICE_PCT", "50")
    assert config.merge_auto_max_price_pct() == 10.0
    monkeypatch.setenv("MERGE_AUTO_MAX_PRICE_PCT", "5")
    assert config.merge_auto_max_price_pct() == 5.0
    monkeypatch.setenv("MERGE_AUTO_MAX_PRICE_PCT", "nan")
    assert config.merge_auto_max_price_pct() == 10.0
    monkeypatch.delenv("MERGE_AUTO_MAX_PRICE_PCT")
    c = card(two({"Name": "V", "Address": ST}, {"Name": "V", "Address": ST}))
    c["payload"]["price"] = {"status": "ok", "alert": True, "kinds": ["opening price"], "headline": [float("nan")], "refusals": []}
    assert ma.hold("price:alert", c)
    c["payload"]["price"]["headline"] = [3.0]
    assert ma.hold("price:alert", c) == ""


# ---- M3 -----------------------------------------------------------------------------------------------------------------------
def test_m3_a_queued_automatic_merge_does_not_run_once_the_switch_is_off(A, monkeypatch):      # noqa: F811
    ids = make_cards(A, 1)
    monkeypatch.delenv("MERGE_AUTO", raising=False)
    p = A.store.get(ids[0])
    out = A.it._approve(p, cards.AUTO_USER, CH, None, "", queued={})
    assert out == "skipped:auto-off" and A.ep.payloads == []
    q = A.store.get(ids[0])
    assert q["status"] == "pending" and "switched off" in q.get("queue_note", "")


def test_m3_a_queued_sweep_item_needs_the_sweep_flag_too(A, monkeypatch):                       # noqa: F811
    on(monkeypatch)
    ids = make_cards(A, 1)
    A.store.set_meta("dedupe_sweep_pids", ids)
    monkeypatch.delenv("DEDUPE_SWEEP", raising=False)
    out = A.it._approve(A.store.get(ids[0]), cards.AUTO_USER, CH, None, "", queued={})
    assert out == "skipped:auto-off" and A.ep.payloads == []


def test_m3_a_person_approval_is_not_affected_by_the_automatic_switch(A, monkeypatch):          # noqa: F811
    monkeypatch.delenv("MERGE_AUTO", raising=False)
    assert A.it._auto_switched_off({"id": "x"}) != "" and A.it._approve  # the guard only applies to the automatic user (see the branch condition)
    ids = make_cards(A, 1)
    out = A.it._approve(A.store.get(ids[0]), OWNER, CH, None, "", queued={})
    assert out != "skipped:auto-off"


# ---- D1 -----------------------------------------------------------------------------------------------------------------------
@pytest.mark.real_readback
def test_d1_undo_is_reported_only_when_the_rows_show_it(A, monkeypatch):                         # noqa: F811
    on(monkeypatch)
    ids = make_cards(A, 1)
    assert ma.AutoMerger(A.it).run(ids, CH).startswith("auto:1 applied")
    rows = {"V11": {"Vendor_ID": "V11", "merged_into": "V10"}}                                   # Xano said undone, but the loser is still merged
    monkeypatch.setattr(xano_search, "search", lambda x, t, c, v: [rows[i] for i in v if i in rows])
    assert A.it._undo(A.store.get(ids[0]), OWNER, CH, None) == "undo:failed"
    q = A.store.get(ids[0])
    assert q["status"] == "applied" and "could not confirm" in q["result_text"]                  # Undo button stays (status applied)
    rows["V11"]["merged_into"] = ""                                                              # now the read-back shows it
    assert A.it._undo(A.store.get(ids[0]), OWNER, CH, None) == "undo:ok"
    assert A.store.get(ids[0])["status"] == "undone"


@pytest.mark.real_readback
def test_d1_a_failed_read_back_is_not_undone(A, monkeypatch):                                    # noqa: F811
    on(monkeypatch)
    ids = make_cards(A, 1)
    ma.AutoMerger(A.it).run(ids, CH)

    def boom(*a):
        raise RuntimeError("down")
    monkeypatch.setattr(xano_search, "search", boom)
    assert A.it._undo(A.store.get(ids[0]), OWNER, CH, None) == "undo:failed"
    assert A.store.get(ids[0])["status"] == "applied"


@pytest.mark.real_readback
def test_d1_pdf_hide_undo_needs_the_pdf_visible_again(A, monkeypatch):                           # noqa: F811
    p = {"kind": "pdf_hide", "result": {"hide_pdf_ids": ["P1"]}, "payload": {"vendor_id": "V1"}}
    monkeypatch.setattr(xano_search, "search", lambda x, t, c, v: [{"PDF_ID": "P1", "Vendor_ID": "V1", "Show_PDF": False}])
    assert A.it._undo_confirmed(p)[0] is False
    monkeypatch.setattr(xano_search, "search", lambda x, t, c, v: [{"PDF_ID": "P1", "Vendor_ID": "V1", "Show_PDF": True}])
    assert A.it._undo_confirmed(p) == (True, "")


# ---- N1 -----------------------------------------------------------------------------------------------------------------------
@pytest.mark.parametrize("a,b", [
    ("Hall A at The Armory", "Hall B at The Armory"), ("Studio A", "Studio B"), ("The Loft", "The Loft 5"),
    ("Mill", "Millhouse Events"), ("The Grand", "The Grand Ballroom at Union Station"), ("Oak Hall", "Oak Hall East"),
    ("Rose Garden", "Rose Garden Pavilion")])
def test_n1_different_units_or_businesses_never_pass_the_name_bar(a, b):
    for x, y in ((a, b), (b, a)):
        rows = list(two({"Name": x, "Address": ST, "Place_ID": "ChIJsame"}, {"Name": y, "Address": ST, "Place_ID": "ChIJsame"}).values())
        assert dedupe.strict_identity(rows), (x, y)


@pytest.mark.parametrize("a,b", [("Calamigos Ranch", "Calamigos Ranch Events"), ("The Ivory Room", "Ivory Room"),
                                 ("Hotel 1857", "Hotel 1857 Events"), ("Oak Estate and Events", "Oak"), ("Rose Garden", "Rose Garden Weddings")])
def test_n1_real_duplicates_still_pass(a, b):
    rows = list(two({"Name": a, "Place_ID": "ChIJsame"}, {"Name": b, "Place_ID": "ChIJsame"}).values())
    assert dedupe.strict_identity(rows) == "", (a, b)


def test_n1_street_match_needs_the_same_unit_and_a_city_on_both_sides():
    nm = {"Name": "The Armory"}
    ok = list(two(dict(nm, Address="5 Main St, Austin, TX 78701"), dict(nm, Address="5 Main Street, Austin, TX")).values())
    assert dedupe.strict_identity(ok) == ""
    other_suite = list(two(dict(nm, Address="5 Main St, Suite 200, Austin, TX"), dict(nm, Address="5 Main St, Suite 300, Austin, TX")).values())
    assert dedupe.strict_identity(other_suite)
    one_unit = list(two(dict(nm, Address="5 Main St, Suite 200, Austin, TX"), dict(nm, Address="5 Main St, Austin, TX")).values())
    assert dedupe.strict_identity(one_unit)
    no_city = list(two(dict(nm, Address="5 Main St, Austin, TX"), dict(nm, Address="5 Main St")).values())
    assert dedupe.strict_identity(no_city)


# ---- N2 / N3 ------------------------------------------------------------------------------------------------------------------
@pytest.mark.real_readback
def test_n2_a_pdf_id_on_another_venues_row_does_not_confirm_the_undo(A, monkeypatch):            # noqa: F811
    p = {"kind": "pdf_hide", "result": {"hide_pdf_ids": ["P1"]}, "payload": {"vendor_id": "V1"}}
    rows = [{"PDF_ID": "P1", "Vendor_ID": "V2", "Show_PDF": True}, {"PDF_ID": "P1", "Vendor_ID": "V1", "Show_PDF": False}]
    monkeypatch.setattr(xano_search, "search", lambda x, t, c, v: rows)
    assert A.it._undo_confirmed(p)[0] is False                         # V2's visible row must not confirm V1's still-hidden one
    rows[1]["Show_PDF"] = True
    assert A.it._undo_confirmed(p) == (True, "")
    rows[:] = [{"PDF_ID": "P1", "Vendor_ID": "V2", "Show_PDF": True}]
    assert A.it._undo_confirmed(p)[0] is False                         # no row of this venue at all
    assert A.it._undo_confirmed({"kind": "pdf_hide", "result": {"hide_pdf_ids": ["P1"]}, "payload": {}})[0] is False


@pytest.mark.real_identity
def test_n3_the_live_rows_are_checked_at_merge_time(A, monkeypatch):                              # noqa: F811
    on(monkeypatch)
    ids = make_cards(A, 1)                                             # the card's snapshot passes ...
    live = {"V10": {"Vendor_ID": "V10", "Name": "Venue 1", "Address": "1 Main St, Austin, TX"},
            "V11": {"Vendor_ID": "V11", "Name": "Venue 1 Hall B", "Address": "1 Main St, Austin, TX"}}      # ... but the live name changed since
    monkeypatch.setattr(xano_search, "search", lambda x, t, c, v: [live[i] for i in v if i in live])
    assert A.it._live_identity(A.store.get(ids[0])["payload"]) != ""
    assert ma.AutoMerger(A.it).run(ids, CH).startswith("auto:0 applied") and A.ep.payloads == []
    assert A.store.get(ids[0])["status"] == "pending"
    live["V11"]["Name"] = "Venue 1 Events"
    assert A.it._live_identity(A.store.get(ids[0])["payload"]) == ""
    monkeypatch.setattr(xano_search, "search", lambda *a: (_ for _ in ()).throw(RuntimeError("down")))
    assert "could not be read" in A.it._live_identity(A.store.get(ids[0])["payload"])
