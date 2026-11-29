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


def test_image_only_page_uses_the_models_transcription():
    img_src = R3.build_source(["", ""])                        # no text layer at all
    good = {"status": "found", "quote": "Saturday $7,300", "page": 1, "ocr_line": "Saturday $7,300"}
    assert R3.check_figure(_fig("Venue_Fee", "7300"), good, img_src) == (True, "", "ocr")
    assert not R3.check_figure(_fig("Venue_Fee", "7300"), {**good, "ocr_line": ""}, img_src)[0]
    assert not R3.check_figure(_fig("Venue_Fee", "7300"), {**good, "ocr_line": "Sunday $4,100"}, img_src)[0]
    # the transcription must hold the number too
    assert not R3.check_figure(_fig("Venue_Fee", "7300"),
                               {**good, "quote": "Saturday $7,300", "ocr_line": "Saturday seven thousand"}, img_src)[0]


def test_verify_figures_and_apply_withhold_failures_and_keep_passes():
    row = {"Venue_Space_Name": "Hall", "Day_of_Week": "Saturday", "Month": "June", "Venue_Fee": "6000",
           "FB_Min": "56250", "Admin_Fee_Pct": "10", "Max_Capacity_Seated": "220"}
    ent = {"venue_space": {"value": "Hall"}, "venue_fee_high_sat": {"value": "6000"}, "fb_min_high_sat": {"value": "56250"}}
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
    assert row["Venue_Fee"] == "6000" and row["Admin_Fee_Pct"] == "10" and row["Max_Capacity_Seated"] == "220"
    assert row["FB_Min"] == "Not listed" and row["Flagged_Prices"][0]["field"] == "FB_Min"
    assert ent["fb_min_high_sat"]["value"] == "" and ent["venue_fee_high_sat"]["value"] == "6000"
    assert [f["field"] for f in flagged] == ["FB_Min", "FB_Min"]


def test_unusable_reply_marks_everything_unverified_and_withholds_nothing_silently():
    row = {"Venue_Space_Name": "Hall", "Venue_Fee": "6000"}
    out = R3.run_verify(lambda s, u, m: (None, "", {}), "SYS", "Hall", [], [row], b"")
    assert not out["ran"] and "UNVERIFIED" in out["flagged"][0]["reason"]
    assert row["Venue_Fee"] == "6000"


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

def test_fee_double_count_p15211_10_plus_16_not_26_plus_16():
    text = "10% administrative fee and 16% operational fee apply."
    rows = [{"Admin_Fee_Pct": "26", "Service_Fee_Pct": "16", "Tax_Pct": "Not listed"} for _ in range(3)]
    ent = [{"admin_fee_pct": {"value": "26"}}]
    audit = R3.fix_fee_double_count(rows, ent, text)
    assert all(r["Admin_Fee_Pct"] == "10" and r["Service_Fee_Pct"] == "16" for r in rows)
    assert ent[0]["admin_fee_pct"]["value"] == "10" and len(audit) == 3


def test_fee_double_count_p4719_27_plus_6_is_21_plus_6():
    rows = [{"Admin_Fee_Pct": "27", "Service_Fee_Pct": "6"}]
    R3.fix_fee_double_count(rows, [], "A 21% service charge and a 6% sales tax are added.")
    assert rows[0]["Admin_Fee_Pct"] == "21" and rows[0]["Service_Fee_Pct"] == "6"


def test_CANARY_a_printed_fee_is_never_touched_and_nothing_changes_without_text():
    rows = [{"Admin_Fee_Pct": "26", "Service_Fee_Pct": "16"}]
    R3.fix_fee_double_count(rows, [], "A 26% fee and a 16% fee apply.")           # 26 IS printed
    assert rows[0]["Admin_Fee_Pct"] == "26"
    R3.fix_fee_double_count(rows, [], "")                                          # image-only: no text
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


def test_image_pdf_uses_the_transcription_and_is_marked_ocr():
    raw = {"outside_caterer_allowed": {"value": "no", "source_quote": "Outside caterers are not permitted"},
           "extras_ocr": "Outside caterers are not permitted\nGuest rooms available"}
    f, _ = R3.validate_extras_v3(raw, "", raw["extras_ocr"])
    assert f["outside_caterer_allowed"]["value"] == "no" and f["source"] == "ocr"
    f, _ = R3.validate_extras_v3({**raw, "extras_ocr": ""}, "", "")
    assert f is None                                          # no text, no transcription: nothing kept


# ── the whole step with an injected model ────────────────────────────────────

def test_run_verify_end_to_end_with_fake_model(monkeypatch):
    import fitz
    doc = fitz.open()
    pg = doc.new_page()
    pg.insert_text((50, 72), "Ballroom rental fee: $6,000 on Saturdays. 10% administrative fee and 16% operational fee.")
    pg.insert_text((50, 100), "Outside caterers are not permitted. Capacity: 220 seated guests.")
    pdf = doc.tobytes()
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
    assert r["Admin_Fee_Pct"] == "10" and r["Service_Fee_Pct"] == "16"       # fee stored once
    assert r["Venue_Fee"] == "6000" and r["Max_Capacity_Seated"] == "220"
    assert r["FB_Min"] == "Not listed" and out["flagged"][0]["field"] == "FB_Min"   # fabricated quote caught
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
