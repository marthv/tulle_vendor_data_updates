"""2026-12-29: Xano request history sends created_at as a number; the health job sliced it as text and both the
endpoint report and the Stripe webhook alarm died, without the morning message saying so."""
import datetime as dt
import os
import sys

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import bnpl_watch
import daily_brief
import perf_digest

NOW = dt.datetime.utcnow().replace(microsecond=0)


def ms(t):
    return int((t - dt.datetime(1970, 1, 1)).total_seconds() * 1000)


def text(t):
    return t.strftime("%Y-%m-%d %H:%M:%S+0000")


class Reply:
    status_code = 200

    def __init__(self, items):
        self.items = items

    def raise_for_status(self):
        pass

    def json(self):
        return {"items": self.items, "nextPage": None}


def history(monkeypatch, items):
    monkeypatch.setattr(bnpl_watch.requests, "post", lambda *a, **k: Reply(items))


@pytest.mark.parametrize("form", [ms, lambda t: str(ms(t)), text, lambda t: text(t).replace(" ", "T")])
def test_every_form_reads_the_same_time(form):
    assert bnpl_watch.history_time(form(NOW)) == NOW


@pytest.mark.parametrize("bad", [None, "", "soon", [], 10 ** 30])
def test_unreadable_is_none_not_a_crash(bad):
    assert bnpl_watch.history_time(bad) is None


@pytest.mark.parametrize("form", [ms, text])
def test_webhook_check_counts_only_the_window(monkeypatch, form):
    history(monkeypatch, [{"created_at": form(NOW), "status": 500},
                          {"created_at": form(NOW), "status": 200},
                          {"created_at": form(NOW - dt.timedelta(hours=30)), "status": 500}])
    n, bad = bnpl_watch.fetch_ep30_failures("t")
    assert (n, len(bad)) == (2, 1)


def test_webhook_failure_with_no_time_is_not_hidden(monkeypatch):
    history(monkeypatch, [{"status": 500}, {"created_at": ms(NOW), "status": 200}])
    n, bad = bnpl_watch.fetch_ep30_failures("t")
    assert (n, len(bad)) == (2, 1)


def test_webhook_check_fails_loudly_when_no_time_is_readable(monkeypatch):
    history(monkeypatch, [{"created_at": {"at": 1}, "status": 200}])
    with pytest.raises(ValueError):
        bnpl_watch.fetch_ep30_failures("t")


def row(created_at, i=1):
    return {"id": i, "created_at": created_at, "query_id": 119, "status": 200, "duration": 4.0, "verb": "GET",
            "input": {}, "request_headers": ["Referer: https://tulletogether.app/"], "uri": "x"}


@pytest.mark.parametrize("form", [ms, text])
def test_health_report_builds_from_both_forms(form):
    health, warm, full, short = perf_digest.build_health([row(form(NOW))], {"health_watch": ["119"]})
    assert health[0]["n"] == 1
    assert health[0]["slowest"]["at"] == NOW.strftime("%Y-%m-%d %H:%M")
    warm_row = dict(row(form(NOW), 2), request_headers=[])
    assert perf_digest.warmer_audit([warm_row])["runs"] == 1


def test_health_report_skips_a_row_with_no_time(monkeypatch):
    health = perf_digest.build_health([row(ms(NOW)), row(None, 2)], {"health_watch": ["119"]})[0]
    assert health[0]["n"] == 1
    monkeypatch.setattr(perf_digest.requests, "post", lambda *a, **k: Reply([row(ms(NOW)), row(None, 2)]))
    assert [r["id"] for r in perf_digest.fetch_endpoint_history("t", 24, 119)] == [1]
    assert [r["id"] for r in perf_digest.fetch_history("t", 24)] == [1]


def test_health_report_fails_when_no_time_is_readable():
    with pytest.raises(ValueError):
        perf_digest.build_health([row(None)], {"health_watch": ["119"]})


FAILED = ":warning: *Endpoint health report could not run*: boom"


def brief(monkeypatch, health="", ep30=lambda t: (5, []), payments=None, action="0"):
    """compose() with every outside read stubbed."""
    import ab_report
    import experiments_brief
    import rec_watch
    monkeypatch.setenv("DIGEST_ACTION", action)
    monkeypatch.delenv("BRIEF_MODE", raising=False)
    monkeypatch.delenv("DAILY_EXPERIMENTS_SHORT", raising=False)
    monkeypatch.setattr(daily_brief, "payments", payments or (lambda t, n: {"rev24": 100, "n24": 2, "rev7": 90, "n7": 2}))
    monkeypatch.setattr(daily_brief, "signups", lambda t, n: (100, 90))
    monkeypatch.setattr(daily_brief, "rec_line", lambda t: ("fine", []))
    monkeypatch.setattr(rec_watch, "railway_section", lambda t: ([], "fine", ":large_green_circle:"))
    monkeypatch.setattr(ab_report, "block", lambda t, n: "AB-SCOREBOARD")
    monkeypatch.setattr(experiments_brief, "block", lambda t, n: "EXPERIMENTS-BLOCK")
    monkeypatch.setattr(experiments_brief, "due_calls", lambda reg, day: [])
    monkeypatch.setattr(experiments_brief, "engine_recorded", lambda ids, reg: set())
    monkeypatch.setattr(bnpl_watch, "fetch_ep30_failures", ep30)
    return daily_brief.compose("t", health, ms(NOW))


def boom(*a, **k):
    raise TypeError("'int' object is not subscriptable")


def test_a_quiet_day_says_nothing_extra(monkeypatch):
    assert "Needs you" not in brief(monkeypatch)


@pytest.mark.parametrize("action", ["0", "1"])
def test_message_names_the_webhook_check_when_it_raises(monkeypatch, action):
    out = brief(monkeypatch, ep30=boom, action=action)
    assert "Stripe payment webhook check" in out
    assert "$100 from 2 purchases" in out and "nothing to do" not in out   # the others still ran
    if action == "0":
        assert "AB-SCOREBOARD" in out and "EXPERIMENTS-BLOCK" in out


@pytest.mark.parametrize("action", ["0", "1"])
def test_message_names_the_health_check_when_it_could_not_run(monkeypatch, action):
    out = brief(monkeypatch, health=FAILED, action=action)
    assert "endpoint health" in out and "nothing to do" not in out


@pytest.mark.parametrize("action", ["0", "1"])
def test_failed_payment_delivery_reaches_the_message(monkeypatch, action):
    out = brief(monkeypatch, ep30=lambda t: (5, [{"status": 500}]), action=action)
    assert "failed 1x" in out and "without getting access" in out


def test_one_check_raising_does_not_stop_the_others(monkeypatch):
    out = brief(monkeypatch, payments=boom, ep30=lambda t: (5, [{"status": 500}]))
    assert "revenue unavailable" in out and "100 sign-ups" in out and "failed 1x" in out


def test_history_write_failure_reaches_the_message(monkeypatch):
    assert "history was not saved" in brief(monkeypatch, health="_History write FAILED (ep119: 500)_")


def test_full_mode_never_reads_a_failed_health_run_as_green(monkeypatch):
    assert "all green" not in daily_brief._trim_health(FAILED)
    short = bnpl_watch._short({"ep30_error": "boom", "rev": {}, "p": {}}, True, 1.0, {}, [])
    assert "webhook check could not run" in short and "OK :white_check_mark:" not in short


def test_the_job_still_sends_when_the_health_report_raises(monkeypatch):
    sent = []
    monkeypatch.setattr(sys, "argv", ["perf_digest.py", "--health"])
    monkeypatch.setattr(perf_digest, "run_health", boom)
    monkeypatch.setattr(bnpl_watch, "build", boom)
    monkeypatch.setattr(daily_brief, "compose", lambda token, health: "BRIEF " + health)
    monkeypatch.setattr(perf_digest, "send_health", sent.append)
    assert perf_digest.main() == 2
    assert "could not run" in sent[0]


class Capped:
    """Xano as seen 2026-12-29: page 1 only is used; a page past row 1000 is a 400; `created_at|<=` narrows."""

    def __init__(self, rows):
        self.rows, self.asks = sorted(rows, key=lambda r: -r["created_at"]), []

    def post(self, url, headers=None, json=None, timeout=None):
        self.asks.append(json)
        assert json["page"] * json["per_page"] <= 1000, "Xano would answer 400 here"
        bound = (json.get("search") or {}).get("created_at|<=")
        hits = [r for r in self.rows if bound is None or r["created_at"] <= bound]
        reply = Reply(hits[:json["per_page"]])
        reply.json = lambda: {"items": reply.items, "nextPage": 2 if len(hits) > json["per_page"] else None}
        return reply


def test_a_busy_endpoint_is_read_past_1000_rows(monkeypatch):
    # 2,500 requests over about 7 hours, several sharing a millisecond at page edges, and 10 older than the window.
    rows = [row(ms(NOW - dt.timedelta(seconds=10 * (i // 2))), i) for i in range(2500)]
    rows += [row(ms(NOW - dt.timedelta(hours=30)), 9000 + i) for i in range(10)]
    xano = Capped(rows)
    monkeypatch.setattr(perf_digest.requests, "post", xano.post)
    got = perf_digest.fetch_endpoint_history("t", 24, 119)
    assert sorted(r["id"] for r in got) == list(range(2500))
    assert all(a["query_id"] == 119 for a in xano.asks)
    assert len(perf_digest.fetch_history("t", 24)) == 2500


def test_a_history_that_stops_moving_is_an_error_not_a_short_count(monkeypatch):
    same = [row(ms(NOW), i) for i in range(500)]
    monkeypatch.setattr(perf_digest.requests, "post", Capped(same).post)
    with pytest.raises(ValueError):
        perf_digest.fetch_endpoint_history("t", 24, 119)
