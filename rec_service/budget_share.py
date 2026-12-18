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
LEVERS = ("fewer guests", "a different day or month", "a nearby area", "a different venue type")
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
    """What to say when the figure leaves few or no venues: what it CAN get, then what would open more. Never 'impossible',
    never 'raise the budget'. With nothing within the figure ONE explicit sentence naming the lever is required."""
    if shown is None:
        got = "what it can get, with real examples"
    else:
        got = ("%d venue%s fit" % (shown, "" if shown == 1 else "s")) if shown else "no venue fits yet"
    base = ("Say what this budget CAN get (%s). Never say the budget is impossible, too low or unrealistic, and never suggest "
            "raising it. " % got)
    if shown == 0:
        return (base + "Nothing fits within it, so your reply MUST include one explicit sentence that names which of %s would "
                "open more venues - e.g. \"A lower guest count or a Friday or off-peak month would open more\" - chosen from what "
                "fits this couple, not a list of everything." % ", ".join(LEVERS))
    return base + "Then name what would open more, from: %s." % ", ".join(LEVERS)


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
                "decides, the venue's figures carry food_minimum_note (also food_minimum_decides): say that line ONCE for that venue, in "
                "those words (the code adds it for you if you leave it out). Never add the minimum on top of the per-person cost.")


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
_JOINERS = {"in", "near", "around", "at", "of", "by", "within"}      # a place only counts after one of these
_PLACE_TAIL = {"city", "county", "area", "region", "state", "town"}
# Filler a person types around a venue type. Anything else is a name word and the text is looked up as a name.
_FILLER = set(("a an the some any please pls plz thanks thank you looking look for show me find options option places place "
               "spots spot venue venues ones one kind kinds type types style styles only just i'm im i we we're i'd we'd want "
               "wants need needs like would love prefer interested check see list give us my can could with that are is be "
               "to and or").split())


def type_models(text):
    """The Venue_Offering value(s) a text names, as search_venues' pricing_models list. [] when it names none."""
    return [value for value, rx in _TYPES if rx.search(str(text or ""))]


def is_venue_type_only(text, places=()):
    """True when the text is just a venue type with filler around it ("semi inclusive please", "looking for semi-inclusive",
    "show me raw space options near me") and optionally a place AFTER a joiner ("in New York City"). False when any other word
    is present: "Oheka all inclusive" is a name. Two name-shaped cases are resolved as names: a text that opens with a
    capitalised "The" before the type ("The Raw Space Brooklyn" - a venue-style title), and a place with no joiner before it
    ("Raw Space Brooklyn" - a name with its town on the end, not "raw space in Brooklyn")."""
    t = str(text or "").strip()
    if not type_models(t):
        return False
    if re.match(r"The\s", t) and any(m.group(0)[:1].isupper() for _, rx in _TYPES for m in [rx.search(t)] if m):
        return False
    pl = set(w for p in places for w in re.sub(r"[^a-z0-9 ]+", " ", str(p).lower()).split())
    for _, rx in _TYPES:
        t = rx.sub(" T ", t)
    words = [w for w in re.sub(r"[^A-Za-z0-9' ]+", " ", t).split() if not w.isdigit()]
    in_place = False
    for w in words:
        lw = w.lower()
        if w == "T":
            in_place = False
        elif lw in _JOINERS:
            in_place = True
        elif lw in _FILLER:
            pass
        elif lw in pl or (in_place and lw in _PLACE_TAIL):
            if not in_place:
                return False          # a place with no joiner before it: a name with its town on the end
        else:
            return False
    return True


# ---- price framing and unsupported quality claims -------------------------------------------------------------------
_FRAMING = re.compile(
    r"\b(?:best|great|good|excellent|incredible)\s+(?:value|deal|bargain|price)\b|\bbargain\b|\ba steal\b|\bvalue for money\b|"
    r"\bmost\s+(?:elegant|beautiful|romantic|stunning|luxurious|charming|gorgeous|impressive|prestigious)\b|"
    r"\b(?:nicest|prettiest|finest|classiest)\b|\bbest (?:venue|choice|option|pick)\b", re.I)


def drop_framing(text):
    """(text, dropped_sentences): sentences that frame a price as a good or bad deal ("best value", "best deal") or make a
    quality claim the data does not hold ("most elegant"). A reply that would be left empty is returned untouched."""
    t = str(text or "")
    kept, dropped = [], []
    for par in t.split("\n"):
        parts = re.split(r"(?<=[.!?])\s+(?=[A-Z$\"(0-9])", par) if par.strip() else [par]
        for sent in parts:
            (dropped if _FRAMING.search(sent) else kept).append(sent)
    out = "\n".join(kept) if "\n" in t else " ".join(kept)
    return (out, dropped) if out.strip() else (t, [])
