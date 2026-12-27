"""A reply never repeats a person's name or email that someone typed (spec 2026-12-27, slice 1; the 12-27 fault was the
change-history answer repeating typed first names).

Code enforces it. The small model only says WHICH typed words are people's names and which are business names; the
removal is done here, on the outgoing text, so it holds whatever the answer model wrote. Business names stay whole:
a vendor called "Cheryl Richards Photography" is not a person.

The rule, safest first:
- a word the model says is a person is removed however it is written ("rose", "will" too); five tiny words (can, so, an,
  in, on) only when capitalised;
- a long message is checked in pieces, all of it;
- if the check can't run, a reply that repeats any typed word outside the bot's own vocabulary is not sent: a fixed line
  goes instead. Only listing answers built by code from the listings (`built`) are still sent.

Nothing here logs or stores the typed text or the names."""
from __future__ import annotations

import logging
import re

from sanitize import EMAIL

log = logging.getLogger("slack_qa.privacy")

NAME, MAIL = "[name]", "[email]"
HELD = ("I couldn't run my name check just now, so I'm holding this reply rather than risk repeating a name. "
        "Try again in a few minutes.")
TINY = {"can", "so", "an", "in", "on"}
CHUNK = 3500
# "..., says Jane" / "per Jane" / "Jane asked": who said it, not part of a value
ATTRIBUTED = re.compile(r"\b(?:says?|said|per|asked|told|according to|from)\b", re.I)
# The team is not "a couple": the bot's own wording says "Vivek can confirm". A team first name on its own is kept;
# as part of a longer full name it is removed with that name.
TEAM = {"vivek", "des", "desiree", "kate"}
# First names that are also ordinary words: removed only when written with a capital.
WORDLIKE = {"will", "may", "grace", "hope", "rose", "summer", "april", "june", "august", "grant", "bill", "mark",
            "art", "faith", "joy", "page", "brook", "sunny", "miles", "chase", "hunter", "drew", "rich", "amber",
            "crystal", "dawn", "melody", "penny", "rusty", "sky", "star", "love", "young", "brown", "white", "green",
            "black", "hall", "hill", "park", "farm", "house", "barn", "can", "so", "an", "in", "on"}
CONNECTORS = {"and", "de", "da", "del", "van", "von", "der", "la", "le", "of", "the", "y", "jr", "sr", "dr", "mr",
              "mrs", "ms"}
COMMON = set("""a about add after all also am an and any are as ask asked at be been but by can could did do does for from
get got had has have he her here hi his how i if in is it its just know like me merge more my need no not now of on one
or our out please price prices pricing pdf pdfs report she so tell test than thanks that the their them then there
these they this to tulle bot up us venue venues vendor vendors was we were what when where which who why will with
would you your new york texas ohio january february march april june july august september october november december
monday tuesday wednesday thursday friday saturday sunday wedding couple couples fiance fiancee name""".split())
WORD = re.compile(r"[^\W\d_]+(?:['’\-][^\W\d_]+)*")
CUE = re.compile(r"(?:\b[Mm]y name is|\bI am|\bI'm|\bI’m)\s+((?:[A-Z][\w'’\-]+)(?:\s+[A-Z][\w'’\-]+){0,2})")


def _words(text: str) -> list[str]:
    return [re.sub(r"['’]s$", "", w) for w in WORD.findall(text or "")]


def typed_emails(text: str) -> list[str]:
    return sorted({m.group(0).strip() for m in EMAIL.finditer(text or "")}, key=len, reverse=True)


def strip_emails(reply: str, typed: str) -> str:
    """Remove every address that was typed (also the plain address inside Slack's <mailto:..> form)."""
    out = reply
    for e in typed_emails(typed):
        core = re.sub(r"^<?mailto:", "", e, flags=re.I).split("|")[0]
        for form in {e, core}:
            out = re.sub(re.escape(form), MAIL, out, flags=re.I)
    return out


def pieces(text: str, size: int = CHUNK) -> list[str]:
    """The whole text in pieces the name check reads in full, cut between words and overlapping by a few words."""
    out, start = [], 0
    while len(text) - start > size:
        cut = text.rfind(" ", start + size // 2, start + size)
        cut = cut if cut > 0 else start + size
        out.append(text[start:cut])
        back = text.rfind(" ", start, max(start, cut - 60))
        start = back if back > start else cut
    out.append(text[start:])
    return out


def _safe_words() -> set[str]:
    """Words the bot's own fixed lines use; none of them is taken for a name when the check can't run."""
    import listings
    return (listings._VOCAB | set(listings._KEYWORDS) | COMMON) - WORDLIKE


def _occurs(term: str, text: str) -> bool:
    return bool(re.search(r"(?<!\w)" + re.escape(term) + r"(?!\w)", text, re.I))


class Guard:
    """One per handled message. `extract(text) -> (dict(people, businesses), usd)`; `listing_names()` -> names of the
    listings if already loaded (never triggers a load)."""

    def __init__(self, typed: str, extract=None, listing_names=None, on_spend=None):
        self.typed = typed or ""
        self.extract, self.listing_names, self.on_spend = extract, listing_names, on_spend
        self._found: tuple[list[str], list[str]] | None = None
        self.failed = False

    def _names(self) -> tuple[list[str], list[str]]:
        if self._found is None:
            people, businesses = [], []
            try:
                for part in pieces(self.typed):
                    data, usd = self.extract(part)
                    if self.on_spend:
                        self.on_spend(usd)
                    if not isinstance(data, dict) or "people" not in data:
                        raise ValueError("no answer")
                    people += [str(p) for p in data.get("people") or []]
                    businesses += [str(b) for b in data.get("businesses") or []]
            except Exception as e:  # noqa: BLE001 - fail closed
                log.warning("name check unavailable (%s): holding replies that repeat typed words", type(e).__name__)
                self.failed = True
            people += CUE.findall(self.typed)
            # only words that were really typed count
            people = [p.strip() for p in people if p.strip() and _occurs(p.strip(), self.typed)]
            businesses = [b.strip() for b in businesses if b.strip() and _occurs(b.strip(), self.typed)]
            self._found = (people, businesses)
        return self._found

    def names_in(self, value: str, current: str = "") -> bool:
        """Does this typed value hold a person's name outside a business name? A name already in `current` (the listing's
        name today) doesn't count. True too when the check can't run."""
        people, businesses = self._names()
        if self.failed:
            return True
        low = value.lower()
        for b in businesses:
            if len(b.split()) > 1 and b.lower() not in {p.lower() for p in people}:
                low = low.replace(b.lower(), " ")
        return any(p.lower() not in TEAM and _occurs(p, low) and not _occurs(p, current) for p in people)

    def clean(self, reply: str, built: bool = False) -> str:
        if not reply or not self.typed:
            return reply
        out = strip_emails(reply, self.typed)
        if built:                                       # listing answers: only listing data and words code understood
            return out
        typed_words = {w.lower() for w in _words(self.typed) if len(w) > 1 and w.lower() not in (COMMON - WORDLIKE)}
        typed_words |= {h for w in typed_words for h in re.split(r"['’\-]", w) if len(h) >= 4 and h not in COMMON}
        repeated = typed_words & {w.lower() for w in _words(out)}
        if not repeated:
            return out                                  # nothing typed is repeated: no model call
        people, businesses = self._names()
        if self.failed:
            return out if repeated <= _safe_words() and not people else HELD
        if not people:
            return out
        full = sorted({p for p in people}, key=len, reverse=True)
        parts = sorted({w for p in full for w in _words(p)
                        if len(w) > 1 and w.lower() not in CONNECTORS and w.lower() not in TEAM}, key=len, reverse=True)
        # half of "O'Malley-Vance" or "d'souza" on its own is still the name
        halves = sorted({h for w in parts for h in re.split(r"['’\-]", w) if len(h) >= 4 and h != w
                         and h.lower() not in COMMON}, key=len, reverse=True)
        terms = [p for p in full if p.lower() not in TEAM] + [w for w in parts if w not in full] + halves
        if not terms:
            return out
        out, kept = self._shield(out, businesses, {t.lower() for t in terms})
        for t in terms:
            if t.lower() in TINY:                        # "in" stays; "In" (as typed, or capitalised) goes
                for f in {t[:1].upper() + t[1:].lower(), t.upper()}:
                    out = re.sub(r"(?<!\w)" + re.escape(f) + r"(?![^\W\d_])", NAME, out)
            else:
                out = re.sub(r"(?<!\w)" + re.escape(t) + r"(?![^\W\d_])", NAME, out, flags=re.I)
        out = re.sub(r"\[name\](?:\s+\[name\])+", NAME, out)
        for i, original in enumerate(kept):
            out = out.replace(f"\x00{i}\x00", original)
        return out

    def _shield(self, out: str, businesses: list[str], terms: set[str]) -> tuple[str, list[str]]:
        """Swap business names for placeholders so their words survive. Only a business name LONGER than the typed
        person name protects anything: a listing called exactly "Jane Doe" does not let "Jane Doe" through."""
        names = list(businesses)
        if self.listing_names:
            try:
                low = out.lower()
                names += [n for n in (str(x or "").strip() for x in self.listing_names()) if n and n.lower() in low]
            except Exception:  # noqa: BLE001 - protection only; without it more is removed
                log.warning("listing names unavailable for the name check")
        kept: list[str] = []
        for n in sorted(set(names), key=len, reverse=True):
            low = n.lower()
            if low in terms or len(low.split()) < 2 or not any(_occurs(t, n) for t in terms):
                continue

            def swap(m):
                kept.append(m.group(0))
                return f"\x00{len(kept) - 1}\x00"
            out = re.sub(r"(?<!\w)" + re.escape(n) + r"(?!\w)", swap, out, flags=re.I)
        return out, kept
