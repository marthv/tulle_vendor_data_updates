"""REC_BUDGET_SHARE (2026-12-17): a stated TOTAL wedding budget is not the venue budget. Pure helpers, no network.

Source: Des' review of the Tulle Assistant (artifact b6c3584b, 2026-12-16): "if someone tells you their budget is $50,000
all in, $50,000 is not their budget for food, beverage and venue. That's their entire wedding budget." Owner approved
(2026-12-17): about 50% goes to venue + food and drink + rentals as a STARTING POINT the couple can change. It is Des'
judgment, never a measured average - nothing here may call it one.

What the couple's number means is read from their own words (scope):
  total       "$50k all in", "our wedding budget is $50,000", "whole wedding"    -> venue+food+rentals = 50% of it
  venue_food  "$25k for venue and food", "venue + catering"                       -> used as it is, nothing halved
  venue_only  "venue fee under $10k", "rental under 8k"                           -> used as it is (the venue-fee cap)
  ambiguous   an amount with a guest count and no word saying which ("under $40,000 for 120 guests") -> ask, never guess
Search order once the share is known: location, capacity, then price against that share.
Never says a budget is impossible or too low: it says what the budget can get, and which of guest count, day and month,
location or venue type would open more.
"""
import re

SHARE = 0.50
# The four levers Des names (overall + pair-N01/N04/N07/N09). Order = what she lists first.
LEVERS = ("guest count", "day of the week and month", "location", "venue type")

_SPLIT_ANSWER = {
    "total": re.compile(r"\b(?:whole|entire|total|all[- ]in|overall|everything)\b", re.I),
    "venue_food": re.compile(r"\bvenue\b.{0,30}\b(?:food|f\s?&\s?b|catering|and drink|beverage)\b|"
                             r"\b(?:food|catering|f\s?&\s?b)\b.{0,30}\bvenue\b", re.I),
    "venue_only": re.compile(r"\b(?:venue|rental|site|space)\s+(?:fee|fees|cost|rental)\b|\b(?:just|only)\b.{0,15}\bvenue\b|"
                             r"\brental\b", re.I),
}
_NO_AMOUNT_REPLY = re.compile(r"^\W*(?:it'?s |its |that'?s |thats |this is |i meant |we meant |that is )?(?:the |our |my )?"
                              r"(?:whole|entire|total|all[- ]in|just the venue|only the venue|venue (?:and|\+|&) (?:food|catering)|"
                              r"venue fee|the venue fee|everything)\b", re.I)


def ceiling(total, share=SHARE):
    """Venue + food and drink + rentals ceiling for a stated TOTAL, rounded to $100."""
    try:
        t = float(total)
    except (TypeError, ValueError):
        return 0
    return int(round(t * share / 100.0)) * 100 if t > 0 else 0


def _money(n):
    return "$" + format(int(round(n)), ",")


def split_line(total, share=SHARE):
    """The ONE short line that says the split. Hedged as a starting point, never as an average."""
    c = ceiling(total, share)
    if not c:
        return ""
    return ("Your %s is the whole wedding, so I'm searching venue, food and drink and rentals at about half of it, %s "
            "- a starting point you can change." % (_money(total), _money(c)))


def venue_food_line(amount):
    return "I'm searching for venue plus food and drink within your %s." % _money(amount)


def ask_line(amount):
    """The one question to ask when it is unclear what the amount covers."""
    return ("Is %s your whole wedding budget, just the venue fee, or venue plus food and drink?" % _money(amount))


def reply_scope(text):
    """The scope a bare answer to ask_line() names ("the whole wedding", "just the venue fee", "venue and food"), else ''.
    Only for a short reply with no dollar figure of its own."""
    t = " ".join(str(text or "").split())
    if not t or len(t) > 80 or "$" in t or not _NO_AMOUNT_REPLY.search(t):
        return ""
    for kind in ("venue_food", "venue_only", "total"):     # the narrower readings first: "venue and food" also says nothing of "whole"
        if _SPLIT_ANSWER[kind].search(t):
            return kind
    return ""


def levers_note(shown=0, over=0):
    """What to say when the share leaves few or no venues: what it CAN get, then what would open more. Never 'impossible'."""
    if shown is None:
        got = "what it can get, with real examples"
    else:
        got = ("%d venue%s fit" % (shown, "" if shown == 1 else "s")) if shown else "no venue fits yet"
    return ("Say what this budget CAN get (%s). Then name what would open more, from: %s - e.g. a lower guest count, a Friday, "
            "Sunday or off-peak month, a nearby area, or a restaurant, raw space or all-inclusive venue. Never say the budget is "
            "impossible, too low or unrealistic." % (got, ", ".join(LEVERS)))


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


# ---- semi-inclusive / all-inclusive / raw space are KINDS of venue (Venue_Offering), never venue names -------------
_OFFERINGS = (
    ("Semi-Inclusive", re.compile(r"\bsemi[\s-]*(?:all[\s-]*)?inclusive\b", re.I)),
    ("All-Inclusive", re.compile(r"\b(?:all|fully)[\s-]*inclusive\b|\bfull[\s-]+service venues?\b", re.I)),
    ("Raw Space", re.compile(r"\braw[\s-]+spaces?\b|\bblank[\s-]+canvas\b|\bempty[\s-]+spaces?\b", re.I)),
)
# "bring our own caterer" is a Semi-Inclusive or Raw Space venue (agent.py search_venues doc: never Raw Space alone).
_BYO = re.compile(r"\b(?:bring|bringing)\s+(?:your|our|my|their)\s+own\s+(?:caterer|catering|food)\b|\bbyo\b|"
                  r"\boutside\s+cater\w*\b|\bdrop[\s-]*off\s+cater\w*\b", re.I)
_FILLER = set(("let lets let's us ones a an the in at on near around for of to from with and or but me my our us we i im i'm show find get see "
               "any some only just really want wants need needs looking look searching search hoping like love prefer "
               "something anything venue venues place places space spaces option options type types kind kinds style "
               "styles that are is it its it's these those be being than more less other another please can could would "
               "do you have has there what which wedding weddings reception receptions guests guest people ppl pricing "
               "price prices cost costs cheaper cheap budget fits fit within under over about around nyc la sf dc atl "
               "city town state area areas one ones also too very quite pretty").split())


def offering_models(text):
    """The Venue_Offering values a message names ("semi-inclusive", "all inclusive", "raw space", "bring our own caterer")
    as the filter list search_venues' pricing_models takes, in the order they appear. [] when it names none."""
    t = str(text or "")
    out = []
    for value, rx in _OFFERINGS:
        if rx.search(t) and value not in out:
            out.append(value)
    if _BYO.search(t):
        for v in ("Raw Space", "Semi-Inclusive"):
            if v not in out:
                out.append(v)
    return out


def _strip_offerings(text):
    t = str(text or "")
    for _, rx in _OFFERINGS:
        t = rx.sub(" ", t)
    return _BYO.sub(" ", t)


def is_offering_only(text, known_places=()):
    """True when the text is a kind of venue, not a venue's name: it names an offering and every other word is filler or a
    place ('semi-inclusive', 'Semi inclusive venues in New York City', 'only all-inclusive'). A text that also holds a word
    that could be a venue name ('is Oheka all inclusive?') is NOT offering-only: that is a lookup of Oheka."""
    if not offering_models(text):
        return False
    rest = re.sub(r"[^a-z0-9' ]+", " ", _strip_offerings(text).lower())
    places = set(w for p in known_places for w in re.sub(r"[^a-z0-9 ]+", " ", str(p).lower()).split())
    words = [w for w in rest.split() if w and not w.isdigit()]
    return all(w in _FILLER or w in places for w in words)
