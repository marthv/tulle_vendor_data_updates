"""Fix round 1 on data answers (independent check 2026-12-27): one test per flaw. Made-up listings and names only."""
import pytest

import listings as L
import llm
import privacy
from bot import Bot
from cards import esc
from fakes import FakeClaude, FakeKnowledge, FakeSlack, mention
from state import RateLimiter, State


def v(n, name, state="Texas", city="Austin", cat="Venue", fee=0, etype="", address=None, tokens=None):
    tokens = tokens if tokens is not None else [state]
    st = {"Texas": "TX", "Ohio": "OH", "Washington": "WA", "Kansas": "KS", "Washington DC": "DC"}.get(state, "")
    return {"id": n, "Vendor_ID": f"V{n}", "Name": name, "State": state, "Category": cat, "Validated_Data": "1",
            "merged_into": "", "flt_states": tokens, "flt_min_venue_fee": fee, "flt_min_ppfb": 0, "flt_min_fbmin": 0,
            "Type_of_Entertainment": etype,
            "Address": address if address is not None else f"1 Main St, {city}, {st} 78701, USA"}


ROWS = ([v(1, "Alpha Hall", fee=4000), v(2, "Beta Barn", fee=6000), v(3, "Gamma Loft")]
        + [v(10 + i, f"Town Hall {i}") for i in range(10)]
        + [v(30, "Ohio Inn", state="Ohio", city="Columbus", fee=1000),
           v(31, "Roma Villa", state="International", fee=250000, tokens=["International", "country:Mexico"],
             address="Calle 1, Mexico"),
           v(32, "KC Hall", state="Kansas", city="Kansas City"),
           v(40, "Spin One", cat="Entertainment", etype="DJ"), v(41, "Spin Two", cat="Entertainment", etype="Band, DJ"),
           v(42, "Strum", cat="Entertainment", etype="Band"), v(43, "Mystery", cat="Entertainment", etype=""),
           v(50, "Lens", cat="Photography"), v(51, "Shutter", cat="Photography", address=""),
           v(52, "Aperture", cat="Photography", address="")])
PDFS = {"V1": [{"Vendor_ID": "V1", "Show_PDF": True, "PDF_Link": "https://drive.example/x"}]}


def ask(q, prior=None):
    req = L.parse(q, ROWS, prior=prior)
    return req, L.run(req, ROWS, PDFS, [], 1798300000, 1798300000)


# 1 ----------------------------------------------------------------------------------------------------------------
@pytest.mark.parametrize("q,n", [("how many djs in texas", 2), ("how many bands in texas", 2),
                                 ("how many entertainment listings in texas", 4)])
def test_djs_and_bands_are_counted_by_type(q, n):
    _, r = ask(q)
    assert r.values["total"] == n
    if "entertainment" not in q:
        assert "1 of 4 entertainment listings in Texas have no type" in r.text


# 2 ----------------------------------------------------------------------------------------------------------------
def test_no_typical_fee_outside_the_us_and_international_left_out():
    with pytest.raises(L.Cannot, match="currency"):
        ask("average venue fee in mexico")
    with pytest.raises(L.Cannot, match="currency"):
        ask("average venue fee for international venues")
    _, r = ask("what is the average venue fee?")
    assert r.values["average"] == pytest.approx(11000 / 3) and "International listings are left out" in r.text
    assert "differ on purpose" in r.text


# 3 ----------------------------------------------------------------------------------------------------------------
def test_accepted_words_are_applied_or_refused():
    _, r = ask("which state has the fewest venues")
    assert r.values["first"][0][1] == 1 and r.values["first"][-1][0] == "Texas" and "Fewest first" in r.text
    with pytest.raises(L.Cannot, match="by \"city\""):
        ask("how many venues by city")
    _, r = ask("how many venues have a venue fee in texas")
    assert r.values["n"] == 2 and "a venue fee on file" in r.text
    _, r = ask("venue count by category")
    assert {k for k, _n in r.values["first"]} == {"Venue", "Photography", "Entertainment"}
    with pytest.raises(L.Cannot):
        ask("venue breakdown in texas")


# 5 ----------------------------------------------------------------------------------------------------------------
@pytest.mark.parametrize("follow,metric,state,n", [
    ("and in ohio?", "without_price", "Ohio", 0), ("what about ohio", "without_price", "Ohio", 0),
    ("and florida?", "without_price", "Florida", 0), ("ok and which ones have no pdf?", "without_pdf", "Texas", 11),     # round 3: of the ones with no price
    ("ohio?", "without_price", "Ohio", 0), ("what about photographers", "without_price", "Texas", 3)])
def test_follow_ups_carry_the_earlier_question(follow, metric, state, n):
    ctx = L.context(["which venues in texas have no price?"], ROWS)
    assert L.is_follow_up(follow)
    req, r = ask(follow, prior=ctx)
    assert (req["metric"], req["state"]) == (metric, state) and r.values["n"] == n


def test_follow_up_that_cannot_be_applied_refuses_and_chatter_is_left_alone():
    ctx = L.context(["how many venues in texas?"], ROWS)
    with pytest.raises(L.Cannot):
        ask("and what about barns?", prior=ctx)
    with pytest.raises(L.NotListing):
        ask("ok thanks", prior=ctx)
    after = L.context(["how many barn venues in texas?"], ROWS)     # round 3: the place, but no figure
    assert (after["state"], after["metric"]) == ("Texas", None)


def test_follow_up_in_a_thread(tmp_path):
    b, claude = bot_with(tmp_path)
    earlier = [{"text": "<@UBOT> which venues in texas have no price?", "ts": "1.0", "user": "U1"},
               {"text": "_Tulle Bot (automated):_ ...", "ts": "1.1", "bot_id": "B1"}]
    b.slack.replies = lambda c, t: earlier
    ev = mention("and in ohio?")
    ev["event"].update(thread_ts="1.0")
    assert b.handle(ev) == "listings:without_price"
    assert "of 1 venue in Ohio" in b.slack.posts[-1]["text"] and claude.answer_calls == []


# 6 ----------------------------------------------------------------------------------------------------------------
@pytest.mark.parametrize("q,state,city,said", [
    ("how many venues in tx", "Texas", "", "tx as Texas"), ("tx venues w/ a pdf", "Texas", "", "tx as Texas"),
    ("how many venues in dc", "Washington DC", "", "dc as Washington DC"),
    ("how many venues in austin tx", "Texas", "Austin", "tx as Texas"),
    ("how many venues in kansas city", "", "Kansas City", ""),
    ("how many venues in the US", "US", "", ""), ("how much is a venue in ohio on average", "Ohio", "", ""),
    ("venues with both a pdf and a price", "", "", "")])
def test_everyday_spellings_are_read_and_said(q, state, city, said):
    req, r = ask(q)
    assert req["state"] == state and req["city"].lower() == city.lower()
    if said:
        assert said in r.text


def test_nyc_is_read_as_new_york_city():
    req = L.parse("how many photographers in nyc", ROWS)
    assert (req["city"], req["state"]) == ("New York", "New York") and "nyc as New York" in req["said"][0]


def test_words_that_are_also_state_codes_are_not_states():
    assert L.find_places("show me venues or venues ok", ROWS)[0] == []
    assert L.find_places("venues in ok", ROWS)[0] == ["Oklahoma"]


@pytest.mark.parametrize("q,word", [("how many barn venues in texas", "barn"), ("how many venues in sometown", "sometown"),
                                    ("how many outdoor venues in tx", "outdoor")])
def test_a_refusal_names_the_word_and_suggests_a_question(q, word):
    with pytest.raises(L.Cannot) as e:
        ask(q)
    assert word in str(e.value) and '"how many venues' in str(e.value)


# 7 and 10 -----------------------------------------------------------------------------------------------------------
@pytest.mark.parametrize("q,hit", [
    ("venues in ohio with no pdf", True), ("ohio venues without a price", True), ("venues in texas?", True),
    ("texas pdf coverage?", True), ("tx venues with no pdf", True),
    ("what's on or off for photographers search filters", False), ("how many venue requests last week", False),
    ("how many merges so far", False), ("export venue_lookup_log", False),
    ("how many venue pages did couples view", False), ("is the free first vendor still on?", False),
    ("vendor portal?", False)])
def test_which_messages_are_listing_questions(q, hit):
    assert L.is_listing_ask(q) is hit


def test_short_data_questions_are_answered_and_change_question_is_not_refused(tmp_path):
    for q in ("venues in ohio with no pdf", "venues in texas?", "texas pdf coverage?"):
        b, claude = bot_with(tmp_path)
        assert b.handle(mention(q)).startswith("listings:") and claude.answer_calls == [] and claude.route_calls == []
    b, claude = bot_with(tmp_path)
    assert b.handle(mention("what's on or off for photographers search filters")) == "mention:answered"
    b, claude = bot_with(tmp_path)
    assert b.handle(mention("which vendors can log in to the portal?")) == "mention:answered"


def test_a_refusal_does_not_use_up_a_report(tmp_path):
    b, _ = bot_with(tmp_path)
    b.handle(mention("how many barn venues in texas"))
    assert b.state.reports_today() == 0


# 4 ----------------------------------------------------------------------------------------------------------------
def test_report_router_knows_nothing_about_listings():
    """The router's prompt and schema are what they were before listings existed (real-routing results: the report)."""
    assert "listings" not in llm.ROUTER_SYSTEM and "cannot_count" not in llm.ROUTER_SYSTEM
    assert set(llm.ROUTER_SCHEMA["properties"]) == {"report", "start_date", "end_date", "group_by", "plan", "table",
                                                    "columns", "include_internal", "clarifying_question"}


# 8 ----------------------------------------------------------------------------------------------------------------
def test_city_count_says_how_many_have_no_address():
    _, r = ask("how many photographers in austin")
    assert r.values["total"] == 1 and "2 of 3 Photography listings have no address saved" in r.text


# 9 ----------------------------------------------------------------------------------------------------------------
def down(text):
    raise RuntimeError("model down")


def test_name_check_down_holds_the_reply():
    g = privacy.Guard("asked by priya nandakumar about the banner", down)
    assert g.clean("I don't know priya.") == privacy.HELD
    g = privacy.Guard("how many barn venues in texas", down)
    assert g.clean("I can't count venues that way.") == "I can't count venues that way."
    assert g.clean('I don\'t know how to apply "barn"') == privacy.HELD


def test_a_name_after_4000_characters_is_still_found():
    seen = []

    def extract(text):
        seen.append(len(text))
        return {"people": ["Zelda"] if "Zelda" in text else [], "businesses": []}, 0.0

    g = privacy.Guard("venue pricing words " * 400 + "Zelda asked", extract)
    assert g.clean("Zelda asked.") == "[name] asked."
    assert len(seen) > 1 and max(seen) <= privacy.CHUNK


@pytest.mark.parametrize("name", ["rose", "grace", "will", "hope", "may"])
def test_a_wordlike_name_in_lower_case_goes(name):
    g = privacy.Guard(f"asked by {name}", lambda t: ({"people": [name], "businesses": []}, 0.0))
    assert name not in g.clean(f"{name} asked")


class Model(FakeClaude):
    def person_names(self, text):
        return {"people": [p for p in ("Jane Doe", "jane") if p in text][:1], "businesses": []}, 0.0


def test_hide_card_carries_no_typed_name(tmp_path):
    b, _ = bot_with(tmp_path, Model())
    b.handle(mention("hide V1 Jane Doe asked us to remove it"))
    card = str(b.store.all()[-1])
    assert "Jane" not in card and "asked us to remove it" in card


@pytest.mark.parametrize("q", ["change V1 description to A barn by the lake, says Jane Doe",
                               "change V1 contact to 555 0100, per Jane Doe"])
def test_edit_with_a_name_in_the_value_makes_no_card(tmp_path, q):
    b, _ = bot_with(tmp_path, Model())
    assert b.handle(mention(q)) == "vendor:vendor_edit:declined"
    assert b.store.all() == [] and "Jane" not in str(b.slack.posts)


# -------------------------------------------------------------------------------------------------------------------
class Xano:
    enabled = True

    def rows(self, t):
        return ({11: ROWS, 10: [p for ps in PDFS.values() for p in ps], 61: []}[int(t)], False)


def bot_with(tmp_path, claude=None):
    claude = claude or FakeClaude()
    claude.route_calls = []
    return Bot(slack=FakeSlack(), claude=claude, state=State(tmp_path / "s.json"), limiter=RateLimiter(), github=None,
               know=FakeKnowledge, xano=Xano()), claude


def test_all_the_pdfs_for_a_venue_is_the_pdf_list_command():
    import pdf_list
    assert pdf_list.parse("all the pdfs for Alpha Hall") == "Alpha Hall"


@pytest.mark.parametrize("bad", ["2026-13-01", "last two weeks", "14/12/2026"])
def test_a_malformed_routed_date_never_reaches_a_report(tmp_path, bad):
    claude = FakeClaude()
    claude.route_result = {"report": "payments", "start_date": bad}
    b, _ = bot_with(tmp_path, claude)
    assert b.handle(mention("payments by day as a CSV")) == "report:bad-date"
    assert "couldn't read the dates" in b.slack.posts[-1]["text"] and b.state.reports_today() == 0


@pytest.mark.parametrize("name,half", [("Siobhan O'Malley-Vance", "Vance"), ("anjali d'souza", "souza")])
def test_half_of_a_joined_name_goes_too(name, half):
    g = privacy.Guard(f"forwarding from {name}", lambda t: ({"people": [name], "businesses": []}, 0.0))
    assert half.lower() not in g.clean(f"Ms {half} wrote.").lower()


@pytest.mark.parametrize("word", ["estate", "indian", "marine", "virgin", "pricey"])
def test_a_filter_word_is_never_read_as_something_close(word):
    with pytest.raises(L.Cannot, match=word):
        ask(f"how many {word} venues in texas")
