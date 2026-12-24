import json
import logging
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))
import vendor_review_core as core  # noqa: E402
from vendor_review_fixtures import ACCOUNT, BIZ, INTEL, SECRET, FakeXano, raw_queue  # noqa: E402


@pytest.fixture(autouse=True)
def env(monkeypatch, tmp_path):
    monkeypatch.setenv("ANALYTICS_EXPORT_SECRET", SECRET)
    monkeypatch.setenv("STATE_DIR", str(tmp_path))
    monkeypatch.delenv("VENDOR_REVIEW_DRY_RUN", raising=False)
    monkeypatch.delenv("VENDOR_REVIEW_ENABLED", raising=False)
    monkeypatch.delenv("XANO_VENDOR_BASE", raising=False)


def live(monkeypatch):
    monkeypatch.setenv("VENDOR_REVIEW_DRY_RUN", "0")


# --- queue parsing ------------------------------------------------------------------------------------------------------
def test_parse_queue_indexes_accounts_and_drops_junk():
    q = core.parse_queue(raw_queue(BIZ, INTEL) | {"submissions": [BIZ, INTEL, "junk", {"no_id": 1}]})
    assert [s["id"] for s in q["submissions"]] == [55, 56]
    assert q["accounts"][26]["contact_name"] == "QA Tester"
    assert core.parse_queue("nope") is None and core.parse_queue(None) is None


def test_fetch_queue_sends_secret_as_input_and_status_filter():
    x = FakeXano(BIZ, INTEL)
    seen = {}
    def get(url, params=None, timeout=None):
        seen.update(url=url, params=params)
        return x.get(url, params, timeout)
    q = core.fetch_queue("pending", get=get)
    assert seen["url"].endswith("/vendor_admin/queue") and seen["params"] == {"secret": SECRET, "status": "pending"}
    assert len(q["submissions"]) == 2


def test_fetch_queue_failure_is_none_and_never_logs_secret(caplog):
    def boom(url, params=None, timeout=None):
        raise RuntimeError(f"connection to {url}?secret={SECRET} failed")
    with caplog.at_level(logging.DEBUG):
        assert core.fetch_queue(get=boom) is None
    assert SECRET not in caplog.text


# --- rules ------------------------------------------------------------------------------------------------------------------
def test_check_decision_rules():
    assert core.check_decision(INTEL, "approve") == ""
    assert core.check_decision(BIZ, "approve", link="V1") == "" and core.check_decision(BIZ, "approve", link="none") == ""
    assert "reason" in core.check_decision(BIZ, "reject", "  ")
    assert core.check_decision(BIZ, "reject", "Needs a real website") == ""
    done = dict(BIZ, status="approved", reviewed_by="slack:Des")
    assert "already approved by slack:Des" in core.check_decision(done, "approve")
    assert "already" in core.check_decision(done, "reject", "x")
    assert core.check_decision(done, "undo") == ""
    for st in ("pending", "applied", "withdrawn"):
        assert "nothing to undo" in core.check_decision(dict(BIZ, status=st), "undo")
    assert "isn't in the queue" in core.check_decision(None, "approve")


# --- the one write ------------------------------------------------------------------------------------------------------------
def test_dry_run_is_the_default_and_sends_nothing():
    def post(*a, **k):
        raise AssertionError("dry run must not call the network")
    assert core.dry_run() is True
    res = core.send_update(56, "approved", "slack:Des (U1)", post=post)
    assert res["ok"] and res["dry_run"] and not res["changed"] and "DRY RUN" in res["message"]
    assert res["request"]["secret"] == "[secret]" and SECRET not in json.dumps(res)


@pytest.mark.parametrize("v", ["", "O", "flase", "off!"])
def test_dry_run_fails_closed_on_typos(monkeypatch, v):
    monkeypatch.setenv("VENDOR_REVIEW_DRY_RUN", v)
    assert core.dry_run() is True


@pytest.mark.parametrize("v", ["0", "false", "No", "OFF"])
def test_dry_run_off_only_when_explicit(monkeypatch, v):
    monkeypatch.setenv("VENDOR_REVIEW_DRY_RUN", v)
    assert core.dry_run() is False


def test_applied_and_withdrawn_can_never_be_sent(monkeypatch):
    live(monkeypatch)
    x = FakeXano(BIZ)
    for st in ("applied", "withdrawn", "bogus"):
        res = core.send_update(55, st, "a", post=x.post)
        assert not res["ok"] and not x.posts


def test_real_send_builds_the_ep252_request(monkeypatch):
    live(monkeypatch)
    x = FakeXano(BIZ)
    res = core.send_update(55, "rejected", "slack:Des (U1)", "Site is down", post=x.post, before="pending", source="slack")
    assert res["ok"] and res["changed"]
    url, body = x.posts[0]
    assert url.endswith("/vendor_admin/submission_update")
    assert body == {"submission_id": 55, "status": "rejected", "actor": "slack:Des (U1)", "review_note": "Site is down", "secret": SECRET}
    assert SECRET not in json.dumps(res)                    # the returned request is redacted


def test_kill_switch_blocks_writes(monkeypatch):
    live(monkeypatch)
    monkeypatch.setenv("VENDOR_REVIEW_ENABLED", "0")
    x = FakeXano(BIZ)
    assert not core.send_update(55, "approved", "a", post=x.post)["ok"] and not x.posts


def test_retries_5xx_then_reports_failure_without_secret(monkeypatch):
    live(monkeypatch)
    monkeypatch.setattr(core.time, "sleep", lambda s: None)
    calls = []
    def post(url, json=None, timeout=None):
        calls.append(1)
        return FakeXano._R({}, 503)
    res = core.send_update(55, "approved", "a", post=post)
    assert not res["ok"] and len(calls) == 3 and "NOT saved" in res["message"]


def test_4xx_is_not_retried(monkeypatch):
    live(monkeypatch)
    calls = []
    def post(url, json=None, timeout=None):
        calls.append(1)
        return FakeXano._R({}, 403)
    assert not core.send_update(55, "approved", "a", post=post)["ok"] and len(calls) == 1


def test_secret_never_in_log_or_decisions_file(monkeypatch, caplog, tmp_path):
    live(monkeypatch)
    x = FakeXano(BIZ)
    def leaky(url, json=None, timeout=None):
        raise RuntimeError(f"POST {url} body={json}")
    monkeypatch.setattr(core.time, "sleep", lambda s: None)
    with caplog.at_level(logging.DEBUG):
        core.send_update(55, "approved", "a", post=leaky)
        core.send_update(55, "approved", "a", post=x.post)
        monkeypatch.setenv("VENDOR_REVIEW_DRY_RUN", "1")
        core.send_update(55, "approved", "a")
    assert SECRET not in caplog.text
    assert SECRET not in (tmp_path / "vendor_review_decisions.jsonl").read_text(encoding="utf-8")


def test_missing_secret_blocks_real_write(monkeypatch):
    live(monkeypatch)
    monkeypatch.delenv("ANALYTICS_EXPORT_SECRET")
    x = FakeXano(BIZ)
    res = core.send_update(55, "approved", "a", post=x.post)
    assert not res["ok"] and not x.posts


def test_every_attempt_is_logged_with_who_and_when(monkeypatch):
    core.send_update(56, "approved", "slack:Des (U1)", before="pending", source="slack")
    rec = core.read_decisions()[0]
    assert (rec["submission_id"], rec["from"], rec["to"], rec["actor"], rec["dry_run"], rec["source"]) == (56, "pending", "approved", "slack:Des (U1)", True, "slack")
    assert rec["at"].endswith("+00:00")


# --- decide(): re-read, rule, one write ----------------------------------------------------------------------------------------
def test_decide_approve_then_double_click_is_a_noop(monkeypatch):
    live(monkeypatch)
    x = FakeXano(BIZ, INTEL)
    a = core.decide(56, "approve", "slack:Des (U1)", get=x.get, post=x.post)
    b = core.decide(56, "approve", "slack:Des (U1)", get=x.get, post=x.post)
    assert a["ok"] and a["changed"] and not b["ok"] and "already approved" in b["message"]
    assert len(x.posts) == 1 and x.posts[0][1]["submission_id"] == 56


def test_decide_reject_needs_note_and_sends_nothing_without_it(monkeypatch):
    live(monkeypatch)
    x = FakeXano(INTEL)
    res = core.decide(56, "reject", "a", "   ", get=x.get, post=x.post)
    assert not res["ok"] and not x.posts and x.rows[56]["status"] == "pending"


def test_decide_refuses_an_already_decided_row_even_if_the_card_was_stale(monkeypatch):
    live(monkeypatch)
    x = FakeXano(dict(INTEL, status="rejected", reviewed_by="dash:kate"))
    res = core.decide(56, "approve", "slack:Des", get=x.get, post=x.post)
    assert not res["ok"] and "already rejected by dash:kate" in res["message"] and not x.posts


def test_undo_returns_to_pending(monkeypatch):
    live(monkeypatch)
    x = FakeXano(dict(BIZ, status="approved"))
    res = core.decide(55, "undo", "slack:Des", get=x.get, post=x.post)
    assert res["changed"] and x.rows[55]["status"] == "pending" and x.posts[0][1]["status"] == "pending"
    assert x.posts[0][1]["review_note"] == ""           # undo clears any old rejection reason explicitly


def test_decide_when_queue_unreadable_writes_nothing(monkeypatch):
    live(monkeypatch)
    x = FakeXano(BIZ)
    res = core.decide(55, "approve", "a", get=lambda *a, **k: FakeXano._R({}, 500), post=x.post)
    assert not res["ok"] and not x.posts


def test_decide_unknown_id_and_bad_id(monkeypatch):
    live(monkeypatch)
    x = FakeXano(BIZ)
    assert not core.decide(999, "approve", "a", get=x.get, post=x.post)["ok"]
    assert not core.decide("abc", "approve", "a", get=x.get, post=x.post)["ok"] and not x.posts


# --- readable view -----------------------------------------------------------------------------------------------------------------
def test_describe_venue_intel_uses_question_labels_and_proof_links():
    d = core.describe(INTEL, ACCOUNT)
    flat = {(h, l): t for h, rows in d["sections"] for l, t in rows}
    assert flat[("Décor rules", "Candles")] == "Open flame OK"
    assert flat[("Timing & curfew", "Music must end by")] == "10pm"
    assert flat[("Load-in & access", "How do vendors get in?")] == "Street-level"
    assert flat[("Load-in & access", "Load-in window before the ceremony")] == "Under 2 hrs"
    assert flat[("Venue", "Knows the venue")].startswith("Toured it")
    assert ("Proof photo", core.file_base() + "/vault/xyz/qa_proof.png") in d["links"]
    assert any(h == "Tips" for h, _ in d["sections"])


def test_describe_business_profile_shows_pricing_and_guide():
    d = core.describe(BIZ, ACCOUNT)
    flat = {(h, l): t for h, rows in d["sections"] for l, t in rows}
    assert flat[("Pricing", "Starting price")] == "$4,500" and flat[("Pricing", "Basis")] == "Minimum spend"
    assert flat[("Business", "Years in business")] == "2-5 years".replace("-", "–")
    assert flat[("Tulle page", "Page on this submission before review (the vendor's own pick, not verified)")] == "none"
    assert ("Pricing guide (link)", "https://tulletogether.app/qa-guide") in d["links"]
    assert any(l == "Pricing guide (file)" for l, _ in d["links"])


@pytest.mark.parametrize("payload", [None, "str", [], {"answers": "x"}, {"venue": 5, "proof": []}, {"pricing": "x", "name": 1}])
def test_describe_never_raises_on_bad_payloads(payload):
    for kind in ("business_profile", "venue_intel", "other"):
        core.describe({"id": 1, "kind": kind, "payload": payload}, None)


def test_unknown_answer_category_is_shown_not_dropped():
    rows = core.answer_lines({"brand_new": {"q": "v"}})
    assert rows == [("brand_new", [("q", "v")])]


def test_short_summary_has_no_account_email():
    assert "example.invalid" not in core.short_summary(INTEL, ACCOUNT) + core.short_summary(BIZ, ACCOUNT)


def test_search_pages_filters_to_tulle_pages_and_is_read_only():
    class R:
        status_code = 200
        def json(self): return [{"source": "tulle", "key": "V12", "name": "A", "state": "NY", "category": "Florist"},
                                {"source": "preferred", "key": "p", "name": "B"}]
    seen = {}
    def get(url, params=None, timeout=None):
        seen["url"] = url
        return R()
    out = core.search_pages("flo", "business_profile", get=get)
    assert [o["vendor_id"] for o in out] == ["V12"] and seen["url"].endswith("vendor/network/businesses")
    assert core.search_pages("x", "venue_intel", get=get) == []
    core.search_pages("fl", "venue_intel", get=get)
    assert seen["url"].endswith("vendor/venues/search")
    assert core.claim_picker_enabled() is True          # on by default; VENDOR_REVIEW_CLAIM_PICKER=0 turns it off


def test_claim_picker_flag_off_only_when_explicit(monkeypatch):
    monkeypatch.setenv("VENDOR_REVIEW_CLAIM_PICKER", "0")
    assert core.claim_picker_enabled() is False


# --- claim link ---------------------------------------------------------------------------------------------------------------
def approved_biz(**kw):
    return dict(BIZ, status="approved", reviewed_by="dash:des", vendor_id="V12", **kw)


def test_link_is_sent_only_when_chosen(monkeypatch):
    live(monkeypatch)
    x = FakeXano(INTEL)
    core.decide(56, "approve", "dash:des", "", get=x.get, post=x.post)
    assert "link_vendor_id" not in x.posts[0][1]                      # not chosen -> not in the request body at all
    x2 = FakeXano(BIZ)
    res = core.decide(55, "approve", "dash:des", "", get=x2.get, post=x2.post, link_vendor_id="V123")
    assert res["ok"] and x2.posts[0][1]["link_vendor_id"] == "V123" and x2.posts[0][1]["status"] == "approved"
    assert x2.rows[55]["vendor_id"] == "V123"


def test_none_clears_the_link_via_link_action_and_resends_the_existing_vendor_note(monkeypatch):
    live(monkeypatch)
    x = FakeXano(approved_biz(review_note="Looks good"))
    res = core.decide(55, "link", "dash:des", "", get=x.get, post=x.post, link_vendor_id="none")
    body = x.posts[0][1]
    assert res["ok"] and body["link_vendor_id"] == "none" and body["status"] == "approved"
    assert body["review_note"] == "Looks good" and x.rows[55]["review_note"] == "Looks good"   # ep252 would blank a missing note
    assert x.rows[55]["vendor_id"] == ""


@pytest.mark.parametrize("bad", ["v12", "V", "12", "V12; drop", "V1 2", " V12", "NONE", "", "../V1"])
def test_bad_link_shape_is_refused_before_any_request(monkeypatch, bad):
    live(monkeypatch)
    x = FakeXano(BIZ)
    res = core.decide(55, "approve", "a", "", get=x.get, post=x.post, link_vendor_id=bad)
    assert not res["ok"] and not x.posts and "V123" in res["message"]
    direct = core.send_update(55, "approved", "a", "", post=x.post, link_vendor_id=bad)
    assert not direct["ok"] and not x.posts


def test_link_with_reject_or_undo_is_refused(monkeypatch):
    live(monkeypatch)
    x = FakeXano(BIZ)
    assert not core.decide(55, "reject", "a", "Because", get=x.get, post=x.post, link_vendor_id="V1")["ok"]
    assert not core.send_update(55, "rejected", "a", "x", post=x.post, link_vendor_id="V1")["ok"]
    y = FakeXano(approved_biz())
    assert not core.decide(55, "undo", "a", "", get=y.get, post=y.post, link_vendor_id="V1")["ok"]
    assert not x.posts and not y.posts


def test_link_on_venue_intel_is_refused(monkeypatch):
    live(monkeypatch)
    x = FakeXano(INTEL, dict(INTEL, id=57, status="approved"))
    assert "business profile" in core.decide(56, "approve", "a", "", get=x.get, post=x.post, link_vendor_id="V1")["message"]
    assert not core.decide(57, "link", "a", "", get=x.get, post=x.post, link_vendor_id="none")["ok"]
    assert not x.posts


def test_link_action_needs_an_approved_row(monkeypatch):
    live(monkeypatch)
    x = FakeXano(BIZ, dict(approved_biz(), id=60, status="applied"))
    assert not core.decide(55, "link", "a", "", get=x.get, post=x.post, link_vendor_id="V1")["ok"]       # still pending
    assert "applied" in core.decide(60, "link", "a", "", get=x.get, post=x.post, link_vendor_id="V1")["message"]
    assert not core.decide(55, "link", "a", "", get=x.get, post=x.post)["ok"]                               # no link given
    assert not x.posts


def test_server_error_message_is_shown_verbatim_without_the_secret(monkeypatch):
    live(monkeypatch)
    x = FakeXano(BIZ)
    x.fail = (400, "That Tulle page is already linked to another vendor account (#9).")
    res = core.decide(55, "approve", "a", "", get=x.get, post=x.post, link_vendor_id="V123")
    assert not res["ok"] and not res["changed"]
    assert "That Tulle page is already linked to another vendor account (#9)." in res["message"] and SECRET not in res["message"]
    assert len(x.posts) == 1                                                                           # 4xx is not retried


def test_dry_run_with_a_link_sends_nothing_and_says_so():
    def post(*a, **k):
        raise AssertionError("dry run must not call the network")
    res = core.send_update(55, "approved", "dash:des", "", post=post, link_vendor_id="V123", before_link="")
    assert res["ok"] and not res["changed"] and "link it to V123" in res["message"]
    assert res["request"]["link_vendor_id"] == "V123" and res["request"]["secret"] == "[secret]"


def test_decisions_log_records_old_and_new_link(monkeypatch):
    live(monkeypatch)
    x = FakeXano(approved_biz())
    core.decide(55, "link", "dash:des", "", get=x.get, post=x.post, link_vendor_id="V999")
    core.decide(55, "link", "dash:des", "", get=x.get, post=x.post, link_vendor_id="none")
    last, first = core.read_decisions()[:2]
    assert (first["link_from"], first["link_to"]) == ("V12", "V999")
    assert (last["link_from"], last["link_to"]) == ("V999", "none")
    plain = FakeXano(INTEL)
    core.decide(56, "approve", "dash:des", "", get=plain.get, post=plain.post)
    assert "link_to" not in core.read_decisions()[0]


# --- review_note: the client still sends "" so ep252 can clear an old reason -----------------------------------------------------
def test_undo_and_approve_without_note_still_send_an_empty_review_note(monkeypatch):
    live(monkeypatch)
    x = FakeXano(dict(BIZ, status="rejected", review_note="this is a test"))
    core.decide(55, "undo", "a", "", get=x.get, post=x.post)
    assert x.posts[0][1]["review_note"] == "" and x.rows[55]["review_note"] == ""
    core.decide(55, "approve", "a", "", get=x.get, post=x.post, link_vendor_id="none")
    assert x.posts[1][1]["review_note"] == ""
    core.decide(55, "undo", "a", "", get=x.get, post=x.post)
    core.decide(55, "reject", "a", "Needs a website", get=x.get, post=x.post)
    assert x.posts[-1][1]["review_note"] == "Needs a website"


# --- every business-profile approval names a page (or "none") -----------------------------------------------------------------------------
def test_business_profile_approve_without_a_choice_is_refused_before_any_request(monkeypatch):
    live(monkeypatch)
    x = FakeXano(BIZ)
    res = core.decide(55, "approve", "dash:des", "", get=x.get, post=x.post)
    assert not res["ok"] and res["message"] == core.NEEDS_PAGE and not x.posts and x.rows[55]["status"] == "pending"
    assert core.check_decision(BIZ, "approve", link=None) == core.NEEDS_PAGE


def test_business_profile_approve_with_none_or_a_page_goes_through(monkeypatch):
    live(monkeypatch)
    x = FakeXano(BIZ, dict(BIZ, id=61))
    assert core.decide(55, "approve", "a", "", get=x.get, post=x.post, link_vendor_id="none")["changed"]
    assert core.decide(61, "approve", "a", "", get=x.get, post=x.post, link_vendor_id="V9")["changed"]
    assert [p[1]["link_vendor_id"] for p in x.posts] == ["none", "V9"]


def test_reject_of_a_business_profile_still_needs_no_page(monkeypatch):
    live(monkeypatch)
    x = FakeXano(BIZ)
    assert core.decide(55, "reject", "a", "Needs a real website", get=x.get, post=x.post)["changed"]
    assert "link_vendor_id" not in x.posts[0][1]


def test_link_shape_must_match_the_whole_string():
    assert core.check_link("V12") == "" and core.check_link("none") == ""
    for bad in ("V12\n", "V12 ", "xV12", "V12x", "V"):
        assert core.check_link(bad) != ""
