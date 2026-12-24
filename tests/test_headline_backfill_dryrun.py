"""Planted cases for scripts/headline_backfill_dryrun.py (no network)."""
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "scripts"))
sys.path.insert(0, ROOT)
import headline_backfill_dryrun as H  # noqa: E402


def _t36(pid, room, high, low=0):
    return {"id": 1, "PDF_ID": pid, "VENDOR_ID": "V1", "Venue_Space_Name": room,
            "Venue_Fee_on_a_Peak_Season_Saturday": high, "Venue_Fee_on_Lowest_Saturday": low,
            "Food_and_Beverage_Min_on_a_Peak_Season_Saturday": 0, "Food_and_Beverage_Min_on_Lowest_Saturday": 0,
            "Per_Person_Food_and_Beverage_on_a_Peak_Season_Saturday": 0,
            "Per_Person_Food_and_Beverage_on_Lowest_Saturday": 0, "Vendor_Category": "", "Package_Name": ""}


def test_planted_change_and_no_change():
    # P4331 shape: headline 25000 is another room's price; the room's own detail row says 16000
    bad = _t36("P1", "Gallery", 25000)
    good = _t36("P2", "Hall", 16000)
    t37 = [{"PDF_ID": "P1", "Venue_Space_Name": "Gallery", "Venue_Fee": "16000"},
           {"PDF_ID": "P2", "Venue_Space_Name": "Hall", "Venue_Fee": "16000"}]
    changes, rooms = H.propose([bad, good], t37)
    assert rooms == 2
    assert len(changes) == 1
    c = changes[0]
    assert (c["pdf_id"], c["old"], c["new"]) == ("P1", "25000", "16000")
    assert c["field"] == "Venue_Fee_on_a_Peak_Season_Saturday"


def test_blank_headline_and_package_rows_untouched():
    blank = _t36("P3", "Hall", 0)                    # stored 0 = blank: never "corrected"
    pkg = dict(_t36("P4", "Hall", 99999), Package_Name="Day")   # photographer package row: skipped
    t37 = [{"PDF_ID": "P3", "Venue_Space_Name": "Hall", "Venue_Fee": "5000"},
           {"PDF_ID": "P4", "Venue_Space_Name": "Hall", "Venue_Fee": "5000"}]
    assert H.propose([blank, pkg], t37)[0] == []
