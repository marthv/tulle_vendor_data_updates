"""Vendor review buttons: the HTTP layers (Slack and Xano) are mocked; everything between them is real."""
import copy
import hashlib
import hmac
import json
import logging
import sys
import time
from pathlib import Path
from urllib.parse import urlencode

import pytest
from fastapi.testclient import TestClient

REPO = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO))
sys.path.insert(0, str(REPO / "tests"))
import app as app_module  # noqa: E402
import interactions  # noqa: E402
import vendor_review as vr  # noqa: E402
import vendor_review_core as core  # noqa: E402
from slack_api import Slack  # noqa: E402
from vendor_review_fixtures import BIZ, INTEL, SECRET, FakeXano  # noqa: E402

REVIEWER, STRANGER, CHAN = "UDES", "UNOBODY", "C0BQF1ALZFH"


class FakeSlackVR(Slack):
    def __init__(self, history=None):
        super().__init__(token="xoxb-test")
        self.calls = []
        self._hist_msgs = history or []

    def _call(self, method, http="GET", **params):
        self.calls.append((method, params))
        if method == "chat.postMessage":
            return {"ok": True, "channel": params["channel"], "ts": f"170.{len([c for c in self.calls if c[0] == 'chat.postMessage'])}"}
        if method == "users.info":
            return {"ok": True, "user": {"profile": {"display_name": "Des"}}}
        if method == "conversations.history":
            return {"ok": True, "messages": list(reversed(self._hist_msgs))}
        return {"ok": True}

    def of(self, method):
        return [p for m, p in self.calls if m == method]


@pytest.fixture(autouse=True)
def env(monkeypatch):
    monkeypatch.setenv("ANALYTICS_EXPORT_SECRET", SECRET)
    monkeypatch.setenv("VENDOR_REVIEW_SLACK", "1")
    monkeypatch.setenv("VENDOR_REVIEWERS", REVIEWER)
    monkeypatch.setenv("QA_TEAM_ID", "T1")
    monkeypatch.delenv("VENDOR_REVIEW_DRY_RUN", raising=False)
    monkeypatch.delenv("VENDOR_REVIEW_MAX_AGE_H", raising=False)


def live(monkeypatch):
    monkeypatch.setenv("VENDOR_REVIEW_DRY_RUN", "0")


def make(*rows, history=None):
    x = FakeXano(*rows)
    slack = FakeSlackVR(history)
    return vr.VendorReview(slack, get=x.get, post=x.post, clock=lambda: 1796133200.0), slack, x


def click(aid, sid, user=REVIEWER, ts="170.1"):
    return {"type": "block_actions", "team": {"id": "T1"}, "user": {"id": user}, "trigger_id": "trig1",
            "channel": {"id": CHAN}, "message": {"ts": ts},
            "actions": [{"action_id": aid, "value": str(sid)}]}


def modal(sid, note, user=REVIEWER):
    return {"type": "view_submission", "team": {"id": "T1"}, "user": {"id": user},
            "view": {"callback_id": vr.MODAL_ID, "private_metadata": json.dumps({"id": sid, "channel": CHAN, "ts": "170.1"}),
                     "state": {"values": {"note": {"v": {"value": note}}}}}}


def everything_visible(slack):
    return json.dumps(slack.calls, default=str)


# --- button payload -> ep252 request -------------------------------------------------------------------------------------
def test_approve_click_sends_one_correct_request_and_updates_the_card(monkeypatch):
    live(monkeypatch)
    h, slack, x = make(BIZ, INTEL)
    assert h.handle(click(vr.ACTION_APPROVE, 56)) == "done:approve"
    assert len(x.posts) == 1
    url, body = x.posts[0]
    assert url.endswith("/vendor_admin/submission_update")
    assert (body["submission_id"], body["status"], body["actor"]) == (56, "approved", "slack:Des (UDES)")
    assert body["review_note"] == ""                       # an approval with no note clears any old reason
    assert x.rows[55]["status"] == "pending"                  # the other row is untouched
    upd = slack.of("chat.update")[0]
    assert upd["ts"] == "170.1" and "Approved" in json.dumps(upd["blocks"]) and "slack:Des (UDES)" in json.dumps(upd["blocks"])
    assert any(b.get("elements") and b["elements"][0].get("action_id") == vr.ACTION_UNDO for b in upd["blocks"])


def test_reject_click_opens_a_form_and_sends_nothing(monkeypatch):
    live(monkeypatch)
    h, slack, x = make(INTEL)
    assert h.handle(click(vr.ACTION_REJECT, 56)) == "modal:opened"
    assert not x.posts
    view = slack.of("views.open")[0]
    assert view["trigger_id"] == "trig1" and view["view"]["callback_id"] == vr.MODAL_ID
    assert json.loads(view["view"]["private_metadata"])["id"] == 56


def test_reject_submit_maps_to_rejected_with_the_note(monkeypatch):
    live(monkeypatch)
    h, slack, x = make(INTEL)
    assert h.handle(modal(56, "  Proof photo is unreadable  ")) == "done:reject"
    body = x.posts[0][1]
    assert (body["submission_id"], body["status"], body["review_note"], body["actor"]) == (56, "rejected", "Proof photo is unreadable", "slack:Des (UDES)")
    assert "Rejected" in json.dumps(slack.of("chat.update")[0]["blocks"])


def test_reject_without_a_note_is_stopped_synchronously_and_never_written(monkeypatch):
    live(monkeypatch)
    assert vr.modal_errors(modal(56, "   ")) == {"note": "Add a short reason. The vendor sees it."}
    assert vr.modal_errors(modal(56, "ok")) is None
    assert vr.modal_errors(click(vr.ACTION_APPROVE, 56)) is None
    h, slack, x = make(INTEL)          # even if a blank submit slipped past Slack, core refuses it
    assert h.handle(modal(56, "")) == "noop:already"
    assert not x.posts


def test_undo_sends_pending(monkeypatch):
    live(monkeypatch)
    h, slack, x = make(dict(INTEL, status="approved", reviewed_by="slack:Des (UDES)"))
    assert h.handle(click(vr.ACTION_UNDO, 56)) == "done:undo"
    assert x.posts[0][1]["status"] == "pending" and x.rows[56]["status"] == "pending"
    assert any(b.get("elements") and b["elements"][0].get("action_id") == vr.ACTION_APPROVE for b in slack.of("chat.update")[0]["blocks"])


# --- guards -------------------------------------------------------------------------------------------------------------------------
def test_non_reviewer_is_refused_and_nothing_is_sent(monkeypatch):
    live(monkeypatch)
    h, slack, x = make(INTEL)
    assert h.handle(click(vr.ACTION_APPROVE, 56, user=STRANGER)) == "denied:not-reviewer"
    assert h.handle(modal(56, "x", user=STRANGER)) == "denied:not-reviewer"
    assert not x.posts and not x.gets
    assert "Only vendor reviewers" in slack.of("chat.postEphemeral")[0]["text"]


def test_already_decided_row_is_not_overwritten_and_the_card_shows_the_truth(monkeypatch):
    live(monkeypatch)
    h, slack, x = make(dict(INTEL, status="rejected", reviewed_by="dash:kate", review_note="dup"))
    assert h.handle(click(vr.ACTION_APPROVE, 56)) == "noop:already"
    assert not x.posts
    assert "already rejected by dash:kate" in slack.of("chat.postEphemeral")[0]["text"]
    assert "Rejected" in json.dumps(slack.of("chat.update")[0]["blocks"])


def test_double_click_second_one_is_a_noop(monkeypatch):
    live(monkeypatch)
    h, slack, x = make(INTEL)
    assert h.handle(click(vr.ACTION_APPROVE, 56)) == "done:approve"
    assert h.handle(click(vr.ACTION_APPROVE, 56)) == "noop:already"
    assert len(x.posts) == 1


def test_applied_is_never_offered_or_sent(monkeypatch):
    live(monkeypatch)
    h, slack, x = make(dict(INTEL, status="applied"))
    assert h.handle(click(vr.ACTION_UNDO, 56)) == "noop:already"
    assert not x.posts
    _, blocks = vr.render(dict(INTEL, status="applied"))
    assert not any(b["type"] == "actions" for b in blocks)


def test_wrong_message_ts_cannot_replay_a_button(monkeypatch):
    live(monkeypatch)
    h, slack, x = make(INTEL)
    h.cards.put(56, CHAN, "170.1")
    assert h.handle(click(vr.ACTION_APPROVE, 56, ts="999.9")) == "ignored:message-mismatch"
    assert not x.posts


def test_external_workspace_ignored(monkeypatch):
    live(monkeypatch)
    h, slack, x = make(INTEL)
    p = click(vr.ACTION_APPROVE, 56)
    p["team"] = {"id": "TOTHER"}
    assert h.handle(p) == "ignored:external-team" and not x.posts


def test_feature_flag_off_ignores_everything(monkeypatch):
    live(monkeypatch)
    monkeypatch.setenv("VENDOR_REVIEW_SLACK", "0")
    h, slack, x = make(INTEL)
    assert h.handle(click(vr.ACTION_APPROVE, 56)) == "ignored:vendor-review-off"
    assert h.poll() == [] and not x.posts and not slack.calls


# --- dry run ----------------------------------------------------------------------------------------------------------------------
def test_dry_run_sends_nothing_and_tells_the_reviewer(monkeypatch):
    h, slack, x = make(INTEL)               # VENDOR_REVIEW_DRY_RUN unset = ON
    assert h.handle(click(vr.ACTION_APPROVE, 56)) == "dry-run:approve"
    assert not x.posts and x.rows[56]["status"] == "pending"
    assert not slack.of("chat.update")                      # the card stays actionable
    assert "DRY RUN" in slack.of("chat.postEphemeral")[0]["text"]
    assert h.handle(modal(56, "no")) == "dry-run:reject"
    assert not x.posts


# --- secrets -------------------------------------------------------------------------------------------------------------------------
def test_secret_never_appears_in_slack_text_blocks_or_logs(monkeypatch, caplog):
    live(monkeypatch)
    h, slack, x = make(BIZ, INTEL)
    with caplog.at_level(logging.DEBUG):
        h.poll()
        h.handle(click(vr.ACTION_APPROVE, 56))
        h.handle(modal(55, "nope"))
        monkeypatch.setenv("VENDOR_REVIEW_DRY_RUN", "1")
        h.handle(click(vr.ACTION_UNDO, 56))
    assert SECRET not in everything_visible(slack) and SECRET not in caplog.text


def test_card_has_no_account_email_and_escapes_vendor_text():
    sub = copy.deepcopy(BIZ)
    sub["payload"]["name"] = "<!channel> Evil <@U1>"
    text, blocks = vr.render(sub, {"email": "qa@example.invalid", "contact_name": "QA"})
    s = json.dumps(blocks) + text
    assert "<!channel>" not in s and "<@U1>" not in s and "example.invalid" not in s


def test_link_with_slack_control_characters_is_not_made_clickable():
    assert vr._safe_link("https://x.com/a|b>", "L").startswith("L:")
    assert vr._safe_link("javascript:alert(1)", "L").startswith("L:")
    assert vr._safe_link("https://x.com/ok", "L") == "<https://x.com/ok|L>"


# --- polling ------------------------------------------------------------------------------------------------------------------------
def test_poll_posts_one_card_per_new_pending_submission_once(monkeypatch):
    h, slack, x = make(BIZ, INTEL, dict(INTEL, id=57, status="approved"))
    assert sorted(h.poll()) == ["55", "56"]
    assert h.poll() == []
    posts = slack.of("chat.postMessage")
    assert len(posts) == 2 and all(p["channel"] == CHAN for p in posts)
    assert any(b["type"] == "actions" for b in posts[0]["blocks"])
    assert h.cards.get(56)["channel"] == CHAN


def test_poll_skips_old_rows_and_other_kinds_and_respects_the_cap(monkeypatch):
    monkeypatch.setenv("VENDOR_REVIEW_MAX_CARDS", "1")
    other = dict(INTEL, id=70, kind="sign_up")
    old = dict(INTEL, id=71, created_at=1_000_000_000_000)
    h, slack, x = make(other, old, BIZ, INTEL)
    assert h.poll() == ["55"]                              # oldest first, capped at 1
    assert h.poll() == ["56"]
    assert h.poll() == []


def test_poll_threads_the_card_under_the_xano_notice_when_it_can_find_it():
    notice = {"ts": "160.5", "text": "New Tulle for Vendors submission #56 ... _Stored in Xano vendor_submission #56._"}
    reply = {"ts": "160.9", "thread_ts": "160.5", "text": "mentions vendor_submission #56"}
    h, slack, x = make(INTEL, history=[notice, reply])
    h.poll()
    assert slack.of("chat.postMessage")[0]["thread_ts"] == "160.5"


def test_poll_without_history_access_still_posts_top_level():
    h, slack, x = make(INTEL)
    h.poll()
    assert "thread_ts" not in slack.of("chat.postMessage")[0]


def test_poll_when_xano_unreachable_posts_nothing():
    x = FakeXano(INTEL)
    h = vr.VendorReview(FakeSlackVR(), get=lambda *a, **k: FakeXano._R({}, 500), post=x.post)
    assert h.poll() == []


def test_a_failed_post_is_retried_next_poll():
    h, slack, x = make(INTEL)
    orig = slack._call
    slack._call = lambda m, http="GET", **p: {"ok": False, "error": "channel_not_found"} if m == "chat.postMessage" else orig(m, http, **p)
    assert h.poll() == [] and h.cards.get(56) is None
    slack._call = orig
    assert h.poll() == ["56"]


# --- wiring through the real routes ------------------------------------------------------------------------------------------------
def signed(body: bytes):
    ts = int(time.time())
    sig = "v0=" + hmac.new(b"test-signing-secret", f"v0:{ts}:".encode() + body, hashlib.sha256).hexdigest()
    return {"X-Slack-Request-Timestamp": str(ts), "X-Slack-Signature": sig, "Content-Type": "application/x-www-form-urlencoded"}


class RecordingInteractions:
    def __init__(self):
        self.payloads = []

    def handle_safe(self, payload):
        self.payloads.append(payload)


def test_route_blank_reject_note_gets_a_synchronous_slack_error(monkeypatch):
    rec = RecordingInteractions()
    monkeypatch.setattr(app_module, "get_interactions", lambda: rec)
    body = urlencode({"payload": json.dumps(modal(56, "  "))}).encode()
    r = TestClient(app_module.app).post("/slack/interactions", content=body, headers=signed(body))
    assert r.status_code == 200 and r.json() == {"response_action": "errors", "errors": {"note": "Add a short reason. The vendor sees it."}}
    assert rec.payloads == []                                # the blank form never reaches the handler


def test_route_unsigned_request_is_rejected(monkeypatch):
    body = urlencode({"payload": json.dumps(click(vr.ACTION_APPROVE, 56))}).encode()
    r = TestClient(app_module.app).post("/slack/interactions", content=body, headers={"Content-Type": "application/x-www-form-urlencoded"})
    assert r.status_code == 401


def test_interactions_hands_vendor_review_clicks_to_the_new_handler(monkeypatch):
    live(monkeypatch)
    x = FakeXano(INTEL)
    slack = FakeSlackVR()
    monkeypatch.setattr(vr.core, "fetch_queue", lambda status=None, get=None, timeout=30: core.parse_queue(x.get("u").json()))
    monkeypatch.setattr(vr.core.requests, "post", x.post)
    i = interactions.Interactions(slack=slack, sweep=False)
    assert i.handle(click(vr.ACTION_APPROVE, 56)) == "done:approve"
    assert x.posts[0][1]["status"] == "approved"
    # and the old approver-only path is untouched: a merge card button from a non-approver is still refused
    assert i.handle(click("tb_approve", "p1", user=STRANGER)).startswith(("denied", "ignored", "missing"))


def _buttons(blocks):
    return [e["action_id"] for b in blocks if b.get("type") == "actions" for e in b["elements"]]


def test_business_profile_card_has_reject_only_and_points_to_the_dash():
    _, blocks = vr.render(BIZ)
    assert _buttons(blocks) == [vr.ACTION_REJECT]
    assert "Approve this one from the admin dash, where you choose its Tulle page." in json.dumps(blocks)
    _, intel = vr.render(INTEL)
    assert _buttons(intel) == [vr.ACTION_APPROVE, vr.ACTION_REJECT]                # venue_intel unchanged
    assert "admin dash, where you choose" not in json.dumps(intel)
    _, done = vr.render(dict(BIZ, status="approved", reviewed_by="x"))
    assert "admin dash, where you choose" not in json.dumps(done) and _buttons(done) == [vr.ACTION_UNDO]


def test_old_approve_button_on_a_business_profile_is_refused_and_sends_nothing(monkeypatch):
    live(monkeypatch)
    h, slack, x = make(BIZ)
    assert h.handle(click(vr.ACTION_APPROVE, 55)) == "noop:already"
    assert x.posts == [] and x.rows[55]["status"] == "pending"
    sent = json.dumps(slack.of("chat.postEphemeral"))
    assert "Approve this one from the admin dash, where you choose its Tulle page." in sent
    assert _buttons(slack.of("chat.update")[0]["blocks"]) == [vr.ACTION_REJECT]    # the old card is redrawn without Approve


def test_business_profile_can_still_be_rejected_from_slack(monkeypatch):
    live(monkeypatch)
    h, slack, x = make(BIZ)
    assert h.handle(modal(55, "Site is down")) == "done:reject"
    assert x.posts[0][1]["status"] == "rejected" and "link_vendor_id" not in x.posts[0][1]
