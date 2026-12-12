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


def _sentences(par):
    return [s for s in _SENT_SPLIT.split(par.strip()) if s]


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
        out.extend(" ".join(ss[i:i + size]) for i in range(0, len(ss), size))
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
_QRE = re.compile(r"([^.!?\n]{3,260}\?)\s*$")


def closing_question(text):
    """The last sentence of a reply when it is a question, else ''."""
    m = _QRE.search((text or "").rstrip())
    return m.group(1).strip() if m else ""


_GUESTS_Q = re.compile(r"\b(?:how many (?:guests|people)|guest count|number of guests|headcount|how big (?:is|will)|guests? (?:are you|do you|will you))\b", re.I)
_BUDGET_Q = re.compile(r"\b(?:what(?:'s| is) your (?:total )?budget|how much (?:are you|do you|would you) .{0,25}(?:spend|budget)|budget (?:in mind|range))\b", re.I)
_AREA_Q = re.compile(r"\b(?:which (?:city|area|town)|which part of (?:the|your) (?:state|country|city|area|region)|what (?:city|area)|where (?:in|do you|would you)|close to|near (?:a|which|what))\b", re.I)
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


_NOTSURE = re.compile(r"\b(?:not sure|no idea|don'?t know|unsure|undecided|flexible|any(?:where| number)?|either|no preference|not yet)\b", re.I)
_YES = re.compile(r"^(?:yes|yeah|yep|sure|ok(?:ay)?|please|go ahead|do it|absolutely|definitely)\b", re.I)
_NO = re.compile(r"^(?:no|nope|not now|not yet|maybe later|skip|no thanks|not really|later)\b", re.I)
_MONTHS = re.compile(r"\b(?:jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)[a-z]*\b|\b(?:spring|summer|fall|autumn|winter|weekend|20\d\d)\b", re.I)


def answers_question(chip, q, kind=None, options=(), loose=False):
    """Deterministic check that a chip is a natural short answer to the closing question `q`. Used to DROP chips, never to write a reply.
    guests: a number or not-sure. budget: a figure or not-sure. date: a month/season or not-sure. area: one of `options` (area labels), a
    near/anywhere phrase or not-sure. yesno/choice/open: yes/no words, or enough shared content words with the question (at least 2, or
    1 when it is ALL the chip's content words; `loose` (the server's own step chips) accepts 1)."""
    c = " ".join(str(chip or "").split())
    if not c or len(c) > 70:
        return False
    k = kind or question_kind(q)
    if k == "guests":
        return bool(re.search(r"\b\d{2,4}\b", c) or _NOTSURE.search(c))
    if k == "budget":
        return bool(re.search(r"\$\s?\d|\b\d{2,3}\s?k\b|\b\d{4,7}\b", c, re.I) or _NOTSURE.search(c))
    if k == "date":
        return bool(_MONTHS.search(c) or _NOTSURE.search(c))
    if k == "area":
        if c in set(options) or _NOTSURE.search(c) or re.match(r"^(?:near|around|in|close to|anywhere)\b", c, re.I):
            return True
        return False
    if _YES.match(c) or _NO.match(c):
        return k in ("yesno", "choice")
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


def chips_for_question(text, chips, *, steps=(), history=(), profile_guests=0, area_labels=(), covered=(), cap=3):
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
    qnums = set(re.findall(r"\d[\d,]*", q))
    for c, i in pool:
        cnums = set(re.findall(r"\d[\d,]*", c))
        if qnums and cnums and not (qnums & cnums):          # "...fit 100 guests?" must not get "Show me venues for 150 guests"
            continue
        if answers_question(c, q, kind, area_labels):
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
    if not out and kind in ("yesno", "choice"):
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


def ensure_question(text, steps):
    """The reply has a real next step but ends without a question: the server words that step as the closing question."""
    t = (text or "").rstrip()
    if not t or t.endswith("?"):
        return text
    steps = [s for s in steps or [] if isinstance(s, dict)]
    if not steps:
        return text
    o = offer_for(steps[0])
    return (t + "\n\n" + o) if o else text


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
_SITE_HELP = re.compile(
    r"\bhow (?:do|can|should) (?:i|we) use (?:this|the|your) (?:site|website|app|tool|platform|tulle|thing)\b|"
    r"\bhow does (?:this|the) (?:site|website|app|platform|thing)\b|\bhow does tulle work\b|"
    r"\b(?:don'?t|do not|dont) (?:know|understand) how to use\b|\bhow (?:do|does) (?:this|it) work\b|"
    r"\b(?:i'?m|im|i am|we'?re|were) (?:lost|confused|stuck)\b|\bwhere (?:do|can) i (?:find|click|go)\b|\bwhat (?:can|does) (?:this|the) (?:site|website|app) do\b|"
    r"\b(?:i|we) (?:just )?(?:paid|upgraded|purchased|bought)\b.{0,80}\b(?:still|but)\b|\bstill (?:see|says?|shows?|locked|asks?)\b.{0,40}\bunlock\b|"
    r"\b(?:can'?t|cannot|unable to) (?:log ?in|sign ?in|open|access|see)\b|\b(?:site|page|app) (?:is |isn'?t |not )?(?:broken|not working|won'?t load|slow)\b|"
    r"\b(?:cancel|refund|billing|receipt|invoice|password|reset)\b.{0,30}\b(?:plan|account|subscription|payment|membership|password)\b", re.I)


def is_site_help(text):
    return bool(_SITE_HELP.search(" ".join(str(text or "").split())))


# What the site holds, from CLAUDE.md section 5.12 and the component's own menu (UNVERIFIED against the live app today).
SITE_FACTS = ("Discover Vendors (browse and filter venues, photographers and entertainers; each has a pricing PDF button), the venue page, "
              "the heart on a card to save it, My wedding (budget, booked vendors, saved favourites), Cost Research (estimate a whole "
              "wedding and compare venues), the AI Assistant (this chat), Plans (what each plan includes), Profile (membership, wedding "
              "details) and Share.")
SITE_HELP_CHIPS = ["Finding pricing PDFs", "Saving venues", "Estimating my wedding cost"]
SITE_QUESTION = "Which part of the site would you like me to walk you through?"
SUPPORT_PLACEHOLDER = "[SUPPORT CONTACT NOT SET: set REC_SUPPORT_CONTACT]"


def contact_route(configured=""):
    """How a couple reaches the Tulle team. `configured` (REC_SUPPORT_CONTACT) wins. Otherwise only routes that exist in the product:
    the Contact Us option in the site menu (named in the team's own notes of the WeWeb app; UNVERIFIED live today) and the thumbs-down
    box under any answer, which the team reads (/rec/answer-feedback posts it to Slack #feedback; read in app.py). No email address
    was found in the code or copy, so none is invented."""
    c = (configured or "").strip()
    if c:
        return c
    return "the Contact Us option in the Tulle menu, or the thumbs-down box under any answer, which the team reads"


def site_help_note(configured=""):
    return ("\nSITE HELP: the couple is asking how to use the site or has a problem with it. This is not a venue search. Do NOT steer them to "
            "the AI Assistant or to a search; vendor_ids [] and no cards. Be as helpful as you can about the site in plain steps: %s "
            "If it is about paying or access, say what to try first (refresh the page, sign out and back in) and that you cannot see their "
            "account. Then offer to put them in touch with the Tulle team: %s. End with exactly this question and no other: \"%s\""
            % (SITE_FACTS, contact_route(configured), SITE_QUESTION))


def finish_site_help(text, configured=""):
    """Deterministic: the reply names the team's contact route and ends with SITE_QUESTION."""
    t = (text or "").rstrip()
    if SITE_QUESTION not in t:
        t = re.sub(r"[ \t]*[^.!?\n]*\?\s*$", "", t).rstrip() if t.endswith("?") else t
        route = contact_route(configured)
        if not re.search(r"contact us|support|the tulle team|the team", t, re.I):
            t += "\n\nIf you would like the Tulle team to look at it, you can reach them through %s." % route
        t += "\n\n" + SITE_QUESTION
    return t


# ------------------------------------------------------------------------------------------------ international PDFs
_PDF_DOUBT = re.compile(r"\b(?:source|original|actual|real|fake|genuine|authentic|trust|verify|proof|prove|translated?|translation|"
                        r"ai summary|summar|made up|where (?:did|does) (?:this|the|that) (?:come|data|price|number))\b.{0,80}|\b(?:pdf|document)\b", re.I)
INTL_LINE = ("Pricing documents for venues outside the US are typically restated copies of a PDF a couple really submitted: we re-make them "
             "to meet privacy law (GDPR) and keep the original wording. I can't tell from my data whether this particular one has been "
             "restated yet.")
INTL_NOTE = ("\nINTERNATIONAL PDFs: no field in the data says which international document has been restated (measured 12-12: 831 of the "
             "1,075 pricing documents on international venues, 77%, were re-made to meet privacy law (GDPR), the original wording kept; the "
             "other 23% were not). When the couple asks about, or doubts, the source of an international venue's document (state "
             "\"International\"), say plainly: the source is a real document a couple submitted; international documents are typically "
             "restated to meet privacy law and the original wording is kept; you cannot tell from your data whether this one has been. Never "
             "say the venue's own or the couple's original file opens for an international venue, and never say a US venue's document is restated.")


def intl_in_scope(states):
    return any(str(s).strip().lower() == "international" for s in states or [])


def asks_about_document(text):
    return bool(_PDF_DOUBT.search(text or ""))


def add_intl_line(text, last_user, states):
    """Deterministic: an international venue is in scope, the couple asked about a document or its source, and the reply does not already
    explain the restating -> add INTL_LINE. Never added for a US-only chat."""
    if not (intl_in_scope(states) and asks_about_document(last_user)):
        return text
    if re.search(r"privacy law|gdpr|restat", text or "", re.I):
        return text
    t = re.sub(r"\bThat opens the venue'?s own uploaded PDF[^.]*\.\s*", "", text or "")
    return (t.rstrip() + "\n\n" + INTL_LINE) if t.strip() else INTL_LINE


# ------------------------------------------------------------------------------------------------ accuracy fixes
_ESTIMATE_KEY = {"ceremony on site": "ceremony", "ceremony": "ceremony", "rental fee": "rental", "food and drink": "food and drink",
                 "service charge": "service charge", "gratuity": "gratuity"}


def fix_estimated_not_included(text, estimated_lines):
    """12-10 turn 7522: "ceremony fee not listed so not included" while the total DID include a market estimate for the ceremony. A clause that
    says an estimated line is "not included" becomes "…so the total uses a market estimate for it"."""
    t = text or ""
    for line in estimated_lines or []:
        key = _ESTIMATE_KEY.get(str(line).strip().lower(), str(line).strip().lower())
        if not key:
            continue
        k = re.escape(key)
        pats = [
            r"(\b%s\b[^.;!?()\n]{0,50}?)(?:,\s*|\s+)so\s+(?:it\s+is\s+|it'?s\s+|that\s+is\s+)?not\s+(?:been\s+)?(?:included|counted)(?:\s+in\s+(?:the|this)\s+(?:total|figure|estimate))?" % k,
            r"(\b%s\b[^.;!?()\n]{0,50}?)(?:,\s*|\s+)(?:is\s+|are\s+)?(?:not|isn'?t|aren'?t)\s+(?:been\s+)?(?:included|counted)(?:\s+in\s+(?:the|this)\s+(?:total|figure|estimate))?" % k,
            r"(\b%s\b[^.;!?()\n]{0,50}?)(?:,\s*|\s+)(?:is\s+|are\s+)?(?:excluded|left out|not in the total)" % k,
        ]
        for p in pats:
            t = re.sub(p, r"\1, so the total uses a market estimate for it", t, flags=re.I)
    return t


_RANGE = re.compile(r"\$\s?(\d[\d,]*)\s?([kK]?)\s?(?:-|–|to)\s?\$?\s?(\d[\d,]*)\s?([kK]?)")


def _k(n, suf):
    v = float(n.replace(",", ""))
    return v * 1000 if (suf or "").lower() == "k" else v


def fix_card_ranges(reason, est):
    """12-10 turn 6349: a card reason said "$5K-$7K" while the card's own band was $6K-$7K. Any dollar range in the reason that sits next to
    the word rental / band / fee and differs from the card's band is replaced by the band's numbers (the data, not the model's memory)."""
    if not isinstance(est, dict) or not est.get("low") or not est.get("high") or not reason:
        return reason
    lo, hi = int(est["low"]), int(est["high"])
    fmt = lambda v: "$%dK" % (v // 1000) if v % 1000 == 0 and v >= 1000 else "${:,}".format(v)

    def sub(m):
        a, b = _k(m.group(1), m.group(2)), _k(m.group(3), m.group(4) or m.group(2))
        near = reason[max(0, m.start() - 30):m.end() + 30].lower()
        if not re.search(r"rental|band|venue fee|fee", near) or (round(a), round(b)) == (lo, hi):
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


_TIER_CLAIM = re.compile(r"[^.!?\n]*\bbudget\b[^.!?\n]*\b(?:covers?|fits?|works? for|is enough for|affords?)\b[^.!?\n]*\b(?:leanest|minimalist|minimum|lowest|cheapest)\b[^.!?\n]*[.!?]?", re.I)


def fix_budget_tier(text, position):
    """When the facts say the budget is BELOW the minimalist tier, any sentence claiming the budget covers the leanest/minimalist tier is
    replaced by the exact position sentence."""
    if not position or "does not cover even that" not in position:
        return text
    return _TIER_CLAIM.sub(position + " ", text or "").replace("  ", " ")


# ------------------------------------------------------------------------------------------------ chip vs typed (telemetry)
ENTRY = contextvars.ContextVar("rec_entry", default=None)
_ENTRY_OK = re.compile(r"^[a-z_]{1,12}$")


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


def apply_text_v2(text):
    """upsell.apply_text for REC_CORE_V2 (found 12-12 on the held3 re-run): the original joined everything into ONE line (undoing the
    paragraph rule) and appended the Forever nudge AFTER the closing question (so the reply no longer ended with the question its chips
    answer). Same refusal drop and same nudge, kept in paragraphs, the nudge placed before the closing question."""
    import upsell
    pars = []
    for par in re.split(r"\n\s*\n", (text or "").strip()):
        parts = re.split(r"(?<=[.!?])\s+", par.strip())
        kept = [p for p in parts if p and not upsell._REFUSAL.search(p)]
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
