"""DIGEST_ACTION=1 for the Slack messages Tulle Bot posts itself. All names are made up."""
import time

import pytest

import funnels
import rollup
import trends
from fakes import FakeClaude, FakeSlack
from state import State

NOW = 1798550000.0


@pytest.fixture(autouse=True)
def _on(monkeypatch):
    monkeypatch.setenv("DIGEST_ACTION", "1")
    monkeypatch.setenv("FEEDBACK_CHANNEL", "C_FB")


def _post(days_ago, text):
    return {"ts": str(NOW - days_ago * 86400), "text": text}


def test_trends_is_one_line_when_nothing_needs_doing():
    t = trends.build_digest([], now=NOW)
    assert "\n" not in t and "nothing to act on" in t


def test_trends_leads_with_one_thing_and_three_lines(monkeypatch):
    monkeypatch.setattr(trends, "classify", lambda text: text)
    t = trends.build_digest([_post(1, "nps_detractor"), _post(2, "nps_detractor"), _post(1, "nps_promoter")], now=NOW)
    assert t.split("\n")[0].endswith("read the 2 low ratings*")
    assert len([x for x in t.split("\n") if x.startswith("•")]) == 3 and "C_FB" in t


def test_rollup_leads_with_the_first_fix(monkeypatch):
    class C(FakeClaude):
        def rollup_items(self, posts):
            return {"items": [{"venue": f"Quill Barn {i}", "kind": "wrong_info", "summary": f"thing {i}"}
                              for i in range(6)]}, 0.0
    slack = FakeSlack()
    monkeypatch.setattr(slack, "history", lambda *a, **k: [{"ts": str(time.time() - 60), "text": "x"}])
    monkeypatch.setattr(rollup, "ACTIONABLE", {"wrong_info"})
    text, n = rollup.build(slack, C(), State())
    lines = text.split("\n")
    assert lines[0] == "*Feedback: fix Quill Barn 0 first: thing 0*"
    assert len([x for x in lines if x.startswith("•")]) == 3 and "2 more" in lines[-1]


def test_ads_off_is_one_line():
    meta = ({"spend": 0.0, "link_clicks": 0}, {"spend": 113.0, "link_clicks": 178})
    t = funnels.build_ads([], [], int(NOW * 1000), meta)
    assert "\n" not in t and "$0 spent" in t and "nothing to decide" in t


def test_ads_with_spend_and_no_payers_asks_for_a_decision():
    meta = ({"spend": 113.0, "link_clicks": 178}, {"spend": 100.0, "link_clicks": 90})
    t = funnels.build_ads([], [], int(NOW * 1000), meta)
    assert "decide whether to keep spending" in t.split("\n")[0] and len([x for x in t.split("\n") if x.startswith("•")]) == 3


def test_ads_without_a_spend_figure_says_so():
    t = funnels.build_ads([], [], int(NOW * 1000), funnels.FAILED)
    assert "spend could not be read" in t and "$0" not in t
