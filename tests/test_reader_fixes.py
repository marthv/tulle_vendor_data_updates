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


@pytest.fixture
def on(monkeypatch):
    monkeypatch.setenv("TULLE_READER_FIXES", "1")


@pytest.fixture
def off(monkeypatch):
    monkeypatch.delenv("TULLE_READER_FIXES", raising=False)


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

def test_p1440_ceremony_not_a_copy_of_rental(on):
    ents, rows = entries("P1440"), grid("P1440")
    assert any(r["Ceremony_Fee"] == r["Venue_Fee"] == "5000" for r in rows)
    RF.apply(ents, rows)
    assert not any(str(r["Ceremony_Fee"]).strip() for r in rows)
    assert {r["Venue_Fee"] for r in rows} >= {"5000", "3000"}      # the rental itself stays
    for e in ents:
        assert val(e, "ceremony_fee") == ""
    assert val(ents[0], "venue_fee_high_sat") == "5000"
    assert val(ents[0], "fb_min_high_sat") == "30000"


def test_real_ceremony_site_price_kept(on):
    rows = grid("P7973")
    RF.apply(entries("P7973"), rows)
    site = [r for r in rows if r["Venue_Space_Name"] == "River Walk Ceremony Site"]
    assert any(r["Ceremony_Fee"] == "750" for r in site)


def test_minimum_that_includes_fee_is_not_added(on):
    # SYNTHETIC: no stored case says this in words (P1440's PDF lists rental and minimum
    # separately), so this proves the rule, not a real PDF.
    rows = [{"Venue_Space_Name": "Hall", "Venue_Fee": "4000", "Venue_Fee_Type": "Flat",
             "FB_Min": "20000", "Notes": "The food and beverage minimum includes the room rental fee.",
             "Additional_Fees_Description": "", "Ceremony_Fee": ""}]
    audit = RF.apply([], rows)
    assert rows[0]["Venue_Fee"] == "" and "included in the minimum" in rows[0]["Notes"]
    assert audit[0][0] == "fee_included_in_minimum"
    # and the opposite wording must NOT trigger
    rows = [{"Venue_Space_Name": "Hall", "Venue_Fee": "4000", "Venue_Fee_Type": "Flat",
             "FB_Min": "20000", "Notes": "Minimum spend is in addition to the room rental fee.",
             "Additional_Fees_Description": "", "Ceremony_Fee": ""}]
    RF.apply([], rows)
    assert rows[0]["Venue_Fee"] == "4000"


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
    if flag:
        monkeypatch.setenv("TULLE_READER_FIXES", "1")
    else:
        monkeypatch.delenv("TULLE_READER_FIXES", raising=False)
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
        assert '"currency":{"value":"USD"' in core_on.SUMMARY_PROMPT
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
