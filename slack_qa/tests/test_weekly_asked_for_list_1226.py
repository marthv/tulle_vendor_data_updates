"""The one weekly list of asked-for venues (ASKED_FOR_LIST=1; spec 2026-12-26 tulle-bot-tools, slice 7). Every name is
made up."""
import json
import tempfile
import types
from pathlib import Path

import pytest

import asked_for
import config
import feedback_watch
import reports
import trends
from fakes import FakeSlack
from proposals import Store

NOW = 1_800_000_000.0
DAY = 86400
INTERNAL = sorted(reports.DEFAULT_INTERNAL_IDS)[0]


def notice(name, user=91001, loc="", days=1, email="x@example.com"):
    where = f" ({loc})" if loc else ""
    return {"ts": str(NOW - days * DAY), "type": "message",
            "text": f"*Venue not in Tulle* - user {user} ({email}) asked for *{name}*{where}"}


def row(name, user=91001, days=1, outcome="not_found", state="", typed="", source="model_search"):
    return {"user_id": user, "created_at": int((NOW - days * DAY) * 1000), "outcome": outcome, "normalized": name,
            "state_hint": state, "city_hint": "", "typed": typed, "source": source}


def listing(name, state="Vermont", shown="1"):
    return {"id": 1, "Vendor_ID": "V1", "Name": name, "State": state, "Address": f"1 Made Up Rd, {state}",
            "Validated_Data": shown}


def run(messages=(), log=(), rows=(), state=None):
    found = asked_for.collect(list(messages), list(log), NOW)
    entries, info = asked_for.build(found, None if rows is None else list(rows), state or {}, NOW)
    text = "\n".join(asked_for.lines(entries, info, found, "ok", rows is not None))
    return entries, info, found, text


def test_same_venue_across_case_punctuation_the_and_both_sources():
    entries, _i, _f, _t = run([notice("The Zorblat Barn", user=91001)],
                              [row("zorblat barn", user=91002), row("Zorblat, Barn!", user=91003)])
    assert [(e["name"], e["couples"]) for e in entries] == [("Zorblat Barn", 3)]


def test_count_is_couples_not_rows():
    entries, _i, _f, _t = run([notice("Quibble Hall", user=91001)],
                              [row("quibble hall", user=91001), row("quibble hall", user=91001, days=2)])
    assert [e["couples"] for e in entries] == [1]


def test_order_is_couples_then_newest():
    log = [row("older one hall", 91001, days=5), row("newer one hall", 91002, days=1),
           row("popular manor", 91003, days=9), row("popular manor", 91004, days=8)]
    assert [e["name"] for e in run(log=log)[0]] == ["Popular Manor", "Newer One Hall", "Older One Hall"]


def test_only_misses_and_the_window():
    log = [row("found place", outcome="found"), row("asked you place", outcome="dym"),
           row("too old manor", days=29), row("elsewhere manor", outcome="elsewhere")]
    assert [e["name"] for e in run(log=log)[0]] == ["Elsewhere Manor"]


def test_venue_listed_since_last_week_drops_off_with_a_count():
    log = [row("zorblat barn", state="Vermont"), row("quibble hall", 91002, state="Vermont"),
           row("mooncalf lodge", 91003)]
    _e, info, _f, text = run(log=log)
    assert "added since last week" not in text
    rows = [listing("Zorblat Barn"), listing("Quibble Hall")]
    entries, info2, _f, text = run(log=log, rows=rows, state=info["state"])
    assert [e["name"] for e in entries] == ["Mooncalf Lodge"]
    assert "2 asked-for venues were added since the last list." in text
    entries, _i, _f, text = run(log=log, rows=rows, state=info2["state"])          # the week after: said once
    assert [e["name"] for e in entries] == ["Mooncalf Lodge"] and "added since" not in text


def test_added_counts_even_when_the_request_left_the_window():
    info = run(log=[row("zorblat barn", state="Vermont")])[1]
    text = run(rows=[listing("Zorblat Barn")], state=info["state"])[3]
    assert "1 asked-for venue was added since the last list." in text


def test_same_name_in_another_state_stays_on_the_list():
    entries, _i, _f, _t = run(log=[row("zorblat barn", state="Texas")], rows=[listing("Zorblat Barn", "Vermont")])
    assert [(e["name"], e["possible"]) for e in entries] == [("Zorblat Barn", True)]


def test_hidden_listing_is_not_added():
    entries, _i, _f, _t = run(log=[row("zorblat barn", state="Vermont")], rows=[listing("Zorblat Barn", shown="0")])
    assert len(entries) == 1


def test_internal_and_team_accounts_are_left_out():
    entries, _i, found, _t = run([notice("Team Test Barn", user=INTERNAL),
                                  notice("Owner Test Hall", user=91005, email="someone@tulletogether.com")],
                                 [row("team log barn", user=INTERNAL)])
    assert entries == [] and found["unmatched"] == 0


def test_empty_week():
    entries, _i, _f, text = run()
    assert entries == [] and "• None." in text and "0 misses were not readable as a venue name" in text


def test_five_planted_bad_rows():
    long_name = "Very " * 59 + "Barn"                                      # about 300 characters
    log = [row("", 91001),                                                   # blank
           row("do you have any barns near me", 91002),                      # a question
           row("jane roe example com", 91003, typed="jane.roe@example.com"), # an email read as a name
           row(long_name, 91004),
           row("zorblat barn", 91005), row("zorblat barn", 91005)]           # a duplicate from one couple
    msgs = [notice("pat.doe@example.org", user=91006), notice("Is Quibble Hall listed?", user=91007),
            notice("www.quibblehall.example", user=91008)]
    entries, _i, found, text = run(msgs, log)
    assert sorted(e["name"] for e in entries) == ["Quibble Hall", "Zorblat Barn"]
    assert "@" not in text and "example" not in text and "jane" not in text.lower() and "Very" not in text
    assert found["unmatched"] == 6 and "6 misses were not readable as a venue name" in text


def test_the_message_text_is_never_shown():
    text = run(log=[row("zorblat barn", typed="hi I am Pat and we want zorblat barn")])[3]
    assert "Pat" not in text


def test_unreadable_listings_keep_the_state_and_say_so():
    state = {"shown": {"vreq:x": {"name": "X Barn", "loc": "", "possible": False}}}
    _e, info, _f, text = run(log=[row("zorblat barn")], rows=None, state=state)
    assert info["state"] == state and "could not be read" in text


# --- the posted message ------------------------------------------------------------------------------------
class TsSlack(FakeSlack):
    def _call(self, method, http="GET", **params):
        out = super()._call(method, http, **params)
        if method == "chat.postMessage":
            out = dict(out, ts=f"1.{len(self.posts)}")
        return out


class Xano:
    enabled = True

    def __init__(self, log):
        self.log = log

    def find_table(self, name):
        return 91

    def rows(self, tid):
        return (self.log, False) if tid == 91 else ([listing("Listed Already Lodge")], False)


def bot(messages, log):
    slack = TsSlack(history={"CFEED": messages})
    return types.SimpleNamespace(slack=slack, xano=Xano(log), store=Store(Path(tempfile.mkdtemp()) / "p.json"))


@pytest.fixture
def chans(monkeypatch):
    monkeypatch.setenv("FEEDBACK_CHANNEL", "CFEED")
    monkeypatch.setenv("TREND_DIGEST_CHANNEL", "CDIG")
    monkeypatch.setenv("QA_SCHEDULER", "1")


def test_switch_off_is_today_and_never_reads_the_log(chans, monkeypatch):
    monkeypatch.delenv("ASKED_FOR_LIST", raising=False)
    b = bot([notice("Zorblat Barn")], [row("mooncalf lodge")])
    trends.run_digest(b, NOW)
    (post,) = b.slack.posts
    assert "Most-requested vendors we don't list" in post["text"] and "Mooncalf" not in post["text"]
    assert "add-to-list card" in post["text"] and b.store.meta(asked_for.META) is None


def test_switch_on_one_list_with_both_sources_is_read_by_the_owner_first(chans, monkeypatch):
    monkeypatch.setenv("ASKED_FOR_LIST", "1")
    words = ["alder", "birch", "cedar", "dogwood", "elm", "fir", "gingko", "hazel", "ironwood", "juniper"]
    log = [row(f"{a} {b} pavilion", 91000 + i) for i, (a, b) in enumerate((a, b) for a in words for b in words)]
    log += [row(f"{a} {b} longwinded conservatory gardens", 92000) for a in words for b in words]
    b = bot([notice("Zorblat Barn")], log)
    assert trends.run_digest(b, NOW).endswith(":ok")
    owner = config.owner_user_id()
    team = [p for p in b.slack.posts if p["channel"] != owner]
    held = [p for p in b.slack.posts if p["channel"] == owner]
    everything = "\n".join(p["text"] for p in team)
    # one account each: none of the 201 names is shown to the team, only how many are waiting
    assert "pavilion" not in everything and "conservatory" not in everything and "Zorblat" not in everything
    assert "201 asked-for names are waiting" in everything
    assert "Most-requested vendors" not in everything and "add-to-list card" not in team[0]["text"]
    assert len(held) == 5 and all(len(p["blocks"]) <= 50 for p in held) and "101 more did not fit" in held[0]["text"]


def test_failed_post_does_not_move_last_week(chans, monkeypatch):
    monkeypatch.setenv("ASKED_FOR_LIST", "1")
    b = bot([], [row("zorblat barn")])
    b.slack._call = lambda *a, **k: {"ok": False, "error": "nope", "messages": []} if a[0] == "chat.postMessage" \
        else {"ok": True, "messages": []}
    assert trends.run_digest(b, NOW).endswith(":nope") and b.store.meta(asked_for.META) is None


# --- cards --------------------------------------------------------------------------------------------------
class NoLLM:
    def propose_fix(self, post):
        raise AssertionError("a venue request must not reach the model")


class Dir:
    def rows(self):
        return [listing("Listed Already Lodge")]


def watcher():
    slack, store = TsSlack(), Store(Path(tempfile.mkdtemp()) / "p.json")
    state = types.SimpleNamespace(over_budget=lambda: False, add_spend=lambda usd: None)
    return feedback_watch.FeedbackWatcher(slack, NoLLM(), state, store, xano=None, directory=Dir()), slack, store


def ev(msg):
    return dict(msg, channel="CFEED", subtype="bot_message", bot_id="B")


@pytest.mark.parametrize("triage", ["1", "0"])
def test_switch_on_makes_no_card(chans, monkeypatch, triage):
    monkeypatch.setenv("FEEDBACK_WATCH", "1")
    monkeypatch.setenv("ASKED_FOR_LIST", "1")
    monkeypatch.setenv("FEEDBACK_VENUE_REQUESTS", triage)
    w, slack, store = watcher()
    assert w.handle(ev(notice("Zorblat Barn"))) == "feedback:venue-request:to-list"
    assert slack.posts == [] and store.by_key("vreq:zorblatbarn") == []


@pytest.mark.parametrize("flag,channel", [(None, "CDIG"), ("1", "")])
def test_card_as_today_when_off_or_the_list_has_nowhere_to_post(chans, monkeypatch, flag, channel):
    monkeypatch.setenv("FEEDBACK_WATCH", "1")
    monkeypatch.setenv("TREND_DIGEST_CHANNEL", channel)
    if flag:
        monkeypatch.setenv("ASKED_FOR_LIST", flag)
    w, slack, store = watcher()
    assert w.handle(ev(notice("Zorblat Barn"))) == "feedback:venue-request:proposed"
    assert len(slack.posts) == 1 and store.by_key("vreq:zorblatbarn")


def test_default_is_off(monkeypatch):
    monkeypatch.delenv("ASKED_FOR_LIST", raising=False)
    assert config.asked_for_list() is False


# --- independent check, 2026-12-26 (QA_SLICE7) ----------------------------------------------------------------
@pytest.mark.parametrize("name,value", [("QA_SCHEDULER", None), ("QA_SCHEDULER", "0"), ("QA_ENABLED", "0"),
                                        ("FEEDBACK_CHANNEL_DIGEST", ""), ("TREND_DIGEST_DOW", "7"),
                                        ("TREND_DIGEST_DOW", "-1"), ("TREND_DIGEST_HOUR_UTC", "24")])
def test_card_stays_whenever_the_list_would_not_post(chans, monkeypatch, name, value):
    monkeypatch.setenv("FEEDBACK_WATCH", "1")
    monkeypatch.setenv("ASKED_FOR_LIST", "1")
    if name == "FEEDBACK_CHANNEL_DIGEST":
        monkeypatch.setenv("TREND_DIGEST_CHANNEL", value)
    elif value is None:
        monkeypatch.delenv(name)
    else:
        monkeypatch.setenv(name, value)
    assert config.asked_for_list_will_post() is False
    w, slack, store = watcher()
    if name != "QA_ENABLED":
        assert w.handle(ev(notice("Zorblat Barn"))) == "feedback:venue-request:proposed" and len(slack.posts) == 1


@pytest.mark.parametrize("text", [
    "Hi this is Pat and we want a barn for our day", "my name is Pat Roe", "Pat and Sam", "pat and sam",
    "Pat & Sam", "Pat and Sam wedding barn", "I am Pat Roe", "jane roe gmail dot co", "jane at roe dot example",
    "Pat five five five one two", "Zorblat Barn for Pat who loves long walks in the autumn woods",
    "a b c d e f g h i j"])
def test_a_couples_own_words_are_only_counted(text):
    for found_in in ({"messages": [notice(text)]}, {"log": [row(text)]}, {"log": [row(text.lower())]}):
        entries, _i, found, out = run(**found_in)
        assert entries == [] and found["unmatched"] == 1
        assert "Pat" not in out and "jane" not in out


def test_a_venue_with_at_in_its_name_is_still_listed():
    assert [e["name"] for e in run(log=[row("barn at mooncalf farm")])[0]] == ["Barn At Mooncalf Farm"]


@pytest.mark.parametrize("vendor", [listing("Zorblat Barn", "Maine"),
                                    dict(listing("Zorblat Barn"), State="", Address="")])
def test_no_place_request_is_never_taken_off_as_added(vendor):
    log = [row("zorblat barn")]
    info = run(log=log)[1]
    for _week in (1, 2):
        entries, info, _f, text = run(log=log, rows=[vendor], state=info["state"])
        assert [(e["name"], e["possible"]) for e in entries] == [("Zorblat Barn", True)]
        assert "added since" not in text and "(we may already list it)" in text
    assert text.index("don't list") < text.index("• None.") < text.index("worth checking") < text.index("Zorblat")


def test_two_states_two_lines():
    log = [row("zorblat barn", 91001, state="Ohio"), row("zorblat barn", 91002, state="Texas")]
    entries, _i, _f, text = run([notice("Zorblat Barn", user=91001, loc="Akron, OH")], log)
    assert sorted((e["state"], e["couples"]) for e in entries) == [("Ohio", 1), ("Texas", 1)]
    assert "Zorblat Barn (Ohio): 1 couple" in text and "Zorblat Barn (Texas): 1 couple" in text
    assert "Akron" not in text


def test_is_x_listed_shows_the_name():
    msgs = [notice("Is Pennick Barn listed?"), notice("Do you have Mooncalf Lodge?", user=91002)]
    entries, _i, found, _t = run(msgs)
    assert sorted(e["name"] for e in entries) == ["Mooncalf Lodge", "Pennick Barn"] and found["unmatched"] == 0


def test_unreadable_notice_keeps_the_old_path(chans, monkeypatch):
    monkeypatch.setenv("FEEDBACK_WATCH", "1")
    monkeypatch.setenv("ASKED_FOR_LIST", "1")
    w, _slack, _store = watcher()
    asked = []
    w.claude = types.SimpleNamespace(propose_fix=lambda text: asked.append(text) or ({"kind": "none"}, 0.0))
    w.state = types.SimpleNamespace(over_budget=lambda: False, add_spend=lambda usd: None)
    out = w.handle(ev({"ts": str(NOW), "type": "message", "text": "*Venue not in Tulle* - garbled"}))
    assert out.startswith("feedback:no-fix") and len(asked) == 1
