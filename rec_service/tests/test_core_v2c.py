"""REC_CORE_V2 finish round (2026-12-12): chips answer the closing question, chip-vs-typed telemetry, screen width, site help,
international PDFs, and the five known V2 defects. No network, no model."""
import json
import types

import pytest

import config
import core_v2
import core_v2c as c


# ------------------------------------------------------------------ 1. chips answer the closing question
@pytest.mark.parametrize("q,kind", [
    ("Do you have a guest count in mind?", "guests"),
    ("How many guests are you expecting?", "guests"),
    ("What's your budget?", "budget"),
    ("Which city or area do you want to be closest to?", "area"),
    ("What month are you thinking of?", "date"),
    ("Want to see what 80 guests would cost at these two?", "yesno"),
    ("Want the cost breakdown, or similar venues nearby?", "yesno"),
    ("Which part of the site would you like me to walk you through?", "open"),
])
def test_question_kind(q, kind):
    got = c.question_kind(q)
    assert got in ("yesno", "choice") if kind == "yesno" else got == kind


def test_the_example_from_the_brief_guest_count():
    text = "The Boathouse comes to about $35,280 before tax and gratuity.\n\nDo you have a guest count in mind?"
    chips, ids = c.chips_for_question(text, ["What will our wedding cost?", "Compare these venues", "Open Cost tools"])
    assert chips == [] and ids == []                          # none of the model's chips is a head count, and nothing is made up (round 2)


def test_model_chips_that_do_not_answer_are_dropped():
    text = "Here are three picks.\n\nDo you have a guest count in mind?"
    chips, _ = c.chips_for_question(text, ["About 120", "Compare these venues", "Closest to a particular area"])
    assert chips[0] == "About 120" and "Compare these venues" not in chips and "Closest to a particular area" not in chips


def test_yesno_keeps_the_step_chip_first_and_drops_unrelated_ones():
    steps = [{"id": "season", "chip": "Show the lowest-season total"}]
    text = "At the Boathouse a November to March Saturday is about $1,700 less. Want to see the lowest-season total?"
    chips, ids = c.chips_for_question(text, ["What will our wedding cost?", "Show the lowest-season total", "Open Cost tools"], steps=steps)
    assert chips == ["Show the lowest-season total"] and ids == ["step:season"]


def test_yesno_with_no_valid_chip_gets_none():
    chips, ids = c.chips_for_question("Want me to look at photographers next?", ["Closest to a particular area"])
    assert chips == [] and ids == []


def test_unrelated_chip_that_only_shares_one_word_is_dropped():
    q = "Want to see Florida venues that fit your budget at 100 guests?"
    assert c.answers_question("Find venues within my budget", q)
    assert not c.answers_question("Split our budget by category", q)
    assert not c.answers_question("Open Cost tools", q)


def test_no_chip_repeats_a_step_already_taken():
    hist = [{"role": "assistant", "chips": ["Compare these venues"]}]
    chips, _ = c.chips_for_question("Want to compare these two side by side?", ["Compare these venues", "Compare the two side by side"], history=hist)
    assert "Compare these venues" not in chips
    chips, _ = c.chips_for_question("Want to compare these two side by side?", ["Compare these venues"], covered={"compare"})
    assert chips == []                                      # the comparison is already on screen: no chip, none made up


def test_known_guest_count_means_no_guest_chips():
    chips, _ = c.chips_for_question("How many guests are you expecting?", ["About 100"], profile_guests=120)
    assert chips == []


def test_area_question_keeps_only_places():
    opts = ["Near Dallas", "Near Austin"]
    chips, ids = c.chips_for_question("Which city or area do you want to be closest to?", ["Compare these venues", "Near Dallas", "In June"], area_labels=opts)
    assert chips == ["Near Dallas"] and ids == ["model"]
    assert c.chips_for_question("Which city or area do you want to be closest to?", ["Compare these venues"], area_labels=opts) == ([], [])


def test_reply_without_a_question_keeps_its_chips_untouched():
    assert c.chips_for_question("Here is the answer.", ["a", "b"]) == (["a", "b"], ["model", "model"])


def test_budget_chips_need_a_figure_or_not_sure():
    q = "What's your budget?"
    assert c.answers_question("Around $40,000", q) and c.answers_question("Not sure yet", q)
    assert not c.answers_question("Compare these venues", q)


def test_ensure_question_appends_the_servers_step_only_when_missing():
    steps = [{"id": "breakdown", "chip": "Cost breakdown for The Prospect Park Boathouse"}]
    t = c.ensure_question("The Prospect Park Boathouse comes to about $35,280.", steps)
    assert t.endswith("Want the line-by-line cost for The Prospect Park Boathouse?")
    assert c.ensure_question("It comes to about $35,280.", steps) == "It comes to about $35,280."     # a venue the reply never names (5540)
    assert c.ensure_question("It comes to about $35,280.", steps, known=["The Prospect Park Boathouse"]).endswith("Boathouse?")
    assert c.ensure_question("Anything you want?", steps) == "Anything you want?"
    assert c.ensure_question("No step.", []) == "No step."


def test_lookup_ends_with_the_question_its_chips_answer():
    t, ch = c.lookup_close("Here's Crystal Springs Resort in NJ. Open its pricing PDF.",
                           ["Similar venues near X", "Cost breakdown for X", "Compare X with my saved venues"])
    assert t.endswith("Want similar venues nearby, the cost breakdown, or a comparison with your saved venues?")
    assert len(ch) == 3
    t, ch = c.lookup_close("Here's X. Not the one? We also have Fairview (CA).", ["Fairview"], best=True)
    assert t.endswith("Which one did you mean?") and ch == ["Fairview"]


# ------------------------------------------------------------------ 2. chip vs typed
def test_entry_props_carry_ids_only(monkeypatch):
    c.set_entry("chip", 1, "step:breakdown")
    c.WIDTH.set("phone")
    assert c.entry_props() == {"entry": "chip", "vw": "phone", "chip_idx": 1, "chip_id": "step:breakdown"}
    c.set_entry("typed", 3, "x")
    assert c.entry_props() == {"entry": "typed", "vw": "phone"}                    # a typed turn carries no chip fields
    c.set_entry("Free text with spaces!", 99, "<script>")
    assert c.entry_props()["entry"] == ""                                              # anything that is not an id is dropped


def test_refine_server_event_carries_entry(monkeypatch):
    import app
    monkeypatch.setattr(config, "CORE_V2", True)
    seen = {}
    monkeypatch.setattr(app, "_tracked", lambda rid, user, fn: seen.setdefault("p", c.entry_props()) and {})
    monkeypatch.setattr(app, "_auth", lambda a: ("tok", {"id": 1}))
    app.refine(app.RefineBody(message="Cost breakdown for X", entry="chip", chip_idx=0, chip_id="step:breakdown"), types.SimpleNamespace(add_task=lambda *a, **k: None), "Bearer x")
    assert seen["p"]["entry"] == "chip" and seen["p"]["chip_idx"] == 0 and seen["p"]["chip_id"] == "step:breakdown"


def test_chips_v2_keeps_ids_aligned(monkeypatch):
    import app
    monkeypatch.setattr(config, "CORE_V2", True)
    out = {"chips": ["a one", "b two", "c three", "d four"], "chip_ids": ["step:x", "model", "yes", "answer:guests"]}
    hist = [{"role": "assistant", "chips": ["b two"]}]
    chips = app._chips_v2(out, hist)
    assert chips == ["a one", "c three", "d four"] and out["chip_ids"] == ["step:x", "yes", "answer:guests"]


# ------------------------------------------------------------------ 3. phone shorter, desktop longer
def test_width_class_and_notes():
    assert c.width_class("phone") == "phone" and c.width_class("390") == "phone" and c.width_class("1280") == "desktop" and c.width_class("") == ""
    assert "PHONE" in c.width_note("phone") and "DESKTOP" in c.width_note("desktop") and c.width_note("") == ""
    assert len(c.width_note("desktop")) > 0 and "150 words" in c.width_note("desktop") and "70 words" in c.width_note("phone")


LONG = ("First sentence here. Second sentence here. Third sentence here. Fourth sentence here. Fifth sentence here. "
        "Sixth sentence here. Seventh sentence here.")


def test_no_paragraph_over_three_sentences_on_a_phone_four_on_desktop():
    for w, limit in (("phone", 3), ("", 3), ("desktop", 4)):
        out = c.shape_paragraphs(LONG, w)
        for par in out.split("\n\n"):
            assert len(c._sentences(par)) <= limit
        assert out.replace("\n\n", " ") == LONG                     # nothing added, nothing lost


def test_lists_and_short_paragraphs_are_left_alone():
    t = "Short one.\n\n- a line\n- another line\n- and one more\n- fourth"
    assert c.shape_paragraphs(t, "phone") == t


def test_longest_paragraph_measure():
    assert c.longest_paragraph("One. Two.\n\nAlpha beta gamma. Delta epsilon. Zeta eta.") == (7, 3)


def test_agent_context_difference_is_one_small_note(monkeypatch):
    # the two widths differ only by the SCREEN note
    assert c.WIDTH_NOTES["phone"] != c.WIDTH_NOTES["desktop"] and len(c.WIDTH_NOTES["phone"]) < 400 and len(c.WIDTH_NOTES["desktop"]) < 500


# ------------------------------------------------------------------ 4. site help (the MODEL flags it; no keyword detector exists any more)
def test_there_is_no_keyword_detector_for_site_help():
    assert not hasattr(c, "is_site_help") and not hasattr(c, "_SITE_HELP")


def test_site_help_reply_names_the_team_route_and_ends_with_the_site_question():
    t = c.finish_site_help("Tulle works in three parts. Want to see venues in Massachusetts?")
    assert "Want to see venues" not in t and "Contact Us" in t and t.endswith(c.SITE_QUESTION)
    assert c.finish_site_help("x", "hello@example.test").count("hello@example.test") == 1
    n = c.site_help_note()
    assert "site_help" in n and "Tulle team" in n and "Contact Us" in n and "thumbs-down" in n       # the note names the flag and forbids the thumbs-down route


def test_site_help_chips_answer_the_site_question():
    assert len(c.SITE_HELP_CHIPS) == 3 and c.SITE_QUESTION.endswith("?")


def test_support_contact_never_invents_an_address():
    assert "@" not in c.contact_route("")
    assert c.contact_route("  team@example.test ") == "team@example.test"


# ------------------------------------------------------------------ 5. international PDFs
def test_intl_line_only_for_international_and_a_document_question():
    q = "where can I find the source pdf and not ai summary"
    base = "Open the venue's card and tap the pricing PDF button. That opens the venue's own uploaded PDF, not my summary."
    t = c.add_intl_line(base, q, ["International"])
    assert "privacy law" in t and "GDPR" in t and "own uploaded PDF" not in t and "can't tell from my data" in t
    assert c.add_intl_line(base, q, ["New York"]) == base                       # a US-only chat: untouched
    assert c.add_intl_line(base, "show me venues in italy", ["International"]) == base   # not about a document
    assert c.add_intl_line(base, "what does the document say about catering", ["International"]) == base   # a document, but no doubt about its source
    already = "It is restated to meet privacy law."
    assert c.add_intl_line(already, q, ["International"]) == already


def test_intl_note_states_the_measured_limit():
    assert "no field in the data" in c.INTL_NOTE and "77%" in c.INTL_NOTE


# ------------------------------------------------------------------ 6. the five defects
def test_a_ceremony_not_included_when_the_total_includes_an_estimate():          # msg 7522 (round 2: the sentence is dropped, never rewritten)
    import core_v2e as e
    txt = ("The total is about $35,280 for 100 guests before tax and gratuity.\n\nThe ceremony fee is not listed so it is not included in this total. "
           "With tax it is about $38,411.")
    out, dropped = e.drop_false_not_included(txt, ["Ceremony on site"])
    assert "not included" not in out and "$35,280" in out and "$38,411" in out and len(dropped) == 1
    assert e.drop_false_not_included("The ceremony is included.", ["Ceremony on site"]) == ("The ceremony is included.", [])
    assert e.drop_false_not_included(txt, []) == (txt, [])


def test_estimated_lines_are_read_from_tool_results():
    ev = [json.dumps({"venues": [{"pricing": {"estimate": {"estimated_lines": ["Ceremony on site"]}}}]}), "not json"]
    assert c.estimated_lines_in(ev) == ["Ceremony on site"]


def test_estimate_tool_result_carries_the_note_only_with_the_flag(monkeypatch):
    import estimate
    e = {"total_before_tax_and_gratuity": 35280, "per_guest": 353, "guests": 100, "estimated_lines": ["Ceremony on site"], "lines": []}
    monkeypatch.setattr(config, "CORE_V2", False)
    assert "estimated_lines_note" not in estimate.summary(e)
    monkeypatch.setattr(config, "CORE_V2", True)
    assert "market estimate" in estimate.summary(e)["estimated_lines_note"]


def test_card_range_is_logged_never_rewritten():                                  # msg 6349 (round 2: the rewriter was removed)
    import core_v2e as e
    est = {"low": 6000, "high": 7000, "label": "rental about $6K-$7K"}
    assert not hasattr(c, "fix_card_ranges")
    assert e.card_range_mismatches("Semi-inclusive, seats 230; rental about $5K-$7K band", est) == [{"range": "$5K-$7K", "band": [6000, 7000]}]
    assert e.card_range_mismatches("rental about $6K-$7K", est) == []
    assert e.card_range_mismatches("food $50-$80 a head", est) == []
    assert e.card_range_mismatches("rental about $5K-$7K", None) == []


def test_budget_against_the_tiers_in_exact_words():                                # msg 7820
    pos = c.budget_position(10000, 10208, 34026, 57845)
    assert "$208 below the minimalist tier ($10,208)" in pos and "does not cover even that" in pos
    assert "short of the average" in c.budget_position(20000, 10208, 34026, 57845)
    txt = "A minimalist version is about $10,208, so your $10,000 budget only covers the leanest tier. The chart shows all three tiers."
    import core_v2f as f
    out, dropped = f.drop_false_tier_claim(txt, pos)               # round 3: dropped whole, never rewritten
    assert "only covers the leanest" not in out and out == "The chart shows all three tiers." and len(dropped) == 1
    assert f.drop_false_tier_claim(txt, c.budget_position(20000, 10208, 34026, 57845)) == (txt, [])


def test_compare_with_nothing_saved_uses_the_chats_venues(monkeypatch):           # turn 6798
    import cost_tools
    fx = types.SimpleNamespace(
        PE_CATEGORIES=("Photography", "Entertainment"), venue_quotes=lambda tok, email: [], saved_vendor_ids=lambda u: [],
        vendor_card=lambda v: {"vendor_id": v, "name": "Venue " + v, "category": "Venue"},
        venue_pricing=lambda tok, v, paid: {"cost_inputs": None})
    user = {"id": 7, "email": "a@b.co", "Wedding_Guest_Count": 120, "Wedding_Budget": 60000, "Wedding_Location_Updated": ["Texas"]}
    plain = cost_tools.run_tool("compare_venues", {}, "tok", user, access=False, xano=fx)
    assert plain["widget"]["saved_venue_count"] == 0 and "from_chat" not in plain
    out = cost_tools.run_tool("compare_venues", {}, "tok", user, access=False, xano=fx, extra_ids=["V1", "V2"])
    assert out["from_chat"] and out["chat_names"] == ["Venue V1", "Venue V2"] and out["widget"]["saved_venue_count"] == 0


def test_a_description_is_not_a_venue_name():                                      # "Water front venue"
    for t in ["Water front venue", "rustic barn venues", "outdoor venue"]:
        assert c.is_description(t) and core_v2.not_a_name(t)
    for t in ["Holly Hedge Estate", "crystal springs", "Oheka Castle", "The Prospect Park Boathouse"]:
        assert not c.is_description(t)


def test_find_in_philly_is_a_request_not_a_name():                                 # "find in philly"
    assert core_v2.not_a_name("find in philly") and core_v2.not_a_name("Find in Philly")
    assert not core_v2.not_a_name("crystal springs")


# ------------------------------------------------------------------ flag off: nothing changes
def test_flag_off_core_v2_helpers_are_not_reached(monkeypatch):
    import agent
    monkeypatch.setattr(config, "CORE_V2", False)
    t = agent.system_prompt()
    for marker in ("SCREEN:", "SITE HELP", "INTERNATIONAL PDFs"):
        assert marker not in t


def test_free_nudge_keeps_paragraphs_and_the_closing_question_last():
    import upsell
    txt = "First part here. Second part here.\n\nWant to see these side by side?"
    out = c.apply_text_v2(txt)
    assert "\n\n" in out and out.rstrip().endswith("Want to see these side by side?") and upsell.NUDGE in out
    assert c.apply_text_v2(out) == out                                     # nudge not added twice
    assert upsell.NUDGE not in c.apply_text_v2("Plain.\n\n" + upsell.NUDGE).replace(upsell.NUDGE, "", 1)


def test_chip_number_must_match_the_questions_number():                           # held3 7820 re-run
    steps = [{"id": "find_venues", "chip": "Show me venues for 150 guests"}]
    chips, ids = c.chips_for_question("Want to see which Florida venues fit 100 guests at your budget?", ["Yes, show me venues"], steps=steps)
    assert "Show me venues for 150 guests" not in chips and chips == ["Yes, show me venues"]


def test_an_offer_about_guests_is_a_yes_no_question():                           # held3 7522 / 5540 re-run
    q = "Want to see what a different guest count would cost here?"
    assert c.question_kind(q) == "yesno"
    chips, ids = c.chips_for_question("It is $35,280.\n\n" + q, [], profile_guests=100)
    assert chips == [] and ids == []
