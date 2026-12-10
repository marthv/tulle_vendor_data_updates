"""Compare what-if shows a comparison only where Tulle's data supports it (owner 2026-12-10, from the live Beekman vs Hotel 1857
screenshot: March -> July showed two "No change" rows and two fallback paragraphs).

Rules under test: a control is offered only if it can change at least one total from the state the card is in; no "What changed"
table when nothing changed; no sentence about a venue that did not change; prompts obey the same eligibility. The eligibility is
computed on the server (`controls`) and is the only thing the component may draw from."""
import pathlib
import random
import sys

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent))
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))

import pytest  # noqa: E402

import compare  # noqa: E402
import compare_whatif as cw  # noqa: E402
import config  # noqa: E402
from test_compare_picked import FakeXano, inputs  # noqa: E402

MONTHS = cw.MONTHS


class CfgXano(FakeXano):
    """cfg[vid] = {low: [months] | None, peak: [months], low_rental, matched: bool, floor, fb_min}. Peak total at 100 guests = 36000 (rental 10000,
    200 a head, 20% service); with a lowest-Saturday rental of 6000 it is 31200."""

    def __init__(self, cfg):
        super().__init__()
        self.cfg = cfg
        for vid, c in cfg.items():
            self.inp[vid] = inputs(rental=10000, pp_fb=200, guest_floor=c.get("floor", 0), fb_min=c.get("fb_min"))
            self.cards[vid] = {"vendor_id": vid, "name": "Venue " + vid, "state": "New York", "category": "Venue", "max_capacity_seated": 200}

    def cached_venue_pricing(self, token, vid, paid, user=None):
        return {"lines": [], "guest_minimum": None, "cost_inputs": self.inp[vid] if paid else None}

    def cached_venue_details(self, vid, amounts):
        c = self.cfg[vid]
        names = ["Hall"] if c.get("matched", True) else ["King Ballroom", "Garden"]
        txt = lambda ms: ", ".join(MONTHS[m - 1] for m in ms)
        sp = {"space": names[0], "Months__Highest_Pricing": txt(c.get("peak", [])) or "Not listed",
              "Venue_Fee_on_a_Peak_Season_Saturday": 10000}
        if c.get("low"):
            sp.update(Months__Lowest_Pricing=txt(c["low"]), Venue_Fee_on_Lowest_Saturday=c.get("low_rental", 6000))
        return {"spaces": [sp] + ([{"space": names[1], "Venue_Fee_on_a_Peak_Season_Saturday": 9000}] if len(names) > 1 else [])}


@pytest.fixture(autouse=True)
def on(monkeypatch):
    monkeypatch.setattr(config, "COMPARE_WHATIF", True)
    monkeypatch.setattr(config, "COMPARE_MEMORY", True)


def bld(cfg, guests=100, **kw):
    return compare.build(CfgXano(cfg), "t", {"id": 5, "Wedding_Date": kw.pop("wedding_date", None)}, list(cfg), access=True, guests=guests, **kw)


FLAT = {"peak": list(range(1, 13))}                                   # Hotel 1857: one price all year
LOWJF = {"peak": [6, 7, 8, 9, 10], "low": [1, 2]}                     # lowest Saturday Jan, Feb
LOWFM = {"peak": [6, 7, 8, 9, 10], "low": [2, 3]}
UNMATCHED = {"peak": [6, 7], "low": [1, 2], "matched": False}         # Beekman: its room is not among the rows we hold


def changed_rows(w):
    return [r for r in (w.get("what_changed") or {}).get("venues", []) if r["diff"]]


# ---------------------------------------------------------------- the four cases

def test_beekman_vs_hotel_1857_march_to_july_shows_no_controls_and_no_what_changed_card():
    cfg = {"V1": UNMATCHED, "V2": FLAT}
    w = bld(cfg, when={"month": 7}, prev={"guests": 100, "when": {"month": 3}})
    assert "what_changed" not in w and "no_change" not in w
    assert w["controls"] == {"season": False, "picker": False, "months": [], "reset": False, "months_list": True}
    assert not any(c["kind"] == "whatif" and "when" in c["args"] for c in w["followups"])
    blob = repr(w)
    assert "No change" not in blob and "Both months use the same price" not in blob


def test_neither_venue_varies_by_month_gives_no_what_if_controls_at_all():
    for cfg in ({"V1": FLAT, "V2": FLAT}, {"V1": {"peak": []}, "V2": {"peak": []}}):
        w = bld(cfg)
        assert w["controls"]["season"] is False and w["controls"]["picker"] is False and w["controls"]["months"] == []
        assert w["controls"]["months_list"] is (cfg["V1"] is FLAT)
        assert not [c for c in w["followups"] if "when" in (c.get("args") or {})]


def test_only_one_venue_varies_offers_just_the_months_that_change_its_total_and_lists_the_unchanged_one_without_a_row_paragraph():
    cfg = {"V1": LOWJF, "V2": FLAT}
    w = bld(cfg)
    assert w["controls"]["season"] is True and w["controls"]["picker"] is True and w["controls"]["months"] == [1, 2]
    w = bld(cfg, when={"month": 1}, prev={"guests": 100})
    rows = {r["vendor_id"]: r for r in w["what_changed"]["venues"]}
    assert rows["V1"]["diff"] == -4800 and rows["V2"]["diff"] == 0
    assert changed_rows(w) == [rows["V1"]]
    assert w["controls"]["months"] == [1, 6, 7, 8, 9, 10] and w["controls"]["reset"] is True   # from January: the months it lists as peak, and "Peak Saturday"


def test_both_vary_offers_the_union_of_their_months():
    w = bld({"V1": LOWJF, "V2": LOWFM})
    assert w["controls"]["months"] == [1, 2, 3] and w["controls"]["season"] is True
    w = bld({"V1": LOWJF, "V2": LOWFM}, when={"month": 2}, prev={"guests": 100})
    assert w["controls"]["months"] == [2, 6, 7, 8, 9, 10] and w["controls"]["reset"] is True   # 1 and 3 are listed lowest for only one venue and the other is already lowest: no change is data-backed
    w = bld({"V1": LOWJF, "V2": LOWJF}, when={"month": 1}, prev={"guests": 100})
    assert 2 not in w["controls"]["months"] and 1 in w["controls"]["months"]            # Feb would not change either total from January


def test_guest_change_with_both_at_their_minimum_draws_no_table_and_says_why_in_one_line():
    cfg = {"V1": {"peak": [], "floor": 175}, "V2": {"peak": [], "fb_min": 40000}}
    w = bld(cfg, guests=60, prev={"guests": 100})
    assert "what_changed" not in w
    assert w["no_change"] == "Neither total changes with the guest count: each venue is priced at its minimum."
    assert not [c for c in w["followups"] if c["id"].startswith("guests")]


def test_a_guest_change_that_moves_only_one_venue_keeps_the_table_and_marks_the_other_as_unchanged():
    w = bld({"V1": {"peak": []}, "V2": {"peak": [], "floor": 175}}, guests=60, prev={"guests": 100})
    assert [r["vendor_id"] for r in changed_rows(w)] == ["V1"] and "no_change" not in w


# ---------------------------------------------------------------- controls are server truth; prompts obey them

def test_a_month_prompt_is_never_offered_when_the_month_would_change_nothing():
    w = bld({"V1": LOWJF, "V2": FLAT}, wedding_date="2027-07-10")          # July: both stay at their peak price
    assert not [c for c in w["followups"] if c["id"] == "month-7"]
    w = bld({"V1": LOWJF, "V2": FLAT}, wedding_date="2027-02-10")
    assert "month-2" in {c["id"] for c in w["followups"]}


def test_flag_off_has_no_controls_key(monkeypatch):
    monkeypatch.setattr(config, "COMPARE_WHATIF", False)
    w = bld({"V1": LOWJF, "V2": FLAT})
    assert "controls" not in w and "followups" not in w


def test_free_level_gets_no_controls():
    x = CfgXano({"V1": LOWJF, "V2": FLAT})
    x.entitled = False
    w = compare.build(x, "t", {"id": 5}, ["V1", "V2"], access=True, guests=100)
    assert "controls" not in w


# ---------------------------------------------------------------- sweep: 60+ seeded pairs

def _cfg(rnd, vid):
    c = {"peak": sorted(rnd.sample(range(1, 13), rnd.randint(0, 8))), "matched": rnd.random() < 0.75}
    if rnd.random() < 0.6:
        c["low"] = sorted(rnd.sample(range(1, 13), rnd.randint(1, 5)))
        c["low_rental"] = rnd.choice([6000, 8000, 10000])          # 10000 = repeats the peak price: not a cheaper date
    if rnd.random() < 0.15:
        c["floor"] = rnd.choice([120, 175])
    return c


def _pairs(n=72, seed=20261210):
    rnd = random.Random(seed)
    return [{"V1": _cfg(rnd, "V1"), "V2": _cfg(rnd, "V2")} for _ in range(n)]


def test_sweep_no_reachable_control_state_gives_a_table_with_no_changed_row_and_every_offered_month_changes_a_total():
    kinds = {"none": 0, "month": 0, "lowest": 0, "both": 0}
    for cfg in _pairs():
        base = bld(cfg)
        ctl = base["controls"]
        kinds["both" if ctl["picker"] and ctl["season"] else "month" if ctl["picker"] else "lowest" if ctl["season"] else "none"] += 1
        states = [None] + list(ctl["months"])
        for cur in states:                                  # every state a couple can reach from the plain card
            w0 = bld(cfg, when={"month": cur}, prev={"guests": 100}) if cur else base
            c0 = w0["controls"]
            for m in [x for x in c0["months"] if x != cur]:
                w = bld(cfg, when={"month": m}, prev={"guests": 100, "when": {"month": cur} if cur else None})
                assert changed_rows(w), (cfg, cur, m)       # an offered month changes at least one total
                assert all(r["diff"] or not r["moved"] for r in w["what_changed"]["venues"])
            if c0["reset"]:
                w = bld(cfg, when=None, prev={"guests": 100, "when": {"month": cur}})
                assert changed_rows(w), (cfg, cur, "reset")
            for m in range(1, 13):                          # from the plain card, a month that is not offered changes nothing
                if cur is None and m not in c0["months"]:
                    w = bld(cfg, when={"month": m}, prev={"guests": 100})
                    assert not changed_rows(w), (cfg, cur, m)
            for c in w0["followups"]:                       # every prompt the card offers moves a total
                if c["kind"] == "whatif":
                    a = c["args"]
                    w = bld(cfg, guests=a.get("guests", 100), when=a.get("when") or ({"month": cur} if cur else None),
                            prev={"guests": 100, "when": {"month": cur} if cur else None})
                    assert changed_rows(w) or any((r.get("low") or {}).get("diff") for r in (w.get("what_changed") or {}).get("venues", [])), (cfg, cur, c)
    assert sum(kinds.values()) == 72 and kinds["none"] > 0 and kinds["month"] + kinds["both"] > 0
