"""REC_CORE_V2 second fix round (2026-12-12): checks that only DROP a sentence, never rewrite one.

Why this module exists: the first two rounds used keyword detectors and sentence rewriters. Each kept passing the builder's own cases and failing a
reviewer's fresh ones (garbled sentences, wrong numbers written onto cards, venue questions treated as site help). The rule for this module:
a reply left as the model wrote it is better than one a regex garbled, so every function here either leaves the text alone or removes whole
sentences, returns what it removed (for the usage log), and never keeps a half sentence. Pure helpers, no network. Reached only when
config.CORE_V2 is on.
"""
import json
import re

import core_v2c as c2

# ------------------------------------------------------------------------------------------------ the drop helper


def drop_sentences(text, pred):
    """(new_text, [dropped sentences]). Paragraph breaks and list lines stay; a sentence is removed whole when pred(sentence) is true. If
    everything would go, the original text is returned (an empty answer is worse than an imperfect one)."""
    src = (text or "")
    if not src.strip():
        return src, []
    dropped, pars = [], []
    for par in re.split(r"\n\s*\n", src.strip()):
        lines = par.split("\n")
        if len(lines) > 1 and any(re.match(r"^\s*(?:[-*•]|\d+[.)])\s", l) for l in lines):
            keep = []
            for l in lines:
                if l.strip() and pred(l):
                    dropped.append(l.strip())
                else:
                    keep.append(l)
            if keep:
                pars.append("\n".join(keep))
            continue
        ss = c2._sentences(par.replace("\n", " "))
        kept = []
        for s in ss:
            if pred(s):
                dropped.append(s.strip())
            else:
                kept.append(s)
        if kept:
            pars.append(" ".join(kept))
    if not dropped:
        return src, []
    out = "\n\n".join(pars)
    if not out.strip():
        return src, []
    return out, dropped


# ------------------------------------------------------------------------------------------------ the thumbs-down box is not a contact route
def drop_feedback_route(text, names=()):
    """12-12 round 3: drops only a sentence that BOTH mentions the feedback box / thumbs AND promises a reply ("Send us feedback with the form and
    someone will reply within a day"). The thumbs-down box is one-way: nobody answers it. A sentence that merely says "couples give the venue a
    thumbs up in reviews" makes no promise and stays."""
    return drop_sentences(text, lambda s: c2.is_feedback_promise(s, names))


# ------------------------------------------------------------------------------------------------ internal terms never reach a couple
_INTERNAL = re.compile(
    r"\b(?:light|free)[- ]detail\b|\bdetail[- ](?:level|mode)\b|\bforever (?:level|detail)\b"
    r"|\bprice_band\b|\bvenue_fee_range\b|\bestimate_(?:label|guests|total)\b|\bmax_capacity_seated\b|\bvendor_ids?\b|\bestimated_lines\b|\bnext_steps?\b|\bsearch_venues\b|\bestimate_cost\b|\bvenue_pricing\b"
    r"|\bpresent_recommendations\b|\bsystem prompt\b|\bmy instructions\b|\btool (?:result|output|call)s?\b", re.I)
# case-sensitive on purpose: the context's own marker "DETAIL: LIGHT" (not the ordinary word "detail")
_INTERNAL_MARK = re.compile(r"\bDETAIL:\s*(?:LIGHT|FULL|FREE)\b")
# "mode" / "level" are ordinary words ("a light mode for the ceremony", "a full level below the parking area"); they are the assistant's plumbing only
# when it is speaking about ITSELF: a first-person "I" in the same sentence ("I'm in light mode so I can't show it", "At the light level I show bands").
_INTERNAL_SELF = re.compile(r"\b(?:light|free|full)[- ](?:mode|level)\b", re.I)
_FIRST_PERSON = re.compile(r"\bI(?:'m|'ll|'d|'ve| am| can| cannot| can't| don't| won't| show| only| only)?\b|\bmy (?:light|free|full)\b")


def drop_internal_terms(text):
    """Drops a sentence that names the assistant's own plumbing ("Light-detail bands show rental only", "At the Forever level I can't show
    exact totals", a tool or field name). The couple only ever hears about plans in plan words. Round 4: only terms nothing else in English uses.
    "full level", "light mode", "free mode" and "full-detail" were removed (a reviewer's true sentences "The barn sits a full level below the
    parking area" and "The planner sends a full-detail itinerary card" were dropped by them)."""
    return drop_sentences(text, lambda s: bool(_INTERNAL.search(s) or _INTERNAL_MARK.search(s) or (_INTERNAL_SELF.search(s) and _FIRST_PERSON.search(s))))


# ------------------------------------------------------------------------------------------------ a couple with no plan is not told their plan includes anything
_PLAN_CLAIM = re.compile(
    r"\byour\s+(?:current\s+)?(?:plan|membership|subscription)\b[^.?!]{0,40}\b(?:includes?|covers?|lets|opens?|unlocks?|gives|already|has)\b"
    r"|\b(?:included|covered)\s+(?:in|with|by)\s+your\s+(?:plan|membership|subscription)\b", re.I)


def drop_plan_claims(text):
    """For a couple with NO active plan (the data: no paid access): drops a sentence that says YOUR plan / membership / subscription includes /
    opens / covers something. Round 4: "their ..." (a venue's or other couples') and "your access ..." ("your access road") no longer match."""
    return drop_sentences(text, lambda s: bool(_PLAN_CLAIM.search(s)))


# ------------------------------------------------------------------------------------------------ "not included" when the data says it is
_LINE_WORDS = {"ceremony on site": ["ceremony"], "ceremony": ["ceremony"], "rental fee": ["rental", "venue fee", "site fee"], "rental": ["rental", "venue fee", "site fee"],
               "food and drink": ["food", "catering", "f&b", "drink"], "service charge": ["service charge", "service fee", "admin fee"],
               "gratuity": ["gratuity", "tip"], "tax": ["tax"]}
_STATE_NEG = re.compile(r"\b(?:(?:is|are|was|were)\s+)?(?:not|never)\s+(?:been\s+)?(?:included|counted|covered|part of)\b"
                        r"|\b(?:isn'?t|aren'?t|wasn'?t|weren'?t)\s+(?:included|counted|covered|part of)\b"
                        r"|\bnot in (?:the|this|that|your)\s+(?:total|figure|estimate|number|price)\b|\bnot factored in\b"
                        r"|\b(?:so|is|are|was|were|been|be|and)\s+(?:excluded|left out|omitted)\b", re.I)
_VERB_NEG = re.compile(r"\b(?:excludes?|excluded|doesn'?t include|does not include|do not include|don'?t include|leaves?\s+(?:\w+\s+){0,3}out|"
                       r"left\s+(?:\w+\s+){0,3}out|omits?|omitted)\b", re.I)
_TOTAL_WORD = re.compile(r"\b(?:total|estimate|estimates|figure|all-in|sum)\b|\bthe (?:number|price)\b|^\W*(?:this|that|it)\b", re.I)
_INCLUDED_IN_OTHER = re.compile(r"\b(?:included|counted|covered|part of)\s+in\s+(?:the|its|their|your|this|that|these)\s+(?!total\b|estimate\b|figure\b|number\b|price\b|cost\b)", re.I)
_SAYS_ESTIMATED = re.compile(r"\bmarket estimate\b|\bestimated\b|\ban estimate\b|\bestimate for\b|\bincludes? (?:a|an|the) estimate|\bare estimates?\b|\bis an estimate\b")
_FROM_PACKAGE = re.compile(r"\bfrom\s+(?:its|their|the|this)\s+(?:package|packages|price|prices|rate|rates|pricing|menu|quote|contract)\b", re.I)


def _keys_for(estimated_lines):
    out = []
    for line in estimated_lines or []:
        ln = str(line).strip().lower()
        for k in _LINE_WORDS.get(ln, [ln] if ln else []):
            if k and k not in out:
                out.append(k)
    return out


def drop_false_not_included(text, estimated_lines):
    """The data says these lines ARE in the total (as a market estimate). A sentence that names one of them and says it is not included /
    excluded / left out of the total or estimate is false: it is dropped (never rewritten). A sentence about something else being 'not
    included in the food minimum', or one that already says the line is estimated, stays."""
    keys = _keys_for(estimated_lines)
    if not keys:
        return text, []

    def pred(s):
        low = s.lower()
        hit = [k for k in keys if re.search(r"\b" + re.escape(k), low)]
        if not hit:
            return False
        if _SAYS_ESTIMATED.search(low):
            return False                                                   # already says the line is an estimate
        st, vb = _STATE_NEG.search(s), _VERB_NEG.search(s)
        if not st and not vb:
            return False
        m = st or vb
        if _INCLUDED_IN_OTHER.search(s[m.start():m.end() + 25]) or _FROM_PACKAGE.search(s):
            return False                                                   # "not included in the food minimum" / "excludes X from its package": other claims
        if _TOTAL_WORD.search(s):
            return True                                                    # "the total does not include the ceremony fee": about the total
        # round 4: without a word that says it is about the TOTAL, the line itself must be the grammatical subject ("The ceremony fee isn't
        # included"). "Ceremony chairs are not included", "Tips for the bartenders are not included in any package" are about something else.
        return bool(st) and any(re.search(r"\b" + re.escape(k) + r"s?(?:\s+(?:on site|fee|fees|line|cost|costs|charge|charges|amount|portion|part|price))?\s+"
                                          r"(?:is|are|was|were|isn'?t|aren'?t|wasn'?t|weren'?t|has|have|not|never)\b", low) for k in hit)
    return drop_sentences(text, pred)


# ------------------------------------------------------------------------------------------------ a capacity claim never contradicts the data
_GUESTS_N = re.compile(r"\b(\d{2,4}(?:,\d{3})?)\s*(?:guests?|people|attendees)\b", re.I)
_FIT_VERB = re.compile(r"\b(?:fits?|fit in|seats?|accommodates?|holds?|handles?|works?|can take|is big enough|are big enough|have room)\b", re.I)
_NEG_FIT = re.compile(r"\b(?:not|n'?t|no|never|cannot|too (?:small|few|many)|exceed\w*|beyond|short of|over capacity|instead of|rather than|only (?:seats?|holds?|fits?) \d|up to)\b", re.I)


_CLAUSE_SPLIT = re.compile(r"[,;:\u2014]|\s-\s|\s+(?:but|while|whereas|though)\s+")


def drop_capacity_contradictions(text, venues):
    """venues = [(name, max seated capacity)] from the tool data. A sentence that puts N guests in a venue it names, where N is more than that
    venue's capacity, is dropped (12-12 turn 5406: "Your 500 guests only fit 26 Bridge and Industry City" - Industry City seats 400). A
    sentence that says it does NOT fit (or quotes the capacity itself) stays.
    Round 4: the guest number and the venue must sit in the SAME clause (commas, semicolons, colons and "but" end a clause), and when a clause
    carries several guest numbers each venue takes the NEAREST one. "Industry City works for your 300 guests, and 26 Bridge holds 500 people"
    pairs 300 with Industry City and 500 with 26 Bridge: nothing is contradicted."""
    vs = [(str(n), int(cap)) for n, cap in venues or [] if n and isinstance(cap, (int, float)) and cap > 0]
    if not vs:
        return text, []

    def clause_bad(cl, carried=None):
        nums = [(m.start(), int(m.group(1).replace(",", ""))) for m in _GUESTS_N.finditer(cl)]
        if not nums and carried:
            nums = [(0, carried)]           # "For 500 guests, Industry City works": the one count of the sentence belongs to the clause with the verb
        if not nums or not _FIT_VERB.search(cl) or _NEG_FIT.search(cl):
            return False
        low = " " + " ".join(c2._norm(cl)) + " "
        for name, cap in vs:
            nn = " ".join(c2._norm(name))
            if not nn or (" " + nn + " ") not in low:
                continue
            at = cl.lower().find(name.lower())
            pos = at if at >= 0 else 0
            n = min(nums, key=lambda t: abs(t[0] - pos))[1]
            if n > cap and not re.search(r"\b%d\b" % cap, cl.replace(",", "")):
                return True
        return False

    def pred(s):
        if not _GUESTS_N.search(s):
            return False
        counts = {int(x.replace(",", "")) for x in _GUESTS_N.findall(s)}
        carried = next(iter(counts)) if len(counts) == 1 else None
        return any(clause_bad(cl, carried) for cl in _CLAUSE_SPLIT.split(s))
    return drop_sentences(text, pred)


# ------------------------------------------------------------------------------------------------ a made-up dollar figure is not shown
_DOLLAR_TOKEN = re.compile(r"\$\s?(\d{1,3}(?:,\d{3})+|\d+)(\.\d+)?\s?([kK]\b)?")


def _fig_value(tok):
    m = _DOLLAR_TOKEN.search(str(tok or ""))
    if not m:
        return None
    v = float(m.group(1).replace(",", "") + (m.group(2) or ""))
    return v * 1000 if m.group(3) else v


def drop_unsupported_figures(text, figures):
    """`figures` = the dollar figures the guard found in no tool result (agent.unsupported_figures). The guard bounced the model once; if the
    second draft still carries one, the sentence is dropped rather than shown. Round 4: compared as PARSED NUMBERS, never as text - "$20" must not
    match inside "$20,000" (a reviewer's true sentence "Your $20,000 budget..." was dropped when only "$20" was unsupported)."""
    bad = [v for v in (_fig_value(f) for f in figures or []) if v is not None]
    if not bad:
        return text, []

    def pred(s):
        return any(v == b for v in (_fig_value(m.group(0)) for m in _DOLLAR_TOKEN.finditer(s)) for b in bad)
    return drop_sentences(text, pred)


# ------------------------------------------------------------------------------------------------ a trailing "anything else?" with nothing in it
_FILLER_TAIL = re.compile(r"\b(?:anything else|let me know|feel free|happy to help|is there anything|any other questions|don'?t hesitate)\b", re.I)
_FILLER_WORDS = set("""a an the and or of to for on in at by with from your you our we us i me my is are be it its this that these those do does
did can could would will shall should may might if when any anything else other more further let know feel free happy help glad ask asks asking
questions question hesitate reach out need needs like want wants have has there here so just also please thanks thank back again soon time
tell say share send over touch contact get need about whatever else's more""".split())


def drop_generic_tail(text):
    """(text, dropped). Drops the LAST sentence when it is a "let me know / anything else / feel free" closer that carries nothing: once the closer
    phrase and filler words are taken out, at most one word is left. "Feel free to bring your own caterer at Bramble Barn, which waives its
    kitchen fee." keeps its caterer and its kitchen fee, so it stays (round 4; the old check dropped it)."""
    ss = c2._sentences((text or "").strip().replace("\n", " "))
    if len(ss) < 2:
        return text, []
    last = ss[-1].strip()
    if last.endswith("?") or not _FILLER_TAIL.search(last):
        return text, []
    left = [w for w in re.findall(r"[a-z']+", _FILLER_TAIL.sub(" ", last.lower())) if w not in _FILLER_WORDS]
    if len(left) > 1 or re.search(r"\d|\$", last):
        return text, []
    i = text.rstrip().rfind(last)
    if i <= 0 or len(text[:i].strip()) < 40:
        return text, []
    return text[:i].rstrip(), [last]


# ------------------------------------------------------------------------------------------------ a card's range is checked, not rewritten (log only)
_RANGE = re.compile(r"\$\s?(\d[\d,]*)\s?([kK]?)\s?(?:-|–|to)\s?\$?\s?(\d[\d,]*)([kK]?)")


def card_range_mismatches(reason, est):
    """A LOG-ONLY check (12-12 round 2: the rewriter was removed). Returns the dollar ranges a card's reason carries that differ from the card's
    own band by more than $1K at either end when the range sits next to the words rental / venue fee / band. Nothing is changed."""
    if not isinstance(est, dict) or not est.get("low") or not est.get("high") or not isinstance(reason, str):
        return []
    lo, hi = int(est["low"]), int(est["high"])
    out = []
    for m in _RANGE.finditer(reason):
        a, b = c2._k(m.group(1), m.group(2)), c2._k(m.group(3), m.group(4) or m.group(2))
        if (round(a / 1000), round(b / 1000)) == (round(lo / 1000), round(hi / 1000)):
            continue
        near = reason[max(0, m.start() - 40):m.end() + 20].lower()
        if re.search(r"\b(?:rental|venue fee|site fee)\b", near):
            out.append({"range": m.group(0), "band": [lo, hi]})
    return out


# ------------------------------------------------------------------------------------------------ site help: only the model's own flag, acted on narrowly
def site_help_applies(flag, vendor_ids, tools_used):
    """The model set site_help=true on its answer. The server acts on it only when the turn was NOT a venue turn at all: the answer names no
    vendor, and no tool other than present_recommendations ran. Anything else is treated as an ordinary answer (a false positive would cost the
    couple their venue cards; a miss only costs the contact line)."""
    if flag is not True:
        return False
    if vendor_ids:
        return False
    return all(str(t) == "present_recommendations" for t in tools_used or [])
