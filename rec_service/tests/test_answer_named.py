"""REC_ANSWER_NAMED (spec 2026-12-27 once-they-arrive, slice 1, bar 1): the venue they name, or an honest "not held".
Venue names here are invented."""
import pytest

import app
import config
import lookup
import named_venue
import xano


def v(vid, name, state, address=""):
    return {"vendor_id": vid, "name": name, "state": state, "address": address or ("1 Road, Town, %s" % state)}


def q(name, location="", **kw):
    return dict({"name": name, "location": location, "alt_name": "", "alt_location": "", "cue": False}, **kw)


def res(status, *ms):
    return {"status": status, "matches": list(ms)}


TOWNS = {"marlow", "cedar creek", "ferndale"}


def geo(name, states):
    return (1, 2, name) if name.lower() in TOWNS else None


def test_typo_keeps_did_you_mean():
    r = named_venue.apply(q("Willowmere chataeu"), "Willowmere chataeu",
                          res("dym", v(1, "Willowmere Chateau", "New Jersey")), geo)
    assert r["status"] == "dym" and r["matches"][0]["vendor_id"] == 1


def test_dym_that_is_not_the_name_is_only_similar():
    r = named_venue.apply(q("Tarnby grand"), "Tarnby grand",
                          res("dym", v(1, "Quillon Ridge Ranch", "California")), geo)
    assert r["status"] == "not_found" and not r["matches"] and r["similar_named"] == []


def test_right_venue_under_another_state_says_where_it_is():
    r = named_venue.apply(q("Copper Lantern", "Texas"), "Copper Lantern in Texas",
                          res("found", v(1, "Copper Lantern", "Ohio")), geo)
    assert r["status"] == "elsewhere" and r["wrong_place"] and r["elsewhere_of"] == "Texas"


def test_another_states_different_venue_is_never_shown():
    r = named_venue.apply(q("Pine Lantern Golf", "Maryland"), "Pine Lantern Golf, MD",
                          res("found", v(1, "The Lantern", "California")), geo)
    assert r["status"] == "not_found" and not r.get("similar_named")


def test_dym_list_drops_other_states():
    r = named_venue.apply(q("Harbors", "New Jersey"), "Harbors in Millbrook nj",
                          res("dym", v(1, "Grand Harbors Hotel Firenze", "International")), geo)
    assert r["status"] == "not_found" and r["similar_named"] == []


def test_an_unheld_place_means_not_the_venue():
    hit = v(1, "Mill Lantern", "California", "2 A St, Dunmore Hollow, California")
    typed = q("Mill Lantern at Verrin", alt_name="Mill Lantern", alt_location="Verrin")
    r = named_venue.apply(typed, "Mill Lantern at Verrin", res("elsewhere", hit), geo)
    assert r["status"] == "not_found" and r["similar_named"][0]["vendor_id"] == 1


def test_a_town_the_venue_is_in_is_fine():
    hit = v(1, "Mill Lantern", "California", "2 A St, Dunmore Hollow, California")
    r = named_venue.apply(q("Mill Lantern", "Dunmore Hollow"), "Mill Lantern in Dunmore Hollow", res("elsewhere", hit), geo)
    assert r["status"] == "elsewhere"


def test_exact_name_leads_over_a_longer_one():
    r = named_venue.apply(q("elm run manor"), "elm run manor",
                          res("best", v(1, "Bear Elm Run Manor Farm", "New Jersey"),
                              v(2, "Elm Run Manor", "New York")), geo)
    assert r["matches"][0]["vendor_id"] == 2 and r["status"] == "found"


@pytest.mark.parametrize("name,text", [
    ("Semi rustic rooftop", "Semi rustic rooftop"), ("rustic tent", "rustic tent"), ("too bright", "too bright"),
    ("something with a courtyard", "something with a courtyard"), ("photos", "photos"), ("Near Marlow", "Near Marlow"),
    ("Marlow", "Marlow NJ please"), ("Ferndale Georgia", "Ferndale Georgia"),
    ("Ferndale", "our date is June 2028, the town is Ferndale"),
])
def test_wishes_and_towns_are_not_venue_names(name, text):
    loc = "New Jersey" if "NJ" in text else "Georgia" if "Georgia" in text else ""
    assert named_venue.apply(q(name, loc), text, res("dym", v(1, "Dune Lantern Lodge", "Arizona")), geo) is None


def test_a_venue_with_a_wish_name_is_still_that_venue():
    r = named_venue.apply(q("The Barn"), "The Barn", res("found", v(1, "The Barn", "Iowa")), geo)
    assert r["status"] == "found"


@pytest.mark.parametrize("typed,held", [
    ("Ivy Thorn", "IvyThorn Estate"), ("Oat Bundle", "The Inn at Oat Bundle Farm"),
    ("St Orins boathouse", "St. Orin's Boathouse"), ("Cloudfield manor", "The Cloudfield Manor at the Garden"),
    ("maple fields st Orin", "Maplefield"), ("Willow Manor coat", "Willow Manor"),
])
def test_real_venues_still_found(typed, held):
    r = named_venue.apply(q(typed), typed, res("found", v(1, held, "Georgia", "1 Rd, Saint Orin, Georgia")), geo)
    assert r["status"] == "found" and r["matches"]


def _fast(monkeypatch, found, text, full):
    monkeypatch.setattr(config, "ANSWER_NAMED", True)
    monkeypatch.setattr(app, "_find_and_price", lambda *a: dict(found))
    monkeypatch.setattr(app, "_gate", lambda *a, **k: (full, full, [], False, False, {}))
    for name, val in (("beta_member", full), ("profile_of", {}), ("saved_vendor_ids", []), ("mp_track", None),
                      ("has_forever", full), ("geocode_city", None)):
        monkeypatch.setattr(xano, name, lambda *a, _v=val, **k: _v)
    for name in ("_submit_usage", "_venue_request_log"):
        monkeypatch.setattr(app, name, lambda *a, **k: None)
    monkeypatch.setattr(app, "_counters", lambda *a, **k: {})
    monkeypatch.setattr(app, "_search_props", lambda *a, **k: {})
    monkeypatch.setattr(app, "_ww_props", lambda *a, **k: {})
    monkeypatch.setattr(app, "_detail", lambda *a, **k: "full" if full else "free")
    monkeypatch.setattr(app, "_similar_near", lambda *a, **k: ([dict(v(9, "Oak Hall", "Texas"))], "in Texas"))
    return app._lookup_fast("t", {"id": 1}, text)


@pytest.mark.parametrize("full", [True, False])
def test_not_held_answer_says_so_and_labels_similar(monkeypatch, full):
    out = _fast(monkeypatch, {"status": "not_found", "matches": []}, "look up Juniper Yard in Texas", full)
    assert out["text"].startswith("We don't have Juniper Yard")
    assert "Similar venues we do have" in out["text"]
    assert [c["reason"] for c in out["cards"]] == ["Similar"]
    if not full:
        assert "$" not in out["text"]


def test_similar_by_name_is_never_presented_as_the_venue(monkeypatch):
    found = {"status": "dym", "matches": [v(3, "The Lantern Room", "Texas")]}
    out = _fast(monkeypatch, found, "look up Juniper Lantern Yard in Texas", False)
    assert "Here's" not in out["text"] and "did you mean" not in out["text"].lower()
    assert out["text"].startswith("We don't have Juniper Lantern Yard")


def test_flag_off_leaves_the_result_alone(monkeypatch):
    monkeypatch.setattr(named_venue, "apply", lambda *a, **k: pytest.fail("ran with the flag off"))
    monkeypatch.setattr(config, "ANSWER_NAMED", False)
    monkeypatch.setattr(lookup, "detect", lambda *a, **k: None)
    assert app._lookup_fast("t", {"id": 1}, "hello there") is None


# ---- 2026-12-27 independent check: a couple's own town, a wish, and a namesake held only in other states

PLACES = {("quillon springs", "New York"), ("verrin", "Louisiana"), ("alder grove", "Illinois"), ("del sorra", "California")}


def where(name, states):
    hit = [s for n, s in PLACES if n == name.lower() and (not states or s in states)]
    return (1, 2, name) if hit else None


@pytest.mark.parametrize("name,state", [("Quillon Springs", "New York"), ("Verrin", "Louisiana"),
                                        ("Alder Grove", "Illinois")])
def test_their_town_beats_a_venue_of_that_name_elsewhere(name, state):
    r = named_venue.apply(q(name, state), "%s, %s" % (name, state), res("found", v(1, name, "Ohio")), where)
    assert r is None


def test_their_wedding_state_town_beats_a_namesake_elsewhere():
    assert named_venue.apply(q("Verrin"), "Verrin", res("found", v(1, "Verrin", "Ohio")), where,
                             home=["Louisiana"]) is None


def test_a_namesake_in_their_own_state_is_the_venue_even_if_also_a_town():
    r = named_venue.apply(q("Verrin", "Louisiana"), "Verrin, Louisiana", res("found", v(1, "Verrin", "Louisiana")), where)
    assert r["status"] == "found"


def test_a_town_found_as_a_longer_hotel_name_is_still_a_town():
    r = named_venue.apply(q("Del Sorra"), "Del Sorra", res("found", v(1, "The Bay Hotel Del Sorra", "Nevada")), where)
    assert r is None


@pytest.mark.parametrize("name", ["string lights", "black tie"])
def test_things_asked_for_are_not_names(name):
    other = dict(v(1, "Black Tie", "Ohio"), category="Entertainment")
    assert named_venue.apply(q(name), name, dict(res("found", other), vendor_kind="Entertainment"), where) is None


def test_namesakes_in_other_states_are_shown_labelled_not_a_different_venue():
    r = dict(res("found", v(1, "Copper At The Ranch", "Texas")),
             exact_rows=[v(2, "Copper Ranch", "Ohio"), v(3, "Copper Ranch", "Iowa")])
    got = named_venue.apply(q("Copper Ranch Texas"), "Copper Ranch Texas", r, where)
    assert got["status"] == "elsewhere" and got["wrong_place"] and got["elsewhere_of"] == "Texas"
    assert [m["vendor_id"] for m in got["matches"]] == [2, 3]
    assert [m["vendor_id"] for m in got["similar_here"]] in ([1], [])


def test_find_keeps_the_exact_name_from_every_state():
    rows = [v(1, "Copper At The Ranch", "Texas"), v(2, "The Copper Ranch", "Ohio")]
    out = lookup.find({"name": "Copper Ranch Texas", "location": "", "keep_exact": True, "cue": True},
                      lambda term: rows)
    assert [r["vendor_id"] for r in out["exact_rows"]] == [2]
    assert "exact_rows" not in lookup.find({"name": "Copper Ranch", "location": "", "cue": True}, lambda term: rows)


def test_the_card_under_a_wrong_state_venue_says_so(monkeypatch):
    seen = {}
    monkeypatch.setattr(app, "_lookup_card", lambda c, p, full, g, b, reason="": (seen.update(reason=reason) or
                        ({"vendor_id": 1, "name": c["name"], "state": c["state"]}, p)))
    import inspect
    src = inspect.getsource(app._lookup_fast)
    assert 'label = "In %s, not %s" % (named_venue._state(m)' in src


def geo_the(name, states):
    return (1, 2, name) if name.lower() == "the pinelands" and "Texas" in states else None


@pytest.mark.parametrize("name,location,text,home", [
    ("The Pinelands", "", "The Pinelands", ("Texas",)),
    ("The Pinelands", "Texas", "The Pinelands, Texas", ())])
def test_a_town_with_the_in_its_name_is_not_a_venue_elsewhere(name, location, text, home):
    hit = res("found", v(1, "The Pinelands", "Colorado"))
    assert named_venue.apply(q(name, location), text, hit, geo_the, home=home) is None


@pytest.mark.parametrize("text", ["Sonora wineries", "Marlow barns", "Ferndale vineyards", "Dunmore hotels",
                                  "country clubs", "candlelit courtyard", "moody greenhouse"])
def test_a_kind_of_venue_or_a_wish_goes_to_the_model(text):
    assert named_venue.apply(q(text), text, res("not_found"), geo) is None


def test_a_venue_with_a_plural_name_is_still_found():
    r = named_venue.apply(q("Quill Gardens"), "Quill Gardens", res("found", v(1, "Quill Gardens", "Ohio")), geo)
    assert r["status"] == "found"


@pytest.mark.parametrize("ranked", [[], [v(2, "Alder Hall Farm", "Iowa")]])
def test_an_exact_name_venue_in_the_asked_state_is_used_when_the_list_lacks_it(ranked):
    out = dict(res("not_found" if not ranked else "best", *ranked), exact_rows=[v(1, "Alder Hall", "Ohio")])
    r = named_venue.apply(q("Alder Hall", "Ohio"), "Alder Hall in Ohio", out, geo)
    assert r["status"] == "found" and r["matches"][0]["vendor_id"] == 1


def test_a_town_and_state_that_only_finds_a_venue_named_after_it_goes_to_the_model():
    hit = v(1, "Inn at Verrin", "Ohio", "4 Mill Rd, Verrin, OH 45000")
    typed = q("Verrin", "Ohio")
    assert named_venue.apply(typed, "Verrin, Ohio", res("found", hit), geo) is None


def test_a_name_typed_with_the_is_not_lost_to_a_hamlet_without_it():
    r = named_venue.apply(q("The Marlow", "Ohio"), "The Marlow in Ohio", res("found", v(1, "The Marlow", "Iowa")), geo)
    assert r["status"] == "elsewhere" and r["wrong_place"]


def test_a_town_beats_a_near_spelled_venue_in_another_state():
    typed = q("Cedar Creek", "Ohio")
    assert named_venue.apply(typed, "Cedar Creek, Ohio", res("dym", v(1, "Cedar Creeks", "Iowa")), geo) is None
