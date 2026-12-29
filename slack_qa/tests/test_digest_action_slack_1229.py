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


@pytest.mark.parametrize("cat,word", [("refund_request", "refund"), ("feature_request", "feature request"),
                                      ("planner_thumbs_down", "thumbs down")])
def test_trends_does_not_hide(monkeypatch, cat, word):
    monkeypatch.setattr(trends, "classify", lambda text: text)
    t = trends.build_digest([_post(1, cat)], now=NOW)
    assert "nothing to act on" not in t and word in t.split("\n")[0]


def test_trends_does_not_hide_a_venue_reported_three_times(monkeypatch):
    import re
    monkeypatch.setattr(trends, "classify", lambda text: "issue_other")
    monkeypatch.setattr(trends, "ISSUE", re.compile(r"(?P<vendor>.+) \((?P<vid>V\d+)\)"))
    t = trends.build_digest([_post(d, "Quill Barn (V1)") for d in (1, 2, 3)], now=NOW)
    assert "Quill Barn" in t.split("\n")[0] and "3" in t.split("\n")[0]


def test_trends_says_when_slack_could_not_be_read(monkeypatch):
    class Down(FakeSlack):
        def history_all(self, channel, **k):
            self.history_error = "ratelimited"
            return []
    slack = Down()
    sent = []
    monkeypatch.setattr(slack, "post_message", lambda ch, text, **k: sent.append(text) or {"ok": True})
    monkeypatch.setenv("TREND_DIGEST_CHANNEL", "D_ME")
    monkeypatch.delenv("ASKED_FOR_LIST", raising=False)
    trends.run_digest(type("B", (), {"slack": slack, "xano": None})(), NOW)
    assert "could not read #feedback" in sent[0] and "nothing to act on" not in sent[0] and "Tulle Bot (" not in sent[0]


def test_slack_history_records_a_failed_read(monkeypatch):
    import slack_api
    api = next(v for v in vars(slack_api).values() if isinstance(v, type) and hasattr(v, "history_all"))
    me = api.__new__(api)
    me._call = lambda *a, **k: {"ok": False, "error": "ratelimited"}
    assert me.history_all("C") == [] and me.history_error == "ratelimited"


def test_ads_never_says_keep_running_and_shows_a_missing_week(monkeypatch):
    monkeypatch.setattr(funnels, "ad_numbers", lambda u, p, w: {"signups": (5, 9), "payers": (1, 2), "rev": (0.0, 400.0)})
    t = funnels.build_ads([], [], int(NOW * 1000), ({"spend": 100.0, "link_clicks": 1}, None))
    assert "keep running" not in t and t.split("\n")[0].startswith("*Ads, ") and "decide" in t.split("\n")[0]
    assert "$0.00 to $4.00" in t and "week before could not be read" in t
