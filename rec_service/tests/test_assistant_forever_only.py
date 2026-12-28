"""REC_ASSISTANT_FOREVER_ONLY (owner 2026-12-13): the AI Assistant for Forever + pre-cutoff short plans only.

a. the rule (assistant_access.has_assistant) incl. the renewal, upgrade and no-payment edge cases
b. every route: refuses a post-cutoff short-plan account, serves Forever / pre-cutoff / free accounts
c. no paid price in any refusal
d. every /rec route is either gated or listed as exempt (a new route must be decided on)
e. switch off = every route's output identical to origin/main (golden file made from origin/main's own code)
"""
import datetime as dt
import json
import os
import pathlib
import threading
import time

import pytest
from fastapi.testclient import TestClient

import assistant_access as _aa
from test_cost_tools import CATS, MODIFIERS, STATE_ROWS, USER  # noqa: F401  (also sets up the anthropic stub)

_ORIG_PAYMENTS_FOR = _aa.payments_for
NOW = dt.datetime.now(dt.timezone.utc).replace(microsecond=0)
CUT = NOW - dt.timedelta(days=5)


def ms(d):
    return int(d.timestamp() * 1000)


def day(d):
    return d.strftime("%Y-%m-%d")


FOREVER = {"id": 1, "forever_access_purchased": True, "date_until_access": "3000-01-01", "created_at": ms(CUT - dt.timedelta(days=90))}
# 4 weeks paid 20 days before the cutoff: runs to cutoff + 8 days = 3 days from now
PRE_PAY = (CUT - dt.timedelta(days=20), "4 weeks")
PRE = {"id": 2, "date_until_access": day(CUT + dt.timedelta(days=9)), "created_at": ms(CUT - dt.timedelta(days=60))}
# 1 week paid the day after the cutoff
POST_PAY = (CUT + dt.timedelta(days=1), "1 week")
POST = {"id": 3, "date_until_access": day(CUT + dt.timedelta(days=9)), "created_at": ms(CUT - dt.timedelta(days=60))}
FREE = {"id": 4, "date_until_access": None, "created_at": ms(CUT - dt.timedelta(days=60))}
PAYMENTS = {1: [], 2: [PRE_PAY], 3: [POST_PAY], 4: []}


@pytest.fixture
def on(monkeypatch):
    import assistant_access
    import config
    monkeypatch.setattr(config, "ASSISTANT_FOREVER_ONLY", True)
    monkeypatch.setattr(config, "ASSISTANT_FOREVER_ONLY_FROM", CUT.isoformat())    # carries +00:00
    monkeypatch.setattr(config, "ASSISTANT_UNPAID_ACCESS", "refuse")
    monkeypatch.setattr(config, "ASSISTANT_MEMBERS_ONLY", False)
    monkeypatch.setattr(config, "ASSISTANT_ALWAYS_USER_IDS", set())
    monkeypatch.setattr(assistant_access, "payments_for", lambda uid: sorted(PAYMENTS.get(int(uid), [])))
    assistant_access.clear_cache()
    yield assistant_access
    assistant_access.clear_cache()


def has(aa, user, payments=None, now=None):
    if payments is not None:
        PAYMENTS[user["id"]] = payments
    aa.clear_cache()
    return aa.has_assistant(user, now=now)


# ---------------------------------------------------------------- a. the rule

def test_off_is_a_no_op_and_reads_nothing(monkeypatch):
    import assistant_access
    import config
    monkeypatch.setattr(assistant_access, "payments_for", lambda uid: (_ for _ in ()).throw(AssertionError("read")))
    monkeypatch.setattr(config, "ASSISTANT_MEMBERS_ONLY", False)
    for flag, frm in ((False, CUT.isoformat()), (True, ""), (True, "not a date"), (True, "2027-01-05"),
                      (True, "2027-01-05T00:00:00")):
        monkeypatch.setattr(config, "ASSISTANT_FOREVER_ONLY", flag)
        monkeypatch.setattr(config, "ASSISTANT_FOREVER_ONLY_FROM", frm)
        assert not assistant_access.active()
        assert assistant_access.has_assistant(POST) is True
        assert assistant_access.status_keys(POST) == ({"assistant_switches": assistant_access.state()} if frm else {})


def test_forever_free_and_pre_cutoff_yes_post_cutoff_no(on):
    assert has(on, FOREVER) and has(on, FREE) and has(on, PRE, [PRE_PAY])
    assert not has(on, POST, [POST_PAY])


def test_forever_wins_even_with_post_cutoff_payments_the_upgrade_case(on):
    up = dict(POST, id=5, forever_access_purchased=True)     # short plan after the cutoff, then upgraded
    assert has(on, up, [POST_PAY, (CUT + dt.timedelta(days=2), "forever weeks")])
    assert not has(on, POST, [POST_PAY])                      # before the upgrade: no


def test_renewal_after_cutoff_keeps_pre_cutoff_time_only(on):
    renew = {"id": 6, "date_until_access": day(NOW + dt.timedelta(days=31)), "created_at": ms(CUT - dt.timedelta(days=60))}
    pays = [PRE_PAY, (CUT + dt.timedelta(days=2), "4 weeks")]
    # paid time before the cutoff runs to about NOW + 4 days: still yes today
    assert has(on, renew, pays, now=NOW)
    # a naive "latest payment decides" rule would refuse this person today
    assert pays[-1][0] >= CUT
    # after the pre-cutoff time would have ended: no, though the renewal still runs
    assert not has(on, renew, pays, now=NOW + dt.timedelta(days=10))


def test_two_pre_cutoff_payments_stack(on):
    u = {"id": 7, "date_until_access": day(NOW + dt.timedelta(days=60)), "created_at": ms(CUT - dt.timedelta(days=90))}
    pays = [(CUT - dt.timedelta(days=20), "4 weeks"), (CUT - dt.timedelta(days=2), "4 weeks"),
            (CUT + dt.timedelta(days=1), "4 weeks")]
    assert has(on, u, pays, now=NOW + dt.timedelta(days=20))        # 4w + 4w stacked = to cutoff + 36 days
    assert not has(on, u, pays, now=NOW + dt.timedelta(days=45))


def test_pre_cutoff_time_never_runs_past_the_real_access_date(on):
    u = {"id": 8, "date_until_access": day(NOW + dt.timedelta(days=2)), "created_at": ms(CUT - dt.timedelta(days=90))}
    pays = [(CUT - dt.timedelta(days=20), "24 weeks"), (CUT + dt.timedelta(days=1), "1 week")]
    assert not has(on, u, pays, now=NOW + dt.timedelta(days=10))    # capped at the access date


def test_unreadable_log_refuses_a_short_plan_but_never_a_forever_account(on, monkeypatch):
    calls = []

    def down(uid):
        calls.append(uid)
        raise RuntimeError("xano down")
    monkeypatch.setattr(on, "payments_for", down)
    on.clear_cache()
    assert on.verdict(POST) == (False, "assistant_recheck") and len(calls) == 2          # retried once, then refused
    on.reset_breaker()
    assert on.verdict(POST) == (False, "assistant_recheck") and len(calls) == 4          # a failure is never cached
    calls.clear()
    assert on.verdict(FOREVER) == (True, "") and calls == []                              # Forever never reads the log
    flaky = iter([RuntimeError("blip")])

    def once(uid):
        for e in flaky:
            raise e
        return [POST_PAY]
    monkeypatch.setattr(on, "payments_for", once)
    on.clear_cache()
    on.reset_breaker()
    assert on.verdict(POST) == (False, "assistant_forever_only")                          # the retry read it


def test_forever_purchase_is_not_held_back_by_the_cache(on):
    assert has(on, POST, [POST_PAY]) is False
    assert on.has_assistant(dict(POST, forever_access_purchased=True)) is True


def test_only_timed_plans_count_in_the_log(on):
    post_gift = [PRE_PAY, (CUT + dt.timedelta(days=1), "gift_forever")]
    assert has(on, PRE, post_gift)                                                         # a gift after the cutoff removes nothing
    pre_gift = [(CUT - dt.timedelta(days=3), "gift_forever"), POST_PAY]
    assert not has(on, POST, pre_gift)                                                     # a gift before grants nothing
    assert not has(on, POST, [(CUT - dt.timedelta(days=3), "mystery"), POST_PAY])          # unknown type grants nothing
    assert has(on, PRE, [PRE_PAY, (CUT + dt.timedelta(days=1), "mystery")])                # ... and removes nothing
    assert not has(on, POST, [(CUT - dt.timedelta(days=3), "forever weeks"), POST_PAY])
    assert not has(on, POST, [(CUT - dt.timedelta(days=30), "5 weeks"), POST_PAY])         # 5 weeks is not a plan we sell


def test_cutoff_without_an_offset_is_rejected(monkeypatch):
    import assistant_access
    import config
    monkeypatch.setattr(config, "ASSISTANT_FOREVER_ONLY", True)
    monkeypatch.setattr(config, "ASSISTANT_MEMBERS_ONLY", False)
    for raw in ("2027-01-05", "2027-01-05T00:00:00", "2027-01-05 00:00"):
        monkeypatch.setattr(config, "ASSISTANT_FOREVER_ONLY_FROM", raw)
        assert assistant_access.cutoff() is None
    for raw in ("2027-01-05T00:00:00Z", "2027-01-05T00:00:00-05:00"):
        monkeypatch.setattr(config, "ASSISTANT_FOREVER_ONLY_FROM", raw)
        assert assistant_access.cutoff() is not None


def test_members_only_needs_no_cutoff_and_refuses_free_couples(monkeypatch):
    import assistant_access
    import config
    monkeypatch.setattr(config, "ASSISTANT_FOREVER_ONLY", False)
    monkeypatch.setattr(config, "ASSISTANT_FOREVER_ONLY_FROM", "")
    monkeypatch.setattr(config, "ASSISTANT_MEMBERS_ONLY", True)
    monkeypatch.setattr(config, "ASSISTANT_ALWAYS_USER_IDS", set())
    monkeypatch.setattr(assistant_access, "payments_for", lambda uid: (_ for _ in ()).throw(AssertionError("read")))
    assistant_access.clear_cache()
    assert assistant_access.verdict(FREE) == (False, "assistant_members_only")
    assert assistant_access.verdict(POST) == (True, "")        # a short plan is not touched by this switch
    assert assistant_access.verdict(FOREVER) == (True, "")


def test_other_products_in_the_payment_log_are_ignored(on):
    u = {"id": 10, "date_until_access": day(CUT + dt.timedelta(days=9)), "created_at": ms(CUT - dt.timedelta(days=60))}
    assert has(on, u, [PRE_PAY, (CUT + dt.timedelta(days=1), "roadmap"), (CUT + dt.timedelta(days=1), "database")])


@pytest.mark.parametrize("mode,expect", [("refuse", False), ("keep", True)])
@pytest.mark.parametrize("created_before", [True, False])
def test_access_without_any_payment_the_pdf_week_and_legacy_accounts(on, monkeypatch, mode, expect, created_before):
    import config
    monkeypatch.setattr(config, "ASSISTANT_UNPAID_ACCESS", mode)
    made = CUT - dt.timedelta(days=30) if created_before else CUT + dt.timedelta(days=1)
    u = {"id": 11, "date_until_access": day(NOW + dt.timedelta(days=30)), "created_at": ms(made)}
    assert has(on, u, []) is expect                     # whatever the creation date
    assert on.verdict(u)[1] == ("" if expect else "assistant_forever_only")


def test_internal_accounts_unchanged(on, monkeypatch):
    import config
    monkeypatch.setattr(config, "ASSISTANT_ALWAYS_USER_IDS", {3})
    assert has(on, POST, [POST_PAY])


def test_ended_plan_is_a_free_couple_again(on):
    gone = {"id": 12, "date_until_access": day(NOW - dt.timedelta(days=2)), "created_at": ms(CUT)}
    assert has(on, gone, [POST_PAY])


# ---------------------------------------------------------------- b. the routes

USERS = {"forever": FOREVER, "pre": PRE, "post": POST, "free": FREE}
PRICE_FREE_REASON = "assistant_forever_only"


@pytest.fixture
def env(monkeypatch, on):
    import app
    import config
    import cost_tools
    import mcp_server
    import xano
    st = {"logged": [], "tracked": []}
    monkeypatch.setattr(config, "KILL_SWITCH", False)
    monkeypatch.setattr(config, "COMPARE_DECIDE", False)
    monkeypatch.setattr(app, "_auth", lambda a: ("tok", dict(USERS[(a or "").replace("Bearer ", "")])))
    monkeypatch.setattr(xano, "log_usage", lambda row: st["logged"].append(row))
    monkeypatch.setattr(xano, "mp_track", lambda *a, **k: st["tracked"].append(a))
    monkeypatch.setattr(app, "_memory_row", lambda uid: {})
    monkeypatch.setattr(app, "_opening", lambda *a, **k: {"served": "opening"})
    monkeypatch.setattr(app, "_refine", lambda *a, **k: {"served": "refine"})
    monkeypatch.setattr(app, "_show_more", lambda *a, **k: {"served": "more"})
    monkeypatch.setattr(cost_tools, "run_tool", lambda *a, **k: {"widget": {"type": "budget_status"}})
    monkeypatch.setattr(xano, "get_chat", lambda uid, cid: {"id": cid, "user_id": uid, "title": "t"})
    monkeypatch.setattr(xano, "get_messages", lambda cid: [])
    monkeypatch.setattr(xano, "pdf_rows", lambda token, vid: [{"id": 2, "PDF_ID": "P2", "PDF_Link": "https://x/p", "Current_Assignment": "Primary", "Year_of_Pricing": "2026"}])
    monkeypatch.setattr(xano, "plan_label", lambda u: "x")
    monkeypatch.setattr(xano, "update_profile", lambda *a, **k: {})
    monkeypatch.setattr(xano, "record_vendor_view", lambda *a, **k: None)
    monkeypatch.setattr(xano, "user_usage", lambda uid: [])
    monkeypatch.setattr(xano, "budget_categories", lambda tok: CATS)
    monkeypatch.setattr(xano, "state_average_rows", lambda tok: STATE_ROWS)
    monkeypatch.setattr(xano, "guest_modifier", lambda tok, n: MODIFIERS.get(n))
    monkeypatch.setattr(xano, "user_packages", lambda tok, uid: [])
    monkeypatch.setattr(app, "_feedback_given", lambda uid: True)
    monkeypatch.setattr(app, "_memory_notes", lambda uid: [])
    monkeypatch.setattr(app, "_pdf_lock", lambda uid: __import__("threading").Lock())
    app._PDF_LEFT.clear()
    return st


def call(who, method, path, **kw):
    c = TestClient(app_module().app, raise_server_exceptions=False)
    return getattr(c, method)(path, headers={"Authorization": "Bearer " + who}, **kw)


def app_module():
    import app
    return app


# (name, method, path, json, refusal check) - a refused account must get exactly the shape named
ROUTES = [
    ("opening", "post", "/rec/opening", {}),
    ("refine", "post", "/rec/refine", {"message": "hi"}),
    ("more", "post", "/rec/more", {"chat_id": 5}),
    ("compare_pick_post", "post", "/rec/compare/pick", {"vendor_id": "V1"}),
    ("compare_pick_get", "get", "/rec/compare/pick", None),
    ("attachment", "post", "/rec/attachment/read", {}),
    ("ww_add", "post", "/rec/ww/add", {"chat_id": 5}),
    ("chat_detail", "get", "/rec/chats/5", None),
]


@pytest.mark.parametrize("name,method,path,body", ROUTES)
def test_each_402_route_refuses_post_cutoff_and_serves_the_rest(env, name, method, path, body):
    kw = {} if body is None else {"json": body}
    r = call("post", method, path, **kw)
    assert r.status_code == 402, (name, r.status_code, r.text)
    j = r.json()["detail"]
    assert j["reason"] == j["status"] == PRICE_FREE_REASON and j["assistant_locked"] is True and j["upsell"] == "forever"
    for who in ("forever", "pre", "free"):
        r = call(who, method, path, **kw)
        assert r.status_code != 402 and "assistant_locked" not in r.text, (name, who, r.status_code, r.text)
    assert any(row.get("status") == PRICE_FREE_REASON for row in env["logged"])     # the refusal is counted


def test_tool_answers_a_locked_card_not_an_error(env):
    r = call("post", "post", "/rec/tool", json={"tool": "budget_status"})
    assert r.status_code == 200
    j = r.json()
    assert j["assistant_locked"] and j["reason"] == PRICE_FREE_REASON and j["widgets"][0]["locked"] is True
    assert "Tulle Assistant" in j["text"] and "AI Assistant" not in j["text"]
    assert j["widgets"][0]["type"] == "member_feature" and j["chips"] == [] and j["tool"] == "budget_status"
    for who in ("forever", "pre", "free"):
        j = call(who, "post", "/rec/tool", json={"tool": "budget_status"}).json()
        assert "assistant_locked" not in j and j["widgets"][0]["type"] == "budget_status"


def test_pdf_answers_blocked_mode_not_an_error(env):
    j = call("post", "post", "/rec/pdf", json={"vendor_id": "V1"}).json()
    assert j["url"] is None and j["mode"] == PRICE_FREE_REASON and j["assistant_locked"]
    for who in ("forever", "pre"):
        j = call(who, "post", "/rec/pdf", json={"vendor_id": "V1"}).json()
        assert j["url"] == "https://x/p" and j["mode"] == "paid"
    assert call("free", "post", "/rec/pdf", json={"vendor_id": "V1"}).json()["mode"] in ("free", "blocked")


def test_prewarm_does_nothing_for_a_refused_account(env, monkeypatch):
    import config
    import app
    monkeypatch.setattr(config, "PREWARM", True)
    monkeypatch.setattr(config, "OPENING_REUSE", True)
    monkeypatch.setattr(app, "_prewarm_claim", lambda uid: True)
    started = []
    monkeypatch.setattr(app._PREWARM_POOL, "submit", lambda fn, *a: started.append(a))
    assert call("post", "post", "/rec/prewarm").json() == {"status": "off"} and not started
    assert call("pre", "post", "/rec/prewarm").json() == {"status": "started"} and len(started) == 1


def test_pickup_is_a_404_for_a_refused_account(env, monkeypatch):
    import config
    import pickup
    monkeypatch.setattr(config, "PICKUP", True)
    monkeypatch.setattr(pickup, "build", lambda *a, **k: {"ok": 1})
    monkeypatch.setattr(app_module().xano, "list_chats", lambda uid: [])
    assert call("post", "get", "/rec/pickup").status_code == 404
    assert call("pre", "get", "/rec/pickup").json() == {"ok": 1}


def test_ww_status_reads_as_not_assigned_for_a_refused_account(env, monkeypatch):
    import whole_wedding
    app = app_module()
    monkeypatch.setattr(whole_wedding, "assigned", lambda uid: True)
    monkeypatch.setattr(whole_wedding, "arm", lambda uid: "ww")
    monkeypatch.setattr(whole_wedding, "strip", lambda v: {"s": 1})
    monkeypatch.setattr(app, "_ww_view", lambda t, u: {})
    assert call("post", "get", "/rec/ww/status").json() == {"whole_wedding": False, "wedding_status": None, "rows_added": {}}
    assert call("pre", "get", "/rec/ww/status").json()["whole_wedding"] is True


def test_status_names_the_lock_only_while_the_switch_is_on(env, monkeypatch):
    j = call("post", "get", "/rec/status").json()
    assert j["assistant_locked"] is True and j["assistant_access"] is False and j["assistant_refusal"]["reason"] == PRICE_FREE_REASON
    j = call("pre", "get", "/rec/status").json()
    assert j["assistant_access"] is True and j["assistant_locked"] is False and "assistant_refusal" not in j
    import config
    monkeypatch.setattr(config, "ASSISTANT_FOREVER_ONLY", False)
    j = call("post", "get", "/rec/status").json()
    assert set(k for k in j if k.startswith("assistant_")) == {"assistant_switches"}
    assert j["assistant_switches"]["forever_only_switch"] is False
    monkeypatch.setattr(config, "ASSISTANT_FOREVER_ONLY_FROM", "")
    assert not any(k.startswith("assistant_") for k in call("post", "get", "/rec/status").json())


def test_the_claude_connector_path_uses_the_same_function(env):
    import mcp_server
    ran = []
    out = mcp_server._run("get_my_profile", "Bearer x", lambda t, u, a, f: ran.append(1) or {"ok": 1}, who=("tok", dict(PRE)))
    assert out == {"ok": 1} and ran
    with pytest.raises(mcp_server.MCPDenied) as e:
        mcp_server._run("get_my_profile", "Bearer x", lambda *a: ran.append(2), who=("tok", dict(POST)))
    assert e.value.status == 402 and "Forever" in str(e.value) and ran == [1]


# ---------------------------------------------------------------- c. no paid price in a refusal

def test_no_price_in_any_refusal(env):
    import free_mode
    import assistant_access
    bodies = [assistant_access.refusal(POST), assistant_access.refusal(None), assistant_access.locked_widget()]
    for _, method, path, body in ROUTES:
        kw = {} if body is None else {"json": body}
        bodies.append(call("post", method, path, **kw).json())
    bodies += [call("post", "post", "/rec/tool", json={"tool": "budget_status"}).json(),
               call("post", "post", "/rec/pdf", json={"vendor_id": "V1"}).json(),
               call("post", "get", "/rec/status").json().get("assistant_refusal")]
    for b in bodies:
        text = json.dumps(b)
        assert "$" not in text and not any(ch.isdigit() for ch in assistant_access.HEADLINE + assistant_access.BODY + assistant_access.RECHECK_TEXT)
        for v in b.values() if isinstance(b, dict) else []:
            if isinstance(v, str):
                assert not free_mode.has_price_talk(v), v


# ---------------------------------------------------------------- d. every route is decided

GATED = {"/rec/opening", "/rec/prewarm", "/rec/refine", "/rec/more", "/rec/tool", "/rec/compare/pick", "/rec/pdf",
         "/rec/attachment/read", "/rec/ww/add", "/rec/ww/status", "/rec/pickup", "/rec/status", "/rec/chats/{chat_id}"}
EXEMPT = {  # the couple's own data / bookkeeping: no Assistant answer text, no model call
    "/rec/progress/{request_id}", "/rec/cancel/{request_id}", "/rec/chats", "/rec/context",
    "/rec/preferences", "/rec/notes/delete", "/rec/notes", "/rec/feedback", "/rec/profile", "/rec/pdf-counts",
    "/rec/answer-feedback", "/rec/plan", "/rec/plan/add", "/rec/plan/remove", "/rec/wedding", "/rec/wedding/book",
    "/rec/wedding/unbook", "/rec/wedding/item", "/rec/event",
    # not Assistant routes
    "/rec/screen", "/health", "/openapi.json", "/docs", "/docs/oauth2-redirect", "/redoc"}
# Connector tools: every one must go through mcp_server._run (which asks assistant_access.verdict).
MCP_TOOLS = {"get_my_wedding", "get_my_profile", "list_saved_vendors", "find_vendor", "budget_status"}


def test_every_route_on_the_app_and_every_connector_tool_is_decided():
    import inspect
    import mcp_server
    paths = {r.path for r in app_module().app.routes if getattr(r, "path", None)}
    assert paths <= GATED | EXEMPT, sorted(paths - GATED - EXEMPT)
    assert GATED <= paths
    tools = {n for n, f in vars(mcp_server).items() if inspect.isfunction(f) and f.__module__ == "mcp_server"
             and "_run(" in inspect.getsource(f) and n != "_run"}
    assert tools == MCP_TOOLS, sorted(tools ^ MCP_TOOLS)


def test_members_only_free_couple_refused_on_every_gated_route_and_unchanged_off(env, monkeypatch):
    import config
    monkeypatch.setattr(config, "ASSISTANT_FOREVER_ONLY", False)
    monkeypatch.setattr(config, "ASSISTANT_FOREVER_ONLY_FROM", "")
    monkeypatch.setattr(config, "ASSISTANT_MEMBERS_ONLY", True)
    on_ = {}
    for name, method, path, body in ROUTES:
        kw = {} if body is None else {"json": body}
        r = call("free", method, path, **kw)
        assert r.status_code == 402 and r.json()["detail"]["reason"] == "assistant_members_only", (name, r.text)
        assert call("pre", method, path, **kw).status_code != 402
        on_[name] = r.json()
    j = call("free", "post", "/rec/tool", json={"tool": "budget_status"}).json()
    assert j["reason"] == "assistant_members_only" and j["widgets"][0]["locked"]
    assert call("free", "post", "/rec/pdf", json={"vendor_id": "V1"}).json()["mode"] == "assistant_members_only"
    assert call("free", "post", "/rec/prewarm").json() == {"status": "off"}
    assert call("free", "get", "/rec/pickup").status_code == 404
    assert call("free", "get", "/rec/status").json()["assistant_refusal"]["reason"] == "assistant_members_only"
    assert on_["opening"]["detail"]["upsell"] == on_["opening"]["detail"]["plan"] == "plans"
    assert "comes with a plan" in json.dumps(on_["opening"]) and "Forever" not in on_["opening"]["detail"]["headline"] + on_["opening"]["detail"]["body"]
    assert "AI Assistant" not in json.dumps(on_)
    monkeypatch.setattr(config, "ASSISTANT_FOREVER_ONLY", True)         # both on: the Forever wording
    monkeypatch.setattr(config, "ASSISTANT_FOREVER_ONLY_FROM", CUT.isoformat())
    d = call("free", "post", "/rec/opening", json={}).json()["detail"]
    assert d["headline"] == "Tulle Assistant comes with Forever" and d["upsell"] == d["plan"] == "forever"
    monkeypatch.setattr(config, "ASSISTANT_FOREVER_ONLY", False)
    monkeypatch.setattr(config, "ASSISTANT_FOREVER_ONLY_FROM", "")
    monkeypatch.setattr(config, "ASSISTANT_MEMBERS_ONLY", False)       # off: the free couple is served as today
    for name, method, path, body in ROUTES:
        kw = {} if body is None else {"json": body}
        assert call("free", method, path, **kw).status_code != 402, name


def test_pdf_week_account_refused_on_every_route_when_forever_only_is_on(env):
    week = dict(POST, id=21)                      # active access, nothing in the payment log
    PAYMENTS[21] = []
    USERS["week"] = week
    for name, method, path, body in ROUTES:
        kw = {} if body is None else {"json": body}
        assert call("week", method, path, **kw).status_code == 402, name


def test_log_down_refuses_a_short_plan_on_routes_with_the_recheck_wording(env, monkeypatch):
    import assistant_access
    monkeypatch.setattr(assistant_access, "payments_for", lambda uid: (_ for _ in ()).throw(RuntimeError("down")))
    assistant_access.clear_cache()
    r = call("post", "post", "/rec/refine", json={"message": "hi"})
    d = r.json()["detail"]
    assert r.status_code == 402 and d["reason"] == "assistant_recheck"
    assert d["headline"] == "Please sign out and sign back in to open Tulle Assistant."
    assert not any(ch.isdigit() for ch in json.dumps(d)) and "$" not in json.dumps(d)
    assert call("forever", "post", "/rec/refine", json={"message": "hi"}).status_code == 200


# ---------------------------------------------------------------- e. switch off = origin/main's output

GOLDEN = pathlib.Path(__file__).parent / "fixtures" / "assistant_forever_only_golden_off.json"


def _golden_cases(monkeypatch):
    """Requests with every external call stubbed. Runs unchanged on origin/main (it names no new setting)."""
    import app
    import config
    import cost_tools
    import xano
    out = {}
    user = dict(USER, id=7, forever_access_purchased=False, date_until_access=None)
    monkeypatch.setattr(config, "KILL_SWITCH", False)
    monkeypatch.setattr(config, "FOREVER_ONLY", False)
    monkeypatch.setattr(config, "COMPARE_DECIDE", False)
    monkeypatch.setattr(app, "_auth", lambda a: ("tok", dict(user)))
    monkeypatch.setattr(app, "_memory_row", lambda uid: {})
    monkeypatch.setattr(app, "_memory_notes", lambda uid: [])
    monkeypatch.setattr(app, "_feedback_given", lambda uid: True)
    monkeypatch.setattr(app, "_opening", lambda *a, **k: {"served": "opening"})
    monkeypatch.setattr(app, "_refine", lambda *a, **k: {"served": "refine"})
    monkeypatch.setattr(app, "_show_more", lambda *a, **k: {"served": "more"})
    monkeypatch.setattr(xano, "today", lambda: "2026-12-13")
    monkeypatch.setattr(xano, "log_usage", lambda row: None)
    monkeypatch.setattr(xano, "mp_track", lambda *a, **k: None)
    monkeypatch.setattr(xano, "user_usage", lambda uid: [])
    monkeypatch.setattr(xano, "get_chat", lambda uid, cid: {"id": cid, "user_id": uid, "title": "t"})
    monkeypatch.setattr(xano, "add_message", lambda *a: None)
    monkeypatch.setattr(xano, "touch_chat", lambda c: None)
    monkeypatch.setattr(xano, "budget_categories", lambda tok: CATS)
    monkeypatch.setattr(xano, "state_average_rows", lambda tok: STATE_ROWS)
    monkeypatch.setattr(xano, "guest_modifier", lambda tok, n: MODIFIERS.get(n))
    monkeypatch.setattr(xano, "user_packages", lambda tok, uid: [])
    monkeypatch.setattr(xano, "pdf_rows", lambda token, vid: [{"id": 2, "PDF_ID": "P2", "PDF_Link": "https://x/p", "Current_Assignment": "Primary", "Year_of_Pricing": "2026"}])
    monkeypatch.setattr(xano, "plan_label", lambda u: "x")
    monkeypatch.setattr(xano, "update_profile", lambda *a, **k: {})
    monkeypatch.setattr(xano, "record_vendor_view", lambda *a, **k: None)
    app._PDF_LEFT.clear()
    c = TestClient(app.app, raise_server_exceptions=False)
    h = {"Authorization": "Bearer t"}
    cases = [("get", "/rec/status", None), ("post", "/rec/opening", {}), ("post", "/rec/refine", {"message": "hi"}),
             ("post", "/rec/more", {"chat_id": 5}), ("post", "/rec/tool", {"tool": "budget_status"}),
             ("post", "/rec/tool", {"tool": "estimate_cost"}), ("post", "/rec/pdf", {"vendor_id": "V1"}),
             ("post", "/rec/prewarm", None), ("get", "/rec/compare/pick", None), ("post", "/rec/compare/pick", {"vendor_id": "V1"}),
             ("post", "/rec/attachment/read", {}), ("get", "/rec/pickup", None), ("get", "/rec/ww/status", None),
             ("post", "/rec/ww/add", {"chat_id": 5})]
    for method, path, body in cases:
        r = getattr(c, method)(path, headers=h, **({} if body is None else {"json": body}))
        try:
            payload = r.json()
        except ValueError:
            payload = r.text
        out["%s %s %s" % (method, path, json.dumps(body, sort_keys=True))] = [r.status_code, payload]
    return json.loads(json.dumps(out, sort_keys=True, default=str))


def test_golden_write(monkeypatch):
    """Only with ASSISTANT_GOLDEN_WRITE=<file>: records today's outputs (run it on origin/main's code)."""
    target = os.environ.get("ASSISTANT_GOLDEN_WRITE")
    if not target:
        pytest.skip("golden writer")
    pathlib.Path(target).write_text(json.dumps(_golden_cases(monkeypatch), indent=1, sort_keys=True), encoding="utf-8")


def test_switch_off_every_route_is_identical_to_origin_main(monkeypatch):
    import config
    for k, v in (("ASSISTANT_FOREVER_ONLY", False), ("ASSISTANT_FOREVER_ONLY_FROM", "")):
        monkeypatch.setattr(config, k, v)
    now = _golden_cases(monkeypatch)
    want = json.loads(GOLDEN.read_text(encoding="utf-8"))
    assert now.keys() == want.keys()
    for k in want:
        assert now[k] == want[k], k
    # the same with the switch on but no date: still today's behaviour
    monkeypatch.setattr(config, "ASSISTANT_FOREVER_ONLY", True)
    assert _golden_cases(monkeypatch) == want


def test_canary_the_golden_comparison_can_fail(monkeypatch):
    import config
    monkeypatch.setattr(config, "ASSISTANT_FOREVER_ONLY", False)
    now = _golden_cases(monkeypatch)
    want = json.loads(GOLDEN.read_text(encoding="utf-8"))
    mutated = json.loads(json.dumps(now))
    mutated["post /rec/pdf " + json.dumps({"vendor_id": "V1"}, sort_keys=True)][1]["mode"] = "tampered"
    assert mutated != want


# ---------------------------------------------------------------- round 2

@pytest.mark.parametrize("lengths,days", [(["1 week"], 8), (["1 week", "1 week"], 16), (["1 week"] * 3, 24),
                                          (["1 week", "4 weeks"], 8 + 29), (["4 weeks", "1 week", "2 weeks"], 29 + 8 + 15)])
def test_stacked_pre_cutoff_purchases_add_a_day_each(on, lengths, days):
    t0 = CUT - dt.timedelta(days=100)
    pre = [(t0 + dt.timedelta(hours=i), ty) for i, ty in enumerate(lengths)]      # each bought while the last still runs
    assert abs((on.pre_end(pre) - (t0 + dt.timedelta(days=days))).total_seconds()) <= len(lengths) * 3600


def test_stacked_renewals_decide_correctly_at_the_edge(on):
    t0 = CUT - dt.timedelta(days=17)
    pre = [(t0, "1 week"), (t0 + dt.timedelta(days=1), "1 week")]                    # runs 16 days: to CUT - 1 day... plus
    u = {"id": 31, "date_until_access": day(NOW + dt.timedelta(days=40)), "created_at": ms(t0)}
    pays = pre + [(CUT + dt.timedelta(days=1), "4 weeks")]
    end = on.pre_end(pre)
    assert has(on, u, pays, now=end - dt.timedelta(hours=1)) and not has(on, u, pays, now=end + dt.timedelta(hours=1))


def test_log_read_budget_is_short(on):
    assert on.LOG_TIMEOUT_S <= 5 and 6 <= on.LOG_WALL_S <= 10 and on.MAX_LOOKUPS == 16 and on.BREAKER_S == 15


def test_state_and_startup_line_and_status(on, monkeypatch):
    import config
    st = on.state()
    assert st["forever_only_active"] and st["cutoff_status"] == "ok" and st["cutoff"].endswith("+00:00")
    line = on.startup_line()
    assert "members_only=False" in line and "forever_only_active=True" in line and "cutoff=" in line
    monkeypatch.setattr(config, "ASSISTANT_FOREVER_ONLY_FROM", "2027-01-05")
    assert on.state()["cutoff"] is None and "no UTC offset" in on.state()["cutoff_status"]
    assert "rejected" in on.startup_line()
    monkeypatch.setattr(config, "ASSISTANT_FOREVER_ONLY", False)
    assert on.state()["cutoff_status"].startswith("switch off")
    assert "assistant_switches" in on.status_keys(POST)


def test_slow_drip_log_is_cut_off_by_a_hard_wall_clock_cap(on, monkeypatch):
    import time
    monkeypatch.setattr(on, "LOG_WALL_S", 0.5)
    monkeypatch.setattr(on, "payments_for", lambda uid: time.sleep(3) or [])      # bytes keep trickling in: no gap timeout fires
    on.clear_cache()
    t0 = time.time()
    assert on.verdict(POST) == (False, "assistant_recheck")
    assert time.time() - t0 < 2
    assert on.verdict(FOREVER) == (True, "") and on.LOG_WALL_S == 0.5
    assert type(on).__name__ == "module"


def test_the_real_wall_cap_is_about_eight_seconds(on):
    assert 6 <= on.LOG_WALL_S <= 10


# ---------------------------------------------------------------- rounds 4-5: an abandoned read cannot pile up

import socket
import socketserver


class _Server(socketserver.ThreadingTCPServer):
    allow_reuse_address = True
    daemon_threads = True

    def __init__(self, mode, body=b""):
        self.mode, self.body, self.open, self.peak, self.lock, self.hits = mode, body, 0, 0, threading.Lock(), 0
        super().__init__(("127.0.0.1", 0), _Handler)
        threading.Thread(target=self.serve_forever, daemon=True).start()


class _Handler(socketserver.BaseRequestHandler):
    def handle(self):
        srv = self.server
        with srv.lock:
            srv.open += 1
            srv.peak = max(srv.peak, srv.open)
        try:
            self.request.settimeout(30)
            data = b""
            while b"\r\n\r\n" not in data:
                d = self.request.recv(4096)
                if not d:
                    return
                data += d
            head, _, rest = data.partition(b"\r\n\r\n")
            n = int([l.split(b":")[1] for l in head.split(b"\r\n") if l.lower().startswith(b"content-length")][0])
            while len(rest) < n:
                d = self.request.recv(4096)
                if not d:                           # the client gave up before sending its whole request
                    return
                rest += d
            m = srv.mode
            with srv.lock:
                srv.hits += 1
            if m.startswith("healthy"):
                if "_" in m:
                    time.sleep(float(m.split("_")[1]))          # the log's response time
                srv.body = srv.body or b'{"items": [], "nextPage": null}'
                self.request.sendall(b"HTTP/1.1 200 OK\r\nContent-Type: application/json\r\nContent-Length: %d\r\n\r\n" % len(srv.body) + srv.body)
                return
            if m == "silent":                       # nothing at all after the request: a hung server
                self.request.settimeout(30)
                self.request.recv(1)
                return
            head_out = b"HTTP/1.1 200 OK\r\nContent-Length: 100000\r\n\r\n" if m.startswith("body") else b"HTTP/1.1 200 OK\r\nContent-Length: 100000\r\nX-A: "
            self.request.sendall(head_out)          # body drip, or headers that never finish
            gap = float(m.split("_")[1])
            self.request.settimeout(gap)
            for _ in range(60):
                try:
                    if not self.request.recv(1):    # the client closed its end: this handler is done
                        return
                except socket.timeout:
                    pass
                self.request.sendall(b" ")
        except OSError:
            pass
        finally:
            with srv.lock:
                srv.open -= 1


@pytest.fixture
def server(monkeypatch, on):
    import config
    made = []

    def make(mode, body=b""):
        srv = _Server(mode, body)
        made.append(srv)
        monkeypatch.setattr(config, "XANO_META", "http://127.0.0.1:%d" % srv.server_address[1])
        monkeypatch.setattr(config, "XANO_METADATA_TOKEN", "t")
        monkeypatch.setattr(on, "payments_for", _ORIG_PAYMENTS_FOR)       # the real HTTP read against the local server
        return srv
    yield make
    for srv in made:
        srv.shutdown()
        srv.server_close()


def _lookup_threads():
    return [t for t in threading.enumerate() if t.name == "assistant-log" and t.is_alive()]


@pytest.mark.parametrize("mode", ["body_0.5", "body_3", "headers_0.5", "headers_3", "silent"])
@pytest.mark.parametrize("breaker", [15, 0])
def test_hostile_logs_leave_no_threads_or_connections_behind(on, server, monkeypatch, mode, breaker):
    from concurrent.futures import ThreadPoolExecutor
    srv = server(mode)
    monkeypatch.setattr(on, "LOG_WALL_S", 1.0)
    monkeypatch.setattr(on, "BREAKER_S", breaker)
    base_threads = threading.active_count()
    on.clear_cache()
    peak = [0]
    stop = threading.Event()

    def watch():
        while not stop.is_set():
            peak[0] = max(peak[0], len(_lookup_threads()))
            time.sleep(0.01)
    threading.Thread(target=watch, daemon=True).start()
    t0 = time.time()
    with ThreadPoolExecutor(40) as ex:
        res = list(ex.map(lambda i: on.verdict(dict(POST, id=1000 + i)), range(200)))
    assert all(r == (False, "assistant_recheck") for r in res)
    assert peak[0] <= on.MAX_LOOKUPS
    deadline = time.time() + 10
    while time.time() < deadline and (_lookup_threads() or srv.open):
        time.sleep(0.1)
    stop.set()
    assert not _lookup_threads() and srv.open == 0, (mode, srv.open, len(_lookup_threads()))
    assert threading.active_count() <= base_threads + 2
    assert time.time() - t0 < 14


def test_forever_accounts_take_no_time_while_the_log_is_hostile(on, server, monkeypatch):
    server("silent")
    monkeypatch.setattr(on, "LOG_WALL_S", 1.0)
    t0 = time.time()
    for i in range(50):
        assert on.verdict(dict(FOREVER, id=2000 + i)) == (True, "")
    assert time.time() - t0 < 0.2 and not _lookup_threads()


def test_breaker_skips_lookups_then_recovers_and_never_caches_a_person(on, server, monkeypatch):
    srv = server("silent")
    monkeypatch.setattr(on, "LOG_WALL_S", 0.5)
    monkeypatch.setattr(on, "BREAKER_S", 1.0)
    on.clear_cache()
    assert on.verdict(POST) == (False, "assistant_recheck")                  # the lookup times out
    t0 = time.time()
    assert on.verdict(dict(POST, id=3)) == (False, "assistant_recheck") and time.time() - t0 < 0.05   # breaker open: no thread
    assert not on._CACHE
    srv.mode = "healthy"
    srv.body = json.dumps({"items": [{"Client_Reference_ID": "3", "Type": "1 week", "Time_of_Payment": ms(POST_PAY[0])}],
                           "nextPage": None}).encode()
    time.sleep(1.1)                                                           # the breaker closes
    t0 = time.time()
    assert on.verdict(POST) == (False, "assistant_forever_only") and time.time() - t0 < 0.5
    assert not _lookup_threads()


# ---------------------------------------------------------------- round 6: a healthy log is never starved

def _burst(on, n, workers):
    from concurrent.futures import ThreadPoolExecutor
    with ThreadPoolExecutor(workers) as ex:
        return list(ex.map(lambda i: on.verdict(dict(POST, id=5000 + i)), range(n)))


def test_healthy_log_burst_of_50_simultaneous_accounts_has_zero_refusals(on, server):
    srv = server("healthy_0.1")                     # the log answers in 0.1 s
    on.clear_cache()
    res = _burst(on, 50, 50)
    assert [r for r in res if r[1] == "assistant_recheck"] == [] and srv.hits == 50
    assert srv.peak <= on.MAX_LOOKUPS and not _lookup_threads()


def test_healthy_log_burst_of_200_follows_the_logs_response_time(on, server, monkeypatch):
    # 16 slots at 0.1 s each serve ~160 lookups a second: 200 accounts finish in ~1.3 s, well inside the 8 s budget -> 0 refusals.
    srv = server("healthy_0.1")
    on.clear_cache()
    t0 = time.time()
    res = _burst(on, 200, 200)
    assert [r for r in res if r[1] == "assistant_recheck"] == [] and time.time() - t0 < 6
    assert srv.peak <= on.MAX_LOOKUPS
    # The honest limit: the same burst against a log answering in 0.3 s with a 1 s budget (the 8 s budget scaled down)
    # needs 200 * 0.3 / 16 = 3.75 s, so only the lookups that find a slot in time are served; the rest are refused (recheck).
    srv.mode = "healthy_0.3"
    monkeypatch.setattr(on, "LOG_WALL_S", 1.0)
    monkeypatch.setattr(on, "BREAKER_S", 0)
    on.clear_cache()
    res = _burst(on, 200, 200)
    refused = sum(1 for r in res if r[1] == "assistant_recheck")
    assert 0 < refused < 200
    time.sleep(1.5)
    assert not _lookup_threads() and srv.open == 0


def test_a_successful_lookup_is_remembered_per_account_and_failures_never_are(on, server, monkeypatch):
    srv = server("healthy")
    on.clear_cache()
    u = dict(POST, id=6001)
    on.verdict(u)
    hits = srv.hits
    for _ in range(5):
        on._CACHE.clear()                            # the decision cache is not what saves the lookups
        on.verdict(u)
    assert srv.hits == hits                          # one lookup serves the page load, the opening call and follow-ups
    on.verdict(dict(u, date_until_access=day(NOW + dt.timedelta(days=40))))     # a purchase moves the access date: read again
    assert srv.hits == hits + 1
    srv.mode = "silent"
    monkeypatch.setattr(on, "LOG_WALL_S", 0.3)
    assert on.verdict(dict(POST, id=6002)) == (False, "assistant_recheck")
    assert (6002, str(POST["date_until_access"])) not in on._ROWS                # failures are never remembered


def test_a_remembered_yes_never_outlives_the_computed_end_time(on, monkeypatch):
    t_pre = dt.datetime.now(dt.timezone.utc) - dt.timedelta(days=8) + dt.timedelta(seconds=2)       # 1 week + 1 day grace: the paid time ends in ~2 s
    u = {"id": 6100, "date_until_access": day(NOW + dt.timedelta(days=30)), "created_at": ms(CUT - dt.timedelta(days=60))}
    PAYMENTS[6100] = [(t_pre, "1 week"), (CUT + dt.timedelta(days=1), "4 weeks")]
    on.clear_cache()
    assert on.has_assistant(u) is True
    time.sleep(2.6)                                                    # still inside the 30 s decision cache
    assert on.has_assistant(u) is False
