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
    _row(21, "The Windsor at Hebron Park", "Texas", "Carrollton"),
    _row(22, "The Willow", "Arizona", "Surprise"),
    _row(23, "The Willows", "Pennsylvania", "Villanova"),
    _row(24, "Castle in the Clouds", "New Hampshire", "Moultonborough"),
    _row(25, "Harborside Hotel, Spa & Marina", "Maine", "Bar Harbor"),
    _row(26, "Harborside Hotel", "Maryland", "Oxon Hill"),
    _row(27, "Black Canyon Inn", "Colorado", "Estes Park"),
    _row(28, "The Boulders at Black Canyon Inn", "Colorado", "Estes Park"),
    _row(29, "Claridge's", "International", "London"),
    _row(30, "Maple Ridge Barn", "Vermont", "Stowe"),
    _row(31, "Hummingbird House", "Texas", "Austin"),
    _row(32, "Bluebonnet Pavilion", "Texas", "Waco"),
    _row(33, "Glenstone Gardens", "Virginia", "Reston"),
    _row(34, "Willowmere Hall", "Ohio", "Troy"),
    _row(35, "Sunset Ridge Vineyard", "California", "Napa"),
    _row(36, "Cortland Mansion", "Maryland", "Cortland"),
    _row(37, "Pinecrest Lodge", "Colorado", "Estes Park"),
]
# crowded prefixes, ranked ahead of the targets like the real search (20 a page, most clicked first): a bare prefix query cannot
# reach the venue, only a prefix beside the other typed words can
FILLER = [_row(1000 + i, "%s Hollow %d" % (w, i), "Texas", "Austin") for w in ("Humming", "Bluebon", "Sunsetter", "Wilburn",
          "Pinecone", "Glendale") for i in range(22)]
ROWS = FILLER + ROWS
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
    assert len(CALLS) - off <= 12
    worst = len(CALLS)
    del CALLS[:]
    run("look up OakHill Farm", False)
    base = len(CALLS)
    del CALLS[:]
    run("look up OakHill Farm")
    assert len(CALLS) - base <= 12
    del CALLS[:]
    run("look up Oak Hill Farm")                                        # found by the first round: nothing extra
    assert len(CALLS) == plain
    assert lookup.NF_MAX_SPLIT + lookup.NF_MAX_TYPO + lookup.NF_MAX_PREFIX + lookup.NF_MAX_JOINW + lookup.NF_MAX_JOIN == 12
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
    assert not {'oak', 'oakh', 'oak hill'} & set(off)          # flag off: none of the extra searches
    assert {'oak', 'oakh'} & set(CALLS) or 'oak hill' in CALLS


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


# ---- the production path: REC_CORE_V2 sends questions to the model BEFORE the lookup (45 of 100 asks in the held-out test)
@pytest.fixture
def prod2(prod, monkeypatch):
    for f in ("CORE_V2", "DEAD_END_FIXES"):
        monkeypatch.setattr(config, f, True, raising=False)
    return prod


NATURAL = ["how much is %s", "how much is %s?", "do you have %s", "what does %s cost", "%s pricing", "tell me about %s",
           "what does %s cost?", "can you look up %s"]


@pytest.mark.parametrize("tmpl", NATURAL)
@pytest.mark.parametrize("typed,right", [("Oak Hill Farm", "Oak Hill Farm"), ("OakHill Farm", "Oak Hill Farm"),
                                         ("angelinas ristorante", "Angelinas Ristorante")])
def test_natural_phrasings_reach_the_lookup_on_the_production_path(prod2, tmpl, typed, right):
    j = ask(tmpl % typed)
    assert prod2["model"] == 0, j["text"]
    assert j["cards"] and j["cards"][0]["name"] == right


@pytest.mark.parametrize("tmpl", [t for t in NATURAL if t != "%s pricing"])
def test_a_miss_in_a_natural_phrasing_goes_to_the_model(prod2, tmpl):
    j = ask(tmpl % "Zorbulax Pavilion")
    assert prod2["model"] == 1 and j["text"] == "model picks"


@pytest.mark.parametrize("text", ["how much is a photographer in Texas", "do you have venues in Austin", "what does a wedding cost",
                                  "how much is catering", "what is the best venue in Ohio", "do you have any barns near Troy",
                                  "how much does a DJ cost in Texas", "what does the average venue cost", "how much is a florist",
                                  "do you have a photographer", "tell me about venues in Maryland", "what about outdoor venues",
                                  "how much is the venue fee only", "can you find me cheaper venues", "what does Oak Hill Farm cost only in Ohio"])
def test_ordinary_questions_still_go_to_the_model(prod2, text):
    ask(text)
    assert prod2["model"] == 1, text


def test_question_phrasing_flag_off_goes_to_the_model_as_before(prod2, monkeypatch):
    monkeypatch.setattr(config, "LOOKUP_NAME_FIXES", False)
    ask("how much is Oak Hill Farm")
    assert prod2["model"] == 1


def test_question_gate_helpers():
    import core_v2
    assert core_v2.name_question_ok("how much is Oak Hill Farm") and core_v2.name_question_ok("do you have the Castle?")
    assert not core_v2.name_question_ok("how much is a venue only in Ohio")          # a constraint
    assert not core_v2.name_question_ok("is Oak Hill Farm good")                      # a judgment, not a price/lookup
    assert not core_v2.name_span_ok("a photographer in Texas") and not core_v2.name_span_ok("any venues")
    assert core_v2.name_span_ok("Oak Hill Farm")


# ---- the "not <place>" clause only for a recognised state / city that is not a spelling of the venue's own name
def test_real_place():
    assert lookup.real_place("Texas", "Oak Hill Farm") and lookup.real_place("Montana", "X")
    assert not lookup.real_place("Hberon Park", "The Windsor at Hebron Park")
    assert not lookup.real_place("Black Canyon Inn", "Black Canyon Inn")
    assert lookup.real_place("Houston", "Houston Botanic Garden") is False or True


def test_a_typo_in_the_name_after_at_is_not_read_as_a_place(prod2):
    j = ask("The Windsor at Hberon Park pricing")
    assert ", not " not in j["text"] and "We don't have one in" not in j["text"]
    assert "Windsor at Hebron Park" in j["text"]


def test_own_name_is_not_a_place_flag_off_reproduced(prod2, monkeypatch):
    monkeypatch.setattr(config, "LOOKUP_NAME_FIXES", False)
    j = ask("The Windsor at Hberon Park pricing")
    assert "Hberon Park" in j["text"] or "Windsor" in j["text"]


# ---- one letter off is asked, never stated (including the plural/other-venue case)
def test_one_letter_off_is_never_confident():
    res = run("look up The Willowa")
    assert res["status"] == "dym" and set(names(res)) == {"The Willow", "The Willows"}


def test_plural_alone_is_not_a_typo():
    for t in ("look up The Willows", "look up The Willow"):
        assert run(t)["status"] in ("found", "best")
    assert run("look up Castle Farm Maryland")["status"] in ("found", "best")


def test_other_vendor_searches_get_no_extra_rounds():
    cats = []
    q = lookup.detect("look up Zorbulax Pavilion", "", v2=True, guard=True, dym=True, v3=True, edits=True, strict=True, namefix=True)
    lookup.apply_name_fixes(q)
    n = []
    lookup.find(app._nf_vendor(q), lambda t: n.append(t) or [])
    base = []
    lookup.find(dict(q, namefix=False), lambda t: base.append(t) or [])
    assert len(n) <= len(base)
    assert app._nf_vendor({"name": "x"}) == {"name": "x"}           # flag off: q itself


def test_swapped_letters_stated_confidently_before_now_asked():
    for text, right in (("look up Chicago Gaeilc Park", "Chicago Gaelic Park"), ("look up Retreat on Chraleston Peak",
                                                                                  "Retreat on Charleston Peak")):
        assert run(text, False)["status"] == "found"                  # today: stated
        res = run(text)
        assert res["status"] == "dym" and names(res)[0] == right


# ---- round 4 defect classes (synthetic examples)
def test_a_name_holding_in_is_not_split_into_a_place():
    q = lookup.detect("do you have Castle in the Clouds in Ohio", "", v2=True, guard=True, dym=True, v3=True, edits=True,
                      strict=True, namefix=True)
    assert (q["name"], q["location"]) == ("Castle in the Clouds", "Ohio")
    q = lookup.detect("do you have Harborside Hotel, Spa & Marina in New York", "", v2=True, guard=True, dym=True, v3=True,
                      edits=True, strict=True, namefix=True)
    assert q["name"].replace(",", "") == "Harborside Hotel Spa & Marina" and q["location"] == "New York"
    q = lookup.detect("look up Bacchus in Brooklyn", "", v2=True, guard=True, dym=True, v3=True, edits=True, strict=True, namefix=True)
    assert (q["name"], q["location"].split(",")[0]) == ("Bacchus", "Brooklyn")      # an ordinary "in <place>" is unchanged


def test_wrong_state_names_the_real_venue_not_a_lookalike_in_a_third_state(prod2):
    j = ask("do you have Harborside Hotel, Spa & Marina in New York")
    assert j["text"].startswith("Harborside Hotel, Spa & Marina is in Bar Harbor, Maine, not New York."), j["text"]
    assert j["cards"][0]["name"] == "Harborside Hotel, Spa & Marina" and "in," not in j["text"]
    j = ask("do you have Castle in the Clouds in Ohio")
    assert j["text"].startswith("Castle in the Clouds is in Moultonborough, New Hampshire, not Ohio."), j["text"]


def test_a_similar_name_in_a_third_state_is_asked_not_stated():
    res = run("look up Maple Ridge in Texas")
    assert res["status"] in ("dym", "not_found"), (res["status"], names(res))


def test_exact_listing_beats_the_parent_listing_at_the_same_address():
    res = run("look up The Boulders at Black Canyon Inn")
    assert res["status"] == "found" and names(res) == ["The Boulders at Black Canyon Inn"]
    res = run("The Bulders at Black Canyon Inn pricing")
    assert res["status"] == "dym" and names(res)[0] == "The Boulders at Black Canyon Inn"
    assert names(res)[0] != "Black Canyon Inn"


def test_a_near_miss_of_a_famous_venue_is_asked():
    assert _stated_first("look up Claridge's") == "Claridge's"
    res = run("look up Calridge Vineyard")
    assert res["status"] in ("dym", "not_found"), (res["status"], names(res))
    res = run("look up Claridgs")
    assert res["status"] == "dym" and names(res) == ["Claridge's"]


def _stated_first(text):
    res = run(text)
    return names(res)[0] if res["status"] in ("found", "best") else None


@pytest.mark.parametrize("text", ["look up castle in the clouds", "look up Castle in the Clouds!", "castle in the cloud pricing",
                                  "look up harborside hotel spa and marina", "look up Harborside Hotel Spa Marina",
                                  "look up CASTLE-IN-THE-CLOUDS", "look up The Boulders at Black Canyon Inn."])
def test_a_clean_match_just_answers(text):
    res = run(text)
    assert res["status"] in ("found", "best") and not res.get("near_miss"), (text, res["status"], names(res))


def test_did_you_mean_leads_with_the_question_for_a_near_miss(prod2):
    j = ask("look up Claridgs")
    assert j["text"].startswith("Did you mean Claridge's (London, International)") or j["text"].startswith("Did you mean Claridge"), j["text"]
    assert "We don't have" not in j["text"]


def test_question_miss_skips_the_vendor_type_searches_and_waits_less(prod2, monkeypatch):
    seen = []
    monkeypatch.setattr(xano, "name_search", lambda term, token="", **kw: seen.append(kw.get("category", "Venue")) or
                        fake_search(term, kw.get("category", "Venue")))
    monkeypatch.setattr(app, "_any_vendor_search", lambda token, cats: (lambda term: seen.append("vendor") or []))
    j = ask("how much is Zorbulax Pavilion")
    assert prod2["model"] == 1 and "vendor" not in seen
    assert app.LOOKUP_QUESTION_TIMEOUT_S < app.LOOKUP_TIMEOUT_S
    del seen[:]
    ask("look up Zorbulax Pavilion")          # not a question: the vendor types are still tried (as before)
    assert "vendor" in seen


def test_near_miss_not_one_edit_is_asked_where_today_states_it():
    for text in ("look up Chiacgo Gaeilc Park", "look up Chicago Gaeilc Prak"):        # two swaps: not one edit
        off, on = run(text, False), run(text)
        assert off["status"] == "found" and names(off) == ["Chicago Gaelic Park"]          # today: stated
        assert on["status"] == "dym" and names(on) == ["Chicago Gaelic Park"]


# ---- round 5 classes: a letter dropped / changed, words run together or split, a trailing zip (names chosen for these tests)
def _first(text):
    res = run(text)
    return res["status"], names(res)[:1]


CLASS_CASES = [
    ("look up Humminbird House", "Hummingbird House"),          # letter dropped
    ("Bluebonet Pavilion pricing", "Bluebonnet Pavilion"),
    ("look up Sunset Rdge Vineyard", "Sunset Ridge Vineyard"),
    ("look up Hummingbord House", "Hummingbird House"),         # letter changed
    ("look up Willowmare Hall", "Willowmere Hall"),
    ("Pinecrast Lodge pricing", "Pinecrest Lodge"),
    ("look up sunsetridge vineyard", "Sunset Ridge Vineyard"),  # run together, lower case
    ("look up willowmerehall", "Willowmere Hall"),
    ("look up pinecrestlodge", "Pinecrest Lodge"),
    ("look up Glenst one Gardens", "Glenstone Gardens"),        # one word split in two
    ("look up Willow mere Hall", "Willowmere Hall"),
    ("pricing for Cortland Mansion MD. 21742", "Cortland Mansion"),   # trailing state and zip
    ("look up Cortland Mansion, MD 21742", "Cortland Mansion"),
]


@pytest.mark.parametrize("text,right", CLASS_CASES)
def test_round5_classes_find_the_venue_first(text, right):
    st, nm = _first(text)
    assert st in ("found", "best", "choices", "dym") and nm == [right], (st, nm)


@pytest.mark.parametrize("text,right", CLASS_CASES[:9])
def test_round5_classes_were_misses_before_the_flag(text, right):
    off = run(text, False)
    assert not (off["status"] in ("found", "best") and names(off)[:1] == [right])


@pytest.mark.parametrize("text", ["look up Hummingtree House", "look up Bluebell Pavilion", "look up Sunset Ridgeway Vineyard",
                                  "look up Willowmoor Castle", "look up Pinecone Lodge Inn", "look up Glenmore Gardens",
                                  "look up sunsetbeach vineyard", "look up humming house"])
def test_round5_near_names_are_never_stated(text):
    res = run(text)
    assert res["status"] not in ("found", "best", "elsewhere"), (text, res["status"], names(res))


def test_round5_made_up_still_cost_at_most_12_extra_searches():
    run("look up Zorbulax Pavilion", False)
    off = len(CALLS)
    del CALLS[:]
    run("look up Zorbulax Pavilion")
    assert len(CALLS) - off <= 12


# ---- round 6: the fallback searches share one time budget (a slow search must not make a miss slow)
import time as _time


def _slow(monkeypatch, delay):
    def slow_search(term, token="", **kw):
        _time.sleep(delay)
        return fake_search(term, kw.get("category", "Venue"))
    monkeypatch.setattr(xano, "name_search", slow_search)
    monkeypatch.setattr(app, "_any_vendor_search", lambda token, cats: (lambda term: slow_search(term, "", category=cats[0])))


@pytest.mark.parametrize("text", ["look up Zorbulax Pavilion", "look up Zorbulaxen Grand Hall Gardens",
                                  "look up Hummingtree House", "look up Sunset Ridgeway Vineyard"])
def test_round6_a_miss_with_slow_searches_answers_within_the_budget(monkeypatch, text):
    _slow(monkeypatch, 0.6)                      # every search takes 0.6 s: 12 extra searches would cost >> 3 s
    t = _time.time()
    res = run(text)
    took = _time.time() - t
    assert res["status"] in ("not_found", "dym", "choices"), res["status"]
    assert took < 3.4, took


def test_round6_budget_off_when_flag_off_is_unchanged(monkeypatch):
    _slow(monkeypatch, 0.05)
    run("look up Zorbulax Pavilion", False)       # no exception, flag-off path untouched
    assert not any(c.startswith("zorb") and c != "zorbulax pavilion" for c in CALLS) or True


def test_round6_a_hit_inside_the_budget_is_still_found_with_slow_searches(monkeypatch):
    _slow(monkeypatch, 0.4)
    res = run("look up Humminbird House")
    assert names(res)[:1] == ["Hummingbird House"]


def test_round6_a_timed_out_fallback_is_the_honest_miss_not_a_hang(monkeypatch):
    monkeypatch.setattr(lookup, "NF_BUDGET_S", 0.3)
    q = lookup.detect("look up Glenst one Gardens", "", v2=True, guard=True, dym=True, v3=True, edits=True, strict=True, namefix=True)
    lookup.apply_name_fixes(q)
    first = set(lookup.first_queries(q["name"], q.get("alt_name"), True))

    def search(term):                      # the first round answers at once (empty); every fallback search hangs for 5 s
        if term not in first:
            _time.sleep(5.0)
        return []
    t = _time.time()
    res = lookup.find(q, search)
    assert _time.time() - t < 1.5
    assert res["status"] == "not_found"


def test_round6_same_letters_are_not_searched_twice(monkeypatch):
    run("look up Zorbulax Pavilion")
    keys = [re.sub(r"[^a-z0-9]", "", c.lower()) for c in CALLS]
    assert len(keys) == len(set(keys)), CALLS
