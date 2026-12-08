"""GET /rec/pickup (REC_PICKUP, 2026-12-08): what the Assistant is working from, no model call."""
from fastapi.testclient import TestClient

import app as appmod
import config
import pickup
import xano

CARDS = {"V1": {"vendor_id": "V1", "name": "The Willow", "category": "Venue"},
         "V2": {"vendor_id": "V2", "name": "Clayton House", "category": "Venue"},
         "V3": {"vendor_id": "V3", "name": "Gainey Ranch", "category": "Venue"},
         "V4": {"vendor_id": "V4", "name": "Oak Hall", "category": "Venue"},
         "P1": {"vendor_id": "P1", "name": "A Photographer", "category": "Photographer"}}
BASE = {"id": 7, "first_name": "Sam", "Wedding_Location_Updated": ["Texas"], "Wedding_Guest_Count": 120,
        "Wedding_Budget": 40000, "favorited_vendors": ["V1", "P1", "V2", "V3", "V4"]}


def _setup(monkeypatch, user=None, paid=True, notes=None, chats=None):
    u = dict(BASE, **(user or {}))
    monkeypatch.setattr(appmod, "_auth", lambda a: ("tok", u))
    monkeypatch.setattr(xano, "has_paid_access", lambda x: paid)
    monkeypatch.setattr(xano, "cached_vendor_card", lambda v, stats=None: CARDS.get(v))
    monkeypatch.setattr(xano, "list_chats", lambda uid: chats if chats is not None else [])
    monkeypatch.setattr(appmod, "_memory_row", lambda uid: {"notes": notes or []})
    called = []
    monkeypatch.setattr(appmod._POOL, "submit", lambda *a, **k: called.append(a))   # nothing may log a model run
    return called


def _get():
    return TestClient(appmod.app).get("/rec/pickup", headers={"Authorization": "Bearer x"})


def test_flag_off_is_404_like_origin_main(monkeypatch):
    monkeypatch.setattr(config, "PICKUP", False)
    _setup(monkeypatch)
    r = _get()
    assert r.status_code == 404
    import os, pathlib, subprocess, sys
    env = {k: v for k, v in os.environ.items() if k != "REC_PICKUP"}
    out = subprocess.run([sys.executable, "-c", "import config; print(config.PICKUP)"], env=env, capture_output=True,
                         text=True, cwd=str(pathlib.Path(__file__).resolve().parent.parent))
    assert out.stdout.strip() == "False", "REC_PICKUP must default off"
    # no other route changed: a route list difference would show up as a new path only
    paths = {getattr(x, "path", "") for x in appmod.app.routes}
    assert "/rec/pickup" in paths and "/rec/status" in paths


def test_free_couple_is_404_even_when_on(monkeypatch):
    monkeypatch.setattr(config, "PICKUP", True)
    _setup(monkeypatch, paid=False)
    assert _get().status_code == 404


def test_full_payload_newest_saved_first_venues_only_three_names(monkeypatch):
    monkeypatch.setattr(config, "PICKUP", True)
    _setup(monkeypatch, chats=[{"id": 9, "title": "Scottsdale"}, {"id": 8, "title": "older"}])
    d = _get().json()
    assert d["place"] == "Texas" and d["guests"] == 120 and d["budget"] == 40000
    assert d["saved"] == {"count": 4, "names": ["Oak Hall", "Gainey Ranch", "Clayton House"]}   # photographer excluded
    assert d["last_chat"] == {"id": 9, "title": "Scottsdale"}
    assert d["search"] == {"id": "venues_near", "label": "Venues in Texas for 120 guests",
                           "text": "Show me venues in Texas for 120 guests"}


def test_missing_fields_are_left_out_never_zero(monkeypatch):
    monkeypatch.setattr(config, "PICKUP", True)
    _setup(monkeypatch, user={"Wedding_Location_Updated": [], "Wedding_Guest_Count": 0, "Wedding_Budget": None,
                              "favorited_vendors": []})
    assert _get().json() == {}
    _setup(monkeypatch, user={"Wedding_Budget": "", "favorited_vendors": ["P1"]})
    d = _get().json()
    assert "budget" not in d and "saved" not in d and "last_chat" not in d
    assert d["search"]["text"] == "Show me venues in Texas for 120 guests"
    _setup(monkeypatch, user={"Wedding_Location_Updated": ["International"]})
    d = _get().json()
    assert "place" not in d and d["search"]["text"] == "Show me venues for 120 guests"


def test_untitled_chat_is_skipped_and_area_answer_wins(monkeypatch):
    monkeypatch.setattr(config, "PICKUP", True)
    notes = [{"kind": "pref", "key": "area", "values": ["Dallas, Texas"], "note": "Wants to stay near: Dallas, Texas"}]
    _setup(monkeypatch, notes=notes, chats=[{"id": 5, "title": ""}, {"id": 4, "title": "Dallas picks"}])
    d = _get().json()
    assert d["place"] == "Dallas, Texas" and d["last_chat"]["id"] == 4


def test_notes_and_free_text_never_appear(monkeypatch):
    monkeypatch.setattr(config, "PICKUP", True)
    notes = [{"kind": "model", "note": "SECRET-NOTE they want a barn"},
             {"kind": "pref", "key": "style", "values": ["rustic"], "note": "Style: Rustic"}]
    _setup(monkeypatch, user={"favorited_vendors": ["V1"]}, notes=notes)
    body = _get().text
    assert "SECRET-NOTE" not in body and "barn" not in body and "Rustic" not in body
    assert set(_get().json()) <= {"place", "guests", "budget", "saved", "last_chat", "search"}


def test_no_model_call_and_no_usage_row(monkeypatch):
    monkeypatch.setattr(config, "PICKUP", True)
    called = _setup(monkeypatch)
    monkeypatch.setattr(appmod, "_run_guarded", lambda *a, **k: (_ for _ in ()).throw(AssertionError("model call")))
    assert _get().status_code == 200
    assert called == []


def test_bad_card_read_does_not_break(monkeypatch):
    monkeypatch.setattr(config, "PICKUP", True)
    _setup(monkeypatch)
    def boom(v, stats=None):
        raise RuntimeError("x")
    monkeypatch.setattr(xano, "cached_vendor_card", boom)
    d = _get().json()
    assert "saved" not in d and d["guests"] == 120


def test_templates_are_a_fixed_allow_list():
    assert set(pickup.ASK_TEMPLATES) == {"venues_near"}
    assert pickup.search_question("", 0) is None
