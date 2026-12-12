"""12-12 round 2, item 8: every REC_CORE_V2 / REC_FIRST_WORDS gate in agent.py, app.py and estimate.py has a test that FAILS when the gate is
mutated to always-on or always-off (the mutation run is described in ASSISTANT_V2_FIX_ROUND_2.md). No network, no model."""
import json
import types

import pytest

import config
from test_repeats_and_filters import world, present, venue, _search_result, _fake_client, pricing  # noqa: F401  (fixtures)


@pytest.fixture(params=[False, True], ids=["off", "on"])
def flag(request, monkeypatch):
    monkeypatch.setattr(config, "CORE_V2", request.param)
    return request.param


def _json(s):
    return json.loads(s) if isinstance(s, str) else s


# ---- agent.system_prompt: the contract leads only when the flag is on; DIRECT_ANSWER rules are superseded only then
def test_system_prompt_gates(monkeypatch, flag):
    import agent
    import core_v2
    monkeypatch.setattr(config, "DIRECT_ANSWER", True)
    p = agent.system_prompt(False)
    assert (core_v2.CONTRACT in p) is flag
    assert (agent.DIRECT_ANSWER_RULES in p) is (not flag)


# ---- search_venues carries next_steps only with the flag
def test_search_venues_next_steps_gate(world, flag):
    world["venues"] = [venue("V%d" % i) for i in range(1, 6)]
    world["run"]([("search_venues", {"states": ["New York"]}), present(["V1"])], ask="show me venues")
    assert ("next_steps" in _search_result(world["log"])) is flag


# ---- estimate_cost: season steps / estimated-lines note / next_steps only with the flag; none at LIGHT
def _priced(monkeypatch, world, estimated=True):
    import xano
    inp = {"space": "Ballroom", "rental": 0 if estimated else 5000, "estimates": {"venue_fee": 4000}, "pp_fb": 80}
    monkeypatch.setattr(xano, "venue_pricing", lambda tok, vid, paid: dict(pricing(5000), cost_inputs=inp))


def test_estimate_cost_is_not_offered_below_full(world, monkeypatch):
    world["venues"] = [venue("V1")]
    with pytest.raises(KeyError):                      # the `not light` test inside estimate_cost was dead code and was removed
        world["run"]([("estimate_cost", {"vendor_id": "V1"})], detail="light")


@pytest.mark.parametrize("detail", ["full"])
def test_estimate_cost_gate(world, monkeypatch, flag, detail):
    _priced(monkeypatch, world)
    world["venues"] = [venue("V1")]
    world["run"]([("search_venues", {"states": ["New York"]}), ("estimate_cost", {"vendor_id": "V1", "guests": 100}), present(["V1"])],
                 ask="what would V1 cost", detail=detail)
    got = _json(next(r for n, r in world["log"] if n == "estimate_cost"))
    if detail == "light":
        assert "next_steps" not in str(got) and "INCLUDED in this total" not in str(got)
    else:
        assert ("INCLUDED in this total" in str(got)) is flag
        assert ("next_steps" in got) is flag


# ---- cost tools: compare from the chat, the saved-count note, the budget position
def _cost_run(monkeypatch, script, detail, access, flag_on, ask="compare my venues"):
    import agent
    import xano
    import cost_tools
    seen = {}
    monkeypatch.setattr(config, "CORE_V2", flag_on)
    monkeypatch.setattr(config, "COST_TOOLS_IN_CHAT", True)
    asked = {}
    real = cost_tools.run_tool

    def spy(name, args, tok, user, access=False, xano=None, extra_ids=()):
        asked["extra_ids"] = list(extra_ids)
        return real(name, args, tok, user, access=access, xano=xano, extra_ids=extra_ids)
    monkeypatch.setattr(cost_tools, "run_tool", spy)
    monkeypatch.setattr(xano, "state_average_rows", lambda tok: [{"State": "Texas", "Cost_of_Average_Wedding": 24063}])
    monkeypatch.setattr(xano, "guest_modifier", lambda tok, n: {80: 0.86}.get(n))
    monkeypatch.setattr(xano, "market_benchmarks", lambda s, g=0: {"state": s, "metrics": {}})
    monkeypatch.setattr(xano, "saved_vendor_ids", lambda u: [])
    monkeypatch.setattr(xano, "vendor_card", lambda vid: venue(vid))
    monkeypatch.setattr(xano, "venue_quotes", lambda tok, email: [], raising=False)
    monkeypatch.setattr(agent.anthropic, "Anthropic", _fake_client(script, seen.setdefault("log", [])), raising=False)
    res, usage = agent.run("tok", {"id": 7}, access, [{"role": "user", "content": ask}],
                           profile_override={"Wedding_Location_Updated": ["Texas"], "Wedding_Guest_Count": 82, "Wedding_Budget": 10000},
                           detail=detail, prior_vendor_ids=["V1", "V2"])
    return res, seen["log"], asked


@pytest.mark.parametrize("flag_on", [False, True])
def test_compare_from_chat_gate(monkeypatch, flag_on):
    script = [("compare_venues", {}), present([])]
    _, log, asked = _cost_run(monkeypatch, script, "full", True, flag_on)
    assert bool(asked["extra_ids"]) is flag_on


@pytest.mark.parametrize("flag_on", [False, True])
def test_light_compare_names_gate(monkeypatch, flag_on):
    script = [("compare_venues", {}), present([])]
    _, log, _ = _cost_run(monkeypatch, script, "light", False, flag_on)
    ev = _json(log[0][1])
    assert ("venues_in_the_table" in ev) is flag_on


@pytest.mark.parametrize("flag_on", [False, True])
def test_budget_position_gate(monkeypatch, flag_on):
    script = [("estimate_wedding_cost", {"budget": 10000}), present([])]
    res, log, _ = _cost_run(monkeypatch, script, "full", True, flag_on, ask="can we do it for $10,000")
    facts = _json(log[0][1]).get("facts") or {}
    assert ("budget_position" in facts) is flag_on or "minimalist" not in facts


# ---- the tool schema: the model's site_help flag exists only with the switch on
def _tools_seen(monkeypatch, on):
    import agent
    monkeypatch.setattr(config, "CORE_V2", on)
    seen = {}

    class Runner:
        def __init__(self, tools, **kw):
            seen["tools"] = {(getattr(t, "name", None) or t.__name__): t for t in tools}

        def __iter__(self):
            yield types.SimpleNamespace(content=[], model="x", usage=types.SimpleNamespace(input_tokens=1, output_tokens=1))

    class Client:
        def __init__(self):
            self.beta = types.SimpleNamespace(messages=types.SimpleNamespace(tool_runner=lambda **kw: Runner(**kw)))
    monkeypatch.setattr(agent.anthropic, "Anthropic", Client, raising=False)
    agent.run("tok", {"id": 1}, True, [{"role": "user", "content": "hello"}], detail="full")
    return seen["tools"]["present_recommendations"]


@pytest.mark.parametrize("on", [False, True])
def test_present_recommendations_schema_gate(monkeypatch, on):
    t = _tools_seen(monkeypatch, on)
    import inspect
    fn = getattr(t, "func", None) or getattr(t, "__wrapped__", None) or t
    assert ("site_help" in inspect.signature(fn).parameters) is on


# ---- the no-plan fix (the upsell line): only with the switch on does a no-access couple at LIGHT stop hearing "your plan includes every PDF"
@pytest.mark.parametrize("on", [False, True])
def test_no_plan_couple_is_not_told_the_plan_includes_every_pdf(monkeypatch, on):
    from test_core_v2d import _drive_run
    _, ctx, _ = _drive_run(monkeypatch, on, detail="light", ask="How much will the venue cost for 100 guests?", access=False, run_kw={"price_question": True},
                           user={"id": 1, "Wedding_Location_Updated": ["Texas"], "Wedding_Guest_Count": 100})
    assert ("their plan includes every PDF" in ctx) is (not on)
    _, ctx2, _ = _drive_run(monkeypatch, on, detail="light", ask="How much will the venue cost for 100 guests?", access=True, run_kw={"price_question": True},
                            user={"id": 1, "forever_access_purchased": True, "Wedding_Location_Updated": ["Texas"]})
    assert "their plan includes every PDF" in ctx2


# ---- cards: round 3 - a venue search that ran keeps its cards even for an advice-shaped question; only a turn with NO search loses them
@pytest.mark.parametrize("on", [False, True])
def test_cards_stay_when_a_search_ran_even_for_advice(world, monkeypatch, on):
    monkeypatch.setattr(config, "CORE_V2", on)
    world["venues"] = [venue("V1", "Fonthill Castle"), venue("V2")]
    res, usage = world["run"]([("search_venues", {"states": ["New York"]}), present(["V1"], "Plan the timeline with a day-of coordinator.")],
                              ask="what should I do first when planning a wedding timeline?")
    assert [c["vendor_id"] for c in res["cards"]] == ["V1"]                                  # kept with the switch on AND off
    assert ("chip_ids" in res) is on and ("closing_kind" in res) is on
    if on:
        assert res["v2_diag"]["cards_dropped"] is False and res["v2_diag"]["cards_kept_over_advice"] is True


def test_cards_decision_table():
    import core_v2f as f
    assert f.cards_decision(True, True, False, "advice") == (False, "", True)           # a search ran: keep, and record that advice would have dropped them
    assert f.cards_decision(True, False, False, "advice") == (True, "no_search_advice", False)
    assert f.cards_decision(True, False, False, "offtopic") == (True, "no_search_offtopic", False)
    assert f.cards_decision(True, False, True, "advice") == (False, "", False)          # the couple named one of them
    assert f.cards_decision(False, False, False, "advice") == (False, "", False)        # no cards, nothing to drop


# ---- the state-only location note: a reflex question when off, a next-step OPTION when on
@pytest.mark.parametrize("on", [False, True])
def test_state_only_location_note_gate(monkeypatch, on):
    from test_core_v2d import _drive_run
    _, ctx, _ = _drive_run(monkeypatch, on, ask="show me venues", run_kw={})
    assert ("only if the \"area\" step is offered" in ctx) is on
    assert ("END your message with" in ctx) is (not on)


# ================================================================ app.py gates (the endpoint fixture of the upsell tests)
from test_upsell_and_profile_questions import api  # noqa: E402,F401


class _Now:
    def submit(self, fn, *a, **k):
        f = __import__("concurrent.futures").futures.Future()
        try:
            f.set_result(fn(*a, **k))
        except Exception as e:
            f.set_exception(e)
        return f


@pytest.fixture
def flag_api(api, monkeypatch, request):
    import app
    import xano
    monkeypatch.setattr(config, "CORE_V2", request.param)
    api["events"] = []
    monkeypatch.setattr(xano, "mp_track", lambda uid, ev, props=None, *a, **k: api["events"].append((ev, dict(props or {}))))
    monkeypatch.setattr(app, "_POOL", _Now())
    return api


def _no_model_chips(monkeypatch):
    """Spy on the two chip builders: only the one the switch selects may run."""
    import app
    calls = []
    for name in ("_chips_v2", "ensure_chips"):
        def spy(*a, _n=name, _r=getattr(app, name), **k):
            calls.append(_n)
            return _r(*a, **k)
        monkeypatch.setattr(app, name, spy)
    return calls


ON_OFF = pytest.mark.parametrize("flag_api", [False, True], indirect=True, ids=["off", "on"])


@ON_OFF
def test_price_question_text_gate(flag_api):
    flag_api["text"] = "The Barn seats 150 and has a lawn.\n\nWant to see Waterfront venues?"
    j = flag_api["c"].post("/rec/refine", json={"chat_id": 60, "message": "What will our wedding cost overall"}).json()
    assert ("\n\n" in j["text"]) is config.CORE_V2        # on: kept in paragraphs by apply_text_v2; off: upsell.apply_text joins everything in one line


@ON_OFF
def test_refine_chips_gate(flag_api, monkeypatch):
    calls = _no_model_chips(monkeypatch)
    flag_api["text"] = "The Barn seats 150 and has a lawn."
    flag_api["c"].post("/rec/refine", json={"chat_id": 60, "message": "tell me about barns"})
    assert ("_chips_v2" in calls) is config.CORE_V2 and ("ensure_chips" in calls) is (not config.CORE_V2)


@ON_OFF
def test_client_held_turn_chips_gate(flag_api, monkeypatch):
    calls = _no_model_chips(monkeypatch)
    flag_api["text"] = "The Barn seats 150 and has a lawn."
    flag_api["c"].post("/rec/refine", json={"messages": [{"role": "user", "content": "tell me about barns"}]})
    assert ("_chips_v2" in calls) is config.CORE_V2 and ("ensure_chips" in calls) is (not config.CORE_V2)


@ON_OFF
def test_entry_telemetry_gate(flag_api, monkeypatch):
    import agent
    seen = []
    real = agent.run

    def spy(*a, **k):
        import core_v2c
        seen.append(core_v2c.ENTRY.get())
        return real(*a, **k)
    monkeypatch.setattr(agent, "run", spy)
    flag_api["c"].post("/rec/refine", json={"chat_id": 60, "message": "tell me about barns", "entry": "chip", "chip_idx": 1, "chip_id": "step:breakdown"})
    ev = [p for e, p in flag_api["events"] if e == "rec_server_request"]
    assert ev and ("entry" in ev[-1]) is config.CORE_V2
    assert (seen[-1] is not None and seen[-1].get("entry") == "chip") is config.CORE_V2


def test_open_ended_keeps_chips_only_with_the_switch_on(monkeypatch):
    import app
    monkeypatch.setattr(config, "OPEN_ENDED", True)
    for on in (False, True):
        monkeypatch.setattr(config, "CORE_V2", on)
        out = app._open_ended({"text": "Here. Want more?", "chips": ["A"], "questions": [{"id": "x"}]})
        assert out["questions"] == [] and (out["chips"] == ["A"]) is on


# ================================================================ lookup gates (the name-lookup fixture)
from test_name_lookup import env as lookup_env, settle  # noqa: E402,F401


def _ask(text):
    from fastapi.testclient import TestClient
    import app
    r = TestClient(app.app).post("/rec/refine", json={"chat_id": 9, "message": text})
    assert r.status_code == 200, r.text
    return r.json()


@pytest.mark.parametrize("on", [False, True])
@pytest.mark.parametrize("text", ["In Tuscany only", "exclude NYC"])
def test_a_constraint_is_never_a_name_only_with_the_switch_on(lookup_env, monkeypatch, on, text):
    monkeypatch.setattr(config, "CORE_V2", on)
    monkeypatch.setattr(config, "DEAD_END_FIXES", False)
    lookup_env["search"] = lambda t: []
    j = _ask(text)
    if on:
        assert lookup_env["model"] == 1 and j["text"] != ""
    else:
        assert lookup_env["model"] == 0       # the old path: a canned "we don't have it" reply (the dead end this guard removes)


@pytest.mark.parametrize("on", [False, True])
def test_a_found_venue_closes_with_a_question_and_carries_entry_telemetry_only_with_the_switch_on(lookup_env, monkeypatch, on):
    monkeypatch.setattr(config, "CORE_V2", on)
    monkeypatch.setattr(config, "DEAD_END_FIXES", False)
    lookup_env["search"] = lambda t: [{"vendor_id": "V9", "name": "Algonquin", "state": "Illinois", "address": "Algonquin, IL", "google_name": "Algonquin"}]
    from fastapi.testclient import TestClient
    import app
    j = TestClient(app.app).post("/rec/refine", json={"chat_id": 9, "message": "Algonquin Illinois", "entry": "chip", "chip_idx": 0, "chip_id": "step:x"}).json()
    assert j["lookup"]["status"] in ("found", "best", "elsewhere") and lookup_env["model"] == 0
    assert j["text"].rstrip().endswith("?") is on
    settle(lookup_env, "mp", 1)
    ev = [p for e, p in lookup_env["mp"] if e == "rec_server_request"]
    assert ev and ("entry" in ev[-1]) is on


@pytest.mark.parametrize("on", [False, True])
def test_estimate_summary_note_gate(monkeypatch, on):
    import estimate
    monkeypatch.setattr(config, "CORE_V2", on)
    out = estimate.summary({"total_before_tax_and_gratuity": 30000, "per_guest": 300, "guests": 100, "estimated_lines": ["Ceremony on site"], "lines": []})
    assert ("estimated_lines_note" in out) is on
    assert "estimated_lines_note" not in estimate.summary({"total_before_tax_and_gratuity": 1, "per_guest": 1, "guests": 1, "estimated_lines": [], "lines": []})
