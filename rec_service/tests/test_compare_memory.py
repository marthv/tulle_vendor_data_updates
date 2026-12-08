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


@pytest.fixture
def env(monkeypatch):
    st = {"created": [], "added": [], "history": {}, "model_msgs": [], "model_kw": [], "access": True, "entitled": True,
          "create_fails": False}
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
    app._USED_CHATS.clear()
    return st


def tap(ids=("V1", "V2"), chat_id=0, guests=None, start=True):
    args = {"vendor_ids": list(ids)}
    if guests:
        args["guests"] = guests
    return TestClient(app.app).post("/rec/tool", json={"tool": "compare_picked", "args": args, "chat_id": chat_id, "start_chat": start})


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
    assert "Alpha (V1)" in blob and "Beta (V2)" in blob and "$" not in blob
    assert "Exact prices are in each pricing PDF" in blob


def test_stored_full_widget_read_by_a_couple_who_lapsed_is_words_only(env, monkeypatch):
    monkeypatch.setattr(config, "COMPARE_MEMORY", True)
    w = build(FakeXano())                       # level full, with prices
    assert w["level"] == "full" and "$" in compare.model_block(w, full_ok=True)
    assert "$" not in compare.model_block(w)    # default = locked
    env["access"] = False
    hist = [{"role": "user", "text": "Compare these venues", "cards": []},
            {"role": "assistant", "text": OPENING, "cards": [], "chips": [], "widgets": [w]}]
    msgs, kw = app._model_inputs(hist, "which is cheaper", {"id": 7})
    blob = "\n".join(m["content"] for m in msgs)
    assert "$" not in blob and "Alpha (V1)" in blob and kw["prior_vendor_ids"] == ["V1", "V2"]
    env["access"] = True                        # a plan without ep230 entitlement: words too
    env["entitled"] = False
    assert "$" not in "\n".join(m["content"] for m in app._model_inputs(hist, "q", {"id": 7})[0])
    env["entitled"] = True
    assert "$" in "\n".join(m["content"] for m in app._model_inputs(hist, "q", {"id": 7})[0])


def test_block_over_a_free_mode_widget_has_no_digit_price():
    w = free_mode.widget(build(FakeXano()))
    blk = compare.model_block(w, full_ok=True)      # even if a caller claims full: the stored widget has no prices
    assert "$" not in blk and not re.search(r"\d{4,}", blk)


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
    assert "Photo Co (V3)" in blob and "Snap Two (V4)" in blob and "$" not in blob and "guests" not in blob


def test_block_ignores_other_widgets_and_junk():
    assert compare.model_block(None) == "" and compare.model_block({"type": "venue_estimate"}) == ""
    assert compare.model_block({"type": compare.TYPE, "venues": [{"name": "no id"}]}) == ""
    assert compare.vendor_ids_of({"type": "x"}) == [] and compare.vendor_ids_of(None) == []


def test_prompt_line_only_when_on(monkeypatch):
    base = agent.system_prompt()
    monkeypatch.setattr(config, "COMPARE_MEMORY", True)
    on = agent.system_prompt()
    assert on.startswith(base) and "COMPARED VENUES" in on and "COMPARED VENUES" not in base
