"""Read first (ASKED_FOR_LIST=1): the team list carries only names that read as a venue and were asked for by two accounts or
are a listing's name; every other name goes to the owner's own DM with a yes / no; private text is shown to nobody. Every name
is made up."""
import types

import pytest

import asked_for
import config
import interactions
import trends
from proposals import Store
from test_weekly_asked_for_list_1226 import (NOW, TsSlack, bot, chans, ev, listing, notice, row, run, watcher)  # noqa: F401
from test_v2 import OWNER

TEAM = "CDIG"


@pytest.fixture(autouse=True)
def _on(chans, monkeypatch):
    monkeypatch.setenv("ASKED_FOR_LIST", "1")
    monkeypatch.setenv("FEEDBACK_WATCH", "1")


def post(messages=(), log=(), b=None):
    b = b or bot(list(messages), list(log))
    b.slack.posts.clear()
    assert trends.run_digest(b, NOW).endswith(":ok")
    team = "\n".join(p["text"] for p in b.slack.posts if p["channel"] == TEAM)
    owner = "\n".join(str(p.get("blocks")) for p in b.slack.posts if p["channel"] == config.owner_user_id())
    assert {p["channel"] for p in b.slack.posts} <= {TEAM, config.owner_user_id()}
    return b, team, owner


def two(name, **kw):
    return [row(name, 91001, **kw), row(name, 91002, **kw)]


def test_two_accounts_and_a_venue_name_reach_the_team():
    _b, team, owner = post(log=two("zorblat barn"))
    assert "Zorblat Barn: 2 couples" in team and owner == ""


def test_one_account_is_held_for_the_owner():
    _b, team, owner = post(log=[row("zorblat barn")])
    assert "Zorblat" not in team and "Zorblat Barn: 1 couple" in owner
    assert "1 asked-for name is waiting for the owner" in team


@pytest.mark.parametrize("name", [
    "pat roe", "pat roe farmer", "the foundry", "wedding barn", "cheap barn near the lake", "garden party for pat",
    "pat and sam barn", "texas barn", "barn 1890"])
def test_two_accounts_are_not_enough_without_a_venue_name(name):
    _b, team, _owner = post(log=two(name))
    assert "• None." in team
    assert not any(line.startswith("•") and " couple" in line for line in team.splitlines() if "Venue not" not in line)


def test_a_listed_name_reaches_the_team_spelled_as_we_spell_it():
    b = bot([], [row("zorblat barn")])
    b.xano.rows = lambda tid: (b.xano.log, False) if tid == 91 else ([listing("The ZorBlat Barn", "Maine")], False)
    _b, team, owner = post(b=b)
    assert "The ZorBlat Barn: 1 couple (we may already list it)" in team and owner == ""


@pytest.mark.parametrize("text", [
    "Hi this is Pat and we want a barn", "my name is Pat Roe barn", "pat roe gmail dot com", "pat at roe dot example",
    "call Pat fifty five twelve", "Pat 555 0199", "is there anything near Pat", "Pat Roe barn $9000",
    "www.patroebarn.example", "pat.roe@example.org"])
def test_private_text_is_shown_to_nobody(text):
    for kw in ({"messages": [notice(text)]}, {"log": two(text)}, {"log": two(text.lower())}):
        _b, team, owner = post(**kw)
        assert "Pat" not in team + owner and "pat" not in (team + owner).lower().replace("path", "")


@pytest.mark.parametrize("text", ["pat and sam", "oak and ivy barn", "Oak & Ivy Barn"])
def test_a_refused_name_that_is_not_private_goes_to_the_owner_only(text):
    _b, team, owner = post(log=two(text))
    assert "• None." in team and text.lower() not in team.lower() and "ivy barn" not in team.lower()
    assert text.split()[0].lower() in owner.lower()


@pytest.mark.parametrize("text", ["Oak and Ivy Barn", "Oak & Ivy Barn", "Pat and Sam"])
@pytest.mark.parametrize("triage", ["1", "0"])
def test_a_refused_notice_keeps_the_old_path(monkeypatch, text, triage):
    """With ASKED_FOR_LIST off and on, the same thing happens to a name the list refuses."""
    monkeypatch.setenv("FEEDBACK_VENUE_REQUESTS", triage)
    got = {}
    for flag in ("0", "1"):
        monkeypatch.setenv("ASKED_FOR_LIST", flag)
        w, slack, _store = watcher()
        w.claude = types.SimpleNamespace(propose_fix=lambda t: ({"kind": "none"}, 0.0))
        got[flag] = (w.handle(ev(notice(text))), len(slack.posts))
    assert got["1"] == got["0"] and "to-list" not in got["1"][0]


@pytest.mark.parametrize("triage", ["1", "0"])
def test_private_text_in_a_notice_makes_no_card(monkeypatch, triage):
    monkeypatch.setenv("FEEDBACK_VENUE_REQUESTS", triage)
    w, slack, _store = watcher()
    w.claude = types.SimpleNamespace(propose_fix=lambda t: ({"kind": "none"}, 0.0))
    assert "to-list" in w.handle(ev(notice("my name is Pat"))) and slack.posts == []


def test_an_owner_id_that_cannot_get_a_dm_keeps_the_card(monkeypatch):
    monkeypatch.setenv("QA_OWNER_USER_ID", "someone")
    assert config.asked_for_list_will_post() is False


def press(b, aid, hid, user=OWNER, blocks=None):
    it = interactions.Interactions(slack=b.slack, store=b.store, apply_fns={}, sweep=False)
    return it.handle({"type": "block_actions", "user": {"id": user}, "channel": {"id": "DOWNER"},
                      "message": {"ts": "5.5", "text": "Asked-for names", "blocks": blocks or []},
                      "actions": [{"action_id": aid, "value": hid}]})


def _buttons(b):
    return next(p["blocks"] for p in b.slack.posts if p["channel"] == config.owner_user_id())


def test_yes_shows_it_next_week_no_keeps_it_private(monkeypatch):
    log = [row("the foundry", 91001), row("pat and sam", 91002)]
    b, team, _owner = post(log=log)
    assert "Foundry" not in team
    blocks = _buttons(b)
    ids = {x["value"]: blocks[i - 1]["text"]["text"] for i, block in enumerate(blocks) if block["type"] == "actions"
           for x in block["elements"][:1]}
    foundry = next(k for k, t in ids.items() if "Foundry" in t)
    pair = next(k for k in ids if k != foundry)
    assert press(b, asked_for.ACTION_YES, foundry, blocks=blocks) == "asked:yes"
    assert press(b, asked_for.ACTION_NO, pair, blocks=blocks) == "asked:no"
    _b, team, owner = post(b=b)
    assert "Foundry: 1 couple" in team and "pat and sam" not in team.lower() and owner == ""


def test_only_the_owner_can_answer():
    b, _team, _owner = post(log=[row("zorblat barn")])
    hid = _buttons(b)[2]["elements"][0]["value"]
    assert press(b, asked_for.ACTION_YES, hid, user="UKATE") == "denied:not-owner"
    assert not b.store.meta(asked_for.REVIEW_META)
    assert press(b, asked_for.ACTION_YES, "nope") == "asked:unknown"


def test_a_failed_team_post_sends_nothing_to_the_owner():
    b = bot([], [row("zorblat barn")])
    calls = []

    def fail(method, *a, **k):
        calls.append(k.get("channel"))
        return {"ok": False, "error": "nope", "messages": []} if method == "chat.postMessage" else {"ok": True, "messages": []}
    b.slack._call = fail
    assert trends.run_digest(b, NOW).endswith(":nope")
    assert config.owner_user_id() not in calls


def test_many_held_names_stay_within_slacks_limits():
    letters = "abcdefghij"
    log = [row(f"{x}{y}zor {y}{x}blat", 91001) for x in letters for y in letters][:100]
    log += [row(f"{x}{y}quib {y}{x}mot", 91001) for x in letters for y in letters][:30]
    b, team, _owner = post(log=log)
    dms = [p for p in b.slack.posts if p["channel"] == config.owner_user_id()]
    assert len(dms) == 5 and all(len(p["blocks"]) <= 50 for p in dms)
    assert "30 more did not fit" in dms[0]["text"] and "130 asked-for names are waiting" in team


def test_long_team_list_threads_and_saves(monkeypatch):
    words = ["alder", "birch", "cedar", "dogwood", "elm", "fir", "gingko", "hazel", "ironwood", "juniper"]
    log = [row(f"{a} {b} pavilion", u) for a in words for b in words for u in (91001, 91002)]
    log += [row(f"{a} {b} longwinded conservatory gardens", u) for a in words for b in words for u in (91001, 91002)]
    b, team, owner = post(log=log)
    first, rest = b.slack.posts[0], b.slack.posts[1:]
    assert rest and owner == "" and all(p["thread_ts"] == "1.1" for p in rest)
    assert all(len(p["text"]) <= 3900 for p in b.slack.posts) and team.count(": 2 couples") == 200
    assert len(b.store.meta(asked_for.META)["shown"]) == 200


def test_switch_off_sends_nothing_to_the_owner(monkeypatch):
    monkeypatch.delenv("ASKED_FOR_LIST")
    b = bot([notice("Zorblat Barn")], [row("mooncalf lodge")])
    _b, team, owner = post(b=b)
    assert owner == "" and "Mooncalf" not in team and "add-to-list card" in team
