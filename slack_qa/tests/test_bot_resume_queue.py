"""Resume after a restart with the merge queue paused (written from the brief, by someone other than the builder).

The defect: the start-up list of card-less merges had "Take out of the queue" but no Resume, and a typed "resume queue" fell
through to question answering. Everything here is a fake (Slack, Xano apply, checker, model); assertions are on stored queue
state, on what was posted to Slack and on whether a model was called."""
import json
import re

import pytest

import cards
import interactions
from bot import Bot
from fakes import FakeClaude, FakeKnowledge, mention
from state import RateLimiter, State
from test_merge_checks import rec, world  # noqa: F401
from test_merge_queue import q  # noqa: F401
from test_merge_queue_verify import FAIL, FakeChecker, v  # noqa: F401
from test_pdf_dupes import live  # noqa: F401
from test_v2 import OTHER, OWNER, click

CH = "CDEDUPE"
CANT = "I can't take actions; I'm read-only. Vivek can confirm."     # what the model side says today: it must never reach anyone
TYPED = ["resume queue", "resume the queue", "Resume Merge Queue", "RESUME MERGES"]


class NoXano:
    enabled = False


def drift(ids):
    return {"ok": False, "cant": True, "drift": list(ids), "text": "couldn't check (live functions differ)"}


class PinChecker(FakeChecker):
    answer = None

    def pins(self):
        return dict(self.answer or {"ok": True})


@pytest.fixture
def w(v, monkeypatch):                                                        # noqa: F811
    monkeypatch.delenv("MERGE_LISTS", raising=False)
    monkeypatch.delenv("MERGE_AUTO", raising=False)
    # remember the ts Slack gave each post, so a test can click on (and follow updates of) a particular message
    real_call = v.slack._call

    def call(method, http="GET", **params):
        res = real_call(method, http, **params)
        if method == "chat.postMessage":
            v.slack.calls[-1][1]["_ts"] = res.get("ts")
        return res
    v.slack._call = call
    # how much had been said when each merge was sent
    v.said_before_merge = []
    real_ep = v.ep

    def ep(payload, user, pid, mode="apply", dry_run=True):
        v.said_before_merge.append(len(v.slack.calls))
        return real_ep(payload, user, pid, mode=mode, dry_run=dry_run)
    v.ep_fn = ep
    v.it = interactions.Interactions(slack=v.slack, store=v.store, apply_fns={"merge": ep}, sweep=False, checker=v.chk)

    v.claude = FakeClaude(answer={"in_scope": True, "answerable": True, "confidence": 0.95, "answer": CANT, "sources": []})
    v.bot = Bot(slack=v.slack, claude=v.claude, state=State(), limiter=RateLimiter(), github=object(), know=FakeKnowledge,
                xano=NoXano(), store=v.store)
    v.bot.interactions_fn = lambda: v.it
    return v


# --- helpers -----------------------------------------------------------------------------------------------------------------------
def pause_by_failed_check(w, n=5):
    """n cards approved; the first fails its after-check, so n-1 stay queued and the queue is paused."""
    w.chk.after_for[w.cards[0]["id"]] = FAIL
    for p in w.cards[:n]:
        w.approve(p)
    w.finish()
    assert w.it.pump() == ["approved:applied:unverified"]
    assert w.store.meta("merge_queue_paused") and len(w.store.queue_ids()) == n - 1
    w.ep.calls.clear()
    w.said_before_merge.clear()


def pause_by_drift(w):
    w.chk = w.it._checker = PinChecker(before=drift([54]))
    w.chk.answer = drift([54])
    w.approve(w.cards[0]); w.approve(w.cards[1])
    w.finish()
    assert w.it.pump() == ["queued:paused"] and w.store.meta("merge_queue_paused")["kind"] == "drift"


def cardless(w, n):
    p = w.store.create("merge", f"t{n}", "w", "why", "n", {"survivor": f"V{n}a", "losers": [f"V{n}b"], "counts": {}}, key=f"k{n}",
                       plain={"headline": f"h{n}", "why": "x", "happens": "z."})
    w.store.enqueue(p["id"], {"pending"}, OWNER, {"channel": CH, "thread": None, "user": OWNER})
    return w.store.get(p["id"])


def restart(w):
    w.it = interactions.Interactions(slack=w.slack, store=w.store, apply_fns={"merge": w.ep_fn}, sweep=False, checker=w.chk)
    w.it.pump()
    w.it.pump()


def buttons(blocks):
    return [e for b in blocks or [] if b.get("type") == "actions" for e in b.get("elements", [])]


def resume_buttons(blocks):
    return [b for b in buttons(blocks) if b.get("action_id") == cards.ACTION_QUEUE_RESUME]


def list_message(w, pid):
    """the start-up list: the post that offers to take the card-less merge `pid` out"""
    found = [m for m in w.slack.of("chat.postMessage")
             if any(b.get("action_id") == cards.ACTION_QUEUE_CANCEL and b.get("value") == pid for b in buttons(m.get("blocks")))]
    assert len(found) == 1, "expected exactly one start-up list message for the card-less merge"
    return found[0]


def words(m):
    return (str(m.get("text") or "") + " " + json.dumps(m.get("blocks") or [], ensure_ascii=False)).replace("`", "").replace("*", "")


def replies(w, start):
    """everything said to people after position `start`: posts and ephemerals (not card redraws)"""
    return [words(p) for m, p in w.slack.calls[start:] if m in ("chat.postMessage", "chat.postEphemeral")]


def say(w, text, user=OWNER):
    start = len(w.slack.calls)
    out = w.bot.handle(mention(text, user=user, channel=CH))
    return out, start


def model_calls(w):
    c = w.claude
    return len(c.answer_calls) + len(c.triage_calls) + len(c.route_calls) + len(c.feedback_calls)


def untouched(w, queued):
    assert w.store.meta("merge_queue_paused")
    assert w.store.queue_ids() == queued
    assert w.ep.calls == []
    assert not w.store.meta("merge_queue_resumed")


# --- 1. the start-up list offers Resume --------------------------------------------------------------------------------------------
def test_the_start_up_list_ends_with_the_resume_button(w):
    pause_by_failed_check(w)
    p = cardless(w, 77)
    restart(w)
    m = list_message(w, p["id"])
    assert buttons(m["blocks"])[-1]["action_id"] == cards.ACTION_QUEUE_RESUME
    assert len(resume_buttons(m["blocks"])) == 1
    assert cards.validate(m["blocks"]) == []
    assert w.ep.calls == [] and w.store.meta("merge_queue_paused")          # offering it sends nothing


def test_that_button_has_the_approver_check_and_resumes(w):
    pause_by_failed_check(w)
    p = cardless(w, 77)
    restart(w)
    m = list_message(w, p["id"])
    assert resume_buttons(m["blocks"]), "no Resume button on the list"
    b = resume_buttons(m["blocks"])[0]
    queued = w.store.queue_ids()
    assert w.it.handle(click(b["action_id"], b["value"], user=OTHER, ts=m["_ts"])) == "denied:not-approver"
    untouched(w, queued)
    assert w.it.handle(click(b["action_id"], b["value"], user=OWNER, ts=m["_ts"])) == "queue:resumed"
    assert not w.store.meta("merge_queue_paused")
    assert [c[0] for c in w.ep.calls][:4] == queued[:4]


@pytest.mark.parametrize("count", [1, 2])
def test_after_taking_items_out_resume_is_still_offered_and_the_total_left_is_said(w, count):
    pause_by_failed_check(w)                                                 # 4 queued with cards
    ps = [cardless(w, 70 + i) for i in range(count)]
    restart(w)
    m = list_message(w, ps[0]["id"])
    ts = m["_ts"]
    for p in ps:
        start = len(w.slack.calls)
        assert w.it.handle(click(cards.ACTION_QUEUE_CANCEL, p["id"], user=OWNER, ts=ts)) == "queue:cancelled"
    assert len(w.store.queue_ids()) == 4 and w.store.meta("merge_queue_paused") and w.ep.calls == []

    after = w.slack.calls[start:]                                            # said or redrawn by the last Take out
    updates = [x for _m, x in w.slack.calls if _m == "chat.update" and x.get("ts") == ts]
    visible = updates[-1] if updates else m
    new_posts = [x for meth, x in after if meth == "chat.postMessage"]
    assert any(resume_buttons(x.get("blocks")) for x in [visible] + new_posts), "no Resume offered after the last Take out"

    said = [words(x) for meth, x in after
            if meth in ("chat.postMessage", "chat.postEphemeral") or (meth == "chat.update" and x.get("ts") == ts)]
    total = re.compile(r"\b4\b[^.\n]{0,40}\b(merges?|queued|queue)\b|\b(merges?|queued|queue)\b[^.\n\d]{0,40}\b4\b", re.I)
    assert any(total.search(s) for s in said), f"the 4 merges still queued were not stated: {said}"


def test_drift_the_list_has_no_resume_button_and_says_why(w):
    pause_by_drift(w)
    p = cardless(w, 77)
    restart(w)
    m = list_message(w, p["id"])
    assert not resume_buttons(m["blocks"])
    assert re.search(r"updat|differ|function|changed", words(m), re.I), words(m)
    assert w.ep.calls == [] and w.store.meta("merge_queue_paused")["kind"] == "drift"


# --- 2. typed command ----------------------------------------------------------------------------------------------------------------
@pytest.mark.parametrize("text", TYPED)
def test_an_approver_can_type_resume(w, text):
    pause_by_failed_check(w)
    queued = w.store.queue_ids()
    say(w, text)
    assert not w.store.meta("merge_queue_paused")
    assert w.store.meta("merge_queue_resumed")["by"] == OWNER
    assert [c[0] for c in w.ep.calls] == queued and w.store.queue_ids() == []
    assert model_calls(w) == 0


def test_typed_resume_from_a_non_approver_is_refused_with_the_buttons_wording(w):
    pause_by_failed_check(w)
    queued = w.store.queue_ids()
    start = len(w.slack.calls)
    assert w.it.handle(click(cards.ACTION_QUEUE_RESUME, "queue", user=OTHER, ts="9.9")) == "denied:not-approver"
    wording = w.slack.calls[start:][-1][1]["text"]
    _out, start = say(w, "resume queue", user=OTHER)
    assert any(wording in r for r in replies(w, start)), replies(w, start)
    untouched(w, queued)
    assert model_calls(w) == 0


def test_typed_resume_under_drift_is_refused_with_the_reason(w):
    pause_by_drift(w)
    queued = w.store.queue_ids()
    _out, start = say(w, "resume queue")
    assert any(re.search(r"differ|updated|could not read", r, re.I) for r in replies(w, start)), replies(w, start)
    untouched(w, queued)
    assert w.store.meta("merge_queue_paused")["kind"] == "drift"
    assert model_calls(w) == 0


def test_typed_resume_when_not_paused_says_so_and_changes_nothing(w):
    w.approve(w.cards[0]); w.approve(w.cards[1])                             # queued behind a running merge, not paused
    queued = w.store.queue_ids()
    assert len(queued) == 2 and not w.store.meta("merge_queue_paused")
    _out, start = say(w, "resume queue")
    assert any(re.search(r"not paused|isn't paused|is not currently paused", r, re.I) for r in replies(w, start)), replies(w, start)
    assert w.store.queue_ids() == queued and w.ep.calls == [] and not w.store.meta("merge_queue_resumed")
    assert model_calls(w) == 0


@pytest.mark.parametrize("text", ["why can't I resume the queue?", "can you resume the queue?", "how do I resume the queue?",
                                  "should we resume merges before the price check is fixed?",
                                  "don't resume the queue yet, something looks wrong"])
def test_a_longer_sentence_never_resumes(w, text):
    pause_by_failed_check(w)
    queued = w.store.queue_ids()
    say(w, text)
    untouched(w, queued)


# --- 3. say what resuming will do, before doing it --------------------------------------------------------------------------------
@pytest.mark.parametrize("how", ["button", "typed"])
@pytest.mark.parametrize("lists,auto", [("0", "0"), ("1", "0"), ("0", "1"), ("1", "1")])
def test_before_resuming_it_says_how_many_will_run_and_what_is_on(w, monkeypatch, how, lists, auto):
    pause_by_failed_check(w)                                                 # 4 queued
    monkeypatch.setenv("MERGE_LISTS", lists)
    monkeypatch.setenv("MERGE_AUTO", auto)
    start = len(w.slack.calls)
    if how == "button":
        assert w.it.handle(click(cards.ACTION_QUEUE_RESUME, "queue", user=OWNER, ts="9.9")) == "queue:resumed"
    else:
        say(w, "resume queue")
    assert len(w.ep.calls) == 4                                              # what resuming does is unchanged
    before = [words(x) for meth, x in w.slack.calls[start:w.said_before_merge[0]] if meth == "chat.postMessage"]
    word = {"1": "on", "0": "off"}

    def tells(s):
        n = re.search(r"\b4\b[^.\n]{0,40}\bmerges?\b|\bmerges?\b[^.\n\d]{0,40}\b4\b", s, re.I)
        ls = re.search(r"\blists?\b[^.;\n]{0,45}?\b(on|off)\b", s, re.I)
        au = re.search(r"\bautomatic[^.;\n]{0,45}?\b(on|off)\b", s, re.I)
        return bool(n and ls and au and ls.group(1).lower() == word[lists] and au.group(1).lower() == word[auto])
    assert any(tells(s) for s in before), f"nothing posted before the first merge said it: {before}"


# --- 4. asked how to resume ----------------------------------------------------------------------------------------------------------
@pytest.mark.parametrize("text", ["how do I resume the queue?", "how do we resume the merge queue?"])
def test_asked_how_to_resume_it_gives_both_ways(w, text):
    pause_by_failed_check(w)
    queued = w.store.queue_ids()
    _out, start = say(w, text)
    got = replies(w, start)
    assert any("resume the queue" in r.lower() and "@tulle bot resume queue" in r.lower() for r in got), got
    assert not any(re.search(r"can(no|')t take actions|read-only", r, re.I) for r in got), got
    untouched(w, queued)
