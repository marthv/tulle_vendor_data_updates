"""Free-question trial, a current plan WITHOUT the Price Report. Code removes every figure the model wrote; it does not
rely on the model. A 1-week buyer (owner 2026-12-27: "Keep it high level for them. And then send them to the PDF",
"Quote everything the reader finds") then gets a short summary, written by code from our reading of each shown venue's
pricing PDF, and no estimated total (that is the Price Report). Access with no purchase on file, or a plan we could not
read, gets no figure: only the line saying to open the PDF."""
import re
from concurrent.futures import ThreadPoolExecutor

import free_mode
import free_trial
import xano

ONE = "Open the pricing PDF to see this venue's prices."
MANY = "Open each venue's pricing PDF to see its prices."
REPORT = "The Tulle Price Report comes with the 4-week plan and Forever."
_NOTHING = "Here's what I found."
HEAD = "Read from the pricing PDF"
CHECK = "Use Open pricing PDF on the card to check these against the document and see the rest."
NO_TOTAL = "An estimated total for your date and guest count is not part of this."
NO_DATA = "I don't have any prices read from its pricing PDF. See the PDFs listed on its venue page."
MAX_VENUES = 4
_PEAK, _LOW = "_on_a_Peak_Season_Saturday", "_on_Lowest_Saturday"
_PER = re.compile(r"\bper[\s-]*(?:person|guest|head|plate)\b|\bpp\b", re.I)
SMALL_MINIMUM = 400       # at or under this a "minimum" not typed per person has no unit we can trust: left out
# the model saying it cannot give a figure, which reads as a contradiction above the summary's figures
_WHAT = r"\b(?:price|prices|pricing|fee|fees|figures?|costs?|rates?|numbers?|amounts?|total|quote)\b"
_REFUSAL = re.compile(
    r"\bI(?: am|['’]m)? ?(?:can(?:no|['’])t|can not|won['’]t|unable to|not able to)\s+(?:\w+\s+)?"
    r"(?:give|share|show|quote|provide|tell|list|display|state|say|include)\b[^.!?]*" + _WHAT +
    r"|\bI (?:don['’]t|do not) (?:currently )?have\b[^.!?]*" + _WHAT +
    r"|" + _WHAT + r"[^.!?]*\b(?:isn['’]t|aren['’]t|is not|are not)\s+(?:something I (?:can|am able)|"
    r"(?:available )?(?:for me|to me))", re.I)


def _no_refusals(text):
    lines = []
    for line in str(text or "").split("\n"):
        parts = re.split(r"(?<=[.!?])\s+", line)
        kept = [p for p in parts if p.rstrip().endswith("?") or "price limit" in p or not _REFUSAL.search(p)]
        if kept or not line.strip():
            lines.append(" ".join(kept))
    return "\n".join(lines).strip()


def _clean(text):
    """(text without any sentence that carries a price, sentences removed)."""
    kept, removed = free_mode._sanitize_core(text)
    ticket = free_trial.current()
    own = ticket.own if ticket else ()
    lines = []
    for line in kept.split("\n"):
        parts = [p for p in free_mode._sentences(line) if not free_mode.has_amount(p, own)]
        removed += len(free_mode._sentences(line)) - len(parts)
        lines.append(" ".join(parts))
    return "\n".join(lines).strip(), removed


def _card(c):
    out = free_mode.card(c)
    out.pop("price_locked", None)      # they have a plan: the card stays as their light cards are, only without figures
    return out


def _venues(cards):
    return sum(1 for c in cards if (c.get("category") or "Venue") == "Venue" and c.get("vendor_id"))


def _ours(paragraph):
    """A paragraph this module wrote: the summary block, or the line saying where the prices are."""
    return paragraph.lstrip().startswith(HEAD) or REPORT in paragraph


def without_ours(text):
    return "\n\n".join(p for p in str(text or "").split("\n\n") if not _ours(p)).strip()


def keep(shortened, full):
    """A page layout replaced the answer with one short line: the summary and the pointer stay under it."""
    mine = [p for p in str(full or "").split("\n\n") if _ours(p) and p not in str(shortened or "")]
    return "\n\n".join([p for p in [str(shortened or "").strip()] + mine if p])


def _nums(spaces, *fields):
    out = []
    for s in spaces:
        for f in fields:
            v = s.get(f)
            if isinstance(v, (int, float)) and not isinstance(v, bool) and v > 0:
                out.append(v)
    return out


def _span(values, money=True):
    if not values:
        return ""
    show = (lambda v: "$" + format(int(round(v)), ",")) if money else (lambda v: "%g" % v)
    lo, hi = show(min(values)), show(max(values))
    return lo if lo == hi else "%s to %s" % (lo, hi)


def _words(spaces, field):
    """The distinct short words the reading holds for a field, lower case."""
    seen = [str(s.get(field) or "").strip().lower() for s in spaces]
    return list(dict.fromkeys(w for w in seen if w and len(w) <= 40 and "$" not in w))


def summary(name, details):
    """One venue, high level: the lowest and highest the reading holds for each thing, across the newest pricing."""
    spaces = (details or {}).get("spaces") or []
    newest = max((str(s.get("Pricing_Year") or "") for s in spaces), default="")
    spaces = [s for s in spaces if str(s.get("Pricing_Year") or "") in ("", newest)]   # no year stated is not "older"
    if any(not s.get("Pricing_Year") for s in spaces):
        newest = ""            # a figure from an undated space must not sit under another space's year
    lines = []
    fee = _span(_nums(spaces, "Venue_Fee" + _PEAK, "Venue_Fee" + _LOW))
    if fee:
        lines.append("Saturday venue fee %s" % fee)
    head = _span(_nums(spaces, "Per_Person_Food_and_Beverage" + _PEAK, "Per_Person_Food_and_Beverage" + _LOW))
    mins = {True: [], False: []}          # a per-guest minimum is never said as a total, or the other way round
    for s in spaces:
        per = bool(_PER.search(str(s.get("FB_Spend_Min_Type") or "")))
        mins[per] += [v for v in _nums([s], "Food_and_Beverage_Min" + _PEAK, "Food_and_Beverage_Min" + _LOW)
                      if per or v > SMALL_MINIMUM]
    food = ["%s per guest" % head] if head else []
    if mins[False]:
        food.append("minimum %s" % _span(mins[False]))
    if mins[True]:
        food.append("minimum %s per guest" % _span(mins[True]))
    if food:
        lines.append("Food and drink " + ", ".join(food))
    extra = []      # service charge, menu and bar prices are left to the PDF (cut 2026-12-28)
    if _nums(spaces, "Ceremony_Fee"):
        extra.append("ceremony fee %s" % _span(_nums(spaces, "Ceremony_Fee")))
    priced = bool(fee or food or extra)      # a figure is shown below
    cut = [w for w, f in (("menu prices", "Base_Menu_Fee_Per_Person"), ("bar prices", "Base_Bar_Package_Per_Person"))
           if _nums(spaces, f)]
    if any(v <= 40 for v in _nums(spaces, "Admin_Service_Fee")):       # a percentage; anything larger is not one
        cut.append("the service charge")
    read = priced or bool(cut)               # we did read prices, shown or left to the PDF
    if read and any(s.get("Additional_Fees_Description") for s in spaces):
        extra.append("other fees are listed in the PDF")
    if extra:
        lines.append(", ".join(extra))
    if cut:                                  # its own line, so it never reads as covering the fees above
        named = cut[0] if len(cut) == 1 else "%s and %s" % (", ".join(cut[:-1]), cut[-1])
        lines.append("%s %s in the PDF" % (named, "is" if cut == ["the service charge"] else "are"))
    facts = []
    guests = _span(_nums(spaces, "Guest_Min_Highest_Sat", "Guest_Min_Lowest_Sat"), money=False)
    if guests:
        facts.append("guest minimum %s" % guests)
    if _nums(spaces, "Max_Capacity_Seated"):
        facts.append("seats up to %g" % max(_nums(spaces, "Max_Capacity_Seated")))
    facts += _words(spaces, "Venue_Offering")[:2]
    if any(w.startswith("yes") for w in _words(spaces, "Outside_Ceremony_Space")):
        facts.append("outside ceremony space")
    if facts:
        lines.append(", ".join(facts))
    if not read:
        lines.insert(0, NO_DATA)
    label = "%s (%s pricing)" % (name, newest) if newest and read else str(name)
    return "\n".join([label] + ["• " + x[0].upper() + x[1:] for x in lines]), priced


def _one(card):
    """(block, priced) for a venue couples can see, else None. A failed read says nothing at all about the venue."""
    try:
        if not xano.listed_venue(card["vendor_id"]):
            return None
        details = xano.venue_details(card["vendor_id"], with_amounts=True, with_currency=True)
        if any(str(s.get("Currency") or "").strip().upper() not in ("", "USD") for s in (details or {}).get("spaces") or []):
            return None            # our lines say "$": another currency gets the pointer only
        return summary(card.get("name") or "This venue", details)
    except Exception as e:     # never fail an answer over this
        print("trial_prices: summary failed:", repr(e)[:160])
        return None


def _summaries(cards):
    cards = [c for c in cards if c.get("vendor_id") and (c.get("category") or "Venue") == "Venue"][:MAX_VENUES]
    if not cards:
        return []
    with ThreadPoolExecutor(max_workers=len(cards)) as ex:
        return [x for x in ex.map(_one, cards) if x]


def pdf_only(result, summaries=False):
    """An answer (or a stored turn) with every price taken out of its text, cards, chips and widgets, and the plain line
    saying where the prices are (before a closing question). summaries (a 1-week buyer): the shown venues' PDF readings,
    rebuilt each time. Running it twice changes nothing more."""
    out = dict(result)
    had = any(_ours(p) for p in str(result.get("text") or "").split("\n\n"))
    text, removed = _clean(without_ours(result.get("text")))
    for key in ("cards", "more_cards"):
        if result.get(key):
            out[key] = [_card(c) for c in result[key]]
    if result.get("chips"):
        out["chips"] = [c for c in result["chips"] if not free_mode._FIGURE.search(str(c))]
    if result.get("widgets"):
        out["widgets"] = free_mode.widgets(result["widgets"])
    n = _venues(result.get("cards") or [])
    found = _summaries(out.get("cards") or []) if summaries else []
    if any(NO_DATA not in b for b, _ in found):      # prices were read, shown or left to the PDF
        text = _no_refusals(text)
    ticket = free_trial.current()
    if n or removed or had or found or (ticket and ticket.cut):
        if found:
            block = "\n".join([HEAD + ":"] + [b for b, _ in found])
            check = CHECK + " " if any(priced for _, priced in found) else ""
            add = [block, "%s%s %s" % (check, NO_TOTAL, REPORT)]
        else:
            add = ["%s %s" % (ONE if n == 1 else MANY, REPORT)]
        paras = [p for p in text.split("\n\n") if p.strip()] or ([] if found else [_NOTHING])
        at = len(paras) - 1 if paras and paras[-1].rstrip().endswith("?") else len(paras)
        paras[at:at] = add
        text = "\n\n".join(paras)
    if "text" in result:
        out["text"] = text
    return out
