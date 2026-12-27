"""Free-question trial, a current plan WITHOUT the Price Report (1 week, or access with no purchase on file): the answer
carries no price figure at all. The Price Report is locked for these accounts everywhere else, and they can open every
venue's pricing PDF, so the answer says to open it. Code removes the figures; it does not rely on the model."""
import free_mode
import free_trial

ONE = "Open the pricing PDF to see this venue's prices."
MANY = "Open each venue's pricing PDF to see its prices."
REPORT = "The Tulle Price Report comes with the 4-week plan and Forever."
_NOTHING = "Here's what I found."


def _clean(text):
    """(text without any sentence that carries a price, sentences removed)."""
    kept, removed = free_mode._sanitize_core(text)
    lines = []
    for line in kept.split("\n"):
        parts = [p for p in free_mode._sentences(line) if not free_trial._BARE.search(p)]
        removed += len(free_mode._sentences(line)) - len(parts)
        lines.append(" ".join(parts))
    return "\n".join(lines).strip(), removed


def _card(c):
    out = free_mode.card(c)
    out.pop("price_locked", None)      # they have a plan: the card stays as their light cards are, only without figures
    return out


def _venues(cards):
    return sum(1 for c in cards if (c.get("category") or "Venue") == "Venue" and c.get("vendor_id"))


def pdf_only(result):
    """An answer (or a stored turn) with every price taken out of its text, cards, chips and widgets, and the plain line
    saying where the prices are (before a closing question). Running it twice changes nothing more."""
    out = dict(result)
    text, removed = _clean(str(result.get("text") or ""))
    for key in ("cards", "more_cards"):
        if result.get(key):
            out[key] = [_card(c) for c in result[key]]
    if result.get("chips"):
        out["chips"] = [c for c in result["chips"] if not free_mode._FIGURE.search(str(c))]
    if result.get("widgets"):
        out["widgets"] = free_mode.widgets(result["widgets"])
    n = _venues(result.get("cards") or [])
    if n or removed:
        line = "%s %s" % (ONE if n == 1 else MANY, REPORT)
        if REPORT not in text:
            paras = [p for p in text.split("\n\n") if p.strip()] or [_NOTHING]
            at = len(paras) - 1 if paras[-1].rstrip().endswith("?") else len(paras)
            paras.insert(at, line)
            text = "\n\n".join(paras)
    if "text" in result:
        out["text"] = text
    return out
