"""A reply never repeats a person's name or email that someone typed (spec 2026-12-27, slice 1; the 12-27 fault was the
change-history answer repeating typed first names).

Code enforces it. The small model only says WHICH typed words are people's names and which are business names; the
removal is done here, on the outgoing text, so it holds whatever the answer model wrote. Business names stay whole:
a vendor called "Cheryl Richards Photography" is not a person.

If the model call fails, every capitalised word that isn't a common one is treated as a name (too much removed, never
too little).

Nothing here logs or stores the typed text or the names."""
from __future__ import annotations

import logging
import re

from sanitize import EMAIL

log = logging.getLogger("slack_qa.privacy")

NAME, MAIL = "[name]", "[email]"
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


def _fallback_people(typed: str) -> list[str]:
    return [w for w in _words(typed) if w[:1].isupper() and len(w) > 1 and w.lower() not in (COMMON - WORDLIKE)]


def _occurs(term: str, text: str) -> bool:
    return bool(re.search(r"(?<!\w)" + re.escape(term) + r"(?!\w)", text, re.I))


class Guard:
    """One per handled message. `extract(text) -> (dict(people, businesses), usd)`; `listing_names()` -> names of the
    listings if already loaded (never triggers a load)."""

    def __init__(self, typed: str, extract=None, listing_names=None, on_spend=None):
        self.typed = typed or ""
        self.extract, self.listing_names, self.on_spend = extract, listing_names, on_spend
        self._found: tuple[list[str], list[str]] | None = None

    def _names(self) -> tuple[list[str], list[str]]:
        if self._found is None:
            people, businesses = [], []
            try:
                data, usd = self.extract(self.typed)
                if self.on_spend:
                    self.on_spend(usd)
                if not isinstance(data, dict) or "people" not in data:
                    raise ValueError("no answer")
                people = [str(p) for p in data.get("people") or []]
                businesses = [str(b) for b in data.get("businesses") or []]
            except Exception as e:  # noqa: BLE001 - fail closed
                log.warning("name check unavailable (%s): removing every capitalised word that was typed",
                            type(e).__name__)
                people = _fallback_people(self.typed)
            people += CUE.findall(self.typed)
            # only words that were really typed count
            people = [p.strip() for p in people if p.strip() and _occurs(p.strip(), self.typed)]
            businesses = [b.strip() for b in businesses if b.strip() and _occurs(b.strip(), self.typed)]
            self._found = (people, businesses)
        return self._found

    def clean(self, reply: str) -> str:
        if not reply or not self.typed:
            return reply
        out = strip_emails(reply, self.typed)
        typed_words = {w.lower() for w in _words(self.typed) if len(w) > 1 and w.lower() not in (COMMON - WORDLIKE)}
        if not typed_words & {w.lower() for w in _words(out)}:
            return out                                  # nothing typed is repeated: no model call
        people, businesses = self._names()
        if not people:
            return out
        full = sorted({p for p in people}, key=len, reverse=True)
        parts = sorted({w for p in full for w in _words(p)
                        if len(w) > 1 and w.lower() not in CONNECTORS and w.lower() not in TEAM}, key=len, reverse=True)
        terms = [p for p in full if p.lower() not in TEAM] + [w for w in parts if w not in full]
        if not terms:
            return out
        out, kept = self._shield(out, businesses, {t.lower() for t in terms})
        for t in terms:
            body = r"(?<!\w)" + re.escape(t) + r"(?![^\W\d_])"
            if t.lower() in WORDLIKE:                    # "will" stays; "Will" (as typed, or capitalised) goes
                forms = {t[:1].upper() + t[1:].lower(), t.upper()}
                for f in forms:
                    out = re.sub(r"(?<!\w)" + re.escape(f) + r"(?![^\W\d_])", NAME, out)
            else:
                out = re.sub(body, NAME, out, flags=re.I)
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
