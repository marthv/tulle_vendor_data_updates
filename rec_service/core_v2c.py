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
    if s.isdigit():
        return "phone" if int(s) < 768 else "desktop"
    return ""


WIDTH_NOTES = {
    "phone": ("\nSCREEN: PHONE (narrow). Keep it short: the first sentence is the figure or the answer; about 60 words for a fact or "
              "a what-if, up to about 90 for a planning question; paragraphs of one to three sentences; no table, no more than three "
              "list lines."),
    "desktop": ("\nSCREEN: DESKTOP (wide). The couple has room: you may be fuller than on a phone, up to about 150 words for a planning, "
                "budget or compare question, paragraphs of up to four sentences, and up to five short list lines for a breakdown. "
                "Still answer in the first sentence, still no markdown table, and add nothing that does not answer them."),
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


# ---- what each kind of closing question accepts as an answer (12-12 fix round: QA planted 13 wrong chips, 5 were caught)
_UNSURE = re.compile(r"^(?:i'?m |we'?re |i am |we are )?(?:not sure(?: yet)?|no idea|(?:i |we )?don'?t know(?: yet)?|unsure|undecided|flexible|"
                     r"not decided(?: yet)?|no preference|either(?: is fine| works)?|not yet|still deciding)\W*$", re.I)
_YES = re.compile(r"^(?:yes|yeah|yep|sure|ok(?:ay)?|please|go ahead|do it|absolutely|definitely)\b", re.I)
_NO = re.compile(r"^(?:no|nope|not now|not yet|maybe later|skip|no thanks|not really|later)\b", re.I)
_NUM_LEAD = r"(?:about|around|roughly|approximately|approx\.?|~|under|over|up to|less than|more than|at least|at most|between|maybe|just|only)\s+"
_GUEST_CHIP = re.compile(r"^(?:%s)?\d{2,4}(?:\s*(?:-|\u2013|to|or)\s*\d{2,4})?\s*(?:guests?|people|or so|ish|\+|or fewer|or more|or less)?\W*$" % _NUM_LEAD, re.I)
_AMOUNT = r"(?:\$\s?\d[\d,]*(?:\.\d+)?\s?[kKmM]?|\d{2,3}\s?[kK])"
_BUDGET_CHIP = re.compile(r"^(?:%s)?%s(?:\s*(?:-|\u2013|to|or)\s*%s?\d[\d,]*(?:\.\d+)?\s?[kKmM]?)?\s*(?:total|budget|max|maximum|or less|or so|or more|ish)?\W*$"
                          % (_NUM_LEAD, _AMOUNT, r"\$?\s?"), re.I)
_MONTH_WORDS = {"jan", "january", "feb", "february", "mar", "march", "apr", "april", "may", "jun", "june", "jul", "july", "aug", "august",
                "sep", "sept", "september", "oct", "october", "nov", "november", "dec", "december"}
_SEASON_WORDS = {"spring", "summer", "fall", "autumn", "winter"}
_DATE_FILLER = {"early", "late", "mid", "or", "and", "in", "of", "the", "next", "this", "year", "weekday", "weekend", "weekends", "saturday",
                "sunday", "friday", "off-peak", "peak", "off", "season", "shoulder", "any", "anytime", "time", "around", "about", "to", "through"}
_AREA_LEAD = re.compile(r"^(?:near|around|in|close to|closer to|outside|by|anywhere in|within [\w\- ]{1,20}? of)\s+(.+)$", re.I)
_AREA_BAD = re.compile(r"\b(?:cost|costs|price|prices|pricing|breakdown|budget|compare|venues?|total|estimate|pdf|guests?|decor|rates?|market)\b|[$\d]", re.I)
_CHIP_LEAD = set("""compare show cost breakdown yes no open try similar venues venue see what which how is does the a an near around in for with and or
me my these them tell find start get give more about can let please sure ok okay any all other another different guest guests count cheaper
lowest month budget price pricing prices estimate total pdf side by vs versus nearby fit good our us we do then also want would like""".split())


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
    ws = re.findall(r"[a-z]+(?:-[a-z]+)?|\d{4}", c.lower())
    if not ws:
        return False
    known = False
    for w in ws:
        if w in _MONTH_WORDS or w in _SEASON_WORDS or re.fullmatch(r"20\d\d", w) or w == "weekend" or w == "weekends":
            known = True
        elif w not in _DATE_FILLER:
            return False
    return known


def _guess_options(q):
    """The alternatives inside an "A or B?" question, as word sets."""
    core = re.sub(r"^(?:want|would you like|do you want|should i|shall i|do you prefer|would you rather|which|what)\b[^,]*?\b(?:to|:)?\s*", "", q.strip(" ?"), flags=re.I)
    return [x for x in (_words(p) - _GENERIC for p in re.split(r"\s+or\s+|,\s*", core)) if x]


def answers_question(chip, q, kind=None, options=(), loose=False, text=""):
    """Deterministic check that a chip is a natural short answer to the closing question `q`. Used to DROP chips, never to write a reply.
    guests: a head count (or "Not sure yet") - nothing else. budget: an amount. date: a month / season / year, only date words.
    area: one of `options`, "Near <Place>" / "In <Place>" / "Anywhere in <State>" with a capitalised place and no price words, or not sure.
    yesno: a yes-style answer, or a chip that repeats what was offered; a bare "No" is dropped (it would dead-end).
    choice: a chip that picks one of the alternatives. open: shares content words with the question. In yesno / choice / open a venue
    named in the chip must be named in the reply (`text`)."""
    c = " ".join(str(chip or "").split())
    if not c or len(c) > 70:
        return False
    k = kind or question_kind(q)
    if k == "guests":
        return bool(_GUEST_CHIP.match(c) or _UNSURE.match(c))
    if k == "budget":
        return bool(_BUDGET_CHIP.match(c) or _UNSURE.match(c))
    if k == "date":
        return bool(_date_chip(c) or _UNSURE.match(c))
    if k == "area":
        if c.lower() in {str(o).lower() for o in options} or _UNSURE.match(c) or re.match(r"^anywhere(?: is fine| works)?$", c, re.I):
            return True
        if re.fullmatch(r"[A-Z][a-z]+(?: [A-Z][a-z]+){0,2}", c) and not _AREA_BAD.search(c) and c.split()[0].lower() not in _CHIP_LEAD:
            return True                                             # a bare place: "Texas", "New Jersey"
        m = _AREA_LEAD.match(c)
        return bool(m and not _AREA_BAD.search(m.group(1)) and re.search(r"\b[A-Z][a-z]", m.group(1)))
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
    cw, qw = _words(c), _words(q)
    if not cw:
        return False
    shared = cw & qw
    return len(shared) >= 2 or (len(shared) >= 1 and (loose or len(shared) == len(cw) or not (cw - shared - _GENERIC)))


GENERATED = {
    "guests": ["About 100", "Around 150", "Not sure yet"],
    "budget": ["Around $30,000", "Around $50,000", "Not sure yet"],
    "date": ["Spring or summer", "Fall or winter", "Not sure yet"],
}


def _step_covered(chip, covered):
    """True when a chip repeats something this reply already shows (covered = set of words: "compare", "cost"...)."""
    cw = _words(chip)
    return bool(cw & set(covered or ())) and ("compare" in cw and "compare" in covered or "cost" in cw and "cost" in covered and "wedding" in cw)


def chips_for_question(text, chips, *, steps=(), history=(), profile_guests=0, area_labels=(), covered=(), cap=3, known=()):
    """The chips under a reply, derived from its closing question.
    - No closing question: the chips are returned as they came (V2 already dropped them when no step exists).
    - Otherwise every chip must answer that question (answers_question); chips the chat already offered or that repeat a step already taken
      (covered) are dropped; the server step's own chip comes first when it answers the question; a question of a known kind (guests,
      budget, date, area) that has no valid chip gets the generated answers; a yes/no question with no valid chip gets one "Yes, please".
    Returns (chips, ids) where ids[i] says where chips[i] came from: "step:<id>", "answer:<kind>", "model", "yes"."""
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
        if answers_question(c, q, kind, area_labels, text=text + " " + " ".join(str(k) for k in known or [])):
            add(c, i)
    if kind == "guests" and profile_guests:
        out, ids = [], []                                      # the guest count is already known: nothing to ask
    if not out and kind in GENERATED and not (kind == "guests" and profile_guests):
        for c in GENERATED[kind]:
            add(c, "answer:" + kind)
    if not out and kind == "area" and area_labels:
        for c in list(area_labels)[:3]:
            add(c, "answer:area")
        add("Anywhere is fine", "answer:area")
    if not out and kind == "yesno":
        add("Yes, please", "yes")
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
# 12-12 fix round: the first detector fired on ordinary venue questions ("Where can I find a barn venue near Austin?", "I'm confused about the
# service charge"). Now: every pattern names the SITE (or an account / access problem on it), and the loose ones ("I'm lost", "how does this
# work") only count when the message is short and has no venue / price words.
_VENUE_WORDS = re.compile(r"\b(?:venues?|caterers?|catering|photograph\w*|florists?|djs?|bands?|vendors?|guests?|budget|service charge|food minimum|"
                         r"per head|a head|price|prices|pricing|cost|costs|deposit|quote|tier|package|rental|ceremony|reception|barn|garden|ballroom)\b|\$\s?\d", re.I)
_SITE_OBJECTS = (r"(?:my |the |our )?(?:saved(?: venues| list)?|favou?rites?|my wedding|budget tracker|cost (?:research|tools?)|compare (?:tool|page)|"
                 r"plans? page|plans|pricing pdfs?|pdfs?|profile|account|settings|membership|receipt|invoice|share (?:page|button)|filters?|search bar|"
                 r"menu|tour|assistant|contact|support|login|log ?in|sign ?in|password)")
_SITE_HELP = re.compile("|".join([
    r"\bhow (?:do|can|should|would) (?:i|we) (?:use|navigate|get started (?:with|on)) (?:this|the|your)\s*(?:site|website|app|tool|platform|assistant|page|tulle|thing)?\s*[?.!]*$",
    r"\bhow (?:do|can|should|would) (?:i|we) (?:use|navigate|get started (?:with|on)) (?:this|the|your) (?:site|website|app|platform|assistant|tulle)\b",
    r"\bhow (?:do|can|should) (?:i|we) use tulle\b",
    r"\bhow does (?:tulle|this (?:site|website|app|platform|tool|assistant)|the (?:site|website|app|platform|assistant)) work\b",
    r"^\W*how (?:does|do) (?:this|it) work\W*$",
    r"\bwhat (?:is|does) tulle(?: do| together)?\b|\bwhat (?:can|does) (?:this|the) (?:site|website|app|platform|assistant) do\b",
    r"\b(?:don'?t|do not|dont) (?:know|understand) how to use (?:this|the|your)?\s*(?:site|website|app|tool|platform|assistant|tulle)\b",
    r"\b(?:lost|confused|stuck) (?:on|with|in|using) (?:the|this|your) (?:site|website|app|platform|page|tulle)\b",
    r"\bwhere (?:do|can|would|should) (?:i|we) (?:find|see|get to|access|click|open|go to|go for)\b[^?.!]{0,40}?\b" + _SITE_OBJECTS + r"\b",
    r"\bwhere(?:'s| is| are) (?:the|my|our)\s+" + _SITE_OBJECTS + r"\b",
    r"\b(?:i|we) (?:just |recently )?(?:paid|upgraded|purchased|bought|subscribed)\b[^.?!]{0,60}\b(?:still|but|yet)\b[^.?!]{0,40}\b(?:locked|unlock|no access|can'?t (?:see|open|view|access)|not (?:see|working)|asks? (?:me )?to (?:pay|upgrade)|free (?:plan|account))",
    r"\bstill (?:locked|shows? [^.?!]{0,20}unlock|asks? (?:me )?to (?:pay|upgrade)|says? (?:i|we) (?:have no|need))\b",
    r"\b(?:can'?t|cannot|unable to|won'?t let me|not able to) (?:log ?in|sign ?in|log ?out|open (?:the |a |my |any )?(?:pdf|document)|access (?:my )?(?:account|pdf|plan|membership)|see my (?:saved|plan|membership|account|receipt))",
    r"\b(?:site|website|page|app|assistant|chat) (?:is |isn'?t |not |keeps |won'?t )?(?:broken|not working|won'?t load|frozen|crash\w*|glitch\w*|down)\b",
    r"\b(?:cancel|refund|reset|change|update|delete)\b[^.?!]{0,20}\b(?:my|our) (?:tulle |tulle together )?(?:plan|account|subscription|membership|password|payment)\b",
    r"\b(?:billing|receipt|invoice)\b[^.?!]{0,30}\b(?:tulle|my (?:plan|membership|subscription|purchase))\b",
    r"\bhow (?:do|can) (?:i|we) (?:contact|reach|talk to|email|get in touch with) (?:the |a )?(?:tulle|team|support|someone|human|person)\b",
    r"\b(?:talk|speak) to (?:a |the |someone|your )(?:human|person|team|support|tulle)\b",
]), re.I)
_SITE_LOOSE = re.compile(r"^\W*(?:(?:i'?m|im|i am|we'?re|were|we are)\s+(?:so |really |totally |a bit |a little )?(?:lost|confused|stuck)|"
                         r"(?:i|we) (?:don'?t|do not|dont) (?:get|understand) (?:this|it|how this works)|help(?: me)?|i need help)\b[^?]{0,40}$", re.I)


def is_site_help(text):
    """True only for a question about USING the site or a problem with the site, an account or a payment on it. A venue or price question never
    counts, and the loose forms ("I'm lost", "help") count only when short and free of venue / price words."""
    t = " ".join(str(text or "").split())
    if not t:
        return False
    if _SITE_HELP.search(t):
        if re.search(r"\bwhere (?:do|can|would|should) (?:i|we) (?:find|see|get to|access|click|open|go to|go for)\b", t, re.I) and \
                re.search(r"\b(?:near|around|within|under|over|\d{2,4} guests?)\b", t, re.I):
            return False                                                  # a search ("... near Austin for 100 guests"), not a menu question
        return True
    if _SITE_LOOSE.search(t) and len(t.split()) <= 9 and not _VENUE_WORDS.search(t):
        return True
    return False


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


def site_help_note(configured=""):
    return ("\nSITE HELP: the couple is asking how to use the site or has a problem with it. This is not a venue search. Do NOT steer them to "
            "the AI Assistant or to a search; vendor_ids [] and no cards. Be as helpful as you can about the site in plain steps: %s "
            "If it is about paying or access, say what to try first (refresh the page, sign out and back in) and that you cannot see their "
            "account. Say that they can reach the Tulle team through %s (that exact route; do not mention any other contact route, email "
            "address or the thumbs-down box). End with exactly this question and no other: \"%s\""
            % (SITE_FACTS, contact_route(configured), SITE_QUESTION))


_CONTACT_STRAY = re.compile(r"thumbs?[- ]?(?:up|down)|thumb|[\w.+-]+@[\w-]+\.[\w.]+", re.I)


def finish_site_help(text, configured=""):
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
        sents = [x for x in sents if not _CONTACT_STRAY.search(x) or (configured and configured.lower() in x.lower())]
        if sents:
            keep.append(" ".join(sents))
    t = "\n\n".join(keep)
    if route.lower() not in t.lower():
        t = (t + "\n\n" if t else "") + contact_sentence(configured)
    return t + "\n\n" + SITE_QUESTION


# ------------------------------------------------------------------------------------------------ international PDFs
_PDF_DOUBT = re.compile(r"\b(?:source|original|actual|real|fake|genuine|authentic|trust|verify|proof|prove|translated?|translation|"
                        r"ai summary|summar|made up|where (?:did|does) (?:this|the|that) (?:come|data|price|number))\b.{0,80}|\b(?:pdf|document)\b", re.I)
INTL_LINE = ("Pricing documents for venues outside the US are typically restated copies of a PDF a couple really submitted: we re-make them "
             "to meet privacy law (GDPR). I can't tell from my data whether this particular one has been restated yet.")
INTL_LINE_RESTATED = ("This document is a restated version of a PDF a couple really submitted: we re-make documents for venues outside the US "
                      "to meet privacy law (GDPR).")
INTL_NOTE = ("\nINTERNATIONAL PDFs: no field in the data says which international document has been restated (measured 12-12: 831 of the "
             "1,075 pricing documents on international venues, 77%, were re-made to meet privacy law (GDPR); the other 23% were not). ONLY when "
             "the couple asks about, or doubts, the source of the document of a venue whose state is \"International\", say plainly: the source "
             "is a real document a couple submitted; international documents are typically restated to meet privacy law; you cannot tell from "
             "your data whether this one has been. Do not say anything about the wording being kept or changed. Never say the venue's own or "
             "the couple's original file opens for an international venue. For a US venue say nothing about restating at all.")


def intl_in_scope(states):
    return any(str(s).strip().lower() == "international" for s in states or [])


def asks_about_document(text):
    return bool(_PDF_DOUBT.search(text or ""))


def scope_states(last_user, text, venues):
    """States of the venues this turn is ABOUT: those named in the couple's message or, failing that, in the reply (never every venue the chat
    ever showed). `venues` = [(name, state)]."""
    def hits(hay):
        h = " " + " ".join(_norm(hay)) + " "
        return [st for nm, st in venues if nm and len(_norm(nm)) and " " + " ".join(_norm(nm)) + " " in h]
    got = hits(last_user)
    return got or hits(text)


def restated_in(evidence):
    """True / False / None: a pricing-document row in this turn's tool results carries `restated` (a PDF-table field being added separately).
    True when any carries restated=true, False when rows carry it and none is true, None when no row has the field (nothing breaks)."""
    import json as _json
    seen = []

    def walk(o):
        if isinstance(o, dict):
            if "restated" in o and isinstance(o.get("restated"), (bool, int)):
                seen.append(bool(o["restated"]))
            for v in o.values():
                walk(v)
        elif isinstance(o, list):
            for x in o:
                walk(x)
    for e in evidence or []:
        try:
            walk(_json.loads(e) if isinstance(e, str) else e)
        except Exception:
            continue
    return None if not seen else any(seen)


def add_intl_line(text, last_user, states, restated=None):
    """Deterministic: the couple asked about a document or its source AND the venue this turn is about (`states` = scope_states, not the whole
    chat) is International, and the reply does not already explain the restating -> add the line. `restated` True (a document row says so)
    -> says plainly this document is a restated version required by privacy law; otherwise the hedge. Never added for a US venue."""
    if not (intl_in_scope(states) and asks_about_document(last_user)):
        return text
    if re.search(r"privacy law|gdpr|restat", text or "", re.I):
        return text
    line = INTL_LINE_RESTATED if restated else INTL_LINE
    t = re.sub(r"\bThat opens the venue'?s own uploaded PDF[^.]*\.\s*", "", text or "")
    return (t.rstrip() + "\n\n" + line) if t.strip() else line


# ------------------------------------------------------------------------------------------------ accuracy fixes
_ESTIMATE_KEY = {"ceremony on site": "ceremony", "ceremony": "ceremony", "rental fee": "rental", "food and drink": "food and drink",
                 "service charge": "service charge", "gratuity": "gratuity"}


_TAIL = r"(?:\s+(?:in|from|of|on)\s+(?:the|this|that|your)\s+(?:total|figure|estimate|number|price))?"
_NEG = (r"(?:not|isn'?t|aren'?t|wasn'?t|weren'?t|never)\s+(?:been\s+)?(?:(?:included|counted)%s|part of the (?:total|figure|estimate|number|price)|"
        r"in (?:the|this|that|your) (?:total|figure|estimate|number|price))"
        r"|(?:is|are|was)?\s*(?:excluded|left out)%s|(?:left|leaves?)\s+(?:it|that|them|this)\s+out%s|"
        r"(?:excludes?|doesn'?t include|does not include|leaves? out)\s+(?:it|that|them|this)%s" % (_TAIL, _TAIL, _TAIL, _TAIL))


def _fix_sentence(sent, key):
    k = re.escape(key)
    if not re.search(r"\b%s\b" % k, sent, re.I) or re.search(r"market estimate|estimated|an estimate", sent, re.I):
        return sent                                              # not about this line, or it already says it is an estimate
    end = re.search(r"[.!?]+\s*$", sent)
    body, tail = (sent[:end.start()], sent[end.start():]) if end else (sent, "")
    # A whole sentence that is only "<the key> isn't included in this total" -> a statement that is true.
    m = re.fullmatch(r"\s*(?:the |a |any |your |its |their )?(%s)(?: (?:fee|line|cost|charge|amount|price))?\s*(?:(?:is|are|was)\s*)?(?:%s)\s*" % (k, _NEG), body, re.I)
    if m:
        return "The total includes a market estimate for the %s%s" % (key, tail or ".")
    pats = [
        r"(\b%s\b[^.;!?()\n]{0,50}?)(?:,\s*|\s+)so\s+(?:it\s+is\s+|it'?s\s+|that\s+is\s+)?(?:%s)" % (k, _NEG),
        r"(\b%s\b[^.;!?()\n]{0,50}?)(?:,\s*|\s+)(?:is\s+|are\s+)?(?:%s)" % (k, _NEG),
    ]
    out = sent
    for pat in pats:
        out = re.sub(pat, r"\1, so the total uses a market estimate for it", out, flags=re.I)
    return out


def fix_estimated_not_included(text, estimated_lines):
    """12-10 turn 7522: "ceremony fee not listed so not included" while the total DID include a market estimate for the ceremony. A clause that
    says an estimated line is "not included" / "left out" / "excluded" becomes "...so the total uses a market estimate for it"; a sentence
    that is only "<line> isn't included in this total" becomes "The total includes a market estimate for the <line>."."""
    t = text or ""
    keys = []
    for line in estimated_lines or []:
        key = _ESTIMATE_KEY.get(str(line).strip().lower(), str(line).strip().lower())
        if key and key not in keys:
            keys.append(key)
    if not keys:
        return t
    parts = re.split(r"(?<=[.!?])(\s+)", t)                   # sentences, keeping the exact whitespace between them
    for i in range(0, len(parts), 2):
        for key in keys:
            parts[i] = _fix_sentence(parts[i], key)
    return "".join(parts)


_RANGE = re.compile(r"\$\s?(\d[\d,]*)\s?([kK]?)\s?(?:-|\u2013|to)\s?\$?\s?(\d[\d,]*)([kK]?)")


def _k(n, suf):
    v = float(n.replace(",", ""))
    return v * 1000 if (suf or "").lower() == "k" else v


_OWN_LABEL = re.compile(r"\b(?:rental|rent|band|venue (?:fee|rental)|site fee|room fee|venue)\b", re.I)
_OTHER_LABEL = re.compile(r"\b(?:food|f&b|catering|menu|ceremony|per[- ]?(?:head|person|guest)|a head|each|service|gratuity|tax|bar|drinks?|alcohol|"
                          r"minimum|deposit|tip|fee for|cake|flowers?|photo|dj|band leader|parking|cleaning|security|insurance|overtime|setup|set-up)\b", re.I)


def fix_card_ranges(reason, est):
    """12-10 turn 6349: a card reason said "$5K-$7K" while the card's own band was $6K-$7K. A dollar range is replaced by the band's numbers only
    when ITS OWN label is the rental / band (the words just before it, in the same clause, or "rental" straight after it) and nothing about
    food, a ceremony fee, a per-head price, a service charge, tax, a minimum or a deposit sits next to it. Anything else is left exactly
    as written (12-12 QA: the first version rewrote a food minimum to the rental band). Spacing is never touched."""
    if not isinstance(est, dict) or not est.get("low") or not est.get("high") or not reason:
        return reason
    lo, hi = int(est["low"]), int(est["high"])
    fmt = lambda v: "$%dK" % (v // 1000) if v % 1000 == 0 and v >= 1000 else "${:,}".format(v)

    def sub(m):
        a, b = _k(m.group(1), m.group(2)), _k(m.group(3), m.group(4) or m.group(2))
        if (round(a / 1000), round(b / 1000)) == (round(lo / 1000), round(hi / 1000)):
            return m.group(0)                                    # already the card's band (to the nearest $1K)
        before = reason[:m.start()]
        clause = re.split(r"[;:.\n]|,\s|\s[-\u2013\u2014]\s|\b(?:and|but|plus)\b", before)[-1][-45:]
        after = reason[m.end():m.end() + 28]
        after_clause = re.split(r"[;:.\n,]", after)[0]
        if re.match(r"\s*(?:a (?:head|person|guest|plate|pp)|per[- ]?(?:head|person|guest|plate)|/|each|pp\b|%)", after_clause, re.I) or "%" in reason[m.end():m.end() + 2]:
            return m.group(0)                                    # a per-head price or a percentage
        own = bool(_OWN_LABEL.search(clause)) or bool(re.match(r"\s*(?:for |on )?(?:the |a )?(?:venue )?(?:rental|band)\b", after_clause, re.I))
        if not own or _OTHER_LABEL.search(clause) or _OTHER_LABEL.search(after_clause):
            return m.group(0)
        return "%s-%s" % (fmt(lo), fmt(hi))
    return _RANGE.sub(sub, reason)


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


_TIER_WORDS = r"(?:leanest|minimalist|minimum|lowest|cheapest|bare[- ]bones|basic)"
_COVERS = r"(?:covers?|fits?|works? for|is enough for|affords?|gets? you|buys?|pays? for|only covers?)"


def fix_budget_tier(text, position):
    """When the facts say the budget is BELOW the minimalist tier, any sentence claiming the budget covers the leanest/minimalist tier - with or
    without the word "budget" ("so your $10,000 only covers the leanest tier") - is replaced by the exact position sentence. Whitespace around
    the sentence is kept (the first version glued "date).The budget ...")."""
    if not position or "does not cover even that" not in position:
        return text
    m = re.search(r"\$\s?[\d,]+", position)
    amount = re.escape(m.group(0).replace(" ", "")) if m else r"\$[\d,]+"
    kk = ""
    if m:
        n = int(re.sub(r"[^\d]", "", m.group(0)) or 0)
        if n and n % 1000 == 0:
            kk = r"|\$%dk" % (n // 1000)
    subj = r"(?:\bbudget\b|%s%s)" % (amount, kk)
    pat = re.compile(r"([^.!?\n]*?%s[^.!?\n]*?\b%s\b[^.!?\n]*?\b%s\b[^.!?\n]*?(?:[.!?]|(?=\n|$)))" % (subj, _COVERS, _TIER_WORDS), re.I)
    out, last = [], 0
    for mm in pat.finditer(text or ""):
        st = mm.start()
        lead = (text or "")[st:st + len(mm.group(1)) - len(mm.group(1).lstrip())]
        out.append((text or "")[last:st] + lead + position)
        last = mm.end()
    out.append((text or "")[last:])
    res = "".join(out)
    return re.sub(r"([.!?)])(?=[A-Z])", r"\1 ", res) if res != text else res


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


def _carries_fact(sentence):
    """A sentence with a number or a caveat is never dropped as a "refusal" (12-12 QA: apply_text_v2 deleted any sentence matching _REFUSAL)."""
    return bool(_CAVEAT.search(sentence or ""))


def apply_text_v2(text):
    """upsell.apply_text for REC_CORE_V2 (found 12-12 on the held3 re-run): the original joined everything into ONE line (undoing the
    paragraph rule) and appended the Forever nudge AFTER the closing question (so the reply no longer ended with the question its chips
    answer). Same refusal drop and same nudge, kept in paragraphs, the nudge placed before the closing question."""
    import upsell
    pars = []
    for par in re.split(r"\n\s*\n", (text or "").strip()):
        parts = _sentences(par)                           # never cuts at "St." / "Mt." / "a.m."
        kept = [p for p in parts if p and not (upsell._REFUSAL.search(p) and not _carries_fact(p))]
        if kept:
            pars.append(" ".join(kept))
    out = "\n\n".join(pars) or (text or "").strip()
    if upsell._HAS_NUDGE.search(out):
        return out
    if pars and pars[-1].rstrip().endswith("?"):
        q = pars[-1]
        m = re.search(r"^(.*?[.!?])\s+([^.!?]*\?)$", q, re.S)
        if m:
            pars[-1:] = [m.group(1) + " " + upsell.NUDGE, m.group(2)]
        else:
            pars[-1:] = [upsell.NUDGE, q]
        return "\n\n".join(pars)
    return (out + "\n\n" + upsell.NUDGE).strip()
