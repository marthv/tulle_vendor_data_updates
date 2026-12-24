"""MERGE_CARD_FAST (2026-11-25): "@Tulle Bot merge X into Y" cards were ~1 min to post (60 whole t10/t36 pages read per
card) and ~3 min when five came in together; all five price checks then said "can't compute: Xano did not answer
(ReadTimeout)". The flag (default off) counts PDFs with one filtered read and gives a slow read 20 s, then 30 s.
These tests pin: off = exactly as before; on = the same card and the same price text, with far fewer reads, and a read
that the old timeouts gave up on is now waited for."""
import json
import os
import re
import sys
import threading
import time

import pytest
import requests

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import config  # noqa: E402
import dedupe  # noqa: E402
import merge_checks as mc  # noqa: E402
import price_impact  # noqa: E402
from fakes import mention  # noqa: E402
from test_merge_requests import ROWS  # noqa: E402
from test_vendor_actions import make_bot  # noqa: E402


# ------------------------------------------------------------------------------------- reference counts (card post)

class MetaXano:
    """A metadata API with t10/t36 the live size (21,762 / 45,361 rows on 2026-11-25), serving whole pages (GET) and
    filtered searches (POST content/search). Counts every request."""
    enabled = True
    root, token = "https://x/api:meta/workspace/1", "t"

    def __init__(self, pdfs):
        self.http, self.gets, self.posts, self.sizes = self, 0, 0, 0
        self.lock = threading.Lock()
        self.t = {10: [dict(id=i, Vendor_ID=f"VX{i % 5000}", PDF_ID=f"P{i}") for i in range(1, 21763)],
                  36: [dict(id=i, VENDOR_ID=f"VX{i % 5000}", PDF_ID=f"P{i}", VENUE_NAME="x") for i in range(1, 45362)]}
        nxt = 30000
        for vid, n in pdfs.items():                       # the listings in play, scattered through the table
            for k in range(n):
                nxt += 1
                self.t[10][(nxt * 7919) % len(self.t[10])] = dict(id=(nxt * 7919) % len(self.t[10]) + 1,
                                                                   Vendor_ID=vid, PDF_ID=f"Q{nxt}")
        for t in self.t:
            self.t[t].sort(key=lambda r: r["id"])

    def rows(self, table_id):
        return ([], False)

    def get(self, path, params=None, **kw):                # RefIndex: xano.get("/table/<t>/content", page)
        t = int(re.search(r"/table/(\d+)/content", path).group(1))
        rows = self.t.get(t, [])
        p, n = int(params["page"]), int(params["per_page"])
        with self.lock:
            if n == 1:                                       # the fast path's row count, not a page of the scan
                self.sizes += 1
            else:
                self.gets += 1
        if n == 1:
            return {"items": rows[:1], "nextPage": 2 if len(rows) > 1 else None, "itemsTotal": len(rows)}
        chunk = rows[(p - 1) * n: p * n]
        return {"items": chunk, "nextPage": p + 1 if p * n < len(rows) else None}

    def post(self, url, json=None, headers=None, timeout=None):   # xano_search
        with self.lock:
            self.posts += 1
        t = int(re.search(r"/table/(\d+)/content/search$", url).group(1))
        (key, vals), = json["search"].items()
        col = key.split("|")[0]
        items = [r for r in self.t.get(t, []) if r.get(col) in vals]
        p, n = json["page"], json["per_page"]

        class R:
            status_code = 200

            def json(self_):
                return {"items": items[(p - 1) * n: p * n], "nextPage": p + 1 if p * n < len(items) else None}
        return R()


def _named_card(monkeypatch, fast: bool):
    monkeypatch.setenv("DEDUPE_PAGE_DELAY", "0")
    if fast:
        monkeypatch.setenv("MERGE_CARD_FAST", "1")
    else:
        monkeypatch.delenv("MERGE_CARD_FAST", raising=False)
    import listing_compare
    import pdf_dupes
    monkeypatch.setattr(listing_compare, "fresh", lambda xano, members: members)
    monkeypatch.setattr(pdf_dupes, "safe_check", lambda *a, **k: {"status": "unavailable", "why": "test"})
    monkeypatch.setattr(requests, "post", lambda *a, **k: (_ for _ in ()).throw(AssertionError("network write")))
    b, slack, store = make_bot(rows=[dict(r) for r in ROWS])
    b.xano = MetaXano({"V9": 2, "V10": 1})
    t0 = time.monotonic()
    assert b.handle(mention("merge V9 into V10")) == "merge:proposed"
    secs = time.monotonic() - t0
    [p] = store.all()
    card = json.dumps(slack.of("chat.postMessage")[-1]["blocks"]).replace(p["id"], "<id>")
    card = card.replace("up to a few minutes", "up to a minute")   # the waiting line differs by flag on purpose (QA 11-26)
    return p, card, b.xano, secs


def test_fast_named_card_is_the_same_card_from_one_read_instead_of_sixty_pages(monkeypatch):
    old, old_card, ox, _ = _named_card(monkeypatch, fast=False)
    new, new_card, nx, _ = _named_card(monkeypatch, fast=True)
    assert ox.gets == 60 and ox.posts == 0                 # the default budget, all spent; t36 never finished
    assert nx.gets == 0 and nx.posts == 1 and nx.sizes == 2      # one filtered read of t10 + two 1-row counts
    for k in ("survivor", "losers", "counts", "total", "tables", "row_ids", "why_survivor", "snapshots", "counters",
              "visibility", "origin"):
        assert new["payload"][k] == old["payload"][k], k
    assert new["plain"] == old["plain"] and new_card == old_card
    t = {x["table"]: x for x in new["payload"]["tables"] if x["table"] in (10, 36)}
    assert t[10]["status"] == "counted" and t[10]["count"] == 2 and t[36]["status"] == "not_counted"


def test_fast_falls_back_to_paging_when_the_filtered_read_fails(monkeypatch):
    import xano_search
    monkeypatch.setattr(xano_search, "search", lambda *a, **k: (_ for _ in ()).throw(requests.ReadTimeout("x")))
    p, _, x, _ = _named_card(monkeypatch, fast=True)
    assert x.gets == 60 and {t["table"]: t["count"] for t in p["payload"]["tables"]}[10] == 2


def test_fast_is_not_used_when_the_page_budget_could_finish_t36(monkeypatch):
    monkeypatch.setenv("FEEDBACK_PAGE_BUDGET", "135")      # 44 + 91 pages: the paged build finishes both tables
    p, _, x, _ = _named_card(monkeypatch, fast=True)
    assert x.posts == 0 and x.gets == 135
    assert {t["table"]: t["status"] for t in p["payload"]["tables"]}[36] == "counted"


@pytest.mark.parametrize("budget", ["30", "44"])
def test_fast_is_not_used_when_the_page_budget_might_not_finish_t10(monkeypatch, budget):
    """QA 11-26: below t10's pages + 1 the paged build may end with t10 "not counted"; the fast path must not count it
    where the old one wouldn't. It falls back, and the card equals the flag-off card at the same budget."""
    monkeypatch.setenv("FEEDBACK_PAGE_BUDGET", budget)
    old, old_card, ox, _ = _named_card(monkeypatch, fast=False)
    monkeypatch.setenv("FEEDBACK_PAGE_BUDGET", budget)
    new, new_card, nx, _ = _named_card(monkeypatch, fast=True)
    assert nx.posts == 0 and nx.gets == ox.gets == int(budget)
    assert new["payload"]["tables"] == old["payload"]["tables"] and new_card == old_card
    if budget == "30":
        assert {t["table"]: t["status"] for t in new["payload"]["tables"]}[10] == "not_counted"


def test_fast_page_counts_come_from_the_live_tables(monkeypatch):
    """The bounds use the live row counts, not typed-in sizes: a smaller t36 that the budget can finish -> paging."""
    monkeypatch.setenv("DEDUPE_PAGE_DELAY", "0")
    x = MetaXano({"V9": 2})
    x.t[36] = x.t[36][:5000]                              # 10 pages: 44 + 10 < 60
    r = dedupe.RefIndex(x, max_pages=60, only={10, 36})
    assert r.build_named_fast({"V9", "V10"}) is False and x.posts == 0
    x.t[36] = x.t[36] + [dict(id=99999 + i, VENDOR_ID="VX", PDF_ID="P") for i in range(20000)]   # 50 pages: 94 > 60
    assert r.build_named_fast({"V9", "V10"}) is True and r.counts[10]["V9"] == 2


def test_flag_is_off_by_default(monkeypatch):
    monkeypatch.delenv("MERGE_CARD_FAST", raising=False)
    assert config.merge_card_fast() is False and mc._budget()[0] == mc.SECONDS
    monkeypatch.setenv("MERGE_CARD_FAST", "1")
    assert config.merge_card_fast() is True and mc._budget()[0] == mc.PATIENT_SECONDS


def test_price_passes_the_patient_timeouts_on_building_and_approve(monkeypatch):
    """Owner 11-26 option A: with the flag on, building a card (pv="fetch") AND the Approve re-check
    (interactions: price(xano, pl, pv=old.get("preview"))) get 90 s and 20/30 s; flag off = 35 s and 8/12 s for all three."""
    seen, joins = [], []

    def compute(xano, s, losers, **kw):
        seen.append(kw)
        return {"alert": False, "cant": [], "stamp": "s", "after": None, "reasons": [], "kinds": []}
    monkeypatch.setattr(price_impact, "compute", compute)
    monkeypatch.setattr(price_impact, "blocks", lambda r: {"extra_blocks": [], "confirm_text": None, "alert": False})
    monkeypatch.delenv("XANO_MERGE_URL", raising=False)
    real_join = threading.Thread.join

    def join(self, timeout=None):
        if self.name == "price-check":
            joins.append(timeout)
        return real_join(self, timeout)
    monkeypatch.setattr(threading.Thread, "join", join)

    class X:
        token, http = "t", object()
    pl = {"survivor": "V1", "losers": ["V2"]}
    pv = {"survivor": "V1", "losers": ["V2"], "hide_pdf_ids": []}
    old = {"preview": None, "hidden_pdfs": [], "deadline": mc.SECONDS}
    for on in (False, True):
        if on:
            monkeypatch.setenv("MERGE_CARD_FAST", "1")
        else:
            monkeypatch.delenv("MERGE_CARD_FAST", raising=False)
        seen.clear(), joins.clear()
        mc.price(X(), pl)                                   # card building / Check price again
        mc.price(X(), pl, pv=pv)                            # Approve, preview stored on the card
        mc.price(X(), pl, pv=None)                          # Approve, card built without a preview
        base = dict(old, deadline=mc.PATIENT_SECONDS, timeouts=price_impact.PATIENT_TIMEOUTS) if on else old
        assert seen == [base, dict(base, preview=pv), base], on
        j = (mc.PATIENT_SECONDS if on else mc.SECONDS) + mc.PREVIEW_TIMEOUT + 10
        assert joins == [j, j, j], on


def test_flag_off_keeps_todays_literal_limits(monkeypatch):
    """QA 11-26: pinned as numbers, not as mc.SECONDS, so the flag-off limits can't drift unnoticed."""
    monkeypatch.delenv("MERGE_CARD_FAST", raising=False)
    assert mc.SECONDS == 35.0 and price_impact.TIMEOUTS == (8.0, 12.0)
    assert mc._budget(True) == (35.0, (8.0, 12.0)) and mc._budget(False) == (35.0, (8.0, 12.0))
    assert mc.SECONDS + mc.PREVIEW_TIMEOUT + 10 == 135.0
    assert "up to a minute" in str(mc.computing({"survivor": "V1"}))


def test_flag_on_waiting_text_says_minutes(monkeypatch):
    monkeypatch.setenv("MERGE_CARD_FAST", "1")
    assert "up to a few minutes" in str(mc.computing({"survivor": "V1"}))


def test_fast_count_gives_up_after_the_cap(monkeypatch):
    """QA 11-26: a stalled fast read falls back to paging within FAST_CAP, and changes nothing on the index."""
    import time as _t
    import xano_search
    monkeypatch.setattr(dedupe.RefIndex, "FAST_CAP", 0.3)

    class X:
        def get(self, path, params=None):
            _t.sleep(2)
            return {"itemsTotal": 100}
    r = dedupe.RefIndex(X(), max_pages=60, only={10, 36})
    t0 = _t.time()
    assert r.build_named_fast({"V1"}) is False
    assert _t.time() - t0 < 1.5 and r.counts == {} and r.pages_used == 0
