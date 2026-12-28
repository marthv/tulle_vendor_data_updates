"""Slice 4 step 2 (2026-12-27): location fix card (writes through the existing listing edit) and price card (propose
only). Attack list first. Every venue, address and couple here is made up."""
import copy

import pytest

import appliers
import cards
import xano_search  # noqa: F401
from test_wrong_pdf_1227 import CH, OWNER, STRANGER, VENUES, World, pdf

FILL = "Ceremony and reception details for your day. " * 4
MOVED = "Quillfern Hollow Barn\n88 River Rd, Austin, TX 78701\nPricing 2027\n" + FILL
STORED = "Quillfern Hollow Barn\n40 Lantern Rd, Columbus, OH 43004\nPricing 2027\n" + FILL
LOC = "This venue is in the wrong state, it is in Texas"
PRICE = "The venue price is wrong, it is out of date"
ROW = {"id": 1, "VENDOR_ID": "V1", "PDF_ID": "P1", "Pricing_Year": 2027, "Venue_Space_Name": "Barn",
       "Venue_Fee_on_a_Peak_Season_Saturday": 4000}


class W(World):
    def __init__(self, monkeypatch, tmp_path, text=MOVED, prices=(), pdfs=None, loc=True, price=True, dry=False):
        super().__init__(monkeypatch, tmp_path, [pdf(11, "P1", "V1")] if pdfs is None else pdfs,
                         {"P1": text}, prices=[dict(r) for r in prices], on=False)
        if loc:
            monkeypatch.setenv("FEEDBACK_LOCATION_FIX", "1")
        if price:
            monkeypatch.setenv("FEEDBACK_PRICE_CARD", "1")
        if not dry:
            monkeypatch.setenv("LOCATION_FIX_DRY_RUN", "0")
            monkeypatch.setenv("VENDOR_EDIT_DRY_RUN", "0")
        self.edits, self.staged = [], {}
        monkeypatch.setattr(appliers, "_post", self.xano_edit)

    def xano_edit(self, url, body, headers=None, timeout=30):
        if url.endswith("/vendor/edit/stage"):
            row = next(r for r in self.tables[11] if r["Vendor_ID"] == body["vendor_id"])
            n = len(self.staged) + 1
            self.staged[n] = (row, body["field"], body["new_value"])
            return {"ok": True, "edit_id": n, "previous": row.get(body["field"])}
        if url.endswith("/vendor/edit/apply"):
            row, field, new = self.staged[body["edit_id"]]
            self.edits.append((row["Vendor_ID"], field, new))
            row[field] = new
            return {"ok": True}
        return {"ok": True}

    def listing(self, vid="V1"):
        return next(r for r in self.tables[11] if r["Vendor_ID"] == vid)


def test_location_card_says_before_and_after_from_the_pdf_and_writes_nothing(monkeypatch, tmp_path):
    w = W(monkeypatch, tmp_path)
    assert w.report("V1", LOC) == "feedback:location:proposed"
    p = w.card()
    t = w.text(p)
    for want in ("Ohio", "Texas", "88 River Rd, Austin, TX 78701", "page 1", "map pin", "state filter", "Confidence"):
        assert want in t, want
    assert "Robin" not in t and w.buttons(p) == ["tb_approve", "tb_reject", "tb_loc_edit"] and not w.edits


def test_approve_reads_back_and_undo_restores_every_field(monkeypatch, tmp_path):
    w = W(monkeypatch, tmp_path)
    before = copy.deepcopy(w.tables[11])
    w.report("V1", LOC)
    p = w.card()
    assert w.press(p) == "approved:applied"
    assert (w.listing()["State"], w.listing()["Address"]) == ("Texas", "88 River Rd, Austin, TX 78701")
    assert "Read back" in w.store.get(p["id"])["result_text"] and "tb_undo" in w.buttons(p)
    assert w.press(p).startswith("noop") and len(w.edits) == 2
    assert w.press(p, "tb_undo", user=STRANGER) == "denied:not-approver"
    assert w.press(p, "tb_undo") == "undo:ok" and w.tables[11] == before
    assert w.store.log_path.read_text(encoding="utf-8").count('"location_audit"') == 2


def test_undo_refuses_after_a_later_edit(monkeypatch, tmp_path):
    w = W(monkeypatch, tmp_path)
    w.report("V1", LOC)
    p = w.card()
    w.press(p)
    w.listing()["Address"] = "1 Other St, Austin, TX 78701"
    assert w.press(p, "tb_undo") == "undo:refused" and len(w.edits) == 2 and w.listing()["State"] == "Texas"


def test_location_approve_by_someone_not_listed(monkeypatch, tmp_path):
    w = W(monkeypatch, tmp_path)
    w.report("V1", LOC)
    assert w.press(w.card(), user=STRANGER) == "denied:not-approver" and not w.edits


def test_a_report_that_is_itself_wrong_changes_nothing(monkeypatch, tmp_path):
    w = W(monkeypatch, tmp_path, text=STORED)
    w.report("V1", LOC)
    p = w.card()
    assert "tb_approve" not in w.buttons(p) and "looks wrong" not in w.text(p) and "can't tell" in w.text(p)


@pytest.mark.parametrize("text", [
    None,                                                                           # no readable file
    "Zindel Catering\n88 River Rd, Austin, TX 78701\n" + FILL,                      # not shown to be this venue's address
    MOVED + "\nOur office: 5 Elm St, Dayton, OH 45402",                             # two addresses
    "Quillfern Hollow Barn\n" + FILL + "\f88 River Rd, Austin, TX 78701"])          # address on another page
def test_location_cannot_tell_gives_edit_only(monkeypatch, tmp_path, text):
    w = W(monkeypatch, tmp_path, text=text)
    w.report("V1", LOC)
    p = w.card()
    assert w.buttons(p) == ["tb_reject", "tb_loc_edit"] and "can't tell" in w.text(p)
    assert w.press(p, "tb_loc_edit") == "location:edit-help"
    assert any("change state to" in str(m.get("text")) for m in w.slack.posts)


def test_a_vague_near_me_report_asks(monkeypatch, tmp_path):
    w = W(monkeypatch, tmp_path)
    assert w.report("V1", "This venue is not near me at all") == "feedback:location:asked"
    assert not w.store.all()


def test_a_report_with_no_id_where_two_listings_share_the_name_asks(monkeypatch, tmp_path):
    w = W(monkeypatch, tmp_path)
    w.tables[11].append(dict(VENUES[0], id=9, Vendor_ID="V9", Address="3 Low St, Dayton, OH 45402"))
    ev = {"type": "message", "subtype": "bot_message", "bot_id": "B", "channel": CH, "ts": "5.5",
          "text": "(x@example.org) reported an issue with Quillfern Hollow Barn .\n Details: wrong city, it is in Dayton"}
    assert w.watch.handle(ev) == "feedback:location:asked" and not w.store.all()
    assert any("V1" in str(m.get("text")) and "V9" in str(m.get("text")) for m in w.slack.posts)


def test_a_city_that_belongs_to_the_same_named_listing_asks(monkeypatch, tmp_path):
    w = W(monkeypatch, tmp_path)
    w.tables[11].append(dict(VENUES[0], id=9, Vendor_ID="V9", Address="3 Low St, Dayton, OH 45402"))
    assert w.report("V1", "Wrong city, this one is in Dayton") == "feedback:location:asked" and not w.store.all()


def test_location_dry_run_is_default(monkeypatch, tmp_path):
    monkeypatch.delenv("LOCATION_FIX_DRY_RUN", raising=False)
    monkeypatch.setenv("VENDOR_EDIT_DRY_RUN", "0")
    w = W(monkeypatch, tmp_path, dry=True)
    w.report("V1", LOC)
    assert w.press(w.card()) == "approved:dry_run" and not w.edits


def test_location_switched_off_after_the_card_blocks_approve(monkeypatch, tmp_path):
    w = W(monkeypatch, tmp_path)
    w.report("V1", LOC)
    monkeypatch.delenv("FEEDBACK_LOCATION_FIX")
    w.press(w.card())
    assert not w.edits


@pytest.mark.parametrize("details", [LOC, PRICE])
def test_nothing_happens_with_the_settings_off(monkeypatch, tmp_path, details):
    w = W(monkeypatch, tmp_path, loc=False, price=False)
    out = w.report("V1", details)
    assert "location" not in out and "price" not in out and w.watch.claude.called and not w.store.all()


@pytest.mark.parametrize("details", [LOC, PRICE])
def test_team_and_typed_posts_get_no_card(monkeypatch, tmp_path, details):
    w = W(monkeypatch, tmp_path, prices=[ROW])
    w.report("V1", details, email="tester@tulletogether.com")
    w.report("V1", details, bot_id=None, subtype=None, user="UKATE")
    assert not [p for p in w.store.all() if p["kind"] in ("location_fix", "price_report")]


# --- price: propose only -----------------------------------------------------------------------------------------------
def price_card(monkeypatch, tmp_path, text, prices=(ROW,), pdfs=None):
    w = W(monkeypatch, tmp_path, text=text, prices=prices, pdfs=pdfs)
    assert w.report("V1", PRICE) == "feedback:price:proposed"
    return w, w.card()


def test_price_card_quotes_page_and_line_and_cannot_be_applied(monkeypatch, tmp_path):
    w, p = price_card(monkeypatch, tmp_path, "Quillfern Hollow Barn\n" + FILL + "\fPricing 2027\nSaturday rental $4,500\n")
    t = w.text(p)
    for want in ("Proposed correction: $4,000 -> $4,500", "Not applied", "page 2", "Saturday rental $4,500",
                 "venue_pricing", "flt_min_venue_fee", "Price Report", "Assistant", "date"):
        assert want in t, want
    assert w.buttons(p) == ["tb_reject"] and not w.posted and not w.edits
    w.press(p)
    assert not w.posted and not w.edits and w.tables[36][0]["Venue_Fee_on_a_Peak_Season_Saturday"] == 4000


def test_price_with_several_years_says_which_year_it_read(monkeypatch, tmp_path):
    w, p = price_card(monkeypatch, tmp_path,
                      FILL + "\n2026 pricing\nSaturday rental $4,200\n2027 pricing\nSaturday rental $4,500\n")
    assert "2027" in w.text(p) and "-> $4,500" in w.text(p) and "2026 and 2027" in w.text(p)


def test_price_that_matches_the_file_proposes_nothing(monkeypatch, tmp_path):
    w, p = price_card(monkeypatch, tmp_path, FILL + "\nSaturday rental $4,000\n")
    assert "Proposed correction" not in w.text(p) and "matches" in w.text(p)


def test_price_with_two_candidate_figures_cannot_tell(monkeypatch, tmp_path):
    w, p = price_card(monkeypatch, tmp_path, FILL + "\nSaturday rental $4,500\nSaturday rental in June $5,500\n")
    assert "Proposed correction" not in w.text(p) and "can't tell" in w.text(p)


def test_price_for_a_listing_with_no_pdf_says_it_cannot_check(monkeypatch, tmp_path):
    w, p = price_card(monkeypatch, tmp_path, "", pdfs=[])
    assert "cannot check" in w.text(p) and "Proposed correction" not in w.text(p)


def test_price_card_never_repeats_the_report_or_an_email_in_a_quoted_line(monkeypatch, tmp_path):
    w, p = price_card(monkeypatch, tmp_path, FILL + "\nSaturday rental $4,500 questions jane.doe@example.org 614-555-0100\n")
    assert "jane.doe" not in w.text(p) and "555-0100" not in w.text(p) and "out of date" not in w.text(p)


def test_a_figure_far_from_the_stored_one_is_not_proposed(monkeypatch, tmp_path):
    w, p = price_card(monkeypatch, tmp_path, FILL + "\nChair rental $5 each\n")
    assert "Proposed correction" not in w.text(p) and "can't tell" in w.text(p)
