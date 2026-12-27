"""Slice 2 (spec 2026-12-27): the listings report and its routing. Made-up listings only."""
import pytest

import listings as L
from bot import Bot
from fakes import FakeClaude, FakeKnowledge, FakeSlack, mention, msg
from state import RateLimiter, State


def v(vid, name, state="Texas", city="Austin", cat="Venue", vd="1", fee=0, ppfb=0, fbmin=0, address=None, tokens=None,
      merged=""):
    tokens = tokens if tokens is not None else [s.strip() for s in state.split(",")]
    return {"id": int(vid[1:]), "Vendor_ID": vid, "Name": name, "State": state, "Category": cat, "Validated_Data": vd,
            "merged_into": merged, "flt_states": tokens, "flt_min_venue_fee": fee, "flt_min_ppfb": ppfb,
            "flt_min_fbmin": fbmin,
            "Address": address if address is not None else f"1 Main St, {city}, TX 78701, USA"}


def pdf(vid, show=True, link="https://drive.example/x"):
    return {"Vendor_ID": vid, "Show_PDF": show, "PDF_Link": link, "PDF_ID": "P1"}


ROWS = [
    v("V1", "Alpha Hall", fee=4000), v("V2", "Beta Barn", ppfb=90), v("V3", "Gamma Loft"),
    v("V4", "Delta Ranch", city="Waco", fee=8000), v("V5", "Hidden Hall", vd="0", fee=100),
    v("V6", "Merged Hall", merged="V1", fee=100),
    v("V7", "Echo Studio", cat="Photography", fee=2000),
    v("V8", "Ohio Inn", state="Ohio", fee=1000, address="2 Elm St, Columbus, OH 43215"),
    v("V9", "Border House", state="Texas, Oklahoma", city="Austin", fee=6000),
    v("V10", "Roma Villa", state="International", tokens=["International", "country:Italy"], address="Via Roma, Italy"),
]
PDFS = {"V1": [pdf("V1"), pdf("V1")], "V2": [pdf("V2")], "V3": [pdf("V3")], "V4": [pdf("V4", show=False)],
        "V5": [pdf("V5")], "V7": [pdf("V7")], "V8": [pdf("V8", link="")], "V9": [pdf("V9")]}


def ask(q, rows=ROWS, pdfs=PDFS, whitelist=(), **route):
    req = L.parse(q, route, rows)
    return L.run(req, rows, pdfs, list(whitelist), 1798300000, 1798300000)


def test_owner_question_counts_visible_venues_with_a_shown_pdf():
    r = ask("how many venues in Texas have a pricing PDF?", metric="with_pdf", state="Texas")
    assert r.values == {"total": 5, "n": 4}                 # hidden and merged out; V4's PDF is hidden
    assert "*4* of 5 venues in Texas have a pricing PDF" in r.text
    assert "_Source: Xano listings (table 11)" in r.text and "PDF files (table 10)" in r.text


def test_missing_and_no_price_in_a_city():
    r = ask("which venues in Austin show no price?", metric="without_price", city="Austin")
    assert r.values == {"total": 4, "n": 1} and [x["name"] for x in r.rows] == ["Gamma Loft"]
    assert "read from each listing's address" in r.text
    r = ask("what's missing in Texas?", metric="missing", state="Texas")
    assert r.values == {"total": 5, "without_pdf": 1, "pdf_no_price": 1, "missing": 2}


def test_typical_fee_one_figure_per_venue():
    r = ask("what's the average and median venue fee in Texas?", metric="typical_fee", state="Texas")
    assert r.values == {"total": 5, "n": 3, "median": 6000, "average": 6000}
    assert "median *$6,000*" in r.text and "no food or drink" in r.text
    assert not any(w in r.text.lower() for w in ("cheap", "expensive", "good value", "affordable"))


def test_other_metrics_and_places():
    assert ask("how many venues in Italy do we have?", metric="count").values["total"] == 1
    assert ask("how many pricing PDFs do we have in Texas?", metric="pdf_files").values["files"] == 6
    assert ask("how many photographers have a price on file in TX?", metric="with_price").values == {"total": 1, "n": 1}
    r = ask("which states have the most venues without a pricing PDF?", metric="without_pdf")
    assert r.rows[0]["state"] in ("Texas", "Ohio", "International")
    assert ask("how many venues in Oklahoma have no pricing PDF?", metric="without_pdf").values == {"total": 1, "n": 0}


def test_switched_off_state_shows_couples_nothing():
    wl = [{"Location": "Texas", "Venue": False}, {"Location": "Ohio", "Venue": True}]
    r = ask("how many venues in Texas are there?", whitelist=wl, metric="count")
    assert r.values["total"] == 0 and "switched off" in r.text


@pytest.mark.parametrize("q,route", [
    ("how many venues for 100 guests?", {"metric": "count"}),
    ("how many barn venues in Texas have a pricing PDF?", {"metric": "with_pdf", "state": "Texas"}),
    ("how many venues near Austin show no price?", {"metric": "without_price", "city": "Austin"}),
    ("how many venues in Austin have a pricing PDF?", {"metric": "with_pdf"}),                  # city dropped by model
    ("how many venues in Texas have a pricing PDF?", {"metric": "without_pdf"}),                # wrong figure picked
    ("how many venues in Texas have a pricing PDF?", {"metric": "with_pdf", "city": "Dallas"}),  # invented city
    ("how many venues in Texas and Ohio have a pricing PDF?", {"metric": "with_pdf"}),
    ("how many venues in the US have a pricing PDF?", {"metric": "with_pdf"}),
    ("how many venues were added this month?", {"metric": "count"}),
    ("what's the average food and beverage minimum at venues in Ohio?", {"metric": "typical_fee"}),
    ("what's the average per person price at venues in Ohio?", {"metric": "typical_fee"}),
    ("what's the lowest venue fee in Ohio?", {"metric": "typical_fee"}),
    ("how many photographers and florists are in Texas?", {"metric": "count"}),
    ("how many florists have a price on file?", {"metric": "with_price"}),
    ("how many venues in Texas have a price but no pricing PDF?", {"metric": "without_pdf"}),
    ("how many venues in Zanzibar?", {"metric": "count"}),
    ("how many venues in Sometown have a pricing PDF?", {"metric": "with_pdf", "city": "Sometown"}),
])
def test_what_it_cannot_apply_it_refuses(q, route):
    with pytest.raises(L.Cannot):
        ask(q, **route)


def test_new_york_the_state_is_not_the_city():
    rows = [v("V1", "A", state="New York", address="1 A St, Brooklyn, NY 11201")]
    assert ask("how many venues in New York?", rows=rows, metric="count", city="New York").values["total"] == 1


@pytest.mark.parametrize("address,city,hit", [
    ("1 Main St, Austin, TX 78701, USA", "Austin", True),
    ("9 Oak Rd. Austin TX 78736", "Austin", True),
    ("2312 San Gabriel St.  Austin, Texas 78705", "Austin", True),
    ("501 W 6th St, 4th Floor Austin, TX 78701", "Austin", True),
    ("2900 Ranch Rd 620 N, Austin, TX 78734, , TX", "Austin", True),
    ("122 N Austin St, Comanche, TX 76442, United States", "Austin", False),
    ("29 North Ave, West Chicago, IL 60185", "Chicago", False),
    ("10 W 4th St, New York, NY 10001", "New York", True),
    ("2622 P St NW, Washington, DC 20007", "Washington", True),
    ("3015 Locust St, Saint Louis, Missouri, MO, 63103-1328", "St. Louis", True),
    ("424 E Wisconsin Ave", "Milwaukee", False),
])
def test_city_reading(address, city, hit):
    assert L.city_is(address, city)[0] is hit


# --- routing in the bot -----------------------------------------------------------------------------------------
class Xano:
    enabled = True

    def rows(self, t):
        return ({11: ROWS, 10: [p for ps in PDFS.values() for p in ps], 61: []}[int(t)], False)


class Router(FakeClaude):
    def __init__(self, **route):
        super().__init__()
        self.route_result = route

    def person_names(self, text):
        return {"people": [], "businesses": []}, 0.0


def bot_with(tmp_path, claude):
    return Bot(slack=FakeSlack(), claude=claude, state=State(tmp_path / "s.json"), limiter=RateLimiter(), github=None,
               know=FakeKnowledge, xano=Xano())


@pytest.mark.parametrize("q,route,expect", [
    ("how many venues in Texas have a pricing PDF?", {"report": "listings", "metric": "with_pdf", "state": "Texas"},
     "*4* of 5"),
    ("which venues in Austin show no price?", {"report": "listings", "metric": "without_price", "city": "Austin"},
     "Gamma Loft"),
    ("what's the average and median venue fee in Texas?", {"report": "listings", "metric": "typical_fee"}, "$6,000"),
    ("what's missing in Ohio?", {"report": "listings", "metric": "missing", "state": "Ohio"}, "no pricing PDF"),
    ("how many venues for 100 guests?", {"report": "cannot_count"}, "I can't count that yet"),
    ("how many venues do we have in Texas?", {"report": "none"}, "I can't count that yet"),
    ("did consenting sign-ups save in Xano? examples", {"report": "cannot_count"}, "I can't count that yet"),
])
def test_data_questions_never_reach_the_change_history(tmp_path, q, route, expect):
    claude = Router(**route)
    b = bot_with(tmp_path, claude)
    b.handle(mention(q))
    assert claude.answer_calls == []
    assert expect in b.slack.posts[-1]["text"]


def test_change_questions_still_reach_the_history(tmp_path):
    claude = Router(report="none")
    b = bot_with(tmp_path, claude)
    assert b.handle(mention("why did the venue price report change?")) == "mention:answered"
    assert claude.answer_calls


@pytest.mark.parametrize("q,hit", [
    ("how many venues in Texas have a pricing PDF?", True), ("what's missing in Ohio?", True),
    ("which venues in Austin show no price?", True), ("average and median venue fee in Texas", True),
    ("why did the venue price report change?", False), ("why did the average venue fee change?", False),
    ("did the venue list page ship?", False), ("when did the venue card change?", False),
])
def test_which_questions_are_data_questions(q, hit):
    assert bool(L.LISTING_ASK.search(q)) is hit


def test_scan_mode_leaves_a_data_question_alone(tmp_path):
    claude = Router()
    b = bot_with(tmp_path, claude)
    b.state.set_muted("C065B5YEG1G", False)
    assert b.handle(msg("how many venues in Texas have a pricing PDF?")) == "scan:data-question"
    assert claude.answer_calls == [] and b.slack.posts == []


def test_long_list_goes_out_as_a_file(tmp_path, monkeypatch):
    monkeypatch.setattr(L, "MAX_NAMES", 0)
    b = bot_with(tmp_path, Router(report="listings", metric="without_price", state="Texas"))
    sent = []
    b.slack.upload_file = lambda *a, **k: sent.append((a, k)) or {"ok": True}
    assert b.handle(mention("which venues in Texas show no price?")) == "listings:without_price"
    assert b"Gamma Loft" in sent[0][0][3] and "no price on file" in sent[0][1]["comment"]
