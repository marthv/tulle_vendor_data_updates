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
_FEEDBACK_ROUTE = re.compile(
    r"\bfeedback\b[^.?!]{0,80}\b(?:under|below|beneath|beside|at the bottom of|on|with|using)\s+(?:this|the|my|that)\s+(?:answer|reply|message|response)\b"
    r"|\b(?:under|below|beneath|beside)\s+(?:this|the|my|that)\s+(?:answer|reply|message|response)\b[^.?!]{0,80}\bfeedback\b"
    r"|\bfeedback\b[^.?!]{0,60}\b(?:team|we|someone)\b[^.?!]{0,30}\bget back to you\b"
    r"|\bthe team will get back to you\b|\bthumbs?[- ]?(?:up|down)\b", re.I)


def drop_feedback_route(text):
    """Drops any sentence that offers the feedback / thumbs-down box as a way to reach the team (it is one-way: nobody answers)."""
    return drop_sentences(text, lambda s: bool(_FEEDBACK_ROUTE.search(s)))


# ------------------------------------------------------------------------------------------------ internal terms never reach a couple
_INTERNAL = re.compile(
    r"\b(?:light|full|free)[- ]detail\b|\bdetail[- ](?:level|mode)\b|\bin (?:light|free|full) mode\b|\b(?:light|free|full)[- ]mode\b"
    r"|\bat the (?:forever|light|free|full) (?:level|detail)\b|\b(?:forever|light|full) level\b"
    r"|\bprice_band\b|\bvendor_ids?\b|\bestimated_lines\b|\bnext_steps?\b|\bsearch_venues\b|\bestimate_cost\b|\bvenue_pricing\b"
    r"|\bpresent_recommendations\b|\bsystem prompt\b|\bmy instructions\b|\btool (?:result|output|call)s?\b|\bDETAIL:\s*(?:LIGHT|FULL|FREE)\b", re.I)


def drop_internal_terms(text):
    """Drops a sentence that names the assistant's own plumbing ("Light-detail bands show rental only", "At the Forever level I can't show
    exact totals", a tool or field name). The couple only ever hears about plans in plan words."""
    return drop_sentences(text, lambda s: bool(_INTERNAL.search(s)))


# ------------------------------------------------------------------------------------------------ a couple with no plan is not told their plan includes anything
_PLAN_CLAIM = re.compile(
    r"\b(?:your|their)\s+(?:current\s+|free\s+)?(?:plan|membership|subscription|access)\b[^.?!]{0,40}\b(?:includes?|covers?|lets|opens?|unlocks?|gives|already)\b"
    r"|\b(?:included|covered)\s+(?:in|with|by)\s+(?:your|their)\s+(?:plan|membership|subscription|access)\b"
    r"|\b(?:your|their)\s+(?:plan|membership|subscription)\s+(?:has|includes)\b", re.I)


def drop_plan_claims(text):
    """For a couple with NO active plan: drops a sentence that says their plan includes / opens / covers something."""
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
_ABOUT_TOTAL = re.compile(r"\b(?:total|estimate|estimates|figure|number|price|all-in|sum)\b|^\W*(?:this|that|it|i)\b", re.I)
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
        if not any(re.search(r"\b" + re.escape(k), low) for k in keys):
            return False
        if _SAYS_ESTIMATED.search(low):
            return False                                                   # already says the line is an estimate
        st, vb = _STATE_NEG.search(s), _VERB_NEG.search(s)
        if not st and not vb:
            return False
        m = st or vb
        if _INCLUDED_IN_OTHER.search(s[m.start():m.end() + 25]) or _FROM_PACKAGE.search(s):
            return False                                                   # "not included in the food minimum" / "excludes X from its package": other claims
        if st:
            return True
        return bool(_ABOUT_TOTAL.search(s))
    return drop_sentences(text, pred)


# ------------------------------------------------------------------------------------------------ a capacity claim never contradicts the data
_GUESTS_N = re.compile(r"\b(\d{2,4}(?:,\d{3})?)\s*(?:guests?|people|attendees)\b", re.I)
_FIT_VERB = re.compile(r"\b(?:fits?|fit in|seats?|accommodates?|holds?|handles?|works?|can take|is big enough|are big enough|have room)\b", re.I)
_NEG_FIT = re.compile(r"\b(?:not|n'?t|no|never|cannot|too (?:small|few|many)|exceed\w*|beyond|short of|over capacity|instead of|rather than|only (?:seats?|holds?|fits?) \d|up to)\b", re.I)


def drop_capacity_contradictions(text, venues):
    """venues = [(name, max seated capacity)] from the tool data. A sentence that puts N guests in a venue it names, where N is more than that
    venue's capacity, is dropped (12-12 turn 5406: "Your 500 guests only fit 26 Bridge and Industry City" - Industry City seats 400). A
    sentence that says it does NOT fit (or quotes the capacity itself) stays."""
    vs = [(str(n), int(cap)) for n, cap in venues or [] if n and isinstance(cap, (int, float)) and cap > 0]
    if not vs:
        return text, []

    def pred(s):
        ns = [int(x.replace(",", "")) for x in _GUESTS_N.findall(s)]
        if not ns or not _FIT_VERB.search(s):
            return False
        # sentences that quote capacity ("seats up to 400") or say it does not fit are fine
        if _NEG_FIT.search(s):
            return False
        n = max(ns)
        low = " " + " ".join(c2._norm(s)) + " "
        for name, cap in vs:
            nn = " ".join(c2._norm(name))
            if nn and (" " + nn + " ") in low and n > cap and not re.search(r"\b%d\b" % cap, s.replace(",", "")):
                return True                                                # (a sentence that quotes the venue's real capacity is informed: kept)
        return False
    return drop_sentences(text, pred)


# ------------------------------------------------------------------------------------------------ a made-up dollar figure is not shown
def drop_unsupported_figures(text, figures):
    """`figures` = the dollar figures the guard found in no tool result (agent.unsupported_figures). The guard bounced the model once; if the
    second draft still carries one, the sentence is dropped rather than shown."""
    figs = [str(f) for f in figures or [] if f]
    if not figs:
        return text, []
    return drop_sentences(text, lambda s: any(f in s for f in figs))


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
