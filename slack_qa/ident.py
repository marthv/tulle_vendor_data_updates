"""One place that cleans identity strings (Place_ID, website, address, name) before they are COMPARED.

Added 2026-11-29: Alta Lodge V17994 had a leading space in its Place_ID. dedupe.place_id() stripped it (so the pair was proposed as
"same place") but merge_checker.precheck() compared the raw strings and refused, on every Resume. Every merge-safety comparison
uses clean() so the two can never disagree about whether two values are the same. Stored data is never changed by this.
Stdlib only: merge_checker.py is deliberately independent of the other bot modules and imports just this.
"""
from __future__ import annotations

import re

# zero-width and other invisible characters that str.strip() does not remove (BOM, ZWSP/ZWNJ/ZWJ, LRM/RLM, word joiner, soft hyphen)
_INVISIBLE = re.compile("[\u200b\u200c\u200d\u200e\u200f\u2060\ufeff\u00ad\u202a-\u202e\u2066-\u2069]")


def clean(v) -> str:
    """str(v) with invisible characters removed and leading/trailing whitespace (incl. non-breaking and other Unicode spaces)
    stripped. None -> ''. Inner characters are otherwise left alone: this never loosens a comparison beyond the edges."""
    if v is None:
        return ""
    s = _INVISIBLE.sub("", str(v))
    return s.strip(" \t\r\n\x0b\x0c\xa0\u1680\u2000\u2001\u2002\u2003\u2004\u2005\u2006\u2007\u2008\u2009\u200a\u2028\u2029\u202f\u205f\u3000").strip()


def has_stray(v) -> bool:
    """True when a stored string differs from clean(v) (used by the read-only data audit)."""
    return isinstance(v, str) and v != clean(v)


def same_id(a, b) -> bool:
    """Equal after clean(). Both blank counts as equal."""
    return clean(a) == clean(b)
