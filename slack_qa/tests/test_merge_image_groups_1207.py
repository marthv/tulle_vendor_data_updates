"""Owner 2026-12-06: a screenshot of a list with repeats -> one merge group per repeated title, no question asked.
Planted bad cases: a cut-off title that fits two DIFFERENT venues must not be paired; a single card is never a group."""
import os, sys
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import merge_image as mi

ROWS = [
    {"id": 1, "Vendor_ID": "V1", "Name": "The Venue at Turkey Ridge", "merged_into": ""},
    {"id": 2, "Vendor_ID": "V2", "Name": "Molly's Lakeside by Wedgewood Weddings", "merged_into": ""},
    {"id": 3, "Vendor_ID": "V3", "Name": "Molly's Lakeside by Wedgewood Weddings", "merged_into": ""},
    {"id": 4, "Vendor_ID": "V4", "Name": "The Banker's House", "merged_into": ""},
    {"id": 5, "Vendor_ID": "V5", "Name": "Spinning Leaf by Wedgewood Weddings", "merged_into": ""},
    {"id": 6, "Vendor_ID": "V6", "Name": "Spinning Leaf by Wedgewood Weddings", "merged_into": ""},
    {"id": 7, "Vendor_ID": "V7", "Name": "Spinning Leaf by Wedgewood Weddings", "merged_into": "V5"},     # already merged away
    {"id": 8, "Vendor_ID": "V8", "Name": "Rose Hall Barn", "merged_into": ""},
    {"id": 9, "Vendor_ID": "V9", "Name": "Rose Hall Barn and Gardens", "merged_into": ""},
]
SHOT = [{"name": "The Venue at Turkey Ri", "truncated": True}, {"name": "Molly's Lakeside by W", "truncated": True},
        {"name": "Molly's Lakeside by W", "truncated": True}, {"name": "The Banker's House", "truncated": False},
        {"name": "Spinning Leaf by Wed", "truncated": True}, {"name": "Spinning Leaf by Wed", "truncated": True}]


def _run(names, rows=ROWS):
    return mi.repeated_groups(names, lambda t: [r for r in rows if r["Name"] == t and not r["merged_into"]],
                              lambda t: mi.starts_with(rows, t))


def test_the_owner_screenshot_gives_both_pairs_with_v_numbers():
    groups, notes = _run(SHOT)
    assert [[v["Vendor_ID"] for v in g["vendors"]] for g in groups] == [["V2", "V3"], ["V5", "V6"]]
    assert notes == []


def test_no_repeats_means_nothing_and_the_old_path_runs():
    assert _run([SHOT[0], SHOT[3]]) == ([], [])


def test_cut_off_title_that_fits_two_different_venues_is_not_paired():
    groups, notes = _run([{"name": "Rose Hall Barn", "truncated": True}] * 2 + [SHOT[3]])
    assert groups == [] and len(notes) == 1 and "V8" in notes[0] and "V9" in notes[0]


def test_repeat_with_only_one_listing_is_a_note_not_a_card():
    groups, notes = _run([{"name": "The Banker's House", "truncated": False}] * 2 + [SHOT[0]])
    assert groups == [] and "1 listing" in notes[0]
