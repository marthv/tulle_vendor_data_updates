"""REC_BUDGET_SHARE: a stated TOTAL wedding budget is not the venue budget. Pure helpers, no network, no text guessing.

The model reads what the couple MEANS and passes it to search_venues as two inputs (budget_amount, budget_covers); this
module only does the arithmetic and words the result. Nothing here reads a couple's message.

  whole_wedding     the amount is everything -> venue + food and drink + rentals get about half of it (a starting point
                    the couple can change; a rule of thumb, not a measured figure)
  venue_food_drink  the amount is venue plus food and drink -> used as stated
  venue_fee_only    the amount is the venue fee -> becomes the venue-fee limit
  unclear           no limit is applied; the answer is one question

Search order once the figure is known: location, capacity, then price against it. Never says a budget is impossible or
too low: it says what the budget can get, and which of guest count, day and month, location or venue type would open more.
"""
import re

SHARE = 0.50
KINDS = ("whole_wedding", "venue_fee_only", "venue_food_drink", "unclear")
LEVERS = ("guest count", "day of the week and month", "location", "venue type")
MIN_AMOUNT, MAX_AMOUNT = 500, 5000000        # an amount outside this is a typo or a guest count, not a budget


def ceiling(total, share=SHARE):
    """Venue + food and drink + rentals ceiling for a whole-wedding total, rounded to $100."""
    try:
        t = float(total)
    except (TypeError, ValueError):
        return 0
    return int(round(t * share / 100.0)) * 100 if t > 0 else 0


def _money(n):
    return "$" + format(int(round(n)), ",")


def split_line(total, share=SHARE):
    """The ONE short line that says the split: a starting point, not a measured figure."""
    c = ceiling(total, share)
    if not c:
        return ""
    return ("Your %s is the whole wedding, so I'm searching venue, food and drink and rentals at about half of it, %s "
            "- a starting point you can change." % (_money(total), _money(c)))


def venue_food_line(amount):
    return "I'm searching for venue plus food and drink within your %s." % _money(amount)


def ask_line(amount):
    """The one question to ask when it is unclear what the amount covers."""
    return "Is %s your whole wedding budget, just the venue fee, or venue plus food and drink?" % _money(amount)


def levers_note(shown=0, over=0):
    """What to say when the figure leaves few or no venues: what it CAN get, then what would open more."""
    if shown is None:
        got = "what it can get, with real examples"
    else:
        got = ("%d venue%s fit" % (shown, "" if shown == 1 else "s")) if shown else "no venue fits yet"
    return ("Say what this budget CAN get (%s). Then name what would open more, from: %s - e.g. a lower guest count, a Friday, "
            "Sunday or off-peak month, a nearby area, or a restaurant, raw space or all-inclusive venue. Never say the budget is "
            "impossible, too low or unrealistic." % (got, ", ".join(LEVERS)))


def _amount(v):
    try:
        n = int(float(v))
    except (TypeError, ValueError):
        return 0
    return n if MIN_AMOUNT <= n <= MAX_AMOUNT else 0


def _kind(v):
    k = re.sub(r"[\s\-]+", "_", str(v or "").strip().lower())
    return k if k in KINDS else ""


def resolve(budget_amount, budget_covers, carried_amount=0, carried_kind=""):
    """What search_venues does with the model's two budget inputs.
    Returns {amount, kind, cap, venue_fee_limit, carried, line, ask} - cap is the venue + food + rentals limit (0 = none),
    venue_fee_limit the venue-fee limit (0 = none). A new amount (the latest statement) wins over the carried one; no amount
    uses the carried pair; an amount with no valid kind is "unclear" (no limit, one question)."""
    amount, kind, carried = _amount(budget_amount), _kind(budget_covers), False
    if not amount:
        amount, kind, carried = _amount(carried_amount), _kind(carried_kind), True
        if kind in ("", "unclear"):     # a carried amount with no clear meaning is not carried: never guess it
            amount = 0
    out = {"amount": amount, "kind": "", "cap": 0, "venue_fee_limit": 0, "carried": carried and bool(amount),
           "line": "", "ask": ""}
    if not amount:
        return out
    if kind == "whole_wedding":
        out.update(kind=kind, cap=ceiling(amount), line=split_line(amount))
    elif kind == "venue_food_drink":
        out.update(kind=kind, cap=amount, line=venue_food_line(amount))
    elif kind == "venue_fee_only":
        out.update(kind=kind, venue_fee_limit=amount, line="Using your %s as the venue-fee limit." % _money(amount))
    else:
        out.update(kind="unclear", ask=ask_line(amount))
    return out


MINIMUM_RULE = ("FOOD AND DRINK MINIMUM: the venue charges whichever is HIGHER of (price per person x guests) and its food and "
                "drink minimum - never both added together. The totals you are given already do this. When the minimum is what "
                "decides, say so in ONE line (\"$X per person x N guests is $Y, below the venue's $Z minimum, so $Z is what you'd "
                "pay\"). Never add the minimum on top of the per-person cost.")


def minimum_note(pp, guests, minimum):
    """One line when the minimum is what decides (minimum above price per person x guests), else ''."""
    try:
        pp, guests, minimum = float(pp or 0), int(guests or 0), float(minimum or 0)
    except (TypeError, ValueError):
        return ""
    if not (minimum and guests) or not pp:
        return ""
    base = pp * guests
    if minimum <= base:
        return ""
    return ("%s per person x %d guests is %s, below the venue's %s food and drink minimum, so %s is what you'd pay - "
            "the minimum is not added on top." % (_money(pp), guests, _money(base), _money(minimum), _money(minimum)))


# ---- a name or keyword that is NOTHING BUT a venue type is a filter, not a venue name ---------------------------------
# The model passes pricing_models itself; this narrow guard only catches a keyword / lookup name that is just the type
# ("semi-inclusive", "raw space in Brooklyn"). Any other word in it, and it is looked up as a name as before.
_TYPES = (
    ("Semi-Inclusive", re.compile(r"\bsemi[\s-]*(?:all[\s-]*)?inclusive\b", re.I)),
    ("All-Inclusive", re.compile(r"\b(?:all|fully)[\s-]*inclusive\b", re.I)),
    ("Raw Space", re.compile(r"\braw[\s-]+spaces?\b", re.I)),
)
_JOINERS = {"a", "an", "the", "in", "near", "at", "around", "for", "venue", "venues"}


def type_models(text):
    """The Venue_Offering value(s) a text names, as search_venues' pricing_models list. [] when it names none."""
    return [value for value, rx in _TYPES if rx.search(str(text or ""))]


def is_venue_type_only(text, places=()):
    """True when the text is just a venue type, optionally with joiners ('venues', 'in') and a place: 'semi-inclusive',
    'Semi inclusive venues in New York City'. False when any other word is present: 'Oheka all inclusive' is a name."""
    t = str(text or "")
    if not type_models(t):
        return False
    for _, rx in _TYPES:
        t = rx.sub(" ", t)
    pl = set(w for p in places for w in re.sub(r"[^a-z0-9 ]+", " ", str(p).lower()).split())
    words = [w for w in re.sub(r"[^a-z0-9' ]+", " ", t.lower()).split() if not w.isdigit()]
    return all(w in _JOINERS or w in pl for w in words)
