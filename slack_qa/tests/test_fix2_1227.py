"""Fix round 2 on data answers (independent re-check 2026-12-27, flaws A to F). Made-up listings and names only."""
import pytest

import listings as L
from fakes import FakeClaude, mention
from test_fix1_1227 import bot_with, v

ROWS = ([v(1, "Alpha Hall", fee=4000), v(2, "Beta Loft"), v(3, "Gamma Loft"),
         v(4, "Delta Loft")]
        + [v(10 + i, f"Town Hall {i}", city="Denver") for i in range(10)]
        + [v(30, "Ohio Inn", state="Ohio", city="Columbus", fee=1000),
           v(31, "Roma Villa", state="International", tokens=["International", "country:Mexico"], address="Calle 1, Mexico"),
           v(32, "Junk", state="International", tokens=["International", "country:Paris"], address="Rue 1, 75018 Paris"),
           v(33, "Paris Barn", state="Texas", city="Paris"),
           v(34, "Seine House", state="International", tokens=["International", "country:France"], address="Paris, France"),
           v(35, "Lone", state="Ohio", city="Toledo"),
           v(50, "Lens", cat="Photography", city="Denver")])
ROWS[1]["flt_min_ppfb"] = 90                       # V2: a price, no venue fee
PDFS = {f"V{n}": [{"Vendor_ID": f"V{n}", "Show_PDF": True, "PDF_Link": "x"}] for n in (1, 2, 3)}


def ask(q, prior=None):
    req = L.parse(q, ROWS, prior=prior)
    return req, L.run(req, ROWS, PDFS, [], 1798300000, 1798300000)


# A ----------------------------------------------------------------------------------------------------------------
@pytest.mark.parametrize("q", [
    "how many venues have just one pdf", "how many venues share a pdf", "how many venues have the same name",
    "how many states do we have venues in", "how many cities have venues", "how many venues are missing a state",
    "how many venues are missing a city", "how many venues are missing a name", "venues with no category",
    "how many venues have an all in price in texas", "how many venues have the right price",
    "how many venues have one pdf", "how many venues have each pdf", "how many venues have no guide",
    "how many venues are saturday", "how many venues have a peak season", "how many venues need a pdf",
    "how many venues have a pdf or not", "how many venues with and without a pdf",
    "venues with a price not missing a pdf", "venues not in texas with a price",
    "which venues with at least a pdf by state", "how many of those have a pdf", "how many venues is that from",
    "what percent of venues are in texas", "venues by state by category", "which state has the fewest average venue fee",
    "how many couples in texas venues", "how many stated venues in ohio"])
def test_a_word_is_never_swallowed(q):
    with pytest.raises(L.Cannot):
        ask(q)


def test_stated_is_not_read_as_states():
    with pytest.raises(L.Cannot, match="stated"):
        ask("stated venues in ohio")


@pytest.mark.parametrize("q", [
    "list the venues in texas with no pdf", "give me the names of the venues with no price",
    "which venues have no pdf, list them all", "how many venues do we have in all", "all venues with a pdf",
    "how many pricing pdfs do we have", "how many pdf files do we have", "how many venues have a price on file",
    "average peak season saturday venue fee in texas", "hi, how many venues in texas", "venue count by state",
    "which state has the most venues", "how many wedding vendors in texas", "how many venues can couples see",
    "how many venues do we have right now", "what share of venues have a pdf"])
def test_the_phrases_the_code_applies_still_work(q):
    ask(q)


# B ----------------------------------------------------------------------------------------------------------------
@pytest.mark.parametrize("first,then,city,state,metric", [
    ("how many venues in denver", "how many have a pdf", "denver", "", "with_pdf"),
    ("which venues in austin have no price", "how many venues have a pdf", "austin", "", "with_pdf"),
    ("how many venues in denver", "how many have no price", "denver", "", "without_price"),
    ("how many venues in texas", "what percent have a price", "", "Texas", "with_price"),
    ("average venue fee in ohio", "how many venues is that from", "", "Ohio", "typical_fee"),
    ("how many venues in texas", "show me the venues with no pdf", "", "Texas", "without_pdf")])
def test_a_follow_up_keeps_the_place_and_says_so(first, then, city, state, metric):
    ctx = L.context([first], ROWS)
    req = L.resolve(then, ROWS, ctx)
    assert (req["city"].lower(), req["state"], req["metric"]) == (city, state, metric)
    r = L.run(req, ROWS, PDFS, [], 1798300000, 1798300000)
    assert r.text.startswith(f"Still in {city.title() or state}")


@pytest.mark.parametrize("then", ["how many have a pdf overall", "how many venues have a pdf in total"])
def test_overall_drops_the_place(then):
    req = L.resolve(then, ROWS, L.context(["how many venues in denver"], ROWS))
    assert (req["city"], req["state"], req["still"]) == ("", "", "")


def test_a_refused_message_does_not_lose_the_place():
    assert L.context(["how many venues in denver", "how many barn ones"], ROWS)["city"].lower() == "denver"


def test_follow_up_in_a_thread_from_the_bot(tmp_path):
    b, claude = bot_with(tmp_path)
    b.slack.replies = lambda c, t: [{"text": "<@UBOT> how many venues in texas", "ts": "1.0", "user": "U1"}]
    for q in ("how many have no price", "what percent have a price"):
        ev = mention(q)
        ev["event"].update(thread_ts="1.0", ts="2.0")
        assert b.handle(ev).startswith("listings:with")
        assert "Still in Texas" in b.slack.posts[-1]["text"] and claude.answer_calls == []


# C ----------------------------------------------------------------------------------------------------------------
@pytest.mark.parametrize("q,metric,n", [
    ("how many venues in texas have a pdf but no venue fee", "pdf_no_fee", 2),
    ("how many venues in texas have pricing but no venue fee", "price_no_fee", 1),
    ("venues in texas with a price but no fee", "price_no_fee", 1),
    ("how many venues in texas have no venue fee", "without_fee", 14)])
def test_no_venue_fee_has_its_own_counts(q, metric, n):
    req, r = ask(q)
    assert req["metric"] == metric and r.values["n"] == n


@pytest.mark.parametrize("q", ["venues with a venue fee but no pdf", "venues with no pdf and no venue fee",
                               "venues with a venue fee but no price", "venues with a price or a venue fee"])
def test_other_fee_mixes_are_refused(q):
    with pytest.raises(L.Cannot):
        ask(q)


# D ----------------------------------------------------------------------------------------------------------------
@pytest.mark.parametrize("q,meant", [
    ("how many venues in india", "Indiana"), ("how many venues in texsa", "Texas"), ("how many venus in ohoi", "Ohio"),
    ("how many venues in denevr", "Denver")])
def test_a_near_miss_asks(q, meant):
    with pytest.raises(L.Cannot, match=f"Did you mean {meant}"):
        ask(q)


def test_one_letter_out_of_a_long_name_is_read_and_said():
    req, r = ask("how many venues in pennsylvnia")
    assert req["state"] == "Pennsylvania" and "pennsylvnia as Pennsylvania" in r.text


@pytest.mark.parametrize("q", ["how many venues in montana city", "how many venues in ohio city",
                               "how many venues in mexico city"])
def test_a_state_city_that_is_not_in_the_addresses_is_refused(q):
    with pytest.raises(L.Cannot, match="City"):
        ask(q)


def test_a_country_that_is_also_a_city_is_dropped_and_the_state_is_named():
    assert "Paris" not in L.countries(ROWS)
    req, r = ask("how many venues in paris")
    assert not req["state"] and "in Paris, Texas" in r.text and "outside the US" in r.text


def test_a_city_answer_names_its_state():
    assert "venues in Denver, Texas" in ask("how many venues in denver")[1].text


@pytest.mark.parametrize("q", ["how many venues in la", "how many venues in LA", "la venues with no price"])
def test_la_alone_is_asked_about(q):
    with pytest.raises(L.Cannot, match="Louisiana or Los Angeles"):
        ask(q)


def test_la_as_a_state_code_after_a_town():
    assert L.find_places("venues in toledo, LA", ROWS)[0] == ["Louisiana"]


# E ----------------------------------------------------------------------------------------------------------------
def test_mission_is_not_missing():
    with pytest.raises(L.Cannot, match="mission"):
        ask("how many mission venues in texas")


# F ----------------------------------------------------------------------------------------------------------------
class Model(FakeClaude):
    def person_names(self, text):
        return {"people": [p for p in ("Dana", "Julia", "Alpha") if p in text], "businesses": ["Cafe Julia"]}, 0.0


class Down(FakeClaude):
    def person_names(self, text):
        raise RuntimeError("model down")


@pytest.mark.parametrize("claude", [Model, Down])
@pytest.mark.parametrize("q", ["change V1 name to Cafe Julia - Dana wants this", "change V1 contact to 555-0100 thanks, Dana"])
def test_no_name_or_contact_card_carries_the_asker(tmp_path, claude, q):
    b, _ = bot_with(tmp_path, claude())
    assert b.handle(mention(q)) == "vendor:vendor_edit:declined"
    assert b.store.all() == [] and "Dana" not in str(b.slack.posts) and "Resend the value alone" in str(b.slack.posts)


def test_a_name_already_in_the_listing_name_is_allowed(tmp_path):
    b, _ = bot_with(tmp_path, Model())
    assert b.handle(mention("change V1 name to Alpha Hall and Gardens")) == "vendor:vendor_edit:proposed"


# small ------------------------------------------------------------------------------------------------------------
def test_by_state_lists_no_foreign_country_as_a_state():
    _, r = ask("which state has the fewest venues")
    assert {k for k, _n in r.values["first"]} <= {"Texas", "Ohio"}


def test_counting_cities_or_states_never_reaches_the_change_history():
    assert L.is_data_count("how many cities do we cover") and L.is_data_count("how many states do we cover")


@pytest.mark.parametrize("q", ["how many venues in northern california", "how many venues in the hudson valley"])
def test_an_area_is_not_counted_as_a_city(q):
    with pytest.raises(L.Cannot, match="area"):
        ask(q)


def test_a_city_name_in_several_states_names_each():
    rows = ROWS + [v(60, "Far Paris", state="Kansas", city="Paris")]
    r = L.run(L.parse("how many venues in paris", rows), rows, PDFS, [], 1798300000, 1798300000)
    assert "in Paris (Texas 1, Kansas 1)" in r.text


@pytest.mark.parametrize("q", ["how many venues in texas in total", "how many venues in texas, in total"])
def test_in_total_after_a_state_is_not_indiana(q):
    assert ask(q)[0]["state"] == "Texas"


def test_a_total_of_fees_is_not_a_count():
    with pytest.raises(L.Cannot, match="add fees"):
        ask("what is the total venue fee in texas")


def test_all_in_price_with_no_listing_word_is_refused():
    assert L.is_listing_ask("all in price in texas")
    with pytest.raises(L.Cannot, match="all"):
        ask("all in price in texas")
