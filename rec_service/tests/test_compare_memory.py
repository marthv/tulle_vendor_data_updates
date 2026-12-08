"""REC_COMPARE_MEMORY (2026-12-08): a typed follow-up after Compare stays on the compared venues. No network, no model.

Prod 2026-12-08: a Compare ran with no chat_id (nothing saved), the next typed question started a NEW chat and answered
about other venues; and even in a saved chat the model read back only "Here are A and B side by side"."""
import pathlib
import re
import sys

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent))
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))

import pytest  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

import agent  # noqa: E402
import app  # noqa: E402
import compare  # noqa: E402
import config  # noqa: E402
import free_mode  # noqa: E402
import xano  # noqa: E402
from test_compare_picked import FakeXano, build  # noqa: E402

OPENING = "Here are Alpha and Beta side by side for 100 guests."
REAL_SPEND = compare.spend      # the fixture replaces compare.spend; one test wants the real daily allowance

# A money figure in any written form: $36,000 / 36,000 / 36000 / 36k / 36.5k. Years, guest counts and seat counts are allowed
# (a 4-digit year is not money; "100 guests" and "seats 300" have no comma and fewer than 4 digits).
MONEY = re.compile(r"\$|\b\d{1,3}(?:,\d{3})+\b|\b(?!(?:19|20)\d\d\b)\d{4,}\b|\b\d+(?:\.\d+)?\s?[kK]\b")


def money_in(text):
    return [m.group(0) for m in MONEY.finditer(text)]


@pytest.fixture
def env(monkeypatch):
    st = {"created": [], "added": [], "history": {}, "model_msgs": [], "model_kw": [], "access": True, "entitled": True,
          "create_fails": False, "replaced": []}
    fx = FakeXano()
    fx.cards["V4"] = {"vendor_id": "V4", "name": "Snap Two", "category": "Photography", "state": "New York"}
    for n in ("cached_vendor_card", "cached_venue_pricing", "cached_venue_details", "pdf_rows", "pdf_summary"):
        monkeypatch.setattr(xano, n, getattr(fx, n))
    monkeypatch.setattr(xano, "pi_entitled", lambda u: st["entitled"])

    def create_chat(uid, title):
        if st["create_fails"]:
            raise RuntimeError("xano down")
        st["created"].append(title)
        return {"id": 500 + len(st["created"]), "user_id": uid, "title": title}

    def add_message(chat_id, role, content, cards=None, chips=None):
        st["added"].append((chat_id, role, content, cards or [], chips or []))
        st["history"].setdefault(int(chat_id), []).append(
            xano.parse_message_row({"id": len(st["added"]), "role": role, "content": content, "cards": cards or [], "chips": chips or []}))

    def run(token, user, access, messages, **kw):
        st["model_msgs"].append([dict(m) for m in messages])
        st["model_kw"].append(kw)
        return ({"text": "ok", "cards": [], "more_cards": [], "chips": []},
                {"model": "m", "input_tokens": 1, "cache_read_tokens": 0, "cache_write_tokens": 0,
                 "output_tokens": 1, "tool_calls": 0, "latency_ms": 1})

    monkeypatch.setattr(app, "_auth", lambda a: ("tok", {"id": 7, "Wedding_Guest_Count": 100}))
    monkeypatch.setattr(agent, "run", run)
    monkeypatch.setattr(app, "_memory_row", lambda uid: {})
    monkeypatch.setattr(xano, "create_chat", create_chat)
    monkeypatch.setattr(xano, "replace_compare_widget", lambda cid, w, text=None, match_ids=None: st["replaced"].append((cid, w, text, match_ids)) or True)
    monkeypatch.setattr(xano, "list_chats", lambda uid: [])
    monkeypatch.setattr(xano, "get_chat", lambda uid, cid: {"id": cid, "title": "t"})
    monkeypatch.setattr(xano, "get_messages", lambda cid: [dict(t) for t in st["history"].get(int(cid), [])])
    monkeypatch.setattr(xano, "add_message", add_message)
    monkeypatch.setattr(xano, "touch_chat", lambda c: None)
    monkeypatch.setattr(xano, "log_usage", lambda row: None)
    monkeypatch.setattr(xano, "user_usage", lambda uid: [])
    monkeypatch.setattr(xano, "spend_today", lambda: (0.0, 0.0))
    monkeypatch.setattr(xano, "has_forever", lambda u: True)
    monkeypatch.setattr(xano, "beta_member", lambda u: st["access"])
    monkeypatch.setattr(xano, "has_paid_access", lambda u: st["access"])
    monkeypatch.setattr(xano, "mp_track", lambda *a, **k: None)
    monkeypatch.setattr(xano, "today", lambda: "2026-12-08")
    monkeypatch.setattr(app, "_feedback_given", lambda uid: True)
    monkeypatch.setattr(config, "KILL_SWITCH", False)
    monkeypatch.setattr(compare, "arm", lambda uid: "compare")
    monkeypatch.setattr(compare, "spend", lambda uid, ids: True)
    app._RECENT_TOOL_CHAT.clear()
    app._TOOL_CHATS_DAY.clear()
    app._USED_CHATS.clear()
    return st


def tap(ids=("V1", "V2"), chat_id=0, guests=None, start=True, replace=False):
    args = {"vendor_ids": list(ids)}
    if guests:
        args["guests"] = guests
    body = {"tool": "compare_picked", "args": args, "chat_id": chat_id, "start_chat": start}
    if replace:
        body["replace_compare"] = True
    return TestClient(app.app).post("/rec/tool", json=body)


# ---------------------------------------------------------------- flag OFF = today

def test_off_compare_with_no_chat_saves_nothing_and_returns_no_chat_id(env, monkeypatch):
    monkeypatch.setattr(config, "COMPARE_MEMORY", False)
    r = tap()
    assert r.status_code == 200, r.text
    assert r.json()["chat_id"] is None and env["created"] == [] and env["added"] == []


def test_off_model_reads_only_the_summary_line_and_prompt_is_unchanged(env, monkeypatch):
    monkeypatch.setattr(config, "COMPARE_MEMORY", False)
    w = build(FakeXano())
    turn = {"role": "assistant", "text": OPENING, "cards": [], "chips": [], "widgets": [w]}
    assert app._turn_for_model(turn) == {"role": "assistant", "content": OPENING}
    msgs, kw = app._model_inputs([{"role": "user", "text": "Compare these venues", "cards": []}, turn], "what about a Friday", {"id": 7})
    assert msgs[1] == {"role": "assistant", "content": OPENING} and kw["prior_vendor_ids"] == []
    assert "COMPARED VENUES" not in agent.system_prompt()


def test_off_with_a_chat_id_still_saves_in_that_chat(env, monkeypatch):
    monkeypatch.setattr(config, "COMPARE_MEMORY", False)
    r = tap(chat_id=77)
    assert r.json()["chat_id"] == 77 and env["created"] == []
    assert [a[1] for a in env["added"]] == ["user", "assistant"] and all(a[0] == 77 for a in env["added"])


# ---------------------------------------------------------------- flag ON

def test_on_compare_with_no_chat_starts_a_chat_and_stores_both_turns(env, monkeypatch):
    monkeypatch.setattr(config, "COMPARE_MEMORY", True)
    r = tap()
    assert r.status_code == 200, r.text
    assert r.json()["chat_id"] == 501 and env["created"] == ["Compare these venues"]
    assert [(a[0], a[1], a[2]) for a in env["added"]][0] == (501, "user", "Compare these venues")
    assert env["added"][1][1] == "assistant" and env["added"][1][3][0]["meta"] == "widget"
    assert len(env["added"]) == 2


def test_on_without_start_chat_nothing_is_created(env, monkeypatch):
    # the page's in-place what-if and the typed "X vs Y" extra send chat_id 0 on purpose: no stray chat
    monkeypatch.setattr(config, "COMPARE_MEMORY", True)
    r = tap(start=False)
    assert r.status_code == 200 and r.json()["chat_id"] is None and env["created"] == [] and env["added"] == []


def test_on_follow_up_with_that_chat_id_gives_the_model_both_vendors_and_the_figures(env, monkeypatch):
    monkeypatch.setattr(config, "COMPARE_MEMORY", True)
    cid = tap().json()["chat_id"]
    r = TestClient(app.app).post("/rec/refine", json={"chat_id": cid, "message": "what about a Friday"})
    assert r.status_code == 200, r.text
    sent = env["model_msgs"][-1]
    blob = "\n".join(m["content"] for m in sent)
    assert "Alpha (V1)" in blob and "Beta (V2)" in blob and "Vendors shown: Alpha (V1); Beta (V2)" in blob
    assert "for 100 guests" in blob and "$" in blob and "this venue's PDF" in blob and "estimate" in blob
    assert sent[-1] == {"role": "user", "content": "what about a Friday"}
    assert set(env["model_kw"][-1]["prior_vendor_ids"]) == {"V1", "V2"}      # venue_details / estimate_cost accept them
    assert env["created"] == ["Compare these venues"]                  # the follow-up did not start another chat


def test_on_refine_with_no_chat_id_right_after_still_starts_a_new_conversation(env, monkeypatch):
    monkeypatch.setattr(config, "COMPARE_MEMORY", True)
    tap()
    r = TestClient(app.app).post("/rec/refine", json={"message": "what about a Friday"})
    assert r.status_code == 200 and r.json()["chat_id"] == 502          # designed behaviour (2026-11-07) is unchanged
    assert env["created"] == ["Compare these venues", "What about a Friday"]
    assert not any("Alpha" in m["content"] for m in env["model_msgs"][-1])


def test_on_double_tap_makes_one_chat_and_stores_the_turns_once(env, monkeypatch):
    monkeypatch.setattr(config, "COMPARE_MEMORY", True)
    a, b = tap().json()["chat_id"], tap().json()["chat_id"]
    assert a == b == 501 and env["created"] == ["Compare these venues"] and len(env["added"]) == 2


def test_on_other_venues_or_a_used_chat_get_their_own_chat(env, monkeypatch):
    monkeypatch.setattr(config, "COMPARE_MEMORY", True)
    a = tap().json()["chat_id"]
    TestClient(app.app).post("/rec/refine", json={"chat_id": a, "message": "hello"})     # the chat is now in use
    assert tap().json()["chat_id"] == 502


def test_on_a_xano_failure_degrades_to_todays_response(env, monkeypatch):
    monkeypatch.setattr(config, "COMPARE_MEMORY", True)
    env["create_fails"] = True
    r = tap()
    assert r.status_code == 200 and r.json()["chat_id"] is None and env["added"] == []


def test_on_the_picker_step_creates_no_chat(env, monkeypatch):
    monkeypatch.setattr(config, "COMPARE_MEMORY", True)
    monkeypatch.setattr(config, "COMPARE_ASK", True, raising=False)
    r = TestClient(app.app).post("/rec/tool", json={"tool": "compare_venues", "args": {}, "chat_id": 0})
    assert env["created"] == [] and (r.status_code != 200 or r.json()["chat_id"] is None)


# ---------------------------------------------------------------- free couples never see a paid price

def test_free_couple_block_has_no_paid_price(env, monkeypatch):
    monkeypatch.setattr(config, "COMPARE_MEMORY", True)
    env["access"] = env["entitled"] = False
    cid = tap().json()["chat_id"]
    msgs, kw = app._model_inputs(xano.get_messages(cid), "which is cheaper", {"id": 7})   # what the free couple's next turn sends
    blob = "\n".join(m["content"] for m in msgs)
    assert "Alpha (V1)" in blob and "Beta (V2)" in blob and not money_in(blob), money_in(blob)
    assert "Exact prices are in each pricing PDF" in blob


def test_stored_full_widget_read_by_a_couple_who_lapsed_is_words_only(env, monkeypatch):
    monkeypatch.setattr(config, "COMPARE_MEMORY", True)
    w = build(FakeXano())                       # level full, with prices
    assert w["level"] == "full" and money_in(compare.model_block(w, full_ok=True))
    assert not money_in(compare.model_block(w))    # default = locked
    env["access"] = False
    hist = [{"role": "user", "text": "Compare these venues", "cards": []},
            {"role": "assistant", "text": OPENING, "cards": [], "chips": [], "widgets": [w]}]
    msgs, kw = app._model_inputs(hist, "which is cheaper", {"id": 7})
    blob = "\n".join(m["content"] for m in msgs)
    assert not money_in(blob) and "Alpha (V1)" in blob and kw["prior_vendor_ids"] == ["V1", "V2"]
    env["access"] = True                        # a plan without ep230 entitlement: words too
    env["entitled"] = False
    assert not money_in("\n".join(m["content"] for m in app._model_inputs(hist, "q", {"id": 7})[0]))
    env["entitled"] = True
    assert money_in("\n".join(m["content"] for m in app._model_inputs(hist, "q", {"id": 7})[0]))


def test_block_over_a_free_mode_widget_has_no_digit_price():
    w = free_mode.widget(build(FakeXano()))
    blk = compare.model_block(w, full_ok=True)      # even if a caller claims full: the stored widget has no prices
    assert not money_in(blk), money_in(blk)


# ---------------------------------------------------------------- shape, size, other categories

def test_sample_block_is_short_and_factual():
    blk = compare.model_block(build(FakeXano()), full_ok=True)
    print(blk)
    assert blk.startswith("[Compared side by side for 100 guests") and blk.endswith("]")
    assert len(blk) < 900 and "Alpha (V1)" in blk and "total $" in blk
    assert not re.search(r"cheaper|better|best|good|bad", blk, re.I)      # facts, never a verdict


def test_a_non_venue_compare_does_not_crash_and_carries_no_price(env, monkeypatch):
    monkeypatch.setattr(config, "COMPARE_MEMORY", True)
    monkeypatch.setattr(config, "COMPARE_ANY_CATEGORY", True)
    r = tap(ids=("V3", "V4"))
    assert r.status_code == 200, r.text
    cid = r.json()["chat_id"]
    assert cid == 501 and env["created"] == ["Compare these"]
    TestClient(app.app).post("/rec/refine", json={"chat_id": cid, "message": "tell me more"})
    blob = "\n".join(m["content"] for m in env["model_msgs"][-1])
    assert "Photo Co (V3)" in blob and "Snap Two (V4)" in blob and not money_in(blob) and "guests" not in blob


def test_block_ignores_other_widgets_and_junk():
    assert compare.model_block(None) == "" and compare.model_block({"type": "venue_estimate"}) == ""
    assert compare.model_block({"type": compare.TYPE, "venues": [{"name": "no id"}]}) == ""
    assert compare.vendor_ids_of({"type": "x"}) == [] and compare.vendor_ids_of(None) == []


def test_prompt_line_only_when_on(monkeypatch):
    base = agent.system_prompt()
    monkeypatch.setattr(config, "COMPARE_MEMORY", True)
    on = agent.system_prompt()
    assert on.startswith(base) and "COMPARED VENUES" in on and "COMPARED VENUES" not in base


# ================================================================ QA fixes (2026-12-08)

# ---- S3: any failure of the chat create falls back to today's response; slow Xano is cut short; the allowance is not charged twice

@pytest.mark.parametrize("bad", [None, {}, {"id": None}, {"id": 0}, "ok", []])
def test_s3_a_create_that_returns_no_id_falls_back_to_todays_response(env, monkeypatch, bad):
    monkeypatch.setattr(config, "COMPARE_MEMORY", True)
    monkeypatch.setattr(xano, "create_chat", lambda uid, title: bad)
    r = TestClient(app.app, raise_server_exceptions=False).post(
        "/rec/tool", json={"tool": "compare_picked", "args": {"vendor_ids": ["V1", "V2"]}, "chat_id": 0, "start_chat": True})
    assert r.status_code == 200, r.text
    j = r.json()
    assert j["chat_id"] is None and j["widgets"][0]["type"] == compare.TYPE and env["added"] == []


def test_s3_a_raise_or_timeout_falls_back_and_uses_a_short_timeout(env, monkeypatch):
    monkeypatch.setattr(config, "COMPARE_MEMORY", True)
    seen = []

    def slow(uid, title):
        seen.append(xano.TIMEOUT_OVERRIDE.get())
        raise TimeoutError("read timed out")
    monkeypatch.setattr(xano, "create_chat", slow)
    r = tap()
    assert r.status_code == 200 and r.json()["chat_id"] is None and env["added"] == []
    assert seen == [config.COMPARE_CHAT_TIMEOUT_S] and config.COMPARE_CHAT_TIMEOUT_S <= 5
    assert xano.TIMEOUT_OVERRIDE.get() is None          # the short timeout does not leak into other Xano calls


def test_s3_the_short_timeout_reaches_the_http_call(monkeypatch):
    got = {}

    class R:
        ok, text = True, "{}"
        def json(self): return {}

    class H:
        def request(self, method, url, timeout=None, **kw):
            got["t"] = timeout
            return R()
    monkeypatch.setattr(xano, "_http", lambda: H())
    monkeypatch.setattr(config, "XANO_METADATA_TOKEN", "x")
    xano._meta("GET", "/x")
    assert got["t"] == xano.TIMEOUT
    tok = xano.TIMEOUT_OVERRIDE.set(4)
    try:
        xano._meta("GET", "/x")
    finally:
        xano.TIMEOUT_OVERRIDE.reset(tok)
    assert got["t"] == 4


def test_s3_the_daily_compare_allowance_is_charged_once_and_not_lost_by_the_fallback(env, monkeypatch):
    monkeypatch.setattr(config, "COMPARE_MEMORY", True)
    env["create_fails"] = True
    calls = []
    real = REAL_SPEND
    monkeypatch.setattr(compare, "spend", lambda uid, ids: calls.append(list(ids)) or real(uid, ids))
    compare._USED.clear()
    assert tap().status_code == 200 and len(calls) == 1          # one charge per request, none from the fallback
    assert compare._USED[7][1] == {"V1", "V2"}                   # and it stays charged: the Compare did run
    assert tap(guests=120).status_code == 200                    # a second try is the same venues: still free
    assert compare._USED[7][1] == {"V1", "V2"}


# ---- S2: no unlimited chats

def test_s2_same_venues_with_other_guest_counts_are_one_chat_and_the_stored_figures_follow(env, monkeypatch):
    monkeypatch.setattr(config, "COMPARE_MEMORY", True)
    ids = [tap(guests=g).json()["chat_id"] for g in range(50, 70)]
    assert set(ids) == {501} and env["created"] == ["Compare these venues"] and len(env["added"]) == 2
    assert len(env["replaced"]) == 19 and all(r[0] == 501 for r in env["replaced"])     # each later tap refreshes the stored widget
    assert env["replaced"][-1][1]["guests"] == 69


def test_s2_daily_ceiling_per_couple_past_it_compare_still_works_with_no_chat(env, monkeypatch):
    monkeypatch.setattr(config, "COMPARE_MEMORY", True)
    monkeypatch.setattr(config, "COMPARE_CHATS_PER_DAY", 3)
    got = []
    for _ in range(6):
        r = tap()
        assert r.status_code == 200 and r.json()["widgets"][0]["type"] == compare.TYPE
        got.append(r.json()["chat_id"])
        if got[-1]:
            app._USED_CHATS.add(got[-1])         # the couple wrote in it: the next Compare is a new chat
    assert got == [501, 502, 503, None, None, None] and len(env["created"]) == 3


def test_s2_the_ceiling_is_per_couple_and_per_day(env, monkeypatch):
    monkeypatch.setattr(config, "COMPARE_MEMORY", True)
    monkeypatch.setattr(config, "COMPARE_CHATS_PER_DAY", 1)
    first = tap().json()["chat_id"]
    app._USED_CHATS.add(first)
    assert tap().json()["chat_id"] is None
    app._TOOL_CHATS_DAY[7] = ("2000-01-01", 99)                        # yesterday's count does not carry over
    assert tap().json()["chat_id"] is not None
    monkeypatch.setattr(app, "_auth", lambda a: ("tok", {"id": 8, "Wedding_Guest_Count": 100}))
    assert tap().json()["chat_id"] is not None                          # another couple has their own allowance


# ---- S4: the block carries what the card shows

def _venue(vid, name, cg, at_min=False, lines=None):
    return {"vendor_id": vid, "name": name, "place": "Brooklyn, NY", "seats": 200,
            "cost": {"total": 55500, "guests": cg, "at_minimum": at_min, "lines": lines or []}, "words": []}


def _widget(*venues, guests=100):
    return {"type": compare.TYPE, "level": "full", "guests": guests, "venues": list(venues), "differences": []}


def test_s4_block_says_when_a_venue_is_priced_at_its_own_minimum_or_at_another_guest_count():
    w = _widget(_venue("V1", "Alpha", 100), _venue("V2", "Beta", 175, at_min=True), _venue("V3", "Gamma", 120))
    blk = compare.model_block(w, full_ok=True)
    lines = {l.split(" (")[0]: l for l in blk.splitlines() if l.startswith("- ")}
    assert "priced at its 175-guest minimum, not the 100 guests above" in lines["- Beta"]
    assert "priced for 120 guests, not the 100 guests above" in lines["- Gamma"]
    assert "priced at" not in lines["- Alpha"] and "priced for" not in lines["- Alpha"]


def test_s4_block_says_a_food_floor_is_a_minimum_only():
    food = {"label": "Food and drink", "amount": 26250, "source": "pdf", "minimum_applies": True, "minimum_only": True}
    svc = {"label": "Service charge", "amount": 5000, "source": "pdf", "pct": 22}
    blk = compare.model_block(_widget(_venue("V2", "Beta", 100, lines=[food, svc])), full_ok=True)
    assert "this is the venue's minimum only, the real bill may be higher" in blk and "Service charge at 22% $5,000" in blk
    both = dict(food, minimum_only=False)
    assert "the venue's minimum applies" in compare.model_block(_widget(_venue("V2", "Beta", 100, lines=[both])), full_ok=True)


def test_s4_the_words_only_block_has_its_full_stop_and_no_money():
    blk = compare.model_block(_widget(dict(_venue("V1", "Alpha", 100), seats=300)), full_ok=False)
    assert "seats 300. Exact prices are in each pricing PDF." in blk and not money_in(blk)


# ---- S5: a malformed stored widget never fails the follow-up

def test_s5_a_non_dict_venue_in_a_stored_widget_gives_an_empty_block_logs_and_the_follow_up_works(env, monkeypatch, capsys):
    monkeypatch.setattr(config, "COMPARE_MEMORY", True)
    bad = {"type": compare.TYPE, "level": "full", "venues": ["junk", {"vendor_id": "V1", "name": "A"}]}
    assert compare.model_block(bad, full_ok=False) == ""        # a words-only reader re-locks the row, and lock() trips on the junk venue
    assert "model_block skipped" in capsys.readouterr().out
    cid = 321
    env["history"][cid] = [xano.parse_message_row({"id": 1, "role": "user", "content": "Compare these venues", "cards": []}),
                           xano.parse_message_row({"id": 2, "role": "assistant", "content": OPENING, "chips": [],
                                                   "cards": [{"meta": "widget", "widget": bad}]})]
    r = TestClient(app.app).post("/rec/refine", json={"chat_id": cid, "message": "what about a Friday"})
    assert r.status_code == 200, r.text


# ---- S6: the money check itself can fail

@pytest.mark.parametrize("txt", ["total $36,000", "total 36,000 before tax", "total 36000", "about 36k", "36.5K all in", "$ 5"])
def test_s6_money_pattern_catches_every_form(txt):
    assert money_in(txt), txt


@pytest.mark.parametrize("txt", ["for 100 guests", "seats 300", "175-guest minimum", "year 2026", "built in 1998", "V1 (V2)", "200 seats"])
def test_s6_money_pattern_allows_years_guests_and_seats(txt):
    assert not money_in(txt), txt


# ---- prompt: say plainly when no tool gives a figure

def test_prompt_clause_for_a_figure_nobody_has_and_the_flag_off_prompt_is_unchanged(monkeypatch):
    base = agent.system_prompt()
    monkeypatch.setattr(config, "COMPARE_MEMORY", True)
    on = agent.system_prompt()
    assert "COMPARED VENUES" in on and "never make one up" in on and "a Friday" in on
    assert "never make one up" not in base and "COMPARED VENUES" not in base


# ---- S1 (decision, see NOTES_FOR_OWNER.md): compared venues are looked-up-able AND counted as already shown

def test_s1_compared_ids_are_in_prior_vendor_ids_for_lookups_and_for_leaving_them_out_of_new_searches(env, monkeypatch):
    monkeypatch.setattr(config, "COMPARE_MEMORY", True)
    cid = tap().json()["chat_id"]
    _msgs, kw = app._model_inputs(xano.get_messages(cid), "show me others like these", {"id": 7})
    assert set(kw["prior_vendor_ids"]) == {"V1", "V2"}


# ---- C2: a what-if on a saved Compare replaces the stored widget in place

def test_c2_a_rerun_with_the_chat_id_replaces_the_widget_and_adds_no_turn_or_chat(env, monkeypatch):
    monkeypatch.setattr(config, "COMPARE_MEMORY", True)
    cid = tap().json()["chat_id"]
    n_added, n_created = len(env["added"]), len(env["created"])
    r = tap(chat_id=cid, guests=150, start=False, replace=True)
    assert r.status_code == 200 and r.json()["chat_id"] == cid and r.json()["widgets"][0]["guests"] == 150
    assert len(env["added"]) == n_added and len(env["created"]) == n_created
    assert [(c, w["guests"]) for c, w, _t, _m in env["replaced"]] == [(cid, 150)]
    assert env["replaced"][0][2]                                   # the summary text follows the new figures


def test_c2_a_rerun_that_changed_the_venues_names_the_compare_it_replaces(env, monkeypatch):
    monkeypatch.setattr(config, "COMPARE_MEMORY", True)
    r = TestClient(app.app).post("/rec/tool", json={"tool": "compare_picked", "args": {"vendor_ids": ["V1", "V2"]}, "chat_id": 77,
                                                    "replace_compare": True, "replaces": ["V1", "V6"]})
    assert r.status_code == 200 and env["added"] == [] and env["replaced"][0][3] == ["V1", "V6"]


def test_c2_store_matches_the_old_venue_set_when_given(monkeypatch):
    w = _widget(_venue("V1", "a", 100), _venue("V6", "b", 100))
    rows = [{"id": 1, "chat_id": 9, "role": "assistant", "content": "x", "created_at": 1, "chips": [], "cards": [{"meta": "widget", "widget": w}]}]
    puts = []
    monkeypatch.setattr(xano, "_search_all", lambda t, s: [dict(r) for r in rows])
    monkeypatch.setattr(xano, "_put_full", lambda t, r, ch: puts.append(ch))
    new = _widget(_venue("V1", "a", 100), _venue("V2", "c", 100))
    assert xano.replace_compare_widget(9, new, None) is False                       # no stored V1+V2: nothing is touched
    assert xano.replace_compare_widget(9, new, None, ["V6", "V1"]) is True          # swapped a venue: replaces the V1+V6 one
    assert [v["vendor_id"] for v in puts[0]["cards"][0]["widget"]["venues"]] == ["V1", "V2"]


def test_c2_without_the_flag_the_rerun_is_todays_behaviour(env, monkeypatch):
    monkeypatch.setattr(config, "COMPARE_MEMORY", False)
    tap(chat_id=77, guests=150, start=False, replace=True)
    assert [a[1] for a in env["added"]] == ["user", "assistant"] and env["replaced"] == []


def test_c2_a_failed_swap_never_fails_the_rerun(env, monkeypatch):
    monkeypatch.setattr(config, "COMPARE_MEMORY", True)

    def boom(*a):
        raise RuntimeError("xano down")
    monkeypatch.setattr(xano, "replace_compare_widget", boom)
    assert tap(chat_id=77, guests=150, start=False, replace=True).status_code == 200


def test_c2_store_swaps_only_the_newest_widget_for_the_same_venues_in_place(monkeypatch):
    def row(i, ids, g):
        w = _widget(*[_venue(v, v, 100) for v in ids], guests=g)
        return {"id": i, "chat_id": 9, "role": "assistant", "content": "c%d" % i, "created_at": i,
                "cards": [{"meta": "widget", "widget": w}], "chips": []}
    rows = [row(1, ["V1", "V2"], 100), row(2, ["V1", "V6"], 100), row(3, ["V2", "V1"], 100)]
    puts = []
    monkeypatch.setattr(xano, "_search_all", lambda t, s: [dict(r) for r in rows])
    monkeypatch.setattr(xano, "_put_full", lambda t, r, ch: puts.append((r["id"], ch)))
    new = _widget(_venue("V1", "V1", 150), _venue("V2", "V2", 150), guests=150)
    assert xano.replace_compare_widget(9, new, "new text") is True
    assert [p[0] for p in puts] == [3]                                    # the newest V1+V2 only; the V1+V6 compare is untouched
    ch = puts[0][1]
    assert ch["content"] == "new text" and len(ch["cards"]) == 1 and ch["cards"][0]["widget"]["guests"] == 150
    turn = xano.parse_message_row(dict(rows[2], **ch))                    # a reopened chat redraws ONE widget on that turn
    assert len(turn["widgets"]) == 1 and turn["widgets"][0]["guests"] == 150
    assert xano.replace_compare_widget(9, _widget(_venue("V8", "x", 1), _venue("V9", "y", 1)), None) is False
