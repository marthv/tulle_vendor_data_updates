"""REC_ANSWER_NAMED (spec 2026-12-27 "once they arrive", slice 1): find the venue they name, or say we do not hold it.

A last check over what lookup.find / resolve / did_you_mean chose, before app._lookup_fast words the answer. Faults seen
in real lookups: a wish or a town read as a venue name; another state's venue shown as the one asked for; a venue that
holds only some of the words shown as the venue; an exact-name venue ranked behind a longer name. Pure except `geocode`
(the town lookup production already uses)."""
import difflib
import re

import lookup

NEAR_MISS = 0.8      # spelled this close to a venue's name = a typo of it: ask "did you mean"
SIMILAR = 0.45       # below NEAR_MISS but still worth offering as "similar"
SIMILAR_MAX = 3

# Words that describe a wish. A "name" made only of these (and lookup's style words) is not a venue.
_WISH = set(lookup.DESCRIPTORS) | {"semi", "clear", "tent", "house", "dessert", "desserts", "pictures", "photos", "not",
                                   "nothing", "too", "very", "more", "less"}
_WISH |= {"string", "lights", "fairy", "black", "tie", "market", "bar", "dance", "floor"}
_WISH |= {"candlelit", "candlelight", "candles", "courtyard", "moody", "romantic", "cozy", "cosy", "rustic", "elegant",
          "intimate", "whimsical", "boho", "vintage", "modern", "industrial", "waterfront", "oceanfront", "lakefront",
          "rooftop", "mountain", "forest", "outdoor", "indoor", "greenhouse", "fireplace", "sunset", "view", "views"}
# "Napa wineries", "country clubs": a kind of venue in the plural is a search, unless a venue carries exactly that name.
_KINDS = re.compile(r"\b(?:venues|wineries|vineyards|barns|hotels|resorts|clubs|ranches|farms|estates|mansions|gardens|"
                    r"breweries|distilleries|museums|restaurants|lofts|halls|castles|inns|lodges|churches|rooftops|"
                    r"courses|spaces|places)$")
# Asked for as a thing, never a venue: these lose even to a vendor of exactly that name.
_NEVER_A_NAME = {"blacktie", "stringlights", "fairylights", "marketlights", "openbar", "dancefloor", "bridalsuite",
                 "photobooth"}
_WISH_CUE = re.compile(r"\b(?:somewhere|something|someplace|anywhere|like an?|with an?|isn'?t|aren'?t|promo|coupon|"
                       r"discount code|swap|website|pictures?|photos?)\b", re.I)
_MONTH = (r"(?:jan(?:uary)?|feb(?:ruary)?|mar(?:ch)?|apr(?:il)?|may|june?|july?|aug(?:ust)?|sep(?:t(?:ember)?)?|"
          r"oct(?:ober)?|nov(?:ember)?|dec(?:ember)?)")
_DATE = re.compile(r"\b(?:%s\.?\s+)?20[2-3]\d\b" % _MONTH, re.I)
_FILLER = {"the", "a", "an", "at", "in", "on", "of", "and", "by", "for", "venue", "venues", "wedding", "weddings",
           "pricing", "price", "prices", "cost", "look", "up", "please", "do", "you", "have"}


def _state(m):
    s = m.get("state")
    s = s[0] if isinstance(s, list) and s else (s or "")
    return str(s).split(",")[0].strip()


def _names(q):
    return [n for n in (q.get("name"), q.get("alt_name"), q.get("full")) if n]


def _exact(q, m):
    have = {lookup.key(m.get(f)) for f in ("name", "google_name") if m.get(f)}
    return any(lookup.key(n) in have for n in _names(q))


def said_state(q, text):
    """The US state the couple named for this venue ('' = none, or outside the US)."""
    for loc in (q.get("location"), q.get("alt_location")):
        st = lookup.state_of(loc) if loc else ""
        if st:
            return "" if st == "International" else st
    n = lookup.norm(text).split()
    for k in (2, 1):
        tail = " ".join(n[-k:])
        if len(n) > k and (tail in lookup.US_STATES or (
                k == 1 and tail in lookup.STATE_ABBR and tail not in lookup._AMBIG_ABBR)):
            full = lookup.STATE_ABBR.get(tail) or tail
            return full.title().replace(" Of ", " of ")
    return ""


def _typed_words(name, state):
    """Their words that a venue has to hold to be "the venue they asked about"."""
    drop = set(_FILLER)
    if state:
        drop |= set(lookup.norm(state).split()) | {a for a, f in lookup.STATE_ABBR.items() if f == lookup.norm(state)}
    return [t for t in lookup.norm(name).split()
            if t not in drop and difflib.SequenceMatcher(None, t, "cost").ratio() < 0.75]   # "coat": a slip for "cost"


def holds(q, m, state):
    """Every word they typed is in the venue's name (joined or one letter off counts) or its address."""
    for name in _names(q)[:2]:
        words = _typed_words(name, state)
        if not words:
            continue
        have = lookup.tokens("%s %s" % (m.get("name") or "", m.get("google_name") or ""))
        where = lookup.tokens("%s %s" % (m.get("address") or "", _state(m)))
        where += ["st"] if "saint" in where else []
        joined = lookup.key(m.get("name"))
        # "<two words> st <town>": two typed words that are the venue's one word
        pairs = {w for a, b in zip(words, words[1:]) if lookup._best(a + b, have, 0.75) >= 0.85 for w in (a, b)}
        words = [w for w in words if w not in pairs]
        if pairs and words and all(w in ("st", "saint") or w in where for w in words):
            return True
        if pairs and not words:
            return True
        if words and all(w in have or w in where or (len(w) > 3 and w in joined) or lookup._best(w, have, 0.75) >= 0.8
               for w in words):
            return True
    return False


def closeness(q, m):
    return max([difflib.SequenceMatcher(None, lookup.key(n), lookup.key(m.get("name"))).ratio()
                for n in _names(q)[:2]] or [0])


def _strict(name, state=""):
    """Letters and digits of a name, a leading "the", trailing filler and the state they added aside. Stricter than
    lookup.key, which also drops words inside a name: "X At The Y" is not the venue "X Y"."""
    words = lookup.norm(name).split()
    tail = set(_FILLER - {"the", "at", "in", "on", "of", "and", "by", "for", "a", "an"})
    if state:
        tail |= set(lookup.norm(state).split()) | {a for a, f in lookup.STATE_ABBR.items() if f == lookup.norm(state)}
    while len(words) > 1 and words[-1] in tail:
        words.pop()
    if len(words) > 1 and words[0] == "the":
        words = words[1:]
    return "".join(words)


def same_name(q, m, state):
    """The venue carries exactly the name they typed."""
    have = {_strict(m.get(f)) for f in ("name", "google_name") if m.get(f)}
    for n in _names(q)[:2]:
        named = _exact(q, m) or any(w not in lookup.GENERIC for w in _typed_words(n, state))   # "The Barn" counts
        if named and (_strict(n) in have or _strict(n, state) in have):
            return True
    return False


def _namesakes(q, res, state):
    """Every venue of exactly the typed name, in any state."""
    out, seen = [], set()
    for m in list(res.get("matches") or []) + list(res.get("exact_rows") or []):
        if (m.get("vendor_id") not in seen and (m.get("category") or "Venue") == "Venue" and _state(m)
                and same_name(q, m, state)):
            seen.add(m.get("vendor_id"))
            out.append(m)
    return out


def _is_town(words, states, geocode):
    if not geocode or not words or any(w in lookup.GENERIC for w in words):
        return False
    try:
        return bool(geocode(" ".join(words), list(states)))
    except Exception:
        return False


def _spellings(name, state):
    """The words to look up as a town: with "the" and friends dropped, and as typed ("The Woodlands")."""
    bare = _typed_words(name, state)
    typed = lookup.norm(name).split()
    drop = set(lookup.norm(state).split()) | {a for a, f in lookup.STATE_ABBR.items() if state and f == lookup.norm(state)}
    typed = [t for t in typed if t not in drop]
    return [bare] + ([typed] if typed != bare and typed[:1] == ["the"] and len(typed) > 1 else [])


def _a_town(name, states, state, geocode):
    return any(_is_town(words, states, geocode) for words in _spellings(name, state))


def _town_in_address(words, matches, states):
    """The typed words are the town a matched venue stands in ("<Town>, <State>" finding "Inn at <Town>")."""
    want = "".join(words)
    return bool(want) and any(_state(m) in states and any(lookup.norm(part).replace(" ", "") == want
                              for part in str(m.get("address") or "").split(",")[:-1]) for m in matches)


def not_a_venue(q, text, res, state, geocode=None, home=()):
    """True when the words are a wish, a request or a town, not a venue's name. A town in the state they gave (else in
    their wedding state) wins over a venue of that name somewhere else; a venue of that name there wins over the town."""
    matches = res.get("matches") or []
    name = q.get("name") or ""
    bare = _typed_words(name, state)
    if lookup.key(" ".join(bare)) in _NEVER_A_NAME:
        return True
    namesakes = _namesakes(q, res, state)
    where = [state] if state else [s for s in home if s and s != "International"]
    if namesakes:
        if not where or any(_state(m) in where for m in namesakes):
            return False
        # typed with "The": only the town of that full name counts ("The Woodlands"), never the name without it
        words = _spellings(name, state)[-1]
        return _is_town(words, where, geocode)
    if where and _town_in_address(bare, matches, where):
        return True
    if _KINDS.search(lookup.norm(name)):
        return True
    if re.match(r"^(?:in|near|around)\s", name, re.I):
        return True
    if _WISH_CUE.search(text or ""):
        return True
    words = lookup.tokens(name)
    if words and all(w in _WISH for w in words):
        return True
    if _DATE.search(text or "") and _is_town(_typed_words(_DATE.sub(" ", name), state), [state] if state else [], geocode):
        return True                                    # "Ferndale, Ohio, Nov 2027": a town and a date
    # A town: no venue-type word and the geocoder knows the place. A near spelling of a venue is a typo of the venue.
    if (res.get("status") == "dym" and matches and closeness(q, matches[0]) >= NEAR_MISS
            and (not state or _state(matches[0]) == state)):   # a near spelling in another state loses to their town
        return False
    return _a_town(name, [state] if state else [], state, geocode) or bool(where) and _a_town(name, where, state, geocode)


def apply(q, text, res, geocode=None, home=()):
    """None = not a venue name, the model answers. Else res, possibly changed:
      elsewhere + wrong_place  the venue asked for is filed under another state than they said: say where it is
      not_found + similar_named  we do not hold it; these are only similar (never presented as the venue asked for)"""
    state = said_state(q, text)
    if not_a_venue(q, text, res, state, geocode, home):
        return None
    status, matches = res.get("status"), list(res.get("matches") or [])
    namesakes = _namesakes(q, res, state) if state and (res.get("vendor_kind") or "Venue") == "Venue" else []
    if namesakes and not any(_state(m) == state for m in namesakes):
        # We hold that name, only elsewhere: show it, labelled (owner 2026-12-27), never a different venue instead.
        other = [m for m in matches if _state(m) == state and (holds(q, m, state) or closeness(q, m) >= NEAR_MISS)]
        return dict(res, status="elsewhere", matches=namesakes[:3], wrong_place=True, elsewhere_of=state,
                    similar_here=other[:2], said_state=state, vendor_kind="Venue")
    here_named = [m for m in namesakes if _state(m) == state]
    if here_named and not any(_state(m) == state for m in matches):
        # the exact-name venue in the asked state is held but was not ranked: it is the answer, never "not found"
        return dict(res, status="found", matches=here_named[:1], wrong_place=False, said_state=state, vendor_kind="Venue")
    if (res.get("vendor_kind") or "Venue") != "Venue" or not matches:
        return res

    def similar(ms):
        ok = [m for m in ms if (not state or _state(m) == state) and closeness(q, m) >= SIMILAR]
        return dict(res, status="not_found", matches=[], pricing={}, similar_named=ok[:SIMILAR_MAX],
                    said_state=state)

    exact = [m for m in matches if _exact(q, m)]
    loc = q.get("location") or q.get("alt_location") or ""      # "<name> at <place>" is read both ways
    if status == "elsewhere" and loc and not lookup.state_of(loc):
        # "Mill Lantern at Verrin" and our Mill Lantern is somewhere else: not the venue they asked about
        def there(m):
            hay = lookup.tokens("%s %s %s" % (m.get("name") or "", m.get("address") or "", _state(m)))
            return all(lookup._best(w, hay, 0.75) >= 0.85 for w in lookup.tokens(loc))
        if not any(there(m) for m in matches):
            return similar(matches)
    if state:
        here = [m for m in matches if _state(m) == state]
        if not here:
            if exact or holds(q, matches[0], state) and closeness(q, matches[0]) >= NEAR_MISS:
                return dict(res, status="elsewhere", matches=(exact or matches)[:1], wrong_place=True,
                            elsewhere_of=state, similar_here=[], said_state=state)
            return similar([])
        matches = here
        exact = [m for m in exact if m in here]
    if exact and matches[0] not in exact:       # the venue of exactly that name leads, not a longer one
        matches = exact[:1] + [m for m in matches if m is not exact[0]]
        status = "found" if len(exact) == 1 and status != "choices" else status
    if status == "dym":
        near = [m for m in matches if holds(q, m, state) or closeness(q, m) >= NEAR_MISS]
        return dict(res, matches=near, said_state=state) if near else similar(matches)
    if status in ("found", "best", "elsewhere", "choices"):
        held = [m for m in matches if _exact(q, m) or holds(q, m, state) or closeness(q, m) >= NEAR_MISS]
        if not held:
            return similar(matches)
        if len(held) != len(matches):
            matches = held
            status = "found" if status == "choices" and len(held) == 1 else status
    return dict(res, status=status, matches=matches, said_state=state)
