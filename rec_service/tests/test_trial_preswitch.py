"""Before the free-question switches go on (2026-12-27): the server removes every price form from a trial answer for
an account with no price access, sends it no price band, and tidies the 1-week summary. Names, wording and figures
here are invented."""
import types
from unittest import mock

import pytest

import agent
import app
import config
import free_mode
import free_trial
import trial_prices
import xano
from test_free_trial import FREE, LAPSED, rows  # noqa: F401
from test_trial_pdf_only import FOUR_WEEK, NO_PURCHASE, ONE_WEEK, account, model_answer, shown  # noqa: F401
from test_trial_one_week_summary import SPACES, reader  # noqa: F401

WHO = ["never-paid", "lapsed", "no-purchase"]


def person(account, who):
    paying = account(NO_PURCHASE)          # also sets the live settings and the patched reads
    return {"never-paid": FREE, "lapsed": LAPSED, "no-purchase": paying}[who]


def answer(monkeypatch, user, said, reason="", chip=None, history=(), text="a venue near Dover"):
    """The real _run_guarded with a model that says `said` (also as a card reason and a chip)."""
    def run(token, u, access, messages, **kw):
        card = {"vendor_id": 7, "name": "Alder Hall", "category": "Venue", "reason": reason}
        return ({"text": said, "cards": [card], "more_cards": [], "chips": [chip] if chip else [], "widgets": []},
                {"model": "m", "input_tokens": 0, "cache_read_tokens": 0, "cache_write_tokens": 0, "output_tokens": 0,
                 "tool_calls": 0, "latency_ms": 1})
    monkeypatch.setattr(agent, "run", run)
    monkeypatch.setattr(app, "_submit_usage", lambda r: (free_trial.record(r), xano.log_usage(r)))
    with free_trial.question(user, text):
        free_trial.carry_limit(history)
        return app._run_guarded("refine", "t", user, [{"role": "user", "content": text}], history=list(history))


KEEP = "Alder Hall has a garden for the ceremony and a barn for dinner, with the details in its PDF."

LEAKS = [
    ("Alder Hall comes to $**9,800** for the barn.", "9,800"),
    ("Alder Hall comes to **$**9,800 for the barn.", "9,800"),
    ("Alder Hall comes to $\n9,800 for the barn.", "9,800"),
    ("Alder Hall comes to $\n9800 for the barn.", "9800"),
    ("The barn is 9,800$ on a Saturday.", "9,800"),
    ("The barn is USD 9,800 on a Saturday.", "9,800"),
    ("The barn is 500 euros on a Saturday.", "500"),
    ("The barn is 9,800 Dollars on a Saturday.", "9,800"),
    ("The barn is 9,800 DOLLARS on a Saturday.", "9,800"),
    ("The fee is 9,800 for the barn.", "9,800"),
    ("The fee is 9800.", "9800"),
    ("The rental is approx. 9800.", "9800"),
    ("The fee is 95 for each chair set.", "95"),
    ("Expect between $9,800 and 12,000 for the barn.", "12,000"),
    ("Expect between 9,800 and 12,000 for the barn.", "12,000"),
    ("It can run up to 12,000 in June.", "12,000"),
    ("Up to 12,000.", "12,000"),
    ("The rental is closer to two thousand.", "two thousand"),
    ("It is closer to two thousand or five thousand.", "thousand"),
    ("The rental is twenty-five hundred on Fridays.", "hundred"),
    ("Expect about ninety a head for dinner.", "ninety"),
    ("The barn lands in the low five figures.", "figures"),
    ("**Rental:** 9800", "9800"),
    ("The rental is 2000 for the loft.", "2000"),
    ("It is 9800 on Saturdays.", "9800"),
]


@pytest.mark.parametrize("who", WHO)
@pytest.mark.parametrize("said,figure", LEAKS, ids=[repr(s) for s, _ in LEAKS])
def test_no_price_form_reaches_an_account_without_prices(account, monkeypatch, who, said, figure):
    out = answer(monkeypatch, person(account, who), KEEP + "\n\n" + said, reason=said.replace("\n", " "),
                 chip=said[:80].replace("\n", " "))
    got = shown(out).replace("\\n", " ").replace("*", "")
    assert figure not in got, got
    assert "garden for the ceremony" in out["text"]


@pytest.mark.parametrize("who", WHO)
def test_a_reopened_chat_drops_the_same_forms(account, monkeypatch, who):
    user = person(account, who)
    answer(monkeypatch, user, KEEP)          # one trial question, so the chat is theirs to reopen
    stored = [{"role": "user", "text": "a barn"},
              {"role": "assistant", "text": KEEP + " The fee is 9,800 for the barn.",
               "cards": [{"vendor_id": 7, "name": "Alder Hall", "reason": "USD 9800 to rent."}],
               "chips": ["Closer to two thousand"]}]
    created = 10 ** 15
    monkeypatch.setattr(xano, "get_chat", lambda uid, cid: {"id": cid, "title": "t", "created_at": created},
                        raising=False)
    monkeypatch.setattr(xano, "get_messages", lambda cid: [dict(t) for t in stored])
    monkeypatch.setattr(app, "_auth", lambda a: ("t", user))
    out = app.chat_detail(3, "x")
    got = str(out["turns"])
    for figure in ("9,800", "9800", "two thousand"):
        assert figure not in got, got


ORDINARY = [
    "It seats 150 guests and holds up to 1,500 people standing.",
    "Guest minimum is 100 and capacity is 1,200.",
    "The farm sits on 2,000 acres, about 45 minutes from Dover.",
    "It opened in 1998 and has 2027 dates open for June 12, 2027.",
    "It is 12 miles out, roughly 20 km, with parking for 80 cars.",
    "Over two thousand couples have looked at it, and it was built two hundred years ago.",
    "Your package of photos covers 8 hours with 150 chairs included.",
    "The grand staircase leads to one grand ballroom.",
    "Rental covers 10 hours on your date in 2027.",
    "The rental runs from 10 a.m. to 11 p.m. on Saturdays.",
    "The minimum of 100 guests applies to 2027 pricing, which is in the PDF.",
]


@pytest.mark.parametrize("who", WHO)
@pytest.mark.parametrize("said", ORDINARY)
def test_ordinary_numbers_stay(account, monkeypatch, who, said):
    if "pricing" in said or "price" in said.lower():
        said = said.replace(", which is in the PDF", "").replace("to 2027 pricing", "in 2027")
    out = answer(monkeypatch, person(account, who), KEEP + "\n\n" + said, reason=said)
    assert said in out["text"], out["text"]


@pytest.mark.parametrize("who", WHO)
def test_the_couples_own_budget_may_be_repeated(account, monkeypatch, who):
    said = "With your 30,000 budget in mind, here is a barn with a garden."
    out = answer(monkeypatch, person(account, who), KEEP + "\n\n" + said, text="barns, our budget is 30,000")
    assert said in out["text"], out["text"]
    out = answer(monkeypatch, person(account, who), KEEP + " The barn fee is 30,000.", text="is it under 30,000?")
    assert "30,000" not in shown(out)


def test_a_percentage_that_is_not_a_charge_passes_the_new_remover():
    assert not free_mode.has_amount("90% of reviews mention the garden, and it is 100% outdoor.")


def test_a_4_week_account_keeps_its_figures(account, monkeypatch):
    out = answer(monkeypatch, account(FOUR_WEEK), KEEP + " The fee is 9,800 and about two thousand for chairs.")
    assert "9,800" in out["text"] and "two thousand" in out["text"]


def test_an_account_outside_the_trial_is_untouched(account, monkeypatch):
    account(NO_PURCHASE)
    monkeypatch.setattr(config, "ASSISTANT_FREE_QUESTIONS", 0)
    said = KEEP + " The fee is 9,800."
    result = {"text": said, "cards": [], "chips": ["closer to two thousand"]}
    assert free_trial.answer_filters(result) == result
    assert agent._light_card({"venue_fee_range": [2100, 2100]}).get("price_band")


@pytest.mark.parametrize("pays", [NO_PURCHASE, ONE_WEEK], ids=["no-purchase", "1-week"])
def test_an_answer_in_words_that_lost_a_figure_still_points_at_the_pdf(account, monkeypatch, pays):
    user = account(pays)

    def run(token, u, access, messages, **kw):
        return ({"text": "The fee is 9,800.", "cards": [], "more_cards": [], "chips": [], "widgets": []},
                {"model": "m", "input_tokens": 0, "cache_read_tokens": 0, "cache_write_tokens": 0, "output_tokens": 0,
                 "tool_calls": 0, "latency_ms": 1})
    monkeypatch.setattr(agent, "run", run)
    monkeypatch.setattr(app, "_submit_usage", lambda r: free_trial.record(r))
    with free_trial.question(user, "and the fee?"):
        out = app._run_guarded("refine", "t", user, [{"role": "user", "content": "and the fee?"}])
    assert "9,800" not in out["text"] and trial_prices.REPORT in out["text"]


# ---------------------------------------------------------------- price bands

CARD = {"vendor_id": 7, "venue_fee_range": [2100, 2100], "estimate_total": 32000, "estimate_guests": 120}


@pytest.mark.parametrize("who", ["never-paid", "no-purchase"])
def test_no_price_band_in_a_trial_card_whatever_the_setting(account, monkeypatch, who):
    user = person(account, who)
    monkeypatch.setattr(config, "LIGHT_PRICE_BANDS", True)
    with free_trial.question(user, "a barn"):
        assert "price_band" not in agent._light_card(dict(CARD))
        assert "price_band" not in (agent._florist_view({"typical_total": 2100}, "light") or {})


def test_a_light_member_outside_the_trial_still_gets_bands(account, monkeypatch):
    person(account, "never-paid")
    monkeypatch.setattr(config, "LIGHT_PRICE_BANDS", True)
    assert agent._light_card(dict(CARD))["price_band"]
    monkeypatch.setattr(config, "LIGHT_PRICE_BANDS", False)
    assert "price_band" not in agent._light_card(dict(CARD))


@pytest.mark.parametrize("pays", [NO_PURCHASE, ONE_WEEK], ids=["no-purchase", "1-week"])
def test_the_model_is_given_no_band_and_no_draft_is_streamed(account, monkeypatch, pays):
    """The real agent.run with a stub model: what its search tool hands the model, and whether it streams."""
    user = account(pays)
    seen = {}

    class Stop(Exception):
        pass

    def runner(**kw):
        seen["stream"] = kw.get("stream", False)
        tool = next(t for t in kw["tools"] if (getattr(t, "name", None) or t.__name__) == "search_venues")
        seen["rows"] = getattr(tool, "func", tool)(states=["VT"])
        raise Stop

    client = types.SimpleNamespace(beta=types.SimpleNamespace(messages=types.SimpleNamespace(tool_runner=runner)))
    monkeypatch.setattr(agent, "claude_client", lambda: client)
    monkeypatch.setattr(config, "LIGHT_PRICE_BANDS", True)
    monkeypatch.setattr(config, "STREAM_TEXT", True)
    pricing = {"lines": [{"line": "Rental fee", "amount": 2100, "source": "venue", "vs_market": "typical"}]}
    monkeypatch.setattr(xano, "search_venues", lambda *a, **k: {"total_matches": 1, "venues": [
        {"vendor_id": 7, "vendor_idx": 7, "name": "Alder Hall", "state": "VT", "category": "Venue"}]}, raising=False)
    monkeypatch.setattr(xano, "cached_venue_pricing", lambda *a, **k: pricing, raising=False)
    monkeypatch.setattr(xano, "venue_pricing", lambda *a, **k: pricing, raising=False)
    quiet = mock.MagicMock()
    quiet.cancelled.return_value = False
    with free_trial.question(user, "barns in Vermont"):
        with pytest.raises(Stop):
            agent.run("t", user, True, [{"role": "user", "content": "barns in Vermont"}], detail="light",
                      progress=quiet, **app._trial_agent_args())
    assert "Alder Hall" in seen["rows"]
    assert "price_band" not in seen["rows"] and "$2K" not in seen["rows"], seen["rows"]
    assert seen["stream"] is False


# ---------------------------------------------------------------- the 1-week summary

def test_no_year_label_when_a_space_has_no_year(reader):
    spaces = [{"space": "Barn", "Pricing_Year": "2027", "Venue_Fee_on_Lowest_Saturday": 8000},
              {"space": "Loft", "Venue_Fee_on_Lowest_Saturday": 2500}]
    block, _ = trial_prices.summary("Alder Hall", {"spaces": spaces})
    assert "2027" not in block and "$2,500 to $8,000" in block
    block, _ = trial_prices.summary("Alder Hall", {"spaces": SPACES})      # every space dated: the label stays
    assert block.startswith("Alder Hall (2027 pricing)")


@pytest.mark.parametrize("currency,summarised", [("GBP", False), ("EUR", False), ("AUD", False), ("USD", True),
                                                 ("usd", True), ("", True)])
def test_another_currency_gets_the_pointer_only(account, monkeypatch, reader, currency, summarised):
    reader["spaces"][7] = [dict(SPACES[0], Currency=currency)]
    out = answer(monkeypatch, account(ONE_WEEK), KEEP)
    assert (trial_prices.HEAD in out["text"]) is summarised, out["text"]
    assert trial_prices.REPORT in out["text"]
    if not summarised:
        assert "8,400" not in out["text"]


def test_the_reading_carries_its_currency_only_when_asked(monkeypatch):
    row = {"VENDOR_ID": 7, "PDF_ID": 1, "Venue_Space_Name": "Barn", "Currency": "GBP",
           "Venue_Fee_on_Lowest_Saturday": 100}
    monkeypatch.setattr(xano, "_search_all", lambda table, f: [row] if table == 36 else [])
    monkeypatch.setattr(xano, "hidden_pdf_ids", lambda *a: set())
    assert xano.venue_details(7, with_amounts=True, with_currency=True)["spaces"][0]["Currency"] == "GBP"
    assert "Currency" not in xano.venue_details(7, with_amounts=True)["spaces"][0]     # paid answers: unchanged


@pytest.mark.parametrize("kind", ["Per Person Min Spend", "Per Guest", "per person", "Per Head Minimum"])
def test_a_per_person_minimum_says_per_guest(kind):
    block, _ = trial_prices.summary("Alder Hall", {"spaces": [
        {"Food_and_Beverage_Min_on_Lowest_Saturday": 150, "FB_Spend_Min_Type": kind}]})
    assert "minimum $150 per guest" in block


@pytest.mark.parametrize("kind", ["", "Overall Min Spend"])
def test_a_small_minimum_of_unknown_unit_is_left_out(kind):
    block, _ = trial_prices.summary("Alder Hall", {"spaces": [
        {"Food_and_Beverage_Min_on_Lowest_Saturday": 150, "FB_Spend_Min_Type": kind, "Ceremony_Fee": 900}]})
    assert "150" not in block and "900" in block


REFUSALS = [
    "I can't give you the rental figure here.",
    "I can’t share exact prices for these.",
    "I'm not able to quote the fee in this chat.",
    "I don't have the pricing for it here.",
    "Exact figures aren't something I can share here.",
]


@pytest.mark.parametrize("refusal", REFUSALS)
def test_no_refusal_sits_above_the_figures(account, monkeypatch, reader, refusal):
    out = answer(monkeypatch, account(ONE_WEEK), "Alder Hall has a garden. " + refusal + "\n\nWant more like it?")
    assert trial_prices.HEAD in out["text"] and "8,400" in out["text"]
    assert refusal not in out["text"], out["text"]
    assert "has a garden" in out["text"] and out["text"].endswith("Want more like it?")


def test_the_refusal_stays_when_there_are_no_figures(account, monkeypatch, reader):
    reader["spaces"][7] = []
    out = answer(monkeypatch, account(ONE_WEEK), "Alder Hall has a garden. " + REFUSALS[0])
    assert REFUSALS[0] in out["text"]
    reader["spaces"][7] = SPACES
    out = answer(monkeypatch, account(ONE_WEEK), "I can't confirm the date is open. I can't check your price limit.")
    assert "confirm the date" in out["text"] and "price limit" in out["text"]
