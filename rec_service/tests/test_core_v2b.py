import pytest
import core_v2b as b

E = {"space": "Boathouse", "guests": 70, "total_before_tax_and_gratuity": 35280,
     "lines": [{"item": "Food and drink", "per_guest": 185, "minimum": 22500, "minimum_applies": True}],
     "estimated_lines": ["Ceremony on site"]}


def ids(x):
    return [s["id"] for s in x]


def test_cost_steps_order_and_content():
    s = b.cost_steps(E, season={"months": "November - March", "delta": 1680})
    assert ids(s) == ["season", "threshold", "ask_venue"]
    assert "1,680" in s[0]["hint"] and "122" in s[1]["chip"]          # 22500/185 -> 122 guests


def test_threshold_only_when_guests_below_it():
    e = dict(E, guests=150)
    assert "threshold" not in ids(b.cost_steps(e))


def test_season_not_offered_when_already_asked_or_no_saving():
    assert "season" not in ids(b.cost_steps(E, off_peak_asked=True, season={"months": "x", "delta": 100}))
    assert "season" not in ids(b.cost_steps(E, season={"months": "x", "delta": 0}))


def test_step_not_repeated_when_chip_was_offered():
    hist = [{"role": "assistant", "chips": ["Show the lowest-season total"]}]
    assert "season" not in ids(b.cost_steps(E, hist, season={"months": "x", "delta": 100}))


def test_no_lines_no_steps():
    assert b.cost_steps({"lines": []}) == [] and b.cost_steps(None) == []


def test_phrase_match_removers_are_deleted():
    # round 3: hedge_absence (rewrote a sentence), drop_day_prices (deleted any sentence with a weekday and a dollar sign) and drop_seen_filler (deleted
    # answer sentences containing "you've already seen") were phrase-match post-processors that damaged good replies; they no longer exist.
    for name in ("hedge_absence", "drop_day_prices", "drop_seen_filler"):
        assert not hasattr(b, name), name


def test_format_requests_are_not_venue_names():
    assert b.format_request("Plain sentences please, no table")
    assert not b.format_request("Brooklyn Botanic Garden")


def test_phone_format_turns_a_table_into_lines():
    t = "Here you go.\n| Guests | Total |\n|---|---|\n| 100 | $50,109 |\n| 60 | $50,109 |\nThe minimum applies."
    out = b.phone_format(t)
    assert "|" not in out and "- 100: $50,109" in out and "The minimum applies." in out


def test_phone_format_leaves_plain_text():
    assert b.phone_format("One sentence. Another $1,000 sentence.") == "One sentence. Another $1,000 sentence."


def test_contract_leads_with_the_answer_on_a_phone():
    import core_v2
    assert "LEAD WITH THE ANSWER" in core_v2.CONTRACT and "no markdown table" in core_v2.CONTRACT
