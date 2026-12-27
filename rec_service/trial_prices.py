"""Free-question trial, a current plan WITHOUT the Price Report (owner 2026-12-27: "same prices their plan already shows
elsewhere"): such a couple can open every venue's pricing PDF, so the answer carries the figures printed there, written
by code from our extraction of the PDF. No computed total, no estimate; the model never writes a figure itself."""
import re
from concurrent.futures import ThreadPoolExecutor

import xano

MAX_VENUES = 4
NOTE = "The estimated total is in the Price Report, which comes with the 4-week plan and Forever."
_FIELDS = (("Venue_Fee_on_a_Peak_Season_Saturday", "venue fee %s on a peak-season Saturday"),
           ("Venue_Fee_on_Lowest_Saturday", "venue fee %s on the lowest-priced Saturday"),
           ("Per_Person_Food_and_Beverage_on_a_Peak_Season_Saturday", "food and drink %s per guest at peak"),
           ("Per_Person_Food_and_Beverage_on_Lowest_Saturday", "%s per guest on the lowest-priced Saturday"),
           ("Food_and_Beverage_Min_on_a_Peak_Season_Saturday", "food and drink minimum %s at peak"),
           ("Food_and_Beverage_Min_on_Lowest_Saturday", "minimum %s on the lowest-priced Saturday"),
           ("Base_Menu_Fee_Per_Person", "menu %s per guest"),
           ("Base_Bar_Package_Per_Person", "bar package %s per guest"),
           ("Ceremony_Fee", "ceremony fee %s"))


def _n(v):
    return v if isinstance(v, (int, float)) and not isinstance(v, bool) and v > 0 else None


def line(name, details):
    """One venue's printed figures, from ONE space (the one with the most of them), or ''."""
    spaces = (details or {}).get("spaces") or []
    newest = max((str(s.get("Pricing_Year") or "") for s in spaces), default="")
    spaces = [s for s in spaces if str(s.get("Pricing_Year") or "") in ("", newest)]   # no year stated is not "older"
    if not spaces:
        return ""
    best = max(spaces, key=lambda s: sum(1 for f, _ in _FIELDS if _n(s.get(f))))
    parts = [words % ("$" + format(int(round(best[f])), ",")) for f, words in _FIELDS if _n(best.get(f))]
    fee = next((_n(s.get("Admin_Service_Fee")) for s in [best] + spaces if _n(s.get("Admin_Service_Fee"))), None)
    if fee and fee <= 40:        # a percentage; anything larger is not one, so it is left out
        parts.append("service charge %g%%" % fee)
    if not parts:
        return ""
    space = str(best.get("space") or "").split("|")[0].strip() if len(spaces) > 1 else ""
    year = str(best.get("Pricing_Year") or "")
    label = ", ".join(x for x in (space, "%s pricing" % year if year else "") if x)
    return "• %s%s: %s." % (name, " (%s)" % label if label else "", "; ".join(parts))


def _one(card):
    try:
        return line(card.get("name"), xano.venue_details(card["vendor_id"], with_amounts=True))
    except Exception as e:     # never fail an answer over this
        print("trial_prices: details failed:", repr(e)[:160])
        return ""


def add(result):
    """result with the shown venues' printed figures under the text (before a closing question)."""
    cards = [c for c in result.get("cards") or []
             if c.get("vendor_id") and (c.get("category") or "Venue") == "Venue"][:MAX_VENUES]
    if not cards:
        return result
    with ThreadPoolExecutor(max_workers=len(cards)) as ex:
        lines = [x for x in ex.map(_one, cards) if x]
    if not lines:
        return result
    block = "\n".join(["Printed in the venue's pricing PDF:" if len(lines) == 1
                       else "Printed in each venue's pricing PDF:"] + lines) + "\n" + NOTE
    paras = [p for p in str(result.get("text") or "").split("\n\n") if p.strip()]
    at = len(paras) - 1 if len(paras) > 1 and paras[-1].rstrip().endswith("?") else len(paras)
    paras.insert(at, block)
    return dict(result, text="\n\n".join(paras),
                cards=[{k: v for k, v in c.items()      # a rounded all-in band is a computed total
                        if not (k == "price_band" and re.search(r"\ball-in\b", str((v or {}).get("label"))))}
                       for c in result.get("cards") or []])
