"""REC_CORE_V2 round three (2026-12-12): the final guard, and the last drop-only data checks.

Three reviews in a row found post-processors damaging good replies (deleting the answer, the venue name, or the whole reply). The rule here:

  * a post-processor may remove a sentence only when a DATA check proves it false or forbidden, never on a phrase match alone;
  * no post-processor may leave a reply empty, without its first answering sentence, or without the venue name it was about.

`guard` enforces the second rule for every reply, whatever the individual checks did: when the processed text would lose the first sentence,
lose more than a third of the sentences, or have none left (or lose every venue name the reply was about), the reply is returned as the model
wrote it, minus only hard-rule violations (`hard`: internal terms, a dollar figure found in no tool result), and the event is logged
(`usage["v2_diag"]["fallback_guard"]` carries a code, never text).

Pure helpers, no network. Reached only when config.CORE_V2 is on.
"""
import re

import core_v2c as c2
import core_v2e as e2


def _norm_s(s):
    return " ".join(str(s or "").split())


def sentence_list(text):
    """Every sentence of a reply (list lines count as one each), whitespace-normalised, in order."""
    out = []
    for par in re.split(r"\n\s*\n", (text or "").strip()):
        lines = par.split("\n")
        if len(lines) > 1 and any(re.match(r"^\s*(?:[-*•]|\d+[.)])\s", l) for l in lines):
            out.extend(_norm_s(l) for l in lines if l.strip())
        else:
            out.extend(_norm_s(s) for s in c2._sentences(par.replace("\n", " ")) if s.strip())
    return out


def _names_in(text, names):
    t = " " + " ".join(c2._norm(text)) + " "
    hit = []
    for n in names or []:
        nn = " ".join(c2._norm(n))
        if nn and (" " + nn + " ") in t:
            hit.append(n)
    return hit


def _violation(hs, ps, base_text, processed_text, names):
    """"" when `processed` keeps the first sentence of the base, loses at most a third of its sentences and still names the venue; else a code."""
    if not hs:
        return ""
    if not ps:
        return "empty"
    pset = set(ps)
    if hs[0] not in pset:
        return "first"
    gone = [s for s in hs if s not in pset]
    if len(gone) * 3 > len(hs):
        return "over_third"
    named = _names_in(base_text, names)
    if named and not _names_in(processed_text, named):
        return "venue_name"
    return ""


def guard(base, processed, hard=None, names=()):
    """(text, code). `base` = the model's text; `processed` = what ALL the checks left (the drop checks and the hard rules together);
    `hard(base)` = base minus only hard-rule violations (an internal term, a dollar figure found in no tool result). Returns `processed` and ""
    when it keeps the first sentence, loses at most a third of the sentences and still names the venue it was about; else a code
    (empty / first / over_third / venue_name) and the model's own reply with only the hard-rule violations taken out.
    Round 4: the hard rules are part of what the guard judges (they run in the same chain, and the fallback is the same text with only them applied),
    but a sentence a hard rule removes never counts against the processors: those two rules are the owner's standing rules (no internal wording, no
    figure the data does not hold, so no exact vendor price for a lower tier), and a reply whose FIRST sentence is such a violation must not get it
    back. What changed is that they are now precise (parsed numbers, whole identifiers) so that they no longer remove true sentences."""
    hard = hard or (lambda t: t)
    hb = hard(base or "")
    hs, ps = sentence_list(hb), sentence_list(processed or "")
    code = _violation(hs, ps, hb, processed, names)
    return (processed, "") if not code else (hb, code)


# ------------------------------------------------------------------------------------------------ venue cards
def cards_decision(has_cards, searched, allowed, kind=""):
    """(drop, reason, kept_over_advice). The default is to KEEP the cards. They are dropped only when the turn ran NO venue search and
    core_v2.cards_allowed says the message is advice / off-topic and names none of them. A search that ran and returned venues keeps its cards even
    when the question is phrased as advice ("What are rooftop spots in Chicago like for 120?"). A site-help turn is handled where it is decided."""
    if not has_cards or allowed:
        return False, "", False
    if searched:
        return False, "", True
    return True, "no_search_" + (str(kind) or "other"), False


# ------------------------------------------------------------------------------------------------ the feedback box is not a reply channel
def is_feedback_promise(sentence):
    """True when ONE sentence both mentions the feedback box / thumbs and promises that someone will reply (core_v2c.is_feedback_promise).
    "Couples give the venue a thumbs up in reviews" is not one: it makes no promise."""
    return c2.is_feedback_promise(sentence)


def drop_feedback_promise(text):
    return e2.drop_sentences(text, is_feedback_promise)


# ------------------------------------------------------------------------------------------------ a budget tier claim the data contradicts
_TIER_WORDS = r"(?:leanest|minimalist)\s+(?:tier|level|wedding|estimate|option|version|budget)|\bleanest\b"
_COVERS = r"(?:covers?|fits?|works? for|is enough for|affords?|gets? you|buys?|pays? for|only covers?)"
_NEGATED = re.compile(r"\b(?:not|never|no|cannot|can'?t|doesn'?t|don'?t|isn'?t|won'?t|falls? short|short of|below|under|less than|short)\b", re.I)
_GUEST_MENTION = re.compile(r"\b\d[\d,]*\s+(?:guests?|people)\b", re.I)


def drop_false_tier_claim(text, position):
    """DATA check: `position` (core_v2c.budget_position) says the couple's budget is BELOW the minimalist tier. A sentence that says the budget
    (or its dollar amount) covers / fits / buys the leanest tier is then false and is dropped whole. A negated sentence ("does not cover
    even the leanest tier") is the true statement and stays. Never rewrites. Returns (text, dropped)."""
    if not position or "does not cover even that" not in position:
        return text, []
    m = re.search(r"\$\s?[\d,]+", position)
    amount = re.escape(m.group(0).replace(" ", "")) if m else r"\$[\d,]+"
    kk = ""
    if m:
        n = int(re.sub(r"[^\d]", "", m.group(0)) or 0)
        if n and n % 1000 == 0:
            kk = r"|\$%dk" % (n // 1000)
    subj = re.compile(r"(?:\bbudget\b|%s%s)" % (amount, kk), re.I)
    covers, tier = re.compile(r"\b%s\b" % _COVERS, re.I), re.compile(_TIER_WORDS, re.I)

    def pred(s):
        # round 4: the tier must be named as a tier ("the minimalist tier", "the leanest option"), and a sentence about another guest count is a
        # what-if the position (worked out at the couple's own count) says nothing about
        return bool(subj.search(s) and covers.search(s) and tier.search(s) and not _NEGATED.search(s) and not _GUEST_MENTION.search(s))
    return e2.drop_sentences(text, pred)


# ------------------------------------------------------------------------------------------------ the closing question
def split_closing(text):
    """(body, question) where question is the closing question sentence ("" if none) and body is everything before it (the short plain
    sentence that may follow the question stays attached to the question's side). Never empties the body: with one sentence only, ("", "")."""
    q = c2.closing_question(text)
    if not q:
        return text, ""
    i = (text or "").rfind(q)
    if i <= 0:
        return text, ""
    return text[:i].rstrip(), text[i:].strip()


def _known_text(names):
    return " " + " ".join(c2._norm(" ".join(str(n) for n in names if n))) + " "


def question_names_unseen_venue(q, candidates, known_names, body=""):
    """DATA check: `candidates` are venues that exist in THIS turn's tool results; a candidate named in the closing question that is in no card, no
    earlier turn's cards, no earlier message and not in the reply body was never shown to the couple. (4797: "Want to compare Nassau Inn and Morven
    Museum & Garden side by side?" - Morven was a search result that was never shown.) A name that is no venue from the data (a city, a state) is
    never a candidate, so "New York" in a question is not read as a venue."""
    qn = " " + " ".join(c2._norm(q)) + " "
    kn = _known_text(list(known_names or []) + [body])
    for n in candidates or []:
        nn = " ".join(c2._norm(n))
        if len(nn) >= 4 and (" " + nn + " ") in qn and (" " + nn + " ") not in kn:
            return True
    return False


_Q_GUESTS = re.compile(r"\b(\d{2,4}(?:,\d{3})?)\s*(?:guests?|people|attendees)\b", re.I)
_WHAT_IF = re.compile(r"\b(?:what if|what would|would (?:it|that)|instead|different|another|if (?:you|we)|compare|other guest|more guests|fewer guests|bigger|smaller|larger|would cost|would it cost|would that cost|could|might)\b", re.I)


def question_offers_other_guest_count(q, guests, data_numbers=()):
    """DATA check: the couple's guest count is `guests`; the closing question offers venues / costs for a DIFFERENT count without saying it
    is a what-if (7820: asked about 100 guests, offered "Florida venues for 150 guests"). A what-if offer ("What if we invite 130?") stays."""
    try:
        g = int(guests or 0)
    except (TypeError, ValueError):
        return False
    if g <= 0:
        return False
    ns = [int(x.replace(",", "")) for x in _Q_GUESTS.findall(q or "")]
    if any(n in set(data_numbers or ()) for n in ns):
        return False                           # round 4: a count the tool data itself carries (a venue's guest minimum, a break-even count) is not invented
    return bool(ns) and all(n != g for n in ns) and not _WHAT_IF.search(q or "")


def drop_bad_closing_question(text, known_names, guests, candidates=(), step_chips=(), data_numbers=()):
    """Drops the closing question when it names a venue never shown or offers a different guest count. Never empties the reply (the body must
    remain). A question that is the server's own next step is left alone (it is built from data). Returns (text, reason or "")."""
    body, q = split_closing(text)
    if not q or not body.strip():
        return text, ""
    if any(q.lower().strip("? ") == str(s).lower().strip("? ") for s in step_chips or []):
        return text, ""
    if question_names_unseen_venue(q, candidates, known_names, body):
        return body, "unseen_venue"
    if question_offers_other_guest_count(q, guests, data_numbers):
        return body, "guest_count"
    return text, ""


# ------------------------------------------------------------------------------------------------ the upsell never opens the reply
_FOREVER = re.compile(r"\bforever\b", re.I)


def upsell_after_answer(text):
    """The Forever line never opens the reply (`_upsell_not_first`) and never ends it (core_v2g.forever_not_last). Reorder only."""
    import core_v2g
    return core_v2g.forever_not_last(_upsell_not_first(text))


def _upsell_not_first(text):
    """REORDER only (no sentence is removed or changed): when the FIRST sentence is the Forever upsell and answer sentences follow it, it moves
    to just before the closing question (or to the end when there is none). (6414: "Forever unlocks the exact prices..." opened the reply.)"""
    paras = [p for p in re.split(r"\n\s*\n", (text or "").strip()) if p.strip()]
    ss = sentence_list(text)
    if len(ss) < 2 or not _FOREVER.search(ss[0]) or ss[0].rstrip().endswith("?"):
        return text
    if not any(not _FOREVER.search(s) and not s.rstrip().endswith("?") for s in ss[1:]):
        return text                                           # nothing but the upsell and a question: leave it
    first = ss[0]
    rest_text = (text or "").strip()
    i = rest_text.find(first)
    if i != 0:
        return text
    rest = rest_text[len(first):].lstrip()
    body, q = split_closing(rest)
    if q and body.strip():
        return body.rstrip() + "\n\n" + first + "\n\n" + q
    return rest.rstrip() + "\n\n" + first


# ------------------------------------------------------------------------------------------------ a planning rule of thumb must say it is one (log only)
_RULE_SHAPE = re.compile(r"\bvenue (?:plus|and|\+) (?:food|catering)\b[^.?!]*\$\s?\d|\$\s?\d[^.?!]*\bvenue (?:plus|and|\+) (?:food|catering)\b"
                         r"|\b40\s*(?:-|\u2013|to)\s*50\s*(?:%|percent)", re.I)
_LABELLED = re.compile(r"\brule[- ]of[- ]thumb\b|\brule of thumb\b|\bgeneral (?:guidance|rule)\b|\bcommon(?:ly)? (?:rule|guideline|split)\b", re.I)


def unlabelled_rule_of_thumb(text):
    """LOG ONLY: a sentence that states the venue-plus-food share of a budget (a dollar range "toward venue plus food", or "40-50%") without calling
    it a rule of thumb. Nothing is changed; the prompt asks the model to label it (core_v2c.PLAIN_WORDS_NOTE)."""
    return [s for s in sentence_list(text) if _RULE_SHAPE.search(s) and not _LABELLED.search(s)]


# ------------------------------------------------------------------------------------------------ measurement (ids and counts only)
def diag(*, cards_dropped=False, cards_reason="", cards_kept_over_advice=False, dropped=None, site_help=False, site_help_ignored=False,
         fallback_guard="", closing_dropped="", rule_of_thumb_unlabelled=False):
    """The ids-only record of what V2 did to one reply: no sentence, no venue name, no free text."""
    return {"cards_dropped": bool(cards_dropped), "cards_reason": str(cards_reason or "")[:32],
            "cards_kept_over_advice": bool(cards_kept_over_advice),
            "dropped": {str(k)[:32]: int(v) for k, v in (dropped or {}).items() if v},
            "site_help": bool(site_help), "site_help_ignored": bool(site_help_ignored),
            "fallback_guard": str(fallback_guard or "")[:16], "closing_dropped": str(closing_dropped or "")[:16],
            "rule_of_thumb_unlabelled": bool(rule_of_thumb_unlabelled)}


def diag_props(d):
    """Flat Mixpanel properties for the existing rec_server_request event."""
    if not isinstance(d, dict):
        return {}
    return {"v2_cards_dropped": bool(d.get("cards_dropped")), "v2_cards_reason": d.get("cards_reason") or "",
            "v2_cards_kept_over_advice": bool(d.get("cards_kept_over_advice")), "v2_dropped": dict(d.get("dropped") or {}),
            "v2_site_help": bool(d.get("site_help")), "v2_site_help_ignored": bool(d.get("site_help_ignored")),
            "v2_fallback_guard": d.get("fallback_guard") or "", "v2_closing_dropped": d.get("closing_dropped") or "",
            "v2_rule_of_thumb_unlabelled": bool(d.get("rule_of_thumb_unlabelled"))}
