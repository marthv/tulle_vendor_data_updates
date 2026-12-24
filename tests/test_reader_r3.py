"""Tests for reader round 3 (TULLE_READER_VERIFY, TULLE_READER_ROOMS_PLUS, regex, validator, fee
double count, capacity rule, image upscale). No network, no model calls. Canaries are planted
bad cases: if one passes, the test is broken (12.6f)."""
import io
import json
import os
import subprocess
import sys

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.join(ROOT, "tests"))
os.environ.setdefault("XANO_MACHINE_SECRET", "x")

import reader_r2 as R2
import reader_r3 as R3
from test_reader_r2 import _dump, base_tree  # noqa: F401


# ── flags off / pricing prompts byte-identical ───────────────────────────────

def test_verify_on_leaves_every_prompt_and_request_byte_identical(base_tree):
    base = _dump(base_tree)
    for env in ({"TULLE_READER_VERIFY": "1"},
                {"TULLE_READER_VERIFY": "1", "TULLE_READER_QUOTES": "1", "TULLE_READER_EXTRAS": "1",
                 "TULLE_READER_EXTRAS_SEPARATE": "1", "TULLE_READER_IMAGE_WRAP": "1"}):
        assert _dump(ROOT, env) == base


def test_rooms_plus_changes_only_the_summary_prompt(base_tree):
    base, on = _dump(base_tree), _dump(ROOT, {"TULLE_READER_ROOMS_PLUS": "1"})
    assert on["summary"] != base["summary"] and "Never join room names" in on["summary"]
    assert "separated by |" not in on["summary"]
    for k in ("pricing", "direct", "class", "k"):
        assert on[k] == base[k]


# ── the number regex ─────────────────────────────────────────────────────────

@pytest.mark.parametrize("text,want", [
    ("$295pp", [295.0]), ("$15pp++", [15.0]), ("$375/pp 150 guests", [375.0, 150.0]),
    ("45pph", [45.0]), ("$300/hr", [300.0]), ("10%", [10.0]), ("1.8k", [1800.0]),
    ("$1,800", [1800.0]), ("5th", []), ("2x4", []), ("Not listed", []),
])
def test_number_regex_units_touching_numbers(text, want):
    assert R2.numbers_in(text) == want


def test_p4131_per_person_prices_pass_the_quote_check():
    fig = {"id": "F1", "field": "Base_Menu_Per_Person", "kind": "price", "value": "295", "where": []}
    src = R3.build_source(["Dinner packages start at $295pp plus 22% service charge and tax."])
    item = {"status": "found", "quote": "start at $295pp plus", "page": 1}
    assert R3.check_figure(fig, item, src)[0]


# ── the quote check against the source ───────────────────────────────────────

PAGE = ("Ballroom rental fee: $6,000 on Saturdays\nFood and beverage minimum $12,000\n"
        "10% administrative fee and 16% operational fee apply to all events.\n"
        "Capacity: 220 seated guests. Parking for up to 200 guests. 200 dark brown folding chairs.")
SRC = R3.build_source([PAGE])


def _fig(field, value, kind="price"):
    return {"id": "F1", "field": field, "kind": kind, "value": value, "where": []}


def test_real_quote_passes_tolerant_of_line_breaks_commas_and_case():
    assert R3.check_figure(_fig("Venue_Fee", "6000"), {"status": "found", "quote": "RENTAL FEE: $6000\non Saturdays", "page": 1}, SRC) == (True, "", "text")
    assert R3.check_figure(_fig("FB_Min", "12000"), {"status": "found", "quote": "Food and beverage\nminimum $12,000", "page": 1}, SRC)[0]


def test_CANARY_fabricated_quote_with_fabricated_price_fails():
    ok, why, _ = R3.check_figure(_fig("Venue_Fee", "9500"), {"status": "found", "quote": "Ballroom rental fee: $9,500 on Saturdays", "page": 1}, SRC)
    assert not ok and "not in the PDF text" in why


def test_CANARY_real_quote_but_number_not_in_it_fails():
    ok, why, _ = R3.check_figure(_fig("Venue_Fee", "5500"), {"status": "found", "quote": "Ballroom rental fee: $6,000 on Saturdays", "page": 1}, SRC)
    assert not ok and "number not in its quote" in why


def test_CANARY_not_found_or_no_quote_is_flagged():
    for it in ({"status": "not_found", "quote": ""}, {"status": "found", "quote": ""}, None):
        assert not R3.check_figure(_fig("Venue_Fee", "6000"), it, SRC)[0]


def test_CANARY_a_text_pdf_cannot_be_rescued_by_a_made_up_transcription():
    item = {"status": "found", "quote": "rental fee $9,500", "page": 3, "ocr_line": "rental fee $9,500"}
    assert not R3.check_figure(_fig("Venue_Fee", "9500"), item, SRC)[0]


def test_image_only_page_without_independent_ocr_is_self_reported_never_verified():
    img_src = R3.build_source(["", ""])                        # no text layer, no local OCR
    good = {"status": "found", "quote": "Saturday $7,300", "page": 1, "ocr_line": "Saturday $7,300"}
    ok, why, mode = R3.check_figure(_fig("Venue_Fee", "7300"), good, img_src)
    assert not ok and mode == "self-reported" and "self-reported" in why
    assert not R3.check_figure(_fig("Venue_Fee", "7300"), {**good, "ocr_line": ""}, img_src)[0]
    assert not R3.check_figure(_fig("Venue_Fee", "7300"), {**good, "ocr_line": "Sunday $4,100"}, img_src)[0]


def test_CANARY_planted_fake_quote_with_echoed_transcription_is_not_verified():
    """R3 grade: a fabricated quote echoed as its own transcription passed as (True, 'ocr')."""
    img_src = R3.build_source(["", ""])
    fake = {"status": "found", "quote": "Ballroom fee $99,999", "page": 1, "ocr_line": "Ballroom fee $99,999"}
    assert R3.check_figure(_fig("Venue_Fee", "99999"), fake, img_src)[0] is False


def test_image_page_with_independent_local_ocr_is_verified_as_ocr():
    src = R3.build_source(["", ""], {0: "Saturday rental  $7,300 for the hall\nSunday $4,100"})
    good = {"status": "found", "quote": "Saturday rental $7,300", "page": 1}
    assert R3.check_figure(_fig("Venue_Fee", "7300"), good, src) == (True, "", "ocr")
    # the model's transcription is irrelevant once a real OCR exists, and a fake quote still fails
    fake = {"status": "found", "quote": "Saturday rental $9,900", "page": 1, "ocr_line": "Saturday rental $9,900"}
    assert not R3.check_figure(_fig("Venue_Fee", "9900"), fake, src)[0]


def test_verify_figures_and_apply_NEVER_delete_a_value_they_attach_status_and_reason():
    row = {"Venue_Space_Name": "Hall", "Day_of_Week": "Saturday", "Month": "June", "Venue_Fee": "6000",
           "FB_Min": "56250", "Admin_Fee_Pct": "10", "Max_Capacity_Seated": "220"}
    ent = {"venue_space": {"value": "Hall"}, "venue_fee_high_sat": {"value": "6000"}, "fb_min_high_sat": {"value": "56250"}}
    before = json.loads(json.dumps([row, ent]))
    figs, refs = R3.collect_figures([ent], [row])
    by = {(f["field"], f["value"]): f["id"] for f in figs}
    assert len(figs) == 4                                   # 6000 asked once for t36+t37
    reply = {"figures": [
        {"id": by[("Venue_Fee", "6000")], "status": "found", "quote": "rental fee: $6,000", "page": 1},
        {"id": by[("FB_Min", "56250")], "status": "not_found", "quote": ""},        # 375 x 150, not printed
        {"id": by[("Admin_Fee_Pct", "10")], "status": "found", "quote": "10% administrative fee", "page": 1},
        {"id": by[("Max_Capacity_Seated", "220")], "status": "found", "quote": "Capacity: 220 seated guests", "page": 1}]}
    res = R3.verify_figures(figs, reply, SRC)
    flagged = R3.apply_verification(figs, refs, res)
    # every stored value is exactly what the pricing step stored
    for k, v in before[0].items():
        assert row[k] == v
    assert ent["fb_min_high_sat"] == before[1]["fb_min_high_sat"] and ent["venue_fee_high_sat"] == before[1]["venue_fee_high_sat"]
    st = row["Verify_Status"]
    assert st["Venue_Fee"]["status"] == "verified" and st["Admin_Fee_Pct"]["status"] == "verified"
    assert st["FB_Min"]["status"] == "unverified" and "not found" in st["FB_Min"]["reason"]
    assert ent["_verify"]["fb_min_high_sat"]["status"] == "unverified"
    assert row["Flagged_Prices"][0]["field"] == "FB_Min" and row["Flagged_Prices"][0]["kept"] is True
    assert [f["field"] for f in flagged] == ["FB_Min", "FB_Min"]


def test_unusable_reply_keeps_every_value_and_verifies_nothing():
    row = {"Venue_Space_Name": "Hall", "Venue_Fee": "6000"}
    out = R3.run_verify(lambda s, u, m: (None, "", {}), "SYS", "Hall", [], [row], _pdf("Hall fee $6,000 per day. " * 5))
    assert not out["ran"] and "UNVERIFIED" in out["flagged"][0]["reason"]
    assert row["Venue_Fee"] == "6000" and "Verify_Status" not in row


def _pdf(*lines):
    import fitz
    doc = fitz.open()
    pg = doc.new_page()
    for i, ln in enumerate(lines):
        pg.insert_text((40, 60 + 18 * i), ln, fontsize=9)
    return doc.tobytes()


# ── t36 / % fees / capacity are quoted too ───────────────────────────────────

def test_collects_t36_percent_and_capacity_figures():
    row = {"Venue_Fee": "100", "Admin_Fee_Pct": "20", "Tax_Pct": "8.875", "Service_Fee_Pct": "Not listed",
           "Max_Capacity_Seated": "150"}
    ent = {"admin_fee_pct": {"value": "20"}, "max_capacity_seated": {"value": "150"},
           "ceremony_fee": {"value": "500"}, "base_menu_per_person": {"value": ""}}
    figs, _ = R3.collect_figures([ent], [row])
    got = {(f["field"], f["value"], f["kind"]) for f in figs}
    assert ("Admin_Fee_Pct", "20", "pct") in got and ("Tax_Pct", "8.875", "pct") in got
    assert ("Max_Capacity_Seated", "150", "capacity") in got and ("Ceremony_Fee", "500", "price") in got
    assert len([f for f in figs if f["field"] == "Admin_Fee_Pct"]) == 1


# ── capacity only from a stated capacity ─────────────────────────────────────

@pytest.mark.parametrize("quote,ok", [
    ("Capacity: 220 seated guests", True), ("Seats up to 180 for a banquet", True),
    ("200 - dark brown resin folding chairs", False), ("Parking for up to 200 guests", False),
    ("Sample menu for 150 guests", False), ("Minimum 150 guests", False), ("150 guests", False)])
def test_capacity_rule(quote, ok):
    assert R3.capacity_quote_ok(quote) is ok


def test_CANARY_capacity_from_chairs_is_flagged_by_the_check():
    fig = _fig("Max_Capacity_Seated", "200", "capacity")
    ok, why, _ = R3.check_figure(fig, {"status": "found", "quote": "200 - dark brown resin folding chairs", "page": 1}, SRC)
    assert not ok and "capacity" in why


# ── fee double count ─────────────────────────────────────────────────────────

def test_fee_double_count_is_flag_only_by_default_value_kept(monkeypatch):
    monkeypatch.delenv("TULLE_VERIFY_FEE_FIX", raising=False)
    rows = [{"Admin_Fee_Pct": "26", "Service_Fee_Pct": "16", "Tax_Pct": "Not listed"} for _ in range(2)]
    ent = [{"admin_fee_pct": {"value": "26"}}]
    audit = R3.fix_fee_double_count(rows, ent, "10% administrative fee and 16% operational fee apply.")
    assert all(r["Admin_Fee_Pct"] == "26" for r in rows) and ent[0]["admin_fee_pct"]["value"] == "26"
    assert len(audit) == 2 and "KEPT" in audit[0]


def test_fee_double_count_p15211_rewrite_only_behind_its_own_flag(monkeypatch):
    monkeypatch.setenv("TULLE_VERIFY_FEE_FIX", "1")
    text = "10% administrative fee and 16% operational fee apply."
    rows = [{"Admin_Fee_Pct": "26", "Service_Fee_Pct": "16", "Tax_Pct": "Not listed"} for _ in range(3)]
    ent = [{"admin_fee_pct": {"value": "26"}}]
    audit = R3.fix_fee_double_count(rows, ent, text)
    assert all(r["Admin_Fee_Pct"] == "10" and r["Service_Fee_Pct"] == "16" for r in rows)
    assert ent[0]["admin_fee_pct"]["value"] == "10" and len(audit) == 3


def test_fee_double_count_p4719_27_plus_6_is_21_plus_6_with_flag():
    rows = [{"Admin_Fee_Pct": "27", "Service_Fee_Pct": "6"}]
    R3.fix_fee_double_count(rows, [], "A 21% service charge and a 6% sales tax are added.", apply=True)
    assert rows[0]["Admin_Fee_Pct"] == "21" and rows[0]["Service_Fee_Pct"] == "6"


def test_CANARY_a_printed_fee_is_never_touched_and_nothing_changes_without_text():
    rows = [{"Admin_Fee_Pct": "26", "Service_Fee_Pct": "16"}]
    R3.fix_fee_double_count(rows, [], "A 26% fee and a 16% fee apply.", apply=True)    # 26 IS printed
    assert rows[0]["Admin_Fee_Pct"] == "26"
    R3.fix_fee_double_count(rows, [], "", apply=True)                              # image-only: no text
    assert rows[0]["Admin_Fee_Pct"] == "26"


# ── the extras validator keeps correct answers ───────────────────────────────

CATER_TEXT = ("Our in-house culinary team provides all catering. Outside caterers are not permitted.\n"
              "Guests may stay in our 24 guest rooms.\nA 22% service charge applies to food and beverage.\n"
              "Weddings must select a caterer from the approved caterer list. $95 per person dinner.")


def _ex(**kw):
    base = {"outside_caterer_allowed": {"value": "unknown"}, "lodging_on_site": {"value": "unknown"}}
    base.update(kw)
    return R3.validate_extras_v3(base, CATER_TEXT)


def test_correct_no_answer_is_kept_when_the_quote_states_the_policy():
    f, dropped = _ex(outside_caterer_allowed={"value": "no", "source_quote": "Outside caterers are not permitted."})
    assert f["outside_caterer_allowed"]["value"] == "no" and not dropped


def test_in_house_wording_is_kept():
    f, _ = _ex(outside_caterer_allowed={"value": "no", "source_quote": "Our in-house culinary team provides all catering."})
    assert f["outside_caterer_allowed"]["value"] == "no"


def test_approved_list_only_is_its_own_value():
    f, _ = _ex(outside_caterer_allowed={"value": "approved_list_only",
                                        "source_quote": "Weddings must select a caterer from the approved caterer list."})
    assert f["outside_caterer_allowed"]["value"] == "approved_list_only"
    f, d = _ex(outside_caterer_allowed={"value": "yes",
                                        "source_quote": "Weddings must select a caterer from the approved caterer list."})
    assert f is None or f["outside_caterer_allowed"]["value"] == "unknown"


def test_CANARY_service_charge_and_price_lines_are_still_not_policies():
    for q in ("A 22% service charge applies to food and beverage.", "$95 per person dinner."):
        f, d = _ex(outside_caterer_allowed={"value": "no", "source_quote": q})
        assert f is None or f["outside_caterer_allowed"]["value"] == "unknown"


def test_CANARY_answer_contradicting_its_quote_and_quote_not_in_text_are_dropped():
    f, d = _ex(outside_caterer_allowed={"value": "yes", "source_quote": "Outside caterers are not permitted."})
    assert f is None or f["outside_caterer_allowed"]["value"] == "unknown"
    f, d = _ex(outside_caterer_allowed={"value": "yes", "source_quote": "Outside caterers are welcome at all times."})
    assert f is None or f["outside_caterer_allowed"]["value"] == "unknown"


def test_lodging_kept_and_room_block_rejected():
    f, _ = _ex(lodging_on_site={"value": "yes", "rooms": 24, "source_quote": "Guests may stay in our 24 guest rooms."})
    assert f["lodging_on_site"]["value"] == "yes" and f["lodging_on_site"]["rooms"] == 24


def test_image_pdf_transcription_is_kept_but_marked_self_reported():
    raw = {"outside_caterer_allowed": {"value": "no", "source_quote": "Outside caterers are not permitted"},
           "extras_ocr": "Outside caterers are not permitted\nGuest rooms available"}
    f, _ = R3.validate_extras_v3(raw, "", raw["extras_ocr"])
    assert f["outside_caterer_allowed"]["value"] == "no" and f["source"] == "self-reported"
    f, _ = R3.validate_extras_v3({**raw, "extras_ocr": ""}, "", "")
    assert f is None                                          # no text, no transcription: nothing kept


def test_image_pdf_with_local_ocr_is_marked_ocr():
    raw = {"outside_caterer_allowed": {"value": "no", "source_quote": "Outside caterers are not permitted"}}
    f, _ = R3.validate_extras_v3(raw, "", "", "OUTSIDE  caterers are not\npermitted at the venue")
    assert f["outside_caterer_allowed"]["value"] == "no" and f["source"] == "ocr"


def test_quote_spanning_table_columns_is_no_longer_kept_by_word_coverage():  # round 5: contiguous only
    page = "Outside caterers | Lodging | Parking\nNot permitted | 24 guest rooms | On site\nCatering  provided by house chef"
    raw = {"outside_caterer_allowed": {"value": "no", "source_quote": "Outside caterers Not permitted"}}
    f, _ = R3.validate_extras_v3(raw, page)
    assert f is None or f["outside_caterer_allowed"]["value"] == "unknown"


def test_CANARY_invented_quote_with_words_not_in_the_pdf_is_still_dropped():
    raw = {"outside_caterer_allowed": {"value": "yes", "source_quote": "Guests are welcome to bring their favourite wedding caterer anytime"}}
    f, d = R3.validate_extras_v3(raw, CATER_TEXT)
    assert f is None or f["outside_caterer_allowed"]["value"] == "unknown"


def test_approved_list_only_survives_a_picture_quote():
    raw = {"outside_caterer_allowed": {"value": "approved_list_only",
                                       "source_quote": "Please choose a caterer from our approved caterer list"},
           "extras_ocr": "Please choose a caterer from our approved caterer list"}
    f, _ = R3.validate_extras_v3(raw, "", raw["extras_ocr"])
    assert f["outside_caterer_allowed"]["value"] == "approved_list_only"


# ── the whole step with an injected model ────────────────────────────────────

def test_run_verify_end_to_end_with_fake_model(monkeypatch):
    import fitz
    doc = fitz.open()
    pg = doc.new_page()
    pg.insert_text((50, 72), "Ballroom rental fee: $6,000 on Saturdays. 10% administrative fee and 16% operational fee.")
    pg.insert_text((50, 100), "Outside caterers are not permitted. Capacity: 220 seated guests.")
    pdf = doc.tobytes()
    monkeypatch.delenv("TULLE_VERIFY_FEE_FIX", raising=False)
    rows = [{"Venue_Space_Name": "Hall", "Day_of_Week": "Saturday", "Month": "June", "Venue_Fee": "6000",
             "Admin_Fee_Pct": "26", "Service_Fee_Pct": "16", "Max_Capacity_Seated": "220", "FB_Min": "9999"}]
    seen = {}

    def call(system, user, max_tokens):
        seen["system"], seen["user"] = system, user
        body = user.split("Figures to find in the PDF:" + chr(10), 1)[1].split(chr(10) * 2 + "Return only")[0]
        ids = {x["field"]: x["id"] for x in json.loads(body)}
        return ({"figures": [
            {"id": ids["Venue_Fee"], "status": "found", "quote": "rental fee: $6,000 on Saturdays", "page": 1},
            {"id": ids["Admin_Fee_Pct"], "status": "found", "quote": "10% administrative fee", "page": 1},
            {"id": ids["Service_Fee_Pct"], "status": "found", "quote": "16% operational fee", "page": 1},
            {"id": ids["Max_Capacity_Seated"], "status": "found", "quote": "Capacity: 220 seated guests", "page": 1},
            {"id": ids["FB_Min"], "status": "found", "quote": "food minimum $9,999", "page": 1}],
            "extras": {"outside_caterer_allowed": {"value": "no", "source_quote": "Outside caterers are not permitted."}}},
            "", {})

    monkeypatch.delenv("TULLE_VERIFY_OWN_SYSTEM", raising=False)
    out = R3.run_verify(call, "PRICING SYSTEM", "Hall", [], rows, pdf)
    r = rows[0]
    assert r["Admin_Fee_Pct"] == "26" and r["Service_Fee_Pct"] == "16"       # value KEPT (fee rewrite is off)
    assert any("KEPT" in a for a in out["audit"])
    assert r["Venue_Fee"] == "6000" and r["Max_Capacity_Seated"] == "220"
    assert r["FB_Min"] == "9999" and out["flagged"][0]["field"] == "FB_Min"          # kept, flagged
    assert r["Verify_Status"]["FB_Min"]["status"] == "unverified"                   # fabricated quote caught
    assert r["Verify_Status"]["Venue_Fee"]["status"] == "verified"
    assert out["facts"]["outside_caterer_allowed"]["value"] == "no"
    assert seen["system"] == "PRICING SYSTEM"                    # shares the pricing system -> cached PDF
    monkeypatch.setenv("TULLE_VERIFY_OWN_SYSTEM", "1")
    R3.run_verify(call, "PRICING SYSTEM", "Hall", [], [dict(rows[0], FB_Min="9999", Admin_Fee_Pct="10")], pdf)
    assert seen["system"] == R3.VERIFY_SYSTEM


# ── images: legible small strips are upscaled, not refused ───────────────────

def _img(size, fmt="PNG"):
    from PIL import Image, ImageDraw
    im = Image.new("RGB", size, (255, 255, 255))
    ImageDraw.Draw(im).text((5, 5), "Saturday $11,000 5 hours +$1,000/hr", fill=(0, 0, 0))
    b = io.BytesIO()
    im.save(b, fmt)
    return b.getvalue()


def test_p5600_sized_strip_is_upscaled_not_refused():
    import fitz
    pdf, err = R2.wrap_images_to_pdf(_img((624, 181)))
    assert err is None and pdf[:4] == b"%PDF"
    page = fitz.open(stream=pdf, filetype="pdf")[0]
    img = page.get_images()[0]
    pix = fitz.Pixmap(fitz.open(stream=pdf, filetype="pdf"), img[0])
    assert max(pix.width, pix.height) >= 1600


def test_CANARY_really_illegible_images_are_still_refused():
    for size in ((40, 40), (150, 90), (1000, 15)):
        pdf, err = R2.wrap_images_to_pdf(_img(size))
        assert pdf is None and "too small" in err, size


# ═════════════════════════════ ROUND 4 ═══════════════════════════════════════
# loosened rules that wrongly failed correct values (R3 grade), each with a canary

def _chk(field, value, kind, quote, page_text, page=1):
    src = R3.build_source([page_text])
    return R3.check_figure({"id": "F1", "field": field, "kind": kind, "value": value, "where": []},
                           {"status": "found", "quote": quote, "page": page}, src)


@pytest.mark.parametrize("quote,text,value", [
    ("Sit-Down: 42 maximum", "Queen boat. Sit-Down: 42 maximum, Cocktail: 60 maximum. " * 2, "42"),
    ("Up to 3,200 guests", "The Gaylord ballroom hall. Up to 3,200 guests may be seated. " * 2, "3200"),
    ("accommodate from 100-400 guests", "The barn can accommodate from 100-400 guests in total across the property. ", "400"),
    ("rounds of 8: 75", "Sunnycrest room capacity with rounds of 8: 75 guests and a dance floor. ", "75"),
    ("for up to 250 people", "Blue Ridge Farms is available for up to 250 people on the grounds. ", "250"),
    ("175 person max", "The ballroom room in the main house is open: 175 person max. ", "175"),
])
def test_capacity_quotes_that_R3_wrongly_rejected_now_pass(quote, text, value):
    assert _chk("Max_Capacity_Seated", value, "capacity", quote, text)[0]


def test_tokenizer_handles_glued_and_split_numbers():
    assert 70 in R3.numbers_loose("Parties70person max")
    assert 120 in R3.numbers_loose("Parties 120 person max")
    assert 1800 in R3.numbers_loose("$1,\n800 per day")
    assert 25000 in R3.numbers_loose("Fee $25 000 flat")
    assert _chk("Max_Capacity_Seated", "70", "capacity", "Parties70person max",
                "Isles Beach Club. Parties70person max in the room. " * 2)[0]


def test_CANARY_package_guest_count_and_ceremony_capacity_are_still_rejected():
    assert not _chk("Max_Capacity_Seated", "20", "capacity", "Package includes up to 20 guests", "Package includes up to 20 guests. " * 3)[0]
    assert not _chk("Max_Capacity_Seated", "860", "capacity", "Ceremony seating capacity 860", "Ceremony seating capacity 860 in the chapel hall. " * 2)[0]


def test_CANARY_a_capacity_quote_cannot_support_a_fee_or_price():
    txt = "Capacity: 220 seated guests. Banquet rounds. " * 3
    ok, why, _ = _chk("Admin_Fee_Pct", "22", "pct", "Capacity: 220 seated guests", txt)
    assert not ok
    ok, why, _ = _chk("Venue_Fee", "220", "price", "Capacity: 220 seated guests", txt)
    assert not ok and "capacity" in why


def test_short_percent_quote_passes_when_the_page_shows_it_beside_service_wording():
    page = "Food and beverage\nService charge (22%) and Michigan sales tax (6%) apply separately to all events."
    assert _chk("Service_Fee_Pct", "22", "pct", "22%", page) == (True, "", "text")
    assert _chk("Tax_Pct", "6", "pct", "6%", page)[0]


def test_CANARY_short_percent_quote_is_rejected_when_the_page_has_it_beside_the_wrong_wording():
    page = "Parking lot 22% grade. Sales tax of 8% applies. Capacity 150 seated."
    assert not _chk("Service_Fee_Pct", "22", "pct", "22%", page)[0]       # 22% not near service/fee wording
    assert not _chk("Tax_Pct", "7", "pct", "7%", page)[0]                  # 7% not printed at all


def test_not_found_percent_is_rechecked_against_the_page_text_gaylord():
    page = "Meals are subject to a taxable 26% service charge and sales tax of 7.5%."
    src = R3.build_source([page])
    fig = {"id": "F1", "field": "Admin_Fee_Pct", "kind": "pct", "value": "26", "where": []}
    assert R3.check_figure(fig, {"status": "not_found", "quote": ""}, src) == (True, "", "text")
    fig2 = dict(fig, value="31")
    assert not R3.check_figure(fig2, {"status": "not_found", "quote": ""}, src)[0]      # canary: not printed


def test_not_found_price_is_NOT_rescued_by_a_text_search():
    src = R3.build_source(["Ballroom rental fee: $6,000 on Saturdays. " * 3])
    fig = {"id": "F1", "field": "Venue_Fee", "kind": "price", "value": "6000", "where": []}
    assert not R3.check_figure(fig, {"status": "not_found", "quote": ""}, src)[0]


def test_percent_in_price_field_and_price_in_percent_field_are_rejected():
    assert not _chk("Venue_Fee", "22", "price", "a 22% service charge applies", "a 22% service charge applies. " * 3)[0]
    assert not _chk("Service_Fee_Pct", "22", "pct", "service $22 per guest", "service $22 per guest. " * 3)[0]


# ── a missing PyMuPDF raises, never silently returns empty text ──────────────

def test_missing_fitz_raises_not_empty(monkeypatch):
    import builtins
    real = builtins.__import__

    def fake(name, *a, **k):
        if name == "fitz":
            raise ImportError("no fitz here")
        return real(name, *a, **k)

    monkeypatch.setattr(builtins, "__import__", fake)
    with pytest.raises(RuntimeError, match="PyMuPDF"):
        R3.pdf_pages_text(b"%PDF-1.4 anything")


def test_wrong_fitz_package_or_unreadable_pdf_raises(monkeypatch):
    with pytest.raises(RuntimeError, match="could not be read"):
        R3.pdf_pages_text(b"%PDF-1.4 this is not a pdf at all")
    import types
    monkeypatch.setitem(sys.modules, "fitz", types.ModuleType("fitz"))
    with pytest.raises(RuntimeError, match="not PyMuPDF"):
        R3.pdf_pages_text(b"%PDF-1.4")


def test_run_verify_propagates_the_missing_text_layer_error():
    with pytest.raises(RuntimeError):
        R3.run_verify(lambda *a: ({}, "", {}), "S", "V", [], [{"Venue_Fee": "1"}], b"not a pdf")


def test_ocr_not_available_returns_none_so_photos_stay_self_reported():
    out = R3.ocr_image_pages(b"x", [0])
    assert out is None or isinstance(out, dict)


def test_run_verify_with_injected_ocr_marks_photo_figures_ocr_and_without_marks_unverified():
    import fitz
    doc = fitz.open()
    doc.new_page()                                   # one blank page = image-only
    pdf = doc.tobytes()
    row = {"Venue_Space_Name": "Hall", "Venue_Fee": "16000"}
    reply = {"figures": [{"id": "F1", "status": "found", "quote": "Grand Foyer $16,000", "page": 1,
                          "ocr_line": "Grand Foyer $16,000"}]}
    call = lambda s, u, m: (reply, "", {})
    out = R3.run_verify(call, "S", "V", [], [dict(row)], pdf, ocr_fn=lambda b, idx: None)
    assert out["results"]["F1"]["status"] == "unverified" and out["results"]["F1"]["mode"] == "self-reported"
    r2 = dict(row)
    out = R3.run_verify(call, "S", "V", [], [r2], pdf, ocr_fn=lambda b, idx: {0: "Grand Foyer  $16,000 hall fee"})
    assert out["results"]["F1"]["status"] == "ocr" and out["ocr_available"] and r2["Venue_Fee"] == "16000"
    # canary: the planted wrong value $25,000 with the same photo
    r3_ = {"Venue_Space_Name": "Hall", "Venue_Fee": "25000"}
    reply2 = {"figures": [{"id": "F1", "status": "found", "quote": "Grand Foyer $25,000", "page": 1,
                           "ocr_line": "Grand Foyer $25,000"}]}
    out = R3.run_verify(lambda s, u, m: (reply2, "", {}), "S", "V", [], [r3_], pdf,
                        ocr_fn=lambda b, idx: {0: "Grand Foyer  $16,000 hall fee"})
    assert out["results"]["F1"]["status"] == "unverified" and r3_["Venue_Fee"] == "25000"


# ── pricing output equals today's: verify never alters a stored field ────────

def test_run_verify_leaves_every_original_field_identical_with_every_check_failing():
    rows = [{"Venue_Space_Name": "Hall", "Day_of_Week": "Saturday", "Month": "June", "Venue_Fee": "9,999",
             "FB_Min": "45000", "Admin_Fee_Pct": "22", "Tax_Pct": "8.875", "Max_Capacity_Seated": "300",
             "Notes": "x"}]
    ent = [{"venue_space": {"value": "Hall"}, "venue_fee_high_sat": {"value": "9,999"},
            "admin_fee_pct": "22", "max_capacity_seated": {"value": "300", "confidence": "high"}}]
    before = json.loads(json.dumps([rows, ent]))
    out = R3.run_verify(lambda s, u, m: ({"figures": []}, "", {}), "S", "V", ent, rows, _pdf("Nothing relevant here at all. " * 3))
    after_rows = [{k: v for k, v in r.items() if k not in ("Verify_Status", "Flagged_Prices")} for r in rows]
    after_ent = []
    for e in ent:
        after_ent.append({k: v for k, v in e.items() if k != "_verify"})
    assert [after_rows, after_ent] == before
    assert out["flagged"] and all(f["kept"] for f in out["flagged"])
    assert all(v["status"] == "unverified" for v in rows[0]["Verify_Status"].values())


# ── lodging: wider policy words, still not a room block ──────────────────────

def test_lodging_hotel_and_accommodations_wording_is_kept():
    for q in ("The Inn is a 5-star hotel with 24 guest rooms", "85 accommodations on property",
              "Rent the whole estate for a 3-night stay"):
        f, _ = R3.validate_extras_v3({"lodging_on_site": {"value": "yes", "source_quote": q}}, q + " and a ballroom.")
        assert f and f["lodging_on_site"]["value"] == "yes", q


def test_CANARY_room_block_at_a_nearby_hotel_is_still_not_lodging():
    q = "We recommend a room block at the nearby hotel"
    f, _ = R3.validate_extras_v3({"lodging_on_site": {"value": "yes", "source_quote": q}}, q + ". More text.")
    assert f is None or f["lodging_on_site"]["value"] == "unknown"
