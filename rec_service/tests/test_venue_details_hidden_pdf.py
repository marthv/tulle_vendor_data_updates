"""venue_details drops the prices of hidden PDFs (owner 2026-12-18: hiding a PDF takes its prices off the listing).
PDF ids are NOT unique in table 10 (P599, P649, P663, P4679, P5460, P5463 sit on two listings each; P2218 twice on V2218), so a PDF
is hidden for a listing only when a hidden table-10 row has that PDF id AND is on that listing or one merged into it. No network."""
import xano

ROW = {"Venue_Space_Name": "Ballroom", "VENUE_NAME": "Hall", "Pricing_Year": "2026", "last_extracted_at": "2026-01-01"}


def _stub(monkeypatch, t36, t10, t11=()):
    """t36 / t10 / t11 = lists of rows; answers _search_all by the single search key, like the metadata API."""
    seen = []

    def fake(table_id, search):
        seen.append((table_id, search))
        (k, v), = search[0].items()
        rows = {36: t36, 10: t10, 11: t11}[table_id]
        return [r for r in rows if r.get(k) == v]
    monkeypatch.setattr(xano, "_search_all", fake)
    return seen


def _fees(d):
    return {s["space"]: s.get("Venue_Fee_on_Lowest_Saturday") for s in d["spaces"]}


def _t36(vendor, pid, fee, space="Ballroom"):
    return dict(ROW, VENDOR_ID=vendor, PDF_ID=pid, Venue_Fee_on_Lowest_Saturday=fee, Venue_Space_Name=space)


def test_hidden_pdf_rows_are_dropped(monkeypatch):
    _stub(monkeypatch, [_t36("V1", "P1", 5000), _t36("V1", "P2", 9999, "Garden"), _t36("V1", "P3", 7777, "Loft")],
          [{"Vendor_ID": "V1", "PDF_ID": "P1", "Show_PDF": True}, {"Vendor_ID": "V1", "PDF_ID": "P2", "Show_PDF": False}])
    assert _fees(xano.venue_details("V1", with_amounts=True)) == {"Ballroom": 5000, "Loft": 7777}   # P3 has no table-10 row: kept


def test_colliding_pdf_id_on_another_listing_does_not_strip_this_listings_prices(monkeypatch):
    """P1 is on V1 (visible) and on V9 (hidden): hiding V9's copy must not touch V1's prices (and the reverse)."""
    t10 = [{"Vendor_ID": "V1", "PDF_ID": "P1", "Show_PDF": True}, {"Vendor_ID": "V9", "PDF_ID": "P1", "Show_PDF": False}]
    _stub(monkeypatch, [_t36("V1", "P1", 5000), _t36("V9", "P1", 1234)], t10)
    assert _fees(xano.venue_details("V1", with_amounts=True)) == {"Ballroom": 5000}
    _stub(monkeypatch, [_t36("V1", "P1", 5000), _t36("V9", "P1", 1234)], t10)
    assert xano.venue_details("V9", with_amounts=True)["spaces"] == []


def test_hidden_row_on_a_listing_merged_into_this_one_counts(monkeypatch):
    _stub(monkeypatch, [_t36("V1", "P7", 4242)], [{"Vendor_ID": "V8", "PDF_ID": "P7", "Show_PDF": False}],
          [{"Vendor_ID": "V8", "merged_into": "V1"}])
    assert xano.venue_details("V1", with_amounts=True)["spaces"] == []


def test_pdf_with_two_table10_rows_on_the_same_listing_is_hidden_if_either_is(monkeypatch):      # P2218 on V2218
    _stub(monkeypatch, [_t36("V1", "P4", 4)], [{"Vendor_ID": "V1", "PDF_ID": "P4", "Show_PDF": True},
                                               {"Vendor_ID": "V1", "PDF_ID": "P4", "Show_PDF": False}])
    assert xano.venue_details("V1", with_amounts=True)["spaces"] == []


def test_one_table10_read_per_listing_not_per_pdf(monkeypatch):
    seen = _stub(monkeypatch, [_t36("V1", "P%d" % i, i, "S%d" % i) for i in range(5)], [])
    xano.venue_details("V1", with_amounts=True)
    assert [t for t, _ in seen].count(10) == 1 and all(s == [{"Vendor_ID": "V1"}] for t, s in seen if t == 10)


def test_all_pdfs_hidden_gives_no_spaces_and_no_about(monkeypatch):
    _stub(monkeypatch, [_t36("V1", "P2", 9999)], [{"Vendor_ID": "V1", "PDF_ID": "P2", "Show_PDF": False}])
    d = xano.venue_details("V1", with_amounts=True)
    assert d["spaces"] == [] and "about" not in d


def test_hidden_pdf_ids_dedupes_and_ignores_blank(monkeypatch):
    _stub(monkeypatch, [], [{"Vendor_ID": "V1", "PDF_ID": "P2", "Show_PDF": False}, {"Vendor_ID": "V1", "PDF_ID": "P1", "Show_PDF": True}])
    assert xano.hidden_pdf_ids("V1", ["P2", "P2", None, "", "P1"]) == {"P2"}
    assert xano.hidden_pdf_ids("V1", []) == set() and xano.hidden_pdf_ids("", ["P2"]) == set()


def test_canary_unfiltered_rows_would_leak(monkeypatch):
    """The test can fail: with the filter bypassed the hidden space shows."""
    _stub(monkeypatch, [_t36("V1", "P2", 9999, "Garden")], [{"Vendor_ID": "V1", "PDF_ID": "P2", "Show_PDF": False}])
    monkeypatch.setattr(xano, "hidden_pdf_ids", lambda vid, ids: set())
    assert "Garden" in _fees(xano.venue_details("V1", with_amounts=True))


def test_canary_matching_on_the_pdf_id_alone_would_strip_the_wrong_listing(monkeypatch):
    """The collision test can fail: a by-id-only rule (the first draft) hides V1's visible P1 because V9's P1 is hidden."""
    t10 = [{"Vendor_ID": "V1", "PDF_ID": "P1", "Show_PDF": True}, {"Vendor_ID": "V9", "PDF_ID": "P1", "Show_PDF": False}]
    _stub(monkeypatch, [_t36("V1", "P1", 5000)], t10)
    monkeypatch.setattr(xano, "hidden_pdf_ids", lambda vid, ids: {str(i) for i in ids if any(r["PDF_ID"] == str(i) and r["Show_PDF"] is False for r in t10)})
    assert xano.venue_details("V1", with_amounts=True)["spaces"] == []
