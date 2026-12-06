"""REC_FREE_STILL_BUDGET (owner 2026-12-05): a free photo-first couple who asks "What should we still budget for?" gets the
categories they have not booked, in words with no figure, THEN the upgrade card. No network, no model."""
import json
import pathlib
import re
import sys

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent))
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
import pytest  # noqa: E402

import app  # noqa: E402
import config  # noqa: E402
import free_mode  # noqa: E402
import photo_first as pf  # noqa: E402
import upsell  # noqa: E402
import xano  # noqa: E402
from test_photo_first import answer  # noqa: E402

ASK = "What should we still budget for?"
MODEL_TEXT = "Plan for photography, music and flowers. A typical wedding here is about $37,400, around 40% for the venue."
STATUS = {"type": "budget_status", "by_category": [{"category": "Venue", "added": 12000}, {"category": "Photography", "added": 3000},
                                                   {"category": "Flowers", "added": 0}]}
MONEY = re.compile(r"[$€£]|\d")


def free_out(widgets=None, text=MODEL_TEXT):
    res = free_mode.sanitize_result(answer(cards=[], text=text, widgets=widgets or [], paid=False, has_access=False,
                                           price_locked=True))
    return dict(res, upsell_prompt=upsell.prompt())


def run(out, asked, level="free", flag=True, monkeypatch=None):
    monkeypatch.setattr(config, "FREE_STILL_BUDGET", flag)
    return pf.apply(out, level, {}, asked=asked)


def test_flag_default_is_off():
    assert config.FREE_STILL_BUDGET is False


def test_flag_off_is_identical_to_today(monkeypatch):
    out = free_out([STATUS])
    off = run(out, ASK, flag=False, monkeypatch=monkeypatch)
    today = pf.apply(out, "free", {})
    assert json.dumps(off, sort_keys=True, default=str) == json.dumps(today, sort_keys=True, default=str)
    assert off["text"] == pf.UPGRADE_LINE and off["upsell_prompt"]["cta"] == "See plans"


def test_flag_on_free_nothing_known_answers_then_upgrade_card(monkeypatch):
    got = run(free_out(), ASK, monkeypatch=monkeypatch)
    assert got["text"] == "Still to budget for: venue, catering, photography, entertainment, flowers, planner, attire."
    assert not MONEY.search(got["text"]) and not pf._BANNED.search(got["text"]) and pf._free_safe(got["text"])
    assert got["upsell_prompt"]["cta"] == "See plans"
    assert got["widgets"] == []                       # the figures widget is still held back (T0-53)
    assert got["photo_first"] is True


def test_flag_on_booked_categories_are_left_out(monkeypatch):
    got = run(free_out([STATUS]), ASK, monkeypatch=monkeypatch)
    assert got["text"] == "Still to budget for: catering, entertainment, flowers, planner, attire."
    assert "venue" not in got["text"] and "photography" not in got["text"]
    assert got["upsell_prompt"]["cta"] == "See plans" and got["widgets"] == []


def test_flag_on_everything_booked(monkeypatch):
    rows = [{"category": c, "added": 1} for c in ("Venue", "Food and Beverage", "Photography", "Entertainment", "Flowers",
                                                   "Wedding Planner", "Attire")]
    got = run(free_out([{"type": "budget_status", "by_category": rows}]), ASK, monkeypatch=monkeypatch)
    assert got["text"] == pf.STILL_NONE and not MONEY.search(got["text"])


def test_flag_on_member_unchanged(monkeypatch):
    out = answer(cards=[], text="You still have photography and music to add.", widgets=[STATUS], paid=True, has_access=True)
    on = run(out, ASK, level="full", monkeypatch=monkeypatch)
    off = run(out, ASK, level="full", flag=False, monkeypatch=monkeypatch)
    assert json.dumps(on, sort_keys=True, default=str) == json.dumps(off, sort_keys=True, default=str)
    assert "Still to budget for" not in on["text"]


def test_flag_on_other_free_price_question_unchanged(monkeypatch):
    out = free_out(text="The Plaza starts around $9,000 for the rental.")
    on = run(out, "How much is The Plaza?", monkeypatch=monkeypatch)
    off = run(out, "How much is The Plaza?", flag=False, monkeypatch=monkeypatch)
    assert on["text"] == pf.UPGRADE_LINE == off["text"]
    assert json.dumps(on, sort_keys=True, default=str) == json.dumps(off, sort_keys=True, default=str)


def test_flag_on_cards_present_unchanged(monkeypatch):
    out = answer(text="Here are some.", paid=False, has_access=False, price_locked=True)
    on = run(out, ASK, monkeypatch=monkeypatch)
    assert not on["text"].startswith("Still to budget")


def test_reopened_turn_uses_last_user(monkeypatch):
    monkeypatch.setattr(config, "FREE_STILL_BUDGET", True)
    got = pf.apply(dict(free_out([STATUS]), last_user=ASK, pf_stored=True), "free", {}, reopened=True)
    assert got["text"].startswith("Still to budget for:") and got["upsell_prompt"]


def test_planted_bad_dollar_figure_is_caught_by_the_free_guard(monkeypatch):
    """Canary: if the built answer ever carried a figure, the guard falls back to the upgrade line, never shows it."""
    monkeypatch.setattr(pf, "_STILL_ORDER", (("photography $5,000", r"photo"), ("flowers", r"flower")))
    assert pf.still_budget_line([]) == pf.UPGRADE_LINE
    monkeypatch.setattr(pf, "_STILL_ORDER", (("the best florist", r"flori"),))
    assert pf.still_budget_line([]) == pf.UPGRADE_LINE      # price-as-quality word
    monkeypatch.setattr(pf, "_STILL_ORDER", (("photography", r"photo"), ("budget range", r"x")))
    assert pf.still_budget_line([]) == pf.UPGRADE_LINE      # price talk without a figure


def test_through_app_pf_passes_the_typed_question(monkeypatch):
    monkeypatch.setattr(config, "PHOTO_FIRST", True)
    monkeypatch.setattr(config, "FREE_STILL_BUDGET", True)
    monkeypatch.setattr(pf, "on", lambda user=None: True)
    monkeypatch.setattr(xano, "profile_of", lambda u: {})
    got = app._pf(free_out([STATUS]), {"id": 1}, asked=ASK)
    assert got["text"] == "Still to budget for: catering, entertainment, flowers, planner, attire."
    assert got["upsell_prompt"]["cta"] == "See plans"
    other = app._pf(free_out([STATUS]), {"id": 1}, asked="How much is The Plaza?")
    assert other["text"] == pf.UPGRADE_LINE


@pytest.mark.parametrize("q,hit", [(ASK, True), ("what else should we budget for", True), ("What's left to budget?", True),
                                   ("How much is The Plaza?", False), ("What should we budget for photography and what is "
                                    "the usual price range for a wedding in Texas this year?", False), ("", False)])
def test_ask_matcher(q, hit):
    assert pf.still_budget_ask(q) is hit
