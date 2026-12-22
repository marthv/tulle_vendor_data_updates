"""REC_BUDGET_SHARE: a stated TOTAL wedding budget is not the venue budget. Pure helpers, no network, no text guessing.

The model reads what the couple MEANS and passes it to search_venues as two inputs (budget_amount, budget_covers); this
module only does the arithmetic and words the result. The one place it reads the message: whole_wedding_cue(), which corrects a
narrower reading of an amount the couple called "all in" / "total" / "everything" (and named no part of the wedding).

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


def split_line(total, share=SHARE, source="stated"):
    """The ONE short line that says the split: a starting point, not a measured figure. source says whose number it is."""
    c = ceiling(total, share)
    if not c:
        return ""
    lead = {"profile": "Your profile budget is %s", "earlier": "The %s you mentioned earlier is the whole wedding"}.get(
        source, "Your %s is the whole wedding") % _money(total)
    return ("%s, so I'm searching venue, food and drink and rentals at about half of it, %s "
            "- a starting point you can change." % (lead, _money(c)))


def _whose(amount, source):
    return ("the %s you mentioned earlier" if source == "earlier" else "your %s") % _money(amount)


def venue_food_line(amount, source="stated"):
    return "I'm searching for venue plus food and drink within %s." % _whose(amount, source)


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


_WHOLE_CUE = re.compile(r"\ball[\s-]*in\b|\bin total\b|\btotal (?:wedding )?budget\b|\btotal\b|\beverything\b|\baltogether\b|\boverall\b"
                        r"|\bentire\b|\bwhole (?:wedding|thing|budget)\b|\ball[\s-]*up\b|\bwedding budget\b", re.I)
_PART_CUE = re.compile(r"\bvenue|\bfood|\bcater|\bbar\b|\brental|\bper (?:head|person|guest)|\bfee\b|\bbeverage|\bdrink", re.I)


def whole_wedding_cue(message):
    """True when the couple's own words say the amount is for EVERYTHING ("12k all in", "$30,000 total", "our whole wedding budget")
    and name no part of it (venue, food, caterer, fee, rentals). Used only to correct a model that read such an amount as venue plus
    food and drink or as unclear; never to override venue_fee_only, and never to invent an amount."""
    m = str(message or "")
    return bool(_WHOLE_CUE.search(m)) and not _PART_CUE.search(m)


_NUM = re.compile(r"\$?\s?(\d[\d,]*(?:\.\d+)?)\s?(k|thousand|grand)?\b", re.I)


def amount_in(message, amount):
    """True when the message itself states this amount ("18k", "$35,000", "like 15", "40 thousand")."""
    for m in _NUM.finditer(str(message or "")):
        try:
            v = float(m.group(1).replace(",", ""))
        except ValueError:
            continue
        for cand in ((v * 1000,) if m.group(2) else (v, v * 1000)):
            if abs(cand - float(amount)) <= 0.5:
                return True
    return False


def has_scope_words(message):
    """The message says what the amount is for: everything (all in, total...) or a part (venue, food, fee, rentals...)."""
    return bool(_WHOLE_CUE.search(str(message or ""))) or bool(_PART_CUE.search(str(message or "")))


_BARE_CUE = re.compile(r"(?:working with|budget(?:'s| is| of)?|we have|we've got|we got|got|spend(?:ing)?|around|about)\s+(?:like\s+)?(\d{1,3})\b"
                       r"(?!\s*(?:k\b|thousand|grand|guests?|people|persons?|pax|%|miles?|mi\b|th\b|st\b|nd\b|rd\b|years?|months?|weeks?|days?|,\d))", re.I)
_BARE_TAIL = re.compile(r"\s*(?:$|[.,;!?)\-\u2013\u2014]|(?:to\s+(?:spend|work\s+with|play\s+with)|for\s+(?:everything|it\s+all|the\s+(?:wedding|whole\s+thing)))\b|(?:and|but|with|so)\s+(?:about\s+|around\s+)?(?=\d)|(?=(?:about\s+|around\s+)?\d{2,4}\s*(?:guests?|people|persons?|pax|attendees)\b))", re.I)
_GUESTS_WORD = re.compile(r"\b\d{2,4}\s*(?:guests?|people|persons?|pax|attendees)\b", re.I)


def bare_number(message):
    """A bare number with no unit that could be a budget in thousands ("we're working with 40") next to a SEPARATE explicit guest count
    ("90 guests"): returns that number, else 0. Narrow on purpose: the cue words (working with, budget is, we have, spending, around) must
    sit right before it, it must be 1-3 digits with no k / guests / date unit, and the message must also state a guest count - a plain
    "90 guests" never triggers it."""
    msg = str(message or "")
    if not _GUESTS_WORD.search(msg):
        return 0
    for m in _BARE_CUE.finditer(msg):
        n = int(m.group(1))
        # the number must sit in a budget cue and be followed by nothing but punctuation, "to spend" / "to work with", or the guest clause:
        # "12 bridesmaids", "25 minutes from Austin", "3 kids", "50 of our 150 guests" are counted things, not a budget
        if 10 <= n <= 999 and _BARE_TAIL.match(msg[m.end():]):
            return n
    return 0


# ---- a figure tied to ONE vendor category ("$30k on florals", "photography budget is 5k") is that category's budget -----------
# (2026-12-22, chat 3446: florals money was searched as the whole wedding, then called the "profile budget"). Venue figures are
# not in this list: a venue figure is a real venue-search limit, only never a whole-wedding budget (see resolve).
_CATS = (r"florals?|flowers?|florist|floristry|bouquets?|photograph(?:y|er|ers)|videograph(?:y|er|ers)|video|photo[\s-]*booth|"
         r"photos?|dj|djs|band|live music|music|musicians?|entertainment|cater(?:ing|er|ers)|cake|bakery|"
         r"desserts?|(?:wedding |bridal )?(?:dress|gown)|attire|suits?|tux(?:edo)?|hair|make[\s-]*up|d[eé]cor(?:ations?|ator)?|"
         r"planner|coordinator|officiant|invitations?|invites|stationery|(?:wedding )?rings?|honeymoon|"
         r"transportation|limo|shuttles?|favou?rs|linens|rehearsal dinner|welcome party|after[\s-]*party")
_VENUE_WORDS = r"venue|venue fee|rental fee|space|food|drinks?|bar|beverages?"     # venue, food and drink: one grain
_DET = (r"(?:(?:the|our|my|a|an|just|only|some|wedding|bridal|their|getting|really|very|super|great|good|nice|amazing|beautiful|gorgeous|"
        r"pretty|awesome|talented|quality|high[\s-]end|fancy|big|fresh|professional|incredible|lush|top|decent|fantastic|custom|local)\s+)*")
# thousands commas only: "$30,000, flowers matter" must not swallow the clause comma and tie the figure to "flowers"
_FIGURE = re.compile(r"\$?\s?(?<![\d.,])(\d{1,3}(?:,\d{3})+(?!\d)(?:\.\d+)?|\d+(?:\.\d+)?)(?![\d])\s?(k\b|thousand\b|grand\b)?", re.I)
# "venues with catering for 25k", "room for a band": the category describes the venue, the figure is not that category's budget
_VENUE_HAS = re.compile(r"(?:\b(?:venues?|places?|spots?|spaces?|barns?)\s+(?:that\s+)?(?:with|including|includes?|has|have|offers?|allows?|and)|"
                        r"\b(?:room|space)\s+for)\s+(?:[\w-]+\s+){0,2}$", re.I)
_RANGE_JOIN = re.compile(r"^\s*(?:-|\u2013|to)\s*$", re.I)
_LINK_AFTER = (r"^\)?\s*(?:dollars\s+)?(?:(?:or so|max|maximum|budget|total)\s+)?(?:(?:to|that we can|we can|i can)\s+(?:spend|put|use)\s+)?"
               r"(?:of (?:that|it|this|which)\s+)?(?:(?:is|will be)\s+)?(?:(?:set aside|budgeted|earmarked|going|goes)\s+)?"
               r"(?:(?:just|only)\s+)?(?:(?:on|for|towards?|into|in)\s+)?" + _DET + r"(?:%s)\b")
_LINK_BEFORE = (r"\b(?:%s)\b(?:\s+(?:budget|spend|spending|cost))?(?:\s*[,:=]?\s*(?:(?:we|i)(?:'ve|'re|'d|'m| are| will| would| can)?\s*"
                r"(?:have|got|want to spend|can spend|spending|spend|would spend|budgeted|set aside|plan to spend|thinking)|"
                r"budget|quoted(?: us| me)?|(?:is )?charging(?: us| me)?|are|costs?(?: us| me)?|can be|could be|can cost|comes to|runs?(?: us)?|is|of|for|with|will be|should be|would be|:|=))*(?:\s+(?:about|around|under|up to|like|roughly|max))*\s*$")
_CAT_AFTER = re.compile(_LINK_AFTER % _CATS, re.I)
_CAT_BEFORE = re.compile(_LINK_BEFORE % _CATS, re.I)
_VENUE_AFTER = re.compile(_LINK_AFTER % _VENUE_WORDS + r"|^\s*(?:dollars\s+)?(?:venue|rental)\b", re.I)
_VENUE_BEFORE = re.compile(_LINK_BEFORE % _VENUE_WORDS, re.I)
# the words right after the figure call it everything, whatever came before it ("we love flowers - 30k is our budget")
_WHOLE_AFTER = re.compile(r"^\s*(?:is\s+)?(?:(?:our|my|the)\s+)?(?:total(?!\s+(?:on|for)\b)|all[\s-]*in|in total|overall|altogether|"
                          r"(?:(?:whole|entire|total)\s+)?(?:wedding\s+)?budget(?!\s+(?:on|for))|for (?:everything|it all|the (?:whole )?wedding))\b", re.I)


_ITEM = re.compile(r"\s*(,\s*(?:and\s+)?|and\s+|&\s*|\+\s*|plus\s+)" + _DET +
                   r"(%s|venue|food|drinks?|bar|everything(?: else)?)\b" % _CATS, re.I)
_WIDE = re.compile(r"venue|food|drinks?|bar|everything(?: else)?", re.I)
_NOT_LISTED = re.compile(r"\s+(?:ideas?|options?|suggestions?|recs?|recommendations?|choices|(?:on|for)\s+(?:the\s+|our\s+)?venue)\b", re.I)


def _wide_items(rest):
    """The venue / food / "everything" words a list after a category takes in ("for music, food and venue"). A lone word after a
    comma is the next clause ("30k on florals, venue ideas?"), so a comma counts only inside a real list of three or more."""
    out, pos, n = [], 0, 0
    while True:
        m = _ITEM.match(rest, pos)
        if not m:
            return out
        n, pos = n + 1, m.end()
        if _WIDE.fullmatch(m.group(2)) and (m.group(1).strip().lower() != "," or n >= 2) and not _NOT_LISTED.match(rest[pos:]):
            out.append(m.group(2).lower())


def _with_range(found, spans, message):
    """"between 20k and 30k on florals": the low end is tied the way the high end is."""
    for i in range(len(found) - 2, -1, -1):
        gap = message[spans[i][1]:spans[i + 1][0]]
        between = gap.strip().lower() == "and" and re.search(r"\bbetween\s*$", message[:spans[i][0]], re.I)
        if not found[i][1] and found[i + 1][1] == "category" and (_RANGE_JOIN.match(gap) or between):
            found[i] = (found[i][0],) + found[i + 1][1:]
    return found


def figure_ties(message):
    """[(dollars, tie, word)] for every money figure in a message: tie is "category", "venue" or "" (tied to neither)."""
    msg = str(message or "")
    out, spans = [], []
    for m in _FIGURE.finditer(msg):
        try:
            v = float(m.group(1).replace(",", ""))
        except ValueError:
            continue
        if m.group(2):
            v *= 1000
        if v < MIN_AMOUNT or (not m.group(2) and "$" not in m.group(0) and re.fullmatch(r"20[2-3]\d", m.group(1))):
            continue          # "October 2027, photography matters": a year, not money
        before, after = msg[:m.start()], msg[m.end():]
        tie, word = "", ""
        a, b = _CAT_AFTER.match(after), _CAT_BEFORE.search(before)
        if b and _VENUE_HAS.search(before[:b.start()]):
            b = None
        # "florals 30k budget", "a photography budget of 20k total": bare "budget"/"total" after it stays that category's
        own = b and (re.fullmatch(r"(?:%s)\s*[:=]?\s*" % _CATS, b.group(0), re.I) or re.search(r"\bbudget\b", b.group(0), re.I))
        if not _WHOLE_AFTER.match(after) or (own and re.match(r"\s*(?:budget|total)\b", after, re.I)):
            va, vb = _VENUE_AFTER.match(after), _VENUE_BEFORE.search(before)
            # what follows the figure names it before what precedes it ("for flowers ... 30k on the venue")
            if va:
                tie = "venue"
            elif a:
                tie, word = "category", re.findall(r"(?:%s)\b" % _CATS, a.group(0), re.I)[-1]
                wide = _wide_items(after[a.end():])
                if wide:                                        # a list that takes in the venue, food or everything
                    tie, word = ("" if any(w.startswith("everything") for w in wide) else "venue"), ""
            elif vb:
                tie = "venue"
            elif b:
                tie, word = "category", re.match(r"(?:%s)\b" % _CATS, b.group(0), re.I).group(0)
                if re.search(r"(?:venue|food|drinks?)\s*(?:,|and|&|\+|plus)\s+" + _DET + r"$", before[:b.start()], re.I):
                    tie, word = "venue", ""
            if not tie and re.match(r"\s*(?:dollars\s+)?worth\b", after, re.I):      # "Flowers matter, like $25,000 worth"
                named = re.findall(r"\b(?:%s)\b" % _CATS, before, re.I)
                if named:
                    tie, word = "category", named[-1]
        spans.append(m.span())
        out.append((int(round(v)), tie, word.lower()))
    return _with_range(out, spans, msg)


def tie_of(amount, message, history=()):
    """How the couple tied THIS amount: the current message first, else their earlier ones (newest first). "" when any of
    the message's mentions is not tied to a category or the venue, or nobody typed it."""
    amt = _amount(amount)
    if not amt:
        return "", ""
    for text in [message] + list(reversed(list(history or ()))):
        hits = [(t, w) for v, t, w in figure_ties(text) if abs(v - amt) <= 0.5 or abs(v * 1000 - amt) <= 0.5]
        if hits:
            if any(not t for t, _ in hits):
                return "", ""
            return next(((t, w) for t, w in hits if t == "venue"), hits[0])
    return "", ""


def category_figures(message):
    """[(dollars, category word)] the message ties to one vendor category."""
    return [(v, w) for v, t, w in figure_ties(message) if t == "category"]


def category_note(amount, word):
    return "The %s you gave for %s is its own line, not your wedding budget." % (_money(amount), word)


def bare_number_ask(n):
    return "When you say %d, do you mean a budget of $%s, or %d guests?" % (n, format(n * 1000, ","), n)


def resolve(budget_amount, budget_covers, carried_amount=0, carried_kind="", message="", profile=0, history=()):
    """What search_venues does with the model's two budget inputs.
    Returns {amount, kind, cap, venue_fee_limit, carried, line, ask} - cap is the venue + food + rentals limit (0 = none),
    venue_fee_limit the venue-fee limit (0 = none). A new amount (the latest statement) wins over the carried one; no amount
    uses the carried pair; an amount with no valid kind is "unclear" (no limit, one question).
    A figure tied to one vendor category never counts (not as new, not as carried); a turn that states one searches against
    the carried whole figure, else the PROFILE budget. A venue figure is never a whole-wedding budget. history = the couple's
    earlier messages; source = "stated" | "earlier" | "profile"."""
    amount, kind, carried = _amount(budget_amount), _kind(budget_covers), False
    said_again = whole_wedding_cue(message) and not figure_ties(message)     # "that's the whole wedding": the couple re-labels it
    cats = category_figures(message)
    if amount and tie_of(amount, message, history)[0] == "category" and not said_again:
        amount, kind = 0, ""
    if _amount(carried_amount) and tie_of(carried_amount, "", history)[0] == "category" and not said_again:
        carried_amount, carried_kind = 0, ""
    venue_tied = tie_of(amount or carried_amount, message, history)[0] == "venue"
    if venue_tied and kind == "whole_wedding" and not said_again:
        kind = "venue_food_drink"
    if amount and not venue_tied and kind in ("", "unclear", "venue_food_drink") and whole_wedding_cue(message):
        kind = "whole_wedding"          # "12k all in": the couple said everything; the model's narrower reading does not stand
    if amount and kind in ("whole_wedding", "venue_fee_only", "venue_food_drink") and message and amount_in(message, amount) \
            and not has_scope_words(message) and not (carried_kind == kind and _amount(carried_amount) == amount):
        kind = "unclear"                # a bare amount ("can we do it for 18k?"): the couple did not say what it covers - ask, never guess
    if not amount and not cats and _kind(carried_kind) == "unclear" and kind in ("whole_wedding", "venue_fee_only", "venue_food_drink"):
        amount, carried = _amount(carried_amount), True       # they have just answered the question: the amount asked about applies now
    if not amount:
        amount, kind, carried = _amount(carried_amount), _kind(carried_kind), True
        if kind in ("", "unclear"):     # a carried amount with no clear meaning is not carried: never guess it
            amount = 0
    elif message and amount == _amount(carried_amount) and not amount_in(message, amount):
        carried = True                  # the model passed the earlier figure again
    source = "earlier" if carried else "stated"
    if not amount and (cats or any(category_figures(t) for t in history or ())) and _amount(profile):
        amount, kind, carried, source = _amount(profile), "whole_wedding", False, "profile"
    out = {"amount": amount, "kind": "", "cap": 0, "venue_fee_limit": 0, "carried": carried and bool(amount),
           "line": "", "ask": "", "source": source if amount else "",
           "note": " ".join(category_note(v, w) for v, w in cats)}
    if not amount:
        return out
    if kind == "whole_wedding":
        out.update(kind=kind, cap=ceiling(amount), line=split_line(amount, source=source))
    elif kind == "venue_food_drink":
        out.update(kind=kind, cap=amount, line=venue_food_line(amount, source))
    elif kind == "venue_fee_only":
        out.update(kind=kind, venue_fee_limit=amount, line="Using %s as the venue-fee limit." % _whose(amount, source))
    else:
        out.update(kind="unclear", ask=ask_line(amount))
    return out


_FIG_TXT = r"\$\s?(\d[\d,]*(?:\.\d+)?)(\s?k\b)?"
_PROFILE_CLAIMS = tuple(re.compile(p, re.I) for p in (
    r"\b(?:your|the|a)\s+" + _FIG_TXT + r"\s+profile(?:'s)?\s+budget\b",
    r"\b(?:your|the)\s+(?:total\s+)?profile(?:'s)?\s+budget(?:\s+(?:of|at)(?:\s+about)?\s+" + _FIG_TXT + r"|\s*\(\s*" + _FIG_TXT + r"\s*\))",
    r"\b(?:your|the)\s+profile(?:'s)?\s+" + _FIG_TXT + r"(?:\s+budget\b)?",
    r"\b(?:your|the)\s+" + _FIG_TXT + r"\s+budget\s+(?:in|from|on)\s+your\s+profile\b",
    r"\b(?:your|the)\s+" + _FIG_TXT + r"\s+(?:in|from|on)\s+your\s+profile\b",
))
_PROFILE_IS = re.compile(r"\b((?:your|the)\s+)profile(?:'s)?\s+(budget\s+(?:is|says|shows)\s+(?:about\s+)?" + _FIG_TXT + r")", re.I)


def fix_profile_claims(text, profile, message="", history=()):
    """A reply may say "profile budget" only about the profile's own number. Any other figure called that is reworded to what
    it is: one the couple mentioned (now or earlier), else just a limit. Returns the text unchanged when nothing is wrong."""
    s = str(text or "")
    if "profile" not in s.lower():
        return text
    profile = _amount(profile)

    def value(num, k):
        return float(num.replace(",", "")) * (1000 if k else 1)

    def whose(v):
        said = lambda t: any(abs(x - v) <= 0.5 for x, _, _ in figure_ties(t))
        if said(message):
            return "the %s you mentioned" % _money(v)
        if any(said(t) for t in history or ()):
            return "the %s you mentioned earlier" % _money(v)
        return "a %s limit" % _money(v)

    def cap(m, out):
        head = m.string[:m.start()].rstrip(" *\"'")
        return out[:1].upper() + out[1:] if (not head or head[-1] in ".!?\n") else out

    def leave(m, result=False):
        # "half of your profile budget ..." is arithmetic on the profile, a range or an "if" is not a claim
        head, tail = m.string[:m.start()], m.string[m.end():]
        result = result or "(" in m.group(0)
        return bool((result and re.search(r"(?:\bhalf|\bshare|\bpart|\d\s?%|\bpercent)\s+(?:of\s+)?$", head, re.I))
                    or re.search(r"\bif\b[^.!?\n]*$", head, re.I)
                    or re.match(r"\s*(?:million\b|[-\u2013]\s*\$)", tail, re.I))

    def rep(m):
        g = [x for x in m.groups()]
        i = 0 if g[0] else 2
        v = value(g[i], g[i + 1])
        return m.group(0) if (profile and abs(v - profile) <= 0.5) or leave(m) else cap(m, whose(v))

    def rep_is(m):
        v = value(m.group(3), m.group(4))
        if (profile and abs(v - profile) <= 0.5) or leave(m, result=True):
            return m.group(0)
        return m.group(1) + m.group(2)          # "your budget is $30,000": the word "profile" goes

    for rx in _PROFILE_CLAIMS:
        s = rx.sub(rep, s)
    return _PROFILE_IS.sub(rep_is, s)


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


# ---- price framing and unsupported quality claims: DETECTION ONLY -----------------------------------------------------
# The prompt rule does the work. This only records what slipped through so it can be measured; no reply text is ever changed.
# Neutral "best option / best fit / best match / best pick" are not matched.
_FRAMING = re.compile(
    r"\b(?:best|better|great|good|excellent|incredible)\s+(?:value|deal|bargain|price)\b|\bbargain\b|\ba steal\b|\bvalue for money\b|"
    r"\bmost\s+(?:elegant|beautiful|romantic|stunning|luxurious|charming|gorgeous|impressive|prestigious)\b|"
    r"\b(?:nicest|prettiest|finest|classiest)\b", re.I)
_SENT = re.compile(r"(?<=[.!?])\s+(?=[A-Z$\"(0-9])")


def framing_matches(text):
    """The sentences of a reply that frame a price as a good or bad deal or make a quality claim the data does not hold. For
    usage["price_framing_for_review"] only: the reply is never edited."""
    out = []
    for par in str(text or "").split("\n"):
        out.extend(x for x in _SENT.split(par) if _FRAMING.search(x))
    return out
