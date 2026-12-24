"""Independent check of the daily #feedback digest (spec 2026-12-21-tulle-bot-acts, part C). Invented posts only."""
import time

import pytest

import rollup


def item(summary, venue="Rose Hall", kind="wrong_info"):
    return {"venue": venue, "kind": kind, "summary": summary}


class Slack:
    def __init__(self, texts):
        self.m = [{"ts": f"{time.time() - 60 - i:.6f}", "text": t, "user": "UKATE"} for i, t in enumerate(texts)]

    def bot_user_id(self):                                    # a method on the real client
        return "UBOT"

    def history(self, *a, **k):
        return self.m


class Model:
    def __init__(self, items):
        self.items, self.posts = items, None

    def rollup_items(self, posts):
        self.posts = posts
        return {"items": self.items}, 0.0


class State:
    def add_spend(self, usd):
        pass


@pytest.fixture
def digest(monkeypatch):
    monkeypatch.setenv("FEEDBACK_CHANNEL", "CFEED")
    monkeypatch.setenv("SLACK_BOT_USER_ID", "")

    def run(texts, items):
        m = Model(items)
        return rollup.build(Slack(texts), m, State())[0], m
    return run


def lines(text):
    return [x for x in text.splitlines() if x.startswith("• ")]


def test_one_line_per_request_with_how_often_it_came_up(digest):
    t, _ = digest(["a"], [item("Wrong state, should be NJ"), item("wrong state - should be  nj."), item("Wrong state, should be NJ", venue="rose hall")])
    assert lines(t) == ["• Wrong state, should be NJ (×3)"] and "1 to act on" in t


@pytest.mark.parametrize("a,b", [
    (item("Wrong state"), item("Wrong address")), (item("Wrong state"), item("Wrong state", venue="Rose Hall Barn")), (item("Wrong state"), item("Wrong state", kind="bug")),
    (item("Fee is $4,000"), item("Fee is $4,500")), (item("Capacity is 150"), item("Capacity is 15"))])
def test_distinct_requests_all_stay(digest, a, b):
    t, _ = digest(["a"], [a, b])
    assert len(lines(t)) == 2 and "×" not in t


def test_commands_typed_to_the_bot_are_not_feedback_but_a_post_that_mentions_it_is(digest):
    _, m = digest(["<@UBOT> merge V1 and V2", "  <@UBOT|tulle-bot> hide V5", "Rose Hall has the wrong state", "Rose Hall is listed twice, can <@UBOT> look?",
                   "<@UKATE> the price on Oak Barn is off"], [item("x")])
    assert len(m.posts) == 3 and not any(p.startswith("<@UBOT") for p in m.posts) and any("listed twice" in p for p in m.posts)


def test_distinct_requests_in_another_script_all_stay(digest):
    t, _ = digest(["a"], [item("地址错误", venue="玫瑰厅"), item("价格错误", venue="橡树谷仓")])
    assert len(lines(t)) == 2


def test_the_old_code_would_have_failed_this(monkeypatch, digest):
    """the check can fail: without the collapse the same request is listed three times"""
    monkeypatch.setattr(rollup, "once", lambda items: items)
    t, _ = digest(["a"], [item("Wrong state"), item("wrong state."), item("Wrong  state")])
    assert len(lines(t)) == 3
