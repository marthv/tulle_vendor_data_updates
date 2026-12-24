"""Independent check of the merge-queue pause fix (spec 2026-12-21-tulle-bot-acts, part A), written by someone other than the builder.
The checker's own drift detection runs for real on invented function sources; the queue runs on the existing stand-ins."""
import json
import subprocess
import sys
import types

import pytest

import batch_checker
import cards
import config
import interactions
import merge_checker as mc
import pins
import scheduler
from test_merge_checks import rec, world  # noqa: F401
from test_merge_queue import _card, card_text, q  # noqa: F401
from test_merge_queue_verify import FAIL, PASS, FakeChecker, v  # noqa: F401
from test_pdf_dupes import live  # noqa: F401
from test_v2 import OTHER, OWNER, RecSlack, click

SRC = {fid: f"function \"made_up_{fid}\" {{ stack {{ db.query X{fid} }} }}" for fid in mc.PINS}


@pytest.fixture
def code(monkeypatch):
    """invented live sources whose pins are 'right'; a test edits one to make it differ"""
    live_src = dict(SRC)
    monkeypatch.setattr(mc, "PINS", {f: mc.pin(s, f) for f, s in SRC.items()})
    monkeypatch.setattr(mc, "source", lambda fid: live_src[fid])
    return live_src


def run_checker(tmp_path, *args):
    """merge_checker.main in this process, read the way batch_checker reads it"""
    c = batch_checker.Checker(root=tmp_path)

    def run(cmd, **k):
        old = sys.argv
        try:
            sys.argv = cmd[1:]
            rc = mc.main(cmd[2:])
        except SystemExit as e:
            rc = e.code
        finally:
            sys.argv = old
        return types.SimpleNamespace(returncode=rc or 0)
    c._run = run
    return c


# --- 1. drift ------------------------------------------------------------------------------------------------------------------------
def test_the_checker_names_every_function_that_differs_and_passes_when_none_does(code, tmp_path):
    c = run_checker(tmp_path)
    assert c.pins()["ok"] is True
    ids = sorted(mc.PINS)
    code[ids[0]] += "\ndb.query Y"
    code[ids[-1]] += "\ndb.query Z"
    r = c.pins()
    assert r["ok"] is False and r.get("cant") and sorted(r["drift"]) == [ids[0], ids[-1]]


def test_a_comment_or_spacing_change_is_not_a_difference_but_one_word_is(code):
    f = sorted(mc.PINS)[0]
    code[f] = "// a new comment\n" + code[f].replace(" ", "   ")
    mc.known_code()
    code[f] = SRC[f].replace("db.query", "db.edit")
    with pytest.raises(mc.CodeDrift) as e:
        mc.known_code()
    assert list(e.value.functions) == [f]


def drift(ids):
    return {"ok": False, "cant": True, "drift": list(ids), "text": "couldn't check (live functions differ)"}


class PinChecker(FakeChecker):
    answer = None

    def pins(self):
        self.calls.append(("pins", None))
        return dict(self.answer or {"ok": True})


@pytest.fixture
def d(v):                                                                  # noqa: F811
    v.chk = v.it._checker = PinChecker(before=drift([54, 21]))
    v.chk.answer = drift([54, 21])
    v.approve(v.cards[0]); v.approve(v.cards[1])
    v.finish()
    v.out = v.it.pump()
    return v


def restart(w):
    """a new process: a new Interactions on the same stored data"""
    w.it = interactions.Interactions(slack=w.slack, store=w.store, apply_fns={"merge": w.ep}, sweep=False, checker=w.chk)
    return w.it


def note(w):
    return [m for m in w.slack.of("chat.postMessage") if "Merge queue paused" in m["text"]][-1]


def resume_offered(w):
    return cards.ACTION_QUEUE_RESUME in json.dumps(note(w).get("blocks"))


def test_drift_refuses_names_both_sends_nothing_keeps_everything_and_has_no_resume(d):
    assert d.out == ["queued:paused"] and d.ep.calls == []
    n = json.dumps(note(d))
    assert "fn54" in n and "fn21" in n and "fn61" not in n
    assert not resume_offered(d)
    assert d.store.queue_ids() == [d.cards[0]["id"], d.cards[1]["id"]]
    assert all(d.get(p)["status"] == "queued" for p in d.cards[:2])
    for p in d.cards[:2]:
        t = card_text(d.it, d.get(p))
        assert cards.ACTION_QUEUE_RESUME not in t and cards.ACTION_QUEUE_CANCEL in t
    assert d.it.pump() == [] and d.ep.calls == []


def test_an_old_resume_button_does_nothing_while_the_code_differs_or_cannot_be_read(d):
    assert d.resume() == "noop:drift" and d.ep.calls == [] and d.store.meta("merge_queue_paused")["kind"] == "drift"
    d.chk.answer = {"ok": False, "cant": True, "text": "couldn't check (timeout)"}
    assert d.resume() == "noop:drift" and d.ep.calls == [] and len(d.store.queue_ids()) == 2


def test_after_the_bot_is_updated_resume_is_offered_and_nothing_runs_without_it(d):
    d.chk.answer, d.chk.before_ans = {"ok": True}, {"ok": True, "text": "before"}
    restart(d)
    assert d.it.pump() == [] and d.ep.calls == []
    assert resume_offered(d) and len(d.store.queue_ids()) == 2
    assert d.it.pump() == [] and d.ep.calls == []
    assert d.resume(user=OTHER) == "denied:not-approver" and d.ep.calls == []
    assert d.resume() == "queue:resumed" and [c[0] for c in d.ep.calls] == [d.cards[0]["id"], d.cards[1]["id"]]


def test_a_restart_that_still_differs_offers_no_resume(d):
    restart(d)
    assert d.it.pump() == [] and not resume_offered(d) and d.ep.calls == []


def test_resume_is_offered_even_if_the_first_look_after_the_restart_failed(d):
    d.chk.before_ans = {"ok": True, "text": "before"}
    d.chk.answer = {"ok": False, "cant": True, "text": "couldn't check (it took too long)"}
    restart(d)
    d.it.pump()
    d.chk.answer = {"ok": True}
    d.it.pump(); d.it.pump()
    assert resume_offered(d)


def test_resume_is_offered_when_the_function_is_put_back_without_a_restart(d):
    d.chk.before_ans, d.chk.answer = {"ok": True, "text": "before"}, {"ok": True}
    d.it.pump(); d.it.pump()
    assert resume_offered(d)


# --- 2 and 3. one pair the checker can't check, against everything else -----------------------------------------------------------------
class PerCard(FakeChecker):
    def __init__(self, before_for):
        super().__init__()
        self.before_for = before_for

    def before(self, bid, n, payload):
        self.calls.append(("before", n))
        return dict(self.before_for.get(n, {"ok": True, "text": "before"}))


def three(v, first):                                                        # noqa: F811
    v.it._checker = v.chk = PerCard({v.cards[0]["id"]: first})
    for p in v.cards[:3]:
        v.approve(p)
    v.finish()
    return v.it.pump()


def test_a_pair_that_cannot_be_checked_is_set_aside_alone(v):                # noqa: F811
    out = three(v, {"ok": False, "cant": True, "pair": True, "text": "couldn't check (florist)"})
    assert out == ["skipped:cant-pair", "approved:applied", "approved:applied"]
    assert [c[0] for c in v.ep.calls] == [v.cards[1]["id"], v.cards[2]["id"]]
    assert not v.store.meta("merge_queue_paused") and v.store.queue_ids() == []
    p = v.get(v.cards[0])
    assert p["status"] == "pending" and p["queue_note"] and p["queue_note"][:40] in json.dumps(cards.render(p)[1])


@pytest.mark.parametrize("bad", [{"ok": False, "cant": True, "text": "couldn't check (it took too long)"}, {"ok": False, "cant": True, "text": "couldn't check (no preview from Xano)"},
                                 {"ok": False, "text": "before: FAIL"}])
def test_every_other_before_failure_still_pauses_with_a_resume(v, bad):      # noqa: F811
    assert three(v, bad) == ["queued:paused"] and v.ep.calls == [] and v.store.meta("merge_queue_paused") and resume_offered(v)
    assert v.store.queue_ids() == [p["id"] for p in v.cards[:3]]


@pytest.mark.parametrize("after", [FAIL, {"ok": False, "cant": True, "text": "couldn't check (timeout)"}, {"ok": False, "cant": True, "pair": True, "text": "couldn't check (florist)"},
                                   {"ok": False, "cant": True, "drift": [54], "text": "couldn't check (live functions differ)"}])
def test_every_after_failure_pauses_whatever_its_kind(v, after):             # noqa: F811
    v.chk.after_for[v.cards[0]["id"]] = after
    v.approve(v.cards[0]); v.approve(v.cards[1])
    v.finish()
    assert v.it.pump() == ["approved:applied:unverified"] and len(v.ep.calls) == 1 and v.store.meta("merge_queue_paused")


def test_xano_down_is_not_mistaken_for_a_pair_or_a_drift(code, tmp_path, monkeypatch):
    def down(fid):
        raise RuntimeError("503 /function")
    monkeypatch.setattr(mc, "source", down)
    r = run_checker(tmp_path).pins()
    assert r["ok"] is False and r["cant"] and not r.get("drift") and not r.get("pair")


def test_a_checker_that_times_out_or_dies_is_neither(tmp_path):
    def slow(*a, **k):
        raise subprocess.TimeoutExpired("x", 1)
    r = batch_checker.Checker(root=tmp_path, run=slow).pins()
    dead = batch_checker.Checker(root=tmp_path, run=lambda *a, **k: types.SimpleNamespace(returncode=1)).pins()
    for x in (r, dead):
        assert x["ok"] is False and x["cant"] and not x.get("drift") and not x.get("pair")


# --- 4. a queued merge with no card -------------------------------------------------------------------------------------------------------
def cardless(w, n):
    p = w.store.create("merge", f"t{n}", "w", "why", "n", {"survivor": f"V{n}a", "losers": [f"V{n}b"], "counts": {}}, key=f"k{n}",
                       plain={"headline": f"h{n}", "why": "x", "happens": "z."})
    w.store.enqueue(p["id"], {"pending"}, OWNER, {"channel": "CDEDUPE", "thread": None, "user": OWNER})
    return w.store.get(p["id"])


def test_a_queued_merge_without_a_card_can_be_taken_out(d):
    p = cardless(d, 77)
    assert not p.get("ts") and p["status"] == "queued"
    restart(d)
    d.it.pump(); d.it.pump()
    offers = [m for m in d.slack.of("chat.postMessage") if p["id"] in json.dumps(m.get("blocks") or []) and cards.ACTION_QUEUE_CANCEL in json.dumps(m["blocks"])]
    assert len(offers) == 1
    c = click(cards.ACTION_QUEUE_CANCEL, p["id"], user=OTHER, ts="5.5")
    assert d.it.handle(c).startswith("denied") and p["id"] in d.store.queue_ids()
    assert d.it.handle(click(cards.ACTION_QUEUE_CANCEL, p["id"], user=OWNER, ts="5.5")) == "queue:cancelled"
    assert p["id"] not in d.store.queue_ids() and d.ep.calls == [] and len(d.store.queue_ids()) == 2


# --- 5. the daily alert ------------------------------------------------------------------------------------------------------------------------
class Bot:
    def __init__(self, store):
        self.store, self.slack, self.xano = store, RecSlack(), None


def test_the_alert_is_off_by_default_and_never_even_looks(q, monkeypatch):    # noqa: F811
    monkeypatch.delenv("PIN_ALERT", raising=False)
    monkeypatch.setattr(scheduler, "run_pin_check", lambda bot: pytest.fail("looked although off"))
    from datetime import datetime, timezone
    s = scheduler.Scheduler(Bot(q.store), clock=lambda: datetime(2026, 12, 22, 14, 0, tzinfo=timezone.utc))
    assert config.pin_alert() is False
    assert not any("pins" in x for x in s.tick())


def test_on_it_tells_the_owner_once_per_distinct_difference(q, monkeypatch):    # noqa: F811
    from datetime import datetime, timezone
    monkeypatch.setenv("PIN_ALERT", "1")
    monkeypatch.setattr(config, "dedupe_channel", lambda: "", raising=False)
    b, c = Bot(q.store), PinChecker()
    real = scheduler.run_pin_check
    monkeypatch.setattr(scheduler, "run_pin_check", lambda bot: real(bot, checker=c))
    at = {}
    s = scheduler.Scheduler(b, clock=lambda: at["now"])

    def go(now):
        at["now"] = now
        s.tick()
    days = [{"ok": True}, drift([54]), drift([54]), {"ok": False, "cant": True, "text": "timeout"}, drift([54]), drift([54, 21]), drift([21, 54]), {"ok": True}, drift([54])]
    told = []
    for i, a in enumerate(days):
        c.answer = a
        go(datetime(2026, 12, 1 + i, 14, 0, tzinfo=timezone.utc))
        go(datetime(2026, 12, 1 + i, 14, 1, tzinfo=timezone.utc))
        told.append(len(b.slack.of("chat.postMessage")))
    assert told == [0, 1, 1, 1, 1, 2, 2, 2, 3]
    msgs = b.slack.of("chat.postMessage")
    assert all(m["channel"] == config.owner_user_id() for m in msgs) and "fn54" in msgs[0]["text"] and "fn21" not in msgs[0]["text"] and "fn21" in msgs[1]["text"]


# --- the pin log its own docstring promises a test for ---------------------------------------------------------------------------------------------
def test_the_latest_logged_hash_of_every_function_is_the_pinned_one():
    for name, table in (("merge_checker", pins.MERGE_CHECKER), ("price_impact", pins.PRICE_IMPACT)):
        latest = {}
        for e in sorted(pins.LOG, key=lambda e: e["date"]):
            latest.update(e.get(name) or {})
        assert latest == table
