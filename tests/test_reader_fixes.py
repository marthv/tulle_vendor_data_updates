"""Tests for reader_fixes.py (flag TULLE_READER_FIXES) built from the real 2026-11-28 cases.

Fixtures: tests/fixtures/reader_fixes_cases.json holds today's STORED rows (t36 summary rows
turned back into reply-shaped entries, t37 grid rows) and short PDF text excerpts for
P1616, P5730, P6677, P5111, P7973, P9475, P17189, P1440 (source: .claude/v3_dryrun_2026-11-28).
No network, no model calls. Run: python -m pytest tests/test_reader_fixes.py -q
"""
import copy
import importlib
import json
import os
import sys

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import reader_fixes as RF  # noqa: E402

CASES = json.load(open(os.path.join(os.path.dirname(__file__), "fixtures",
                                    "reader_fixes_cases.json"), encoding="utf-8"))


FLAGS = ("TULLE_READER_FIXES_HOURLY", "TULLE_READER_FIXES_TOKENS", "TULLE_READER_FIXES_CURRENCY")


@pytest.fixture
def on(monkeypatch):
    for f in FLAGS:
        monkeypatch.setenv(f, "1")


@pytest.fixture
def off(monkeypatch):
    for f in FLAGS + ("TULLE_READER_FIXES_INCLUDED_FEE", "TULLE_READER_FIXES"):
        monkeypatch.delenv(f, raising=False)


def entries(case):
    return [{k: {"value": v, "confidence": "high"} for k, v in row.items()}
            for row in CASES[case]["summary"]]


def grid(case):
    return copy.deepcopy(CASES[case]["grid"])


def val(e, k):
    return e[k]["value"]


# ── 1. non-USD ───────────────────────────────────────────────────────────────

@pytest.mark.parametrize("case,code", [("P1616", "AUD"), ("P5730", "EUR"),
                                       ("P6677", "EUR"), ("P5111", "EUR")])
def test_non_usd_prices_suppressed_and_raw_kept(on, case, code):
    ents, rows = entries(case), grid(case)
    audit = RF.apply(ents, rows, CASES[case]["pdf_text_excerpt"])
    assert ("non_usd" in [a[0] for a in audit]), audit
    for e in ents:
        for k in ("venue_fee_high_sat", "venue_fee_low_sat", "fb_min_high_sat", "ceremony_fee",
                  "base_menu_per_person", "per_person_fb_high_sat"):
            assert val(e, k) == "", (case, k)
        assert val(e, "currency") == code
        assert code in val(e, "additional_fees_description")
    for r in rows:
        assert str(r["Venue_Fee"]).strip() == "" and str(r["FB_Min"]).strip() == ""


def test_p1616_raw_amount_kept_in_text(on):
    ents, rows = entries("P1616"), grid("P1616")
    RF.apply(ents, rows, CASES["P1616"]["pdf_text_excerpt"])
    assert "25190" in val(ents[0], "additional_fees_description")
    assert "AUD" in rows[0]["Notes"] and "19340" in rows[0]["Notes"]


def test_p5730_detected_from_reply_text_alone(on):
    # batch path has no PDF bytes: today's reply already says "EUR 5,500"
    ents, rows = entries("P5730"), grid("P5730")
    assert RF.apply(ents, rows, "")[0][0] == "non_usd"


def test_usd_canaries_not_flagged(on):
    # a US sheet must never be blanked
    for case in ("P1440", "P9475", "P17189", "P7973"):
        ents, rows = entries(case), grid(case)
        before = copy.deepcopy(ents)
        audit = RF.apply(ents, rows, "")
        assert "non_usd" not in [a[0] for a in audit]
        assert val(ents[0], "venue_space") == before[0]["venue_space"]["value"]
    assert RF.detect_currency(["Venue fee $5,000 USD, 28% service charge"], "")[0] is None
    # explicit USD beats a stray .com.au link
    assert RF.detect_currency(["see example.com.au", "USD $5,000"], "USD pricing")[0] is None


def test_detect_currency_variants():
    assert RF.detect_currency(["Rental fee €5000"], "")[0] == "EUR"
    assert RF.detect_currency([], "Prices in GBP, £200")[0] == "GBP"
    assert RF.detect_currency([], "Website: www.x.com.au  $25,190")[0] == "AUD"
    assert RF.detect_currency(["plain text, $100"], "")[0] is None


# ── 2. hourly ────────────────────────────────────────────────────────────────

def test_p7973_hourly_dining_room_not_flat(on):
    rows = grid("P7973")
    RF.apply(entries("P7973"), rows)
    dining = [r for r in rows if r["Venue_Space_Name"] == "Dining Room"]
    assert {r["Venue_Fee"] for r in dining} == {"1200", "500"}
    assert all(r["Venue_Fee_Type"] == "Per hour" for r in dining)
    # the ceremony packages are real flat prices and stay flat
    cer = [r for r in rows if r["Venue_Space_Name"].startswith("River Walk Ceremony")]
    assert cer and all(r["Venue_Fee_Type"] == "Flat" for r in cer)


@pytest.mark.parametrize("case", ["P9475", "P17189"])
def test_hourly_never_per_person(on, case):
    rows = grid(case)
    assert any(r["Venue_Fee_Type"] == "Per Person" for r in rows)   # the stored error
    RF.apply(entries(case), rows)
    priced = [r for r in rows if str(r["Venue_Fee"]).strip()]
    assert priced and all(r["Venue_Fee_Type"] == "Per hour" for r in priced)
    assert not any(r["Venue_Fee_Type"] in ("Per Person", "Flat") and str(r["Venue_Fee"]).strip()
                   for r in rows)


def test_p9475_summary_hourly_fee_blanked_with_note(on):
    ents, rows = entries("P9475"), grid("P9475")
    vine = next(e for e in ents if val(e, "venue_space") == "The Vine")
    assert val(vine, "venue_fee_high_sat") == "300"
    RF.apply(ents, rows)
    assert val(vine, "venue_fee_high_sat") == ""
    assert "$300/hour" in val(vine, "additional_fees_description")
    garden = next(e for e in ents if val(e, "venue_space") == "The Garden")
    assert val(garden, "fb_min_high_sat") == "5325"          # package price untouched


def test_hour_phrase_is_not_a_false_positive(on):
    rows = [{"Venue_Space_Name": "Ballroom", "Venue_Fee": "5000", "Venue_Fee_Type": "Flat",
             "Notes": "Rental for 5 hours, includes setup. Overtime $500 per hour.",
             "Additional_Fees_Description": "", "FB_Min": "", "Ceremony_Fee": ""}]
    RF.apply([], rows)
    assert rows[0]["Venue_Fee_Type"] == "Flat" and rows[0]["Venue_Fee"] == "5000"


# ── 3. fee counted twice ─────────────────────────────────────────────────────

def test_p1440_printed_ceremony_fee_is_kept(on):
    # QA round 1: P1440 p3 prints "Your Ceremony: FLORIDAN BALLROOM 5,000 / CRYSTAL 3,000";
    # the ceremony-copy blanking deleted a REAL fee and was removed.
    ents, rows = entries("P1440"), grid("P1440")
    before_rows, before_ents = copy.deepcopy(rows), copy.deepcopy(ents)
    RF.apply(ents, rows)
    assert rows == before_rows and ents == before_ents


def test_genuine_equal_ceremony_and_rental_untouched(on):
    rows = [{"Venue_Space_Name": "Main Lawn", "Venue_Fee": "3000", "Venue_Fee_Type": "Flat",
             "Ceremony_Fee": "3000", "Notes": "", "Additional_Fees_Description": "", "FB_Min": ""}]
    RF.apply([], rows)
    assert rows[0]["Ceremony_Fee"] == "3000" and rows[0]["Venue_Fee"] == "3000"


_INC_ROW = {"Venue_Space_Name": "Hall", "Venue_Fee": "4000", "Venue_Fee_Type": "Flat",
            "FB_Min": "20000", "Notes": "The food and beverage minimum includes the room rental fee.",
            "Additional_Fees_Description": "", "Ceremony_Fee": ""}


def test_included_fee_rule_is_off_by_default(on):
    rows = [dict(_INC_ROW)]
    RF.apply([], rows)
    assert rows[0]["Venue_Fee"] == "4000"


def test_included_fee_rule_with_own_switch(on, monkeypatch):
    # SYNTHETIC wording; no real PDF case exists. Proves the rule only.
    monkeypatch.setenv("TULLE_READER_FIXES_INCLUDED_FEE", "1")
    rows = [dict(_INC_ROW)]
    audit = RF.apply([], rows)
    assert rows[0]["Venue_Fee"] == "" and "included in the minimum" in rows[0]["Notes"]
    assert audit[0][0] == "fee_included_in_minimum"
    rows = [dict(_INC_ROW, Notes="Minimum spend is in addition to the room rental fee.")]
    RF.apply([], rows)
    assert rows[0]["Venue_Fee"] == "4000"


@pytest.mark.parametrize("note", [
    "Food and beverage minimum does not include the room rental fee",
    "The minimum doesn't include the venue fee.",
    "Room rental fee is not included in the food and beverage minimum.",
    "F&B minimum excludes the room fee",
])
def test_included_fee_never_fires_on_negation(on, monkeypatch, note):
    monkeypatch.setenv("TULLE_READER_FIXES_INCLUDED_FEE", "1")
    assert RF.minimum_includes_fee(note) is False
    rows = [dict(_INC_ROW, Notes=note)]
    summ = [{"venue_space": {"value": "Hall"}, "venue_fee_high_sat": {"value": "5000"},
             "fb_min_high_sat": {"value": "20000"}, "additional_fees_description": {"value": note}}]
    RF.apply(summ, rows)
    assert rows[0]["Venue_Fee"] == "4000" and summ[0]["venue_fee_high_sat"]["value"] == "5000"


# ── QA round 1 planted false hits: a US venue must never be blanked ──────────

@pytest.mark.parametrize("text", [
    "European-style plated dinner with Euro-style family service. Venue fee $8,000.",
    "Prices quoted in CAD are not accepted; venue fee $8,000. Balance by cheque.",
    "Preferred florist: bloom@petals.co.uk. Venue fee $8,000.",
    "Preferred florist www.petals.co.uk, venue fee $8,000.",
])
def test_stray_words_do_not_make_a_us_venue_foreign(text):
    assert RF.detect_currency([text], "")[0] is None
    assert RF.detect_currency([], text)[0] is None   # not in the header either, no own-site marker


def test_stray_word_does_not_blank_us_rows(on):
    ents = [{"venue_space": {"value": "Hall"}, "venue_fee_high_sat": {"value": "8000"},
             "additional_fees_description": {"value": "Euro-style service; CAD never accepted; bloom@petals.co.uk"}}]
    rows = [{"Venue_Space_Name": "Hall", "Venue_Fee": "8000", "Venue_Fee_Type": "Flat",
             "Notes": "Euro-style family service", "FB_Min": "", "Ceremony_Fee": "",
             "Additional_Fees_Description": ""}]
    audit = RF.apply(ents, rows, "European-style... Euro-style family service. Contact bloom@petals.co.uk")
    assert audit == [] and ents[0]["venue_fee_high_sat"]["value"] == "8000" and rows[0]["Venue_Fee"] == "8000"


def test_attached_markers_still_detected():
    assert RF.detect_currency(["Venue 4.000 EUR"], "")[0] == "EUR"
    assert RF.detect_currency(["Venue EUR 5,500"], "")[0] == "EUR"
    assert RF.detect_currency(["Venue \u20ac24.500"], "")[0] == "EUR"
    assert RF.detect_currency([], "Website: www.farm.com.au  prices $9,000")[0] == "AUD"


def test_foreign_venue_quoting_usd_stays_usd(on):
    ents = [{"venue_space": {"value": "Villa"}, "venue_fee_high_sat": {"value": "9000"},
             "currency": {"value": "MXN"}}]
    txt = "Hacienda Cancun, Quintana Roo, Mexico. Rental fee USD $9,000. All prices in USD."
    assert RF.apply(ents, [], txt) == []          # stated MXN has no marker and USD is present
    assert ents[0]["venue_fee_high_sat"]["value"] == "9000"
    # batch path (no PDF text): reply mentions USD -> stated currency is not trusted
    ents = [{"venue_space": {"value": "Villa"}, "venue_fee_high_sat": {"value": "9000"},
             "currency": {"value": "MXN"}, "additional_fees_description": {"value": "paid in USD"}}]
    assert RF.apply(ents, [], "") == []


def test_stated_currency_with_marker_still_blanks(on):
    ents = [{"venue_space": {"value": "Casa"}, "venue_fee_high_sat": {"value": "29500"},
             "currency": {"value": "EUR"}}]
    assert RF.apply(ents, [], "Venue hire EUR 29,500")[0][0] == "non_usd"


# ── hourly edge cases ────────────────────────────────────────────────────────

def test_extra_hour_rate_does_not_flip_equal_flat_fee(on):
    rows = [{"Venue_Space_Name": "Ballroom", "Venue_Fee": "1000", "Venue_Fee_Type": "Flat",
             "Notes": "Rental fee $1,000. Extra hour: $1,000 an hour.", "FB_Min": "",
             "Ceremony_Fee": "", "Additional_Fees_Description": ""}]
    RF.apply([], rows)
    assert rows[0]["Venue_Fee_Type"] == "Flat" and rows[0]["Venue_Fee"] == "1000"


def test_one_spaces_hourly_rate_does_not_blank_another_spaces_flat_fee(on):
    ents = [{"venue_space": {"value": "Barn"}, "venue_fee_high_sat": {"value": "500"},
             "additional_fees_description": {"value": ""}},
            {"venue_space": {"value": "Lodge"}, "venue_fee_high_sat": {"value": "500"},
             "additional_fees_description": {"value": ""}}]
    rows = [{"Venue_Space_Name": "Barn", "Venue_Fee": "500", "Venue_Fee_Type": "Flat",
             "Notes": "$500 per hour", "FB_Min": "", "Ceremony_Fee": "", "Additional_Fees_Description": ""},
            {"Venue_Space_Name": "Lodge", "Venue_Fee": "500", "Venue_Fee_Type": "Flat",
             "Notes": "Flat rental", "FB_Min": "", "Ceremony_Fee": "", "Additional_Fees_Description": ""}]
    RF.apply(ents, rows)
    assert ents[0]["venue_fee_high_sat"]["value"] == ""        # Barn is hourly
    assert ents[1]["venue_fee_high_sat"]["value"] == "500"     # Lodge flat fee kept
    assert rows[1]["Venue_Fee_Type"] == "Flat"


# ── flag off = untouched ─────────────────────────────────────────────────────

@pytest.mark.parametrize("case", sorted(CASES))
def test_flag_off_touches_nothing(off, case):
    ents, rows = entries(case), grid(case)
    e0, r0 = copy.deepcopy(ents), copy.deepcopy(rows)
    assert RF.apply(ents, rows, CASES[case]["pdf_text_excerpt"]) == []
    assert ents == e0 and rows == r0


# ── 4. output ceiling ────────────────────────────────────────────────────────

def test_max_tokens_flag_off_is_always_the_old_ceiling(off):
    for pages in (None, 1, 14, 40, 200):
        assert RF.scaled_max_tokens(pages, 16000) == 16000
    assert RF.call_timeout_for(48000) is None


def test_max_tokens_scales_with_pages(on):
    assert RF.scaled_max_tokens(5, 16000) == 16000
    # real measure: a 14-page dense PDF needed ~22,900 output tokens
    assert RF.scaled_max_tokens(14, 16000) >= 22900
    assert RF.scaled_max_tokens(14, 16000) < 32000
    assert RF.scaled_max_tokens(100, 16000) == 48000
    assert RF.scaled_max_tokens(None, 16000) == 32000
    assert RF.scaled_max_tokens("x", 16000) == 32000
    assert RF.scaled_max_tokens(0, 16000) == 32000
    assert RF.scaled_max_tokens(14, 16000) >= RF.scaled_max_tokens(8, 16000)


def test_timeout_only_above_sdk_nonstream_limit(on):
    assert RF.call_timeout_for(16000) is None
    assert RF.call_timeout_for(28000) == RF.LONG_CALL_TIMEOUT_S


# ── wiring in extract_core ───────────────────────────────────────────────────

def _core(monkeypatch, flag):
    for f in FLAGS:
        if flag:
            monkeypatch.setenv(f, "1")
        else:
            monkeypatch.delenv(f, raising=False)
    import extract_core
    return importlib.reload(extract_core)


def test_prompts_identical_when_off_and_changed_when_on(monkeypatch):
    core_off = _core(monkeypatch, False)
    off_prompts = (core_off.SUMMARY_PROMPT, core_off.PRICING_PROMPT,
                   core_off.PRICING_PROMPT_DIRECT, core_off.MERGED_PROMPT)
    assert '"Flat" or "Per Person"' in core_off.PRICING_PROMPT_DIRECT
    assert '"currency"' not in core_off.SUMMARY_PROMPT
    core_on = _core(monkeypatch, True)
    try:
        assert '"Per hour"' in core_on.PRICING_PROMPT_DIRECT and '"Per hour"' in core_on.MERGED_PROMPT
        assert '"currency":{"value":""' in core_on.SUMMARY_PROMPT
        assert "non-US address" not in core_on.SUMMARY_PROMPT
        assert "Mexico or the Caribbean is USD" in core_on.SUMMARY_PROMPT
        assert core_on.MERGED_PROMPT != off_prompts[3]
    finally:
        core_off = _core(monkeypatch, False)
    assert (core_off.SUMMARY_PROMPT, core_off.PRICING_PROMPT, core_off.PRICING_PROMPT_DIRECT,
            core_off.MERGED_PROMPT) == off_prompts


def test_merged_batch_request_ceiling(monkeypatch):
    core = _core(monkeypatch, False)
    r = core._build_merged_batch_request("f1", "P1", "V1", "Venue", page_count=14)
    assert r[0]["params"]["max_tokens"] == 16000
    core = _core(monkeypatch, True)
    try:
        r = core._build_merged_batch_request("f1", "P1", "V1", "Venue", page_count=14)
        assert r[0]["params"]["max_tokens"] >= 22900
        r = core._build_merged_batch_request("f1", "P1", "V1", "Venue", page_count=None)
        assert r[0]["params"]["max_tokens"] == 32000
    finally:
        _core(monkeypatch, False)


class _FakeClient:
    def __init__(self):
        self.kwargs = None
        self.messages = self

    def create(self, **kw):
        self.kwargs = kw

        class U:
            input_tokens = output_tokens = 1
            cache_read_input_tokens = cache_creation_input_tokens = 0

        class C:
            text = "{}"

        class M:
            usage = U()
            content = [C()]
        return M()


def test_call_passes_timeout_only_when_flag_on_and_large(monkeypatch):
    core = _core(monkeypatch, False)
    c = _FakeClient()
    core._call_claude_messages(c, [], "sys", max_tokens=28000)
    assert "timeout" not in c.kwargs and c.kwargs["max_tokens"] == 28000
    core = _core(monkeypatch, True)
    try:
        c = _FakeClient()
        core._call_claude_messages(c, [], "sys", max_tokens=28000)
        assert c.kwargs["timeout"] == RF.LONG_CALL_TIMEOUT_S
        c = _FakeClient()
        core._call_claude_messages(c, [], "sys", max_tokens=6000)
        assert "timeout" not in c.kwargs
    finally:
        _core(monkeypatch, False)


# ── round 3 (QA2): currency evidence, batch path, split switches, overtime wording ──

def _ent(**kw):
    base = {"venue_space": "Ballroom", "venue_fee_high_sat": "8000", "per_person_fb_high_sat": "856",
            "additional_fees_description": "", "currency": ""}
    base.update(kw)
    return [{k: {"value": v, "confidence": "high"} for k, v in base.items()}]


def test_replys_own_currency_field_is_not_usd_evidence(on):
    # P5539: reader says USD on every entry, PDF prints euros
    ents = [e[0] for e in (_ent(currency="USD") for _ in range(15))]
    audit = RF.apply(ents, [], "Menu 1 120\u20ac + VAT. Villa Medicea di Lilliano")
    assert [a for a in audit if a[0] == "non_usd"], audit
    assert ents[0]["venue_fee_high_sat"]["value"] == ""


def test_up_to_three_spaces_between_number_and_symbol(on):
    ents = _ent()
    txt = "160  \u20ac per person. 2.300  \u20ac venue. deposit of 5.500   \u20ac"
    assert [a for a in RF.apply(ents, [], txt) if a[0] == "non_usd"]
    ents2 = _ent()
    assert not RF.apply(ents2, [], "160     \u20ac per person")   # 5 spaces: not attached


def test_non_usd_markers_must_outnumber_bare_dollar_prices(on):
    few_euro = "Venue \u20ac500 and \u20ac600. Packages $1,000 $2,000 $3,000 $4,000 $5,000 $6,000"
    assert RF.detect_currency([], few_euro) == (None, "")
    many_euro = "Menu \u20ac120 \u20ac130 \u20ac140 \u20ac150 and a $50 fee"
    assert RF.detect_currency([], many_euro)[0] == "EUR"
    assert RF.detect_currency([], "AUD$25,190 AUD$4,000 only")[0] == "AUD"


def test_prompt_template_has_no_prefilled_usd_and_no_address_rule(on):
    assert RF._CURRENCY_FIELD_NEW.startswith('"currency":{"value":""')
    assert "non-US address" not in RF._CURRENCY_RULE
    assert "Mexico or the Caribbean is USD" in RF._CURRENCY_RULE


def test_batch_reply_says_mxn_but_pdf_prices_are_dollars_is_not_blanked(on):
    # P2216 canary: "$" prices at a Mexican resort, reader wrongly says MXN
    ents = _ent(currency="MXN", additional_fees_description="Chapel $8,000. Soiree $856 per person")
    before = copy.deepcopy(ents)
    # (a) unknown PDF (reused upload / recovery): reply has no symbol or code next to a price
    assert RF.apply(ents, [], "") == [] and ents == before
    # (b) PDF read at submit time: no foreign marker -> code ""
    assert RF.apply(ents, [], "", pdf_currency={"code": "", "evidence": ""}) == [] and ents == before


def test_batch_known_pdf_currency_decides(on):
    ents = _ent()
    audit = RF.apply(ents, [], "", pdf_currency={"code": "EUR", "evidence": "x"})
    assert audit and audit[0][0] == "non_usd" and ents[0]["venue_fee_high_sat"]["value"] == ""
    assert ents[0]["currency"]["value"] == "EUR"


def test_batch_unknown_pdf_stated_currency_needs_symbol_next_to_price(on):
    ents = _ent(currency="EUR", additional_fees_description="Hire EUR 5,500 and EUR 6,000")
    assert [a for a in RF.apply(ents, [], "") if a[0] == "non_usd"]
    ents = _ent(currency="EUR", additional_fees_description="Hire 5,500 euros all in")
    assert RF.apply(ents, [], "") == []


def test_submit_currency_reads_pdf_text_and_needs_switch(monkeypatch, on):
    monkeypatch.setattr(RF, "pdf_text", lambda b: "Menu \u20ac125 \u20ac130 \u20ac140")
    assert RF.submit_currency(b"x")["code"] == "EUR"
    monkeypatch.setattr(RF, "pdf_text", lambda b: "Chapel $8,000 and $856 per person")
    assert RF.submit_currency(b"x")["code"] == ""
    monkeypatch.setattr(RF, "pdf_text", lambda b: "")          # image-only: unknown
    assert RF.submit_currency(b"x") is None
    monkeypatch.delenv("TULLE_READER_FIXES_CURRENCY")
    monkeypatch.setattr(RF, "pdf_text", lambda b: "\u20ac125 \u20ac130 \u20ac140")
    assert RF.submit_currency(b"x") is None


def test_pdf_map_carries_pdf_currency():
    src = open(os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                            "extract_core.py"), encoding="utf-8").read()
    assert 'pdf_map[pdf_id]["pdf_currency"] = pdf_currency' in src
    assert 'pdf_currency=meta.get("pdf_currency")' in src


def _apply_p7973_and_p5730(monkeypatch, **flags):
    for f in FLAGS:
        monkeypatch.delenv(f, raising=False)
    for f, v in flags.items():
        monkeypatch.setenv(f, v)
    ents7, rows7 = entries("P7973"), grid("P7973")
    RF.apply(ents7, rows7, CASES["P7973"]["pdf_text_excerpt"])
    ents5, rows5 = entries("P5730"), grid("P5730")
    RF.apply(ents5, rows5, CASES["P5730"]["pdf_text_excerpt"])
    return ents7, rows7, ents5, rows5


def test_hourly_switch_alone(monkeypatch):
    e7, r7, e5, r5 = _apply_p7973_and_p5730(monkeypatch, TULLE_READER_FIXES_HOURLY="1")
    assert any(r.get("Venue_Fee_Type") == "Per hour" for r in r7)
    assert e5[0].get("currency", {}).get("value", "") != "EUR"


def test_currency_switch_alone(monkeypatch):
    e7, r7, e5, r5 = _apply_p7973_and_p5730(monkeypatch, TULLE_READER_FIXES_CURRENCY="1")
    assert not any(r.get("Venue_Fee_Type") == "Per hour" for r in r7)
    assert val(e5[0], "currency") == "EUR"


def test_tokens_switch_alone_changes_no_rows_and_no_prompts(monkeypatch):
    e7, r7, e5, r5 = _apply_p7973_and_p5730(monkeypatch, TULLE_READER_FIXES_TOKENS="1")
    assert not any(r.get("Venue_Fee_Type") == "Per hour" for r in r7)
    assert e5[0].get("currency", {}).get("value", "") != "EUR"
    assert RF.scaled_max_tokens(14, 16000) >= 22900
    sp, pp, pd = RF.apply_prompt_additions("S", "P", "D")
    assert (sp, pp, pd) == ("S", "P", "D")


def test_each_switch_off_leaves_its_own_behaviour_alone(monkeypatch):
    for f in FLAGS:
        monkeypatch.delenv(f, raising=False)
    assert RF.scaled_max_tokens(14, 16000) == 16000 and RF.call_timeout_for(48000) is None
    monkeypatch.setenv("TULLE_READER_FIXES_HOURLY", "1")
    assert RF.scaled_max_tokens(14, 16000) == 16000          # hourly alone does not touch tokens
    assert RF.apply(entries("P5730"), grid("P5730"), CASES["P5730"]["pdf_text_excerpt"]) is not None


def test_old_single_flag_no_longer_turns_anything_on(monkeypatch, off):
    monkeypatch.setenv("TULLE_READER_FIXES", "1")
    assert not RF.enabled()
    assert RF.scaled_max_tokens(14, 16000) == 16000


OVERTIME_PHRASES = [
    ("Site Fee increases by $1,500 per hour", 1500),                      # P212
    ("Guests are charged $400.00 per hour over the contracted time", 400),  # P12176
    ("Vendor arrival earlier than 8:00 am is $300/hour", 300),             # P618
    ("$750 PER HOUR ($1,000 PER HOUR IF DECIDED DAY OF EVENT)", 1000),     # P8300
    ("Personal items must be removed by 11:00 pm to avoid overtime charges of $300/hour", 300),
    ("Additional $30/hour after 4 hours", 30),
]


@pytest.mark.parametrize("text,fee", OVERTIME_PHRASES)
def test_overtime_phrases_are_not_hourly(text, fee):
    assert RF._is_hourly_fee(fee, text) is False


def test_real_hourly_still_hourly():
    p = "available 12:00 PM to 4:00 PM at $500 per hour. After 4:00 PM, the rate is $1,200 per hour"
    assert RF._is_hourly_fee(500, p) and RF._is_hourly_fee(1200, p)
    assert RF._is_hourly_fee(450, "Rental: $450/hr, 4 hour minimum")
