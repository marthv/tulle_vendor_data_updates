"""State / Address edits from Slack (2026-12-16). Reports in #feedback are mostly "this vendor is in the wrong place", and the
bot could only offer a GitHub task for them although Xano fn62/ep281 already allow both fields."""
import pytest

import vendor_actions as va
from fakes import mention
from test_vendor_actions import KATE, ROSE, _env, make_bot  # noqa: F401

FARM = {"id": 9, "Vendor_ID": "V9", "Name": "Two Birds Farm", "State": "Vermont", "Address": "1 Hill Rd, Woodstock, VT",
        "Validated_Data": "1"}
NJ = {"id": 8, "Vendor_ID": "V8", "Name": "Shore Hall", "State": "New Jersey", "Validated_Data": "1"}
ROWS = [dict(ROSE), dict(FARM), dict(NJ)]
REPORT = "Kate reported an issue with Two Birds Farm (V9) .\n Details: should be New Jersey, not Vermont"


def ask(b, q, thread=None):
    ev = mention(q, user=KATE)
    if thread:
        (ev.get("event") or ev)["thread_ts"] = thread
    return b.handle(ev)


@pytest.mark.parametrize("typed", ["New Jersey", "new jersey", "NJ", "nj", "N.J."])
def test_state_is_written_in_the_columns_own_spelling(typed):
    assert va.clean_state(typed, ROWS) == "New Jersey"


@pytest.mark.parametrize("typed", ["New Jersy", "Ohio", "", "Vermont, New Jersey", "everywhere"])
def test_a_place_no_listing_uses_is_refused(typed):
    assert va.clean_state(typed, ROWS) is None


def test_state_card_names_old_and_new_and_says_the_pin_stays():
    b, slack, store = make_bot(ROWS)
    ask(b, "change V9 state to NJ")
    (p,) = store.all()
    assert p["payload"]["old_value"] == "Vermont" and p["payload"]["new_value"] == "New Jersey"
    assert "map pin does not move" in p["next_steps"]


def test_reply_under_a_report_takes_the_vendor_from_the_report(monkeypatch):
    b, slack, store = make_bot(ROWS)
    monkeypatch.setattr(slack, "replies", lambda c, ts, limit=50: [{"ts": ts, "text": REPORT}, {"ts": "2", "text": "V5?"}])
    ask(b, "change state to New Jersey", thread="1.0")
    (p,) = store.all()
    assert p["payload"]["vendor_id"] == "V9" and p["payload"]["field"] == "State"


@pytest.mark.parametrize("parent", ["no vendor here", "V5 and V9 look alike"])
def test_reply_never_guesses_which_vendor(parent):
    assert va.parse_in_thread("change state to New Jersey", parent) is None


@pytest.mark.parametrize("q", ["change price to $5", "change the plan to lifetime", "change V5 state to Ohio", "why change it?"])
def test_reply_only_handles_fields_we_edit(q):
    assert va.parse_in_thread(q, REPORT) is None


def watcher_fix(**kw):
    base = {"kind": "vendor_edit", "vendor_id": "V9", "vendor_name": "Two Birds Farm", "vendor_location": "",
            "field": "State", "new_value": "New Jersey", "evidence": "should be New Jersey", "confidence": 0.95}
    return {**base, **kw}


def test_feedback_post_becomes_a_state_card_not_a_task():
    from feedback_watch import FeedbackWatcher
    from test_v2 import FakeDir
    w = FeedbackWatcher(None, None, None, None, None, directory=FakeDir(ROWS))
    pr = w._vendor_edit(watcher_fix(), "should be New Jersey", REPORT, 0.95)
    assert pr["payload"]["new_value"] == "New Jersey" and "map pin does not move" in pr["next_steps"]
    assert w._vendor_edit(watcher_fix(new_value="Vermont"), "x", REPORT, 0.95) == "feedback:vendor_edit:already-correct"
    assert w._vendor_edit(watcher_fix(new_value="Texas"), "x", REPORT, 0.95) == "feedback:vendor_edit:value-not-in-post"


def test_bot_and_xano_agree_on_the_fields():
    """fn62 v2 (read live 2026-12-16). If this fails, the bot offers a field Xano refuses, or hides one it allows."""
    from llm import EDITABLE_FIELDS
    assert sorted(EDITABLE_FIELDS) == sorted([
        "Name", "Website", "Description", "Contact_Information", "Max_Capacity_Seated", "Venue_Type",
        "Type_of_Photography", "Type_of_Entertainment", "Type_of_Beauty", "State", "Address"])
