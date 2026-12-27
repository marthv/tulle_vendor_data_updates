"""The free-question trial (owner 2026-12-27): off by default; 3 per account without Forever, then today's lock."""
import datetime as dt
import time

import pytest
from fastapi import HTTPException

import app
import assistant_access
import config
import free_trial
import xano

PAST, FUTURE = "2020-01-01T00:00:00Z", "2099-01-01T00:00:00Z"
FREE = {"id": 501}
LAPSED = {"id": 502, "date_until_access": PAST}
SHORT = {"id": 503, "date_until_access": FUTURE}
FOREVER = {"id": 504, "forever_access_purchased": True}


@pytest.fixture
def rows(monkeypatch):
    store = []
    free_trial.reset()
    assistant_access.clear_cache()
    monkeypatch.setattr(config, "ASSISTANT_FREE_QUESTIONS", 3)
    monkeypatch.setattr(config, "ASSISTANT_FREE_QUESTIONS_PCT", 100)   # the split has its own tests below
    monkeypatch.setattr(config, "ASSISTANT_MEMBERS_ONLY", True)
    monkeypatch.setattr(config, "ASSISTANT_FOREVER_ONLY", True)
    monkeypatch.setattr(config, "ASSISTANT_FOREVER_ONLY_FROM", "2026-12-14T00:00:00Z")
    monkeypatch.setattr(assistant_access, "_log", lambda u: [(dt.datetime(2026, 12, 20, tzinfo=dt.timezone.utc), "4 weeks")])
    monkeypatch.setattr(xano, "user_usage", lambda uid: [r for r in store if r["user_id"] == uid])
    monkeypatch.setattr(xano, "log_usage", lambda r: store.append(dict(r, created_at=int(time.time() * 1000))))
    monkeypatch.setattr(xano, "spend_today", lambda: (0, 0))
    monkeypatch.setattr(xano, "mp_track", lambda *a: None)
    return store


def ask(user, text="a venue near Austin", status="ok", **extra):
    with free_trial.question(user, text) as t:
        if t is None:
            return None
        base = app._gate("refine", user, 0)[5]
        row = dict(base, status=status, **extra)
        free_trial.record(row)
        xano.log_usage(row)
        return app._counters("refine", False, [], True, True, False)


def locked(user):
    with pytest.raises(HTTPException) as e:
        ask(user)
    return e.value


def test_off_by_default_changes_nothing(rows, monkeypatch):
    monkeypatch.setattr(config, "ASSISTANT_FREE_QUESTIONS", 0)
    assert ask(FREE) is None and free_trial.status_override(FREE) == {} and not free_trial.covered(FREE)
    assert app._assistant_refuse(FREE, "refine")["reason"] == assistant_access.MEMBERS_ONLY


@pytest.mark.parametrize("user", [FREE, LAPSED, SHORT])
def test_three_then_todays_lock_with_its_own_reason(rows, user):
    assert [ask(user)["questions_left"] for _ in range(3)] == [2, 1, 0]
    e = locked(user)
    assert e.status_code == 402 and e.detail["reason"] == "assistant_free_used" and e.detail["assistant_locked"]
    free_trial.reset()                      # a restart or another device: the rows still count
    assert locked(user).status_code == 402


def test_forever_and_vendor_untouched(rows):
    assert ask(FOREVER) is None and ask({"id": 9, "Wedding_Vendor": True}) is None


def test_old_errors_clarifications_do_not_count_and_auto_is_capped(rows):
    rows.extend({"user_id": 501, "kind": "refine", "status": "ok"} for _ in range(20))
    ask(FREE, status="error")
    ask(FREE, tools="lookup:not_found")
    auto = "I updated my wedding details (guests 90). Refresh my picks with the new details."
    for _ in range(3):
        assert ask(FREE, auto)["questions_left"] == 3
    assert ask(FREE, auto)["questions_left"] == 2       # the 4th one counts


def test_third_and_fourth_at_once_only_one_answers(rows):
    ask(FREE), ask(FREE)
    with free_trial.question(FREE, "third") as t:
        assert t
        with pytest.raises(HTTPException) as e:
            with free_trial.question(FREE, "fourth"):
                pass
        assert e.value.status_code == 409
    assert ask(FREE)["questions_left"] == 0              # the held one failed: the slot came back


def test_prices_follow_what_the_account_already_sees(rows):
    with free_trial.question(FREE, "x"):
        assert app._detail(False, False) == "free"
    with free_trial.question(SHORT, "x"):
        assert app._detail(False, True) == "light"


def test_status_not_locked_while_questions_remain(rows):
    s = free_trial.status_override(FREE)
    assert s["assistant_locked"] is False and s["paywall"] is False and s["questions_left"] == 3
    ask(FREE), ask(FREE), ask(FREE)
    assert free_trial.status_override(FREE) == {"free_q_arm": "free3", "free_trial": {"left": 0, "limit": 3}}


def test_spend_cap_and_unreadable_count(rows, monkeypatch):
    monkeypatch.setattr(xano, "spend_today", lambda: (0, config.FREE_DAILY_USD))
    assert locked(FREE).status_code == 503
    monkeypatch.setattr(xano, "user_usage", lambda uid: (_ for _ in ()).throw(RuntimeError("down")))
    assert ask(FREE) is None                             # no free question: today's refusal applies


def test_the_routes(rows, monkeypatch):
    from fastapi.testclient import TestClient

    def fake_refine(token, user, body, background, tracker):
        base = app._gate("refine", user, 0)[5]          # the real gate, inside the real route
        app._submit_usage(dict(base, status="ok"))
        return {"text": "ok", **app._counters("refine", False, [], True, True, False)}
    monkeypatch.setattr(app, "_auth", lambda a: ("t", FREE))
    monkeypatch.setattr(app, "_refine", fake_refine)
    monkeypatch.setattr(app, "_submit_usage", lambda r: (free_trial.record(r), xano.log_usage(r)))
    monkeypatch.setattr(app.sheet_log, "event", lambda *a, **k: None)
    c = TestClient(app.app)
    got = [c.post("/rec/refine", json={"message": "q", "messages": []}) for _ in range(4)]
    assert [r.status_code for r in got] == [200, 200, 200, 402]
    assert got[3].json()["detail"]["reason"] == "assistant_free_used"
    assert c.post("/rec/tool", json={"tool": "estimate_cost"}).json()["assistant_locked"]      # used up: today's card
    free_trial.reset(), rows.clear()
    r = c.post("/rec/tool", json={"tool": "estimate_cost"}).json()
    assert r["widgets"] == [] and "assistant_locked" not in r
    monkeypatch.setattr(config, "ASSISTANT_FREE_QUESTIONS", 0)
    assert c.post("/rec/refine", json={"message": "q", "messages": []}).status_code == 402
    assert c.post("/rec/tool", json={"tool": "estimate_cost"}).json()["assistant_locked"]


def test_the_split_is_stable_and_near_half(monkeypatch):
    monkeypatch.setattr(config, "ASSISTANT_FREE_QUESTIONS_PCT", 50)
    ids = range(500_000, 502_000)          # made-up ids
    halves = [free_trial.split(i) for i in ids]
    assert halves == [free_trial.split(i) for i in ids]
    assert 920 <= halves.count(free_trial.ARM_TEST) <= 1080


def test_the_holdout_keeps_todays_lock_and_is_tagged(rows, monkeypatch):
    user = dict(FREE)
    monkeypatch.setattr(config, "ASSISTANT_FREE_QUESTIONS_PCT", 0)      # everyone is the comparison half
    assert free_trial.eligible(user) is None
    assert free_trial.status_override(user) == {"free_q_arm": "holdout"}
    assert free_trial.arm_of(user["id"]) == "holdout"


# ---- 2026-12-27 independent check: no fourth counted answer, no more than 3 uncounted, nothing lost on a restart

AUTO = "I updated my wedding details (guests 90). Refresh my picks with the new details."


def together(user, n, text="a venue", waived=False, finish=True):
    """n questions admitted before any of them finishes; their rows are saved only after all have recorded (slow saves).
    Returns (tickets let in, pending rows)."""
    opened, pending, ticks = [], [], []
    for _ in range(n):
        cm = free_trial.question(user, text)
        try:
            t = cm.__enter__()
        except HTTPException:
            continue
        opened.append(cm)
        ticks.append(t)
        kind = free_trial.row_kind(waived)
        pending.append((t, {"user_id": user["id"], "kind": kind, "status": "ok"}))
    for (t, row), cm in zip(pending, opened):
        token = free_trial._TICKET.set(t)
        free_trial.record(row)
        free_trial._TICKET.reset(token)
    if finish:
        for cm in reversed(opened):
            cm.__exit__(None, None, None)
    return ticks, [r for _, r in pending]


@pytest.mark.parametrize("n", [2, 3])
def test_answers_finishing_together_with_slow_saves_each_count(rows, n):
    ticks, _ = together(FREE, n)                    # rows never reach the store
    assert len(ticks) == n
    more = 0
    while True:
        try:
            got, _ = together(FREE, 1)
        except HTTPException:
            break
        if not got:
            break
        more += 1
        assert more <= 3
    assert n + more == 3


def test_uncounted_places_are_held_when_sent_together(rows):
    for _ in range(2):
        assert ask(FREE, AUTO)["questions_left"] == 3
    ticks, sent = together(FREE, 3, AUTO)
    assert [r["kind"] for r in sent].count(free_trial.AUTO_KIND) == 1


def test_profile_answers_share_the_uncounted_cap(rows):
    kinds = []
    for _ in range(6):
        try:
            _, sent = together(FREE, 1, "Near Marlow", waived=True)
        except HTTPException:
            break
        rows.extend(sent)
        kinds += [r["kind"] for r in sent]
    assert kinds == [free_trial.AUTO_KIND] * 3 + [free_trial.KIND] * 3
    assert locked(FREE).status_code == 402
    free_trial.reset()
    assert locked(FREE).status_code == 402


def test_a_failed_uncounted_question_gives_its_place_back(rows):
    for _ in range(5):
        ask(FREE, AUTO, status="error")
    for _ in range(3):
        assert ask(FREE, AUTO)["questions_left"] == 3


def _route_client(monkeypatch, user, seen_rows):
    from fastapi.testclient import TestClient

    def fake_refine(token, user, body, background, tracker):
        base = app._gate("refine", user, 0)[5]
        app._submit_usage(dict(base, status="ok"))
        seen_rows.append(len([r for r in xano.user_usage(user["id"]) if r.get("status") == "ok"]))
        return {"text": "ok"}
    monkeypatch.setattr(app, "_auth", lambda a: ("t", user))
    monkeypatch.setattr(app, "_refine", fake_refine)
    monkeypatch.setattr(app.sheet_log, "event", lambda *a, **k: None)
    return TestClient(app.app)


def test_the_row_is_saved_before_the_answer_so_a_crash_gives_nothing_back(rows, monkeypatch):
    saved = []
    c = _route_client(monkeypatch, FREE, saved)
    real = app._POOL.submit      # a crash: queued row writes never happen
    monkeypatch.setattr(app._POOL, "submit",
                        lambda fn, *a, **k: None if fn is xano.log_usage else real(fn, *a, **k))
    codes = []
    for _ in range(3):
        codes.append(c.post("/rec/refine", json={"message": "q", "messages": []}).status_code)
    free_trial.reset()                                                    # memory lost
    codes += [c.post("/rec/refine", json={"message": "q", "messages": []}).status_code for _ in range(3)]
    assert codes == [200, 200, 200, 402, 402, 402] and saved == [1, 2, 3]


def test_no_answer_when_the_row_cannot_be_saved(rows, monkeypatch):
    c = _route_client(monkeypatch, FREE, [])
    monkeypatch.setattr(xano, "log_usage", lambda r: (_ for _ in ()).throw(RuntimeError("down")))
    assert c.post("/rec/refine", json={"message": "q", "messages": []}).status_code == 502


def test_the_sign_up_question_is_one_of_the_three(rows, monkeypatch):
    from types import SimpleNamespace
    import inspect
    monkeypatch.setattr(config, "ONBOARDING", True)
    src = inspect.getsource(app._refine)
    assert "not free_trial.current(user) and _onboarding_free(user, body)" in src


def test_budget_claims_are_cut_from_a_trial_answer():
    text = ("Copper Lantern and Mill Barn are each over your budget. Both seat 120. "
            "Two were left out because their minimums look too high for your number. What is your budget?")
    assert free_trial.drop_budget_claims(text) == "Both seat 120. What is your budget?"


@pytest.mark.parametrize("claim", [
    "Those would be a stretch for your budget.", "Five were left out because of your budget.",
    "Both are out of your price range.", "It is more than you wanted to spend.", "Both exceed what you budgeted.",
])
def test_other_ways_of_saying_it_are_cut_too(claim):
    assert free_trial.drop_budget_claims("Both seat 120. " + claim) == "Both seat 120."


def test_show_3_more_gives_a_short_plan_light_cards(rows, monkeypatch):
    full = [{"vendor_id": i, "name": "Barn %d" % i, "venue_fee_range": [4000, 6000], "estimate_total": 32000,
             "estimate_label": "About $32,000 for 120 guests", "estimate_guests": 120, "food_minimum": 9000}
            for i in range(1, 4)]
    history = [{"role": "assistant", "text": "Here are picks.", "cards": [], "more_cards": full}]
    before = app._more_reply(history, True)
    assert "32,000" in str(before["cards"])                              # not a trial question: as today
    with free_trial.question(SHORT, "Show 3 more"):
        got = app._more_reply(history, True)
    # light cards: no exact figure of any kind (the wide band is what a short plan already sees on every light answer)
    assert not {"venue_fee_range", "food_minimum", "estimate_total", "estimate_label"} & set().union(*got["cards"])
    assert "32,000" not in str(got) and "$" not in got["text"]


def test_a_trial_search_has_no_budget_fit_and_no_budget_cut(rows, monkeypatch):
    """The real agent.run with a fake model and a fake search: the same search with and without a trial question."""
    import json
    import agent
    from test_free_mode import VENUES, _run_free
    import free_mode
    monkeypatch.setattr(config, "FREE_BUDGET_FIT", True)
    monkeypatch.setattr(free_mode, "budget_target", lambda *a, **k: 5000)      # the message is a budget question
    seen = {}

    def present(out):
        seen.update(json.loads(out["search_venues"]))
        return {"message": "Hall 1 and Hall 2 seat 250.", "vendor_ids": ["V1"], "reasons": ["Seats 250"], "chips": []}
    script = [("search_venues", {"states": ["New York"], "guests": 150}), ("present_recommendations", present)]

    def run(user):
        seen.clear()
        import copy
        import test_free_mode as fm
        monkeypatch.setattr(fm, "VENUES", [dict(v, food_minimum=90000 if v["vendor_id"] == "V3" else 0)
                                           for v in copy.deepcopy(VENUES)])
        _run_free(monkeypatch, script, user=user)
        return seen

    plain = run({"id": 7001, "FreeViewsRemaining": 2})
    assert plain.get("left_out_for_minimums") and any(v.get("budget_fit") for v in plain["venues"])
    with free_trial.question(FREE, "How much is a ballroom?") as t:
        assert t
        trial = run(FREE)
    assert not trial.get("left_out_for_minimums") and not any(v.get("budget_fit") for v in trial["venues"])
    assert "V3" in [v["vendor_id"] for v in trial["venues"]]


def test_events_carry_the_half_from_the_account_id_even_after_a_purchase_and_restart(monkeypatch):
    monkeypatch.setattr(config, "ASSISTANT_FREE_QUESTIONS", 3)
    monkeypatch.setattr(config, "ASSISTANT_FREE_QUESTIONS_PCT", 50)
    free_trial.reset()                                      # nothing remembered: a fresh process
    assert [free_trial.event_arm(i) for i in range(900, 940)] == [free_trial.split(i) for i in range(900, 940)]
    assert {free_trial.event_arm(i) for i in range(900, 940)} == {"free3", "holdout"}
    monkeypatch.setattr(config, "ASSISTANT_FREE_QUESTIONS", 0)
    assert free_trial.event_arm(900) == ""
