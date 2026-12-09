"""REC_GAP_KIND_GUARD and REC_GAP_GEO_DC (2026-12-09). Offline: Xano, the geocoder and the model are stubbed.
Cases come from the 12-08 regrade (R028 "Vendors in the dmv under $5000", R031 "sapphire estate", R060 "videographer in
philadelphia"); the live model reading of what the fall-through does is NOT tested here (needs the replay)."""
import sys
import pathlib

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent))
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
import pytest  # noqa: E402

import config  # noqa: E402
import gap_fixes  # noqa: E402
import lookup  # noqa: E402
import xano  # noqa: E402
from test_name_lookup import env, ask, row  # noqa: E402,F401


def test_flags_default_off():
    assert config.GAP_KIND_GUARD is False and config.GAP_GEO_DC is False


# ---------------------------------------------------------------- helpers
@pytest.mark.parametrize("text,expect", [
    ("videographer in philadelphia", True), ("the best DJ", True), ("photographers", True),
    ("Jane Doe Photography", False), ("DJ Mike Rivera", False), ("Kohl Mansion", False), ("sapphire estate", False)])
def test_category_only(text, expect):
    q = lookup.detect(text)
    assert q is None or gap_fixes.category_only(q) is expect
    if q is None:
        assert expect is True or text in ("photographers",)   # searches the detector already refuses stay refused


def test_venue_word_mismatch():
    q = {"name": "sapphire estate", "alt_name": ""}
    assert gap_fixes.venue_word_mismatch(q, {"name": "Sapphire Orchestra"}) is True
    assert gap_fixes.venue_word_mismatch(q, {"name": "The Sapphire Estate at Twin Lakes"}) is False
    assert gap_fixes.venue_word_mismatch({"name": "jane doe photography"}, {"name": "Jane Doe Photography"}) is False
    assert gap_fixes.venue_word_mismatch({"name": "sapphire"}, {"name": "Sapphire Orchestra"}) is False   # no venue word typed


def test_dc_alias():
    D = gap_fixes.DC_LATLNG
    assert gap_fixes.dc_alias("Washington", ["Maryland", "Virginia", "Washington DC"]) == D
    assert gap_fixes.dc_alias("Washington", ["District of Columbia"]) == D
    assert gap_fixes.dc_alias("DMV", ["Maryland", "Virginia"]) == D
    assert gap_fixes.dc_alias("Washington", ["Washington"]) is None          # Washington state stays Washington state
    assert gap_fixes.dc_alias("Washington", []) is None
    assert gap_fixes.dc_alias("DMV", ["Texas"]) is None
    assert gap_fixes.dc_alias("Richmond", ["Virginia", "Washington DC"]) is None


# ---------------------------------------------------------------- R028: the geocode (geocoder stubbed with its real answer)
class _Resp:
    def raise_for_status(self):
        pass

    def json(self):                    # open-meteo for name=Washington countryCode=US, 2026-12-09 (trimmed)
        return {"results": [
            {"name": "Washington D.C.", "admin1": "District of Columbia", "feature_code": "PPLC", "population": 689545,
             "latitude": 38.89511, "longitude": -77.03637},
            {"name": "Washington", "admin1": "Virginia", "feature_code": "PPLA2", "population": 128,
             "latitude": 38.71344, "longitude": -78.15945}]}


@pytest.fixture
def geocoder(monkeypatch):
    xano._GEO.clear()
    monkeypatch.setattr(xano.requests, "get", lambda *a, **k: _Resp())
    yield
    xano._GEO.clear()


def test_flag_off_dmv_search_is_centred_on_washington_virginia(geocoder, monkeypatch):
    monkeypatch.setattr(config, "GAP_GEO_DC", False)
    lat, lng, label = xano.geocode_city("Washington", ["Maryland", "Virginia", "Washington DC"])
    assert label == "Washington, Virginia"            # today's bug, pinned: about 45 miles from DC


def test_flag_on_dmv_search_is_centred_on_dc(geocoder, monkeypatch):
    monkeypatch.setattr(config, "GAP_GEO_DC", True)
    lat, lng, label = xano.geocode_city("Washington", ["Maryland", "Virginia", "Washington DC"])
    assert label == "Washington, District of Columbia"
    assert xano.miles(lat, lng, 38.8977, -77.0365) < 3          # the White House
    assert xano.miles(lat, lng, 38.71344, -78.15945) > 40       # and far from Washington, Virginia


def test_flag_on_leaves_other_cities_alone(geocoder, monkeypatch):
    monkeypatch.setattr(config, "GAP_GEO_DC", True)
    assert xano.geocode_city("Washington", ["Virginia"])[2] == "Washington, Virginia"


# ---------------------------------------------------------------- R060 / R031 through the endpoint
VIDEO = dict(row("P9", "Mike Lentz | Videographer", "Massachusetts", "1 Main St, Boston, MA 02108"), category="Photography")
ENT = [dict(row("E1", "Sapphire Orchestra", "Texas", "1 Main St, Dallas, TX 75201"), category="Entertainment"),
       dict(row("E2", "Sapphire Sky", "Arizona", "1 Main St, Phoenix, AZ 85001"), category="Entertainment")]


def test_flag_off_videographer_in_philadelphia_is_answered_with_one_named_vendor(env, monkeypatch):
    monkeypatch.setattr(config, "GAP_KIND_GUARD", False)
    env["search"] = lambda t: []
    env["vendor_search"] = lambda t, c: [dict(VIDEO)] if c == "Photography" else []
    j = ask("videographer in philadelphia")
    assert env["model"] == 0 and j["cards"] and j["cards"][0]["vendor_id"] == "P9"      # today's wrong answer, pinned


def test_flag_on_videographer_in_philadelphia_goes_to_the_model(env, monkeypatch):
    monkeypatch.setattr(config, "GAP_KIND_GUARD", True)
    env["search"] = lambda t: []
    env["vendor_search"] = lambda t, c: [dict(VIDEO)] if c == "Photography" else []
    j = ask("videographer in philadelphia")
    assert env["model"] == 1 and j["text"] == "model picks"


def test_flag_off_sapphire_estate_is_answered_with_entertainers(env, monkeypatch):
    monkeypatch.setattr(config, "GAP_KIND_GUARD", False)
    env["search"] = lambda t: []
    env["vendor_search"] = lambda t, c: [dict(r) for r in ENT] if c == "Entertainment" else []
    j = ask("sapphire estate")
    assert j["cards"] and j["cards"][0]["vendor_id"] in ("E1", "E2")                  # today's wrong answer, pinned


def test_flag_on_sapphire_estate_is_not_answered_with_entertainers(env, monkeypatch):
    monkeypatch.setattr(config, "GAP_KIND_GUARD", True)
    env["search"] = lambda t: []
    env["vendor_search"] = lambda t, c: [dict(r) for r in ENT] if c == "Entertainment" else []
    j = ask("sapphire estate")
    assert all(c.get("vendor_id") not in ("E1", "E2") for c in j["cards"])
    assert "Sapphire Orchestra" not in j["text"] and "entertainer" not in j["text"]


def test_flag_on_a_real_named_vendor_is_still_found(env, monkeypatch):
    monkeypatch.setattr(config, "GAP_KIND_GUARD", True)
    env["vendor_search"] = lambda t, c: [dict(row("P1", "Jane Doe Photography", "Texas", "1 Main St, Austin, TX 78701"),
                                              category="Photography")] if c == "Photography" else []
    j = ask("Jane Doe Photography")
    assert env["model"] == 0 and j["cards"][0]["vendor_id"] == "P1"
