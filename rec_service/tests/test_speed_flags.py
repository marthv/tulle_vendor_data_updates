"""Speed flags (2026-12-07): REC_CACHE_TTL, REC_PARALLEL_TOOLS, REC_EAGER_STREAM, REC_HTTP_SESSION. Every flag defaults to
today's behaviour; with a flag on, the answer (cards, "Show 3 more", filters) is the same and only the wait changes.
No network, no model: xano and the tool runner are stubbed."""
import copy
import json
import pathlib
import sys
import threading
import time
import types

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent))

import pytest  # noqa: E402

import agent  # noqa: E402
import config  # noqa: E402
import xano  # noqa: E402

USER = {"id": 7, "Wedding_Location_Updated": ["New York"], "Wedding_Guest_Count": 120, "Wedding_Budget": 60000}
ASK = [{"role": "user", "content": "Show me venues in three states."}]
STATES = ["New York", "New Jersey", "Texas"]


# ---------------------------------------------------------------- defaults and small helpers

def test_every_speed_flag_defaults_to_todays_behaviour():
    assert config.CACHE_TTL == "" and config.PARALLEL_TOOLS is False
    assert config.EAGER_STREAM is False and config.HTTP_SESSION is False


def test_system_cache_control_default_and_one_hour(monkeypatch):
    assert agent.system_cache_control() == {"type": "ephemeral"}
    monkeypatch.setattr(config, "CACHE_TTL", "1h")
    assert agent.system_cache_control() == {"type": "ephemeral", "ttl": "1h"}
    monkeypatch.setattr(config, "CACHE_TTL", "5m")      # anything but "1h" is the default
    assert agent.system_cache_control() == {"type": "ephemeral"}


def test_claude_client_is_new_per_call_by_default_and_shared_with_the_flag(monkeypatch):
    made = []
    monkeypatch.setattr(agent.anthropic, "Anthropic", lambda: made.append(1) or object(), raising=False)
    monkeypatch.setattr(agent, "_CLIENT", None)
    a, b = agent.claude_client(), agent.claude_client()
    assert a is not b and len(made) == 2
    monkeypatch.setattr(config, "HTTP_SESSION", True)
    c, d = agent.claude_client(), agent.claude_client()
    assert c is d and len(made) == 3
    monkeypatch.setattr(agent, "_CLIENT", None)


def test_xano_http_is_the_requests_module_by_default_and_one_pooled_session_with_the_flag(monkeypatch):
    import requests
    assert xano._http() is requests
    monkeypatch.setattr(config, "HTTP_SESSION", True)
    monkeypatch.setattr(xano, "_SESSION", None)
    s1, s2 = xano._http(), xano._http()
    assert s1 is s2 and isinstance(s1, requests.Session)
    assert s1.get_adapter("https://x.example").poolmanager.connection_pool_kw.get("maxsize", 32) >= 1
    monkeypatch.setattr(xano, "_SESSION", None)


def test_ordered_append_puts_parallel_appends_back_in_call_order():
    lst = agent._OrderedAppend()
    for idx, v in ((2, "c1"), (0, "a1"), (1, "b1"), (0, "a2"), (2, "c2"), (1, "a1")):
        agent._TAG.idx = idx
        lst.append(v)
    agent._TAG.idx = 0
    lst.settle(unique=True)
    assert list(lst) == ["a1", "a2", "b1", "c1", "c2"]
    plain = agent._OrderedAppend()
    for v in ("x", "y", "z"):
        plain.append(v)
    plain.settle()
    assert list(plain) == ["x", "y", "z"]


# ---------------------------------------------------------------- run(): parallel tools give the same answer, sooner

def venue(vid, state, addr):
    return {"vendor_id": vid, "vendor_idx": int(vid[1:]), "name": "Venue " + vid, "state": state, "address": addr,
            "venue_type": "Estate", "max_capacity_seated": 200, "venue_fee_range": [5000, 5000], "food_minimum": 0,
            "image": None, "description": ""}


def pricing():
    return {"guest_minimum": 0, "verdict": "", "headline": "", "source_note": "", "cost_inputs": None,
            "lines": [{"line": "Rental fee", "source": "venue", "vs_market": "typical", "amount": 5000, "pct": None,
                       "detail": ""}]}


class Msg:
    usage = types.SimpleNamespace(input_tokens=1, output_tokens=1, cache_read_input_tokens=0, cache_creation_input_tokens=0)
    model = "stub"

    def __init__(self, blocks):
        self.content = blocks


def tool_use(i, name, **inp):
    return types.SimpleNamespace(type="tool_use", id="t%d" % i, name=name, input=inp)


@pytest.fixture
def world(monkeypatch):
    st = {"active": 0, "peak": 0, "threads": set()}
    lock = threading.Lock()
    by_state = {"New York": ["V1", "V2"], "New Jersey": ["V3", "V4"], "Texas": ["V5", "V6"]}

    def search(token, *, states, page_size=8, **f):
        with lock:
            st["active"] += 1
            st["peak"] = max(st["peak"], st["active"])
            st["threads"].add(threading.get_ident())
        time.sleep(0.25)
        with lock:
            st["active"] -= 1
        vs = [venue(v, states[0], "1 Main St, Town, %s" % states[0]) for v in by_state[states[0]]]
        return {"total_matches": len(vs), "venues": copy.deepcopy(vs)}
    monkeypatch.setattr(xano, "search_venues", search)
    monkeypatch.setattr(xano, "venue_pricing", lambda tok, vid, paid: pricing())
    monkeypatch.setattr(xano, "market_benchmarks", lambda s, g=0: {"state": s, "metrics": {}})
    monkeypatch.setattr(xano, "saved_vendor_ids", lambda u: [])
    monkeypatch.setattr(xano, "vendor_card", lambda vid: venue(vid, "x", "y"))
    monkeypatch.setattr(xano, "geocode_city", lambda c, s: (_ for _ in ()).throw(RuntimeError("no geocoder")))

    class Runner:
        """Like the real runner: yields a turn, then runs ITS tool calls one after another when asked."""
        def __init__(self, tools, **kw):
            self.tools = {(getattr(t, "name", None) or getattr(t, "__name__", None)): t for t in tools}
            self.pending = []
            st["kw"] = kw

        def __iter__(self):
            self.pending = [tool_use(i, "search_venues", states=[s], guests=120) for i, s in enumerate(STATES)]
            yield Msg(self.pending)
            self.pending = [tool_use(9, "present_recommendations", message="Picks.", vendor_ids=["V1", "V3", "V5"],
                                     reasons=["a", "b", "c"], chips=["Cheaper options"])]
            yield Msg(self.pending)

        def generate_tool_call_response(self):
            for b in self.pending:
                fn = self.tools[b.name]
                fn = getattr(fn, "func", None) or fn
                fn(**b.input)
            self.pending = []

    class Client:
        def __init__(self):
            self.beta = types.SimpleNamespace(messages=types.SimpleNamespace(tool_runner=lambda **kw: Runner(**kw)))
    monkeypatch.setattr(agent.anthropic, "Anthropic", Client, raising=False)
    monkeypatch.setattr(agent, "_CLIENT", None)
    return st


def _key(res):
    return json.dumps({"cards": [c["vendor_id"] for c in res["cards"]], "more": [c["vendor_id"] for c in res["more_cards"]],
                       "filters": res["search_filters"], "text": res["text"]}, sort_keys=True)


def test_parallel_tools_same_answer_and_overlapping_calls(world, monkeypatch):
    t0 = time.time()
    off, usage_off = agent.run("tok", USER, True, ASK, detail="full")
    serial_s = time.time() - t0
    peak_off = world["peak"]
    world.update(peak=0, active=0, threads=set())
    monkeypatch.setattr(config, "PARALLEL_TOOLS", True)
    t0 = time.time()
    on, usage_on = agent.run("tok", USER, True, ASK, detail="full")
    par_s = time.time() - t0
    assert peak_off == 1 and world["peak"] == 3, "off: one search at a time; on: all three together"
    assert par_s < serial_s - 0.3
    assert _key(on) == _key(off)
    assert usage_on["searches"] == usage_off["searches"] == 3
    assert sorted(usage_on["tools_used"]) == sorted(usage_off["tools_used"])


def test_parallel_off_by_default_runs_in_the_runner_thread(world):
    agent.run("tok", USER, True, ASK, detail="full")
    assert world["peak"] == 1 and len(world["threads"]) == 1


def test_parallel_tools_never_for_free_couples(world, monkeypatch):
    monkeypatch.setattr(config, "PARALLEL_TOOLS", True)
    try:
        agent.run("tok", USER, False, ASK, detail="free")
    except Exception:
        pass   # free mode wraps the tools differently; the point is the pool is not used
    assert world["peak"] <= 1


def test_a_failing_parallel_tool_fails_like_a_serial_one(world, monkeypatch):
    monkeypatch.setattr(config, "PARALLEL_TOOLS", True)
    boom = {"n": 0}
    real = xano.search_venues

    def flaky(token, *, states, **kw):
        if states == ["Texas"]:
            boom["n"] += 1
            raise RuntimeError("ep119 down")
        return real(token, states=states, **kw)
    monkeypatch.setattr(xano, "search_venues", flaky)
    # search_venues retries once at page_size 20 on a failure, then the error reaches the runner (which reports it to
    # the model); here the stub runner has no such handler, so the run raises - same as with the flag off.
    with pytest.raises(RuntimeError):
        agent.run("tok", USER, True, ASK, detail="full")
    assert boom["n"] >= 1
    monkeypatch.setattr(config, "PARALLEL_TOOLS", False)
    with pytest.raises(RuntimeError):
        agent.run("tok", USER, True, ASK, detail="full")


# ---------------------------------------------------------------- run(): eager streaming and the 1h cache reach the call

def test_eager_stream_and_cache_ttl_are_sent_only_with_their_flags(world, monkeypatch):
    seen = {}
    real_bt = agent.beta_tool

    def bt(*a, **kw):
        if kw.get("eager_input_streaming"):
            seen["eager"] = True
            return lambda f: f
        return real_bt(*a, **kw) if a else (lambda f: real_bt(f))
    monkeypatch.setattr(agent, "beta_tool", bt)
    monkeypatch.setattr(config, "STREAM_TEXT", True)
    monkeypatch.setattr(agent, "_drain_stream", lambda item, prog: item)   # the stub runner yields finished messages

    class Tr:
        def set(self, l): pass
        def text(self, t): pass
        def cancelled(self): return False
        def check(self): pass
        def finish(self, s="done"): pass
    agent.run("tok", USER, True, ASK, detail="full", progress=Tr())
    assert "eager" not in seen
    assert world["kw"]["system"][0]["cache_control"] == {"type": "ephemeral"}
    monkeypatch.setattr(config, "EAGER_STREAM", True)
    monkeypatch.setattr(config, "CACHE_TTL", "1h")
    agent.run("tok", USER, True, ASK, detail="full", progress=Tr())
    assert seen.get("eager") is True
    assert world["kw"]["system"][0]["cache_control"] == {"type": "ephemeral", "ttl": "1h"}


def test_eager_stream_needs_a_streaming_turn(world, monkeypatch):
    seen = {}
    monkeypatch.setattr(config, "EAGER_STREAM", True)
    monkeypatch.setattr(config, "STREAM_TEXT", True)
    real_bt = agent.beta_tool

    def bt(*a, **kw):
        if kw.get("eager_input_streaming"):
            seen["eager"] = True
            return lambda f: f
        return real_bt(*a, **kw) if a else (lambda f: real_bt(f))
    monkeypatch.setattr(agent, "beta_tool", bt)
    agent.run("tok", USER, True, ASK, detail="full")          # no progress tracker: nothing is streamed to the page
    assert "eager" not in seen
