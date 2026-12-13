"""REC_CORE_V2 "finish" round (2026-12-12): chips that answer the closing question, screen width, site help, international PDFs,
and the small accuracy fixes the owner's blind side-by-side turned up. Pure helpers, no network. Reached only when config.CORE_V2 is on.

Everything here is deterministic and unit-tested (tests/test_core_v2c.py). The model is only asked, through short context notes, for
what a regex cannot produce (the wording of a reply); the server then checks it.
"""
import contextvars
import re

# ------------------------------------------------------------------------------------------------ screen width
WIDTH = contextvars.ContextVar("rec_width", default="")      # "phone" | "desktop" | "" (set from ?vw= by the request middleware)


def width_class(v):
    """"phone" | "desktop" | "" from whatever the page sent (?vw=phone|desktop, or a pixel width). Anything else is "" (unknown:
    V2's existing phone-first formatting, nothing new)."""
    s = str(v or "").strip().lower()
    if s in ("phone", "mobile", "narrow"):
        return "phone"
    if s in ("desktop", "wide", "tablet"):
        return "desktop"
    if s.isascii() and s.isdigit() and len(s) <= 6:      # "\u00b2" is a digit to str.isdigit() but int() raises on it
        return "phone" if int(s) < 768 else "desktop"
    return ""


WIDTH_NOTES = {
    "phone": ("\nSCREEN: PHONE (narrow). This answer must be SHORTER than the one you would write for a desktop screen for the same question: "
              "at most 70 words in all (about 50 for a fact or a what-if). The first sentence is the figure or the answer; paragraphs of one "
              "to three sentences; no table, no more than three list lines. Over 70 words: cut the least useful sentence."),
    "desktop": ("\nSCREEN: DESKTOP (wide). The couple has room, so this answer is FULLER than the one you would write for a phone: for a planning, "
                "budget or compare question about 90 to 150 words, with the reasoning a phone answer would leave out; paragraphs of up to four "
                "sentences; up to five short list lines for a breakdown. Never fewer words than the phone version would have. Still answer in the "
                "first sentence, still no markdown table, and add nothing that does not answer them."),
}


def width_note(w=None):
    return WIDTH_NOTES.get(width_class(WIDTH.get() if w is None else w), "")


_SENT_SPLIT = re.compile(r"(?<=[.!?])\s+(?=[A-Z$\"(0-9])")
_ABBREV = {"st", "mt", "dr", "mr", "mrs", "ms", "jr", "sr", "prof", "inc", "ltd", "co", "corp", "llc", "vs", "etc", "ave", "blvd", "rd",
           "ft", "approx", "dept", "gov", "lt", "col", "sgt", "rev", "hon", "vol", "cir", "ct", "hwy", "pkwy",
           "ste", "apt", "bldg", "jan", "feb", "mar", "apr", "jun", "jul", "aug", "sep", "sept", "oct", "nov", "dec"}


def _ends_in_abbreviation(before):
    """True when the text before a full stop ends in an abbreviation, an initial, a dotted form (a.m., U.S., e.g.) or a number+unit, so the
    stop does not end a sentence: "St.", "Mt.", "Dr.", "Inc.", "a.m.", "J. K.", "$1.5K." is not split inside the number anyway."""
    m = re.search(r"(\S+)$", before)
    if not m:
        return False
    tok = m.group(1).strip("\"'()[]")
    if not tok.endswith("."):
        return False                                           # "?" or "!" always end a sentence
    core = tok[:-1]
    if re.fullmatch(r"(?:[A-Za-z]\.)+[A-Za-z]?", tok) and len(core) >= 1 and ("." in core or len(core) == 1):
        return True                                            # a.m. / p.m. / U.S. / e.g. / an initial "J."
    return core.lower() in _ABBREV


def _sentences(par):
    """Sentences of one paragraph. Never splits at an abbreviation, an initial, a.m./p.m. or inside a number."""
    par = par.strip()
    out, start = [], 0
    for m in _SENT_SPLIT.finditer(par):
        if _ends_in_abbreviation(par[start:m.start()]):
            continue
        out.append(par[start:m.start()])
        start = m.end()
    out.append(par[start:])
    return [x for x in out if x.strip()]


def shape_paragraphs(text, w):
    """Deterministic post-check: no paragraph longer than 3 sentences on a phone (4 on desktop). A longer one is split at a sentence
    boundary into paragraphs of at most that many sentences, never mid-sentence. Lists are left alone. Unknown width = 3 (V2's rule)."""
    limit = 4 if width_class(w) == "desktop" else 3
    out = []
    for par in re.split(r"\n\s*\n", (text or "").strip()):
        lines = par.split("\n")
        if len(lines) > 1 and any(re.match(r"^\s*(?:[-*•]|\d+[.)])\s", l) for l in lines):
            out.append(par)
            continue
        ss = _sentences(par.replace("\n", " "))
        if len(ss) <= limit:
            out.append(par)
            continue
        n = -(-len(ss) // limit)                       # chunks, as even as possible
        size = -(-len(ss) // n)
        chunks = [" ".join(ss[i:i + size]) for i in range(0, len(ss), size)]
        if any(not re.match(r"[A-Z$\"(0-9]", ch) for ch in chunks):
            out.append(par)                            # a cut that would leave a fragment: the paragraph stays as it is
            continue
        out.extend(chunks)
    return "\n\n".join(out)


def longest_paragraph(text):
    """(words, sentences) of the longest paragraph; for the measurement only."""
    best = (0, 0)
    for par in re.split(r"\n\s*\n", (text or "").strip()):
        w = len(par.split())
        s = len(_sentences(par.replace("\n", " ")))
        if (s, w) > (best[1], best[0]):
            best = (w, s)
    return best


# ------------------------------------------------------------------------------------------------ the closing question
def closing_question(text):
    """The last question of a reply: either the final sentence, or the sentence just before ONE short plain closing sentence
    ("Which state are you leaning toward? I'll search only there." - held3 4962). Sentences are cut abbreviation-safe (12-12 re-run: "Want to
    compare St. Ive's and Flat Creek side by side?" was read as "Ive's and Flat Creek side by side?"). Else ''."""
    ss = _sentences((text or "").replace("\n", " "))
    if not ss:
        return ""
    last = ss[-1].strip()
    if last.endswith("?"):
        return last if 3 <= len(last) <= 300 else ""
    if len(ss) >= 2 and ss[-2].strip().endswith("?") and len(last.split()) <= 14 and not re.search(r"\d", last) and 3 <= len(ss[-2].strip()) <= 300:
        return ss[-2].strip()
    return ""


_GUESTS_Q = re.compile(r"\b(?:how many (?:guests|people)|guest count|number of guests|headcount|how big (?:is|will)|guests? (?:are you|do you|will you))\b", re.I)
_BUDGET_Q = re.compile(r"\b(?:what(?:'s| is) your (?:total )?budget|how much (?:are you|do you|would you) .{0,25}(?:spend|budget)|budget (?:in mind|range))\b", re.I)
_AREA_Q = re.compile(r"\b(?:which (?:city|area|town|state|region|county)|what (?:state|region)|which part of (?:the|your) (?:state|country|city|area|region)|what (?:city|area)|where (?:in|do you|would you)|close to|near (?:a|which|what))\b", re.I)
_DATE_Q = re.compile(r"\b(?:what (?:month|season|date)|which (?:month|season)|when (?:are you|is the|do you)|wedding date)\b", re.I)
_YESNO_Q = re.compile(r"^(?:want|would you like|do you want|should i|shall i|can i|could i|may i|are you interested|is that|does that|does it|is it|"
                      r"would that|would it|have you|did you|is this|ready to|interested)\b", re.I)
_CHOICE_Q = re.compile(r"\b(?:or)\b", re.I)


def question_kind(q):
    """guests | budget | area | date | choice | yesno | open | ''. First match wins."""
    t = " ".join((q or "").split())
    if not t:
        return ""
    if re.match(r"^(?:want|would you like|shall i|should i|do you want)\b", t, re.I) and not re.search(r"how many", t, re.I):
        return "yesno" if not re.search(r"\bor\b", t, re.I) else "choice"      # an offer: answered yes / no, whatever it mentions
    if _GUESTS_Q.search(t):
        return "guests"
    if _BUDGET_Q.search(t):
        return "budget"
    if _DATE_Q.search(t):
        return "date"
    if _AREA_Q.search(t):
        return "area"
    if _YESNO_Q.search(t) and not re.search(r"\bor\b", t, re.I):
        return "yesno"
    if _CHOICE_Q.search(t) and _YESNO_Q.search(t):
        return "choice"
    if re.match(r"^(?:which|what|where|who|how)\b", t, re.I):
        return "open"
    if _YESNO_Q.search(t):
        return "yesno"
    return "open"


_STOP = set("a an the and or of to for on in at by with from your you our we us i me my is are be it its this that these those do does "
            "did can could would will should want like see show let some any more other also so if then than as how what which who "
            "when where why about into out up".split())
_GENERIC = {"venue", "these", "them", "two"}
_SYN = {"price": "cost", "prices": "cost", "pricing": "cost", "costs": "cost", "total": "cost", "totals": "cost", "estimate": "cost",
        "estimates": "cost", "breakdown": "cost", "spend": "cost", "wedding": "wedding", "venues": "venue", "guests": "guest",
        "people": "guest", "headcount": "guest", "count": "guest", "compare": "compare", "comparing": "compare", "side": "compare",
        "closest": "near", "nearby": "near", "close": "near", "closer": "near", "cheapest": "low", "lowest": "low", "cheaper": "low",
        "months": "month", "saturday": "month", "season": "month", "off-peak": "month"}


def _words(s):
    out = set()
    for w in re.findall(r"[a-z][a-z'\-]+|\d+", (s or "").lower()):
        if w in _STOP or len(w) < 3 and not w.isdigit():
            continue
        w = _SYN.get(w, w)
        for suf in ("ing", "es", "s", "ed"):
            if len(w) > 4 and w.endswith(suf):
                w = w[:-len(suf)]
                break
        out.add(_SYN.get(w, w))
    return out


# ---- what each kind of closing question accepts as an answer. 12-12 round 2: checked by TYPE of answer (a guest count is a number in a
# plausible range; a budget is a money amount; a date is a month / season / year; an area is a PLACE found in a place list), because pattern
# lists kept passing "2027" as a guest count and "In June" as an area.
_UNSURE = re.compile(r"^(?:i'?m |we'?re |i am |we are )?(?:not sure(?: yet)?|no idea|(?:i |we )?don'?t know(?: yet)?|unsure|undecided|flexible|"
                     r"not decided(?: yet)?|no preference|either(?: is fine| works)?|not yet|still deciding)\W*$", re.I)
_YES = re.compile(r"^(?:yes|yeah|yep|sure|ok(?:ay)?|please|go ahead|do it|absolutely|definitely)\b", re.I)
_NO = re.compile(r"^(?:no|nope|not now|not yet|maybe later|skip|no thanks|not really|later)\b", re.I)
_NUM_LEAD = r"(?:about|around|roughly|approximately|approx\.?|~|under|over|up to|less than|more than|at least|at most|between|maybe|just|only)\s+"
_N = r"\d{1,3}(?:,\d{3})+|\d+"
_GUEST_CHIP = re.compile(r"^(?:%s)?(%s)(?:\s*(?:-|\u2013|to|or|and)\s*(%s))?\s*(?:guests?|people|or so|ish|\+|or fewer|or more|or less)?\W*$" % (_NUM_LEAD, _N, _N), re.I)
GUESTS_MIN, GUESTS_MAX = 10, 1500
_MONEY = r"(?:\$\s?\d[\d,]*(?:\.\d+)?\s?[kKmM]?|\d{2,3}\s?[kK]|\d{1,3}(?:,\d{3})+|\d(?:\.\d+)?\s?[mM])"
_BUDGET_CHIP = re.compile(r"^(?:%s)?(%s)(?:\s*(?:-|\u2013|to|or|and)\s*(\$?\s?\d[\d,]*(?:\.\d+)?\s?[kKmM]?))?\s*(?:total|budget|max|maximum|or less|or so|or more|ish)?\W*$"
                          % (_NUM_LEAD, _MONEY), re.I)
BUDGET_MIN, BUDGET_MAX = 3000, 2000000
_MONTH_WORDS = {"jan", "january", "feb", "february", "mar", "march", "apr", "april", "may", "jun", "june", "jul", "july", "aug", "august",
                "sep", "sept", "september", "oct", "october", "nov", "november", "dec", "december"}
_SEASON_WORDS = {"spring", "summer", "fall", "autumn", "winter"}
_DAY_WORDS = {"monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday"}
_DATE_FILLER = {"early", "late", "mid", "or", "and", "in", "of", "the", "next", "this", "year", "weekday", "weekdays", "weekend", "weekends", "off-peak",
                "peak", "off", "season", "shoulder", "any", "anytime", "around", "about", "to", "through", "spring", "summer", "fall", "autumn", "winter"}
_AREA_LEAD = re.compile(r"^(?:near|around|in|close to|closer to|outside|by|anywhere in|within [\w\- ]{1,20}? of)\s+(.+)$", re.I)
_AREA_BAD = re.compile(r"\b(?:cost|costs|price|prices|pricing|breakdown|budget|compare|venues?|total|estimate|pdf|guests?|decor|rates?|market)\b|[$\d]", re.I)
_CHIP_LEAD = set("""compare show cost breakdown yes no open try similar venues venue see what which how is does the a an near around in for with and or
me my these them tell find start get give more about can let please sure ok okay any all other another different guest guests count cheaper
lowest month budget price pricing prices estimate total pdf side by vs versus nearby fit good our us we do then also want would like""".split())
_NOT_PLACE = _MONTH_WORDS | _SEASON_WORDS | _DAY_WORDS | {"weekend", "weekends", "anywhere", "anytime", "budget", "guests", "guest", "summer", "venue", "venues",
                                                          "outdoor", "indoor", "barn", "garden", "beach", "ballroom", "rustic", "modern", "classic", "this", "next",
                                                          "early", "late", "mid", "peak", "off"}


def _to_num(x):
    return int(re.sub(r"[^\d]", "", x))


def _money_val(x, inherit_k=False):
    """Dollar value of "$50,000", "50K", "$1.5M", "50,000"; None when it is not a money amount."""
    t = str(x or "").strip().replace(" ", "")
    m = re.fullmatch(r"\$?(\d[\d,]*(?:\.\d+)?)([kKmM]?)", t)
    if not m:
        return None
    v = float(m.group(1).replace(",", ""))
    suf = m.group(2).lower() or ("k" if inherit_k and v < 1000 else "")
    if suf == "k":
        v *= 1000
    elif suf == "m":
        v *= 1000000
    return v


def _is_guest_count(c):
    m = _GUEST_CHIP.match(c)
    if not m:
        return False
    nums = [_to_num(x) for x in m.groups() if x]
    return all(GUESTS_MIN <= n <= GUESTS_MAX for n in nums)


def _is_budget(c):
    m = _BUDGET_CHIP.match(c)
    if not m:
        return False
    a = _money_val(m.group(1))
    if a is None:
        return False
    vals = [a]
    if m.group(2):
        b = _money_val(m.group(2), inherit_k=bool(re.search(r"[kK]", m.group(1))))
        if b is None:
            return False
        vals.append(b)
    if not re.search(r"[$kKmM,]", m.group(1)):
        return False                                       # a bare "2027" or "150" is not an amount of money
    return all(BUDGET_MIN <= v <= BUDGET_MAX for v in vals)


def venue_names_in(chip):
    """Capitalised runs in a chip that look like a venue or place name ("Leonard's Palazzo", "Prospect Park Boathouse"). The chip's first word
    (the verb: "Compare", "Cost breakdown for") and an article before a name ("The Bayview" -> "Bayview") are not part of the name; a lower-case
    joiner ("of", "at", "&") stays inside a run."""
    m = re.match(r"^cost breakdown for (.+)$", str(chip or "").strip(), re.I)
    if m:
        return [m.group(1).strip(" .")]                    # the server's own step chip: the whole remainder is the venue's name
    words = re.findall(r"[A-Za-z][\w'\u2019&.\-]*", str(chip or ""))
    runs, cur = [], []
    for i, w in enumerate(words):
        lw = w.lower()
        nxt_cap = i + 1 < len(words) and words[i + 1][0].isupper() and words[i + 1].lower() not in _CHIP_LEAD
        if i > 0 and w[0].isupper() and lw not in _CHIP_LEAD:
            cur.append(w)
        elif lw == "the" and i > 0 and nxt_cap and not cur:
            continue
        elif cur and lw in ("of", "at", "de", "la", "&") and nxt_cap:
            cur.append(w)
        else:
            if cur:
                runs.append(" ".join(cur))
            cur = []
    if cur:
        runs.append(" ".join(cur))
    return [r.strip(" .") for r in runs if r.strip(" .")]


def _norm(s):
    return re.sub(r"[^a-z0-9 ]+", "", str(s or "").lower().replace("\u2019", "'").replace("'", "")).split()


def names_in_reply(chip, text):
    """True when every venue-like name in the chip is named in the reply (a chip never names a venue the couple was not just told about)."""
    t = " " + " ".join(_norm(text)) + " "
    for n in venue_names_in(chip):
        if " " + " ".join(_norm(n)) + " " not in t:
            return False
    return True


def _date_chip(c):
    """A month / season / year (2026-2032) / "June 14" / "June 14, 2027" and only date filler words around them."""
    ws = re.findall(r"[a-z]+(?:-[a-z]+)?|\d+(?:st|nd|rd|th)?", c.lower())
    if not ws:
        return False
    known, prev_month = False, False
    for w in ws:
        if re.fullmatch(r"\d+(?:st|nd|rd|th)?", w):
            n = int(re.sub(r"\D", "", w))
            if 2026 <= n <= 2032 and len(re.sub(r"\D", "", w)) == 4 and not re.search(r"[a-z]", w):
                known, prev_month = True, False
            elif prev_month and 1 <= n <= 31:
                prev_month = False                           # "June 14"
            else:
                return False                                 # "June 150", "2027 guests", "5000"
            continue
        prev_month = w in _MONTH_WORDS
        if w in _MONTH_WORDS or w in _SEASON_WORDS or w in ("weekend", "weekends"):
            known = True
        elif w not in _DATE_FILLER and w not in _DAY_WORDS:
            return False
    return known


_STATE_ABBR = set("al ak az ar ca co ct de dc fl ga hi id il in ia ks ky la me md ma mi mn ms mo mt ne nv nh nj nm ny nc nd oh ok or pa ri sc sd tn tx ut vt va wa wv wi wy".split())


def _gazetteer(extra=()):
    """Lower-case place names a chip may answer a "which area?" question with: the states and the cities the Planner already offers, plus the
    places this reply names (`extra`)."""
    g = set()
    try:
        import profile_questions as pq
        for st, cs in pq.CITIES_BY_STATE.items():
            g.add(st.lower())
            g.update(x.lower() for x in cs)
    except Exception:
        pass
    g.update({"international", "new york city", "nyc", "long island", "the hamptons", "hudson valley", "the catskills", "cape cod", "napa valley",
              "the berkshires", "the poconos", "bucks county"})
    for e in extra or []:
        e = str(e or "").strip().lower()
        if e:
            g.add(e)
    return g


def _is_place(chip, extra=()):
    """"Near Dallas", "In New Jersey", "Austin, TX", "Texas": the rest of the chip after an optional lead is a known place (never a month,
    a season, a price word or a number)."""
    c = chip.strip().rstrip(".!")
    m = _AREA_LEAD.match(c)
    rest = (m.group(1) if m else c).strip()
    if not rest or _AREA_BAD.search(rest):
        return False
    if any(w in _NOT_PLACE for w in re.findall(r"[a-z]+", rest.lower())):
        return False
    gz = _gazetteer(extra)
    low = rest.lower()
    if low in gz:
        return True
    parts = [x.strip() for x in low.split(",")]
    if len(parts) == 2 and parts[0] in gz and (parts[1] in gz or parts[1] in _STATE_ABBR):
        return True
    return False


_ACTION_WORDS = {"compare", "similar", "breakdown"}      # words that name one distinct action (a topic word like "cost" or "budget" is not enough)


def _guess_options(q):
    """The alternatives inside an "A or B?" question, as word sets."""
    core = re.sub(r"^(?:want|would you like|do you want|should i|shall i|do you prefer|would you rather|which|what)\b[^,]*?\b(?:to|:)?\s*", "", q.strip(" ?"), flags=re.I)
    return [x for x in (_words(p) - _GENERIC for p in re.split(r"\s+or\s+|,\s*", core)) if x]


def answers_question(chip, q, kind=None, options=(), loose=False, text="", places=()):
    """Deterministic check that a chip is a natural short answer to the closing question `q`, by the TYPE of answer the question wants. Used to
    DROP chips, never to write a reply.
    guests: a head count between %d and %d (or "Not sure yet"). budget: a money amount (not a bare number). date: a month / season / year.
    area: a known place (states, the Planner's cities, `places`, `options`), optionally after Near / In / Around, never a month or a price word.
    yesno: a yes-style answer, or a chip that repeats what was offered; a bare "No" is dropped (it would dead-end).
    choice: a chip that picks one of the alternatives. open: shares content words with the question. In yesno / choice / open a venue
    named in the chip must be named in the reply (`text`).""" % (GUESTS_MIN, GUESTS_MAX)
    c = " ".join(str(chip or "").split())
    if not c or len(c) > 70:
        return False
    k = kind or question_kind(q)
    if k == "guests":
        return bool(_is_guest_count(c) or _UNSURE.match(c))
    if k == "budget":
        return bool(_is_budget(c) or _UNSURE.match(c))
    if k == "date":
        return bool(_date_chip(c) or _UNSURE.match(c))
    if k == "area":
        if c.lower() in {str(o).lower() for o in options} or _UNSURE.match(c) or re.match(r"^anywhere(?: is fine| works)?$", c, re.I):
            return True
        qplaces = re.findall(r"(?<![.!?]\s)(?<!^)\b([A-Z][a-z]+(?: [A-Z][a-z]+){0,2})", q or "")
        return _is_place(c, list(places or []) + qplaces)
    names = venue_names_in(c)
    if text and names and (k == "choice" or any(" " in n for n in names)) and not names_in_reply(c, text):
        return False                                               # a venue the reply never named
    if _YES.match(c) or _NO.match(c):
        if k != "yesno":
            return False
        if not _YES.match(c) and len(re.findall(r"[A-Za-z']+", c)) <= 2:
            return False                                           # a bare "No" / "No thanks": a dead end, and a tap burns a free question
        if _YES.match(c):
            return True
    if k == "choice":
        opts = _guess_options(q)
        cw = _words(c) - _GENERIC
        return bool(cw and any(cw & o for o in opts))
    if k == "yesno" and (_is_guest_count(c) or _is_budget(c) or _date_chip(c)):
        return False                                               # round 3 (7522): "About 100 guests" is a value, not a yes / no answer
    cw, qw = _words(c), _words(q)
    if not cw:
        return False
    shared = cw & qw
    if k == "yesno" and shared & _ACTION_WORDS:
        return True                                                # "Compare The Fenwick and Rosewood Barn" repeats "compare these two"
    return len(shared) >= 2 or (len(shared) >= 1 and (loose or len(shared) == len(cw) or not (cw - shared - _GENERIC)))


def _step_covered(chip, covered):
    """True when a chip repeats something this reply already shows (covered = set of words: "compare", "cost"...)."""
    cw = _words(chip)
    return bool(cw & set(covered or ())) and ("compare" in cw and "compare" in covered or "cost" in cw and "cost" in covered and "wedding" in cw)


def chips_for_question(text, chips, *, steps=(), history=(), profile_guests=0, area_labels=(), covered=(), cap=3, known=(), places=()):
    """The chips under a reply, derived from its closing question.
    - No closing question: the chips are returned as they came (V2 already dropped them when no step exists).
    - Otherwise every chip must answer that question (answers_question); chips the chat already offered or that repeat a step already taken
      (covered) are dropped; the server step's own chip comes first when it answers the question. When no chip survives, NONE is shown
      (12-12 round 2: no generated "About 100" / "Yes, please" fill-ins).
    Returns (chips, ids) where ids[i] says where chips[i] came from: "step:<id>" or "model"."""
    q = closing_question(text)
    if not q:
        return list(chips or []), ["model"] * len(chips or [])
    kind = question_kind(q)
    seen = {str(c).strip().lower() for t in history or [] if isinstance(t, dict) and t.get("role") == "assistant" for c in t.get("chips") or []}
    out, ids = [], []

    def add(c, i):
        c = str(c or "").strip()
        if c and c.lower() not in seen and c.lower() not in {x.lower() for x in out} and not _step_covered(c, covered):
            out.append(c)
            ids.append(i)
    step_chips = {str(s.get("chip") or ""): "step:" + str(s.get("id")) for s in steps or [] if isinstance(s, dict)}
    pool = [(c, step_chips.get(str(c), "model")) for c in list(chips or [])]
    for sc, sid in step_chips.items():                       # the server's own step first
        if sc and (sc, sid) not in pool:
            pool.insert(0, (sc, sid))
    qnums = set(re.findall(r"\d[\d,]*", re.sub(r"(?:instead of|rather than|versus|vs\.?|not|than|from)\s+\$?\d[\d,]*", " ", q, flags=re.I)))   # "100 instead of 150": 150 is the old figure
    for c, i in pool:
        cnums = set(re.findall(r"\d[\d,]*", c))
        if qnums and cnums and not (qnums & cnums):          # "...fit 100 guests?" must not get "Show me venues for 150 guests"
            continue
        if answers_question(c, q, kind, area_labels, text=text + " " + " ".join(str(k) for k in known or []), places=places):
            add(c, i)
    if kind == "guests" and profile_guests:
        out, ids = [], []                                      # the guest count is already known: nothing to ask
    return out[:cap], ids[:cap]


# ------------------------------------------------------------------------------------------------ every reply ends with its question
def offer_for(step):
    """The one-sentence offer for a server-chosen step (appended only when the model ended without a question)."""
    sid, chip = step.get("id"), str(step.get("chip") or "")
    if sid == "breakdown":
        return "Want the line-by-line cost for %s?" % chip.replace("Cost breakdown for ", "")
    if sid == "compare":
        return "Want to see these side by side?"
    if sid == "guests":
        return "Want to see what a different guest count would cost?"
    if sid == "area":
        return "Which city or area do you want to be closest to?"
    if sid == "guests_missing":
        return "How many guests are you expecting?"
    if sid == "wedding_total":
        return "Want me to estimate what the whole wedding would cost?"
    if sid == "find_venues":
        return "Want to see %s?" % chip.replace("Show me ", "").lower()
    if sid == "season":
        return "Want to see the total for a Saturday in its cheapest listed months?"
    if sid == "threshold":
        return (chip.replace("What if we invite", "Want to see what").replace("?", " would cost?")
                if chip.startswith("What if we invite") else "Want to see another guest count?")
    if sid == "ask_venue":
        return "Want a short list of what to ask the venue to confirm it?"
    return ""


def ensure_question(text, steps, known=()):
    """The reply has a real next step but ends without a question: the server words that step as the closing question. A step about a venue
    the reply never mentions is skipped (12-12 turn 5540: "Cost breakdown for Old westbury gardens" closed a reply that never named it)."""
    t = (text or "").rstrip()
    if not t or closing_question(t):
        return text
    for step in [s for s in steps or [] if isinstance(s, dict)]:
        chip = str(step.get("chip") or "")
        if venue_names_in(chip) and not names_in_reply(chip, t + " " + " ".join(str(k) for k in known or [])):
            continue
        o = offer_for(step)
        if o:
            return t + "\n\n" + o
    return text


# ------------------------------------------------------------------------------------------------ routing: descriptions are not names
_DESCRIPTORS = set("""water waterfront front lake lakeside beach beachfront ocean seaside coastal river riverfront outdoor outdoors indoor
rooftop roof barn garden gardens vineyard winery farm ranch rustic modern historic boho industrial cheap cheaper cheapest affordable
budget small large big luxury luxurious intimate destination mountain forest woodland country romantic elegant classic casual
fancy pretty beautiful unique quirky greenhouse loft warehouse mansion castle estate chapel church museum hotel resort ballroom
tent yacht boat cabin lodge golf club all-inclusive inclusive private public cozy spacious open air light natural view views
and or with near the a an in for""".split())
_GENERIC_NOUN = {"venue", "venues", "place", "places", "location", "locations", "spot", "spots", "space", "spaces", "option", "options"}


def is_description(text):
    """"Water front venue", "rustic barn venues": every word is a descriptor and the last is a generic noun -> a search wish, never a
    venue name (12-10 turn 6906 answered "We don't have Water front yet")."""
    ws = re.findall(r"[a-z][a-z\-']*", (text or "").lower())
    if len(ws) < 2 or len(ws) > 6 or ws[-1] not in _GENERIC_NOUN:
        return False
    return all(w in _DESCRIPTORS or w in _GENERIC_NOUN for w in ws)


# ------------------------------------------------------------------------------------------------ site help
# 12-12 round 2: NO keyword matching on the couple's words. Two rounds of regex detectors kept flagging venue questions ("a tasting menu in
# Boston", "help me plan our wedding in October") and missing real site questions. Now the MODEL marks the turn (a boolean on its own answer,
# defined tightly in SITE_HELP_DEF) and the server acts only on that, and only on a turn that searched nothing and named no venue
# (core_v2e.site_help_applies). A false positive costs the couple their venue cards; a miss only costs the contact line.

# What the site holds, from CLAUDE.md section 5.12 and the component's own menu (UNVERIFIED against the live app today).
SITE_FACTS = ("Discover Vendors (browse and filter venues, photographers and entertainers; each has a pricing PDF button), the venue page, "
              "the heart on a card to save it, My wedding (budget, booked vendors, saved favourites), Cost Research (estimate a whole "
              "wedding and compare venues), the AI Assistant (this chat), Plans (what each plan includes), Profile (membership, wedding "
              "details) and Share.")
SITE_HELP_CHIPS = ["Finding pricing PDFs", "Saving venues", "Estimating my wedding cost"]
SITE_QUESTION = "Which part of the site would you like me to walk you through?"
SUPPORT_PLACEHOLDER = "[SUPPORT CONTACT NOT SET: set REC_SUPPORT_CONTACT]"
DEFAULT_CONTACT = "Contact Us"          # owner decision 2026-12-12: "Contact Us" (REC_SUPPORT_CONTACT overrides)


def contact_route(configured=""):
    """How a couple reaches the Tulle team. REC_SUPPORT_CONTACT (`configured`) wins; otherwise exactly "Contact Us" (owner 2026-12-12). The
    thumbs-down box is NOT a contact route (it is one-way feedback), so it is never named."""
    return (configured or "").strip() or DEFAULT_CONTACT


def contact_sentence(configured=""):
    return "You can also reach the Tulle team through %s." % contact_route(configured)


SITE_HELP_DEF = ("site_help: DECIDE THIS FIRST, before you call any search tool, and set it the same way every time for the same kind of message. "
                 "Set it true when the couple's latest message asks how to USE or FIND something on the Tulle site or in their account: where a page, "
                 "button, PDF or setting is (\"where can I find the source PDF\", \"where do I see my saved venues\"), how to log in or out, "
                 "reset a password, change their email, cancel or upgrade, a payment or access problem (\"I paid but it still says locked\"), "
                 "or how to reach the team. Set it false for anything about venues, places, prices, guests, dates, menus, tours, vendors or "
                 "wedding planning, even if it starts with \"where can I find\" or \"how do I\" (\"where can I find a barn venue in Maine\", "
                 "\"how do I plan the timeline\"). If it is true you search nothing.")


PLAIN_WORDS_NOTE = ("\nPLAIN WORDS: talk to the couple in their own words. Never name your own detail level, mode, tools or data fields (\"light detail\", "
                   "\"the Forever level\", price_band, vendor_ids), and never say what their plan includes unless the context says they have a plan. "
                   "A total from estimate_cost is BEFORE tax and gratuity: call it that (or an estimated total), never \"all-in\" - the one exception is a "
                   "price_band label, which you may quote exactly as written. "
                   "Never tell the couple that anyone will reply, follow up or get back to them through the feedback box, a thumbs up or down, or a form: "
                   "nobody reads those as messages. A rule of thumb you state yourself (for example that venue plus food and drink is usually 40-50% of "
                   "a wedding budget) must be called a common rule of thumb, not a Tulle figure or a quote. Your closing question may only name a "
                   "venue you have already named or shown in this chat, and may only offer the guest count the couple gave (or say plainly that it is a "
                   "what-if: \"What if we invite 130?\"). "
                   "Say \"lowest\" or \"cheapest\" only after you have compared the same figure for EVERY venue in this turn's results (sort them): if a venue "
                   "you did not pick has a lower figure, say so or leave the word out. Quote a price band exactly as the data gives it for THAT venue "
                   "(price_band label), never another venue's. Use only the filters the couple asked for; if a filter you added leaves nothing under "
                   "their number, say which one. The couple's budget is the figure on their profile (or the one they typed this chat): never repeat a "
                   "different budget from an earlier answer in this chat, and work any share of the budget from that figure.")


def site_help_note(configured=""):
    return ("\nSITE HELP FLAG: present_recommendations has a site_help argument. " + SITE_HELP_DEF + " If you set it true: search nothing, "
            "vendor_ids [], and answer in plain steps from what the site holds: %s If it is about paying or access, say what to try first "
            "(refresh the page, sign out and back in) and that you cannot see their account. Say that they can reach the Tulle team through %s "
            "(that exact route; do not mention any other contact route, email address, feedback box or the thumbs-down). End with exactly this "
            "question and no other: \"%s\""
            % (SITE_FACTS, contact_route(configured), SITE_QUESTION))


# Round 4: what makes a sentence a promise about OUR feedback box is that it points the couple at the box (the form, the thumbs-down, "feedback
# under / below this answer") AND says someone will reply. "Couples' feedback on Wythe Hotel says the staff respond within a day" and "Reviews give
# the caterer a thumbs up, and they reply within 24 hours" are about a venue and point at no box. A sentence that names a venue of the turn, or that
# says nobody replies ("nobody will reply, so use Contact Us"), is true and stays.
FB_MENTION = re.compile(
    r"\bfeedback (?:form|box|button)\b"
    r"|\b(?:feedback|note|comment|message|rating|rate)\b[^.?!]{0,40}\b(?:under|below|beneath|on|for|with|using|through|via|in)\s+(?:this|the|my|each)\s+(?:answer|reply|response|message|form|box)\b"
    r"|\b(?:send|give|leave|share|submit)\s+us\s+(?:some\s+|your\s+)?(?:feedback|a note|a comment|a message)\b"
    r"|\bthumbs?[- ]?down\b|\bthumbs?[- ]?up (?:or|/)\s*(?:thumbs?[- ]?)?down\b"
    r"|\brate (?:this|the|my) (?:answer|reply|response)\b", re.I)
REPLY_PROMISE = re.compile(
    r"\b(?:repl(?:y|ies|ied)|respond(?:s|ed)?|get(?:s)? back to you|follow(?:s|ed)? up|someone (?:will|from)|(?:our|the|a) (?:team|support|staff)\b[^.?!]{0,30}\b(?:will|would|can)\b"
    r"|we(?:'ll| will) (?:read|see|review|answer|write|reach|be in touch)|within (?:a|one|1|24|48) (?:day|hour)s?|be in touch)\b", re.I)
_NO_REPLY = re.compile(r"\b(?:nobody|no one|no-one|not monitored|isn'?t read|aren'?t read|won'?t (?:be )?(?:read|answered|reply)|will not (?:be )?(?:read|answered|reply)|"
                       r"doesn'?t reach|does not reach|one[- ]way|can'?t reply|cannot reply)\b", re.I)


def is_feedback_promise(sentence, names=()):
    """12-12 round 3, narrowed in round 4: ONE sentence that points at our feedback box AND promises someone will reply, that names no venue of the
    turn, and that does not say nobody replies."""
    s = sentence or ""
    if not (FB_MENTION.search(s) and REPLY_PROMISE.search(s)) or _NO_REPLY.search(s):
        return False
    low = " " + " ".join(_norm(s)) + " "
    return not any(len(" ".join(_norm(n))) >= 4 and (" " + " ".join(_norm(n)) + " ") in low for n in names or [])


FEEDBACK_ROUTE = FB_MENTION     # kept name: finish_site_help below tests a sentence with is_feedback_promise
_CONTACT_STRAY = re.compile(r"thumb|[\w.+-]+@[\w-]+\.[\w.]+", re.I)



def finish_site_help(text, configured="", strict=True):
    """Deterministic: the reply ALWAYS names the contact route (exactly `contact_route`), never the thumbs-down box or an invented email, and
    ends with SITE_QUESTION."""
    t = (text or "").rstrip()
    if SITE_QUESTION in t:
        t = t.replace(SITE_QUESTION, "").rstrip()
    elif t.endswith("?"):
        t = re.sub(r"[ \t]*[^.!?\n]*\?\s*$", "", t).rstrip()
    route = contact_route(configured)
    keep = []
    for par in re.split(r"\n\s*\n", t):
        sents = [x for x in re.split(r"(?<=[.!?])\s+", par.strip()) if x]
        sents = [x for x in sents if strict is False or not (_CONTACT_STRAY.search(x) or is_feedback_promise(x)) or (configured and configured.lower() in x.lower())]
        if sents:
            keep.append(" ".join(sents))
    t = "\n\n".join(keep)
    if route.lower() not in t.lower():
        t = (t + "\n\n" if t else "") + contact_sentence(configured)
    return t + "\n\n" + SITE_QUESTION


# ------------------------------------------------------------------------------------------------ international PDFs
_DOC_WORD = re.compile(r"\b(?:pdfs?|documents?|files?|price sheets?|pricing (?:guide|sheet|document)s?)\b", re.I)
_DOUBT_WORD = re.compile(r"\b(?:source|sourced|original|originals|actual|real|fake|genuine|authentic|authenticity|legit|legitimate|trust|trusted|verify|verified|"
                         r"proof|prove|translated?|translation|ai summary|ai[- ]generated|made[- ]up|invented|fabricated|reliable|accurate|"
                         r"where (?:did|does|do) (?:this|the|that|these|those|you)\b[^?.!]{0,30}\b(?:come|get|got)|come from)\b", re.I)
INTL_LINE = ("Pricing documents for venues outside the US are typically restated copies of a PDF a couple really submitted: we re-make them "
             "to meet privacy law (GDPR). I can't tell from my data whether this particular one has been restated yet.")
INTL_LINE_RESTATED = ("This document is a restated version of a PDF a couple really submitted: we re-make documents for venues outside the US "
                      "to meet privacy law (GDPR).")
INTL_LINE_NOT_RESTATED = ("Pricing documents for venues outside the US are sometimes restated copies of a PDF a couple really submitted, re-made to "
                          "meet privacy law (GDPR). My data says this particular one has not been restated.")
INTL_NOTE = ("\nINTERNATIONAL PDFs: unless a pricing-document row in your data says restated true or false (then say exactly that), no field in the data says which international document has been restated (measured 12-12: 831 of the "
             "1,075 pricing documents on international venues, 77%, were re-made to meet privacy law (GDPR); the other 23% were not). ONLY when "
             "the couple asks about, or doubts, the source of the document of a venue whose state is \"International\", say plainly: the source "
             "is a real document a couple submitted; international documents are typically restated to meet privacy law; you cannot tell from "
             "your data whether this one has been. Do not say anything about the wording being kept or changed. Never say the venue's own or "
             "the couple's original file opens for an international venue. For a US venue say nothing about restating at all.")


def intl_in_scope(states):
    return any(str(s).strip().lower() == "international" for s in states or [])


def asks_about_document(text):
    """The couple QUESTIONS THE SOURCE of a document: a document word AND a doubt / source word in the same message ("is the pdf real",
    "where does this document come from"). A plain mention of a pdf or document ("what does the document say about catering") does not count."""
    t = text or ""
    return bool(_DOC_WORD.search(t) and _DOUBT_WORD.search(t))


def scope_venues(last_user, text, venues):
    """The venues this turn is ABOUT: those named in the couple's message or, failing that, in the reply (never every venue the chat ever
    showed). `venues` = [(name, state, vendor_id)] (the id may be missing); returns the matching tuples."""
    def hits(hay):
        h = " " + " ".join(_norm(hay)) + " "
        return [v for v in venues if v and v[0] and len(_norm(v[0])) and " " + " ".join(_norm(v[0])) + " " in h]
    return hits(last_user) or hits(text)


def scope_states(last_user, text, venues):
    """States of scope_venues."""
    return [v[1] for v in scope_venues(last_user, text, venues)]


def restated_for(evidence, vendor_ids):
    """True / False / None for THESE venues' documents only. A pricing-document row in this turn's tool results carries `restated` (a PDF-table
    field being added separately). A row counts only when the vendor it belongs to (the nearest enclosing object with a vendor_id) is one of
    `vendor_ids`. True when one of those rows says restated=true; False when those rows say so and none is true; None when no row for those
    venues carries the field (then nothing is claimed either way)."""
    import json as _json
    want = {str(v) for v in vendor_ids or [] if v}
    seen = []

    def walk(o, vid):
        if isinstance(o, dict):
            v2 = o.get("vendor_id") or o.get("Vendor_ID") or vid
            if "restated" in o and isinstance(o.get("restated"), (bool, int)) and v2:
                seen.append((str(v2), bool(o["restated"])))
            for v in o.values():
                walk(v, v2)
        elif isinstance(o, list):
            for x in o:
                walk(x, vid)
    for e in evidence or []:
        try:
            walk(_json.loads(e) if isinstance(e, str) else e, None)
        except Exception:
            continue
    mine = [r for v, r in seen if v in want]
    return _agree(mine)


def _agree(flags):
    """True when every flag says restated, False when none does, None when there is nothing to judge or the documents differ (mixed: we cannot say
    which one the couple means, so the hedged line stays)."""
    if not flags:
        return None
    return True if all(flags) else (False if not any(flags) else None)


def restated_from_rows(rows_by_vendor):
    """round 4 (the restated_flag patch, folded in): `rows_by_vendor` = [rows of ep93 for each international venue the reply is about]. A row counts
    when it has a PDF_Link and is not hidden (Show_PDF is not False), as xano.pdf_summary counts them. True / False only when EVERY counted row of
    EVERY venue carries the `restated` field and they all agree; a missing field on any counted row (ep93 does not return it yet), no counted row,
    or a mix gives None, and the hedged line stays."""
    flags = []
    for rows in rows_by_vendor or []:
        for r in rows or []:
            if not isinstance(r, dict) or not r.get("PDF_Link") or r.get("Show_PDF") is False:
                continue
            if not isinstance(r.get("restated"), bool):
                return None
            flags.append(r["restated"])
    return _agree(flags)


def add_intl_line(text, last_user, states, restated=None):
    """Deterministic: the couple questioned the source of a document AND the venue this turn is about (`states` = scope_states, not the whole
    chat) is International, and the reply does not already explain the restating -> add the line. `restated` is for THAT venue's document:
    True -> plainly a restated version; False -> plainly "not restated"; None (no field) -> the hedge. Never added for a US venue."""
    if not (intl_in_scope(states) and asks_about_document(last_user)):
        return text
    if re.search(r"privacy law|gdpr|restat", text or "", re.I):
        return text
    line = INTL_LINE_RESTATED if restated is True else (INTL_LINE_NOT_RESTATED if restated is False else INTL_LINE)
    t = re.sub(r"\bThat opens the venue'?s own uploaded PDF[^.]*\.\s*", "", text or "")
    return (t.rstrip() + "\n\n" + line) if t.strip() else line


# ------------------------------------------------------------------------------------------------ accuracy fixes
# 12-12 round 2: fix_estimated_not_included (a sentence rewriter) and fix_card_ranges (a range rewriter) were REMOVED. Both kept passing the builder's
# cases and failing a reviewer's fresh ones. Their replacements live in core_v2e: drop_false_not_included (drops a sentence, never rewrites) and
# card_range_mismatches (logs, changes nothing).
def _k(n, suf):
    v = float(n.replace(",", ""))
    return v * 1000 if (suf or "").lower() == "k" else v


def budget_position(budget, minimalist, average, luxury):
    """Where a budget sits against the three tiers, as exact words the model must use (12-10 turn 7820: "$10,000 only covers the leanest tier"
    when the leanest tier was $10,208)."""
    try:
        b, lo, av, lu = int(budget), int(minimalist), int(average), int(luxury)
    except (TypeError, ValueError):
        return ""
    if b <= 0:
        return ""
    m = lambda n: "${:,}".format(n)
    if b < lo:
        return "The budget of %s is %s below the minimalist tier (%s): it does not cover even that." % (m(b), m(lo - b), m(lo))
    if b < av:
        return "The budget of %s covers the minimalist tier (%s) but is %s short of the average (%s)." % (m(b), m(lo), m(av - b), m(av))
    if b < lu:
        return "The budget of %s covers the average tier (%s) but is %s short of the luxury tier (%s)." % (m(b), m(av), m(lu - b), m(lu))
    return "The budget of %s covers the luxury tier (%s)." % (m(b), m(lu))


# 12-12 round 3: fix_budget_tier (a sentence REWRITER) was deleted; core_v2f.drop_false_tier_claim only drops a false sentence.


# ------------------------------------------------------------------------------------------------ chip vs typed (telemetry)
ENTRY = contextvars.ContextVar("rec_entry", default=None)
_ENTRY_OK = re.compile(r"^[a-z_]{1,24}$")


def set_entry(entry, chip_idx=-1, chip_id=""):
    """Remember how this question was entered (from the request body); returns the contextvar token."""
    e = str(entry or "").strip().lower()
    cid = str(chip_id or "").strip()
    return ENTRY.set({"entry": e if _ENTRY_OK.match(e) else "", "chip_idx": int(chip_idx) if isinstance(chip_idx, int) and 0 <= chip_idx < 20 else -1,
                      "chip_id": cid if re.match(r"^[a-z]{1,8}(?::[a-z_]{1,20})?$", cid) else ""})


def entry_props():
    """Mixpanel props for the existing rec_server_request event: entry ("chip" | "typed" | the page's other source id), chip_idx, chip_id, vw."""
    e = ENTRY.get() or {}
    out = {"entry": e.get("entry") or "", "vw": WIDTH.get() or ""}
    if e.get("entry") == "chip":
        out.update(chip_idx=e.get("chip_idx", -1), chip_id=e.get("chip_id") or "")
    return out


def estimated_lines_in(evidence):
    """Every line name a tool result of this request says is a market ESTIMATE inside a total (estimate.estimated_lines)."""
    import json as _json
    found = []

    def walk(o):
        if isinstance(o, dict):
            for k, v in o.items():
                if k == "estimated_lines" and isinstance(v, list):
                    for x in v:
                        if isinstance(x, str) and x not in found:
                            found.append(x)
                else:
                    walk(v)
        elif isinstance(o, list):
            for x in o:
                walk(x)
    for e in evidence or []:
        try:
            walk(_json.loads(e) if isinstance(e, str) else e)
        except Exception:
            continue
    return found


# ------------------------------------------------------------------------------------------------ the fast name lookup ends with a question too
_LOOKUP_PHRASE = [(re.compile(r"^Cost breakdown for ", re.I), "the cost breakdown"),
                  (re.compile(r"^Similar venues near ", re.I), "similar venues nearby"),
                  (re.compile(r"^(?:Is .* a good fit for us\?|Does .* fit our .*\?|Does .* fit our budget\?)$", re.I), "a fit check"),
                  (re.compile(r"^Compare .* with my saved venues$", re.I), "a comparison with your saved venues")]


def lookup_close(text, chips, best=False):
    """A venue found by name ends with the question its chips answer ("Want the cost breakdown, or similar venues nearby?"), and only chips
    that answer it stay. A "best" match (other close names offered) ends with "Which one did you mean?" and the names as chips."""
    t = (text or "").rstrip()
    if t.endswith("?"):
        return text, chips
    if best:
        return t + " Which one did you mean?", chips
    keep, phrases = [], []
    for c in chips or []:
        for rx, ph in _LOOKUP_PHRASE:
            if rx.search(str(c)) and ph not in phrases:
                keep.append(c)
                phrases.append(ph)
                break
    keep, phrases = keep[:3], phrases[:3]
    if not keep:
        return text, chips
    q = "Want %s?" % (phrases[0] if len(phrases) == 1 else ", ".join(phrases[:-1]) + (", or " if len(phrases) > 2 else " or ") + phrases[-1])
    return t + " " + q, keep


_CAVEAT = re.compile(r"\d|\$|\b(?:estimate[ds]?|not included|excluded|unless|except|depends?|varies|vary|confirm|verify|may|might|typically|"
                     r"usually|roughly|about|approximately|before tax|peak|off-peak|minimum)\b", re.I)


# round 4: a refusal is dropped only when it is the SHORT bare refusal ("I can't give exact prices.", "I can't give cost numbers here."), nine words or
# fewer and carrying no figure or caveat. "I can't price a Sunday because our sheets list Saturday prices only" is true and useful and stays.
def _is_bare_refusal(sentence):
    return len(re.findall(r"[A-Za-z']+", sentence or "")) <= 9


def _carries_fact(sentence):
    """A sentence with a number or a caveat is never dropped as a "refusal" (12-12 QA: apply_text_v2 deleted any sentence matching _REFUSAL)."""
    return bool(_CAVEAT.search(sentence or ""))


def apply_text_v2(text):
    """upsell.apply_text for REC_CORE_V2 (found 12-12 on the held3 re-run): the original joined everything into ONE line (undoing the
    paragraph rule) and appended the Forever nudge AFTER the closing question (so the reply no longer ended with the question its chips
    answer). Same refusal drop and same nudge, kept in paragraphs, the nudge placed before the closing question."""
    import core_v2f
    import upsell
    pars, pars_all = [], []
    for par in re.split(r"\n\s*\n", (text or "").strip()):
        parts = _sentences(par)                           # never cuts at "St." / "Mt." / "a.m."
        kept = [p for p in parts if p and not (upsell._REFUSAL.search(p) and _is_bare_refusal(p) and not _carries_fact(p))]
        if kept:
            pars.append(" ".join(kept))
        if parts:
            pars_all.append(" ".join(parts))
    out = "\n\n".join(pars) or (text or "").strip()
    if core_v2f.guard(text, out)[1]:                      # round 3: the refusal drop is a phrase match; the final guard says when it hurt the reply
        pars, out = pars_all, "\n\n".join(pars_all) or (text or "").strip()
    if upsell._HAS_NUDGE.search(out):
        return core_v2f.upsell_after_answer(out)
    # round 4: the Forever line goes before the closing question (and before whatever short sentence follows it), never last. With no question it goes
    # before the last sentence; a one-sentence reply keeps no nudge line (the upsell card still draws), because the line would have to open or end it.
    body, q = core_v2f.split_closing(out)
    if q and body.strip():
        return core_v2f.upsell_after_answer(body.rstrip() + "\n\n" + upsell.NUDGE + "\n\n" + q)
    ss = [x for x in _sentences(out.replace("\n", " ")) if x.strip()]
    if len(ss) < 2:
        return out
    return core_v2f.upsell_after_answer((out + "\n\n" + upsell.NUDGE).strip())
