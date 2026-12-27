"""Spec 2026-12-27 once-they-arrive, bar 4: venue before the budget caveat is an instruction to the model only, for
members. No sentence is ever moved by code."""
import json

import config
from test_free_mode import _run_free

SCRIPT = [("present_recommendations", {"message": "m", "vendor_ids": [], "reasons": [], "chips": []})]
LINE = "IF NOTHING FITS THEIR BUDGET"


def test_members_are_told_venue_first_and_nobody_else(monkeypatch):
    for on in (False, True):
        monkeypatch.setattr(config, "ANSWER_VENUE_FIRST", on)
        for detail in ("full", "light", "free"):
            _, cap = _run_free(monkeypatch, SCRIPT, detail=detail)
            assert (LINE in json.dumps(cap["messages"])) is (on and detail == "full")


def test_the_answer_text_is_never_rearranged(monkeypatch):
    monkeypatch.setattr(config, "ANSWER_VENUE_FIRST", True)
    text = "Nothing fits under $12,000 for 100 guests. The closest is Copper Lantern Barn in St. Louis."
    res, _ = _run_free(monkeypatch, [("search_venues", {"states": ["New York"]}), ("present_recommendations",
                                      {"message": text, "vendor_ids": ["V1"], "reasons": ["r"], "chips": []})],
                       detail="full")
    assert "in St. Louis" in res["text"] and res["text"].index("Nothing fits") < res["text"].index("The closest")
