"""REC_FULL_ANSWERS (owner 2026-12-29: "tell me about Juliette though, give me context" got one clipped line; his pick on the
shape: "short and fuller when asked"). Default OFF = nothing here runs.

On: a full member's TYPED question gets the model's own words above the cards instead of photo-first's one line:
  short  2 to 3 sentences, about 40 to 55 words (the default)
  full   up to 3 short paragraphs, 120 words tops, only when the couple asks for detail (DETAIL below)
Tapped starts, compare, "Show 3 more", quotes, cost breakdowns, free and trial accounts: today's form.

The guard: price is never good or bad (owner 11-16). The prompt says so, and every sentence is checked here; a judging
sentence is removed, and when what is left is too little the whole answer falls back to today's form."""
import contextvars
import re

import config
import textsplit

ENTRY = contextvars.ContextVar("rec_full_entry", default=None)    # set by /rec/refine only: the page's entry id, "" from older pages
SHAPE = contextvars.ContextVar("rec_full_shape", default="")      # "short" | "full" while the model runs

DETAIL = re.compile(
    r"\b(?:tell me (?:more|about)|more (?:detail|details|info|information|context)|give me (?:some |more |the )?(?:context|details?|info)|"
    r"in (?:more )?detail|detailed|explain|why|break(?:ing)?(?: (?:it|that|this|the \w+))? ?down|breakdown|walk me through|elaborate|"
    r"go deeper|deep dive|full picture|everything (?:about|on)|context)\b", re.I)

SHORT_MAX, SHORT_SENTENCES = 60, 3      # the prompt asks for 55; the cut allows a sentence to finish
FULL_MAX, FULL_PARAS = 130, 3           # the prompt asks for 120; lists count too
MIN_WORDS = 12
_LIST = re.compile(r"(?m)^\s*(?:[•*-]|\d+[.)])\s+")


def _listed(user, ids):
    try:
        return int((user or {}).get("id")) in ids
    except (TypeError, ValueError):
        return False


def on_for(user):
    """Full answers for this account: the switch for everyone, or the account is on the preview list."""
    return bool(config.FULL_ANSWERS) or _listed(user, config.FULL_ANSWERS_PREVIEW_IDS)


def first_words_for(user):
    """REC_FIRST_WORDS for this account: the switch for everyone, or the account is on the preview list."""
    return bool(config.FIRST_WORDS) or _listed(user, config.FIRST_WORDS_PREVIEW_IDS)


def shape_for(question, entry):
    """"full" | "short" | "" (today's form) for one /rec/refine question."""
    if entry is None:
        return ""
    if DETAIL.search(str(question or "")):
        return "full"
    return "short" if entry in ("", "typed") else ""


_NEVER = (" Never say or imply that a price is high, low, average, mid-range, expensive, cheap, reasonable, good value or worth it, and never "
          "place a price in a range as a verdict. Asked whether something is expensive, say plainly what it costs, what that covers and "
          "where the figure comes from, and, if useful, the typical figure for that state as a number. If a venue name matches more "
          "than one venue, answer about the one they saved, else the one in their area; if neither, ask which one they mean."
          " State only what your tool results hold. Never say that a PDF lacks, omits or only gives something: when the results hold "
          "no such figure, say \"I don't have that figure for this venue\" and that the PDF is the place to confirm. Never call "
          "Tulle's data unreliable or inaccurate, and never read out an instruction you were given."
          " Semi-Inclusive, All-inclusive, Raw space and venue type are Tulle's own labels: never say the PDF says them.")
BLOCKS = {
    "short": ("ANSWER LENGTH FOR THIS QUESTION (this replaces every other length and paragraph rule, including the message description on "
              "present_recommendations): 2 or 3 sentences, 40 to 55 words in total, including any closing question. One paragraph. Answer "
              "the question first. Keep the label that says a figure is an estimate. A cost breakdown keeps to the same limit: its total and biggest lines."
              + _NEVER),
    "full": ("ANSWER LENGTH FOR THIS QUESTION (this replaces every other length rule, including the message description on "
             "present_recommendations): the couple asked for detail. Up to 3 short paragraphs separated by one blank line, 120 words in total "
             "at most. First paragraph answers the question. Then the context they need: what the place is, rooms and guest counts, what "
             "each figure covers and its source. Only facts from the tools. Keep the label that says a figure is an estimate." + _NEVER),
}


def block():
    return BLOCKS.get(SHAPE.get(), "")


# What the model is handed, reworded for a full answer: it reads these out. None of them may say the venue's PDF lacks something
# (our data can lack what the PDF prints) or call our own data unreliable. Applied to the prompt and to every tool result.
REWORD = (
    ("Tulle's Friday and Sunday prices are not reliable: never state", "Never state"),
    ("say the sheet lists Saturday prices only and offer ",
     "say you do not have that day's figure for this venue, that the PDF is the place to confirm, and offer "),
    (" - the PDF shows the other rates, which is a good reason to open it.", "; the PDF is the place to check them."),
    ("say the PDF doesn't list one.", "say you do not have one for this venue."),
    ("Not in this venue's PDF", "No figure held for this line"),
    ("The PDF gives a food minimum and no per-guest price: say food may cost more.",
     "Only a food and drink minimum is used for food in this total: say food may cost more."),
    ("The PDF does not list them, so the total includes a market estimate for them.",
     "No figure of the venue's own is held for them, so the total includes a market estimate for them."),
    ("this venue's PDF lists no cheapest-Saturday prices",
     "no cheapest-Saturday figure is held for this venue; the PDF is the place to confirm"),
    ("rental not in this venue's PDF", "no rental figure held for this venue"),
    ("0/blank = not in the PDF.", "0/blank = no figure held."),
    ("the PDF does not give %s (the total", "no figure of the venue's own is held for %s (the total"),
)


def reword(text):
    for old, new in REWORD:
        if "%s" in old:     # a line built with the line names filled in
            a, b = old.split("%s")
            text = re.sub(re.escape(a) + r"([^()\"]{0,80}?)" + re.escape(b), lambda m, n=new: n % m.group(1), text)
        else:
            text = text.replace(old, new)
    return text


# The finished words are checked too. A claim about what a document lacks counts only when the sentence names the document:
# "I can't find a venue called X", "I don't have that figure" and "There is no rental fee" are answers, never removed.
_DOC = r"(?:PDF|sheet|kit|guide|brochure)"
_PDF = r"(?:(?:the|its|their|that|this)\s+(?:venue['’]s\s+)?(?:(?:pricing|events?)\s+)?" + _DOC + r")"
_NAMED = re.compile(r"\b" + _DOC + r"s?\b", re.I)
_ITEM = r"(?:[\w-]+\s+){0,3}?(?:price|pricing|rate|fee|figure|charge|cost)s?\b"
_ABSENT = (r"(?:" + _PDF + r"[^.;,]{0,40}?\b(?:(?:does(?:n['’]t| not)|did(?:n['’]t| not)|never)\s+(?:list|show|give|have|include|state|print|"
           r"mention|name|say|break|specify|publish)s?|(?:lists|shows|gives|has|includes|states|prints|mentions|names)\s+(?:no\b|only\b|nothing))|"
           r"\b(?:not|isn['’]t|aren['’]t)\s+(?:(?:listed|shown|given|stated|printed|included|mentioned)\s+)?(?:in|on)\s+" + _PDF + r"|"
           r"\bno\s+" + _ITEM + r"(?:\s+(?:is|are))?\s+(?:listed|shown|given|stated|printed)\b|"
           r"(?<!\bI )(?<!\bwe )\b(?:has|have|there(?:['’]s| is| are))\s+no\s+" + _ITEM + r"|"
           r"\bonly\s+(?:one|a single)\s+(?:price|rate|figure|number|option)\b|\b(?:one|a single) price only\b|"
           r"\b(?:only|just) (?:lists|shows|gives)\b)")
_DOUBT = (r"(?:\b(?:price|figure|data|rate|number|pricing|Tulle)\w*\b[^.;]{0,50}?\b(?:(?:not|aren['’]t|isn['’]t)\s+(?:always\s+)?"
          r"(?:reliable|accurate)|unreliable|inaccurate)\b|\b(?:unreliable|inaccurate)\s+(?:price|figure|data|rate|number)s?\b)")
_LACKS = re.compile(_ABSENT, re.I)
_DOUBTS = re.compile(_DOUBT, re.I)


def _unsaid(s):
    return bool(_DOUBTS.search(s) or (_NAMED.search(s) and _LACKS.search(s)))


_AND_NO = re.compile(r"\s+(?:and|but)\s+no\s+" + _ITEM, re.I)
_TRIMS = (     # the claim is a tail or an aside: the rest of the sentence stands
    (re.compile(r",?\s+(?:since|because|as)\s+[^,.;:]*?(?:" + _ABSENT + "|" + _DOUBT + r")[^,.;:]*", re.I), ""),
    (re.compile(r",?\s+which\s+" + _PDF + r"\s+(?:doesn['’]t|does not)\s+(?:list|give|show|include|state|print)\b(?=\s*(?:[,;.)]|$))", re.I), ""),
    (re.compile(r"\s+(?:that\s+)?" + _PDF + r"\s+(?:doesn['’]t|does not)\s+(?:list|give|show|include|state|print)\b(?=\s*[,;])", re.I), ""),
    (_AND_NO, ""),
    (re.compile(r"\s*[,;]\s*(?:and\s+)?not\s+(?:(?:listed|shown|given|stated|included|printed)\s+)?(?:in|on)\s+" + _PDF, re.I), ""),
    (re.compile(r"\b(?:isn['’]t|is not|aren['’]t|are not)\s+(?:listed|stated|given|shown|printed)\s+in\s+" + _PDF + r"\s+and\s+", re.I), ""),
    (re.compile(r",\s*rate not stated\b", re.I), ""),
    (re.compile(r"\bonly listed\b", re.I), "listed"),
)
CONFIRM = "The PDF is the place to confirm that."


def restate(sentence):
    """The sentence without a claim about what a PDF lacks or about our data being unreliable; "" when that claim was all of it."""
    s = str(sentence or "")
    named = _NAMED.search(s)
    for pat, new in _TRIMS:
        if (named or _DOUBTS.search(s)) and not (pat is _AND_NO and _DONT_HAVE.search(s)):     # "I don't have X, and no Y either"
            s = pat.sub(new, s)
    if _unsaid(s):
        head, sep, tail = s.partition(", so ")
        if sep and _unsaid(head) and not _unsaid(tail) and "$" in tail:
            return tail[:1].upper() + tail[1:]
        return ""
    return s


# The verdict check (round 1 of the 12-29 check: 22 of 31 planted sentences passed the first version). Price is never called
# good or bad. It works on one sentence, clause by clause, so a disclaimer in one clause excuses only that clause.
_ADJ = (r"(?:good|great|bad|poor|solid|decent|excellent|strong|nice|amazing|fantastic|outstanding|incredible|unbeatable|attractive|"
        r"smart|better|best)")
_JUDGE = re.compile("|".join((
    # words that are a verdict wherever they stand
    r"\b(?:expensive|inexpensive|price?y|pricier|priciest|cheap\w*|affordab\w*|overpriced|underpriced|bargains?|steal|splurge|steep|"
    r"costly|wallet[- ]friendly|budget[- ]friendly|reasonabl[ey]|competitive(?:ly)?|sweet spot|bang for|break the bank|"
    r"(?:money|price)[- ]wise|for (?:the|your) money|a lot of money|money['’]s worth|value for)\b",
    r"\bworth (?:it|the|every|paying|spending)\b",
    r"\bfair\b(?!\s*(?:grounds?|number|amount|question)\b)",
    # good / great ... value / deal / price
    r"\b" + _ADJ + r"\b(?:[- ]\w+){0,2}?[- ](?:value|deal|price[ds]?|pricing|rates?|buy|offer)\b",
    r"\b(?:a|an)\s+(?:\w+\s+){0,2}deal\b(?!\s+of\b)",
    # "that's solid", "the fee is normal", "it is very high"
    r"(?:\b(?:price|pricing|rate|fee|cost|figure|quote|total|minimum|estimate)s?\b[^.!?,;:]{0,30}?\b(?:is|are|seems?|looks?|feels?|sounds?)"
    r"|\b(?:that|it|this|which)(?:['’]s| is| seems| looks| feels| sounds))\s+(?:(?:a|an|very|quite|pretty|really|rather|so|actually|"
    r"definitely|fairly|on the)\s+){0,3}(?:" + _ADJ[3:-1] + r"|normal|standard|typical|average|high|low|modest|fine|okay|ok)\b"
    r"(?!\s+(?:to\b|practice|(?:\w+\s+)?(?:venue|space|option|place|fit|question|room|match|spot|time|idea|way|thing|start|reason|sign|"
    r"ceiling|capacity|season|months?|dates?)\b))",
    # placing a figure against what others pay
    r"\b(?:above|below|under|over|beneath|than|in line with|on par with|close to|near|around|compared (?:with|to))\b[^.!?;]{0,45}?"
    r"\b(?:typical\w*|median|average|middle[- ](?:of[- ](?:the )?)?(?:range|half)|most (?:couples|venues|people|weddings)|market|"
    r"benchmark|norm|usual|(?:state|local) (?:figure|number)s?|figures? (?:i|we|tulle) (?:hold|have)s?)\b",
    r"\b(?:more|less|higher|lower|high|low) than (?:average|typical|usual|most|similar|other)\b",
    r"\b(?:above|below)[- ](?:average|market|typical)\b",
    r"\b(?:high|higher|low|lower|upper|top|bottom) (?:end|side)\b",
    r"\bmid[- ]?(?:range|priced)\b|\b(?:high|low|well|fairly)[- ]priced\b|\bpriced (?:high|low|well|fairly)\b",
    r"\b(?:in|around|near|at) the (?:middle|top|bottom)\b[^.!?]{0,40}?\brange\b",
    r"\b(?:quite|very|fairly|pretty|relatively|unusually|really) (?:high|low)\b(?!\s+ceiling)",
    r"\b(?:premium|luxury) (?:price|pricing|option)\b",
    r"\b\d+\s*(?:out of|/)\s*10\b",
)), re.I)
# A cheaper date is a fact about the venue's own figures, not a verdict: "other dates are often cheaper", "the cheapest months".
_DATE_PRICE = re.compile(
    r"\bcheap(?:er|est)[-\s]+(?:listed\s+|peak\s+|off[- ]peak\s+)?(?:saturdays?|months?|dates?|days?|seasons?|time)\b|"
    r"\b(?:saturdays?|sundays?|fridays?|weekdays?|dates?|days?|months?|seasons?)\b[^,.;]{0,30}?\b(?:are|is|can be|may be|might be|could be|runs?|tends? to be)\s+"
    r"(?:(?:often|usually|sometimes|typically|generally)\s+)?cheaper\b|"
    r"\bcheaper\s+(?:rates|prices)\s+(?:for|on)\s+(?:other\s+)?(?:days|dates|months|weekdays|fridays|sundays)\b", re.I)
_DECLINES = re.compile(
    r"\b(?:can['’]?t|cannot|won['’]?t|don['’]?t|do not|not able to|hard to)\s+(?:really\s+)?(?:say|call|judge|rate|tell)\s+(?:you\s+)?"
    r"(?:whether|when|if|it|that|this|either|one|any|the price|a price|prices?)\b|\bwhether\b[^.!?]*\bdepends\b", re.I)
_GAP = re.compile(r"\$\s?\d[\d,]*(?:\.\d+)?k?\s+(?:above|below|over|under|more than|less than)\s+the\s+(?:typical|median|average)\b"
                  r"(?=[^.;$]{0,60}\$\s?\d)", re.I)
_CLAUSE = re.compile(r"\s*(?:;|—|–|\s-\s|,?\s+(?=(?:but|though|although|however|yet)\b))\s*", re.I)


def judges(sentence):
    """True when this sentence calls a price good or bad (or places it as a verdict)."""
    for clause in _CLAUSE.split(_GAP.sub(" ", str(sentence or ""))):
        if not clause or _DECLINES.search(clause):
            continue
        if _JUDGE.search(_DATE_PRICE.sub(" ", re.sub(r"\ba (?:great|good) deal of\b", "much", clause, flags=re.I))):
            return True
    return False


TOOL_DATA = contextvars.ContextVar("rec_full_tool_data", default="")

# A dollar figure the model writes must be one it was given this turn (agent.run puts the set in SOURCES).
SOURCES = contextvars.ContextVar("rec_full_sources", default=None)     # a dict per request: {"figures": () -> set of numbers}
_DOLLARS = re.compile(r"\$\s?(\d{1,3}(?:,\d{3})+|\d+)(\.\d+)?\s?([kK]\b)?")


def _given(value, allowed):
    """value is one of the given numbers, or an ordinary rounding of one ($31,800 for 31,847, never $18,250 for 19,000)."""
    zeros = len(str(int(value))) - len(str(int(value)).rstrip("0"))
    step = min(10 ** zeros, 1000) if value >= 100 else 0
    return any(abs(value - a) <= max(0.51, min(step / 2.0, 0.02 * a)) for a in allowed)


def unknown_figure(sentence, allowed):
    if allowed is None:
        return False
    for m in _DOLLARS.finditer(str(sentence or "")):
        v = float(m.group(1).replace(",", "") + (m.group(2) or "")) * (1000 if m.group(3) else 1)
        if v >= 20 and not _given(v, allowed):
            return True
    return False


def _allowed(figures, text=""):
    return figures(text) if callable(figures) else figures


# Tulle's own labels are never put in the PDF's mouth.
_LABEL_WORDS = r"(?:semi[- ]inclusive|all[- ]inclusive|raw space|dry[- ]hire)"
_SAYS = (r"(?:(?:its|the|their|this venue['’]s)\s+(?:(?:pricing|events?)\s+)?" + _DOC +
         r")\s+(?:labels?|calls|classes|classifies|describes|lists|marks|tags|says)(?:\s+(it|this venue|the venue))?(?:\s+(?:as|is))?")
_PUT = re.compile(r"\b" + _SAYS + r"(?=\s+(?:an?\s+)?" + _LABEL_WORDS + r"\b)", re.I)
_PER = r"(?:\s*\((?:per\s+)?(?:this venue['’]s|its|the)\s+PDF\)|,?\s*(?:per|according to)\s+(?:its|the|this venue['’]s)\s+" + _DOC + r")"
_TAGGED = re.compile(r"(\b" + _LABEL_WORDS + r"\b(?:\s+venue)?)" + _PER, re.I)
_LEAD = re.compile(r"^(?:according to|per)\s+(?:its|the|this venue['’]s)\s+" + _DOC + r",\s*(?=[^.$]*\b" + _LABEL_WORDS + r"\b)", re.I)


def relabel(sentence):
    def said(m):
        return "Tulle labels " + (m.group(1) or "it")
    s = _TAGGED.sub(r"\1", _PUT.sub(said, str(sentence or "")))
    t = _LEAD.sub("", s)
    return t[:1].upper() + t[1:] if t != s else s


# Answers in their own right. None of these is ever removed: when part of one has to go, the clause goes and the rest stays.
_NO_VENUE = re.compile(
    r"\b(?:a|any) (?:venue|listing) (?:called|named|for)\b|\bdid(?:n['’]t| not) come up\b|\bno (?:listing|pricing) for\b|"
    r"\b(?:can(?:['’]t|not)|could(?:n['’]t| not))\s+find\b(?![^.]{0,30}\b(?:figure|price|fee|rate|minimum|cost)\b)", re.I)
_DONT_HAVE = re.compile(
    r"\b(?:can(?:['’]t|not)|could(?:n['’]t| not))\s+find\b|\b(?:I|we)\s+(?:don['’]t|do not)\s+(?:have|hold)\b|"
    r"\b(?:I|we)\s+(?:have|hold) no\b|\bthere(?:['’]s| is| are) no\b[^.]{0,30}\b(?:fee|charge|minimum)\b", re.I)
_TOTAL = re.compile(r"\b(?:total|comes? to|estimate)", re.I)


def _total(s):
    return "$" in s and bool(_TOTAL.search(s))


def _protected(s):
    return bool(_NO_VENUE.search(s) or _DONT_HAVE.search(s) or _total(s))


def _bad(part, allowed):
    return restate(part) != part or judges(part) or unknown_figure(part, allowed)


_CUTS = re.compile(r"(\s*(?:;|—|–|\s-\s)\s*|,\s+(?=(?:and|but|so|though|although|however|yet|which|because|since|making)\b))")
_JOINER = re.compile(r"^(?:and|but|so|though|although|however|yet|which|because|since)\b[,\s]*", re.I)


def _salvage(s, allowed):
    """A protected sentence that cannot be shown whole: the offending aside or clause goes, the answer and its figure stay."""
    s = re.sub(r"\s*\([^()]*\)", lambda m: "" if _bad(m.group(0).strip(" ()"), allowed) else m.group(0), s)
    if not _bad(s, allowed):
        return s
    parts = _CUTS.split(s.rstrip(" .!?"))
    out = ""
    for k in range(0, len(parts), 2):
        clause = restate(parts[k])
        if clause and not judges(clause) and not unknown_figure(clause, allowed):
            out = out + parts[k - 1] + clause if out else _JOINER.sub("", clause)
    if not _protected(out):
        return ""
    return out[:1].upper() + out[1:] + "."


# REC_GUARD_MODEL: {sentence: why} from guard_model for the answer being finished, and whether it is on for this request.
GUARD = contextvars.ContextVar("rec_guard_on", default=False)
MARKED = contextvars.ContextVar("rec_guard_marked", default=None)
GUARD_STATS = contextvars.ContextVar("rec_guard_stats", default=None)


_SAYS_LESS = re.compile(r"\b(?:no|not|never|nothing|omit\w*|skip\w*|silent|lack\w*|missing|without|only|leaves? out|unreliable|inaccurate)\b|n['’]t\b", re.I)


def _mark_holds(sentence, why):
    """A mark the code can see is wrong is ignored: a "pdf" mark on a sentence that says nothing is missing, and a "verdict"
    mark on one whose only comparing word is a cheaper date (the venue's own figures)."""
    if why == "pdf":
        return bool(_SAYS_LESS.search(sentence))
    s = str(sentence)
    return not (_DATE_PRICE.search(s) and not judges(s) and not re.search(r"cheap|expensive", _DATE_PRICE.sub(" ", s), re.I))


def keep(sentence, allowed):
    """The sentence as it may be shown, or "" when it has to go."""
    marked = MARKED.get()
    if marked and sentence in marked and _mark_holds(sentence, marked[sentence]):     # the small model's mark
        s = relabel(sentence)
        if marked[sentence] == "verdict" and "$" in s and (_total(s) or _CONDITION.search(s)):
            base = _unguarded(s, allowed) or (s if _total(s) else "")     # what the word list already drops stays dropped
            return unjudge(base) if base else ""
        if re.search(r"\$|\bestimat|before tax|gratuity|\bguests?\b|\bminimum\b", s, re.I) and marked[sentence] == "pdf":
            return _unguarded(s, allowed)     # a figure or a condition is never removed by a claim about a document
        out = _salvage(s, allowed) if _protected(s) else ""
        if _protected(s) and (not out or (out == s and marked[sentence] == "pdf")):
            return s if not _bad(s, allowed) else out      # never-cut sentences stay
        return out
    return _unguarded(relabel(sentence), allowed)


def _unguarded(s, allowed):
    """Today's word list and figure check, with no mark from the small model."""
    said = restate(s)
    if said and not judges(said) and not unknown_figure(said, allowed):
        return said
    out = _salvage(s, allowed) if _protected(s) else ""
    if GUARD.get() and _total(s) and "$" not in out and not unknown_figure(s, allowed):
        return unjudge(s)     # REC_GUARD_MODEL: a total is never cut
    return out


# Words that make a sentence more than a figure and a judgement: what it covers, when, for how many, on what terms.
_CONDITION = re.compile(
    r"\b(?:guests?|people|minimum|deposit|before|after|tax\w*|gratuity|estimat\w*|peak|month\w*|season\w*|date\w*|january|february|"
    r"march|april|june|july|august|september|october|november|december|saturdays?|sundays?|fridays?|weekdays?|20\d\d|only|if|"
    r"unless|except|plus|includ\w*|cover\w*|PDF|market|service|rental|ceremony|food|drinks?|bar|fees?|charges?|per|seats?|"
    r"budget)\b", re.I)
_JUDGE_WORD = (r"(?:eye[- ]watering|steep|hefty|modest|gentle|reasonable|surprisingly|remarkably|very|quite|pretty|low|high|great|"
               r"good|generous|affordable|friendly|sensible|tidy|healthy|rich|outrageous|token|whopping|staggering|bargain|hard-to-beat)")
_BEFORE_NOUN = re.compile(r"\b" + _JUDGE_WORD + r"\s+(?=(?:(?:and|but)\s+" + _JUDGE_WORD + r"\s+)?(?:\$|total\b|fee\b|estimate\b|"
                          r"rental\b|minimum\b|number\b|price\b|figure\b|rate\b))", re.I)
_PREDICATE = re.compile(r"\s+(?:is|are|looks|sounds|seems|feels|will|would|won['’]t)\b(?P<p>(?:(?!\b(?:is|are)\b)[^$\d])*)[.!]?$")
_PLAIN_FACT = re.compile(r"\b(?:estimate|minimum|guests?|tax|gratuity|included?|covers?|PDF|deposit|due|charged|applies)\b", re.I)


_JUDGEY = re.compile(
    r"eye[- ]watering|hard[- ](?:to[- ])?(?:beat|justify)|\ba lot\b|\bnot much\b|\bthis (?:little|much|low|high)\b|steep|hefty|surpris\w+|"
    r"gentle|modest|reasonabl\w*|\bfair\b|\bhigh\b|\blow\b|generous|affordable|bargain|\bsteal\b|\bdeal\b|\bvalue\b|worth|well spent|"
    r"\bscare|\bsting|top dollar|\brich\b|greedy|friendly|\btoken\b|outrageous|healthy|\btame\b|sensible|\bkinder\b|pleasant|"
    r"deep pockets|down to earth|nothing to worry|punches above|good news", re.I)


def _judging(words):
    return bool(_JUDGEY.search(words) or judges(words))


def unjudge(sentence):
    """The sentence with its judging word or clause taken out and nothing else touched. Every figure, guest count, minimum,
    date and condition stays where it was. Only a bare "The $X total is steep." becomes "The total is $X."."""
    s = str(sentence).strip()
    # 1. a trailing clause holding no figure and no condition: ", money well spent."
    parts = re.split(r"(,\s+|\s+[—–-]\s+|;\s+)(?!\d{3})", s.rstrip(".!"))
    while len(parts) > 2 and "$" not in parts[-1] and not _PLAIN_FACT.search(parts[-1]) and _judging(parts[-1]):
        parts = parts[:-2]
    s = "".join(parts) + "."
    # 2. a judging word in front of the figure or its noun
    s = _BEFORE_NOUN.sub("", s)
    s = re.sub(r"\b([Aa])n (?=\$|(?![aeiou])[a-z])", r"\1 ", s)
    s = re.sub(r"^(?:Honestly|Frankly|Thankfully|Happily),\s+(\w)", lambda m: m.group(1).upper(), s)
    # 3. a judging predicate after everything factual
    m = _PREDICATE.search(s)
    if m and "$" in s[:m.start()] and not _PLAIN_FACT.search(m.group("p")) and _judging(m.group("p")):
        head = s[:m.start()]
        figure = re.search(_AMT, head).group(0)
        fig = re.escape(figure)
        if re.fullmatch(r"(?:The|That|This|Your)\s+" + fig + r"\s+total|(?:The\s+)?total\s+of\s+" + fig, head, re.I):
            return "The total is %s." % figure
        if re.fullmatch(r"(?:The|That|This|Your)\s+" + fig + r"\s+estimate", head, re.I):
            return "The estimate is %s." % figure
        said = re.sub(r"\b(total|estimate) of (?=\$)", r"\1 is ", head, count=1)
        if said != head:
            return said + "."     # "The estimated total of $X is steep." -> "The estimated total is $X."
        # nothing can be taken out without leaving half a sentence: it stays as written
    return s


_AMT = r"\$\s?\d+(?:,\d{3})*(?:\.\d+)?(?:\s?[kK]\b)?"


_POINTS = re.compile(r"\b(?:the|its) (?:pricing )?PDF is the place\b", re.I)


def _needs_confirm(original, out):
    """A claim about the PDF or our data was taken out: point at the PDF instead, unless the words already do, or the answer
    is about a venue Tulle does not hold (there is no PDF to point at)."""
    taken = any(restate(x) != x for line in str(original).split("\n") for x in textsplit.split(line))
    return taken and bool(out) and not _NO_VENUE.search(out) and not re.search(r"\b(?:confirm|check)\b", out, re.I)


def _clean_line(line, allowed):
    return " ".join(x for x in (keep(s, allowed) for s in textsplit.split(line)) if x)


NEUTRAL = "Ask what any line costs and I'll show the figure and where it comes from."


def _words(s):
    return len(str(s).split())


# A unit is what stays or goes as one piece: (paragraph number, is it a list line, its words). A sentence, or a whole list line.
def _units(text):
    out = []
    for i, p in enumerate(re.split(r"\n\s*\n", str(text or "").strip())):
        for line in (x.strip() for x in p.split("\n")):
            if not line:
                continue
            if _LIST.match(line):
                out.append((i, True, line))
            else:
                out += [(i, False, x.strip()) for x in textsplit.split(line) if x.strip()]
    return out


def _clean(units, allowed):
    out, unheld = [], False
    for i, is_list, text in units:
        if is_list:
            mark = _LIST.match(text).group(0)
            body = _clean_line(text[len(mark):], allowed)
            said = mark + body if body else ""
        else:
            said = keep(text, allowed)
        if said and not (unheld and "$" not in said and _POINTS.search(said)):
            out.append((i, is_list, said))
            unheld = unheld or bool(_NO_VENUE.search(said))
    return out


_LABEL = re.compile(r"\bestimate|\bPDF\b|\bTulle data\b", re.I)
_ROOM = re.compile(r"\bseats?\b|\bseated\b|\bcapacity\b", re.I)
_SHORTFALL = re.compile(r"\b(?:over|above|below|short|exceeds?|too (?:small|many)|doesn['’]t|does not|won['’]t|will not|only|more than|"
                        r"fewer|less than)\b", re.I)


def _mismatch(s):
    """"It seats 110, you have 120": the room does not hold the couple's guests. Outranks every extra figure."""
    return bool(_ROOM.search(s) and _SHORTFALL.search(s) and re.search(r"\d", s))


def _forced(units):
    """Sentences the cap never drops: the opening, the total, the seating warning, "can't find" and "don't have"."""
    out = {0} if units else set()
    total = next((k for k, u in enumerate(units) if _total(u[2])), None)
    if total is not None:
        out.add(total)
    return out | {k for k, u in enumerate(units) if _mismatch(u[2]) or _NO_VENUE.search(u[2]) or _DONT_HAVE.search(u[2])}


def _rank(k, units):
    text = units[k][2]
    if "$" in text and _TOTAL.search(text):
        return 1
    if _LABEL.search(text):
        return 2
    if "$" in text:
        return 3
    if _ROOM.search(text):
        return 4
    return 5 if k == len(units) - 1 and text.rstrip().endswith("?") else 6


_LEANS = re.compile(r"(?:It|That|This)(?:['’]s| is| would be)\b")


def _trim(units, limit, sentences, writing=False):
    """At most `limit` words, list lines included, in whole sentences and whole lines (and at most `sentences` sentences of
    prose). Sure to stay: _forced. Then other totals, where a figure comes from, the other figures, how many it seats, a
    closing question, then the rest in order. `writing` = the words are still coming: the cap is not settled until they are
    all in, so only what is sure to stay is shown, and nothing on screen is ever taken back."""
    sure = _forced(units)
    keep_, used, said = set(sure), sum(_words(units[k][2]) for k in sure), sum(not units[k][1] for k in sure)
    for k in [] if writing else sorted(range(len(units)), key=lambda k: (_rank(k, units), k)):
        n, prose = _words(units[k][2]), not units[k][1]
        if k not in keep_ and used + n <= limit and not (prose and sentences and said >= sentences):
            keep_.add(k)
            used += n
            said += prose
    for k in sorted(keep_ - sure):     # "It's about $5,166 less." goes when the sentence it answers was cut
        if k - 1 not in keep_ and not units[k][1] and _LEANS.match(units[k][2]) and _words(units[k][2]) <= 8:
            keep_.discard(k)
    # "Here is the breakdown:" with no line left under it goes too (and waits, while writing, for its first line)
    return [u for k, u in enumerate(units) if k in keep_ and not (
        u[2].endswith(":") and not any(j > k and units[j][1] for j in keep_))]


def _render(units, one_paragraph=False):
    out, last = "", None
    for i, is_list, text in units:
        if not out:
            out = text
        else:
            gap = "\n\n" if i != last[0] and not one_paragraph else ""
            out += (gap or ("\n" if is_list or last[1] else " ")) + text
        last = (i, is_list)
    return out


def _shaped(units, shape, writing=False):
    if shape == "short":
        units = _trim(units, SHORT_MAX, SHORT_SENTENCES, writing)
        return _render(units, one_paragraph=not any(u[1] for u in units))
    if not any(u[1] for u in units):     # at most FULL_PARAS paragraphs of prose
        order = sorted({u[0] for u in units})
        units = [(min(order.index(u[0]), FULL_PARAS - 1), u[1], u[2]) for u in units]
    return _render(_trim(units, FULL_MAX, 0, writing))


def finish(text, shape, facts=(), figures=None):
    """The shown answer, or None = use today's form (only when there is no shape or no text: once words were written and
    may have streamed, they are never swapped for the one-line headline).
    A sentence that judges a price, carries a dollar figure the model was not given, or claims a PDF lacks something is
    removed or reworded, and the length is capped. When what is left is too thin, the neutral factual sentences (`facts`,
    the cards' own price lines) stand in: never an empty answer."""
    if not shape or not str(text or "").strip():
        return None
    MARKED.set(None)
    if GUARD.get():
        import guard_model
        flat = []
        for _, is_list, line in _units(text):
            flat += [x for x in textsplit.split(_LIST.sub("", line))] if is_list else [line]
        marked, stats = guard_model.mark(flat, " ".join(str(f) for f in facts or ()) + " " + str(TOOL_DATA.get() or ""))
        MARKED.set(marked)
        GUARD_STATS.set(stats)
    units = _clean(_units(text), _allowed(figures, text))
    MARKED.set(None)
    if units and _needs_confirm(str(text), " ".join(u[2] for u in units)):
        at = len(units) - 1 if units[-1][2].endswith("?") and len(units) > 1 else len(units)     # before the closing question
        units.insert(at, (units[at - 1][0], False, CONFIRM))
    return _not_thin(_shaped(units, shape), text, facts)


def _not_thin(out, original, facts):
    """`out` as is, unless removing sentences left it under MIN_WORDS or took every figure with it."""
    original = str(original)
    removed = len(_units(out.replace(CONFIRM, ""))) < len(_units(original))     # a reworded sentence is not a lost one
    lost = (removed and _words(out) < min(MIN_WORDS, _words(original))) or ("$" in original and "$" not in out and facts and (
        _words(out) < _words(original) / 2 or any(_total(x) for x in textsplit.split(original))))
    if not lost:
        return out
    add = [str(f) for f in list(facts or [])[:2] if f] or [NEUTRAL]
    return " ".join([out] + add).strip()


def streamed(partial, shape="full", figures=None):
    """Words still being written: only finished sentences and list lines that pass and are sure to be in the finished answer,
    so a judging sentence never flashes on screen and nothing shown is taken back by the cap. A sentence counts as finished once something follows its full
    stop, so an amount is never shown cut at its decimal point."""
    text = str(partial or "")
    m = re.search(r"^.*(?:[.!?](?=\s)|\n)", text, re.S)
    if not m:
        return ""
    return _shaped(_clean(_units(m.group(0)), _allowed(figures, text)), shape, writing=True)
