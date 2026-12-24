"""Daily brief short experiments section and the Experiments tab "Calls due" helpers (owner 2026-12-13).
Fakes only: nothing here proves how Slack or Streamlit draws them."""
import datetime as dt

import pytest

import daily_brief
import experiments_brief as eb
import experiments_tab as et

TODAY = dt.date(2026, 12, 13)
NOW_MS = int(dt.datetime(2026, 12, 13, 13, 32, tzinfo=dt.timezone.utc).timestamp() * 1000)


def exp(i, name, status="running", review="2026-12-01", goal="Bar: 10% more", results=None):
    return {"id": f"EXP-{i}", "name": name, "status": status, "review_date": review, "goal": goal, "results": results or []}


REG = {"experiments": [
    exp(1, "Landing page: light page instead of the page inside the app, with a very long tail that goes on", review="2026-12-06"),
    exp(2, "Save offer: 60% off Forever", review="2026-11-20", results=[{"date": "2026-12-01", "note": "12 offers, 3 bought"}]),
    exp(3, "Planner order", review="2026-12-10"),
    exp(4, "Free daily question", review="2026-12-20"),                      # not due yet
    exp(5, "Old thing", status="concluded", review="2026-10-01"),             # not running
    exp(6, "Short one", review="2026-12-13"),                                  # due today
]}


def test_short_block_is_at_most_six_lines_names_the_top_three_and_links_the_tab():
    t = eb.short_block(NOW_MS, registry=REG, dash_url="https://admin.example.test/")
    lines = t.split("\n")
    assert len(lines) <= 6
    assert "5 tests running. 4 calls due." in t
    assert [l for l in lines if "overdue" in l][0].startswith("• Save offer: 60% off Forever (23 days overdue)")   # most overdue first
    assert len([l for l in lines if "overdue" in l or "due today" in l]) == 3
    assert lines[-1] == "<https://admin.example.test|Make the calls in the Experiments tab>"
    assert "..." not in t and "Bar" not in t                                       # no truncated bar text


def test_short_name_cuts_at_a_word_and_never_adds_dots():
    n = eb.short_name(REG["experiments"][0]["name"])
    assert n == "Landing page" or (len(n) <= 48 and not n.endswith(" "))
    long = "word " * 30
    assert len(eb.short_name(long)) <= 48 and not eb.short_name(long).endswith("...")


def test_short_block_with_nothing_due():
    t = eb.short_block(NOW_MS, registry={"experiments": [exp(4, "Free daily question", review="2026-12-20")]})
    assert "1 test running. No calls due." in t and len(t.split("\n")) == 3


def test_daily_brief_uses_the_short_block_only_when_the_setting_is_on(monkeypatch):
    monkeypatch.setattr(daily_brief, "_get", lambda *a, **k: (_ for _ in ()).throw(RuntimeError("no network")))
    monkeypatch.setattr(eb, "block", lambda token, now_ms=None: "*Experiments*\nLONG BLOCK")
    monkeypatch.setattr(eb, "short_block", lambda now_ms, **k: "*Experiments*\nSHORT BLOCK")
    monkeypatch.delenv("DAILY_EXPERIMENTS_SHORT", raising=False)
    off = daily_brief.compose_compact("tok", "", NOW_MS)
    assert "LONG BLOCK" in off and "SHORT BLOCK" not in off
    monkeypatch.setenv("DAILY_EXPERIMENTS_SHORT", "1")
    on = daily_brief.compose_compact("tok", "", NOW_MS)
    assert "SHORT BLOCK" in on and "LONG BLOCK" not in on and on.startswith("*Tulle daily")


# ---- the tab ----
def test_calls_due_lists_only_running_tests_past_review_most_overdue_first_with_bar_and_latest():
    items = et.calls_due(REG, None, today=TODAY)
    assert [i["id"] for i in items] == ["EXP-2", "EXP-1", "EXP-3", "EXP-6"]
    assert items[0]["latest"] == "2026-12-01: 12 offers, 3 bought" and items[0]["bar"] == "Bar: 10% more"
    assert items[2]["latest"] == "No reading recorded yet."


def test_a_recorded_decision_shows_as_pending_not_as_a_form():
    snap = {"notes_by_id": {"EXP-3": [{"kind": "decision", "call": "ship", "author": "Vivek", "ts": "2026-12-13T10:00:00Z"}]}}
    items = {i["id"]: i for i in et.calls_due(REG, snap, today=TODAY)}
    assert items["EXP-3"]["pending"]["call"] == "ship" and items["EXP-1"]["pending"] is None


@pytest.mark.parametrize("choice,call", [("ship", "ship"), ("stop", "shelve"), ("revert", "revert")])
def test_call_note_maps_the_choice_to_an_engine_call(choice, call):
    body, err = et.call_note(choice, "  because it won ", None, "Vivek", "cid1", today=TODAY)
    assert err is None and body == {"author": "Vivek", "kind": "decision", "call": call, "text": "because it won", "client_id": "cid1"}


def test_extend_needs_a_future_date_within_sixty_days_and_puts_it_in_the_note():
    body, err = et.call_note("extend", "need more data", dt.date(2026, 12, 20), "V", "c", today=TODAY)
    assert err is None and body["call"] == "keep_running" and body["text"] == "New review date 2026-12-20. need more data"
    assert et.call_note("extend", "x", dt.date(2026, 12, 13), "V", "c", today=TODAY)[1]
    assert et.call_note("extend", "x", dt.date(2026, 12, 12), "V", "c", today=TODAY)[1]
    assert et.call_note("extend", "x", dt.date(2027, 3, 1), "V", "c", today=TODAY)[1]
    assert et.call_note("extend", "x", None, "V", "c", today=TODAY)[1]


def test_call_note_refuses_no_choice_or_no_reason():
    assert et.call_note(None, "why", None, "V", "c")[1] == "Pick a call first."
    assert et.call_note("ship", "   ", None, "V", "c")[1] == "Write one line on why."


def test_the_body_passes_the_engines_own_validation():
    from experiments_engine import notes
    for choice in ("ship", "stop", "revert", "extend"):
        body, err = et.call_note(choice, "why", dt.date.today() + dt.timedelta(days=5), "Vivek", "call-EXP-1-x-2026-12-13")
        assert err is None
        assert notes.validate(body)["call"] == body["call"]


def test_a_recorded_call_counts_for_a_running_status_test_and_a_synced_one_does_not():
    n = [{"kind": "note", "ts": "2026-12-12T00:00:00Z"}, {"kind": "decision", "call": "shelve", "author": "V", "ts": "2026-12-13T10:00:00Z"}]
    assert eb.recorded_call(n, None)["call"] == "shelve"
    assert eb.recorded_call(n, "2026-12-13") is None            # the registry was updated on/after that day
    assert eb.recorded_call(n, "2026-12-01")["call"] == "shelve"
    assert eb.recorded_call([{"kind": "note"}], None) is None


def test_short_block_does_not_count_a_test_with_a_recorded_call():
    t = eb.short_block(NOW_MS, registry=REG, recorded={"EXP-2"})
    assert "3 calls due" in t and "Save offer" not in t


def test_engine_recorded_is_best_effort(monkeypatch):
    monkeypatch.delenv("EXP_ENGINE_URL", raising=False)
    assert eb.engine_recorded(["EXP-1"], REG) is None
    monkeypatch.setenv("EXP_ENGINE_URL", "http://eng")
    monkeypatch.setenv("EXP_API_KEY", "k")
    import types

    class H:
        def get(self, url, **k):
            notes = [{"kind": "decision", "call": "ship", "ts": "2026-12-13T1:00:00Z"}] if url.endswith("EXP-2/notes") else []
            return types.SimpleNamespace(status_code=200, json=lambda: {"notes": notes})
    assert eb.engine_recorded(["EXP-1", "EXP-2"], REG, http=H()) == {"EXP-2"}

    class Bad:
        def get(self, *a, **k):
            raise RuntimeError("down")
    assert eb.engine_recorded(["EXP-1"], REG, http=Bad()) is None
