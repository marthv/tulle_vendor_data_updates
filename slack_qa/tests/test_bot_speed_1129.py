"""Tulle Bot merge speed (2026-11-29): MERGE_CHECK_FAST and MERGE_PRICE_RETRY. Both default OFF = as before; with them on, a check can
only cost a re-look, never turn a FAIL into a PASS. Virtual time only: no real waiting, no network."""
import os
import sys
import threading
import time
import types

import pytest
import requests

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import batch_checker  # noqa: E402
import config  # noqa: E402
import merge_checker as mc  # noqa: E402
import merge_checks  # noqa: E402
import price_impact as pi  # noqa: E402


# ---------------------------------------------------------------------------------------------------- flags
def test_flags_default_off_and_switch_on(monkeypatch):
    for k in ("MERGE_CHECK_FAST", "MERGE_PRICE_RETRY", "MERGE_CHECK_QUIET"):
        monkeypatch.delenv(k, raising=False)
    assert not config.merge_check_fast() and not config.merge_price_retry() and config.merge_check_quiet() == 20
    monkeypatch.setenv("MERGE_CHECK_FAST", "1")
    monkeypatch.setenv("MERGE_PRICE_RETRY", "1")
    monkeypatch.setenv("MERGE_CHECK_QUIET", "3")           # never below 10 s
    assert config.merge_check_fast() and config.merge_price_retry() and config.merge_check_quiet() == 10


# ---------------------------------------------------------------------------------------------------- drain
class Clock:
    def __init__(self):
        self.now = 1000.0
        self.lock = threading.Lock()

    def time(self):
        return self.now

    def sleep(self, s):
        with self.lock:
            self.now += s


def _drain_world(monkeypatch, rewrites=()):
    """A pair whose derived rows are rewritten at the given virtual seconds after the start."""
    clk = Clock()
    t0 = clk.now
    calls = []
    monkeypatch.setattr(mc, "time", types.SimpleNamespace(time=clk.time, sleep=clk.sleep))

    def search(t, q, per=250):
        calls.append(t)
        n = sum(1 for r in rewrites if clk.now - t0 >= r)
        return [{"id": 1, "flt_synced_at": n, "mk_keys_at": n, "computed_at": n}]
    monkeypatch.setattr(mc, "search", search)
    return clk, t0, calls


B = {"S": "V1", "L": ["V2"]}


def test_default_drain_waits_the_full_sixty_seconds_polling_every_five(monkeypatch):
    clk, t0, calls = _drain_world(monkeypatch)
    tr = {}
    assert mc.drain(B, maxs=300, trace=tr) == 0
    assert 60 <= clk.now - t0 <= 66 and tr["quiet"] == 60 and tr["poll"] == 5 and tr["drained"]
    assert len(calls) == 3 * tr["looks"]


def test_fast_drain_waits_twenty_and_polls_every_two(monkeypatch):
    clk, t0, calls = _drain_world(monkeypatch)
    tr = {}
    assert mc.drain(B, quiet=20, maxs=300, poll=2, par=True, trace=tr) == 0
    assert 20 <= clk.now - t0 <= 23 and tr["drained"] and tr["rewrites_seen"] == 0


def test_a_rewrite_restarts_the_quiet_window_in_both_modes(monkeypatch):
    clk, t0, _ = _drain_world(monkeypatch, rewrites=(10,))
    tr = {}
    assert mc.drain(B, quiet=20, maxs=300, poll=2, par=True, trace=tr) == 0
    assert clk.now - t0 >= 10 + 20 and tr["rewrites_seen"] == 1 and tr["last_rewrite_after"] >= 10
    clk, t0, _ = _drain_world(monkeypatch, rewrites=(10,))
    assert mc.drain(B, maxs=300) == 0 and clk.now - t0 >= 10 + 60


def test_the_known_weakness_a_rewrite_after_a_long_quiet_is_missed_by_the_fast_look_but_not_the_full_one(monkeypatch):
    """Why a FAIL on the fast look is always looked at again: a rebuild write 30 s in is after the 20 s quiet window."""
    clk, t0, _ = _drain_world(monkeypatch, rewrites=(30,))
    assert mc.drain(B, quiet=20, maxs=300, poll=2, par=True) == 0 and clk.now - t0 < 30
    clk, t0, _ = _drain_world(monkeypatch, rewrites=(30,))
    assert mc.drain(B, maxs=300) == 0 and clk.now - t0 >= 30 + 60


def test_drain_that_never_settles_gives_up_at_the_cap(monkeypatch):
    clk, t0, _ = _drain_world(monkeypatch, rewrites=tuple(range(1, 400)))
    tr = {}
    assert mc.drain(B, quiet=20, maxs=100, poll=2, par=True, trace=tr) == 1
    assert tr["drained"] is False and clk.now - t0 >= 100


def test_parallel_look_reads_the_same_three_tables(monkeypatch):
    seen = []
    monkeypatch.setattr(mc, "search", lambda t, q, per=250: seen.append((t, tuple(q))) or [{"id": 1, "flt_synced_at": 1, "mk_keys_at": 1, "computed_at": 1}])
    a = mc._drain_sig(["V1", "V2"], False)
    first = sorted(seen)
    seen.clear()
    b = mc._drain_sig(["V1", "V2"], True)
    assert a == b and sorted(seen) == first and {t for t, _ in seen} == {11, 62, 71}


# ---------------------------------------------------------------------------------------------------- counts
def test_parallel_counts_are_the_same_numbers_and_really_overlap(monkeypatch):
    live, peak, lock = [0], [0], threading.Lock()

    def count(t):
        with lock:
            live[0] += 1
            peak[0] = max(peak[0], live[0])
        time.sleep(0.02)
        with lock:
            live[0] -= 1
        return t * 10
    monkeypatch.setattr(mc, "count", count)
    tabs = mc.ALL_T + [11]
    assert mc._counts(tabs, False) == mc._counts(tabs, True) == {str(t): t * 10 for t in tabs}
    assert 1 < peak[0] <= 4                                # four at a time, never more


# ---------------------------------------------------------------------------------------------------- after_check
def _after_world(monkeypatch, answers):
    """answers: the verify result of each look, in order."""
    log = []
    monkeypatch.setattr(mc, "drain", lambda B, quiet=60, maxs=900, poll=5, par=False, trace=None:
                        (log.append(("drain", quiet, poll, par)), (trace or {}).update(quiet=quiet))[0] and 0)
    monkeypatch.setattr(mc, "snapshot", lambda S, L, base=None, full=False, log_=print, par=False: log.append(("snap", par)) or {"S": S, "L": L})
    it = iter(answers)
    monkeypatch.setattr(mc, "verify_applied", lambda *a, **k: log.append(("verify",)) or next(it))
    monkeypatch.setattr(mc, "get_clicks", lambda *a, **k: {})
    monkeypatch.setattr(mc, "_report", lambda R, title: dict(R))
    return log


def _put(*a):
    pass


def test_not_fast_is_one_look_with_the_full_window(monkeypatch):
    log = _after_world(monkeypatch, [{"ok": True}])
    out = mc.after_check(B, 300, False, 20, _put, None, set(), set())
    assert out["ok"] and "looked_again" not in out
    assert log == [("drain", 60, 5, False), ("snap", False), ("verify",)]


def test_fast_pass_on_the_first_look_is_one_short_look(monkeypatch):
    log = _after_world(monkeypatch, [{"ok": True}])
    out = mc.after_check(B, 300, True, 20, _put, None, set(), set())
    assert out["ok"] and "looked_again" not in out
    assert log == [("drain", 20, 2, True), ("snap", True), ("verify",)]


def test_fast_fail_is_looked_at_again_with_the_full_window_and_the_second_answer_counts(monkeypatch):
    log = _after_world(monkeypatch, [{"ok": False, "fails": ["DERIVED_STALE"]}, {"ok": True}])
    out = mc.after_check(B, 300, True, 20, _put, None, set(), set())
    assert out["ok"] and out["looked_again"]
    assert [x for x in log if x[0] == "drain"] == [("drain", 20, 2, True), ("drain", 60, 5, True)]


def test_a_real_failure_is_still_a_failure_after_the_second_look(monkeypatch):
    _after_world(monkeypatch, [{"ok": False, "fails": ["LEFT_BEHIND"]}, {"ok": False, "fails": ["LEFT_BEHIND"]}])
    out = mc.after_check(B, 300, True, 20, _put, None, set(), set())
    assert out["ok"] is False and out["looked_again"] and out["fails"] == ["LEFT_BEHIND"]


def test_undrained_in_time_is_cant_run_not_a_pass(monkeypatch):
    _after_world(monkeypatch, [])
    monkeypatch.setattr(mc, "drain", lambda *a, **k: 1)
    with pytest.raises(mc.CantRun):
        mc.after_check(B, 300, True, 20, _put, None, set(), set())


# ---------------------------------------------------------------------------------------------------- Checker args
def _checker(tmp_path):
    seen = []

    def run(args, **kw):
        seen.append(args)
        return types.SimpleNamespace(returncode=3)
    c = batch_checker.Checker(root=tmp_path, run=run, popen=lambda *a, **k: None, preview=lambda p, h: {"survivor": "V1"})
    return c, seen


PAYLOAD = {"survivor": "V1", "losers": ["V2"]}


@pytest.mark.parametrize("on", [False, True])
def test_checker_passes_fast_only_when_the_flag_is_on(tmp_path, monkeypatch, on):
    monkeypatch.setenv("MERGE_CHECK_FAST", "1" if on else "0")
    c, seen = _checker(tmp_path)
    c.before("b", 1, PAYLOAD)
    (c.dir("b", 1) / "before.json").write_text("{}")
    c.after("b", 1, PAYLOAD)
    assert len(seen) == 2
    for args in seen:
        assert ("--fast" in args) is on and (args[args.index("--quiet") + 1] == "20" if on else "--quiet" not in args)


# ---------------------------------------------------------------------------------------------------- price reads
class Resp:
    def __init__(self, code=200, body=None):
        self.status_code, self._b = code, body or {}

    def json(self):
        return self._b


class Http:
    def __init__(self, fail=()):
        self.fail, self.n = fail, 0

    def post(self, url, timeout=None, **kw):
        self.n += 1
        if any(f in url for f in self.fail):
            raise requests.ReadTimeout("slow")
        return Resp(200, {"items": []})

    get = post


def _reader(http):
    x = types.SimpleNamespace(root="https://x/api:meta/workspace/1", token="t", http=http)
    return pi.Reader(x, time.monotonic() + 60, timeouts=(0.1, 0.1))


def test_a_timed_out_read_is_named_and_the_message_is_unchanged():
    rd = _reader(Http(fail=("/table/36/",)))
    assert rd.rows(10, ["V1"]) == []
    with pytest.raises(pi.CantCompute) as e:
        rd.rows(36, ["V1"])
    assert str(e.value) == "Xano did not answer (ReadTimeout)"          # the card text is as before
    assert rd.failed_read == "table 36 search page 1"
    assert [(a, c) for a, _, c in rd.timeline] == [("table 10 search page 1", "ok"), ("table 36 search page 1", "ReadTimeout"),
                                                    ("table 36 search page 1", "ReadTimeout")]


@pytest.mark.parametrize("cant,transient", [("Xano did not answer (ReadTimeout)", True), ("ran out of time", True),
                                            ("Xano table 36: HTTP 502", True), ("listing not found: V9", False),
                                            ("the live pricing code changed", False)])
def test_only_dropped_or_slow_reads_are_transient(cant, transient):
    assert bool(pi.TRANSIENT.search(cant)) is transient


# ---------------------------------------------------------------------------------------------------- the card tries again
class Store:
    def __init__(self, payload):
        self.p = {"id": "c1", "status": "pending", "payload": payload, "channel": None, "ts": None}
        self.set = []

    def get(self, pid):
        return self.p

    def merges_touching(self, vids, exclude=""):
        return []

    def set_price(self, pid, ans, only_if=None):
        self.set.append(ans)
        self.p["payload"] = dict(self.p["payload"], price=ans)
        return self.p, ""


def _finish(monkeypatch, answers, retry):
    monkeypatch.setenv("MERGE_PRICE_RETRY", "1" if retry else "0")
    monkeypatch.setattr(merge_checks, "RETRY_BREATH", 0)
    calls = []
    it = iter(answers)
    monkeypatch.setattr(merge_checks, "price", lambda xano, payload, **k: calls.append(1) or next(it))
    st = Store({"survivor": "V1", "losers": ["V2"]})
    merge_checks.finish(None, st, "c1", xano=object())
    return calls, st


def _ans(status="ok", transient=False):
    return {"status": status, "alert": status != "ok", "cant": status != "ok", "stamp": status, "hide": [], "survivor": "V1",
            "transient": transient}


def test_flag_off_a_dropped_read_is_asked_once_as_before(monkeypatch):
    calls, st = _finish(monkeypatch, [_ans("failed", True), _ans("ok")], retry=False)
    assert len(calls) == 1 and st.set[-1]["status"] == "failed"


def test_flag_on_a_dropped_read_is_asked_again_and_the_second_answer_is_shown(monkeypatch):
    calls, st = _finish(monkeypatch, [_ans("failed", True), _ans("ok")], retry=True)
    assert len(calls) == 2 and st.set[-1]["status"] == "ok" and st.set[-1]["retried"]


def test_flag_on_a_price_finding_is_not_retried_and_a_second_failure_is_shown_as_failed(monkeypatch):
    calls, st = _finish(monkeypatch, [_ans("ok")], retry=True)
    assert len(calls) == 1
    calls, st = _finish(monkeypatch, [_ans("failed", True), _ans("failed", True)], retry=True)
    assert len(calls) == 2 and st.set[-1]["status"] == "failed"          # one retry only, never a loop


# ---------------------------------------------------------------------------------------------------- warm the live code
def test_the_live_code_is_read_while_the_preview_runs_and_cached(monkeypatch):
    pi._CODE.clear()
    http = types.SimpleNamespace(get=lambda url, timeout=None, **kw: Resp(200, {"xanoscript": "code", "updated_at": 1}))
    x = types.SimpleNamespace(root="https://x/api:meta/workspace/1", token="t", http=http)
    t = merge_checks._warm_code(x, 30, pi.TIMEOUTS)
    t.join(5)
    assert set(pi._CODE["val"]) == set(pi.FUNCTIONS)
    pi._CODE.clear()
    assert merge_checks._warm_code(types.SimpleNamespace(token=""), 30, pi.TIMEOUTS) is None


def test_a_failing_warm_cannot_fail_a_card(monkeypatch):
    pi._CODE.clear()
    http = types.SimpleNamespace(get=lambda *a, **k: (_ for _ in ()).throw(requests.ConnectionError("down")))
    x = types.SimpleNamespace(root="r", token="t", http=http)
    merge_checks._warm_code(x, 5, (0.1, 0.1)).join(5)
    assert not pi._CODE
