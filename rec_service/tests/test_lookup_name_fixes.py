"""REC_LOOKUP_NAME_FIXES (2026-12-13): venues that ARE listed and visible were answered "we don't have it". The table-91
cases below are the real logged ones (ids in the comments); the rows are the real table-11 names and states, read-only,
2026-12-13. The search is a fake of ep119's by-name search: a term matches a row when the term's words are all inside the
row's name (apostrophes read as spaces, as the real search does). Offline, no network."""
import sys, pathlib
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent))
import pytest  # noqa: E402
import app  # noqa: E402
import config  # noqa: E402
import lookup  # noqa: E402
import xano  # noqa: E402


def _row(i, name, state, town="", cat="Venue"):
    return {"vendor_id": "V%d" % i, "name": name, "google_name": "", "state": state, "address": "1 Main St, %s, %s" % (town, state),
            "category": cat}


ROWS = [
    _row(3551, "The Skylands Manor at the New Jersey State Botanical Garden", "New Jersey", "Ringwood"),
    _row(462, "Brooklyn Botanic Garden", "New York", "Brooklyn"),
    _row(7613, "Houston Botanic Garden", "Texas", "Houston"),
    _row(2917, "Terrain Gardens at DelVal", "Pennsylvania", "Doylestown"),
    _row(14504, "Terrain Gardens at Devon Yard", "Pennsylvania", "Devon"),
    _row(5207, "Terrain Gardens Wayland Village", "Massachusetts", "Wayland"),
    _row(788, "D'Vine Grace Vineyard", "Texas", "Montgomery"),
    _row(5421, "Dvine grace vineyard", "Texas", "Montgomery"),
    _row(788001, "D'Vine Cuisine", "Texas", "Houston"),
    _row(9254, "7 Vines Vineyard", "Minnesota", "Mankato"),
    _row(20585, "Over The Vines Vineyard & Wine Barn", "Wisconsin", "Madison"),
    _row(14299, "Pleasantdale Chateau", "New Jersey", "West Orange"),
    _row(2081, "Nanina’s in the Park", "New Jersey", "Belleville"),
    _row(4110, "Flowerfield", "New York", "St James"),
    _row(4992, "Flowerfield Celebrations", "New York", "St James"),
    _row(5900, "The Flower Fields", "California", "Carlsbad"),
    _row(1090, "Flower Cat", "Texas", "Austin"),
    _row(1916, "Manor at Silo Falls", "Maryland", "Sparks"),
    _row(8759, "Sterling Falls", "Utah", "Sandy"),
    _row(4081, "Wythe Hotel", "New York", "Brooklyn"),
    _row(34, "74Wythe", "New York", "Brooklyn"),
    _row(20919, "LeForce Entertainment", "Texas", "Dallas"),
    _row(20920, "Dance Force Entertainment", "Texas", "Dallas", "Entertainment"),
    _row(1523, "Inns of Aurora", "New York", "Aurora"),
    _row(1832, "Logan Inn", "Pennsylvania", "New Hope"),
    _row(20118, "Olde Mill Inn", "New Jersey", "Basking Ridge"),
    _row(7990, "Castle Farms", "Michigan", "Charlevoix"),
    _row(567, "Castle Farm", "Maryland", "Monkton"),
    _row(100, "Oheka Castle", "New York", "Huntington"),
    _row(101, "Kohl Mansion", "California", "Burlingame"),
    _row(102, "The Barn at Forest Hill", "Georgia", "Atlanta"),
    _row(103, "Holly Hedge Estate", "Pennsylvania", "New Hope"),
    _row(104, "Bear Brook Valley", "New Jersey", "Tuxedo"),
    _row(105, "The Mill at Fine Creek", "Virginia", "Powhatan"),
    _row(106, "Millrace Pond Farm", "Ohio", "Troy"),
    _row(107, "Rose Hill Manor", "Maryland", "Leonardtown"),
    _row(108, "Rose Hill Mansion", "Georgia", "Atlanta"),
    _row(110, "The Vanderbilt", "Rhode Island", "Newport"),
    _row(111, "Loews Vanderbilt Hotel", "Tennessee", "Nashville"),
    _row(112, "Garden Vista Ballroom", "Texas", "Dallas"),
    _row(113, "Olde Mill Inn & Suites", "Ohio", "Dayton"),
    _row(114, "Pleasant Hill Barn", "Ohio", "Zanesville"),
]


def _fold(s):
    return " ".join(lookup.norm((s or "").replace("'", " ").replace("’", " ").replace("�", " ")).split())


def fake_search(term, cat="Venue"):
    """Words may be in the name, state or town (the real search keyword also reads the address); apostrophes read as spaces."""
    words = _fold(term).split()
    if not words:
        return []
    out = []
    for r in ROWS:
        if r["category"] != cat:
            continue
        hay = _fold("%s %s %s" % (r["name"], r["state"], r["address"]))
        if all(w in hay for w in words):
            out.append(dict(r))
    return out[:20]


@pytest.fixture(autouse=True)
def _offline(monkeypatch):
    monkeypatch.setattr(xano, "name_search", lambda term, token="", **kw: fake_search(term, kw.get("category", "Venue")))
    monkeypatch.setattr(app, "_any_vendor_search", lambda token, cats: (lambda term: fake_search(term, cats[0])))
    monkeypatch.setattr(app, "_price_or_none", lambda token, vid, full: None)
    monkeypatch.setattr(app, "OTHER_VENDOR_CATS", ("Photography",))


def run(text, fix, prefer=()):
    q = lookup.detect(text, "", v2=True, guard=True, dym=True, edits=True, strict=True)
    assert q, "not read as a lookup: %r" % text
    q["own_name"] = True
    if fix:
        lookup.apply_name_fixes(q)
    return app._find_and_price(q, "tok", True, list(prefer))


def names(res):
    return [m["name"] for m in res.get("matches") or []]


# ---- the visible misses (table 91 id in the comment): (typed text, expected status(es), expected first name)
POSITIVE = [
    ("Skylands manor", {"dym"}, "The Skylands Manor at the New Jersey State Botanical Garden"),      # 1, 2 (before and after)
    ("brooklyn botanic garden", {"found"}, "Brooklyn Botanic Garden"),                                   # 68
    ("terrain gardens at delval", {"found"}, "Terrain Gardens at DelVal"),                                # 112
    ("D vine vineyard", {"found"}, "D'Vine Grace Vineyard"),                                              # 145
    ("Pleasantdale, Château", {"found"}, "Pleasantdale Chateau"),                                    # 182
    ("Naninas in the park", {"found"}, "Nanina’s in the Park"),                                      # 183
    ("Look up flower fields st James", {"found"}, "Flowerfield"),                                         # 199
    ("silo falls", {"found"}, "Manor at Silo Falls"),                                                     # 215
    ("wythe", {"found", "best", "choices"}, "Wythe Hotel"),                                               # 216 (74Wythe is the other)
    ("What is the cost of Le Force DJ in dallas texas", {"dym"}, "LeForce Entertainment"),                # 11 (asked, not stated)
    ("castle farms michigan", {"found"}, "Castle Farms"),                                                 # 193
]


@pytest.mark.parametrize("text,statuses,first", POSITIVE)
def test_visible_miss_now_resolves(text, statuses, first):
    res = run(text, True)
    assert res["status"] in statuses, (res["status"], names(res))
    assert names(res)[0] == first
    assert res["status"] != "elsewhere"          # never "We don't have one in <the end of its own name>"


@pytest.mark.parametrize("text", ["Pleasantdale, Château", "Naninas in the park"])
def test_name_tail_read_as_place_was_the_cause(text):
    before = run(text, False)
    assert before["status"] == "elsewhere" and before.get("typed_place")      # today's wrong answer, reproduced
    assert run(text, True)["status"] == "found"


@pytest.mark.parametrize("text", ["D vine vineyard", "Look up flower fields st James", "castle farms michigan",
                                  "What is the cost of Le Force DJ in dallas texas"])
def test_other_causes_reproduced_with_the_flag_off(text):
    assert run(text, False)["status"] == "not_found"


# ---- names that must NOT become a different venue (a wrong venue shown is worse than "not found")
NEGATIVE = [
    ("Inn at millrace pond", {"Olde Mill Inn", "Inns of Aurora", "Logan Inn", "Olde Mill Inn & Suites"}),   # 20
    ("Inn at mill race pond", {"Olde Mill Inn", "Inns of Aurora", "Logan Inn", "Olde Mill Inn & Suites"}),   # 212
    ("The Inn at Millrace Pond in Hope NJ", {"Olde Mill Inn", "Inns of Aurora", "Logan Inn"}),
    ("d vine cuisine vineyard", {"D'Vine Cuisine"}),
    ("force dj", {"LeForce Entertainment", "Dance Force Entertainment"}),
    ("Flower cat st James", {"Flowerfield", "Flowerfield Celebrations"}),
    ("flower fields texas", {"Flowerfield", "The Flower Fields", "Flower Cat"}),
    ("pleasant hill chateau", {"Pleasantdale Chateau", "Pleasant Hill Barn"}),
    ("Skylands lodge new jersey", {"The Skylands Manor at the New Jersey State Botanical Garden"}),
    ("rose hill", {"Rose Hill Manor", "Rose Hill Mansion"}),          # two equal venues: never one of them stated
    ("holly farm", {"Holly Hedge Estate"}),
    ("Le Force dj dallas", {"Dance Force Entertainment"}),
    ("castle farms ohio", {"Castle Farms", "Castle Farm"}),
    ("flower fields idaho", {"Flowerfield", "The Flower Fields"}),
    ("the mill", {"The Mill at Fine Creek"}),
    ("bear valley", {"Bear Brook Valley"}),
    ("oheka", set()),                                                  # control: this one IS found (see below)
    ("naninas park hotel", {"Nanina’s in the Park"}),
    ("terrain gardens", {"Terrain Gardens at DelVal"}),                # three Terrain Gardens: never one stated alone
    ("sterling falls maryland", {"Manor at Silo Falls"}),
    ("silo falls utah", {"Manor at Silo Falls"}),
    ("garden vista ballroom new york", {"Garden Vista Ballroom"}),
    ("vanderbilt hall", {"The Vanderbilt", "Loews Vanderbilt Hotel"}),
    ("the vanderbilt at south beach", set()),                          # existing "elsewhere" behaviour, unchanged by the flag
]


def _stated(res):
    return names(res)[:1] if res["status"] in ("found", "best", "elsewhere") else []


@pytest.mark.parametrize("text,forbidden", NEGATIVE)
def test_no_wrong_venue_is_stated(text, forbidden):
    q = lookup.detect(text, "", v2=True, guard=True, dym=True, edits=True, strict=True)
    if not q:
        return                                       # not a lookup at all: the model reads it, as before
    on, off = run(text, True), run(text, False)
    # the flag never states a venue that today's code does not state (a not_found / dym / other venue becoming "found")
    if _stated(on):
        assert _stated(on) == _stated(off), (text, off["status"], names(off), on["status"], names(on))
    if _stated(on) and not _stated(off):
        assert _stated(on)[0] not in forbidden


# real venues that the flag now resolves from a name + their own town / state, or a joined spelling (checked: right venue)
ALSO_RESOLVED = [
    ("Le Force", "LeForce Entertainment"),
    ("flower fields carlsbad ca", "The Flower Fields"),
    ("castle farms maryland", "Castle Farm"),          # the Maryland one, by its own state
    ("castle farm michigan", "Castle Farms"),          # the Michigan one, plural ignored
]


@pytest.mark.parametrize("text,first", ALSO_RESOLVED)
def test_name_plus_own_town_or_state_resolves_to_that_venue(text, first):
    assert names(run(text, True))[0] == first
    assert run(text, False)["status"] == "not_found"


def test_control_oheka_is_found_with_and_without_the_flag():
    for fix in (False, True):
        assert names(run("oheka castle", fix))[0] == "Oheka Castle"


def test_inn_at_millrace_pond_is_not_found_not_olde_mill_inn():
    for t in ("Inn at millrace pond", "Inn at mill race pond"):
        assert run(t, False)["status"] == "elsewhere"            # today: a card for another venue, said as "elsewhere"
        res = run(t, True)
        assert res["status"] in ("not_found", "dym")             # the near-name is ASKED about at most, never stated
        assert res["status"] != "dym" or names(res) == ["Millrace Pond Farm"]


def test_flag_off_by_default_and_apply_sets_nothing_else():
    assert config.LOOKUP_NAME_FIXES is False
    q = lookup.detect("oheka castle")
    before = dict(q)
    assert "namefix" not in before
    lookup.apply_name_fixes(q)
    assert q["namefix"] is True and q["v2"] == "fix"


def test_joined_match_rules():
    jm = lookup.joined_match
    assert not jm("d vine vineyard", "D'Vine Grace Vineyard")            # off: 5 letters is below the old 6
    assert jm("d vine vineyard", "D'Vine Grace Vineyard", "fix")
    assert not jm("d vine vineyard", "D'Vine Cuisine", "fix")            # a typed type word must be in the name
    assert jm("le force", "LeForce Entertainment", "fix")
    assert not jm("le force", "LeForce Entertainment")
    assert jm("holly hedge", "HollyHedge Estate", True) and jm("holly hedge", "HollyHedge Estate", "fix")
    assert not jm("holly farm", "HollyHedge Estate", "fix")
    assert not jm("oak ox", "Oakland Oxford", "fix")                      # whole words only
    assert not jm("the barn", "Thebarn Estate", "fix")                    # one distinctive word is never a join


def test_tail_match_needs_the_venues_own_town_and_whole_name():
    pool = [r for r in ROWS]
    assert [m["name"] for m in lookup.tail_match("flower fields st James", pool)] == ["Flowerfield"]
    assert [m["name"] for m in lookup.tail_match("flower fields carlsbad", pool)] == ["The Flower Fields"]   # its own town
    assert lookup.tail_match("flower fields st james ny", pool) == []                # only a town tail of 1-3 words is read
    assert lookup.tail_match("flower fields boise", pool) == []
    assert lookup.tail_match("castle farms michigan", pool)[0]["name"] == "Castle Farms"
    assert lookup.tail_match("castle farm michigan", pool)[0]["name"] == "Castle Farms"   # plural ignored; the town is Michigan's
    assert lookup.tail_match("castle farms maryland", pool)[0]["name"] == "Castle Farm"   # the Maryland one, by its own state


def test_status_text_unchanged_flag_off_for_a_found_venue(monkeypatch):
    a, b = run("brooklyn botanic garden", False), run("brooklyn botanic garden", True)
    assert a["status"] == b["status"] == "found" and names(a) == names(b)
