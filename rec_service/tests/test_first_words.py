"""REC_FIRST_WORDS (2026-12-12): first words of an answer sooner. Off = nothing changes. No network, no model.

Covers: (1) the flag is off by default; (2) the login cache on GET /rec/progress cannot cross accounts (wrong token,
another user's request id, expired entry, failed login never cached); (3) the streamed answer text equals the
non-streamed answer for the same recorded chunks, whatever the field order or chunk size; (4) the message-first rule
and eager streaming are sent only with the flag."""
import json
import types

import pytest
from fastapi.testclient import TestClient

import agent
import app as appmod
import config
import progress
import progress_auth
import xano
from test_speed_flags import ASK, USER, world  # noqa: F401  (world is a fixture)


@pytest.fixture(autouse=True)
def fresh():
    progress.reset()
    progress_auth.reset()
    yield
    progress.reset()
    progress_auth.reset()


# ---------------------------------------------------------------- flag

def test_flag_is_off_by_default():
    assert config.FIRST_WORDS is False
    assert 1.0 <= config.FIRST_WORDS_AUTH_TTL_S <= 59.0


# ---------------------------------------------------------------- login cache

class FakeXano:
    """auth/me stand-in: token -> user row; counts calls."""
    def __init__(self, users):
        self.users, self.calls = users, []

    def __call__(self, token):
        self.calls.append(token)
        u = self.users.get(token)
        return dict(u) if u else None


@pytest.fixture
def client(monkeypatch):
    fx = FakeXano({"tokA": {"id": 1}, "tokB": {"id": 2}})
    monkeypatch.setattr(xano, "verify_user", fx)
    monkeypatch.setattr(appmod.photo_first, "seen", lambda u: None)
    return TestClient(appmod.app), fx


def _poll(c, rid, tok):
    return c.get("/rec/progress/" + rid, headers={"Authorization": "Bearer " + tok})


def test_flag_off_checks_login_on_every_poll(client):
    c, fx = client
    progress.start("r1", 1)
    for _ in range(4):
        assert _poll(c, "r1", "tokA").status_code == 200
    assert len(fx.calls) == 4


def test_flag_on_checks_login_once_per_answer(client, monkeypatch):
    monkeypatch.setattr(config, "FIRST_WORDS", True)
    c, fx = client
    progress.start("r1", 1).text("Hello there")
    bodies = [_poll(c, "r1", "tokA").json() for _ in range(6)]
    assert len(fx.calls) == 1
    assert all(b["text"] == "Hello there" for b in bodies)


def test_wrong_token_is_never_served_from_another_tokens_entry(client, monkeypatch):
    monkeypatch.setattr(config, "FIRST_WORDS", True)
    c, fx = client
    progress.start("r1", 1)
    assert _poll(c, "r1", "tokA").status_code == 200       # caches (tokA, r1)
    assert _poll(c, "r1", "tokWRONG").status_code == 401   # same request id, bad token: goes to Xano, refused
    assert _poll(c, "r1", "").status_code == 401
    assert fx.calls == ["tokA", "tokWRONG"] or fx.calls == ["tokA", "tokWRONG", ""]
    assert _poll(c, "r1", "tokWRONG").status_code == 401   # a failure is never cached
    assert fx.calls.count("tokWRONG") == 2


def test_other_users_request_id_stays_404_even_with_a_cached_login(client, monkeypatch):
    monkeypatch.setattr(config, "FIRST_WORDS", True)
    c, fx = client
    progress.start("rA", 1).text("A's private answer")
    progress.start("rB", 2)
    assert _poll(c, "rB", "tokA").status_code == 404       # A's valid token, B's request id
    assert _poll(c, "rB", "tokA").status_code == 404       # again, now from the cache: still 404
    assert _poll(c, "rA", "tokB").status_code == 404       # B's token on A's request: 404, never A's text
    assert "A's private answer" not in _poll(c, "rA", "tokB").text
    assert _poll(c, "rA", "tokA").json()["text"] == "A's private answer"


def test_cached_login_is_per_request_id(client, monkeypatch):
    monkeypatch.setattr(config, "FIRST_WORDS", True)
    c, fx = client
    progress.start("r1", 1)
    progress.start("r2", 1)
    _poll(c, "r1", "tokA")
    _poll(c, "r2", "tokA")                                  # new request id: a fresh Xano check
    assert len(fx.calls) == 2


def test_expired_entry_goes_back_to_xano(client, monkeypatch):
    monkeypatch.setattr(config, "FIRST_WORDS", True)
    c, fx = client
    progress.start("r1", 1)
    clock = {"t": 1000.0}
    monkeypatch.setattr(progress_auth.time, "monotonic", lambda: clock["t"])
    _poll(c, "r1", "tokA")
    clock["t"] += config.FIRST_WORDS_AUTH_TTL_S - 1
    _poll(c, "r1", "tokA")
    assert len(fx.calls) == 1                               # still inside the window
    clock["t"] += 2
    _poll(c, "r1", "tokA")
    assert len(fx.calls) == 2                               # expired: checked again (hits do not renew it)


def test_revoked_token_is_refused_after_expiry(client, monkeypatch):
    monkeypatch.setattr(config, "FIRST_WORDS", True)
    c, fx = client
    progress.start("r1", 1)
    clock = {"t": 50.0}
    monkeypatch.setattr(progress_auth.time, "monotonic", lambda: clock["t"])
    assert _poll(c, "r1", "tokA").status_code == 200
    del fx.users["tokA"]                                    # revoked at Xano
    assert _poll(c, "r1", "tokA").status_code == 200        # up to the window it is still served (documented)
    clock["t"] += 60
    assert _poll(c, "r1", "tokA").status_code == 401


def test_ttl_is_capped_under_60_seconds():
    progress_auth.put("t", "r", {"id": 1}, 3600, now=0)
    assert progress_auth.get("t", "r", now=58.9) == {"id": 1}
    assert progress_auth.get("t", "r", now=59.1) is None


def test_cache_only_stores_successful_checks_and_never_a_blank_request():
    progress_auth.put("t", "r", None, 30, now=0)
    progress_auth.put("t", "r", {}, 30, now=0)
    progress_auth.put("t", "", {"id": 1}, 30, now=0)
    progress_auth.put("", "r", {"id": 1}, 30, now=0)
    assert progress_auth.get("t", "r", now=1) is None and progress_auth.get("t", "", now=1) is None


def test_store_is_bounded():
    for i in range(progress_auth.MAX_ENTRIES + 50):
        progress_auth.put("t%d" % i, "r", {"id": i}, 30, now=0)
    assert len(progress_auth._entries) <= progress_auth.MAX_ENTRIES


# ---------------------------------------------------------------- the streamed text equals the non-streamed text

def _ev(**kw):
    return types.SimpleNamespace(**kw)


class _Stream:
    def __init__(self, events, final):
        self._events, self._final = events, final

    def __iter__(self):
        return iter(self._events)

    def get_final_message(self):
        return self._final


class _Prog:
    def __init__(self):
        self.texts = []

    def text(self, t):
        self.texts.append(t)


RECORDED = {   # a recorded present_recommendations input, with characters that need JSON escapes
    "message": "Pecan Springs leads at about $146 a guest.\n\"Barn\" feel, café-style — your call.",
    "vendor_ids": ["V1", "V2", "V3"],
    "reasons": ["Cheapest of the three", "Closest to you", "Most dates"],
    "chips": ["Cheaper options", "Barn / Ranch venues"],
    "sources": [{"label": "Pecan Springs pricing PDF on Tulle (2025)"}],
}


def _events_for(inp, size):
    raw = json.dumps(inp, ensure_ascii=False)
    chunks = [raw[i:i + size] for i in range(0, len(raw), size)]
    evs = [_ev(type="content_block_start", content_block=_ev(type="tool_use", name="present_recommendations"))]
    evs += [_ev(type="content_block_delta", delta=_ev(type="input_json_delta", partial_json=c)) for c in chunks]
    return evs + [_ev(type="message_stop")]


@pytest.mark.parametrize("size", [1, 3, 7, 40, 10000])
@pytest.mark.parametrize("message_first", [True, False])
def test_streamed_text_equals_non_streamed_message(size, message_first):
    inp = dict(RECORDED) if message_first else {k: RECORDED[k] for k in ("vendor_ids", "reasons", "chips", "sources", "message")}
    final = _ev(content=[_ev(type="tool_use", name="present_recommendations", input=json.loads(json.dumps(inp)))])
    prog = _Prog()
    out = agent._drain_stream(_Stream(_events_for(inp, size), final), prog)
    assert out is final                                       # the finished message is returned untouched
    assert prog.texts and prog.texts[-1] == final.content[0].input["message"] == RECORDED["message"]
    # every published text is a prefix of the final message: nothing is shown that is later taken back
    assert all(RECORDED["message"].startswith(t) for t in prog.texts)
    assert len(set(prog.texts)) == len(prog.texts)


def test_message_first_gives_text_before_the_other_fields_are_written():
    raw_first = json.dumps(RECORDED)
    raw_last = json.dumps({k: RECORDED[k] for k in ("vendor_ids", "reasons", "chips", "sources", "message")})
    cut_first = raw_first.index('"vendor_ids"')
    cut_last = raw_last.index('"message"')
    assert agent.partial_message(raw_first[:cut_first]) == RECORDED["message"]      # whole answer before any card field
    assert agent.partial_message(raw_last[:cut_last]) == ""                          # message last: nothing to show yet


# ---------------------------------------------------------------- what the flag changes in the request

class _Tr:
    def set(self, l): pass
    def text(self, t): pass
    def cancelled(self): return False
    def check(self): pass
    def finish(self, s="done"): pass


def test_flag_adds_message_first_rule_and_eager_stream_only_when_on(world, monkeypatch):
    seen = {}
    real_bt = agent.beta_tool

    def bt(*a, **kw):
        if kw.get("eager_input_streaming"):
            seen["eager"] = True
            return lambda f: f
        return real_bt(*a, **kw) if a else (lambda f: real_bt(f))
    monkeypatch.setattr(agent, "beta_tool", bt)
    monkeypatch.setattr(config, "STREAM_TEXT", True)
    monkeypatch.setattr(agent, "_drain_stream", lambda item, prog: item)
    agent.run("tok", USER, True, ASK, detail="full", progress=_Tr())
    off_system = world["kw"]["system"]
    assert "eager" not in seen and agent.MESSAGE_FIRST_RULE not in off_system[0]["text"]
    monkeypatch.setattr(config, "FIRST_WORDS", True)
    agent.run("tok", USER, True, ASK, detail="full", progress=_Tr())
    on_system = world["kw"]["system"]
    assert seen.get("eager") is True
    assert on_system[0]["text"] == off_system[0]["text"] + "\n\n" + agent.MESSAGE_FIRST_RULE


def test_flag_changes_nothing_for_a_turn_that_is_not_streamed(world, monkeypatch):
    seen = {}
    monkeypatch.setattr(config, "FIRST_WORDS", True)
    monkeypatch.setattr(config, "STREAM_TEXT", True)
    real_bt = agent.beta_tool

    def bt(*a, **kw):
        if kw.get("eager_input_streaming"):
            seen["eager"] = True
        return real_bt(*a, **kw) if a else (lambda f: real_bt(f))
    monkeypatch.setattr(agent, "beta_tool", bt)
    agent.run("tok", USER, True, ASK, detail="full")          # no tracker: not streamed
    assert "eager" not in seen and agent.MESSAGE_FIRST_RULE not in world["kw"]["system"][0]["text"]
