"""REC_LOOKUP_OWN_NAME_PLACE (2026-11-28, Slack 1795892279, venue_lookup_log row 112): "terrain gardens at delval"
matched Terrain Gardens at DelVal (V2917, score 1.0), then place_fix read "delval" as a place, didn't find it in the
address and returned "elsewhere" -> "We don't have one in delval" + a false "Venue not in Tulle" notice. Offline."""
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

import lookup  # noqa: E402

DELVAL = {"vendor_id": "V2917", "name": "Terrain Gardens at DelVal", "google_name": "Terrain Gardens at DelVal",
          "address": "2100 Lower State Rd, Doylestown, PA 18901", "state": "Pennsylvania"}
DEVON = {"vendor_id": "V14504", "name": "Terrain Gardens at Devon Yard", "google_name": "Terrain Gardens at Devon Yard",
         "address": "Devon, PA", "state": "Pennsylvania"}
# The real "X at <place>" case the guard must NOT swallow: "the astoria at houston" -> a different venue elsewhere.
ASTORIA = {"vendor_id": "V9", "name": "The Astoria", "google_name": "The Astoria",
           "address": "1 Main St, Astoria, OR", "state": "Oregon"}


def _run(text, top, pool, own_name):
    q = lookup.detect(text, dym=True)
    assert q, text
    if own_name:
        q["own_name"] = True
    return lookup.place_fix(q, {"status": "found", "matches": [top], "pool": pool})


def test_flag_off_is_the_bug_as_before():
    # Proves the test can fail: without the flag the live behaviour (elsewhere + "we don't have one in delval") stays.
    res = _run("terrain gardens at delval", DELVAL, [DELVAL, DEVON], own_name=False)
    assert res["status"] == "elsewhere" and res.get("typed_place") is True


def test_own_name_place_is_found():
    for typed in ("terrain gardens at delval", "Terrain Gardens at DelVal", "Terrain Gardens At Delval"):
        res = _run(typed, DELVAL, [DELVAL, DEVON], own_name=True)
        assert res["status"] == "found", typed
        assert res["matches"][0]["vendor_id"] == "V2917"
        assert "elsewhere_of" not in res


def test_real_place_after_at_still_elsewhere():
    # Canary: "the astoria at houston" names a place that is NOT part of the venue's name -> still elsewhere.
    res = _run("the astoria at houston", ASTORIA, [ASTORIA], own_name=True)
    assert res["status"] == "elsewhere"


def test_named_location_unchanged():
    # A place given with "in" / a comma is a real location: the guard never applies (not q.location).
    q = lookup.detect("terrain gardens at delval in Boston", dym=True)
    q["own_name"] = True
    res = lookup.place_fix(q, {"status": "found", "matches": [DELVAL], "pool": [DELVAL, DEVON]})
    assert res["status"] == "elsewhere"
