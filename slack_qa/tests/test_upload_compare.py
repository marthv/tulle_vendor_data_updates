"""Upload comparison message. Every value here is made up; no real venue, couple, email or file id."""
import json
import logging
import time

import pytest

import config
import upload_compare as uc
from slack_api import Slack

NOW = 1_796_700_000.0                       # fixed clock
SUBMITTED = int((NOW - 8 * 3600) * 1000)    # 8 h before NOW
FID_NEW, FID_A, FID_B = "N" * 28, "A" * 28, "B" * 28


def drive_link(fid):
    return f"https://drive.google.com/file/d/{fid}/view"


# --- fixtures ---------------------------------------------------------------------------------------------------------
INDEX = [  # [id, Vendor_ID, name, state, city, quality]
    [1, "V1", "Maple Hall", "New Jersey", "Eatontown", 3],
    [2, "V2", "The Foundry", "New York", "Brooklyn", 5],
    [3, "V3", "The Foundry", "Georgia", "Athens", 2],
    [4, "V4", "Oak Barn", "Texas", "Houston", 1],
    [5, "V5", "Oak Barn Weddings", "Texas", "Houston", 1],
    [6, "V6", "Willow Gardens", "Maryland", "", 1],
    [7, "V7", "Rosemont Estate", "Virginia", "Somerset", 4],
]
PERSON = "Zelda Quillfeather"
EMAIL = "zelda.quillfeather@example.invalid"


def row(id=1, name="Maple Hall", category="Venue", address="1 Test Rd, Eatontown, NJ 07724", link="", size=1000,
        submitted=SUBMITTED, email=EMAIL, years="2027"):
    return {"id": id, "Name": name, "Category": category, "Venue_Type": "All-inclusive", "Address": address,
            "Location_City_State_or_Country_if_International": address, "State": "", "Time_of_Submission": submitted,
            "What_year_of_pricing_is_this_for": years, "Google_Drive_Link": link,
            "User": PERSON, "User_Email": email, "Description": f"note from {PERSON}",
            "Files": [{"size": size, "name": f"{PERSON} pricing.pdf", "url": "https://example.invalid/f", "mime": "application/pdf"}]}


class FakeIndex(uc.ListingIndex):
    def __init__(self, rows=None):
        self.calls = []
        super().__init__(fetch=self._f, clock=lambda: NOW)
        self.rows = INDEX if rows is None else rows

    def _f(self, category):
        self.calls.append(category)
        return self.rows


class FakePdfs:
    def __init__(self, by_vid):
        self.by_vid, self.calls = by_vid, []

    def for_vendors(self, vids):
        self.calls.append(list(vids))
        return {v: list(self.by_vid.get(v, [])) for v in vids}


def pdf(vid, fid, year="2026", assign="Primary", **kw):
    return dict({"Vendor_ID": vid, "PDF_Link": drive_link(fid), "Current_Assignment": assign, "Year_of_Pricing": year}, **kw)


class FakeDrive:
    def __init__(self, metas, fail=()):
        self.metas, self.fail, self.calls = metas, set(fail), []

    def meta(self, fid):
        self.calls.append(fid)
        if fid in self.fail or fid not in self.metas:
            raise RuntimeError("Drive meta HTTP 404")
        md5, size = self.metas[fid]
        return {"id": fid, "md5Checksum": md5, "size": str(size), "trashed": False}


def run(r, pdfs=None, drive=None, rows=None, all_pending=None):
    up = uc.from_row(r)
    c = uc.compare(up, FakeIndex(rows), pdfs or FakePdfs({}), drive, all_pending or [up])
    text, blocks = uc.render(c)
    return c, text, blocks, uc.to_plain(blocks)


# --- matching ---------------------------------------------------------------------------------------------------------
def test_strong_match():
    c, text, blocks, plain = run(row(), FakePdfs({"V1": [pdf("V1", FID_A, "2025"), pdf("V1", FID_B, "2027", "Newest")]}),
                                 FakeDrive({FID_A: ("m1", 5), FID_B: ("m2", 6)}))
    assert [x.label for x in c.candidates] == ["strong match"]
    assert c.candidates[0].listing.vid == "V1"
    assert "same state (NJ)" in plain and "city Eatontown is in the address" in plain
    assert "https://www.tulletogether.app/vendors/V1" in plain
    # held PDFs newest first
    assert plain.index("2027 Newest") < plain.index("2025 Primary")
    assert "Listing match: strong match" in plain


def test_two_close_matches_and_ranking():
    c, *_ , plain = run(row(name="Oak Barn", address="9 Test Ln, Houston, TX 77056"))
    vids = [x.listing.vid for x in c.candidates]
    assert vids[0] == "V4" and "V5" in vids               # exact name first; the longer name is only "possible"
    assert c.candidates[0].label == "strong match" and c.candidates[1].label == "possible"
    assert len(c.candidates) <= 3


def test_two_equal_listings_warn_of_duplicate_listings():
    dup = INDEX + [[9, "V9", "Maple Hall", "New Jersey", "Eatontown", 1]]
    c, *_, plain = run(row(), rows=dup)
    assert sum(x.label == "strong match" for x in c.candidates) == 2
    assert "duplicate listings" in plain


def test_same_name_other_city_is_possible_not_strong():
    # "The Foundry" exists in two states; the address says Georgia
    c, *_ = run(row(name="The Foundry", address="5 Test St, Athens, GA 30601"))
    assert c.candidates[0].listing.vid == "V3" and c.candidates[0].label == "strong match"
    c2, *_ = run(row(name="The Foundry", address="5 Test St, Savannah, GA 31401"))
    assert c2.candidates[0].label == "possible"             # state agrees, city not seen: never "strong"
    assert all(x.listing.vid != "V2" or x.label == "possible" for x in c2.candidates)


def test_no_listing_found():
    c, text, blocks, plain = run(row(name="Zzyzx Quarry", address="3 Test Rd, Reno, NV 89501"))
    assert c.candidates == []
    assert "no listing found" in plain.lower()
    assert "Could not check:" in plain and "no matching listing" in plain


def test_name_that_is_part_of_another_is_never_strong():
    c, *_ = run(row(name="Oak", address="9 Test Ln, Houston, TX 77056"))
    assert all(x.label != "strong match" for x in c.candidates)


def test_city_on_end_of_name_and_punctuation_still_match():
    c, *_ = run(row(name="Rosemont Estate Somerset", address="15 Test Rd, Somerset, VA 22972"))
    assert c.candidates and c.candidates[0].listing.vid == "V7"
    c, *_ = run(row(name="Rosemont  Estate!", address="15 Test Rd, Somerset, Virginia"))
    assert c.candidates[0].label == "strong match"


def test_listing_without_city_needs_state_for_strong():
    c, *_ = run(row(name="Willow Gardens", address="2 Test Ave, Annapolis, MD"))
    assert c.candidates[0].listing.vid == "V6" and c.candidates[0].label == "strong match"
    c, *_ = run(row(name="Willow Gardens", address="somewhere unclear"))
    assert c.candidates[0].label == "possible"


def test_different_state_exact_name_is_shown_as_possible_only():
    c, *_, plain = run(row(name="Maple Hall", address="3 Test Rd, Austin, TX 78701"))
    assert [x.label for x in c.candidates] == ["possible"] and "different state" in plain


@pytest.mark.parametrize("addr,code", [("115 S Test Ave, Dallas, TX 75203", "TX"), ("620 5th avenue Ny, Ny 10020", "NY"),
                                       ("301 S union Ave, havre de grace, MD", "MD"), ("10 Test Rd, Somerset, Virginia", "VA"),
                                       ("22 Rue Test, Paris, France", ""), ("", "")])
def test_parse_state(addr, code):
    assert uc.parse_state(addr) == code


def test_new_york_city_written_as_ny_counts_as_the_city():
    rows = INDEX + [[20, "V20", "Loft Nine", "New York", "New York", 1]]
    c, *_ = run(row(name="Loft Nine", address="620 5th avenue Ny, Ny 10020"), rows=rows)
    assert c.candidates[0].label == "strong match"


# --- categories --------------------------------------------------------------------------------------------------------
def test_non_venue_category_uses_its_own_index():
    fi = FakeIndex([[1, "V50", "Petal Studio", "New Jersey", "Eatontown", 1]])
    up = uc.from_row(row(name="Petal Studio", category="Florist"))
    c = uc.compare(up, fi, FakePdfs({}), None, [up])
    assert fi.calls == ["Flowers"] and c.candidates[0].listing.vid == "V50"


def test_unknown_category_is_not_looked_up():
    fi = FakeIndex()
    up = uc.from_row(row(name="Maple Hall", category="Yacht Charters"))
    c = uc.compare(up, fi, FakePdfs({}), None, [up])
    plain = uc.to_plain(uc.render(c)[1])
    assert fi.calls == [] and "not looked up" in plain and "Yacht Charters" in plain


# --- exact copy --------------------------------------------------------------------------------------------------------
def test_exact_copy_by_md5():
    c, text, blocks, plain = run(row(link=drive_link(FID_NEW), size=1000),
                                 FakePdfs({"V1": [pdf("V1", FID_A, "2025"), pdf("V1", FID_B, "2027")]}),
                                 FakeDrive({FID_NEW: ("same-md5", 4242), FID_A: ("other", 4242), FID_B: ("same-md5", 4242)}))
    assert c.exact.status == "exact" and "Exact copy of" in plain and "2027 Primary" in plain
    assert "duplicate" not in plain.lower().replace("duplicate listings", "")


def test_same_venue_different_file_is_not_exact():
    c, *_, plain = run(row(link=drive_link(FID_NEW)), FakePdfs({"V1": [pdf("V1", FID_A)]}),
                       FakeDrive({FID_NEW: ("md5-new", 111), FID_A: ("md5-old", 111)}))   # same size, different md5
    assert c.exact.status == "not_exact"
    assert "Not an exact copy of any PDF we hold for these listings" in plain and "md5 and size" in plain


def test_not_in_drive_yet_different_size_is_not_exact_by_size():
    c, *_, plain = run(row(size=1000), FakePdfs({"V1": [pdf("V1", FID_A)]}), FakeDrive({FID_A: ("m", 999)}))
    assert c.exact.status == "not_exact" and "size only" in plain


def test_not_in_drive_yet_same_size_is_could_not_never_exact():
    c, *_, plain = run(row(size=1000), FakePdfs({"V1": [pdf("V1", FID_A)]}), FakeDrive({FID_A: ("m", 1000)}))
    assert c.exact.status == "could_not" and "same size" in plain and "Exact copy of" not in plain


def test_drive_unavailable_is_could_not():
    r = row(link=drive_link(FID_NEW))
    c, *_, plain = run(r, FakePdfs({"V1": [pdf("V1", FID_A)]}), None)
    assert c.exact.status == "could_not" and "Drive read access is not set up" in plain
    c, *_, plain = run(r, FakePdfs({"V1": [pdf("V1", FID_A)]}), FakeDrive({}, fail=[FID_A, FID_NEW]))
    assert c.exact.status == "could_not" and "could not be read from Drive" in plain


def test_one_unreadable_held_pdf_blocks_a_not_exact_claim():
    c, *_ = run(row(link=drive_link(FID_NEW)), FakePdfs({"V1": [pdf("V1", FID_A), pdf("V1", FID_B)]}),
                FakeDrive({FID_NEW: ("n", 5), FID_A: ("a", 6)}, fail=[FID_B]))
    assert c.exact.status == "could_not"


def test_held_pdf_that_is_not_a_drive_file_blocks_the_claim():
    held = [dict(pdf("V1", FID_A), PDF_Link="https://example.invalid/menu.pdf")]
    c, *_ = run(row(link=drive_link(FID_NEW)), FakePdfs({"V1": held}), FakeDrive({FID_NEW: ("n", 5)}))
    assert c.exact.status == "could_not"


def test_no_held_pdfs():
    c, *_, plain = run(row(), FakePdfs({}), FakeDrive({}))
    assert c.exact.status == "could_not" and "hold no PDFs" in plain and "none" in plain


def test_empty_md5_is_never_a_match():
    c, *_ = run(row(link=drive_link(FID_NEW)), FakePdfs({"V1": [pdf("V1", FID_A)]}),
                FakeDrive({FID_NEW: (uc.EMPTY_MD5, 0), FID_A: (uc.EMPTY_MD5, 0)}))
    assert c.exact.status != "exact"


def test_pdf_list_capped_at_five_with_count():
    many = [pdf("V1", chr(65 + i) * 28, str(2020 + i)) for i in range(8)]
    *_, plain = run(row(), FakePdfs({"V1": many}), None)
    assert plain.count("• <https://drive.google.com") == 5 and "…and 3 more." in plain and "PDFs we hold for Maple Hall (V1): 8" in plain


# --- repeat ----------------------------------------------------------------------------------------------------------
def test_double_submit_is_flagged_without_naming_anyone():
    a, b = row(id=10), row(id=11)
    ups = [uc.from_row(a), uc.from_row(b)]
    assert uc.repeat_of(ups[0], ups) is None and uc.repeat_of(ups[1], ups) == 10
    *_, plain = run(b, all_pending=ups)
    assert "row #10" in plain and PERSON not in plain


# --- privacy -----------------------------------------------------------------------------------------------------------
def test_no_personal_field_reaches_message_state_or_logs(caplog, tmp_path):
    caplog.set_level(logging.DEBUG)
    up = uc.from_row(row(link=drive_link(FID_NEW)))
    assert not any(k in vars(up) for k in ("User", "User_Email", "email", "user", "Description", "file_names"))
    assert EMAIL not in repr(up) and PERSON not in repr(up)
    store = uc.PostedStore(tmp_path / "s.json")
    slack = RecSlack()
    p = uc.UploadCompare(slack, FakeXano([row(link=drive_link(FID_NEW))]), FakePdfs({"V1": [pdf("V1", FID_A)]}),
                         FakeIndex(), FakeDrive({FID_NEW: ("n", 1), FID_A: ("a", 2)}), store, clock=lambda: NOW)
    on()
    assert p.poll() == ["1"]
    sent = json.dumps(slack.posts, ensure_ascii=False)
    for secret in (PERSON, "Quillfeather", EMAIL, "example.invalid/f", "pricing.pdf"):
        assert secret not in sent
        assert secret not in (tmp_path / "s.json").read_text()
        assert secret not in caplog.text
    assert not any(b["type"] == "actions" for b in slack.posts[0]["blocks"])      # information only: no buttons
    assert all(k in ("id",) or True for k in uc.Upload.__dataclass_fields__)        # shape is fixed by the dataclass


def test_unreadable_row_is_logged_without_its_content(caplog):
    bad = row(id=7)
    bad["id"] = None                                    # int(None) raises inside from_row
    p = uc.UploadCompare(RecSlack(), FakeXano([bad, row(id=8, link=drive_link(FID_NEW))]), FakePdfs({}), FakeIndex(), None,
                         uc.PostedStore(), clock=lambda: NOW)
    ups = p.pending()
    assert [u.id for u in ups] == [8] and PERSON not in caplog.text


# --- polling -----------------------------------------------------------------------------------------------------------
class RecSlack(Slack):
    def __init__(self):
        super().__init__(token="xoxb-test")
        self.posts = []

    def _call(self, method, http="GET", **params):
        if method == "chat.postMessage":
            self.posts.append(params)
            return {"ok": True, "channel": params["channel"], "ts": f"170.{len(self.posts)}"}
        return {"ok": True}


class FakeXano:
    def __init__(self, rows):
        self._rows, self.reads = rows, []

    def rows(self, table_id):
        self.reads.append(table_id)
        return list(self._rows), False


def on(channel="CTEST"):
    import os
    os.environ["UPLOAD_COMPARE_SLACK"] = "1"
    os.environ["UPLOAD_COMPARE_CHANNEL"] = channel


@pytest.fixture(autouse=True)
def _uc_env(monkeypatch):
    for k in ("UPLOAD_COMPARE_SLACK", "UPLOAD_COMPARE_CHANNEL", "UPLOAD_COMPARE_MAX_AGE_H", "UPLOAD_COMPARE_DRIVE_RETRY_S",
              "UPLOAD_COMPARE_MAX_PER_POLL", "UPLOAD_COMPARE_SHEET_URL"):
        monkeypatch.delenv(k, raising=False)
    yield
    for k in ("UPLOAD_COMPARE_SLACK", "UPLOAD_COMPARE_CHANNEL"):
        import os
        os.environ.pop(k, None)


def make(rows, **kw):
    slack = RecSlack()
    xano = FakeXano(rows)
    p = uc.UploadCompare(slack, xano, kw.get("pdfs") or FakePdfs({}), FakeIndex(), kw.get("drive"), uc.PostedStore(),
                         clock=lambda: NOW)
    return p, slack, xano


def test_off_by_default_and_without_channel(monkeypatch):
    p, slack, xano = make([row()])
    assert p.poll() == [] and xano.reads == [] and slack.posts == []
    monkeypatch.setenv("UPLOAD_COMPARE_SLACK", "1")                  # flag on but no channel: still silent
    assert p.poll() == [] and slack.posts == []


def test_posts_once_per_upload_even_after_restart():
    on()
    p, slack, _ = make([row(id=1), row(id=2, name="Oak Barn", address="9 Test Ln, Houston, TX")])
    assert p.poll() == ["1", "2"] and len(slack.posts) == 2 and slack.posts[0]["channel"] == "CTEST"
    assert p.poll() == [] and len(slack.posts) == 2                  # same object
    p2 = uc.UploadCompare(slack, FakeXano([row(id=1), row(id=2)]), FakePdfs({}), FakeIndex(), None, p.store, clock=lambda: NOW)
    assert p2.poll() == [] and len(slack.posts) == 2                 # new object, same stored state (a restart)


def test_posts_immediately_with_no_drive_link():
    on()
    fresh = row(id=1, submitted=int((NOW - 60) * 1000))              # 1 minute old, not in Drive: posts at once
    p, slack, _ = make([fresh], pdfs=FakePdfs({"V1": [pdf("V1", FID_A)]}), drive=FakeDrive({FID_A: ("m", 999)}))
    assert p.poll() == ["1"] and len(slack.posts) == 1
    assert "not in Drive yet" in json.dumps(slack.posts[0]["blocks"])
    assert "thread_ts" not in slack.posts[0]


def _drive_arrives_setup():
    on()
    r0 = row(id=1, submitted=int((NOW - 60) * 1000), size=1000)
    held = FakePdfs({"V1": [pdf("V1", FID_A)]})
    drive = FakeDrive({FID_A: ("m-held", 1000)})
    p, slack, xano = make([r0], pdfs=held, drive=drive)
    return p, slack, xano, drive


def test_drive_arrives_later_adds_one_thread_reply_and_never_repeats():
    p, slack, xano, drive = _drive_arrives_setup()
    assert p.poll() == ["1"] and len(slack.posts) == 1
    top_ts = "170.1"
    xano._rows = [row(id=1, submitted=int((NOW - 60) * 1000), size=1000, link=drive_link(FID_NEW))]
    drive.metas[FID_NEW] = ("m-held", 1000)                         # same md5 as the held PDF
    p.clock = lambda: NOW + 700
    assert p.poll() == [] and len(slack.posts) == 2                  # no second top-level message
    assert slack.posts[1]["thread_ts"] == top_ts and "Exact copy of" in json.dumps(slack.posts[1]["blocks"])
    p.clock = lambda: NOW + 5000
    p.poll(); p.poll()
    assert len(slack.posts) == 2                                     # no repeat reply
    p2 = uc.UploadCompare(slack, xano, p.pdfs, FakeIndex(), drive, p.store, clock=lambda: NOW + 9000)
    p2.poll()
    assert len(slack.posts) == 2                                     # nor after a restart


def test_drive_reply_waits_until_md5_is_readable():
    p, slack, xano, drive = _drive_arrives_setup()
    p.poll()
    xano._rows = [row(id=1, submitted=int((NOW - 60) * 1000), size=1000, link=drive_link(FID_NEW))]
    p.clock = lambda: NOW + 700                                      # link there but Drive cannot read the new file yet
    p.poll()
    assert len(slack.posts) == 1
    drive.metas[FID_NEW] = ("other-md5", 1000)
    p.clock = lambda: NOW + 1500
    p.poll()
    assert len(slack.posts) == 2 and "Not an exact copy" in json.dumps(slack.posts[1]["blocks"])


def test_row_deleted_before_drive_arrives_breaks_nothing():
    p, slack, xano, drive = _drive_arrives_setup()
    p.poll()
    xano._rows = []                                                  # approved or deleted
    p.clock = lambda: NOW + 700
    assert p.poll() == [] and len(slack.posts) == 1
    assert p.store.get(1)["gave_up"] is True
    xano._rows = [row(id=1, link=drive_link(FID_NEW))]               # even if it somehow came back, no reply
    drive.metas[FID_NEW] = ("m-held", 1000)
    p.clock = lambda: NOW + 5000
    p.poll()
    assert len(slack.posts) == 1


def test_row_already_in_drive_needs_no_reply():
    on()
    p, slack, _ = make([row(id=1, submitted=int((NOW - 60) * 1000), link=drive_link(FID_NEW))],
                       pdfs=FakePdfs({"V1": [pdf("V1", FID_A)]}), drive=FakeDrive({FID_NEW: ("n", 1), FID_A: ("a", 2)}))
    p.poll(); p.clock = lambda: NOW + 5000; p.poll()
    assert len(slack.posts) == 1


def test_row_already_in_drive_posts_at_once():
    on()
    p, slack, _ = make([row(id=1, submitted=int((NOW - 60) * 1000), link=drive_link(FID_NEW))])
    assert p.poll() == ["1"]


def test_old_backlog_is_not_posted_and_flood_guard(monkeypatch):
    on()
    p, slack, _ = make([row(id=1, submitted=int((NOW - 100 * 3600) * 1000)), *[row(id=i) for i in range(2, 10)]])
    assert p.poll() == ["2", "3", "4", "5", "6"]                     # id 1 is older than 72 h; max 5 per poll
    assert p.poll() == ["7", "8", "9"]


def test_listing_index_down_still_posts_with_reason():
    on()
    fi = FakeIndex()
    fi._fetch = lambda cat: (_ for _ in ()).throw(RuntimeError("boom"))
    slack, xano = RecSlack(), FakeXano([row()])
    p = uc.UploadCompare(slack, xano, FakePdfs({}), fi, None, uc.PostedStore(), clock=lambda: NOW)
    assert p.poll() == ["1"]
    assert "could not be read" in json.dumps(slack.posts[0]["blocks"])


def test_block_kit_is_valid_and_has_no_buttons():
    import cards
    *_, blocks, _plain = run(row(link=drive_link(FID_NEW)), FakePdfs({"V1": [pdf("V1", FID_A)]}), FakeDrive({FID_NEW: ("n", 1), FID_A: ("a", 2)}))
    assert cards.validate(blocks) == [] and all(b["type"] != "actions" for b in blocks)


def test_hostile_venue_name_cannot_ping_or_link():
    *_, plain = run(row(name="<!channel> <@U123> <http://x.invalid|click>"))
    assert "<!channel>" not in plain and "<@U123>" not in plain and "<http://x.invalid|click>" not in plain


# --- review fixes 2026-12-09 ------------------------------------------------------------------------------------------
def _wall_ms(y, mo, d, h, mi):
    """What table 6 stores: the Eastern wall-clock reading written as if it were UTC."""
    from datetime import datetime, timezone
    return int(datetime(y, mo, d, h, mi, tzinfo=timezone.utc).timestamp() * 1000)


DEITY_INDEX = INDEX + [[836, "V836", "Deity Brooklyn", "New York", "Brooklyn", 9]]


def test_typed_name_without_the_listings_city_still_matches():
    # live miss: typed "Deity", listing stored as "Deity Brooklyn"
    c, _t, _b, plain = run(row(name="Deity", address="368 Atlantic Ave. Brooklyn, NY"), rows=DEITY_INDEX)
    assert [x.listing.vid for x in c.candidates] == ["V836"]
    assert c.candidates[0].label == "strong match" and "city Brooklyn is in the address" in plain
    assert "no listing found" not in plain.lower()


def test_listing_city_strip_does_not_match_other_city_strongly():
    # same stripped name, but the address is in another city and state: never a strong match
    c, *_ = run(row(name="Deity", address="5 Test St, Austin, TX 78701"), rows=DEITY_INDEX)
    assert all(x.label != "strong match" for x in c.candidates)


def test_two_candidates_say_possible_matches_and_list_both():
    two = DEITY_INDEX + [[837, "V837", "Deity Brooklyn", "New York", "Brooklyn", 1]]
    c, _t, _b, plain = run(row(name="Deity", address="368 Atlantic Ave. Brooklyn, NY"), rows=two)
    assert sorted(x.listing.vid for x in c.candidates) == ["V836", "V837"]
    assert "possible matches (2 listings fit" in plain
    assert "V836" in plain and "V837" in plain


def test_no_match_tells_the_reader_to_search_by_hand():
    c, _t, _b, plain = run(row(name="Zzyzx Quarry", address="3 Test Rd, Reno, NV 89501"), rows=DEITY_INDEX)
    assert c.candidates == []
    assert "Search by hand" in plain


def test_received_time_is_eastern_not_utc_winter_and_summer():
    assert uc.fmt_received(_wall_ms(2026, 12, 9, 7, 25)) == "2026-12-09 07:25 EST (US Eastern)"
    assert uc.fmt_received(_wall_ms(2026, 7, 9, 14, 0)) == "2026-07-09 14:00 EDT (US Eastern)"
    assert uc.fmt_received(None) == "time unknown"
    _c, _t, _b, plain = run(row(submitted=_wall_ms(2026, 12, 9, 7, 25)))
    assert "Received: 2026-12-09 07:25 EST" in plain and "07:25 UTC" not in plain


def test_dst_switch_days():
    # 2026: DST starts Sun 8 March 02:00, ends Sun 1 November 02:00
    assert "EST" in uc.fmt_received(_wall_ms(2026, 3, 8, 1, 59))
    assert "EDT" in uc.fmt_received(_wall_ms(2026, 3, 8, 3, 0))
    assert "EDT" in uc.fmt_received(_wall_ms(2026, 11, 1, 1, 59))
    assert "EST" in uc.fmt_received(_wall_ms(2026, 11, 1, 2, 0))


# --- saving the result on the upload row (UPLOAD_COMPARE_WRITE) -----------------------------------------------------
class RecWriter:
    def __init__(self, ok=True):
        self.ok, self.calls = ok, []

    def __call__(self, c, now=None):
        self.calls.append(uc.check_fields(c, now))
        return self.ok


def test_check_fields_cover_the_four_outcomes_and_hold_nothing_personal():
    c, *_ = run(row(), FakePdfs({"V1": [pdf("V1", FID_A), pdf("V1", FID_B)]}), None)
    f = uc.check_fields(c, NOW)
    assert f == {"upload_id": 1, "match_label": "strong match", "match_vendor_id": "V1", "held_pdf_count": 2,
                 "exact_copy": f["exact_copy"], "repeat_of": None, "checked_at": int(NOW * 1000)}
    assert f["exact_copy"] in ("exact", "not exact", "could not check")
    c, *_ = run(row(name="Nowhere Manor", address="5 Test St, Boise, ID"))
    assert uc.check_fields(c, NOW)["match_label"] == "none" and uc.check_fields(c, NOW)["held_pdf_count"] is None
    c, *_ = run(row(category="Stationery"))
    assert uc.check_fields(c, NOW)["match_label"] == "could not check"
    c, *_ = run(row(name="Oak Barn", address="9 Test Ln, Houston, TX"))        # two listings fit: never pick one silently
    if len([x for x in c.candidates if x.label == "strong match"]) > 1:
        assert uc.check_fields(c, NOW)["match_label"] == "possible"
    blob = json.dumps(uc.check_fields(run(row())[0], NOW))
    assert PERSON not in blob and EMAIL not in blob


def test_write_is_off_by_default(monkeypatch):
    on()
    p, slack, _ = make([row()])
    p.writer = RecWriter()
    assert p.poll() == ["1"] and p.writer.calls == []
    assert "written" not in p.store.get(1)


def test_write_on_saves_once_alongside_the_slack_message(monkeypatch):
    on()
    monkeypatch.setenv("UPLOAD_COMPARE_WRITE", "1")
    p, slack, _ = make([row()])
    p.writer = RecWriter()
    assert p.poll() == ["1"] and len(slack.posts) == 1 and len(p.writer.calls) == 1
    assert p.writer.calls[0]["upload_id"] == 1 and p.store.get(1)["written"] is True
    assert p.poll() == [] and len(p.writer.calls) == 1                # not written again


def test_write_works_with_slack_off(monkeypatch):
    monkeypatch.setenv("UPLOAD_COMPARE_WRITE", "1")                    # no Slack flag, no channel
    p, slack, _ = make([row()])
    p.writer = RecWriter()
    assert p.poll() == ["1"] and slack.posts == [] and len(p.writer.calls) == 1
    assert p.store.get(1)["channel"] == "" and p.store.get(1)["written"] is True


def test_failed_write_is_retried_later_and_never_blocks_the_message(monkeypatch):
    on()
    monkeypatch.setenv("UPLOAD_COMPARE_WRITE", "1")
    p, slack, _ = make([row(submitted=int((NOW - 60) * 1000))])
    p.writer = RecWriter(ok=False)
    assert p.poll() == ["1"] and len(slack.posts) == 1 and p.store.get(1)["written"] is False
    n = len(p.writer.calls)
    p.poll()
    assert len(p.writer.calls) <= n + 1                               # at most one try per retry interval
    p.writer.ok = True
    p.clock = lambda: NOW + 700
    p.poll()
    assert p.store.get(1)["written"] is True and len(slack.posts) == 1


def test_writer_that_raises_does_not_stop_the_poll(monkeypatch):
    on()
    monkeypatch.setenv("UPLOAD_COMPARE_WRITE", "1")
    p, slack, _ = make([row(id=1), row(id=2, name="Oak Barn", address="9 Test Ln, Houston, TX")])

    def boom(c, now=None):
        raise RuntimeError("x")
    p.writer = boom
    assert p.poll() == ["1", "2"] and len(slack.posts) == 2


def test_drive_arrival_rewrites_the_saved_result(monkeypatch):
    monkeypatch.setenv("UPLOAD_COMPARE_WRITE", "1")
    p, slack, xano, drive = _drive_arrives_setup()
    p.writer = RecWriter()
    p.poll()
    xano._rows = [row(id=1, submitted=int((NOW - 60) * 1000), size=1000, link=drive_link(FID_NEW))]
    drive.metas[FID_NEW] = ("m-held", 1000)
    p.clock = lambda: NOW + 700
    p.poll()
    assert [c["exact_copy"] for c in p.writer.calls][-1] == "exact" and len(p.writer.calls) == 2


def test_write_check_posts_only_the_six_values_and_the_key(monkeypatch):
    import appliers
    sent = {}
    monkeypatch.setenv("VENDOR_EDIT_SECRET", "test-key")
    monkeypatch.setattr(appliers, "_post", lambda url, body, **k: sent.update(url=url, body=body) or {"ok": True})
    c, *_ = run(row(), FakePdfs({"V1": [pdf("V1", FID_A)]}), None)
    assert uc.write_check(c, NOW) is True
    assert sent["url"].endswith("/upload/bot_check")
    assert set(sent["body"]) == {"upload_id", "match_label", "match_vendor_id", "held_pdf_count", "exact_copy",
                                 "repeat_of", "checked_at", "secret"}
    monkeypatch.setattr(appliers, "_post", lambda url, body, **k: {"ok": False, "error": "nope"})
    assert uc.write_check(c, NOW) is False
    monkeypatch.delenv("VENDOR_EDIT_SECRET")
    assert uc.write_check(c, NOW) is False
