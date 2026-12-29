"""2026-12-29: the wordings and the plain cases the cards missed on 68 real posts (10-30 to 12-19). The report wordings are
the real ones with names replaced; every venue, address, domain and file here is made up. Attack cases included."""
import itertools

import pytest

import cards
import data_fix
import wrong_pdf
from test_data_fix_1227 import W, FILL
from test_wrong_pdf_1227 import VENUES, World, pdf

LONG = "Ceremony and reception details. " * 8
MINE = "Quillfern Hollow Barn\nPricing 2027\n40 Lantern Rd, Columbus, OH 43004\nSaturday rental $4,000. " + LONG
OTHER_PLACE = "Ostrander Mill\nWedding packages\n88 Quarry Bend Rd, Millbrook, NY 12545\nwww.ostrandermill.example\n$5,000 " + LONG
EMAIL_NOTE = ("Thank you for reaching out. We relocated and are rebuilding. Unfortunately we would not be able to offer to "
              "host this wedding at this time. Kindest regards")
CUT = "\n".join(["Sales kit", "Beverage Pac", "WINE SELECTIO", "BEER SELECTIO", "PREMIU", "All drinks per perso",
                 "Servic", "Gratuit", "Coordinato"] * 2) + "\n" + LONG


# --- wordings -----------------------------------------------------------------------------------------------------
@pytest.mark.parametrize("details,kind", [
    ("Error in viewing the pricing", "wont_open"),
    ("document not visible", "wont_open"),
    ("document not available", "wont_open"),
    ("“no preview available”", "wont_open"),
    ("No pricing (blank pdf)", "wont_open"),
    ("This is not pricing, this is an email saying they can't do someone's wedding.", "not_sheet"),
    ("the venue is incorrect. the pricing doc is for ostrander mill house, but the venue listed says Quillfern Camp which "
     "are different venues", "wrong_venue"),
])
def test_missed_pdf_wordings(details, kind):
    got = wrong_pdf.parse(f"reported an issue with Quillfern Hollow Barn (V1) .\n Details: {details}")
    assert got and got["kind"] == kind


@pytest.mark.parametrize("details,kind", [
    ("This is 2025 pricing, not 2027", "price"),
    ("Out of date", "price"),
    ("Inaccurate pricing", "price"),
    ("Seattle not Michigan", "location"),
    ("this is in TX. showing up on Long island map", "location"),
])
def test_missed_price_and_location_wordings(details, kind):
    assert data_fix.classify(details) == kind


@pytest.mark.parametrize("details", [
    "No price", "No pricing", "no pricing", "Very incomplete pricing", "Incomplete pricing - No rental fee",
    "Incomplete pricing - Menu only", "No pdf pricing", "Menu only", "there is no pricing", "no venue fee",
    "Incomplete pricing - no room rental fee or minimum",
    "this is only about food cost not venue cost and no food min", "they closed", "permananty closed",
    "The venue can accommodate up to 500 people"])
def test_reports_that_are_not_ours_still_make_no_card(details):
    post = f"reported an issue with Quillfern Hollow Barn (V1) .\n Details: {details}"
    assert wrong_pdf.parse(post) is None and data_fix.classify(details) is None


# --- the form that sends no name -----------------------------------------------------------------------------------
def test_a_post_with_no_name_is_not_a_name_mismatch(monkeypatch, tmp_path):
    w = World(monkeypatch, tmp_path, [pdf(11, "P1", "V1")], {"P1": MINE})
    assert w.report("V1", "The pdf is for a different venue", name="undefined") == "feedback:wrong-pdf:proposed"


# --- the wrong file, said plainly, never with Approve --------------------------------------------------------------
def test_another_place_we_do_not_list_is_called_wrong_with_no_approve(monkeypatch, tmp_path):
    w = World(monkeypatch, tmp_path, [pdf(11, "P1", "V1")], {"P1": OTHER_PLACE})
    w.report("V1", "The pdf is for a different venue")
    p = w.card()
    t = w.text(p)
    assert "may be the wrong file" in t and "Edit" in t and "tb_approve" not in w.buttons(p)
    assert w.press(p) != "approved:applied" and not w.posted


@pytest.mark.parametrize("text", [
    "Quillfern weddings\nwww.quillfern.example\nSaturday $4,000 " + LONG,       # a short trading name and its own domain
    "Wedding package\nAll packages include a suite\n$2,000 " + LONG,            # no name, no other address or domain
    MINE + "\nAlso see www.ostrandermill.example",                                 # ours, with another site mentioned
    "Hollow weddings\n88 Quarry Bend Rd, Millbrook, NY 12545\n$5,000 " + LONG,          # one of our words: can't tell
    "Saturday $4,000\nbooked through www.honeybook.com " + LONG,                # a booking platform is not another venue
])
def test_a_file_that_may_be_ours_is_never_called_wrong(monkeypatch, tmp_path, text):
    w = World(monkeypatch, tmp_path, [pdf(11, "P1", "V1")], {"P1": text})
    w.report("V1", "The pdf is for a different venue")
    assert "may be the wrong file" not in w.text(w.card()) and "tb_approve" not in w.buttons(w.card())


def test_the_operator_after_by_is_not_the_venue(monkeypatch, tmp_path):
    listing = dict(VENUES[0], Name="The Vellum by Harbor Kitchen")
    got = {"state": "text", "text": "Ostrander brochure\n88 Quarry Bend Rd, Millbrook, NY 12545\nharbor kitchen catering\n$1 "
                                    + LONG, "pages": 4}
    assert wrong_pdf.check(listing, got, [])["verdict"] == "likely_other"


def test_a_restaurant_under_its_short_name_is_a_match():
    listing = dict(VENUES[0], Name="The Quillet Restaurant")
    got = {"state": "text", "text": "The Quillet banquets\nwww.quilletfood.example\n$40 per person " + LONG, "pages": 2}
    assert wrong_pdf.check(listing, got, [])["verdict"] == "match"


# --- will not open --------------------------------------------------------------------------------------------------
def test_a_file_that_opens_says_so_and_does_not_talk_about_the_venue(monkeypatch, tmp_path):
    w = World(monkeypatch, tmp_path, [pdf(11, "P1", "V1")], {"P1": MINE})
    w.report("V1", "document not visible")
    t = w.text(w.card())
    assert "open" in t and "fit this venue" not in t and "tb_approve" not in w.buttons(w.card())


def test_a_stub_stays_a_stub_when_an_old_price_reading_names_the_venue():
    got = {"state": "text", "text": "Discover Quillfern", "pages": 1, "size": 2188}
    c = wrong_pdf.check_for("wont_open", VENUES[0], got, [VENUES[0]["Name"]])
    assert c["stub"] and c["verdict"] == "unsure"


def test_a_stub_is_not_called_readable():
    c = wrong_pdf.check_for("wont_open", VENUES[0], {"state": "text", "text": "Discover Quillfern", "pages": 1,
                                                     "size": 2188}, [])
    assert c["verdict"] == "unsure" and "empty placeholder" in " ".join(c["saw"])
    c = wrong_pdf.check_for("wont_open", VENUES[0], {"state": "text", "text": "", "pages": 3, "size": 900000}, [])
    assert c["verdict"] == "unsure" and "empty placeholder" not in " ".join(c["saw"])


# --- not a price sheet ----------------------------------------------------------------------------------------------
def test_a_short_message_with_no_amounts_is_called_so_with_no_approve(monkeypatch, tmp_path):
    w = World(monkeypatch, tmp_path, [pdf(11, "P1", "V1")], {"P1": EMAIL_NOTE})
    w.report("V1", "This is not pricing, this is an email")
    assert "likely not a price sheet" in w.text(w.card()) and "tb_approve" not in w.buttons(w.card())


@pytest.mark.parametrize("money", ["$4,000", "6,500 USD", "Saturday 6500", "€38.100", "95++ per person"])
def test_any_amount_stops_the_not_a_price_sheet_call(money):
    c = wrong_pdf.check_for("not_sheet", VENUES[0], {"state": "text", "text": EMAIL_NOTE + " " + money, "pages": 1}, [])
    assert "likely not a price sheet" not in " ".join(c["saw"])


# --- cropped --------------------------------------------------------------------------------------------------------
def test_words_cut_off_at_line_ends_are_called_cropped(monkeypatch, tmp_path):
    w = World(monkeypatch, tmp_path, [pdf(11, "P1", "V1")], {"P1": CUT})
    w.report("V1", "Cropped PDF")
    t = w.text(w.card())
    assert "likely cropped" in t and "tb_approve" not in w.buttons(w.card()) and not w.posted


@pytest.mark.parametrize("text", [MINE, "\n".join(["Cocktail service", "Rent the barn", "Meet the coordinator",
                                                   "We will select", "Six pack", "Our center", "Please enter",
                                                   "Come and celebrate", "Parking information", "We entertain"] * 3)])
def test_a_whole_file_is_not_called_cropped(monkeypatch, tmp_path, text):
    w = World(monkeypatch, tmp_path, [pdf(11, "P1", "V1")], {"P1": text})
    w.report("V1", "Cropped PDF")
    t = w.text(w.card())
    assert "likely cropped" not in t and "tell whether it is cropped" in t


# --- location: the listing already says it -------------------------------------------------------------------------
@pytest.mark.parametrize("details", ["Location is pinning to Cape May New Jersey, but this venue is in Ohio",
                                     "Columbus not Michigan", "this is in OH. showing up on Long island map",
                                     "the state is incorrect. this venue is in ohio, not vermont"])
def test_listing_already_says_what_the_report_says(monkeypatch, tmp_path, details):
    w = W(monkeypatch, tmp_path, text=FILL)
    w.report("V1", details)
    p = w.card()
    assert "no listing change" in w.text(p) and "map pin" in w.text(p) and "tb_approve" not in w.buttons(p)


@pytest.mark.parametrize("details", ["this is in Texas, showing up on the wrong map",          # listing says Ohio
                                     "the address is wrong, this venue is in Ohio",            # about the address
                                     "wrong city, it is in Dayton Ohio, showing on the map",
                                     "this is not in Ohio"])
def test_listing_is_not_vouched_for_when_the_report_disputes_it(monkeypatch, tmp_path, details):
    w = W(monkeypatch, tmp_path, text=FILL)
    w.report("V1", details)
    assert "no listing change" not in w.text(w.card())


# --- price ----------------------------------------------------------------------------------------------------------
ROW = {"id": 1, "VENDOR_ID": "V1", "PDF_ID": "P1", "Venue_Space_Name": "Barn",
       "Venue_Fee_on_a_Peak_Season_Saturday": 4000}


def test_every_stored_figure_printed_is_said(monkeypatch, tmp_path):
    w = W(monkeypatch, tmp_path, text="Atrium $4,000 Seated 80\n" + FILL, prices=[ROW])
    w.report("V1", "Inaccurate pricing")
    t = w.text(w.card())
    assert "Every figure we store" in t and "newer file" in t and "tb_approve" not in w.buttons(w.card())


def test_euros_are_read(monkeypatch, tmp_path):
    w = W(monkeypatch, tmp_path, text="Full buyout 38.100 € for 90 guests\n" + FILL,
          prices=[dict(ROW, Venue_Fee_on_a_Peak_Season_Saturday=None,
                       Food_and_Beverage_Min_on_a_Peak_Season_Saturday=38100)])
    w.report("V1", "The pricing intelligence is double counting the food and beverage and rental fee")
    assert "Every figure we store" in w.text(w.card())


@pytest.mark.parametrize("text,details", [
    ("Atrium $4,000\n" + FILL, "the venue fee is wrong and underestimated by $1,000"),   # disputes the figure itself
    ("Atrium $4,500\n" + FILL, "Out of date"),                                          # ours is not printed
])
def test_a_disputed_or_missing_figure_is_not_vouched_for(monkeypatch, tmp_path, text, details):
    w = W(monkeypatch, tmp_path, text=text, prices=[ROW])
    w.report("V1", details)
    assert "Every figure we store" not in w.text(w.card())


def test_a_wrong_year_label_is_said(monkeypatch, tmp_path):
    w = W(monkeypatch, tmp_path, text="Fri, Oct 10, 2025 email\nServices start at 8k\n" + FILL)
    w.report("V1", "This is 2025 pricing, not 2027")
    t = w.text(w.card())
    assert "year label" in t and "2025" in t and "tb_approve" not in w.buttons(w.card())


def test_a_year_the_file_also_prints_is_not_called_wrong(monkeypatch, tmp_path):
    w = W(monkeypatch, tmp_path, text="Pricing 2025 and 2027\n" + FILL)
    w.report("V1", "This is 2025 pricing, not 2027")
    assert "year label looks wrong" not in w.text(w.card())


# --- check of 2026-12-29: nothing untrue on a card ----------------------------------------------------------------
NONE, PICTURES = {"state": "none"}, {"state": "text", "text": "", "pages": 3, "size": 900000}


def _wont_open(got, printed):
    c = dict(wrong_pdf.check_for("wont_open", VENUES[0], got, printed), row=pdf(11, "P1", "V1"))
    return wrong_pdf.build_card(VENUES[0], "wont_open", None, [c], None, [])["plain"]["happens"]


@pytest.mark.parametrize("printed", [[], [VENUES[0]["Name"]]])
def test_an_unread_file_is_never_said_to_open(printed):
    t = _wont_open(NONE, printed)
    assert "could not open it" in t and "open and read" not in t and "Proposal:* no change" not in t


def test_a_picture_only_file_is_said_to_be_pictures():
    t = _wont_open(PICTURES, [VENUES[0]["Name"]])
    assert "pictures" in t and "almost empty" not in t and "Proposal:* no change" not in t


def test_a_tiny_file_with_no_text_is_a_placeholder_and_one_with_a_price_is_not():
    assert "empty placeholder" in _wont_open({"state": "text", "text": "", "pages": 1, "size": 2188}, [])
    t = _wont_open({"state": "text", "text": "Barn rental $5,000 Saturday", "pages": 1, "size": 2188}, [])
    assert "placeholder" not in t


@pytest.mark.parametrize("details", ["Denver not Utah", "Portland Oregon not Maine", "Dayton not Michigan",
                                     "this is not in Utah, showing up on the map near Denver"])
def test_a_listing_is_not_vouched_for_when_another_place_is_named(monkeypatch, tmp_path, details):
    w = W(monkeypatch, tmp_path, text=FILL)
    w.report("V1", details)
    assert "no listing change" not in w.text(w.card())


def test_initials_and_another_domain_are_only_a_may_be(monkeypatch, tmp_path):
    w = World(monkeypatch, tmp_path, [pdf(11, "P1", "V1")],
              {"P1": "QHB Weddings\nwww.ostrandermill.example\nSaturday $4,000 " + LONG})
    w.report("V1", "The pdf is for a different venue")
    t = w.text(w.card())
    assert "may be the wrong file, or a caterer" in t and "looks like the wrong file" not in t
    assert "tb_approve" not in w.buttons(w.card())


def test_a_common_short_name_is_not_a_match():
    listing = dict(VENUES[0], Name="The Terrace Restaurant")
    got = {"state": "text", "text": "Drinks are served on the terrace. $40 per person " + LONG, "pages": 1}
    assert wrong_pdf.check(listing, got, [])["verdict"] != "match"


def test_only_the_files_read_are_vouched_for(monkeypatch, tmp_path):
    w = W(monkeypatch, tmp_path, text="Atrium $4,000\n" + FILL, prices=[ROW])
    monkeypatch.setattr(wrong_pdf, "shown", lambda rows: [dict(rows[0], id=i) for i in range(5)])
    w.report("V1", "Out of date")
    t = w.text(w.card())
    assert "first 4" in t and "Every figure we store" not in t


def test_a_euro_price_is_shown_in_euros(monkeypatch, tmp_path):
    w = W(monkeypatch, tmp_path, text="Full buyout 38.100 € for 90 guests\n" + FILL.replace("$", "€"),
          prices=[dict(ROW, Venue_Fee_on_a_Peak_Season_Saturday=None,
                       Food_and_Beverage_Min_on_a_Peak_Season_Saturday=38100)])
    w.report("V1", "Out of date")
    t = w.text(w.card())
    assert "€38,100" in t and "$38,100" not in t


def test_yen_is_an_amount():
    assert wrong_pdf.ANY_MONEY.search("¥500000")


def test_an_unread_file_is_never_vouched_for_on_an_old_price_reading():
    c = wrong_pdf.check_for("wrong_venue", VENUES[0], NONE, [VENUES[0]["Name"]])
    assert c["verdict"] == "unsure"
    assert wrong_pdf.check_for("wrong_venue", VENUES[0], PICTURES, [VENUES[0]["Name"]])["verdict"] == "match"


# every pair of file states: "opens" is only said when some file gave text (re-check of 2026-12-29)
_STATES = {"broken": {"state": "broken"}, "none": {"state": "none"}, "not_pdf": {"state": "not_pdf"},
           "pics": {"state": "text", "text": "", "pages": 3, "size": 900000},
           "stub": {"state": "text", "text": "", "pages": 1, "size": 2000},
           "short": {"state": "text", "text": "Barn rental $5,000 Saturday", "pages": 1, "size": 50000},
           "spaces": {"state": "text", "text": "\f\f\n", "pages": 3, "size": 0},
           "good": {"state": "text", "text": "Quillfern Hollow Barn $4,000 " + LONG, "pages": 2, "size": 50000}}


@pytest.mark.parametrize("a,b", list(itertools.combinations_with_replacement(_STATES, 2)) + [(k, None) for k in _STATES])
def test_opens_is_only_said_when_some_file_gave_text(monkeypatch, tmp_path, a, b):
    ks = [x for x in (a, b) if x]
    w = World(monkeypatch, tmp_path, [pdf(11 + i, f"P{i+1}", "V1") for i in range(len(ks))], {})
    monkeypatch.setattr(wrong_pdf, "file_text", lambda row: dict(_STATES[ks[row["id"] - 11]]))
    w.report("V1", "document not visible")
    plain = w.card()["plain"]
    says = "open and read" in plain["happens"] or "It opens" in plain["happens"] or "it opens" in plain["why"]
    assert not says or any(_STATES[k].get("text", "").strip() for k in ks), plain
