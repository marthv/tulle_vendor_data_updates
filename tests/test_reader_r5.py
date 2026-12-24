"""Tests for reader round 5 (2026-11-29): capacity from package/booked lines, occupancy tax, contiguous
extras quotes, pip-only OCR (rapidocr-onnxruntime), headline vs detail rows. No network, no model calls.
Every rule has a CANARY (a planted bad case): if a canary passes, the test is broken (12.6f)."""
import os
import sys

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
os.environ.setdefault("XANO_MACHINE_SECRET", "x")

import reader_r3 as R3


def _fig(field, value, kind, fid="F1"):
    return {"id": fid, "field": field, "kind": kind, "value": value, "where": []}


def _check(field, value, kind, quote, page_text, ocr_line="", ocr_pages=None):
    src = R3.build_source([page_text], ocr_pages)
    item = {"status": "found", "quote": quote, "page": 1, "ocr_line": ocr_line}
    return R3.check_figure(_fig(field, value, kind), item, src)


# ── 1. capacity ──────────────────────────────────────────────────────────────

VISTA = ("Queen Elegance Package\nSuperior Queen Package\nAll inclusive price for up to 20 guests: $4,400**\n"
         "All inclusive price for up to 20 guests: $5,400**\nVista Queen Package\n")


def test_CANARY_package_up_to_20_guests_is_not_a_capacity():
    ok, why, _ = _check("Max_Capacity_Seated", "20", "capacity", "up to 20 guests", VISTA)
    assert not ok and why == R3.BAD_CAPACITY


@pytest.mark.parametrize("quote", [
    "Meal for 4 guests", "Meal for 40 guests on a dining cruise",       # Vista Star
    "2 to 20 guests", "21 to 30 guests", "50 - 80 person guest counts only",   # Drakewood, Loft Lucia
    "Beacon Hill Ballroom 100 booked guests",                           # booked headcount
    "Room Number/Setup 100", "Sample wedding for 100 guests", "Package includes 80 guests"])
def test_CANARY_non_capacity_quotes_are_rejected(quote):
    ok, why, _ = _check("Max_Capacity_Seated", "100", "capacity", quote, quote)
    assert not ok


def test_real_capacities_still_pass():
    text = "The Gaylord Ballroom. Seating for up to 120 guests. Sit-Down: 42 maximum. Capacity of up to 200 guests."
    for quote, val in (("Seating for up to 120 guests", "120"), ("Sit-Down: 42 maximum", "42"),
                       ("Capacity of up to 200 guests", "200")):
        assert _check("Max_Capacity_Seated", val, "capacity", quote, text)[0], quote


def test_weak_up_to_guests_passes_when_its_context_is_a_room_line():
    text = "Gorrono Ranch pavilion. Hosts weddings of up to 3,200 guests. Open year round on the mesa. " * 2
    assert _check("Max_Capacity_Seated", "3200", "capacity", "up to 3,200 guests", text)[0]


# ── 2. occupancy / lodging tax ───────────────────────────────────────────────

ZENDA_OCR = "Event/Wedding Venue Fee based on 150 guests $10,000.00\nIndio Transit Occupancy Tax 13% $1,989.00"


def test_CANARY_occupancy_tax_is_not_a_venue_tax_even_if_the_quote_omits_the_number():
    # the model quoted only the label; its transcription of the line carries the 13%
    ok, why, _ = _check("Tax_Pct", "13", "pct", "Indio Transit Occupancy Tax", "x", ocr_line="Indio Transit Occupancy Tax 13% $1,989.00")
    assert not ok and why == R3.BAD_TAX


@pytest.mark.parametrize("line", ["Transient Occupancy Tax 14%", "Lodging tax 12%", "Hotel room tax 10.5%", "Bed tax 6%"])
def test_CANARY_lodging_style_taxes_rejected(line):
    ok, why, _ = _check("Tax_Pct", line.split()[-1].rstrip("%"), "pct", line, line)
    assert not ok and why == R3.BAD_TAX


def test_sales_tax_still_passes():
    text = "Service charge 22% and Michigan sales tax 6% apply separately."
    assert _check("Tax_Pct", "6", "pct", "Michigan sales tax 6%", text)[0]
    # a lodging tax printed elsewhere on the page does not poison the sales tax line
    both = text + "\nTransient occupancy tax 13% on guest rooms."
    assert _check("Tax_Pct", "6", "pct", "Michigan sales tax 6%", both)[0]


def test_percent_context_rescue_cannot_verify_an_occupancy_tax():
    src = R3.build_source(["Indio Transit Occupancy Tax 13% $1,989.00 and more words to pass the text threshold"])
    assert not R3._pct_context_hit(_fig("Tax_Pct", "13", "pct"), src)[0]


def _tax_case():
    summary = [{"venue_space": {"value": "Estate"}, "admin_fee_pct": {"value": ""}}]
    rows = [{"Venue_Space_Name": "Estate", "Venue_Fee": "10000", "Tax_Pct": "13", "Max_Capacity_Seated": ""}]
    return summary, rows


def test_occupancy_tax_value_is_removed_and_recorded_by_default(monkeypatch):
    monkeypatch.delenv("TULLE_VERIFY_KEEP_BAD_VALUES", raising=False)
    summary, rows = _tax_case()
    figs, refs = R3.collect_figures(summary, rows)
    src = R3.build_source(["x"])
    reply = {"figures": [{"id": f["id"], "status": "found", "quote": "Indio Transit Occupancy Tax",
                          "ocr_line": "Indio Transit Occupancy Tax 13% $1,989.00", "page": 1} for f in figs]}
    res = R3.verify_figures(figs, reply, src)
    flagged = R3.apply_verification(figs, refs, res)
    assert rows[0]["Tax_Pct"] == "" and rows[0]["Venue_Fee"] == "10000"       # only the tax went
    assert rows[0]["Verify_Status"]["Tax_Pct"]["status"] == "removed"
    assert rows[0]["Verify_Status"]["Tax_Pct"]["removed_value"] == "13"
    assert any(x["field"] == "Tax_Pct" and x["status"] == "removed" and x["kept"] is False for x in flagged)


def test_kill_switch_keeps_the_bad_value(monkeypatch):
    monkeypatch.setenv("TULLE_VERIFY_KEEP_BAD_VALUES", "1")
    summary, rows = _tax_case()
    figs, refs = R3.collect_figures(summary, rows)
    reply = {"figures": [{"id": f["id"], "status": "found", "quote": "Occupancy Tax 13%", "page": 1} for f in figs]}
    R3.apply_verification(figs, refs, R3.verify_figures(figs, reply, R3.build_source(["x"])))
    assert rows[0]["Tax_Pct"] == "13"


def test_could_not_verify_never_removes_a_value(monkeypatch):
    monkeypatch.delenv("TULLE_VERIFY_KEEP_BAD_VALUES", raising=False)
    summary = [{"venue_space": {"value": "A"}, "max_capacity_seated": {"value": "100"}}]
    rows = [{"Venue_Space_Name": "A", "Venue_Fee": "5000", "Tax_Pct": "8", "Max_Capacity_Seated": "100"}]
    figs, refs = R3.collect_figures(summary, rows)
    R3.apply_verification(figs, refs, R3.verify_figures(figs, {"figures": []}, R3.build_source(["x"])))
    assert rows[0]["Venue_Fee"] == "5000" and rows[0]["Tax_Pct"] == "8" and rows[0]["Max_Capacity_Seated"] == "100"
    assert summary[0]["max_capacity_seated"]["value"] == "100"


def test_package_capacity_is_removed_from_t36_and_t37(monkeypatch):
    monkeypatch.delenv("TULLE_VERIFY_KEEP_BAD_VALUES", raising=False)
    summary = [{"venue_space": {"value": "Star"}, "max_capacity_seated": {"value": "40"}}]
    rows = [{"Venue_Space_Name": "Star", "Max_Capacity_Seated": "40"}]
    figs, refs = R3.collect_figures(summary, rows)
    reply = {"figures": [{"id": f["id"], "status": "found", "quote": "Meal for 40 guests", "page": 1} for f in figs]}
    src = R3.build_source(["Meal for 40 guests on a dining cruise. " * 3])
    R3.apply_verification(figs, refs, R3.verify_figures(figs, reply, src))
    assert rows[0]["Max_Capacity_Seated"] == "" and summary[0]["max_capacity_seated"]["value"] == ""


# ── 3. extras quotes must be contiguous ──────────────────────────────────────

GOLF = ("Lake Forest Golf Club hosts weddings. The clubhouse ballroom seats 180 guests. Catering is provided by "
        "the club kitchen. Our guest suites are not offered. Parking is on site and the property has a "
        "wedding party on property during the day. Overnight stays are available at nearby hotels.\n")


def test_CANARY_invented_sentence_made_of_words_from_the_pdf_is_rejected():
    raw = {"lodging_on_site": {"value": "yes",
                               "source_quote": "Overnight guest suites are available for the wedding party on property"}}
    f, _ = R3.validate_extras_v3(raw, GOLF)
    assert f is None or f.get("lodging_on_site", {}).get("value") != "yes"


def test_CANARY_table_column_word_soup_is_rejected_now():
    page = "Outside caterers | Lodging | Parking\nNot permitted | 24 guest rooms | On site\n"
    raw = {"outside_caterer_allowed": {"value": "no", "source_quote": "Outside caterers Not permitted"}}
    f, _ = R3.validate_extras_v3(raw, page)
    assert f is None or f["outside_caterer_allowed"]["value"] == "unknown"


def test_contiguous_quote_with_other_spacing_and_case_is_kept():
    text = "Outside   CATERERS are not\npermitted at this venue."
    raw = {"outside_caterer_allowed": {"value": "no", "source_quote": "outside caterers are not permitted"}}
    f, _ = R3.validate_extras_v3(raw, text)
    assert f["outside_caterer_allowed"]["value"] == "no"


def test_CANARY_self_reported_transcription_is_ignored_for_a_text_pdf():
    raw = {"lodging_on_site": {"value": "yes", "source_quote": "The inn has 12 guest rooms on the property"},
           "extras_ocr": "The inn has 12 guest rooms on the property"}
    f, _ = R3.validate_extras_v3(raw, GOLF, raw["extras_ocr"], "", allow_self_reported=False)
    assert f is None or f.get("lodging_on_site", {}).get("value") != "yes"
    f2, _ = R3.validate_extras_v3(raw, GOLF, raw["extras_ocr"], "", allow_self_reported=True)
    assert f2["lodging_on_site"]["value"] == "yes" and f2["source"] == "self-reported"


# ── 4. OCR: pip-only engine ──────────────────────────────────────────────────

fitz = pytest.importorskip("fitz")


def _image_pdf(lines, size=(900, 500)):
    """A PDF whose only page is a picture of text (no text layer)."""
    PIL = pytest.importorskip("PIL.Image")
    from PIL import Image, ImageDraw, ImageFont
    import io
    img = Image.new("RGB", size, "white")
    d = ImageDraw.Draw(img)
    try:
        font = ImageFont.truetype("arial.ttf", 44)
    except Exception:
        try:
            font = ImageFont.truetype("DejaVuSans.ttf", 44)
        except Exception:
            font = ImageFont.load_default()
    for i, ln in enumerate(lines):
        d.text((30, 30 + i * 80), ln, fill="black", font=font)
    buf = io.BytesIO()
    img.save(buf, "PNG")
    doc = fitz.open()
    page = doc.new_page(width=size[0], height=size[1])
    page.insert_image(page.rect, stream=buf.getvalue())
    return doc.tobytes()


def test_rapidocr_is_importable_without_a_system_binary():
    pytest.importorskip("rapidocr_onnxruntime")
    assert R3._ocr_engine() is not None


def test_ocr_reads_a_picture_and_verifies_a_photo_figure():
    pytest.importorskip("rapidocr_onnxruntime")
    pdf = _image_pdf(["GRAND FOYER ROOM", "Venue fee $16,000", "Ceremony add on $3,000"])
    pages = R3.ocr_image_pages(pdf, [0])
    assert pages and "16,000" in pages[0]
    src = R3.build_source([""], pages)
    ok, why, mode = R3.check_figure(_fig("Venue_Fee", "16000", "price"),
                                    {"status": "found", "quote": "Venue fee $16,000", "page": 1}, src)
    assert ok and mode == "ocr"


def test_CANARY_photo_number_not_in_the_ocr_is_not_verified():
    pytest.importorskip("rapidocr_onnxruntime")
    pdf = _image_pdf(["GRAND FOYER ROOM", "Venue fee $16,000"])
    src = R3.build_source([""], R3.ocr_image_pages(pdf, [0]))
    ok, _why, mode = R3.check_figure(_fig("Venue_Fee", "99999", "price"),
                                     {"status": "found", "quote": "Venue fee $99,999", "page": 1,
                                      "ocr_line": "Venue fee $99,999"}, src)
    assert not ok and mode != "ocr"


def test_CANARY_model_only_transcription_is_self_reported_not_verified():
    src = R3.build_source([""], None)
    ok, _why, mode = R3.check_figure(_fig("Venue_Fee", "16000", "price"),
                                     {"status": "found", "quote": "Venue fee $16,000", "page": 1,
                                      "ocr_line": "Venue fee $16,000"}, src)
    assert not ok and mode == "self-reported"


def test_ocr_unavailable_returns_none_not_an_error(monkeypatch):
    monkeypatch.setattr(R3, "_ocr_engine", lambda: None)
    assert R3.ocr_image_pages(b"%PDF-1.4", [0]) is None


def test_ocr_clean_fixes_dollar_and_zero_misreads_only():
    assert R3.ocr_clean("S3,500 VENUE FEE\nS10O PP") == "$3,500 VENUE FEE\n$100 PP"
    assert "SALE" in R3.ocr_clean("SALE 5 OFF") and R3.ocr_clean("Suite 12") == "Suite 12"


def test_requirements_lists_the_pip_only_ocr_engine():
    reqs = open(os.path.join(ROOT, "requirements.txt"), encoding="utf8").read()
    assert "rapidocr-onnxruntime" in reqs and "pytesseract" not in reqs


# ── 5. headline vs detail rows (P4331) ───────────────────────────────────────

def _nhm():
    summary = [{"venue_space": {"value": "Grand Foyer + 1 Mammal Hall"}, "venue_fee_high_sat": {"value": 25000}},
               {"venue_space": {"value": "Rotunda"}, "venue_fee_high_sat": {"value": ""}},
               {"venue_space": {"value": "Commons Theater + Lobby + Welcome Center + Gallery + Plaza"},
                "venue_fee_high_sat": {"value": 25000}}]
    rows = [{"Venue_Space_Name": "Grand Foyer + 1 Mammal Hall", "Venue_Fee": "16000"},
            {"Venue_Space_Name": "Rotunda", "Venue_Fee": "9000"},
            {"Venue_Space_Name": "Commons Theater + Lobby + Welcome Center + Gallery + Plaza", "Venue_Fee": "25000"}]
    return summary, rows


def test_nhm_headline_with_the_document_maximum_is_corrected(monkeypatch):
    monkeypatch.delenv("TULLE_VERIFY_KEEP_HEADLINE", raising=False)
    summary, rows = _nhm()
    audit = R3.reconcile_headline(summary, rows)
    assert summary[0]["venue_fee_high_sat"]["value"] == "16000" and len(audit) == 1
    assert summary[2]["venue_fee_high_sat"]["value"] == 25000      # a matching headline is untouched
    assert summary[1]["venue_fee_high_sat"]["value"] == ""          # an empty headline is not invented


def test_CANARY_headline_matching_a_detail_row_is_never_changed():
    summary = [{"venue_space": {"value": "Hall"}, "venue_fee_high_sat": {"value": 9000}, "venue_fee_low_sat": {"value": 4000}}]
    rows = [{"Venue_Space_Name": "Hall", "Venue_Fee": "9000", "Month": "Jun"},
            {"Venue_Space_Name": "Hall", "Venue_Fee": "4000", "Month": "Jan"}]
    assert R3.reconcile_headline(summary, rows) == []
    assert summary[0]["venue_fee_high_sat"]["value"] == 9000 and summary[0]["venue_fee_low_sat"]["value"] == 4000


def test_headline_fix_kill_switch(monkeypatch):
    monkeypatch.setenv("TULLE_VERIFY_KEEP_HEADLINE", "1")
    summary, rows = _nhm()
    audit = R3.reconcile_headline(summary, rows)
    assert summary[0]["venue_fee_high_sat"]["value"] == 25000 and audit and "KEPT" in audit[0]


def test_run_verify_end_to_end_with_injected_ocr_and_model(monkeypatch):
    monkeypatch.delenv("TULLE_VERIFY_KEEP_HEADLINE", raising=False)
    monkeypatch.delenv("TULLE_VERIFY_KEEP_BAD_VALUES", raising=False)
    pdf = _image_pdf(["GRAND FOYER 1 MAMMAL HALL", "$16,000"])
    summary, rows = _nhm()

    def ocr_fn(_b, _idx):
        return {0: "GRAND FOYER + 1 MAMMAL HALL $16,000\nROTUNDA $9,000\nCOMMONS THEATER $25,000"}

    def call(_system, user, _max):
        import re
        ids = re.findall(r'"id":\s*"(F\d+)"', user) or ["F1", "F2", "F3"]
        quotes = {"16000": "$16,000", "9000": "$9,000", "25000": "$25,000"}
        figs = []
        for m in re.finditer(r'(F\d+)[^\n]*?value[^\n]*?(\d{4,5})', user):
            figs.append({"id": m.group(1), "status": "found", "quote": quotes.get(m.group(2), ""), "page": 1})
        return {"figures": figs, "extras": {}}, "", {}

    out = R3.run_verify(call, "SYS", "Natural History Museum", summary, rows, pdf, ocr_fn=ocr_fn)
    assert summary[0]["venue_fee_high_sat"]["value"] == "16000"
    assert any("matches none of its own detail rows" in a for a in out["audit"])
