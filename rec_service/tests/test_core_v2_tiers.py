"""12-12 round 2, item 4: no-access, light and full-member couples with accounts built from real entitlement fields (no access = neither
forever_access_purchased nor a date_until_access in the future; light = an active plan; full = Forever). Deterministic: a fake model writes the
sentences the reviewer saw; the checks must remove them. No network, no model."""
import datetime as dt
import json
import types

import pytest

import config
from test_repeats_and_filters import world, present, venue  # noqa: F401
from test_core_v2d import _drive_run

NOW = dt.datetime.now(dt.timezone.utc)
NO_ACCESS = {"id": 11, "forever_access_purchased": False, "date_until_access": None, "Wedding_Location_Updated": ["Texas"], "Wedding_Guest_Count": 100}
LIGHT = dict(NO_ACCESS, id=12, date_until_access=(NOW + dt.timedelta(days=20)).isoformat())
FULL = dict(NO_ACCESS, id=13, forever_access_purchased=True)

LEAKY = ("Here are three picks near you. Light-detail bands show rental only, not the total. At the Forever level I can't show exact totals. "
         "Open its pricing PDF now, since your plan includes every PDF. The exact prices for these come with Forever.\n\nWant to see only barns?")


def _text(monkeypatch, user, detail, access):
    res, ctx, called = _drive_run(monkeypatch, True, {"message": LEAKY, "chips": ["Yes, only barns"]}, detail=detail, user=user, access=access, ask="Show me venues in Texas",
                                  run_kw={"price_question": False})
    return res["text"]


@pytest.mark.parametrize("name,user,detail,access", [("no_access_free", NO_ACCESS, "free", False), ("no_access_light_mode", NO_ACCESS, "light", False),
                                                      ("light_member", LIGHT, "light", True)])
def test_internal_terms_never_reach_a_couple_on_a_lower_tier(monkeypatch, name, user, detail, access):
    t = _text(monkeypatch, user, detail, access)
    for bad in ("Light-detail", "Forever level", "bands show"):
        assert bad not in t, (name, t)
    assert t.rstrip().endswith("?") and "Want to see only barns?" in t


@pytest.mark.parametrize("name,user,detail,access", [("no_access_free", NO_ACCESS, "free", False), ("no_access_light_mode", NO_ACCESS, "light", False)])
def test_a_no_access_couple_is_never_told_their_plan_includes_every_pdf(monkeypatch, name, user, detail, access):
    assert "your plan includes" not in _text(monkeypatch, user, detail, access)


def test_a_member_may_be_told_their_plan_includes_the_pdf(monkeypatch):
    t = _text(monkeypatch, LIGHT, "light", True)
    assert "your plan includes every PDF" in t           # true for them: kept


def test_the_forever_upsell_line_appears_once_and_the_reply_still_ends_on_its_question():
    import core_v2c as c
    import upsell
    t = c.apply_text_v2("The Barn seats 150 and has a lawn. Open the PDF on each card.\n\nWant to see only barns?")
    assert t.count(upsell.NUDGE) == 1 and t.rstrip().endswith("Want to see only barns?")
    again = c.apply_text_v2(t)
    assert again.count(upsell.NUDGE) == 1 and again.rstrip().endswith("Want to see only barns?")


@pytest.mark.parametrize("detail,access", [("light", True), ("free", False)])
def test_exact_vendor_prices_never_reach_a_lower_tier(world, monkeypatch, detail, access):
    """The model is told no figures at these tiers; a figure it invents anyway is bounced once and, if repeated, dropped."""
    import agent
    monkeypatch.setattr(config, "CORE_V2", True)
    world["venues"] = [venue("V1", "The Barn")]
    bad = "The Barn comes to $38,411 before tax. Want to see only barns?"
    script = [("search_venues", {"states": ["New York"]}), present(["V1"], bad), present(["V1"], bad)]
    res, usage = world["run"](script, ask="how much is the barn", detail=detail)
    assert "$38,411" not in res["text"] and "38,411" not in json.dumps(res["cards"])
