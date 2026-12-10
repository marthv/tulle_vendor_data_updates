"""REC_CORE_V2 round two (2026-12-10): next steps from one venue's own estimate, absence hedging, no day-of-week prices.

Sources: the Des / Vivek touchbase of 2026-12-09 (anticipate the next question; what-ifs on month and guest count; what to ask
the venue) and the round-one accuracy review (most wrong claims were "Tulle doesn't track X" asserted without a check).
"""
import re

import core_v2

_offered = core_v2._offered


def cost_steps(e, history=(), off_peak_asked=False, season=None):
    """Next steps from ONE venue's estimate (an estimate_cost result `e`), never a day-of-week figure:
    its cheapest listed months (season = {months, delta}), the guest count where its food minimum stops applying, and the lines
    its PDF did not give (what to ask the venue). Order: season, guest threshold, ask the venue."""
    out = []
    if not isinstance(e, dict) or not e.get("lines"):
        return out
    g = int(e.get("guests") or 0)
    if season and not off_peak_asked and (season.get("delta") or 0) > 0:
        out.append({"id": "season",
                    "hint": "show what a Saturday in its cheapest listed months (%s) would cost, about $%s less than the peak total"
                            % (season.get("months") or "its lower-priced months", format(int(season["delta"]), ",")),
                    "chip": "Show the lowest-season total"})
    for ln in e.get("lines") or []:
        if isinstance(ln, dict) and ln.get("minimum_applies") and ln.get("minimum") and ln.get("per_guest"):
            n = -(-int(ln["minimum"]) // int(ln["per_guest"]))
            if g and n > g:
                out.append({"id": "threshold",
                            "hint": "its food and drink minimum applies below about %d guests, so a smaller list does not lower the total; "
                                    "offer what %d guests would cost" % (n, n),
                            "chip": "What if we invite %d guests?" % n})
            break
    est = [str(x) for x in e.get("estimated_lines") or [] if x]
    if est:
        out.append({"id": "ask_venue",
                    "hint": "the PDF does not give %s (the total uses an estimate for it): offer what to ask the venue to confirm it"
                            % ", ".join(x.lower() for x in est[:2]),
                    "chip": "What should I ask the venue?"})
    return [x for x in out if not _offered(history, x["chip"])]


# A claim that Tulle or a sheet LACKS something is only true of what the model read: say so.
_ABSENCE = [
    (re.compile(r"\b(?:Tulle|we)\s+(?:doesn't|does not|don't|do not)\s+(?:track|hold|keep|store|list|cover)\s+([^.;!?]*)", re.I),
     r"I didn't find \1 in the data I pulled for this answer"),
    (re.compile(r"\b(?:isn't|is not)\s+(?:something|data)\s+(?:Tulle|we)\s+(?:holds?|tracks?|has)\b", re.I),
     "wasn't in the data I pulled for this answer"),
    (re.compile(r"\b((?:the |its |their )?(?:pricing )?(?:PDF|sheet|listing))\s+(?:doesn't|does not)\s+"
                r"(?:list|say|include|cover|mention|show|give)\s+([^.;!?]*)", re.I),
     r"I didn't see \2 in the data I read from \1"),
]


def hedge_absence(text):
    """Rewrite "Tulle doesn't track X" / "the PDF doesn't list X" to "I didn't find X in the data I pulled". Positive statements untouched."""
    t = text or ""
    for rx, rep in _ABSENCE:
        t = rx.sub(rep, t)
    return t


_DAY = r"(?:Fridays?|Sundays?|weekdays?|Mondays?|Tuesdays?|Wednesdays?|Thursdays?)"
_SENT = r"[^.!?\n]*"
_DAY_PRICE = re.compile(_SENT + r"\b" + _DAY + r"\b" + _SENT + r"\$\s?\d" + _SENT + r"[.!?]?|" +
                        _SENT + r"\$\s?\d" + _SENT + r"\b" + _DAY + r"\b" + _SENT + r"[.!?]?", re.I)
_DAY_OK = re.compile(r"\b(?:ask|doesn't list|does not list|only lists|no (?:friday|sunday)|don't have a|we don't have)\b", re.I)


def drop_day_prices(text):
    """No day-of-week price is shown (22% of stored day prices were wrong, ASSISTANT_COMPARE_2_QA.md): a sentence that puts a dollar
    figure next to Friday / Sunday / a weekday is dropped unless it says the data has no such price."""
    src = text or ""
    out = _DAY_PRICE.sub(lambda m: m.group(0) if _DAY_OK.search(m.group(0)) else "", src)
    return re.sub(r"[ \t]{2,}", " ", out).strip() if out != src else src


FORMAT_REQ = re.compile(r"\b(?:plain sentences?|no table|in a table|bullets?|shorter|longer|summari[sz]e|simpler|step by step|in words|tl;?dr)\b", re.I)


def format_request(text):
    return bool(FORMAT_REQ.search(text or ""))


_PIPE_ROW = re.compile(r"^\s*\|?.*\|.*\|?\s*$")
_SEP_ROW = re.compile(r"^\s*\|?\s*:?-{2,}:?\s*(\|\s*:?-{2,}:?\s*)*\|?\s*$")


def phone_format(text):
    """The model's own text is read on a phone: a markdown table (pipe rows) is turned into one short line per row, never a grid."""
    out = []
    for line in (text or "").split("\n"):
        if _SEP_ROW.match(line) and "|" in line:
            continue
        if line.count("|") >= 2 and _PIPE_ROW.match(line):
            cells = [c.strip() for c in line.strip().strip("|").split("|") if c.strip()]
            if cells:
                out.append("- " + (cells[0] + ": " + ", ".join(cells[1:]) if len(cells) > 1 else cells[0]))
            continue
        out.append(line)
    return "\n".join(out)


_SEEN_PAREN = re.compile(r"\s*\([^()]*you(?:'ve| have) already seen[^()]*\)", re.I)
_SEEN_SENT = re.compile(r"(?:(?<=[.!?])\s+|^)[^.!?\n]*\byou(?:'ve| have) already seen\b[^.!?\n]*[.!?]", re.I)


def drop_seen_filler(text):
    """"(a venue you've already seen)" / "This is the Boathouse you've already seen." carried no information (round-one review): removed."""
    t = _SEEN_PAREN.sub("", text or "")
    t = _SEEN_SENT.sub("", t)
    return re.sub(r"[ \t]{2,}", " ", t).strip()
