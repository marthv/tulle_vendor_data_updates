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
    return ("Food and drink comes to the venue's %s minimum here, because %s x %d guests is %s; the minimum replaces that, "
            "it is not added." % (_money(minimum), _money(pp), guests, _money(base)))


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
    """True when the text is a venue type with filler around it ("semi inclusive please", "show me raw space options near me")
    and optionally a KNOWN place: after a joiner ("in New York City") or straight after the type ("semi-inclusive new york",
    "raw space bushwick", "Raw Space Brooklyn"). False - so it is looked up as a name - when any other word is present
    ("Oheka all inclusive", "Raw Space Studios"), when it opens with "The" and a place follows the type with no joiner ("The Raw Space
    Brooklyn": a venue-style title; "The semi-inclusive ones please" is still a type request), or when a place comes BEFORE the type with no joiner ("Hudson Raw Space")."""
    t = str(text or "").strip()
    if not type_models(t):
        return False
    lead_the = bool(re.match(r"the\s", t, re.I))
    if re.match(r"The\s", t) and any(m and m.group(0)[:1].isupper() for m in (rx.search(t) for _, rx in _TYPES)):
        return False                  # "The Raw Space": a capitalised title, a name
    pl = set(w for p in places for w in re.sub(r"[^a-z0-9 ]+", " ", str(p).lower()).split())
    for _, rx in _TYPES:
        t = rx.sub(" T ", t)
    words = [w for w in re.sub(r"[^A-Za-z0-9' ]+", " ", t).split() if not w.isdigit()]
    in_place, seen_type = False, False
    for w in words:
        lw = w.lower()
        if w == "T":
            in_place, seen_type = False, True
        elif lw in _JOINERS:
            in_place = True
        elif lw in _FILLER:
            pass
        elif lw in pl or (in_place and lw in _PLACE_TAIL):
            if lead_the and not in_place:
                return False          # "The Raw Space Brooklyn": a venue-style title with its town on the end
            if not in_place and not seen_type:
                return False          # a place before the type with no joiner: a name ("Hudson Raw Space")
        else:
            return False
    return True


# ---- price framing and unsupported quality claims -------------------------------------------------------------------
# Neutral "best option / best fit / best match / best pick" are NOT matched: they claim no price or quality.
_FRAMING = re.compile(
    r"\b(?:best|great|good|excellent|incredible)\s+(?:value|deal|bargain|price)\b|\bbargain\b|\ba steal\b|\bvalue for money\b|"
    r"\bmost\s+(?:elegant|beautiful|romantic|stunning|luxurious|charming|gorgeous|impressive|prestigious)\b|"
    r"\b(?:nicest|prettiest|finest|classiest)\b", re.I)
_FIG = re.compile(r"\$\s?\d")
_QUAL = r"(?:most\s+(?:elegant|beautiful|romantic|stunning|luxurious|charming|gorgeous|impressive|prestigious)|nicest|prettiest|finest|classiest)"
_DEAL = r"(?:best|great|good|excellent|incredible)\s+(?:value|deal|bargain|price)"
# phrase removals that leave a clean sentence; tried in order
_CLEAN = [
    # "is the best value at about $9,000" -> "is about $9,000"
    (re.compile(r"\b(is|are|was|were)\s+(?:the |an? )?" + _DEAL + r"\s+(?:at|around|for|of)\s+(?=(?:about|around|roughly|approximately|only|just)?\s*\$)", re.I), r"\1 "),
    # ", the best deal in the area," / ", which is a bargain" / " - a steal" as a trailing or parenthetical clause
    (re.compile(r"\s*[,;\u2013\u2014-]\s*(?:which is |and is |and it'?s |making it |so it'?s |it'?s )?(?:the |an? )?(?:" + _DEAL + r"|bargain|steal|" + _QUAL + r")\b[^,.;?!$]*?(?=[,.;?!]|$)", re.I), ""),
    # " and the most elegant option" at the end of a list
    (re.compile(r"\s+and\s+(?:the |an? )?" + _QUAL + r"(?:\s+\w+)?(?=[,.;?!]|$)", re.I), ""),
]
_SENT = re.compile(r"(?<=[.!?])\s+(?=[A-Z$\"(0-9])")


def _clean_sentence(sent):
    t = sent
    for rx, rep in _CLEAN:
        t = rx.sub(rep, t)
    t = re.sub(r"\s{2,}", " ", t).strip()
    t = re.sub(r"\s+([,.;?!])", r"\1", t)
    return t


def drop_framing(text, names=()):
    """(text, dropped_sentences, for_review). Price framing ("best value", "best deal", "a steal") and quality claims the data does
    not hold ("most elegant") are taken out, never a sentence that carries a venue name or a dollar figure: there only the offending
    phrase is removed ("is the best value at about $9,000" -> "is about $9,000"); if that cannot be done cleanly the sentence is
    kept and listed in for_review. A sentence with neither is dropped whole. Never a leading blank line; a reply that would be left
    empty or only a question is returned untouched."""
    t = str(text or "")
    low_names = [str(n).lower() for n in names if n]
    dropped, review, out_pars = [], [], []
    for par in t.split("\n"):
        if not par.strip():
            out_pars.append(par)
            continue
        keep = []
        for sent in _SENT.split(par):
            if not _FRAMING.search(sent):
                keep.append(sent)
                continue
            carries = bool(_FIG.search(sent)) or any(n in sent.lower() for n in low_names)
            fixed = _clean_sentence(sent)
            if fixed and not _FRAMING.search(fixed) and (fixed[-1:] in ".?!" or not sent.rstrip()[-1:] in ".?!"):
                keep.append(fixed)
                dropped.append(sent)
            elif carries:
                keep.append(sent)
                review.append(sent)
            else:
                dropped.append(sent)
        out_pars.append(" ".join(keep))
    out = "\n".join(out_pars)
    out = re.sub(r"\n{3,}", "\n\n", out).strip()
    only_q = out and all(x.rstrip().endswith("?") for x in _SENT.split(out.replace("\n", " ")) if x.strip())
    if not out.strip() or only_q:
        return t, [], [x for x in dropped]
    return out, dropped, review
