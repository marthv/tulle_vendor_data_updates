"""Fit verdicts (owner 2026-11-28, team staging feedback): "Tell me about <venue> and whether it fits my wedding" was
answered "Bowery Hotel looks like a workable fit for 100 guests" even for free couples who can't see cost - a
recommendation with nothing checked against their budget. Free answers now say what was checked (guest count,
spaces) and never carry a bare fit verdict; members with pricing may still say fit with the budget reason.
No network, no model: xano and the model are faked (fixtures from test_free_mode)."""
import re

import pytest

from test_free_mode import _mods, api, free_on  # noqa: F401  (pytest fixtures)

ASK = "Tell me about The Bowery Hotel and whether it fits my wedding"
BARE_FIT = re.compile(r"\b(?:workable|good|great|perfect|ideal|solid|strong|right) (?:fit|choice|match)\b"
                      r"|\blooks like a\b[^.]{0,20}\bfit\b", re.I)
MODEL_TEXT = ("The Bowery Hotel looks like a workable fit for 100 guests. Fits 100 guests: the Terrace seats up to 115 "
              "and the 2nd Floor Event Space up to 200 (125-guest minimum). It's a great choice for a city wedding.")


def _fake_run(st, text, reason):
    def run(token, user, access, messages, **kw):
        st["details"].append(kw.get("detail"))
        return ({"text": text,
                 "cards": [{"vendor_id": "V1", "name": "The Bowery Hotel", "reason": reason, "max_capacity_seated": 200}],
                 "more_cards": [], "chips": ["Rooftop venues"]},
                {"model": "m", "input_tokens": 1, "cache_read_tokens": 0, "cache_write_tokens": 0,
                 "output_tokens": 1, "tool_calls": 0, "latency_ms": 1})
    return run


def test_free_couple_venue_fit_question_no_bare_fit_claim(api, monkeypatch):  # noqa: F811
    agent = _mods()[0]
    monkeypatch.setattr(agent, "run", _fake_run(api, MODEL_TEXT, "Great fit for 100 guests"))
    r = api["c"].post("/rec/refine", json={"chat_id": 9, "message": ASK})
    assert r.status_code == 200, r.text
    j = r.json()
    assert api["details"][-1] == "free" and j["price_locked"] is True
    assert not BARE_FIT.search(j["text"]), j["text"]
    assert not BARE_FIT.search(j["cards"][0]["reason"]), j["cards"][0]["reason"]
    assert "100 guests" in j["text"] and "seats up to 115" in j["text"]      # the guest-count basis survives
    assert "pdf" in j["text"].lower()
    assert not re.search(r"[$]\s?\d|\d\s?[kK]\b", j["text"])                   # free_mode guarantees intact


def test_member_with_budget_may_say_fit_with_the_budget_reason(api, monkeypatch):  # noqa: F811
    agent = _mods()[0]
    api["beta"] = api["access"] = True
    text = ("The Bowery Hotel is a good fit: it fits 100 guests and your budget, about $36,000 all-in for 100 guests "
            "before tax and gratuity (its PDF).")
    monkeypatch.setattr(agent, "run", _fake_run(api, text, "Good fit: about $36,000 all-in"))
    r = api["c"].post("/rec/refine", json={"chat_id": 9, "message": ASK})
    assert r.status_code == 200, r.text
    j = r.json()
    assert api["details"][-1] == "full" and not j.get("price_locked")
    assert j["text"] == text                                                   # members' answers untouched


def test_prompts_ask_for_the_checked_basis_not_a_verdict():
    agent, _, _, fm, _, _ = _mods()
    assert fm.FIT_RULE in fm.RULES and "pricing PDF" in fm.FIT_RULE and "Fits 100 guests" in fm.FIT_RULE
    assert "unless the context says BUDGET FIT" in fm.FIT_RULE          # the live budget-fit test keeps its verdicts
    sp = agent.system_prompt(False)
    assert agent.FIT_RULE in sp and "FIT VERDICTS" in sp and "unless you checked it against the couple's budget" in sp


def test_soften_fit_rewords_verdicts_only():
    fm = _mods()[3]
    assert fm.soften_fit("Bowery Hotel looks like a workable fit for 100 guests.") ==         ("Bowery Hotel is worth a look for 100 guests.", 1)
    assert fm.soften_fit("Great fit for 100 guests")[0] == "Worth a look for 100 guests"
    assert fm.soften_fit("It's a fit.")[0] == "It's worth a look."
    assert fm.soften_fit("It’s a great fit.")[0] == "It’s worth a look."
    assert fm.soften_fit("A good fit for a city wedding.")[0] == "Worth a look for a city wedding."
    assert fm.soften_fit("Seats 200. A good fit for a city wedding.")[0] == "Seats 200. Worth a look for a city wedding."
    assert fm.soften_fit("It is a great choice for your wedding.")[0] == "It is worth a look for your wedding."
    assert fm.soften_fit("It would be a really good fit for you.")[0] == "It would be worth a look for you."
    assert fm.soften_fit("Looks like a solid fit.")[0] == "Is worth a look."


KEEP = ["Fits 100 guests: the Terrace seats up to 115.", "Seats 200, so your 150 guests fit comfortably.",
        "Venues that fit your style.", "A good option nearby.",
        "The best choice is to book early.", "In the end the real choice is yours.",
        "The right choice of caterer matters here.", "It is the best choice of the three for a rooftop.",
        "It is not a good fit because it seats 80.", "It isn't a good fit for 150 guests: it seats 120.",
        "It wouldn't be a fit for 200 guests.", "It's not a great fit for a barn wedding.",
        "It doesn't look like a fit for 200 guests."]


@pytest.mark.parametrize("keep", KEEP)
def test_soften_fit_leaves_facts_negatives_and_generic_choice_alone(keep):
    assert _mods()[3].soften_fit(keep) == (keep, 0), keep


def test_budget_fit_answers_keep_fit_with_the_budget_reason():
    fm = _mods()[3]
    text = "The Bowery Hotel is a good fit and in your budget. Open its pricing PDF for the line items."
    assert fm.sanitize_text(text, allow_verdicts=True)[0] == text            # REC_FREE_BUDGET_FIT ran: untouched
    assert "good fit" not in fm.sanitize_text(text)[0]                        # no budget check: reworded


def test_budget_fit_exemption_is_per_sentence():
    fm = _mods()[3]
    text = ("The Bowery Hotel is a good fit and in your budget. The Ludlow is a great fit for 100 guests. "
            "Open its pricing PDF for the line items.")
    out = fm.sanitize_text(text, allow_verdicts=True)[0]
    assert "The Bowery Hotel is a good fit and in your budget." in out        # carries the code's verdict: kept
    assert "The Ludlow is worth a look for 100 guests." in out                  # no verdict for this venue: softened


def test_leading_interjection_before_verdict():
    fm = _mods()[3]
    assert fm.soften_fit("Honestly, a great fit for 100 guests.")[0] == "Honestly, worth a look for 100 guests."
    assert fm.soften_fit("Seats 200. Overall, a solid fit.")[0] == "Seats 200. Overall, worth a look."
    assert fm.soften_fit("Frankly a perfect fit.")[0] == "Frankly worth a look."
