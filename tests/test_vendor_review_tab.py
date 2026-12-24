"""Dash tab: the claim picker (Streamlit AppTest; Xano and the page search are faked)."""
import sys
from pathlib import Path

import pytest
from streamlit.testing.v1 import AppTest

sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import vendor_review_core as core  # noqa: E402
import vendor_review_tab as tab  # noqa: E402
from vendor_review_fixtures import BIZ, SECRET, FakeXano, raw_queue  # noqa: E402


def app():
    import streamlit as st
    import vendor_review_tab as t
    st.session_state["vrev_open"] = True
    t.render_vendor_review_tab("des@example.invalid")


@pytest.fixture
def world(monkeypatch, tmp_path):
    monkeypatch.setenv("ANALYTICS_EXPORT_SECRET", SECRET)
    monkeypatch.setenv("STATE_DIR", str(tmp_path))
    monkeypatch.setenv("VENDOR_REVIEW_DRY_RUN", "0")
    monkeypatch.delenv("VENDOR_REVIEW_CLAIM_PICKER", raising=False)
    x = FakeXano(BIZ, dict(BIZ, id=70, status="approved", vendor_id="V12", reviewed_by="dash:des",
                            payload=dict(BIZ["payload"], name="Done Florals")))
    searches = []
    monkeypatch.setattr(core, "fetch_queue", lambda *a, **k: core.parse_queue(raw_queue(*sorted(x.rows.values(), key=lambda r: r["id"]))))
    monkeypatch.setattr(core, "search_pages", lambda q, kind, **k: searches.append((q, kind)) or [
        {"vendor_id": "V77", "name": "ZZ *Bold* Florals", "state": "NY", "category": "Florist"}])
    real_decide = core.decide
    monkeypatch.setattr(core, "decide", lambda *a, **k: real_decide(*a, get=x.get, post=x.post, **k))
    tab._load.clear()
    return x, searches


def run():
    at = AppTest.from_function(app, default_timeout=20)
    at.run()
    return at


def test_search_runs_only_when_the_reviewer_presses_the_button(world):
    x, searches = world
    at = run()
    assert not at.exception and searches == []                     # opening the tab and every rerun: no search
    box = next(t for t in at.text_input if t.key == "vrev_q_p55")
    assert box.value == "ZZ QA Test Florals"                       # pre-filled with the business name
    at.button(key="vrev_search_p55").click().run()
    assert searches == [("ZZ QA Test Florals", "business_profile")]
    at.radio(key="vrev_pick_p55").run()                           # a plain rerun does not search again
    assert len(searches) == 1


def test_results_are_plain_text_and_approve_sends_the_chosen_link(world):
    x, searches = world
    at = run()
    at.button(key="vrev_search_p55").click().run()
    r = at.radio(key="vrev_pick_p55")
    assert r.value is None and "No Tulle page yet" in r.options
    label = next(o for o in r.options if "V77" in o)
    assert r"\*Bold\*" in label and label.startswith("ZZ ") and "V77" in label     # markdown control chars are escaped
    r.set_value("ZZ *Bold* Florals - V77 - NY - Florist").run()      # AppTest takes the raw value, shows the escaped one
    at.button(key="vrev_ok_55").click().run()
    body = x.posts[0][1]
    assert body["status"] == "approved" and body["link_vendor_id"] == "V77" and body["actor"] == "dash:des@example.invalid"


def test_approve_without_a_choice_sends_nothing_and_none_sends_none(world):
    x, _ = world
    at = run()
    at.button(key="vrev_ok_55").click().run()
    assert x.posts == [] and x.rows[55]["status"] == "pending"        # plain message, no request
    assert any(core.NEEDS_PAGE in w.value for w in at.warning)
    at.radio(key="vrev_pick_p55").set_value("No Tulle page yet").run()
    at.button(key="vrev_ok_55").click().run()
    assert x.posts[0][1]["link_vendor_id"] == "none" and x.rows[55]["status"] == "approved"


def test_keep_option_sends_the_existing_vendor_id(world):
    x, _ = world
    x.rows[55]["vendor_id"] = "V1593"
    at = run()
    opts = at.radio(key="vrev_pick_p55").options
    assert "Keep V1593" in opts[0] and "not verified" in opts[0]
    assert at.radio(key="vrev_pick_p55").value is None               # nothing pre-selected
    at.radio(key="vrev_pick_p55").set_value("Keep V1593 (picked by the vendor at sign-up, not verified)").run()
    at.button(key="vrev_ok_55").click().run()
    assert x.posts[0][1]["link_vendor_id"] == "V1593" and x.rows[55]["vendor_id"] == "V1593"


def test_vendors_own_pick_is_shown_as_an_unverified_suggestion(world):
    x, _ = world
    x.rows[55]["payload"]["matched"] = {"key": "V1593", "source": "tulle", "vendor_idx": 1593}
    at = run()
    opts = at.radio(key="vrev_pick_p55").options
    assert "UNVERIFIED" in opts[0] and "V1593" in opts[0]


def test_picker_is_off_with_the_flag_set_to_0(world, monkeypatch):
    monkeypatch.setenv("VENDOR_REVIEW_CLAIM_PICKER", "0")
    at = run()
    assert not at.exception and not [r for r in at.radio if r.key == "vrev_pick_p55"]


def test_history_shows_the_link_with_change_and_remove(world):
    x, _ = world
    at = run()
    assert any("Linked Tulle page: V12" in t.value for t in at.text)
    at.button(key="vrev_unlink_70").click().run()
    body = x.posts[0][1]
    assert body["link_vendor_id"] == "none" and body["status"] == "approved" and x.rows[70]["vendor_id"] == ""
    at = run()
    at.toggle(key="vrev_chg_70").set_value(True).run()
    assert at.button(key="vrev_savelink_70").disabled                # nothing chosen yet
    at.radio(key="vrev_pick_h70").set_value("No Tulle page yet").run()
    assert not at.button(key="vrev_savelink_70").disabled
