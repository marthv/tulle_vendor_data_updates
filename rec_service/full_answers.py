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
FULL_MAX, FULL_PARAS = 130, 3           # the prompt asks for 120
MIN_WORDS = 8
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
          "than one venue, answer about the one they saved, else the one in their area; if neither, ask which one they mean.")
BLOCKS = {
    "short": ("ANSWER LENGTH FOR THIS QUESTION (this replaces every other length and paragraph rule, including the message description on "
              "present_recommendations): 2 or 3 sentences, 40 to 55 words in total, including any closing question. One paragraph. Answer "
              "the question first. Keep the label that says a figure is an estimate. Only a cost breakdown the couple asked for is longer."
              + _NEVER),
    "full": ("ANSWER LENGTH FOR THIS QUESTION (this replaces every other length rule, including the message description on "
             "present_recommendations): the couple asked for detail. Up to 3 short paragraphs separated by one blank line, 120 words in total "
             "at most. First paragraph answers the question. Then the context they need: what the place is, rooms and guest counts, what "
             "each figure covers and its source. Only facts from the tools. Keep the label that says a figure is an estimate." + _NEVER),
}


def block():
    return BLOCKS.get(SHAPE.get(), "")


_JUDGE = re.compile(
    r"\b(?:expensive|inexpensive|pricey|pricier|priciest|affordable|overpriced|underpriced|bargain|steep|splurge|"
    r"(?:good|great|fair|bad|solid) (?:value|deal|price)|value for (?:the )?money|a steal|worth (?:it|the (?:price|money))|"
    r"reasonabl[ey](?:[- ]priced)?|budget[- ]friendly|mid[- ]?(?:range|priced)|(?:high|higher|low|lower|upper|middle) end|"
    r"(?:in|around|near|at) the (?:middle|top|bottom)\b[^.!?]{0,40}?\brange|(?:high|low)[- ]priced|pric(?:ed|ey) (?:high|low)|"
    r"on the (?:high|low|pricier|cheaper) side|(?:above|below|under|over)[- ](?:the )?(?:state |local )?(?:average|median|typical|market)|"
    r"(?:more|less) than (?:average|typical|usual|most)|(?:high|higher|low|lower) than (?:average|typical|usual|most|similar|other)|"
    r"(?:quite|very|fairly|pretty|relatively|unusually) (?:high|low)|premium (?:price|pricing|option)|luxury (?:price|pricing))", re.I)
_CHEAP = re.compile(r"\bcheap(?:er|est)?\b", re.I)
_WHEN = re.compile(r"\b(?:dates?|days?|months?|seasons?|off[- ]peak|weekdays?|fridays?|sundays?|saturdays?|january|february|march|april|may|june|"
                   r"july|august|september|october|november|december|winter|spring|summer|fall)\b", re.I)   # "other dates are often cheaper"
_DECLINES = re.compile(r"\b(?:can['’]?t|cannot|won['’]?t|don['’]?t|not able to|hard to)\s+(?:say|call|judge|rate|tell)\b", re.I)


def judges(sentence):
    """True when this sentence calls a price good or bad (or places it as a verdict)."""
    s = str(sentence or "")
    if _DECLINES.search(s):
        return False
    return bool(_JUDGE.search(s)) or bool(_CHEAP.search(s) and not _WHEN.search(s))


def _words(s):
    return len(str(s).split())


def _paragraphs(text):
    out = []
    for p in re.split(r"\n\s*\n", str(text or "").strip()):
        s = [x.strip() for line in p.split("\n") if line.strip() for x in textsplit.split(line.strip()) if x.strip()]
        if s:
            out.append(s)
    return out


_LABEL = re.compile(r"\bestimate|\bPDF\b|\bTulle data\b", re.I)
_ROOM = re.compile(r"\bseats?\b|\bseated\b|\bcapacity\b", re.I)     # "it seats 110, you have 120" matters more than a trailing extra


def _trim(paras, limit, sentences):
    """Whole sentences only. Kept first: the opening sentence, then the ones saying where a figure comes from, then how many
    it seats, then a closing question, then the rest in order, as far as they fit."""
    flat = [(i, s) for i, p in enumerate(paras) for s in p]
    if sum(_words(s) for _, s in flat) <= limit and (not sentences or len(flat) <= sentences):
        return paras
    last = len(flat) - 1
    rank = sorted(range(len(flat)), key=lambda k: (0 if k == 0 else 1 if _LABEL.search(flat[k][1]) else
                                                   2 if _ROOM.search(flat[k][1]) else
                                                   3 if k == last and flat[k][1].rstrip().endswith("?") else 4, k))
    keep, used = set(), 0
    for k in rank:
        n = _words(flat[k][1])
        if not keep or (used + n <= limit and (not sentences or len(keep) < sentences)):
            keep.add(k)
            used += n
    out = [[] for _ in paras]
    for k, (i, s) in enumerate(flat):
        if k in keep:
            out[i].append(s)
    return [p for p in out if p]


def finish(text, shape):
    """The shown answer, or None = use today's form: when removing judging sentences leaves too little or takes out half
    of it, and for a short answer that is an itemised list. A fuller itemised list (a cost breakdown they asked for) keeps
    its lines; only judging sentences leave it."""
    if not shape or not str(text or "").strip():
        return None
    if _LIST.search(str(text)):
        if shape != "full":
            return None
        lines = [" ".join(x for x in textsplit.split(line.strip()) if not judges(x)) if line.strip() else ""
                 for line in str(text).strip().split("\n")]
        out = re.sub(r"\n{3,}", "\n\n", "\n".join(lines)).strip()
        return out if _words(out) >= max(MIN_WORDS, _words(text) / 2) else None
    paras = _paragraphs(text)
    total = sum(len(p) for p in paras)
    clean = [[s for s in p if not judges(s)] for p in paras]
    clean = [p for p in clean if p]
    left = sum(len(p) for p in clean)
    if not clean or (total - left) * 2 >= total or sum(_words(s) for p in clean for s in p) < MIN_WORDS:
        return None
    if shape == "short":
        flat = [[s for p in clean for s in p]]
        flat = _trim(flat, SHORT_MAX, SHORT_SENTENCES)
        return " ".join(flat[0])
    if len(clean) > FULL_PARAS:
        clean = clean[:FULL_PARAS - 1] + [[s for p in clean[FULL_PARAS - 1:] for s in p]]
    return "\n\n".join(" ".join(p) for p in _trim(clean, FULL_MAX, 0))


def streamed(partial, shape="full"):
    """Words still being written: only finished sentences that pass, so a judging sentence never flashes on screen, cut to
    the same length as the finished answer."""
    text = str(partial or "")
    m = re.search(r"^.*[.!?](?=\s|$)", text, re.S)
    if not m:
        return ""
    paras = [[s for s in p if not judges(s)] for p in _paragraphs(m.group(0))]
    paras = [p for p in paras if p]
    if paras:
        paras = _trim(paras, SHORT_MAX if shape == "short" else FULL_MAX, SHORT_SENTENCES if shape == "short" else 0)
    return "\n\n".join(" ".join(p) for p in paras)
