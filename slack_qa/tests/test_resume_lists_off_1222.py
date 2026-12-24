"""Resume with merge lists switched off, and what the queue's finish line counts after a resume (written from the required
behaviour, by someone other than the builder).

  1. Lists off, queue not paused: Resume (button or typed) leaves an old list's paused pairs alone.
  2. Resume of a paused queue still works.
  3. Lists off: no merge from a list is sent.
  4. Lists on: Resume still releases a stuck list pair.
  5. "Merge queue finished: ..." counts only merges that ran after the last resume.

Everything is a fake (Slack, Xano apply, checker, model)."""
import copy

import pytest

import cards
import merge_lists as ml
from bot import Bot
from fakes import FakeClaude, FakeKnowledge, mention
from proposals import Store
from state import RateLimiter, State
from test_merge_checks import rec, world  # noqa: F401
from test_merge_lists import CH, L, lst  # noqa: F401
from test_merge_queue import q  # noqa: F401
from test_merge_queue_verify import FAIL, v  # noqa: F401
from test_pdf_dupes import live  # noqa: F401
from test_v2 import OWNER, click

HOW = ["button", "typed"]


class NoXano:
    enabled = False


def resume(it, slack, store, how):
    """Press "Resume the queue", or type "@Tulle Bot resume queue", as an approver."""
    if how == "button":
        return it.handle(click(cards.ACTION_QUEUE_RESUME, "queue", user=OWNER, ts="9.9"))
    bot = Bot(slack=slack, claude=FakeClaude(), state=State(), limiter=RateLimiter(), github=object(), know=FakeKnowledge,
              xano=NoXano(), store=store)
    bot.interactions_fn = lambda: it
    return bot.handle(mention("resume queue", user=OWNER, channel=CH))


def said(slack, start):
    """text of everything said after position `start`: posts and ephemerals"""
    return [str(p.get("text")) for m, p in slack.calls[start:] if m in ("chat.postMessage", "chat.postEphemeral")]


def statuses(store):
    return [i["status"] for i in store.meta(ml.RUN_KEY)["items"]]


def restart_with_lists_on(w, monkeypatch):
    """A new process with MERGE_LISTS=1, in app.py's order: the start-up list resume, then ticks of the minute sweeper
    (queue pump, then lists.kick())."""
    monkeypatch.setenv("MERGE_LISTS", "1")
    it = w.build(store=Store(w.store.path))
    it.lists.booted = False
    it.lists.resume_after_restart()
    for _ in range(3):
        it.pump()
        it.lists.kick()
    return it


def old_list_with_a_paused_pair(w, monkeypatch, n=3):
    """How it happens: a list is running, the first pair fails (pair and queue pause), lists are then switched off and the
    queue pause is cleared. Left behind: queue not paused, an unfinished list whose first pair is 'paused'."""
    w.ep.fail = {"V10"}
    data = lst(n=n)
    w.all_rows(data)
    w.approve(w.post_card(data), "t-list")
    assert statuses(w.store)[0] == "paused" and w.store.meta("merge_queue_paused")
    monkeypatch.setenv("MERGE_LISTS", "0")
    w.ep.fail = set()
    assert resume(w.it, w.slack, w.store, "button") == "queue:resumed"
    assert not w.store.meta("merge_queue_paused") and statuses(w.store)[0] == "paused" and w.store.queue_ids() == []
    assert w.it.lists.active(), "setup: the list must still be unfinished"


def only_the_paused_pair_left(w):
    """Seeded: the two other pairs are marked done, so the paused pair is all the old list has left."""
    run = w.store.meta(ml.RUN_KEY)
    for item in run["items"][1:]:
        item["status"] = "merged"
    w.store.set_meta(ml.RUN_KEY, run)


# --- 1. lists off, queue not paused: the old list is left alone -------------------------------------------------------
@pytest.mark.parametrize("how", HOW)
def test_lists_off_resume_when_not_paused_leaves_the_paused_pair_and_posts_nothing_about_the_list(L, monkeypatch, how):
    old_list_with_a_paused_pair(L, monkeypatch)
    before = copy.deepcopy(L.store.meta(ml.RUN_KEY))
    sent, start = list(L.ep.payloads), len(L.slack.calls)
    out = resume(L.it, L.slack, L.store, how)
    assert out == "noop:not-paused", out
    assert L.store.meta(ml.RUN_KEY) == before                               # still paused, nothing released or re-stamped
    assert said(L.slack, start) == ["The queue is not paused."]
    assert not [p for m, p in L.slack.calls[start:] if m == "chat.update" and "Merge list" in str(p.get("text"))]
    assert L.ep.payloads == sent


@pytest.mark.parametrize("how", HOW)
def test_lists_off_resume_then_restart_with_lists_on_does_not_merge_a_list_that_only_has_paused_pairs(L, monkeypatch, how):
    old_list_with_a_paused_pair(L, monkeypatch)
    only_the_paused_pair_left(L)
    sent = list(L.ep.payloads)
    resume(L.it, L.slack, L.store, how)
    restart_with_lists_on(L, monkeypatch)
    assert L.ep.payloads == sent, "the paused pair was sent after the restart"


@pytest.mark.parametrize("how", HOW)
def test_lists_off_resume_then_restart_with_lists_on_does_not_start_merging_a_list_with_pairs_still_to_do(L, monkeypatch, how):
    old_list_with_a_paused_pair(L, monkeypatch)
    sent = list(L.ep.payloads)
    resume(L.it, L.slack, L.store, how)
    restart_with_lists_on(L, monkeypatch)
    assert L.ep.payloads == sent, f"the old list started merging after the restart: {L.ep.payloads[len(sent):]}"


# --- 2. a paused queue still resumes -----------------------------------------------------------------------------------
@pytest.mark.parametrize("how", HOW)
@pytest.mark.parametrize("lists", [None, "0"])
def test_resume_of_a_paused_queue_unpauses_and_runs_the_queued_merges_through_the_checks(v, monkeypatch, how, lists):
    if lists is None:
        monkeypatch.delenv("MERGE_LISTS", raising=False)                    # the default
    else:
        monkeypatch.setenv("MERGE_LISTS", lists)
    v.chk.after_for[v.cards[0]["id"]] = FAIL
    for p in v.cards[:3]:
        v.approve(p)
    v.finish()
    v.it.pump()
    queued = v.store.queue_ids()
    assert v.store.meta("merge_queue_paused") and queued == [v.cards[1]["id"], v.cards[2]["id"]]
    v.chk.calls.clear()
    v.ep.calls.clear()
    assert resume(v.it, v.slack, v.store, how) == "queue:resumed"
    assert not v.store.meta("merge_queue_paused") and v.store.queue_ids() == []
    assert [c[0] for c in v.ep.calls] == queued
    assert v.chk.calls == [("before", queued[0]), ("after", queued[0]), ("before", queued[1]), ("after", queued[1])]
    assert all(v.store.get(i)["status"] == "applied" for i in queued)


# --- 3. lists off: nothing from a list is sent ---------------------------------------------------------------------------
@pytest.mark.parametrize("how", HOW)
def test_lists_off_the_pairs_of_an_old_list_are_never_sent(L, monkeypatch, how):
    old_list_with_a_paused_pair(L, monkeypatch)
    sent = list(L.ep.payloads)
    resume(L.it, L.slack, L.store, how)
    resume(L.it, L.slack, L.store, how)
    it2 = L.build(store=Store(L.store.path))                                # restart, still off
    it2.lists.resume_after_restart()
    for _ in range(3):
        it2.pump()
        it2.lists.kick()
        it2.lists.step()
    assert L.ep.payloads == sent
    assert statuses(L.store) == ["paused", "todo", "todo"]


@pytest.mark.parametrize("how", HOW)
def test_lists_off_a_list_card_already_waiting_in_a_paused_queue_is_not_sent_by_resume(L, monkeypatch, how):
    """The list's first card is in the queue (its check before the merge could not run, so the queue paused); lists are
    then switched off and Resume pressed."""
    data = lst(n=3)
    L.all_rows(data)
    L.chk.before_ans = {"ok": False, "cant": True, "text": "couldn't check (no preview from Xano)"}
    L.approve(L.post_card(data), "t-list")
    assert L.store.meta("merge_queue_paused") and len(L.store.queue_ids()) == 1 and L.ep.payloads == []
    monkeypatch.setenv("MERGE_LISTS", "0")
    L.chk.before_ans = {"ok": True, "text": "before"}
    assert resume(L.it, L.slack, L.store, how) == "queue:resumed"
    assert L.ep.payloads == [], f"a merge from the list was sent with lists off: {L.ep.payloads}"


# --- 4. lists on: Resume still releases a stuck pair ---------------------------------------------------------------------
@pytest.mark.parametrize("how", HOW)
def test_lists_on_resume_releases_a_stuck_pair_and_it_is_merged(L, monkeypatch, how):
    old_list_with_a_paused_pair(L, monkeypatch)
    monkeypatch.setenv("MERGE_LISTS", "1")
    start, sent = len(L.slack.calls), len(L.ep.payloads)
    it2 = L.build(store=Store(L.store.path))
    assert resume(it2, L.slack, it2.store, how) == "list:released"
    it2.pump()
    it2.lists.step()
    assert L.ep.payloads[sent:] == ["V10", "V20", "V30"]
    assert statuses(it2.store) == ["merged"] * 3 and it2.store.meta(ml.RUN_KEY)["finished"]
    assert any("Picked the merge list up again (1 paused pair" in t for t in said(L.slack, start))


# --- 5. the finish line counts only what ran after the resume ------------------------------------------------------------
def finish_lines(slack, start=0):
    return [t for t in said(slack, start) if t.startswith("Merge queue finished")]


def paused_after_two(v):
    """4 approved: the first merges cleanly, the second fails its after-check, two stay queued."""
    v.chk.after_for[v.cards[1]["id"]] = FAIL
    for p in v.cards[:4]:
        v.approve(p)
    v.finish()
    v.it.pump()
    assert v.store.meta("merge_queue_paused") and len(v.store.queue_ids()) == 2 and not finish_lines(v.slack)


@pytest.mark.parametrize("how", HOW)
def test_the_finish_line_after_a_resume_leaves_out_what_ran_before_the_pause(v, how):
    paused_after_two(v)
    start = len(v.slack.calls)
    resume(v.it, v.slack, v.store, how)
    assert finish_lines(v.slack, start) == ["Merge queue finished: 2 merged."]


def test_the_finish_line_after_two_pauses_counts_only_since_the_last_resume(v):
    paused_after_two(v)
    v.chk.after_for[v.cards[2]["id"]] = FAIL
    resume(v.it, v.slack, v.store, "button")
    assert v.store.meta("merge_queue_paused") and len(v.store.queue_ids()) == 1
    start = len(v.slack.calls)
    resume(v.it, v.slack, v.store, "button")
    assert finish_lines(v.slack, start) == ["Merge queue finished: 1 merged."]


def test_resume_with_nothing_left_to_run_does_not_report_the_old_merges(v):
    v.chk.after_for[v.cards[1]["id"]] = FAIL
    v.approve(v.cards[0])
    v.approve(v.cards[1])
    v.finish()
    v.it.pump()
    assert v.store.meta("merge_queue_paused") and v.store.queue_ids() == []
    start = len(v.slack.calls)
    resume(v.it, v.slack, v.store, "button")
    v.it.pump()
    assert finish_lines(v.slack, start) == []


def test_the_finish_line_of_a_later_run_is_not_affected(v):
    paused_after_two(v)
    resume(v.it, v.slack, v.store, "button")
    start = len(v.slack.calls)
    v.store._data["proposals"][v.running["id"]]["status"] = "applying"
    v.approve(v.cards[4])
    v.finish()
    v.it.pump()
    assert finish_lines(v.slack, start) == ["Merge queue finished: 1 merged."]
