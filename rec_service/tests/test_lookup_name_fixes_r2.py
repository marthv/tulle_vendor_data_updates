"""REC_LOOKUP_NAME_FIXES round 2 (2026-12-13): run-together words, one-letter typos, the wrong state said plainly, asks the
detector used to hand to the model. Offline. The fake search mimics the real one measured read-only on 2026-12-13: every
typed word must be the START of a word of the name / state / address (so "oak hill" finds Oak Hill Farm, "oakhill" and
"tampa firefighters" find nothing), apostrophes stay inside the stored words, 20 rows a page."""
import sys, pathlib
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent))
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
import re  # noqa: E402
import pytest  # noqa: E402
import app  # noqa: E402
import config  # noqa: E402
import lookup  # noqa: E402
import xano  # noqa: E402
from test_name_lookup import env, ask  # noqa: E402,F401  (the endpoint fixture)


_ABBR = {v: k.upper() for k, v in lookup.STATE_ABBR.items()}


def _row(i, name, state, town=""):
    return {"vendor_id": "V%d" % i, "name": name, "google_name": "", "state": state,
            "address": "1 Main St, %s, %s 10001" % (town, _ABBR.get(state, "XX")), "category": "Venue"}


ROWS = [
    _row(1, "Oak Hill Farm", "Louisiana", "Bossier City"),
    _row(2, "Angelinas Ristorante", "New York", "Brooklyn"),
    _row(3, "Tampa Firefighter's Museum", "Florida", "Tampa"),
    _row(4, "Tampa Bay Hotel", "Florida", "Tampa"),
    _row(5, "Fishermen's Inn", "Maryland", "Annapolis"),
    _row(6, "Retreat on Charleston Peak", "Nevada", "Mount Charleston"),
    _row(7, "Chicago Gaelic Park", "Illinois", "Oak Forest"),
    _row(8, "The Castle", "Wisconsin", "Madison"),
    _row(9, "Castle Farm", "Maryland", "Monkton"),
    _row(10, "Castle Farms", "Michigan", "Charlevoix"),
    _row(11, "Deans Mill Farm", "Connecticut", "Stonington"),
    _row(12, "Zephyr Lodge", "Washington", "Seattle"),
    _row(13, "Oak Hollow Barn", "Ohio", "Troy"),
    _row(14, "Oak Lodge", "Texas", "Austin"),
    _row(15, "Rose Hill Manor", "Maryland", "Leonardtown"),
    _row(16, "Rose Hill Manor", "Georgia", "Atlanta"),          # same name twice: never one stated alone
    _row(17, "Angel Orensanz Foundation", "New York", "New York"),
    _row(18, "Chapel Hill Barn", "North Carolina", "Chapel Hill"),
    _row(19, "The Barn", "Texas", "Waco"),
    _row(20, "Oakland Hills Estate", "California", "Oakland"),
]
CALLS = []


def _words(s):
    return re.sub(r"[^a-z0-9' ]", " ", (s or "").lower().replace("’", "'")).split()


def fake_search(term, cat="Venue"):
    if cat != "Venue":
        return []
    CALLS.append(term)
    qw = re.sub(r"[^a-z0-9 ]", " ", (term or "").lower()).split()
    if not qw or len(" ".join(qw)) < 2:
        return []
    out = []
    for r in ROWS:
        hay = _words("%s %s %s" % (r["name"], r["state"], r["address"]))
        if all(any(h.startswith(w) for h in hay) for w in qw):
            out.append(dict(r))
    return out[:20]


@pytest.fixture(autouse=True)
def _offline(monkeypatch):
    del CALLS[:]
    monkeypatch.setattr(xano, "name_search", lambda term, token="", **kw: fake_search(term, kw.get("category", "Venue")))
    monkeypatch.setattr(app, "_any_vendor_search", lambda token, cats: (lambda term: fake_search(term, cats[0])))
    monkeypatch.setattr(app, "_price_or_none", lambda token, vid, full: None)
    monkeypatch.setattr(app, "OTHER_VENDOR_CATS", ("Photography",))


def run(text, fix=True):
    q = lookup.detect(text, "", v2=True, guard=True, dym=True, v3=True, edits=True, strict=True, namefix=fix)
    assert q, "not read as a lookup: %r" % text
    q["own_name"] = True
    if fix:
        lookup.apply_name_fixes(q)
    return app._find_and_price(q, "tok", True, [])


def names(res):
    return [m["name"] for m in res.get("matches") or []]


def right_first(res, name):
    """The couple sees the venue as the answer or as the FIRST option."""
    return res["status"] in ("found", "best", "choices", "dym") and names(res)[:1] == [name]


# ---- rule 6 + 7: run-together words
RUN_TOGETHER = [
    ("look up OakHill Farm", "Oak Hill Farm"),
    ("OakHill Farm pricing", "Oak Hill Farm"),
    ("look up oakhillfarm", "Oak Hill Farm"),
    ("look up Oak Hillfarm", "Oak Hill Farm"),
    ("look up oak hill farm", "Oak Hill Farm"),
    ("AngelinasRistorante pricing", "Angelinas Ristorante"),
    ("look up TampaFirefighter's Museum", "Tampa Firefighter's Museum"),
    ("TampaFirefighters Museum pricing", "Tampa Firefighter's Museum"),
    ("look up Fishermen'sInn", "Fishermen's Inn"),
    ("look up FishermensInn", "Fishermen's Inn"),
]


@pytest.mark.parametrize("text,right", RUN_TOGETHER)
def test_run_together_words_find_the_venue(text, right):
    res = run(text)
    assert res["status"] in ("found", "best"), (res["status"], names(res))     # one venue has that spelling: stated
    assert names(res)[0] == right


@pytest.mark.parametrize("text", ["look up OakHill Farm", "look up AngelinasRistorante", "look up Fishermen'sInn",
                                  "look up TampaFirefighter's Museum"])
def test_run_together_was_a_miss_with_the_flag_off(text):
    assert run(text, False)["status"] in ("not_found", "dym", "choices") and \
        not (run(text, False)["status"] == "found")                            # (round 1 and today's code: not the venue)
    assert run(text, False)["status"] != "found"


def test_collapsed_key_shared_by_two_venues_is_a_list_never_one_stated():
    res = run("look up RoseHill Manor")
    assert res["status"] == "choices" and sorted(names(res)) == ["Rose Hill Manor", "Rose Hill Manor"]
    assert {m["state"] for m in res["matches"]} == {"Maryland", "Georgia"}


def test_extra_searches_are_bounded_and_only_when_needed():
    run("look up Oak Hill Farm")
    plain = len(CALLS)
    del CALLS[:]
    run("look up Zorbulax Pavilion", False)
    off = len(CALLS)
    del CALLS[:]
    run("look up Zorbulax Pavilion")                                   # made up: every extra round runs
    assert len(CALLS) - off <= 10
    worst = len(CALLS)
    del CALLS[:]
    run("look up OakHill Farm", False)
    base = len(CALLS)
    del CALLS[:]
    run("look up OakHill Farm")
    assert len(CALLS) - base <= 10
    del CALLS[:]
    run("look up Oak Hill Farm")                                        # found by the first round: nothing extra
    assert len(CALLS) == plain
    assert lookup.NF_MAX_SPLIT + lookup.NF_MAX_JOIN + lookup.NF_MAX_TYPO == 10
    assert worst < 40


# ---- rule 8: one letter off is ASKED, never stated
TYPOS = [
    ("look up Fishermens Inne", "Fishermen's Inn"),                           # extra letter
    ("look up Oak Hill Frm", "Oak Hill Farm"),                                # missing letter
    ("look up Oak Hill Farn", "Oak Hill Farm"),                               # wrong letter
    ("look up Zephyr Ldge", "Zephyr Lodge"),
    ("look up Chicago Gaelic Prk", "Chicago Gaelic Park"),
]


@pytest.mark.parametrize("text,right", TYPOS)
def test_one_letter_typo_is_a_did_you_mean_with_the_venue_first(text, right):
    res = run(text)
    assert res["status"] == "dym" and names(res)[0] == right, (res["status"], names(res))


@pytest.mark.parametrize("text,right", TYPOS)
def test_typo_was_not_found_with_the_flag_off(text, right):
    assert run(text, False)["status"] == "not_found"


def test_a_typo_is_never_stated():
    for text, _ in TYPOS:
        assert run(text)["status"] not in ("found", "best", "elsewhere")


def test_two_letters_off_is_not_matched():
    assert run("look up Oak Hll Frm")["status"] == "not_found"


# ---- rule 9: the wrong state is said plainly first (the reply as the endpoint composes it)
@pytest.fixture
def prod(monkeypatch, env):
    for f in ("LOOKUP_NAME_FIXES", "DID_YOU_MEAN", "LOOKUP_V3", "LOOKUP_EDITS", "DYM_STRICT", "LOOKUP_OWN_NAME_PLACE",
              "NAME_MATCH_V2", "LOOKUP_GUARD"):
        monkeypatch.setattr(config, f, True, raising=False)
    monkeypatch.setattr(config, "LOOKUP_NO_LIMIT", False)
    env["search"] = fake_search
    return env


@pytest.mark.parametrize("text,venue,town,state,asked", [
    ("Oak Hill Farm Montana", "Oak Hill Farm", "Bossier City", "Louisiana", "Montana"),
    ("Deans Mill Farm Oregon", "Deans Mill Farm", "Stonington", "Connecticut", "Oregon"),
    ("Zephyr Lodge Texas", "Zephyr Lodge", "Seattle", "Washington", "Texas"),
    ("look up Oak Hill Farm in Montana", "Oak Hill Farm", "Bossier City", "Louisiana", "Montana"),
])
def test_wrong_state_is_said_plainly_before_anything_else(prod, text, venue, town, state, asked):
    j = ask(text)
    assert j["text"].startswith("%s is in %s, %s, not %s." % (venue, town, state, asked)), j["text"]
    assert prod["model"] == 0 and j["cards"][0]["name"] == venue


def test_wrong_state_two_venues_same_name_names_both_places(prod):
    j = ask("Rose Hill Manor Texas")
    assert j["text"].startswith("Rose Hill Manor is in ") and ", not Texas." in j["text"]
    assert "We also have Rose Hill Manor" in j["text"]


def test_right_state_is_not_called_wrong(prod):
    j = ask("Oak Hill Farm Louisiana")
    assert "not Louisiana" not in j["text"] and j["cards"][0]["name"] == "Oak Hill Farm"
    j = ask("look up Oak Hill Farm")
    assert " not " not in j["text"].split("Open its")[0]


def test_wrong_state_flag_off_gives_no_plain_sentence(prod, monkeypatch):
    monkeypatch.setattr(config, "LOOKUP_NAME_FIXES", False)
    assert " is in Bossier City, Louisiana, not Montana" not in ask("Oak Hill Farm Montana")["text"]


# ---- rule 4: made-up names and near-names never become a confident answer
MADE_UP = ["look up Maple Ridge Pavilion", "look up Zorbulax Pavilion", "Aurora Cellars Arizona", "Summit Music Hall Ohio",
           "look up Oak Hill Barnyard", "look up Starlight Hollow", "look up Oakhurst Farm", "look up Tampa Bay Hotl Resort",
           "look up The Brn", "look up OakHillTower", "look up Angelina Cellars"]


@pytest.mark.parametrize("text", MADE_UP)
def test_made_up_or_near_names_are_never_stated(text):
    on = run(text)
    assert on["status"] in ("not_found", "dym", "choices"), (text, on["status"], names(on))
    off = run(text, False)


@pytest.mark.parametrize("text", MADE_UP)
def test_flag_never_states_a_venue_today_does_not_state(text):
    on, off = run(text), run(text, False)
    stated = lambda r: names(r)[:1] if r["status"] in ("found", "best", "elsewhere") else []
    assert stated(on) == stated(off) or not stated(on)


def test_short_names_are_not_compared_for_one_edit():
    assert lookup.exact_rows({"name": "The Barn"}, ROWS) == []       # collapsed "barn": 4 letters
    assert lookup.one_edit_rows({"name": "Barm"}, ROWS) == []
    assert lookup.one_edit_rows({"name": "Oak Hill Frm"}, ROWS)       # 9 letters: compared


# ---- rule 5: asks the detector handed to the model
@pytest.mark.parametrize("text", ["look up Be Nice House", "Be Nice House pricing", "tell me about Be Nice House",
                                  "look up outdoor wilderness learning center", "what does sonny's oldtown cost",
                                  "what does Retreat on Chraleston Peak cost", "what does Oak Hill Farm cost",
                                  "what is Oak Hill Farm pricing"])
def test_asks_for_a_named_venue_are_lookups_with_the_flag(text):
    assert lookup.detect(text, "", v2=True, guard=True, dym=True, v3=True, edits=True, strict=True, namefix=True)
    assert not lookup.detect(text, "", v2=True, guard=True, dym=True, v3=True, edits=True, strict=True)


@pytest.mark.parametrize("text", ["look up cheaper venues", "what does a good photographer cost", "show me nice venues near austin",
                                  "what does the best venue in texas cost", "how much is a wedding venue", "tell me about outdoor venues",
                                  "look up some nice place", "what is the best option for 100 guests", "look up rustic barns"])
def test_searches_still_go_to_the_model(text):
    assert not lookup.detect(text, "", v2=True, guard=True, dym=True, v3=True, edits=True, strict=True, namefix=True)


def test_adjective_names_are_answered_only_when_really_found():
    q = lookup.detect("look up Be Nice House", "", v2=True, guard=True, dym=True, v3=True, edits=True, strict=True, namefix=True)
    assert q["soft"] == "edit"
    assert not lookup.soft_ok(q, {"status": "not_found", "matches": []})
    assert lookup.soft_ok(q, {"status": "found", "matches": [{}]})


def test_detect_without_the_flag_is_unchanged():
    for t in ["look up Chapel", "Be Nice House pricing", "what does sonny's oldtown cost", "look up Oak Hill Farm",
              "Khol mansion", "oheka castle pricing"]:
        a = lookup.detect(t, "", v2=True, guard=True, dym=True, v3=True, edits=True, strict=True)
        b = lookup.detect(t, "", v2=True, guard=True, dym=True, v3=True, edits=True, strict=True, namefix=False)
        assert a == b


def test_flag_off_find_makes_no_extra_searches():
    run("look up OakHill Farm", False)
    off = list(CALLS)
    del CALLS[:]
    run("look up OakHill Farm", True)
    assert len(CALLS) > len(off) and set(off) <= set(CALLS)      # searches run in parallel: order is not stable


# ---- similar-named venue in the asked state: never stated as the venue asked for (synthetic fixtures)
SIM_ROWS = [
    _row(101, "Willow Brook Farm", "Ohio", "Troy"),
    _row(102, "Willow Brooke Farms", "Montana", "Bozeman"),
    _row(103, "Willowbrook Ranch", "Montana", "Helena"),
]


def test_similar_name_in_the_asked_state_is_a_list_not_the_answer(prod, monkeypatch):
    monkeypatch.setattr(sys.modules[__name__], "ROWS", ROWS + SIM_ROWS)
    j = ask("Willow Brook Farm Montana")
    assert j["text"].startswith("Willow Brook Farm is in Troy, Ohio, not Montana."), j["text"]
    assert "Similar names in Montana:" in j["text"] and "Willow Brooke Farms (Bozeman, Montana)" in j["text"]
    assert j["cards"][0]["name"] == "Willow Brook Farm"
    assert prod["model"] == 0


def test_similar_name_alone_is_not_confidently_stated_for_wrong_state(monkeypatch):
    monkeypatch.setattr(sys.modules[__name__], "ROWS", ROWS + SIM_ROWS)
    res = run("Willow Brook Farm Montana")
    assert res["status"] == "elsewhere" and names(res) == ["Willow Brook Farm"]
    assert [m["name"] for m in res["similar_here"]] == ["Willow Brooke Farms", "Willowbrook Ranch"] or \
        {m["name"] for m in res["similar_here"]} <= {"Willow Brooke Farms", "Willowbrook Ranch"}
    assert not any(m["state"] == "Montana" for m in res["matches"])
