"""A current 1-week buyer's free answers carry a short summary of what the PDF reader holds for each shown venue
(owner 2026-12-27: "Keep it high level... And then send them to the PDF", "Quote everything the reader finds"), and no
estimated total. Everyone else is unchanged. Venue names, wording and figures here are invented."""
import datetime as dt
import json
import re

import pytest

import app
import assistant_access
import config
import free_trial
import trial_prices
import xano
from test_free_trial import FREE, FOREVER, LAPSED, rows  # noqa: F401
from test_trial_pdf_only import (FIGURE, FOUR_THEN_ONE, FOUR_WEEK, NO_PURCHASE, ONE_WEEK, VENUE, account,  # noqa: F401
                                 lookup_answer, model_answer, shown)

PAST = "2020-01-01"
SPACES = [
    {"space": "Barn", "Pricing_Year": "2027", "Venue_Fee_on_a_Peak_Season_Saturday": 8400,
     "Venue_Fee_on_Lowest_Saturday": 6100, "Per_Person_Food_and_Beverage_on_a_Peak_Season_Saturday": 120,
     "Food_and_Beverage_Min_on_a_Peak_Season_Saturday": 9000, "FB_Spend_Min_Type": "Overall Min Spend",
     "Ceremony_Fee": 900, "Admin_Service_Fee": 22, "Guest_Min_Highest_Sat": 80, "Max_Capacity_Seated": 200,
     "Venue_Offering": "Semi-Inclusive", "Outside_Ceremony_Space": "Yes"},
    {"space": "Loft", "Pricing_Year": "2027", "Venue_Fee_on_Lowest_Saturday": 3900, "Base_Menu_Fee_Per_Person": 75,
     "Base_Bar_Package_Per_Person": 38, "Admin_Service_Fee": 2200},
    {"space": "Barn", "Pricing_Year": "2024", "Venue_Fee_on_a_Peak_Season_Saturday": 1111},
]
HELD = {"8,400", "6,100", "3,900", "120", "9,000", "900", "22", "75", "38"}


@pytest.fixture
def reader(monkeypatch):
    """The reader's data and table 11's visibility, per vendor id. Returns the knobs."""
    knobs = {"spaces": {}, "hidden": set(), "fail": set(), "asked": []}

    def details(vid, with_amounts=False, with_currency=False):
        knobs["asked"].append(vid)
        if vid in knobs["fail"]:
            raise RuntimeError("xano down")
        return {"vendor_id": vid, "spaces": knobs["spaces"].get(vid, SPACES if vid == 7 else [])}

    monkeypatch.setattr(xano, "venue_details", details)
    monkeypatch.setattr(xano, "listed_venue", lambda vid: None if vid in knobs["hidden"] else
                        {"vendor_id": vid, "name": {7: "Alder Hall", 8: "Birch Mill"}.get(vid, "Venue %d" % vid)})
    return knobs


def figures(text):
    return set(re.findall(r"\$\s?(\d[\d,]*\d|\d)", text)) | set(re.findall(r"(\d+)%", text))


def lapse(user):
    return dict(user, date_until_access=PAST)


def two_venues(monkeypatch):
    import agent

    def run(token, u, access, messages, **kw):
        return ({"text": "Alder Hall is $6,100. All in it comes to $32,000, and Birch Mill about $41,500.\n\nWhich one?",
                 "cards": [dict(VENUE, reason="Rental $6,100."), dict(VENUE, vendor_id=8, name="Birch Mill")],
                 "more_cards": [], "chips": [], "widgets": []},
                {"model": "m", "input_tokens": 0, "cache_read_tokens": 0, "cache_write_tokens": 0, "output_tokens": 0,
                 "tool_calls": 0, "latency_ms": 1})
    monkeypatch.setattr(agent, "run", run)
    monkeypatch.setattr(app, "_submit_usage", lambda r: free_trial.record(r))


def ask(user, text="compare Alder Hall and Birch Mill"):
    with free_trial.question(user, text):
        return app._run_guarded("refine", "t", user, [{"role": "user", "content": text}], history=[])


def reopen(monkeypatch, user, turns):
    monkeypatch.setattr(app, "_auth", lambda a: ("t", user))
    monkeypatch.setattr(free_trial, "may_read_chat", lambda u, c: True)
    monkeypatch.setattr(xano, "get_chat", lambda uid, cid: {"id": cid, "title": "t"})
    monkeypatch.setattr(xano, "get_messages", lambda cid: [dict(t) for t in turns])
    return app.chat_detail(1, "x")["turns"]


def turn(out):
    return {"role": "assistant", "text": out["text"], "cards": out["cards"], "more_cards": [], "chips": [],
            "widgets": []}


# ---- what a 1-week account gets

@pytest.mark.parametrize("fields,said", [
    ({"Base_Menu_Fee_Per_Person": 145, "Base_Bar_Package_Per_Person": 48, "Admin_Service_Fee": 22},
     "Menu prices, bar prices and the service charge are in the PDF"),
    ({"Base_Menu_Fee_Per_Person": 145}, "Menu prices are in the PDF"),
    ({"Admin_Service_Fee": 22}, "The service charge is in the PDF")])
def test_a_venue_with_only_menu_bar_or_service_prices_is_not_called_unread(fields, said):
    block, priced = trial_prices.summary("Alder Hall", {"spaces": [dict(fields, space="Hall", Pricing_Year="2027")]})
    assert trial_prices.NO_DATA not in block and said in block and "(2027 pricing)" in block, block
    assert not priced and "$" not in block and "145" not in block and "22" not in block, block


@pytest.mark.parametrize("fields", [{"Base_Menu_Fee_Per_Person": 145}, {"Admin_Service_Fee": 22},
                                    {"Base_Bar_Package_Per_Person": 48}])
def test_no_refusal_sits_beside_prices_said_to_be_in_the_pdf(reader, monkeypatch, fields):
    reader["spaces"][7] = [dict(fields, space="Hall", Pricing_Year="2027")]
    out = trial_prices.pdf_only({"text": "Alder Hall fits your group. I don't have pricing for this venue.",
                                 "cards": [dict(VENUE)]}, summaries=True)
    text = out["text"]
    assert "in the PDF" in text and "don't have pricing" not in text and "fits your group" in text, text
    assert "check these against" not in text, text      # no figure shown, so nothing to check


def test_a_venue_with_nothing_read_keeps_the_refusal(reader, monkeypatch):
    reader["spaces"][7] = [{"space": "Hall", "Max_Capacity_Seated": 90}]
    out = trial_prices.pdf_only({"text": "I don't have pricing for this venue.", "cards": [dict(VENUE)]}, summaries=True)
    assert "don't have pricing" in out["text"] and trial_prices.NO_DATA in out["text"], out["text"]


def test_one_week_gets_the_summary_and_the_pointer(account, reader, monkeypatch):
    out = model_answer(monkeypatch, account(ONE_WEEK))
    text = out["text"]
    for want in ("Alder Hall", "2027 pricing", "$3,900 to $8,400", "$120 per guest", "minimum $9,000",
                 "$900", "minimum 80", "up to 200", "semi-inclusive", "Open pricing PDF"):
        assert want in text, (want, text)
    for cut in ("$75", "$38", "22%", "service charge 2", "menu $", "Menu $", "bar $", "Bar $"):   # left to the PDF
        assert cut not in text, (cut, text)
    assert "Menu prices, bar prices and the service charge are in the PDF" in text
    assert text.index("Open pricing PDF") < text.index("Want more like it?")


@pytest.mark.parametrize("route", ["search", "comparison", "named", "more"])
def test_one_week_never_gets_an_estimated_total(account, reader, monkeypatch, route):
    user = account(ONE_WEEK)
    if route == "search":
        out = model_answer(monkeypatch, user)
    elif route == "comparison":
        two_venues(monkeypatch)
        out = ask(user)
    elif route == "named":
        out = lookup_answer(monkeypatch, user)[0]
    else:
        history = [{"role": "assistant", "text": "Here.", "cards": [], "more_cards": [
            dict(VENUE), dict(VENUE, vendor_id=8), dict(VENUE, vendor_id=9)]}]
        with free_trial.question(user):
            out = app._more_reply(history, True)
    seen = shown(out)
    assert "$8,400" in seen, seen
    assert not re.search(r"32,000|41,500|estimate_total|estimate_label|Roughly", seen), seen
    assert "4-week plan and Forever" in out["text"]


def test_an_expired_four_week_then_one_week_is_a_one_week_account(account, reader, monkeypatch):
    text = model_answer(monkeypatch, account(FOUR_THEN_ONE))["text"]
    assert "$8,400" in text and "32,000" not in text


def test_a_comparison_of_two_summarises_both(account, reader, monkeypatch):
    reader["spaces"][8] = [{"space": "", "Venue_Fee_on_a_Peak_Season_Saturday": 12000}]
    two_venues(monkeypatch)
    text = ask(account(ONE_WEEK))["text"]
    assert "$8,400" in text and "Birch Mill" in text and "$12,000" in text


# ---- nothing that the reader does not hold

def test_only_figures_the_reader_holds_are_stated(account, reader, monkeypatch):
    two_venues(monkeypatch)
    text = ask(account(ONE_WEEK))["text"]
    assert figures(text) and figures(text) <= HELD, figures(text) - HELD
    assert "1,111" not in text and "2200" not in text and "2,200" not in text   # older year; not a percentage


def test_a_per_person_minimum_is_said_per_guest(account, reader, monkeypatch):
    reader["spaces"][7] = [{"space": "", "Food_and_Beverage_Min_on_a_Peak_Season_Saturday": 150,
                            "FB_Spend_Min_Type": "Per Person"}]
    assert "minimum $150 per guest" in model_answer(monkeypatch, account(ONE_WEEK))["text"]


def test_a_venue_the_reader_has_nothing_for_says_so(account, reader, monkeypatch):
    reader["spaces"][7] = []
    text = model_answer(monkeypatch, account(ONE_WEEK))["text"]
    assert "don't have any prices read from its pricing PDF" in text and "PDFs listed on its venue page" in text
    assert not figures(text)


def test_a_failed_read_claims_nothing(account, reader, monkeypatch):
    reader["fail"].add(7)
    text = model_answer(monkeypatch, account(ONE_WEEK))["text"]
    assert not figures(text) and "don't have any prices" not in text and trial_prices.ONE in text


def test_a_hidden_venue_is_not_summarised(account, reader, monkeypatch):
    reader["hidden"].add(7)
    text = model_answer(monkeypatch, account(ONE_WEEK))["text"]
    assert not figures(text) and trial_prices.HEAD not in text and 7 not in reader["asked"]


# ---- never-paid, lapsed, lapsing mid-chat

@pytest.mark.parametrize("who", [FREE, LAPSED], ids=["never-paid", "lapsed"])
def test_no_figure_for_never_paid_or_lapsed_on_any_route(account, reader, monkeypatch, who):
    account(ONE_WEEK)
    free_trial.reset(), assistant_access.clear_cache()
    two_venues(monkeypatch)
    outs = [ask(who), ask(who, "and what was that all in?")]
    for out in outs:
        assert not FIGURE.search(shown(out)) and trial_prices.HEAD not in out["text"], shown(out)
    history = [{"role": "assistant", "text": "Here.", "cards": [], "more_cards": [
        dict(VENUE), dict(VENUE, vendor_id=8), dict(VENUE, vendor_id=9)]}]
    with free_trial.question(who):
        out = app._more_reply(history, False)
    assert not FIGURE.search(shown(out)) and not reader["asked"], shown(out)


def test_a_named_venue_for_a_lapsed_account_has_no_figure(account, reader, monkeypatch):
    account(ONE_WEEK)
    free_trial.reset(), assistant_access.clear_cache()
    out, asked = lookup_answer(monkeypatch, LAPSED)
    assert asked == [False] and not reader["asked"] and trial_prices.HEAD not in out["text"]
    assert not re.search(r"32,000|estimate", shown(out))


def test_a_plan_that_lapses_mid_chat_gets_no_more_figures(account, reader, monkeypatch):
    user = account(ONE_WEEK)
    first = model_answer(monkeypatch, user)
    assert "$8,400" in first["text"]
    gone = lapse(user)
    assistant_access.clear_cache()
    second = model_answer(monkeypatch, gone, [turn(first)], "what was that fee again?")
    assert not FIGURE.search(shown(second)), shown(second)
    stored = [{"role": "user", "text": "a venue"}, turn(first), {"role": "user", "text": "again"}, turn(second)]
    for t in reopen(monkeypatch, gone, stored):
        if t["role"] == "assistant":
            assert not FIGURE.search(shown(t)) and trial_prices.HEAD not in t["text"], shown(t)


def test_no_purchase_on_file_stays_without_figures(account, reader, monkeypatch):
    out = model_answer(monkeypatch, account(NO_PURCHASE))
    assert not FIGURE.search(shown(out)) and not reader["asked"]


# ---- reopened chats

def test_a_reopened_chat_has_one_fresh_summary(account, reader, monkeypatch):
    user = account(ONE_WEEK)
    first = model_answer(monkeypatch, user)
    free_trial._TOTAL[user["id"]] = 1
    reader["spaces"][7] = [{"space": "", "Venue_Fee_on_a_Peak_Season_Saturday": 7000}]   # read again since
    answer = reopen(monkeypatch, user, [{"role": "user", "text": "a venue"}, turn(first)])[1]
    assert answer["text"].count(trial_prices.HEAD) == 1 and answer["text"].count(trial_prices.REPORT) == 1
    assert "$7,000" in answer["text"] and "8,400" not in answer["text"], answer["text"]


def test_a_venue_hidden_since_drops_out_of_a_reopened_chat(account, reader, monkeypatch):
    user = account(ONE_WEEK)
    first = model_answer(monkeypatch, user)
    free_trial._TOTAL[user["id"]] = 1
    reader["hidden"].add(7)
    answer = reopen(monkeypatch, user, [{"role": "user", "text": "a venue"}, turn(first)])[1]
    assert not FIGURE.search(shown(answer)) and trial_prices.HEAD not in answer["text"], shown(answer)


# ---- the page layout that shows one short line

@pytest.mark.parametrize("pays,want", [(ONE_WEEK, True), (NO_PURCHASE, False)], ids=["1-week", "no-purchase"])
def test_photo_first_keeps_the_pointer_and_the_summary(account, reader, monkeypatch, pays, want):
    import photo_first
    two_venues(monkeypatch)
    monkeypatch.setattr(config, "PHOTO_FIRST", True)
    monkeypatch.setattr(photo_first, "on", lambda user=None: True)
    user = account(pays)
    with free_trial.question(user, "a venue"):
        out = app._run_guarded("refine", "t", user, [{"role": "user", "content": "a venue"}], history=[])
        page = app._pf(out, user, asked="a venue")
    assert page["photo_first"] and trial_prices.REPORT in page["text"], page["text"]
    assert ("$8,400" in page["text"]) is want and (trial_prices.HEAD in page["text"]) is want


# ---- unchanged

def test_four_week_is_unchanged(account, reader, monkeypatch):
    out = model_answer(monkeypatch, account(FOUR_WEEK))
    assert "$32,000" in out["text"] and trial_prices.HEAD not in out["text"] and not reader["asked"]


@pytest.mark.parametrize("case", ["switch off", "forever"])
def test_switches_off_and_forever_are_unchanged(account, reader, monkeypatch, case):
    user = account(ONE_WEEK)
    if case == "forever":
        user = dict(FOREVER)
    else:
        monkeypatch.setattr(config, "ASSISTANT_FREE_QUESTIONS", 0)
        monkeypatch.setattr(config, "ASSISTANT_FOREVER_ONLY", False)      # otherwise the gate refuses them
        monkeypatch.setattr(config, "ASSISTANT_MEMBERS_ONLY", False)
    with free_trial.question(user, "a venue") as t:
        assert t is None
    assert app._trial_agent_args() == {}
    out = model_answer(monkeypatch, user)
    assert trial_prices.HEAD not in out["text"] and not reader["asked"]


def test_the_model_is_told_the_app_adds_the_pdf_figures(account, reader, monkeypatch):
    with free_trial.question(account(ONE_WEEK), "a venue"):
        assert app._trial_agent_args() == {"trial_plan": "pdf_only_summary"}
    free_trial.reset(), assistant_access.clear_cache()
    with free_trial.question(account(NO_PURCHASE), "a venue"):
        assert app._trial_agent_args() == {"trial_plan": "pdf_only"}
