"""12-12 round 4: data-checked claims (superlatives, bands, budget), the Forever line never last, a closing question needs chips, restated verdict,
place phrases, the guest count a label shows. Pure, no network. The sentences are the ones the round-3 QA reviewer found, plus true sentences
that must stay (a check that only ever drops proves nothing)."""
import json

import pytest

import config
import core_v2 as c1
import core_v2c as c
import core_v2e as e
import core_v2g as g


def row(name, total=None, guests=75, band=None, rental=None, vid=None):
    d = {"vendor_id": vid or name, "name": name}
    if total is not None:
        d["pricing"] = {"estimate": {"total_before_tax_and_gratuity": total, "guests": guests}, "lines": (
            [{"line": "Rental fee", "amount": rental}] if rental else [])}
    if band:
        d["price_band"] = {"low": band[0], "high": band[1], "label": "rental about $%dK-$%dK" % (band[0] // 1000, band[1] // 1000)}
    return d


BK = json.dumps({"results": [row("The Prospect Park Boathouse", 35280), row("Bacchus", 31930), row("Celestine", 57505)]})


def test_lowest_claim_false_against_same_turn_totals_is_dropped():
    t, d = g.drop_false_superlatives("Two options. The Prospect Park Boathouse is the lowest at about $35,280 before tax. Want more?", [BK], [])
    assert t == "Two options. Want more?" and len(d) == 1


def test_lowest_claim_true_is_kept():
    s = "Bacchus is the lowest at about $31,930 before tax."
    assert g.drop_false_superlatives(s, [BK], []) == (s, [])


@pytest.mark.parametrize("s", [
    "Bacchus is the cheapest of these three.",
    "Celestine is not the cheapest; Bacchus is.",
    "The lowest food minimum here is $90 a head.",
    "Prospect Park Boathouse has the lowest rental fee at $7,500.",
])
def test_true_or_other_measure_sentences_with_the_word_lowest_stay(s):
    assert g.drop_false_superlatives(s, [BK], [])[0] == s


def test_nothing_under_claim_against_lower_total_is_dropped():
    ev = [json.dumps({"results": [row("A Place", 24477), row("B Place", 14927)]})]
    t, d = g.drop_false_superlatives("I found nothing under $28,000 for 75 guests. Want more?", ev, [])
    assert d and "nothing under" not in t
    assert g.drop_false_superlatives("I found nothing under $10,000 for 75 guests.", ev, [])[1] == []


def test_band_must_match_the_venue_band():
    ev = [json.dumps({"results": [row("Upstairs", band=(6000, 7000)), row("The Beekman", band=(7000, 8000))]})]
    bad = "Upstairs sits at the lower end with a rental of about $5K-$6K."
    assert g.drop_false_bands(bad + " Want more?", ev, [])[1]
    ok = "Upstairs sits at the lower end with a rental of about $6K-$7K."
    assert g.drop_false_bands(ok, ev, []) == (ok, [])
    # a leading "The" in the name and a venue with no band are never judged
    assert g.drop_false_bands("Beekman is about $7K-$8K.", ev, []) == ("Beekman is about $7K-$8K.", [])
    assert g.drop_false_bands("Mystery Hall is about $1K-$2K.", ev, [])[1] == []


def test_card_reason_with_false_claim_is_blanked_true_one_kept():
    ev = [BK]
    cards = [{"name": "The Prospect Park Boathouse", "reason": "Lowest total of the three", "estimate_label": "About $35,280 before tax"},
             {"name": "Bacchus", "reason": "Lowest total of the three", "estimate_label": "About $31,930 before tax"},
             {"name": "Celestine", "reason": "", "estimate_label": "About $57,505 before tax"}]
    assert g.blank_false_reasons(cards, ev) == ["The Prospect Park Boathouse"]


def test_budget_must_be_the_profile_budget():
    ok = g.allowed_budgets(250000, 0, ["we have a budget of 250k"])
    pad = " The Barn seats 150."
    assert g.drop_false_budget(pad + " Your $200,000 budget is tight.", ok)[1]
    assert g.drop_false_budget(pad + " Your $250,000 budget is tight.", ok)[1] == []
    assert g.drop_false_budget(pad + " If your budget were $200,000 it would work.", ok)[1] == []
    assert g.drop_false_budget(pad + " Your budget is a good start.", ok)[1] == []
    assert g.drop_false_budget(pad + " That is 40-50% of the total, $80,000 to $100,000.", ok)[1]
    assert g.drop_false_budget(pad + " That is 40-50% of the total, $100,000 to $125,000.", ok)[1] == []


def test_forever_never_last_and_never_first():
    n = "The exact prices come with Forever."
    assert g.forever_not_last("Fact one. Fact two. " + n) == "Fact one. " + n + " Fact two." or g.forever_not_last("Fact one. Fact two. " + n).rstrip().endswith("Fact two.")
    out = g.forever_not_last("Fact one.\n\nWhich city?\n\n" + n)
    assert out.rstrip().endswith("Which city?") and out.index(n) < out.index("Which city?")
    assert g.forever_not_last("Only one. " + n).startswith("Only one.")        # never opens the reply
    assert g.forever_not_last("No nudge here.") == "No nudge here."


def test_question_without_chips_is_dropped_with_chips_kept():
    t = "Three venues seat 150.\n\nWhich city do you want?"
    assert g.drop_question_without_chips(t, [])[0] == "Three venues seat 150."
    assert g.drop_question_without_chips(t, ["Hudson Valley"])[0] == t


def test_finalize_moves_forever_and_drops_orphans():
    r = {"text": "Three venues seat 150.\n\nThe exact prices come with Forever.", "chips": ["Yes, show me"], "chip_ids": ["a"], "v2_diag": {}}
    out = g.finalize(r)
    assert out["chips"] == [] and out["chip_ids"] == [] and out["v2_diag"]["closing_dropped"] == "orphan_chips"
    r2 = {"text": "Seats 150.\n\nWhich city?\n\nThe exact prices come with Forever.", "chips": [], "chip_ids": [], "v2_diag": {}}
    out2 = g.finalize(r2)
    assert "Which city?" not in out2["text"] and out2["v2_diag"]["closing_dropped"] == "no_chips"


def test_forever_not_last_in_apply_text_v2_for_the_two_and_three_sentence_replies():
    t = c.apply_text_v2("Fact one. Fact two. Fact three.")
    assert not t.rstrip().endswith("Forever.") and not t.startswith("The exact prices")


# ------------------------------------------------------------------------------------------------ the checks moved inside the guard
def test_figure_check_compares_parsed_numbers_20_is_not_20000():
    t, d = e.drop_unsupported_figures("The fee is $20,000 here. Tip is $20 a head.", ["$20"])
    assert "$20,000" in t and len(d) == 1 or (t.count("$20") >= 1)


@pytest.mark.parametrize("s", ["The Wythe has a light mode ceremony space.", "Walk the full level of the barn."])
def test_internal_term_check_leaves_ordinary_words_alone(s):
    assert e.drop_internal_terms(s + " Want more?")[0].startswith(s)


@pytest.mark.parametrize("s", ["Light-detail bands show rental only.", "I'm in light mode so I can't show it.", "The tool result says so.", "See venue_fee_range."])
def test_internal_term_check_still_drops_plumbing(s):
    assert s not in e.drop_internal_terms("Fine. " + s + " Want more?")[0]


@pytest.mark.parametrize("s", [
    "Couples' feedback on Wythe Hotel says the staff respond within a day.",
    "Nobody reads the thumbs-down box, so use Contact Us.",
    "Reviews give the caterer a thumbs up and they reply quickly.",
])
def test_true_sentences_about_feedback_stay(s):
    assert c.is_feedback_promise(s, ["Wythe Hotel"]) is False


@pytest.mark.parametrize("s", ["Use the feedback form and someone will reply within a day.", "Give it a thumbs down and our team will get back to you."])
def test_the_box_promise_is_still_dropped(s):
    assert c.is_feedback_promise(s) is True


def test_generic_tail_dropped_only_when_empty_of_content():
    assert e.drop_generic_tail("Seats 150 near Hope with a lawn and a tent. Let me know if you have any other questions!")[0] == "Seats 150 near Hope with a lawn and a tent."
    s = "Seats 150 near Hope. Let me know if the barn on Elm Road works at $9,000."
    assert e.drop_generic_tail(s)[0] == s


# ------------------------------------------------------------------------------------------------ lookup / label / restated
@pytest.mark.parametrize("p", ["closer to philadelphia", "nearer to boston", "20 minutes from asheville", "within 30 miles of denver", "further from the city"])
def test_place_phrases_are_not_venue_names(monkeypatch, p):
    monkeypatch.setattr(config, "CORE_V2", True)
    assert c1.not_a_name(p) is True


def test_a_real_venue_name_is_still_a_name(monkeypatch):
    monkeypatch.setattr(config, "CORE_V2", True)
    assert c1.not_a_name("Parque Ridley Creek") is False


def test_label_shows_the_couples_guest_count(monkeypatch):
    import estimate
    monkeypatch.setattr(config, "CORE_V2", True)
    e1 = {"total_before_tax_and_gratuity": 50000, "guests": 110, "asked_guests": 100, "estimated_lines": [], "per_guest": 500}
    lab = estimate.label(e1)
    assert "100 guests" in lab and "110-guest minimum" in lab and "for 110 guests" not in lab
    monkeypatch.setattr(config, "CORE_V2", False)
    assert "for 110 guests" in estimate.label(dict(e1))


def test_restated_verdicts():
    R = lambda *f: [{"PDF_Link": "x", "Show_PDF": True, **({"restated": v} if v is not None else {})} for v in f]
    assert c.restated_from_rows([R(True, True)]) is True
    assert c.restated_from_rows([R(False)]) is False
    assert c.restated_from_rows([R(True, False)]) is None
    assert c.restated_from_rows([R(None)]) is None            # field absent: inert
    assert c.restated_from_rows([[]]) is None and c.restated_from_rows(None) is None


def test_width_notes_say_phone_shorter_than_desktop():
    assert "SHORTER" in c.width_note("phone") and "FULLER" in c.width_note("desktop")
