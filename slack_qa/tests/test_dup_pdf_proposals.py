"""Exact-copy PDFs shown twice on one venue page: grouping, keep rule, hold-backs, cap, no re-propose, stale at click,
flag off = nothing, the card words and the approve path (dry run only; the write is not wired)."""
import pytest
import requests

import appliers
import cards
import config
import dup_pdf_proposals as dp
import interactions
from proposals import Store
from test_v2 import RecSlack, click

OWNER = "U05UJMCHUV6"
M1, M2, M3 = "a" * 32, "b" * 32, "c" * 32


def row(i, vid="V1", md5=M1, show=True, assign="Primary", year="2026", link=None, fid=None, name="Rose Hall", pid="auto"):
    return {"id": i, "PDF_ID": f"P{i}" if pid == "auto" else pid, "Vendor_ID": vid, "Name": name,
            "PDF_Link": link or f"https://drive.google.com/open?id=F{i}", "Current_Assignment": assign, "Show_PDF": show,
            "Year_of_Pricing": year, "drive_md5": md5, "drive_size": 1000, "drive_file_id": fid or f"F{i}"}


def pc(table):
    """price_counts reader: {pdf_id: n} from a dict."""
    return lambda vid, pids: {p: table.get(p, 0) for p in pids}


@pytest.fixture(autouse=True)
def _env(monkeypatch):
    def boom(*a, **k):
        raise AssertionError("network write attempted in a test")
    monkeypatch.setattr(requests, "post", boom)
    monkeypatch.setattr(requests.Session, "post", boom)
    for k in ("DUP_PDF_PROPOSALS_SLACK", "DUP_PDF_PROPOSALS_CHANNEL", "DUP_PDF_PROPOSALS_MAX_PER_RUN",
              "PDF_HIDE_DRY_RUN", "QA_APPROVERS"):
        monkeypatch.delenv(k, raising=False)


class FakeXano:
    def __init__(self, rows, truncated=False):
        self._rows, self._t = rows, truncated

    def rows(self, tid):
        assert tid == 10
        return self._rows, self._t


def on(monkeypatch, channel="CDUP"):
    monkeypatch.setenv("DUP_PDF_PROPOSALS_SLACK", "1")
    monkeypatch.setenv("DUP_PDF_PROPOSALS_CHANNEL", channel)


def mk(rows, tmp_path, counts=None, **kw):
    store = Store(tmp_path / "p.json")
    slack = RecSlack()
    return dp.DupPdfProposals(slack, FakeXano(rows, **kw), store=store, price_counts=pc(counts or {})), slack, store


# --- grouping -------------------------------------------------------------------------------------------------
def test_group_found_and_planted_negatives_not_proposed():
    rows = [row(1), row(2, assign="Supplemental 1"),                       # a real group on V1
            row(3, vid="V2"), row(4, vid="V3"),                              # same md5 under different venues
            row(5, vid="V4", md5=M2), row(6, vid="V4", md5=M2, show=False),  # same md5, only one visible
            row(7, vid="V5", md5=""), row(8, vid="V5", md5=""),              # empty md5
            row(9, vid="V6", md5=M3, fid="SAME"), row(10, vid="V6", md5=M3, fid="SAME", show=False),   # same Drive file, one hidden
            row(11, vid="V7", md5=dp.EMPTY_MD5), row(12, vid="V7", md5=dp.EMPTY_MD5)]                  # md5 of an empty file
    gs = dp.find_groups(rows)
    assert [(g.vendor_id, [r["id"] for r in g.rows]) for g in gs] == [("V1", [1, 2])]


def test_three_copies_and_two_groups_on_one_venue():
    rows = [row(1), row(2), row(3), row(4, md5=M2), row(5, md5=M2)]
    gs = dp.find_groups(rows)
    assert [len(g.rows) for g in gs] == [3, 2]


# --- keep rule --------------------------------------------------------------------------------------------------
def test_keep_primary_over_everything():
    g = dp.find_groups([row(1, assign="Past Season PDF 1", year="2027"), row(2, assign="Primary", year="2025")])[0]
    keep, hide = dp.choose_keep(g, {"P1": 9, "P2": 0})
    assert keep["id"] == 2 and [h["id"] for h in hide] == [1]


def test_keep_most_pricing_rows_when_neither_or_both_primary():
    g = dp.find_groups([row(1, assign="Primary"), row(2, assign="Primary")])[0]
    assert dp.choose_keep(g, {"P1": 1, "P2": 3})[0]["id"] == 2
    assert dp.choose_keep(g, {})[0]["id"] == 1                                  # then lowest id
    g = dp.find_groups([row(5, assign="Supplemental 1", year="2025"), row(3, assign="Supplemental 2", year="2027")])[0]
    assert dp.choose_keep(g, {})[0]["id"] == 3                                  # newest year
    g = dp.find_groups([row(5, assign="Supplemental 1", year="2026"), row(3, assign="Supplemental 2", year="2026")])[0]
    assert dp.choose_keep(g, {})[0]["id"] == 3                                  # lowest id last


# --- hold backs -------------------------------------------------------------------------------------------------
def test_held_when_hidden_copy_carries_pricing_the_keeper_lacks():
    rows = [row(1, assign="Primary"), row(2, assign="Past Season PDF 1")]
    d = dp.decide(rows, pc({"P2": 4, "P1": 0}))[0]
    assert d.keep["id"] == 1 and d.held and "tied to it" in d.held[0]
    assert dp.decide(rows, pc({"P2": 4, "P1": 4}))[0].held == []              # both carry them: only a repeated row


def test_held_when_pricing_unreadable_or_no_pdf_id_or_shared_id():
    rows = [row(1), row(2, assign="Supplemental 1")]
    def boom(v, p):
        raise RuntimeError("x")
    assert "could not be read" in dp.decide(rows, boom)[0].held[0]
    assert "no PDF_ID" in dp.decide([row(1), row(2, assign="Supplemental 1", pid="")], pc({}))[0].held[0]
    shared = [row(1), row(2, assign="Supplemental 1", pid="P1")]
    assert any("shared" in h for h in dp.decide(shared, pc({}))[0].held)


def test_held_when_hiding_would_leave_no_primary():
    g = dp.Group("V1", M1, [row(1, assign="Primary"), row(2, assign="Primary")])
    assert dp.hold_reasons(g, g.rows[0], [g.rows[1]], g.rows, {}) == []          # one Primary stays: fine
    assert any("no visible Primary" in h for h in dp.hold_reasons(g, g.rows[0], g.rows, g.rows, {}))   # all hidden: held


# --- posting ----------------------------------------------------------------------------------------------------
def test_flag_off_or_no_channel_posts_nothing(tmp_path, monkeypatch):
    rows = [row(1), row(2, assign="Supplemental 1")]
    b, slack, store = mk(rows, tmp_path)
    assert b.poll() == [] and slack.calls == [] and store.all() == []
    monkeypatch.setenv("DUP_PDF_PROPOSALS_SLACK", "1")            # flag on, channel unset: no default channel
    assert b.poll() == [] and slack.calls == []
    monkeypatch.delenv("DUP_PDF_PROPOSALS_SLACK")
    monkeypatch.setenv("DUP_PDF_PROPOSALS_CHANNEL", "CDUP")      # channel set, flag off
    assert b.poll() == [] and slack.calls == []


def test_one_card_per_venue_with_the_words(tmp_path, monkeypatch):
    on(monkeypatch)
    rows = [row(1, assign="Primary"), row(2, assign="Supplemental 1", year="2025"), row(3, vid="V2", name="Barn", md5=M2),
            row(4, vid="V2", name="Barn", md5=M2, assign="Past Season PDF 1")]
    b, slack, store = mk(rows, tmp_path)
    assert b.poll() == ["V1", "V2"]
    posts = slack.of("chat.postMessage")
    assert len(posts) == 2 and all(p["channel"] == "CDUP" for p in posts)
    blocks = str(posts[0]["blocks"])
    assert "Hide the extra copy" in blocks and "Leave as is" in blocks and "Approve and apply" not in blocks
    assert "Rose Hall" in blocks and "Keep this one" in blocks and "P1" in blocks and "P2" in blocks and "drive.google.com" in blocks
    assert not cards.validate(posts[0]["blocks"])
    assert {p["kind"] for p in store.all()} == {"pdf_hide"}


def test_cap_per_run(tmp_path, monkeypatch):
    on(monkeypatch)
    monkeypatch.setenv("DUP_PDF_PROPOSALS_MAX_PER_RUN", "2")
    rows = []
    for n in range(5):
        rows += [row(10 * n + 1, vid=f"V{n}", md5=M1), row(10 * n + 2, vid=f"V{n}", md5=M1, assign="Supplemental 1")]
    b, slack, store = mk(rows, tmp_path)
    assert len(b.poll()) == 2 and len(store.all()) == 2


def test_never_reproposed_pending_rejected_or_applied(tmp_path, monkeypatch):
    on(monkeypatch)
    t = [0.0]
    rows = [row(1), row(2, assign="Supplemental 1")]
    store = Store(tmp_path / "p.json")
    slack = RecSlack()
    b = dp.DupPdfProposals(slack, FakeXano(rows), store=store, price_counts=pc({}), clock=lambda: t[0])
    assert b.poll() == ["V1"]
    t[0] += 7 * 3600
    assert b.poll() == []                                          # pending card: not again
    p = store.all()[0]
    it = interactions.Interactions(slack=slack, store=store)
    assert it.handle(click(cards.ACTION_REJECT, p["id"], ts=p.get("ts"))) == "rejected"
    t[0] += 7 * 3600
    assert b.poll() == [] and len(slack.of("chat.postMessage")) == 1   # answered "Leave as is": never again


def test_interval_between_runs(tmp_path, monkeypatch):
    on(monkeypatch)
    t = [100.0]
    rows = [row(1), row(2, assign="Supplemental 1")]
    b = dp.DupPdfProposals(RecSlack(), FakeXano(rows), store=Store(tmp_path / "p.json"), price_counts=pc({}), clock=lambda: t[0])
    b.poll()
    reads = []
    b.xano = type("X", (), {"rows": lambda s, i: reads.append(1) or ([], False)})()
    t[0] += 60
    assert b.poll() == [] and reads == []                          # within the interval: the table is not read again


def test_held_and_partial_table_not_posted(tmp_path, monkeypatch):
    on(monkeypatch)
    rows = [row(1, assign="Primary"), row(2, assign="Supplemental 1")]
    b, slack, store = mk(rows, tmp_path, counts={"P2": 3})
    assert b.poll() == [] and slack.calls == []                    # hidden copy carries pricing: held for a person
    b, slack, store = mk(rows, tmp_path, truncated=True)
    assert b.poll() == [] and slack.calls == []                    # table only partly read: nothing proposed


# --- at click time ----------------------------------------------------------------------------------------------
def posted(tmp_path, monkeypatch):
    on(monkeypatch)
    rows = [row(1, assign="Primary"), row(2, assign="Supplemental 1")]
    b, slack, store = mk(rows, tmp_path)
    b.poll()
    return rows, slack, store, store.all()[0]


def approve(slack, store, p):
    it = interactions.Interactions(slack=slack, store=store)
    return it.handle(click(cards.ACTION_APPROVE, p["id"], ts=p.get("ts"))), store.get(p["id"])


def test_approve_unchanged_group_is_dry_run_only(tmp_path, monkeypatch):
    rows, slack, store, p = posted(tmp_path, monkeypatch)
    monkeypatch.setattr(dp, "live_rows", lambda vid: rows)
    out, after = approve(slack, store, p)
    assert out == "approved:dry_run" and "would hide P2" in after["result_text"] and "Nothing was written" in after["result_text"]


@pytest.mark.parametrize("change", ["hidden", "link", "new_copy", "gone", "md5"])
def test_stale_at_click_refuses_and_changes_nothing(tmp_path, monkeypatch, change):
    rows, slack, store, p = posted(tmp_path, monkeypatch)
    live = [dict(r) for r in rows]
    if change == "hidden":
        live[1]["Show_PDF"] = False
    elif change == "link":
        live[1]["PDF_Link"] = "https://example.com/other.pdf"
    elif change == "new_copy":
        live.append(row(9, assign="Supplemental 2"))
    elif change == "gone":
        live = live[:1]
    else:
        live[0]["drive_md5"] = M2
    monkeypatch.setattr(dp, "live_rows", lambda vid: live)
    out, after = approve(slack, store, p)
    assert out == "approved:failed" and "Nothing was changed" in after["result_text"]


def test_live_write_is_not_wired_even_with_dry_run_off(tmp_path, monkeypatch):
    monkeypatch.setenv("PDF_HIDE_DRY_RUN", "0")
    rows, slack, store, p = posted(tmp_path, monkeypatch)
    monkeypatch.setattr(dp, "live_rows", lambda vid: rows)
    res = appliers.pdf_hide(p["payload"], OWNER, p["id"], dry_run=False)
    assert res["ok"] is False and "not wired" in res["text"]
