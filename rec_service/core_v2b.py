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


# 12-12 round 3: hedge_absence and drop_day_prices were deleted (they rewrote / removed sentences on a phrase match alone; reviewer 2 found them
# deleting answers). A claim of absence is handled in the prompt (core_v2c.PLAIN_WORDS_NOTE); a day-of-week figure is caught by the
# unsupported-figure data check (a figure found in no tool result), not by the word Friday.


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
