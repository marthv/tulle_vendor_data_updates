"""'@Tulle Bot these two look the same' + a screenshot (owner 2026-12-05). The picture is only used to read names; the
card, its checks and the Approve click are the normal merge request's. Planted bad cases must NOT produce a card:
a name that isn't a listing, two different businesses, an unrelated question with a picture, no files:read scope."""
import pytest
import requests

import merge_image as mi
from fakes import mention
from test_merge_requests import ROWS, V, RowsXano
from test_vendor_actions import make_bot

CAPA = [V(900, "V900", "Ca' P'a Privata", state="International", addr="Via Roma 1, Praiano, Italy", lat=40.61,
          lng=14.53, pid="CP", clicks=12),
        V(901, "V901", "Ca' P'a Casa Privata", state="International", addr="Via Roma 1, Praiano, Italy", lat=40.61,
          lng=14.53, pid="CP", clicks=3)]
SAME_NAME = [V(910, "V910", "Fresno Fields", addr="10 Field Rd, Fresno, CA", lat=36.74, lng=-119.78, pid="PF", clicks=9),
             V(911, "V911", "Fresno Fields", addr="10 Field Road, Fresno, CA", lat=36.7401, lng=-119.7801, pid="PF")]
IMG = {"mimetype": "image/png", "url_private": "https://files.slack.com/files-pri/T1-F1/image.png"}


@pytest.fixture(autouse=True)
def _no_writes(monkeypatch):
    def boom(*a, **k):
        raise AssertionError("network write attempted in a test")
    monkeypatch.setattr(requests, "post", boom)
    monkeypatch.delenv("DEDUPE_DRY_RUN", raising=False)


def bot(monkeypatch, names, *extra, download=(b"\x89PNG", "image/png")):
    rows = [dict(r) for r in ROWS] + [dict(r) for g in extra for r in g]
    b, slack, store = make_bot(rows=rows)
    b.xano = RowsXano()
    slack.download = lambda url, max_bytes=0: download
    calls = []

    def fake_read(claude, images):
        calls.append(images)
        return [{"name": n, "truncated": False} if isinstance(n, str) else n for n in names], 0.004
    monkeypatch.setattr(mi, "read_names", fake_read)
    return b, slack, store, calls


def texts(slack):
    return [m.get("text") or "" for m in slack.of("chat.postMessage")]


def cards(slack):
    return [m for m in slack.of("chat.postMessage") if m.get("blocks")]


def test_owner_case_screenshot_of_two_cards_becomes_a_merge_card(monkeypatch):
    b, slack, store, calls = bot(monkeypatch, ["Ca' P'a Privata", "Ca' P'a Casa Privata"], CAPA)
    out = b.handle(mention("these two look the same", files=[IMG]))
    assert len(calls) == 1
    assert len(cards(slack)) == 1, (out, texts(slack))
    said = " ".join(texts(slack))
    assert "V900" in said and "V901" in said and "From the picture I read" in said
    assert b.state.spent_today() >= 0.004 if hasattr(b.state, "spent_today") else True


def test_files_missing_from_the_mention_event_are_read_from_the_message(monkeypatch):
    b, slack, store, calls = bot(monkeypatch, ["Ca' P'a Privata", "Ca' P'a Casa Privata"], CAPA)
    p = mention("these two look the same")
    slack._replies[p["event"]["ts"]] = [{"ts": p["event"]["ts"], "files": [IMG]}]
    b.handle(p)
    assert len(calls) == 1 and len(cards(slack)) == 1


def test_two_cards_with_one_name_use_the_listings_with_that_name(monkeypatch):
    b, slack, store, calls = bot(monkeypatch, ["Fresno Fields", "Fresno Fields"], SAME_NAME)
    b.handle(mention("are these duplicates?", files=[IMG]))
    assert len(cards(slack)) == 1
    assert "V910" in " ".join(texts(slack)) and "V911" in " ".join(texts(slack))


# --- planted bad cases: no card -------------------------------------------------------------------------------------
def test_name_that_is_not_a_listing_gets_no_card(monkeypatch):
    b, slack, store, calls = bot(monkeypatch, ["Ca' P'a Privata", "Nowhere Barn Totally Made Up"], CAPA)
    out = b.handle(mention("these two look the same", files=[IMG]))
    assert out == "merge:image-unresolved" and not cards(slack)
    assert "can't find a listing" in " ".join(texts(slack))


def test_two_different_businesses_get_no_card(monkeypatch):
    # V6 is in MD, V7 in NJ: the normal merge checks refuse this pair
    b, slack, store, calls = bot(monkeypatch, ["Gramercy Mansion", "Rose Hall"])
    b.handle(mention("merge these", files=[IMG]))
    assert not cards(slack)


def test_only_one_name_read_asks_for_the_names(monkeypatch):
    b, slack, store, calls = bot(monkeypatch, ["Ca' P'a Privata"], CAPA)
    out = b.handle(mention("these two look the same", files=[IMG]))
    assert out == "merge:image-unresolved" and not cards(slack)


def test_picture_with_an_unrelated_question_is_not_a_merge(monkeypatch):
    b, slack, store, calls = bot(monkeypatch, ["Ca' P'a Privata", "Ca' P'a Casa Privata"], CAPA)
    ev = mention("why is this page slow?", files=[IMG])["event"]
    assert b.merge_request("why is this page slow?", ev) is None        # carries on to normal Q&A
    assert not calls and not cards(slack)


def test_no_picture_goes_on_as_before(monkeypatch):
    b, slack, store, calls = bot(monkeypatch, ["Ca' P'a Privata", "Ca' P'a Casa Privata"], CAPA)
    ev = mention("these two look the same")["event"]
    assert b.merge_request("these two look the same", ev) is None        # carries on to normal Q&A, as before
    assert not calls and not cards(slack)


def test_without_files_read_scope_it_says_so(monkeypatch):
    b, slack, store, calls = bot(monkeypatch, ["x", "y"], CAPA, download=(None, "no_scope"))
    out = b.handle(mention("these two look the same", files=[IMG]))
    assert out == "merge:image-no-scope" and not calls and not cards(slack)
    assert "files:read" in " ".join(texts(slack))


def test_typed_names_still_take_the_normal_path(monkeypatch):
    b, slack, store, calls = bot(monkeypatch, ["x", "y"], CAPA)
    b.handle(mention("merge V900 and V901", files=[IMG]))
    assert not calls and len(cards(slack)) == 1


def test_download_only_from_slack_files_host():
    from slack_api import Slack
    s = Slack(token="xoxb-test")
    assert s.download("https://evil.example/x.png") == (None, "failed")


# ---- cut-off card titles (owner 2026-12-05: "The Ritz-Carlton Bacar…" was "not found") ----
RITZ = [{"Vendor_ID": "V1", "Name": "The Ritz-Carlton Bacara, Santa Barbara"},
        {"Vendor_ID": "V2", "Name": "Ritz Carlton, Barcara"},
        {"Vendor_ID": "V3", "Name": "Ritz Carlton Santa Barbara"},
        {"Vendor_ID": "V4", "Name": "Rose Hall"}, {"Vendor_ID": "V5", "Name": "Rose Hall Barn"},
        {"Vendor_ID": "V6", "Name": "Rose Hall Gardens", "merged_into": "V4"}]


def _resolve(names, rows=RITZ):
    def resolve(t):
        hits = [r for r in rows if r["Name"].lower() == t.lower()]
        return (hits[0], []) if len(hits) == 1 else (None, hits)
    return mi.resolve_names(names, resolve, lambda t: [r for r in rows if r["Name"] == t],
                            lambda t: mi.starts_with(rows, t))


def test_cut_off_titles_resolve_by_what_is_visible():
    got, err = _resolve([{"name": "The Ritz-Carlton Bacar", "truncated": True},
                         {"name": "Ritz Carlton, Barcara", "truncated": False},
                         {"name": "Ritz Carlton Santa Bar", "truncated": True}])
    assert err is None and [v["Vendor_ID"] for v in got] == ["V1", "V2", "V3"]


def test_cut_off_title_matching_two_listings_gets_no_card_and_lists_them():
    got, err = _resolve([{"name": "Rose Hall", "truncated": False}, {"name": "Rose Hall B", "truncated": True},
                         {"name": "Ritz Carlton", "truncated": True}])
    assert got is None and "more than one listing" in err and "V2" in err and "V3" in err


def test_cut_off_title_with_no_listing_is_still_not_found():
    got, err = _resolve([{"name": "Rose Hall", "truncated": False}, {"name": "Dos Pueblos Orchid Fa", "truncated": True}])
    assert got is None and "can't find a listing called" in err


def test_a_full_title_is_never_matched_by_its_start():
    got, err = _resolve([{"name": "Rose Hall", "truncated": False}, {"name": "The Ritz-Carlton Bacar", "truncated": False}])
    assert got is None and "can't find" in err


def test_short_or_merged_away_names_do_not_match():
    assert mi.starts_with(RITZ, "Rose") == []
    assert [r["Vendor_ID"] for r in mi.starts_with(RITZ, "Rose Hall G")] == []
