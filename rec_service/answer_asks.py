"""Two answer changes of spec 2026-12-27 "once they arrive". Pure.
REC_ANSWER_COUNT (slice 2): give the number of venues asked for, up to ten.
REC_ANSWER_VENUE_FIRST (slice 3): when nothing fits, the venue comes first and the budget caveat after."""
import re

MOST = 10

_WORDS = {"four": 4, "five": 5, "six": 6, "seven": 7, "eight": 8, "nine": 9, "ten": 10, "eleven": 11, "twelve": 12,
          "fifteen": 15, "twenty": 20, "a dozen": 12, "dozen": 12}
_N = r"(?P<n>\d{1,3}|a dozen|%s)" % "|".join(w for w in _WORDS if " " not in w)
_THINGS = r"(?:venues?|options?|choices|places|spots|recommendations|suggestions|picks)"
_ASK = r"(?:show|list|give|see|send|find|want|get|need|name)"
_NOT_A_COUNT = r"(?!\s*(?:guests|people|ppl|miles?|minutes|hours|months|years|k\b|,\d|/|%|:))"
_ALL = [re.compile(p, re.I) for p in (
    r"^\s*(?:show\s+)?all(?:\s+(?:of\s+)?(?:them|those))?(?:\s+please)?[\s.!?]*$",
    r"\b%s\b[^.?!\n]{0,30}?\ball\b(?![\s-]*(?:in\b|inclusive|day))(?:\s+(?:of\s+)?(?:the\s+|those\s+|your\s+)?"
    r"(?:[\w/]+\s+){0,3}?%s\b|\s+of\s+(?:them|those|these)\b)" % (_ASK, _THINGS),
    r"^\s*all(?![\s-]*(?:in\b|inclusive|day))\s+(?:of\s+)?(?:the\s+)?(?:[\w/]+\s+){0,2}?%s\b" % _THINGS,
)]
_NUM = [re.compile(p, re.I) for p in (
    r"\b(?:top|best)\s+%s\b%s" % (_N, _NOT_A_COUNT),
    r"(?<![$\d,.])\b%s\s+(?:(?:more|other|different)\s+)?(?:[a-z-]+\s+){0,2}?%s\b" % (_N, _THINGS),
    r"\b(?:give|show|send|list|name)\s+(?:me\s+|us\s+)?%s\b%s" % (_N, _NOT_A_COUNT),
)]
_SENT = re.compile(r"(?<=[.!?])\s+(?=[A-Z$\"(0-9])")
_CAVEAT = re.compile(r"\b(?:nothing|none(?: of (?:them|these|those))?|no (?:venues?|options?))\b[^.!?]{0,60}\b(?:fits?|"
                     r"comes? (?:in )?under|within|under)\b|\b(?:over|above|beyond|exceeds?) (?:your |the |that )?budget\b|"
                     r"\b(?:doesn'?t|don'?t|won'?t|can'?t) (?:quite )?fit\b|\bbudget\b[^.!?]{0,40}\b(?:tight|stretch)\b|"
                     r"^(?:with|at|on|for) (?:a |your |that )?\$[\d,]+k?\b[^.!?]{0,60}\bbudget\b|\bhalf of (?:your|the)\b",
                     re.I)
_CLOSEST = re.compile(r"\b(?:closest|cheapest|lowest|nearest)\b", re.I)
_LEANS_BACK = re.compile(r"^(?:it|its|that|this|those|these|they|but|so|instead|also|however|and|still|though|or|"
                         r"either|both)\b", re.I)


def asked_count(text):
    """How many venues the couple asked for, when it is more than the usual three: 4..10 ("all" = 10). 0 = no number."""
    t = " ".join(str(text or "").split())
    for rx in _NUM:
        m = rx.search(t)
        if m:
            w = m.group("n").lower()
            n = int(w) if w.isdigit() else _WORDS[w]
            return min(n, MOST) if n > 3 else 0
    return MOST if any(rx.search(t) for rx in _ALL) else 0


def top_up(cards, pool, seen, prior, limit):
    """The model showed fewer than asked: add the next venues of the SAME search (its filters), none shown before."""
    if not cards:
        return cards                  # a question or an advice answer: never attach a list to it
    have = {c.get("vendor_id") for c in cards} | set(prior or ())
    out = list(cards)
    for vid in pool:
        if len(out) >= limit:
            break
        if vid in seen and vid not in have and seen[vid].get("vendor_id") not in have:
            out.append(dict(seen[vid], reason=""))
            have |= {vid, seen[vid].get("vendor_id")}
    return out


def count_line(text, shown, asked):
    """Fewer than they asked for: say how many there are."""
    if not asked or not shown or shown >= asked:
        return text
    return "%s\n\nThat's all %d I found for this search." % (str(text or "").rstrip(), shown)


def sentences(text):
    return [s for p in str(text or "").split("\n") for s in _SENT.split(p) if s.strip()]


def _mentions(sentence, names):
    s = sentence.lower()
    for n in names:
        n = str(n or "").lower().strip()
        short = re.sub(r"^the\s+", "", n)
        if short and short in s:
            return True
    return False


def venue_first(text, names):
    """An answer that OPENS with a budget caveat: move the first sentence naming a shown venue ahead of it. Order only -
    no word is added or removed. Left alone when that sentence leans on the one before it."""
    paras = str(text or "").split("\n")
    lines = [_SENT.split(p) for p in paras]
    first = next((s for p in lines for s in p if s.strip()), "")
    if not first or not _CAVEAT.search(first) or _mentions(first, names):
        return text
    hits = [(i, j) for i, p in enumerate(lines) for j, s in enumerate(p) if _mentions(s, names)]
    if not hits:
        return text
    i, j = next((h for h in hits if _CLOSEST.search(lines[h[0]][h[1]])), hits[0])      # the sentence about the closest one
    p, s = lines[i], lines[i][j]
    if _LEANS_BACK.match(s) or s.lstrip().startswith(("•", "-", "*")):
        return text
    end = j + 1
    while end < len(p) and re.match(r"^(?:it|its|it's)\b", p[end], re.I):      # "It seats 100." travels with its venue
        end += 1
    moved = p[j:end]
    del p[j:end]
    head = next((k for k, x in enumerate(lines) if any(y.strip() for y in x)), i)
    lines[head][:0] = moved
    return "\n".join(" ".join(x) for k, x in enumerate(lines) if x or not paras[k])


def context_lines(asked, venue_order, detail):
    """What the model is told on this turn."""
    out = ""
    if asked:
        out += ("\nTHEY ASKED FOR %d VENUES: give up to %d vendor_ids, best first (this replaces \"3, never more\"). Keep "
                "each reason to a few words and the message short. If fewer fit, give those and say how many there are."
                % (asked, asked))
    if venue_order and detail == "full":
        out += ("\nIF NOTHING FITS THEIR BUDGET: the FIRST sentence names the closest venue and its figure from your tools. "
                "The half-of-budget starting point and any budget caveat come after it, never first.")
    return out
