"""Fix round 3 on data answers (final check 2026-12-27, the blocking table). Made-up listings and names only."""
import pytest

import listings as L
from fakes import mention
from test_fix1_1227 import bot_with, v

ROWS = ([v(1, "Alpha Hall", fee=4000), v(2, "Beta Loft"), v(3, "Gamma Loft"), v(4, "Delta Loft")]
        + [v(10 + i, f"Town Hall {i}", city="Denver") for i in range(10)]
        + [v(30, "Ohio Inn", state="Ohio", city="Columbus", fee=1000),
           v(31, "Ohio Barn", state="Ohio", city="Columbus"),
           v(32, "Ohio Loft", state="Ohio", city="Toledo"),
           v(33, "Ohio Yard", state="Ohio", city="Toledo"),
           v(36, "Tulsa Hall", state="Oklahoma", address="1 Main St, Tulsa, OK 74103, USA"),
           v(50, "Lens", cat="Photography", city="Denver")])
ROWS[1]["flt_min_ppfb"] = 90          # V2: a price, no venue fee
for r in ROWS:
    if r["Vendor_ID"] == "V31":
        r["flt_min_fbmin"] = 500      # Ohio: V30 fee, V31 price no fee, V32 and V33 nothing
PDFS = {f"V{n}": [{"Vendor_ID": f"V{n}", "Show_PDF": True, "PDF_Link": "x"}] for n in (1, 2, 3, 30, 32)}


def run(req):
    return L.run(req, ROWS, PDFS, [], 1798300000, 1798300000)


def thread(*texts):
    """The request and reply for the last message, read after the earlier ones."""
    ctx = L.context(list(texts[:-1]), ROWS)
    req = L.resolve(texts[-1], ROWS, ctx)
    return req, run(req)


# 1: "of those" is the set the previous answer counted -------------------------------------------------------------
@pytest.mark.parametrize("first,then,n,total", [
    ("venues in ohio with a price", "how many of those have no venue fee", 1, 2),
    ("venues in texas with no price", "how many of those have a pdf", 1, 12),
    ("venues in ohio with a pdf", "how many of them have a price", 1, 2),
    ("venues in ohio with no price", "which ones have a pdf", 1, 2),
    ("which venues in ohio have no price", "how many of these have no pdf", 1, 2)])
def test_of_those_is_the_counted_set(first, then, n, total):
    _, r = thread(first, then)
    assert (r.values["n"], r.values["total"]) == (n, total)


def test_of_those_chains_and_is_said():
    _, r = thread("venues in ohio with a pdf", "how many of those have no price", "and how many of those have a venue fee")
    assert r.values["total"] == 1 and "with a pricing PDF" in r.text and "no price on file" in r.text
    _, r = thread("venues in ohio with a price", "how many of those have no venue fee", "and in texas?")
    assert r.values["total"] == 2 and "with a price on file" in r.text          # V1 and V2 in Texas


@pytest.mark.parametrize("texts", [
    ("venues in ohio with a price", "how many of those in texas have a pdf"),
    ("venues in ohio with a price", "how many of those photographers have a pdf"),
    ("how many venues in ohio", "how many of those are in texas"),
    ("venues by state with no pdf", "how many of those have a price"),
    ("venues in ohio with a price", "those by state"),
    ("average venue fee in ohio", "how many of those have a pdf"),
    ("venues in ohio with a price", "thanks", "how many of those have a pdf"),
    ("how many estate venues in denver", "how many of those have a pdf"),
    ("venues in ohio with a price", "how many of those have one"),
    ("venues in ohio with a pdf", "how many venues have a price and how many of those have a fee")])
def test_a_set_that_cannot_be_carried_is_refused(texts):
    with pytest.raises(L.Cannot):
        thread(*texts)


def test_their_and_a_bare_how_many_of_them():
    _, r = thread("venues in ohio with a price", "what about their pdfs")
    assert (r.values["n"], r.values["total"]) == (1, 2)
    _, r = thread("venues in ohio with a price", "how many of them")
    assert (r.values["n"], r.values["total"]) == (2, 4)


# 2: time words ----------------------------------------------------------------------------------------------------
@pytest.mark.parametrize("q", [
    "how many pdfs today", "how many venues got a pdf today", "how many venues got pricing today",
    "how many pdfs this week", "how many venues yesterday", "how many venues this month", "how many new venues in ohio",
    "how many venues recently got a price", "how many pdfs added", "any new venues in texas?"])
def test_time_words_are_refused(q):
    with pytest.raises(L.Cannot, match="no date added"):
        L.parse(q, ROWS)


def test_time_words_in_a_follow_up_and_places_with_new():
    for then in ("and today?", "how many this week", "how many were added this month"):
        with pytest.raises(L.Cannot, match="no date added"):
            thread("how many venues in ohio", then)
    with pytest.raises(L.Cannot, match="place"):
        L.parse("how many venues in new albany", ROWS)
    L.parse("how many venues in new york", ROWS)


# 3: after a refusal -----------------------------------------------------------------------------------------------
def test_a_refused_message_hands_on_its_place():
    _, r = thread("how many estate venues in denver", "how many venues have a pdf")
    assert r.values["total"] == 10 and "Still in Denver" in r.text
    _, r = thread("how many estate venues in denver", "how many venues have a pdf overall")
    assert r.values["total"] == 19
    _, r = thread("how many estate venues in denver", "how many venues in ohio have a pdf")
    assert r.values["total"] == 4
    _, r = thread("how many venues in ohio", "how many estate venues in denver", "how many venues have a pdf")
    assert r.values["total"] == 10
    req, _ = thread("how many estate photographers in denver", "how many have a price")
    assert req["category"] == "Photography" and req["city"].lower() == "denver"


@pytest.mark.parametrize("texts", [
    ("how many estate venues in denver", "and in ohio?"),
    ("how many venues near boston with a pdf", "how many venues have a pdf"),
    ("how many venues in rome", "how many venues have a pdf"),
    ("how many venues in texas or ohio", "how many venues have a pdf"),
    ("how many venues and photographers in texas", "how many have a pdf")])
def test_after_a_refusal_nothing_is_guessed(texts):
    with pytest.raises(L.Cannot):
        thread(*texts)


# 4: "or" ----------------------------------------------------------------------------------------------------------
@pytest.mark.parametrize("q", [
    "how many venues in ohio dont have a price or a pdf", "how many venues in ohio have a pdf or no price",
    "venues with no price or pdf in ohio", "venues without a pdf or a price", "venues with a price or no price",
    "venues in ohio with a pdf or a price", "venues with no venue fee or no pdf", "venues missing a price or with a pdf",
    "venues with no price or with a pdf or photos"])
def test_or_is_never_read_as_and(q):
    with pytest.raises(L.Cannot):
        L.parse(q, ROWS)


@pytest.mark.parametrize("q", [
    "how many venues in ohio have no pdf or no price", "how many venues in ohio are missing a price or a pdf",
    "which venues in ohio are missing a pdf or price"])
def test_the_true_union(q):
    req = L.parse(q, ROWS)
    assert req["metric"] == "missing" and "Of 4 venues" in run(req).text
    assert run(req).values["missing"] == 3                                  # V31 no PDF, V32 no price, V33 neither


# 5: venues we don't hold ------------------------------------------------------------------------------------------
@pytest.mark.parametrize("q", [
    "what venues are we missing in austin", "which venues are missing from the app in texas",
    "which venues in texas are not on tulle", "what venues don't we have in ohio", "which venues are we missing",
    "venues we don't have yet in denver", "list the missing venues in texas", "what vendors aren't listed in ohio"])
def test_venues_we_do_not_hold(q):
    with pytest.raises(L.Cannot, match="we don't hold"):
        L.parse(q, ROWS)


@pytest.mark.parametrize("q,metric", [
    ("how many venues are missing a price", "without_price"), ("which venues are we missing a pdf for", "without_pdf"),
    ("which venues are missing a pdf", "without_pdf"), ("which venues don't we have a price for", "without_price"),
    ("how many venues are missing venue fees", "without_fee"), ("what's missing in texas", "missing")])
def test_missing_a_price_or_pdf_still_works(q, metric):
    assert L.parse(q, ROWS)["metric"] == metric


# 6: two-letter words ----------------------------------------------------------------------------------------------
@pytest.mark.parametrize("q", [
    "how many venues do we have, ok?", "how many venues do we have ok", "how many venues, or?",
    "give me venues with a pdf", "show me venues with a pdf"])
def test_a_trailing_word_is_not_a_state(q):
    assert L.parse(q, ROWS)["state"] == ""


@pytest.mark.parametrize("q", [
    "how many venues in ok", "how many ok venues", "ok venues with a pdf", "how many venues in tulsa, ok"])
def test_a_state_position_is(q):
    assert L.parse(q, ROWS)["state"] == "Oklahoma"


# 7: "did you mean" and filler openers -----------------------------------------------------------------------------
@pytest.mark.parametrize("reply", ["yes", "Yep", "y", "texas", "Texas."])
def test_yes_runs_the_question(reply):
    with pytest.raises(L.Cannot, match="Did you mean Texas"):
        L.parse("how many venues in texsa have a pdf", ROWS)
    req, r = thread("how many venues in texsa have a pdf", reply)
    assert req["state"] == "Texas" and req["metric"] == "with_pdf" and r.values["n"] == 3


def test_no_asks_what_they_meant_and_the_next_thread_message_works():
    with pytest.raises(L.Cannot, match="what did you mean"):
        thread("how many venues in texsa", "no")
    _, r = thread("how many venues in texsa", "yes", "and how many of those have a pdf")
    assert r.values["n"] == 3


@pytest.mark.parametrize("q", ["yo how many venues in texas", "so how many venues in texas",
                               "hey how many venues in texas", "ok so how many venues in texas",
                               "yo, so how many venues in texas"])
def test_filler_openers_are_dropped(q):
    assert L.parse(q, ROWS)["state"] == "Texas"


def test_through_the_bot(tmp_path, monkeypatch):
    import test_fix1_1227 as f1
    monkeypatch.setattr(f1, "ROWS", ROWS)
    monkeypatch.setattr(f1, "PDFS", PDFS)
    b, _ = bot_with(tmp_path)
    b.slack.replies = lambda c, t: [{"text": "<@UBOT> how many venues in texsa have a pdf", "ts": "1.0", "user": "U1"}]
    assert b.handle(mention("yes", ts="2.0", thread_ts="1.0")) == "listings:with_pdf"
    assert "in Texas have a pricing PDF" in b.slack.posts[-1]["text"]
    assert b.handle(mention("no", ts="3.0", thread_ts="1.0")) == "listings:cannot-count"
