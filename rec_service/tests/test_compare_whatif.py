"""REC_COMPARE_WHATIF (2026-12-10): Compare answers a changed guest count, month or day with a "what changed" block, says which
months a venue's peak / lowest Saturday price covers, and offers follow-up prompts only when the venues' own data can answer.
From Des's screen-share of Compare on 2026-12-09. No network, no model.

What these tests are for: the flag OFF is byte-for-byte today's widget; every number in the new block is the card's own
formula; a day of the week never moves a total (table 36 holds Saturday prices only) and the block says so; a month a venue
does not list never changes its price; no sentence or prompt ranks, praises or grades a price; a couple without exact prices
gets none of it."""
import json
import pathlib
import re
import sys

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent))
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))

import pytest  # noqa: E402

import compare  # noqa: E402
import compare_whatif as cw  # noqa: E402
import config  # noqa: E402
import estimate  # noqa: E402
import free_mode  # noqa: E402
from test_compare_picked import FakeXano, inputs  # noqa: E402
from test_compare_memory import env, tap  # noqa: E402,F401  (env: the /rec/tool fixture)

VERDICT = re.compile(r"\b(cheap\w*|better|best|worse|worst|good|bad|deal|bargain|afford\w*|overpriced|expensive|save[sd]?|savings?|"
                     r"worth|win\w*|beat\w*|lowest price|great)\b", re.I)


class WiXano(FakeXano):
    """V1: peak Jun-Oct, lowest Jan-Feb, a lowest-Saturday rental of 6000 (4800 cheaper in total at 100 guests).
    V2: the PDF lists months but its lowest-Saturday price repeats the peak one; V3: a venue with no month data at all."""

    def __init__(self):
        super().__init__()
        self.inp["V3"] = inputs(rental=15000, pp_fb=180)
        self.cards["V3"] = {"vendor_id": "V3", "name": "Gamma", "state": "New York", "category": "Venue", "max_capacity_seated": 200}
        self.cards.pop("V3x", None)

    def cached_venue_details(self, vid, amounts):
        if vid == "V1":
            d = super().cached_venue_details(vid, amounts)
            d["spaces"][0]["Months__Highest_Pricing"] = "June through October"
            return d
        if vid == "V2":
            return {"spaces": [{"space": "Hall", "Months__Highest_Pricing": "May, June", "Months__Lowest_Pricing": "March",
                                "Venue_Fee_on_Lowest_Saturday": 20000, "Venue_Fee_on_a_Peak_Season_Saturday": 20000}]}
        return {"spaces": []}

    def cached_venue_pricing(self, token, vid, paid, user=None):
        if vid == "V3":
            return {"lines": [], "guest_minimum": None, "cost_inputs": self.inp["V3"] if paid else None}
        return super().cached_venue_pricing(token, vid, paid, user)


@pytest.fixture
def on(monkeypatch):
    monkeypatch.setattr(config, "COMPARE_WHATIF", True)


def bld(x=None, access=True, guests=100, ids=("V1", "V2"), **kw):
    x = x or WiXano()
    return compare.build(x, "t", {"id": 5, "Wedding_Date": kw.pop("wedding_date", None)}, list(ids), access=access, guests=guests, **kw)


def texts(o):
    """Every string a couple could read in a widget block."""
    if isinstance(o, str):
        return [o]
    if isinstance(o, dict):
        return [t for k, v in o.items() if k not in ("image", "vendor_id", "id", "kind", "key", "text") for t in texts(v)]
    if isinstance(o, list):
        return [t for v in o for t in texts(v)]
    return []


# ---------------------------------------------------------------- flag off = today

def test_off_widget_has_none_of_the_new_keys_and_ignores_when_and_prev(monkeypatch):
    monkeypatch.setattr(config, "COMPARE_WHATIF", False)
    base = bld()
    w = bld(when={"month": 1}, prev={"guests": 60})
    assert w == base
    assert not ({"when", "what_changed", "followups"} & set(w))
    assert not any({"dates", "scenario", "_probe", "_before"} & set(v) for v in w["venues"])


# ---------------------------------------------------------------- months a venue's price covers

def test_dates_say_which_months_each_price_covers(on):
    v1, v2 = bld()["venues"]
    assert v1["dates"]["peak_text"] == "Jun to Oct" and v1["dates"]["low_text"] == "Jan, Feb" and v1["dates"]["has_low"]
    # V2 lists a lowest month but its lowest-Saturday sheet repeats the peak price, so there is no lower price to show
    assert v2["dates"]["low_text"] == "Mar" and v2["dates"]["has_low"] is False and v2["off_peak"] is None


def test_unparseable_month_text_gives_no_months_not_a_guess():
    assert cw.month_set("Not listed") == set() and cw.month_set("may vary") == set() and cw.month_set("") == set()
    assert cw.month_set("November - March") == {11, 12, 1, 2, 3} and cw.month_set("May through Oct") == {5, 6, 7, 8, 9, 10}
    assert cw.month_set("Jan, Feb, Sept") == {1, 2, 9}
    assert cw.fmt_months({12, 1, 2}) == "Dec to Feb" and cw.fmt_months({1, 3}) == "Jan, Mar"


# ---------------------------------------------------------------- what changed

def test_guest_change_block_matches_the_card_formula_and_names_the_lines_that_moved(on):
    x = WiXano()
    w = bld(x, guests=60, prev={"guests": 100})
    wc = w["what_changed"]
    r1, r2 = wc["venues"]
    assert (r1["before"], r1["after"], r1["diff"]) == (36000, 26400, -9600)
    assert r1["after"] == estimate.compute(x.inp["V1"], 60)["total_before_tax_and_gratuity"]          # the card's own formula
    assert {m["key"] for m in r1["moved"]} == {"food", "service"}                                      # rental did not move
    assert next(m for m in r1["moved"] if m["key"] == "food") == {"key": "food", "label": "Food and drink", "before": 20000, "after": 12000}
    # V2 is priced at its 175-guest minimum at both counts: the block says so instead of showing a fake saving
    assert r2["diff"] == 0 and "minimum" in r2["note"] and r2["moved"] == []
    assert wc["what"] == "guests 100 to 60" and "$36,000 to $26,400" in wc["text"] and "$9,600 less" in wc["text"]


def test_month_change_uses_the_lowest_saturday_price_only_where_the_pdf_lists_that_month(on):
    x = WiXano()
    w = bld(x, ids=("V1", "V2", "V3"), when={"month": 1}, prev={"guests": 100})
    r1, r2, r3 = w["what_changed"]["venues"]
    assert (r1["before"], r1["after"], r1["diff"]) == (36000, 31200, -4800) and {m["key"] for m in r1["moved"]} == {"rental", "service"}
    v1 = w["venues"][0]
    assert v1["scenario"]["season"] == "low" and w["when"] == {"month": 1, "day": None, "label": "January"}
    # V2 lists January under neither price, V3 lists no months at all: the total does not move and the block says why
    assert r2["diff"] == 0 and "no price for January" in r2["note"]
    assert r3["diff"] == 0 and "no price for January" in r3["note"]
    assert w["venues"][1]["scenario"]["season"] is None and w["venues"][2]["scenario"]["season"] is None


def test_a_lowest_month_that_is_not_lower_never_shows_a_lower_total(on):
    r2 = bld(when={"month": 3}, prev={"guests": 100})["what_changed"]["venues"][1]      # V2: March is "lowest" but the price repeats
    assert r2["diff"] == 0 and "stays at the peak" in r2["note"]


def test_a_day_of_the_week_never_changes_a_total_and_the_block_says_no_friday_price(on):
    w = bld(ids=("V1", "V2"), when={"day": "Friday"}, prev={"guests": 100})
    for r, v in zip(w["what_changed"]["venues"], w["venues"]):
        assert r["diff"] == 0 and "no Friday price" in r["note"] and r["moved"] == []
        assert v["cost"]["total"] == r["after"] == r["before"]
    assert w["when"]["label"] == "Friday" and w["what_changed"]["what"] == "day Saturday to Friday"
    d = bld(when={"date": "2027-03-12"}, prev={"guests": 100})["when"]                     # a date reads as month + weekday
    assert d == {"month": 3, "day": "friday", "label": "March, Friday"}


def test_a_saturday_is_the_default_day_not_a_change(on):
    assert cw.parse_when({"day": "saturday"}) is None
    assert "what_changed" not in bld(when={"day": "saturday"}, prev={"guests": 100})


def test_no_change_no_block_and_a_bad_prev_is_ignored(on):
    assert "what_changed" not in bld(prev={"guests": 100})
    assert "what_changed" not in bld(prev={"guests": "banana"})
    assert "what_changed" not in bld(prev="x")
    assert "what_changed" not in bld()          # a plain compare carries no block


def test_back_to_the_start_inputs_reports_the_reverse_change(on):
    w = bld(guests=100, when=None, prev={"guests": 100, "when": {"month": 1}})
    r1 = w["what_changed"]["venues"][0]
    assert (r1["before"], r1["after"], r1["diff"]) == (31200, 36000, 4800) and "$4,800 more" in w["what_changed"]["text"]


def test_food_minimum_at_both_counts_is_named_as_the_reason_nothing_moved(on):
    """Real pair from the 12-10 live check: the Boathouse's $22,500 food minimum beats 60 and 100 guests alike."""
    x = WiXano()
    x.inp["V1"] = inputs(pp_fb=100, fb_min=22500)
    r1 = bld(x, guests=60, prev={"guests": 100})["what_changed"]["venues"][0]
    assert r1["diff"] == 0 and r1["note"] == "Its food and drink minimum applies at both counts, so the guest count does not move this total."
    assert "minimum" in compare.model_block(bld(x, guests=60, prev={"guests": 100}), full_ok=True)


# ---------------------------------------------------------------- follow-up prompts

def test_followups_only_offer_what_the_data_can_answer(on):
    w = bld()
    f = {c["id"]: c for c in w["followups"]}
    assert f["guests-80"]["args"] == {"guests": 80} and f["guests-60"]["args"] == {"guests": 60}
    assert f["month-1"]["args"] == {"when": {"month": 1}} and f["month-1"]["label"] == "What about a January Saturday?"
    assert not any("riday" in c["label"] or "unday" in c["label"] for c in w["followups"])     # no day-of-week data -> never offered
    assert all(c["kind"] in ("whatif", "ask") for c in w["followups"]) and len(w["followups"]) <= 4


def test_no_month_prompt_when_no_venue_has_a_lower_price(on):
    w = bld(ids=("V2", "V3"))
    assert not any(c["id"].startswith("month") for c in w["followups"])
    assert any(c["id"].startswith("guests") for c in w["followups"])


def test_no_guest_prompt_when_every_total_is_stuck_at_a_minimum(on):
    x = WiXano()
    x.inp["V1"] = inputs(pp_fb=200, guest_floor=100)
    x.inp["V2"] = inputs(rental=20000, pp_fb=None, estimates={"pp_fb": 150}, guest_floor=175)
    w = bld(x, guests=100, ids=("V1", "V2"))
    assert not any(c["id"].startswith("guests") for c in w["followups"])


def test_profile_wedding_month_prompt_only_when_a_venue_lists_that_month(on):
    w = bld(wedding_date="2027-02-13")                  # Feb: V1's lowest months
    assert "month-2" in {c["id"] for c in w["followups"]}
    w = bld(wedding_date="2027-04-10")                  # Apr: listed by neither venue
    assert "month-4" not in {c["id"] for c in w["followups"]}
    w = bld(wedding_date="2027-07-10")                  # Jul: V1 lists it as peak -> answerable (stays at peak)
    assert "month-7" in {c["id"] for c in w["followups"]}


def test_ask_prompt_needs_compare_memory_so_the_assistant_can_read_the_card(on, monkeypatch):
    monkeypatch.setattr(config, "COMPARE_MEMORY", False)
    assert not any(c["kind"] == "ask" for c in bld()["followups"])
    monkeypatch.setattr(config, "COMPARE_MEMORY", True)
    ask = [c for c in bld()["followups"] if c["kind"] == "ask"]
    assert len(ask) == 1 and ask[0]["text"].endswith("these totals?")


def test_already_asked_month_is_not_offered_again(on):
    w = bld(when={"month": 1}, prev={"guests": 100, "when": None})
    assert "month-1" not in {c["id"] for c in w["followups"]}


# ---------------------------------------------------------------- owner rules

def test_no_sentence_or_prompt_ranks_or_grades_a_price(on, monkeypatch):
    monkeypatch.setattr(config, "COMPARE_MEMORY", True)
    seen = []
    for kw in ({}, {"guests": 60, "prev": {"guests": 100}}, {"when": {"month": 1}, "prev": {"guests": 100}},
               {"when": {"day": "friday"}, "prev": {"guests": 100}}, {"when": {"month": 3}, "prev": {"guests": 100}},
               {"when": {"month": 4}, "prev": {"guests": 100}}):
        w = bld(ids=("V1", "V2", "V3"), wedding_date="2027-02-13", **kw)
        seen += texts({k: w.get(k) for k in ("what_changed", "followups", "when")}) + texts([v["dates"] for v in w["venues"]]) + \
            [v["scenario"].get("note") or "" for v in w["venues"]] + [(w.get("what_changed") or {}).get("text", "")] + w["differences"]
    assert seen and not [t for t in seen if VERDICT.search(t)], [t for t in seen if VERDICT.search(t)]


def test_the_verdict_check_can_fail():
    assert VERDICT.search("Gamma is the cheaper option") and VERDICT.search("Great deal") and VERDICT.search("You save $5,000")


def test_no_exact_prices_no_block_no_dates_no_prompts(on):
    w = bld(access=False, guests=60, when={"month": 1}, prev={"guests": 100})
    assert w["level"] == "words" and not ({"what_changed", "followups", "when"} & set(w))
    assert not any({"dates", "scenario", "off_peak", "cost"} & set(v) for v in w["venues"]) and "$" not in json.dumps(w)
    # a stored full widget locked for a lapsed member loses all of it too
    full = bld(guests=60, when={"month": 1}, prev={"guests": 100})
    locked = free_mode.widget(full)
    assert "$" not in json.dumps(locked) and not ({"what_changed", "followups", "when"} & set(locked))


def test_private_probe_keys_never_leave_the_server(on):
    blob = json.dumps(bld(guests=60, when={"month": 1}, prev={"guests": 100}))
    assert "_probe" not in blob and "_before" not in blob and "_after_cost" not in blob


def test_other_categories_are_untouched(on, monkeypatch):
    monkeypatch.setattr(config, "COMPARE_ANY_CATEGORY", True)
    x = WiXano()
    x.cards["P1"] = {"vendor_id": "P1", "name": "Snap", "category": "Photography", "state": "New York"}
    x.cards["P2"] = {"vendor_id": "P2", "name": "Click", "category": "Photography", "state": "New York"}
    w = bld(x, ids=("P1", "P2"), guests=0, when={"month": 1}, prev={"guests": 100})
    assert w and not ({"what_changed", "followups", "when"} & set(w))


# ---------------------------------------------------------------- what the Assistant reads back

def test_model_block_carries_the_scenario_figure_and_the_last_change(on):
    w = bld(when={"month": 1}, prev={"guests": 100})
    blk = compare.model_block(w, full_ok=True)
    alpha = [l for l in blk.splitlines() if l.startswith("- Alpha")][0]
    assert "total $31,200 before tax" in alpha and "total $36,000" not in alpha
    assert "lowest Saturday rate for January" in blk and "Last change the couple made on the card" in blk and "$4,800 less" in blk
    assert "no price for January" in blk                   # V2's note is read back too, so the Assistant cannot invent a figure
    # exact figures never reach a couple without them
    assert "$" not in compare.model_block(w, full_ok=False)


def test_model_block_is_unchanged_with_the_flag_off(monkeypatch):
    monkeypatch.setattr(config, "COMPARE_WHATIF", False)
    w = bld()
    blk = compare.model_block(w, full_ok=True)
    assert "Last change" not in blk and "Saturday rate for" not in blk


# ---------------------------------------------------------------- the endpoint

def test_endpoint_passes_when_and_prev_and_returns_the_block(env, on):
    from fastapi.testclient import TestClient
    import app
    r = TestClient(app.app).post("/rec/tool", json={"tool": "compare_picked", "chat_id": 0, "args": {
        "vendor_ids": ["V1", "V2"], "guests": 60, "when": {"month": "January"}, "prev": {"guests": 100}}})
    assert r.status_code == 200, r.text
    w = r.json()["widgets"][0]
    assert w["what_changed"]["what"] == "guests 100 to 60, month from the peak Saturday price to January" and w["when"]["month"] == 1
    assert w["venues"][0]["scenario"]["season"] == "low"


def test_endpoint_flag_off_ignores_the_new_args(env, monkeypatch):
    from fastapi.testclient import TestClient
    import app
    monkeypatch.setattr(config, "COMPARE_WHATIF", False)
    r = TestClient(app.app).post("/rec/tool", json={"tool": "compare_picked", "chat_id": 0, "args": {
        "vendor_ids": ["V1", "V2"], "guests": 60, "when": {"month": 1}, "prev": {"guests": 100}}})
    w = r.json()["widgets"][0]
    assert not ({"what_changed", "followups", "when"} & set(w))
