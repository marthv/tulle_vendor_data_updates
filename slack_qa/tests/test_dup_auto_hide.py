"""Automatic hide of a byte-identical PDF copy on the SAME listing (owner 2026-12-09), no click. Temp stores, a fake ep578 and a fake
Drive: nothing real is touched. Every 'must not act' case is a planted bad case: if the guard is removed, the test fails."""
import pytest
import requests

import appliers
import cards
import config
import dup_pdf_proposals as dp
import interactions
from proposals import Store
from test_dup_pdf_proposals import FakeDrive, FakeXano, M1, M2, RecSlack, pc, row
from test_v2 import click

OWNER = "U05UJMCHUV6"
ROWS = [row(1, assign="Primary"), row(2, assign="Supplemental 1")]


class FakeEp578:
    """Stands in for the Xano endpoint: records every body, answers hide_apply / hide_undo like the proposed script."""
    def __init__(self, monkeypatch, reply_apply=None, reply_undo=None):
        self.bodies = []
        self.reply_apply = reply_apply
        self.reply_undo = reply_undo

        def post(url, json=None, headers=None, timeout=None):
            self.bodies.append(json)
            if json["mode"] == "hide_apply":
                data = self.reply_apply or {"status": "applied", "repointed_total": 1, "backup_id": 7, "hide_pdf_ids": json["hide_pdf_ids"]}
            else:
                data = self.reply_undo or {"status": "undone", "restored_total": 1, "backup_id": 7}

            class R:
                status_code = 200
                def json(self_): return data
            return R()
        monkeypatch.setattr(requests, "post", post)

    @property
    def applies(self):
        return [b for b in self.bodies if b["mode"] == "hide_apply"]


@pytest.fixture(autouse=True)
def _env(monkeypatch):
    import drive_ro
    monkeypatch.setattr(drive_ro, "get", lambda: FakeDrive())
    for k in ("DUP_PDF_PROPOSALS_SLACK", "DUP_PDF_PROPOSALS_CHANNEL", "DUP_PDF_AUTO_HIDE", "DUP_PDF_AUTO_HIDE_DAILY_CAP",
              "PDF_HIDE_DRY_RUN", "QA_APPROVERS", "DUP_PDF_PROPOSALS_MAX_PER_RUN"):
        monkeypatch.delenv(k, raising=False)
    monkeypatch.setenv("XANO_MERGE_URL", "https://x.example/api:g/vendor/merge")
    monkeypatch.setenv("XANO_MERGE_SECRET", "s3cret-for-tests")
    monkeypatch.setenv("DUP_PDF_PROPOSALS_CHANNEL", "CDUP")
    monkeypatch.setattr(dp, "live_rows", lambda vid: ROWS)


def mk(tmp_path, rows=None, counts=None):
    t = [0.0]
    store = Store(tmp_path / "p.json")
    slack = RecSlack()
    b = dp.DupPdfProposals(slack, FakeXano(rows or ROWS), store=store, price_counts=pc(counts or {}), clock=lambda: t[0])
    return b, slack, store, t


def later(b, t):
    t[0] += 7 * 3600
    return b.poll()


def live(monkeypatch):
    monkeypatch.setenv("DUP_PDF_AUTO_HIDE", "1")
    monkeypatch.setenv("PDF_HIDE_DRY_RUN", "0")


# --- the happy path -------------------------------------------------------------------------------------------------------
def test_identical_copy_is_hidden_with_one_message_and_an_undo_button(tmp_path, monkeypatch):
    live(monkeypatch)
    ep = FakeEp578(monkeypatch)
    b, slack, store, t = mk(tmp_path)
    assert b.poll() == [] and b.last_auto == ["V1"]
    assert len(ep.applies) == 1
    body = ep.applies[0]
    assert body["hide_pdf_ids"] == ["P2"] and body["survivor_vendor_id"] == "V1" and body["approved_by"] == cards.AUTO_USER
    assert "loser_vendor_ids" not in body
    posts = slack.of("chat.postMessage")
    assert len(posts) == 1 and posts[0]["channel"] == "CDUP"
    text = str(posts[0])
    assert "Hidden automatically by Tulle Bot" in text and "Undo hide" in text and "P2" in text and "Rose Hall" in text and "identical" in text
    p = store.all()[0]
    assert p["status"] == "applied" and p["source"] == dp.AUTO_SOURCE and p["decided_by"] == cards.AUTO_USER
    assert cards.validate(cards.render(p)[1]) == []


def test_undo_button_calls_hide_undo_and_reports_the_result(tmp_path, monkeypatch):
    live(monkeypatch)
    ep = FakeEp578(monkeypatch)
    b, slack, store, t = mk(tmp_path)
    b.poll()
    p = store.all()[0]
    it = interactions.Interactions(slack=slack, store=store)
    assert it.handle(click(cards.ACTION_UNDO, p["id"], ts=p.get("ts"))) == "undo:ok"
    assert [x["mode"] for x in ep.bodies] == ["hide_apply", "hide_undo"]
    after = store.get(p["id"])
    assert after["status"] == "undone" and "restored from backup 7" in after["result_text"]
    upd = str(slack.of("chat.update")[-1])
    assert "Hide undone" in upd and "hidden automatically by Tulle Bot" in upd


def test_undo_then_rescan_never_hides_it_again(tmp_path, monkeypatch):          # planted: undo must be final
    live(monkeypatch)
    ep = FakeEp578(monkeypatch)
    b, slack, store, t = mk(tmp_path)
    b.poll()
    p = store.all()[0]
    interactions.Interactions(slack=slack, store=store).handle(click(cards.ACTION_UNDO, p["id"], ts=p.get("ts")))
    assert later(b, t) == [] and b.last_auto == [] and later(b, t) == []
    assert len(ep.applies) == 1 and len(slack.of("chat.postMessage")) == 1


def test_restart_does_not_hide_twice(tmp_path, monkeypatch):                    # a new process = new object, same store file
    live(monkeypatch)
    ep = FakeEp578(monkeypatch)
    b, slack, store, t = mk(tmp_path)
    b.poll()
    b2 = dp.DupPdfProposals(slack, FakeXano(ROWS), store=Store(tmp_path / "p.json"), price_counts=pc({}), clock=lambda: 0.0)
    assert b2.poll() == [] and b2.last_auto == []
    assert len(ep.applies) == 1 and len(slack.of("chat.postMessage")) == 1


def test_crash_after_the_record_before_the_write_does_not_retry(tmp_path, monkeypatch):    # record exists in 'applying': sweep makes it unknown
    live(monkeypatch)
    ep = FakeEp578(monkeypatch)
    b, slack, store, t = mk(tmp_path)
    pr = dp.build(*[(lambda d: (d.group, d.keep, d.hide, d.counts))(dp.decide(ROWS, pc({}))[0])][0])
    p = store.create(pr["kind"], pr["title"], pr["what"], pr["why"], pr["next_steps"], pr["payload"], key=pr["key"], source=dp.AUTO_SOURCE, dry_run=False)
    store.transition(p["id"], {"pending"}, "applying", cards.AUTO_USER)
    assert b.poll() == [] and b.last_auto == [] and ep.bodies == []


# --- off / dry run -------------------------------------------------------------------------------------------------------------
def test_flag_off_does_nothing_at_all(tmp_path, monkeypatch):
    monkeypatch.setenv("PDF_HIDE_DRY_RUN", "0")
    ep = FakeEp578(monkeypatch)
    b, slack, store, t = mk(tmp_path)
    assert b.poll() == [] and b.last_auto == [] and ep.bodies == [] and slack.calls == [] and store.all() == []


def test_flag_off_with_cards_on_still_gives_a_card_not_an_action(tmp_path, monkeypatch):
    monkeypatch.setenv("DUP_PDF_PROPOSALS_SLACK", "1")
    ep = FakeEp578(monkeypatch)
    b, slack, store, t = mk(tmp_path)
    assert b.poll() == ["V1"] and ep.bodies == [] and store.all()[0]["status"] == "pending"


def test_dry_run_posts_would_hide_and_writes_nothing_and_is_not_repeated(tmp_path, monkeypatch):
    monkeypatch.setenv("DUP_PDF_AUTO_HIDE", "1")                                  # PDF_HIDE_DRY_RUN unset = on
    ep = FakeEp578(monkeypatch)
    b, slack, store, t = mk(tmp_path)
    b.poll()
    assert b.last_auto == ["V1"] and ep.bodies == []
    text = str(slack.of("chat.postMessage")[0])
    assert "would hide" in text and "Nothing was written" in text
    assert not [b for b in slack.of("chat.postMessage")[0]["blocks"] if b["type"] == "actions"]
    assert store.all()[0]["status"] == "dry_run"
    assert later(b, t) == [] and b.last_auto == [] and len(slack.of("chat.postMessage")) == 1


def test_dry_run_then_going_live_acts_once(tmp_path, monkeypatch):
    monkeypatch.setenv("DUP_PDF_AUTO_HIDE", "1")
    ep = FakeEp578(monkeypatch)
    b, slack, store, t = mk(tmp_path)
    b.poll()
    monkeypatch.setenv("PDF_HIDE_DRY_RUN", "0")
    later(b, t)
    assert b.last_auto == ["V1"] and len(ep.applies) == 1
    later(b, t)
    assert len(ep.applies) == 1


def test_kill_switch_stops_mid_run(tmp_path, monkeypatch):
    live(monkeypatch)
    ep = FakeEp578(monkeypatch)
    rows = [row(1, vid="V1"), row(2, vid="V1", assign="Supplemental 1"), row(3, vid="V2"), row(4, vid="V2", assign="Supplemental 1")]
    b, slack, store, t = mk(tmp_path, rows)
    real = dp.DupPdfProposals.auto_hide

    def once_then_off(self, d, store, channel):
        out = real(self, d, store, channel)
        monkeypatch.setenv("DUP_PDF_AUTO_HIDE", "0")
        return out
    monkeypatch.setattr(dp.DupPdfProposals, "auto_hide", once_then_off)
    monkeypatch.setattr(dp, "live_rows", lambda vid: rows)
    b.poll()
    assert len(ep.applies) == 1


# --- planted bad cases: it must NOT act -----------------------------------------------------------------------------------------
def _expect_no_action(tmp_path, monkeypatch, rows=None, counts=None, drive=None):
    live(monkeypatch)
    if drive is not None:
        import drive_ro
        monkeypatch.setattr(drive_ro, "get", lambda: drive)
    ep = FakeEp578(monkeypatch)
    b, slack, store, t = mk(tmp_path, rows, counts)
    if rows:
        monkeypatch.setattr(dp, "live_rows", lambda vid: rows)
    assert b.poll() == [] and b.last_auto == []
    assert ep.bodies == [] and slack.calls == []
    return store


def test_changed_md5_in_drive_is_not_hidden(tmp_path, monkeypatch):
    store = _expect_no_action(tmp_path, monkeypatch, drive=FakeDrive({"F2": M2}))
    assert store.all() == []                                                        # no sticky record either: a later scan may retry


def test_drive_unreadable_is_not_hidden(tmp_path, monkeypatch):
    store = _expect_no_action(tmp_path, monkeypatch, drive=FakeDrive(fail={"F2"}))
    assert store.all() == []


def test_no_drive_credential_is_not_hidden(tmp_path, monkeypatch):
    import drive_ro
    live(monkeypatch)
    monkeypatch.setattr(drive_ro, "get", lambda: None)
    ep = FakeEp578(monkeypatch)
    b, slack, store, t = mk(tmp_path)
    assert b.poll() == [] and ep.bodies == [] and store.all() == []


def test_same_file_on_different_venues_is_not_a_pair(tmp_path, monkeypatch):
    _expect_no_action(tmp_path, monkeypatch, rows=[row(1, vid="V1"), row(2, vid="V2")])


def test_table_md5_differs_is_not_a_pair(tmp_path, monkeypatch):
    _expect_no_action(tmp_path, monkeypatch, rows=[row(1), row(2, md5=M2, assign="Supplemental 1")])


def test_price_count_mismatch_is_not_hidden(tmp_path, monkeypatch):
    # kept copy has MORE prices than the copy to hide (so the hold-back rule alone would pass it): still a person's call
    store = _expect_no_action(tmp_path, monkeypatch, counts={"P1": 5, "P2": 3})
    assert store.all() == []


def test_price_count_mismatch_hidden_has_more_is_held_too(tmp_path, monkeypatch):
    _expect_no_action(tmp_path, monkeypatch, counts={"P1": 2, "P2": 4})


def test_different_year_labels_are_not_hidden_automatically(tmp_path, monkeypatch):
    rows = [row(1, year="2025"), row(2, assign="Supplemental 1", year="2026")]
    _expect_no_action(tmp_path, monkeypatch, rows=rows)


def test_different_year_labels_still_get_a_card_when_cards_are_on(tmp_path, monkeypatch):
    live(monkeypatch)
    monkeypatch.setenv("DUP_PDF_PROPOSALS_SLACK", "1")
    ep = FakeEp578(monkeypatch)
    rows = [row(1, year="2025"), row(2, assign="Supplemental 1", year="2026")]
    b, slack, store, t = mk(tmp_path, rows)
    assert b.poll() == ["V1"] and b.last_auto == [] and ep.bodies == []
    assert store.all()[0]["status"] == "pending" and "Undo" not in str(slack.calls)


def test_rows_changed_since_the_scan_is_not_hidden(tmp_path, monkeypatch):
    live(monkeypatch)
    ep = FakeEp578(monkeypatch)
    b, slack, store, t = mk(tmp_path)
    monkeypatch.setattr(dp, "live_rows", lambda vid: [ROWS[0], dict(ROWS[1], Show_PDF=False)])
    assert b.poll() == [] and b.last_auto == [] and ep.bodies == []


@pytest.mark.parametrize("status", ["pending", "rejected", "dry_run", "failed", "undone", "applied", "unknown"])
def test_pair_that_already_has_a_card_or_decision_is_never_touched(tmp_path, monkeypatch, status):
    live(monkeypatch)
    ep = FakeEp578(monkeypatch)
    b, slack, store, t = mk(tmp_path)
    pr = dp.build(*[(lambda d: (d.group, d.keep, d.hide, d.counts))(dp.decide(ROWS, pc({}))[0])][0])
    p = store.create(pr["kind"], pr["title"], pr["what"], pr["why"], pr["next_steps"], pr["payload"], key=pr["key"], source="dup_pdf_proposals")
    store._data["proposals"][p["id"]]["status"] = status
    store._save()
    assert b.poll() == [] and b.last_auto == [] and ep.bodies == [] and slack.calls == []


def test_a_new_file_on_the_same_listing_after_an_undo_is_a_new_pair(tmp_path, monkeypatch):
    live(monkeypatch)
    ep = FakeEp578(monkeypatch)
    b, slack, store, t = mk(tmp_path)
    b.poll()
    p = store.all()[0]
    interactions.Interactions(slack=slack, store=store).handle(click(cards.ACTION_UNDO, p["id"], ts=p.get("ts")))
    new = [row(1, md5=M2), row(2, md5=M2, assign="Supplemental 1")]
    b.xano._rows = new
    monkeypatch.setattr(dp, "live_rows", lambda vid: new)
    import drive_ro
    monkeypatch.setattr(drive_ro, "get", lambda: FakeDrive({"F1": M2, "F2": M2}))
    later(b, t)
    assert b.last_auto == ["V1"] and len(ep.applies) == 2


# --- the cap --------------------------------------------------------------------------------------------------------------------
def test_daily_cap_stops_further_hides(tmp_path, monkeypatch):
    live(monkeypatch)
    monkeypatch.setenv("DUP_PDF_AUTO_HIDE_DAILY_CAP", "2")
    ep = FakeEp578(monkeypatch)
    rows = []
    for n in range(1, 5):
        rows += [row(n * 10 + 1, vid=f"V{n}"), row(n * 10 + 2, vid=f"V{n}", assign="Supplemental 1")]
    b, slack, store, t = mk(tmp_path, rows)
    monkeypatch.setattr(dp, "live_rows", lambda vid: rows)
    b.poll()
    assert b.last_auto == ["V1", "V2"] and len(ep.applies) == 2 and len(slack.of("chat.postMessage")) == 2
    later(b, t)
    assert len(ep.applies) == 2                                                 # still the same day: cap holds on the next scan


def test_cap_zero_means_none(tmp_path, monkeypatch):
    live(monkeypatch)
    monkeypatch.setenv("DUP_PDF_AUTO_HIDE_DAILY_CAP", "0")
    ep = FakeEp578(monkeypatch)
    b, slack, store, t = mk(tmp_path)
    assert b.poll() == [] and ep.bodies == []


def test_default_cap_is_ten():
    assert config.dup_pdf_auto_hide_daily_cap() == 10 and config.dup_pdf_auto_hide() is False and config.pdf_hide_dry_run() is True


# --- endpoint refusals / unknown -------------------------------------------------------------------------------------------------
def test_endpoint_not_confirming_is_unknown_and_not_retried(tmp_path, monkeypatch):
    live(monkeypatch)
    ep = FakeEp578(monkeypatch, reply_apply={"status": "applied", "backup_id": 7})        # no hide_pdf_ids
    b, slack, store, t = mk(tmp_path)
    b.poll()
    assert store.all()[0]["status"] == "unknown" and "Hidden automatically by Tulle Bot" not in str(slack.of("chat.postMessage")[0])
    later(b, t)
    assert len(ep.applies) == 1


def test_old_endpoint_without_hide_mode_changes_nothing_and_is_not_retried(tmp_path, monkeypatch):
    live(monkeypatch)

    def post(url, json=None, headers=None, timeout=None):
        class R:
            status_code = 400
            def json(self_): return {"message": "mode must be one of apply, undo"}
        return R()
    monkeypatch.setattr(requests, "post", post)
    b, slack, store, t = mk(tmp_path)
    b.poll()
    assert store.all()[0]["status"] == "failed"
    later(b, t)
    assert len(slack.of("chat.postMessage")) == 1


def test_audit_log_has_a_line_for_the_action(tmp_path, monkeypatch):
    live(monkeypatch)
    FakeEp578(monkeypatch)
    b, slack, store, t = mk(tmp_path)
    b.poll()
    log = (tmp_path / "decisions.jsonl").read_text()
    assert '"event": "auto_hide"' in log and '"outcome": "applied"' in log and "P2" in log
