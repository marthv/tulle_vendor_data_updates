"""REC_CONTEXT_QUESTIONS (default off, 2026-12-19, owner decisions): ONE closing question added by CODE when the couple's context is
missing something a planner would ask: which part of the state (when the location is state-only), then the feel of the day.

Pure functions, no model: each says whether its question applies to this turn and gives the exact words. agent.run() picks at most ONE
(order: unclear budget, then area, then style) and puts it at the end of the reply, replacing a different closing question, so a reply
never ends with two. Only after an answer that showed venues - never instead of one."""
import json
import re

import lookup
import profile_questions as pq

AREA_MARKER = "are you hoping to be near"
STYLE_QUESTION = "What feel are you picturing for the day - rustic, elegant, modern, or something else?"

_STATEWIDE = re.compile(r"\b(?:state[- ]?wide|whole state|entire state|all over|anywhere|any part|any area|all of|across (?:the )?state|"
                        r"doesn'?t matter where|don'?t care where|open to (?:any|anywhere))\b", re.I)
_NAMES = None


def _area_names():
    """Lower-case names of areas (not states): the chip cities, known place words, city hints."""
    global _NAMES
    if _NAMES is None:
        names = set(c.lower() for cs in pq.CITIES_BY_STATE.values() for c in cs)
        names |= {p for p in lookup.PLACES} | {p for p in lookup.CITY_HINTS}
        names -= {s.lower() for s in lookup.US_STATES}
        _NAMES = {n for n in names if len(n) > 2}
    return _NAMES


def _texts(messages, role):
    return [str(m.get("content") or "") for m in messages or [] if isinstance(m, dict) and m.get("role") == role]


def area_question(states):
    """"Which part of New York are you hoping to be near - Manhattan, Brooklyn, Long Island or the Hudson Valley?" """
    per = 4 if len(states) == 1 else 2
    opts = [c for s in states for c in pq.CITIES_BY_STATE.get(s, [])[:per]]
    where = " or ".join(states)
    if not opts:
        return "Which part of %s %s?" % (where, AREA_MARKER)
    tail = ", ".join(opts[:-1]) + " or " + opts[-1] if len(opts) > 1 else opts[0]
    return "Which part of %s %s - %s?" % (where, AREA_MARKER, tail)


def _sentences(text):
    return [x for x in re.split(r"(?<=[.!?])\s+(?=[A-Z$\"(0-9])", str(text or "").strip()) if x.strip()]


def is_area_question(sentence):
    """A question about WHERE in the state ("Which city or area do you want to be close to?", "Which part of Chicago...?")."""
    t = str(sentence or "").strip()
    return t.rstrip("*_\"') ").endswith("?") and bool(WORDS["area"].search(t))


def area_asked_before(messages):
    """An earlier reply in this chat already closed with an area question, in ANY wording."""
    for t in _texts(messages, "assistant"):
        ss = _sentences(t)
        if AREA_MARKER in t or (ss and is_area_question(ss[-1])):
            return True
    return False


_NOTE_AREA = re.compile(r"stay near|wants to be near|near:|which part of", re.I)


def _is_city(name):
    """A real city or area - never a state name (a state in the city slot was the original New York bug)."""
    n = str(name or "").strip().lower()
    return bool(n) and n not in {s.lower() for s in lookup.US_STATES} and n != "international"


def area_known(profile, known_area, active, searches, messages, notes=(), user_context=""):
    """The couple's area is already known. What REAL requests carry (app.py, xano.profile_of): the profile has only the STATE
    (Wedding_Location_Updated) and no city field, so a city can come only from: known_area (the couple's tapped or saved area), a city in
    the chat's filters, a city in a search this turn (the model passes the one the couple named), a saved note or the user context
    ("Wants to stay near: ..."), or a place named in what they wrote. A state name in any of these never counts as a city."""
    if _is_city(str(known_area or "").split(",")[0]) or _is_city((active or {}).get("city")):
        return True
    if any(_is_city((s.get("filters") or {}).get("city")) for s in searches or []):
        return True
    if _NOTE_AREA.search((json.dumps(notes or []) + " " + str(user_context or "")).lower()):
        return True
    users = " ".join(_texts(messages, "user")).lower()
    return bool(_STATEWIDE.search(users) or any(re.search(r"\b%s\b" % re.escape(n), users) for n in _area_names()))


def drop_area_question(text):
    """The reply's closing area question removed (the last sentence when it is one); the rest of the reply is untouched.
    Returns (text, dropped)."""
    body = str(text or "").rstrip()
    lines = body.split("\n")
    ss = _sentences(lines[-1]) if lines else []
    if not ss or not is_area_question(ss[-1]):
        return text, False
    head = " ".join(ss[:-1]).strip()
    rest = "\n".join(lines[:-1]).rstrip()
    return ("\n\n".join(x for x in (rest, head) if x) if head else rest), True


def area_applies(profile, states, known_area, active, searches, messages, notes, user_context, profile_questions, cards):
    """True when the reply showed venues for a couple whose location is only a state and nobody has named an area yet."""
    states = [s for s in (states or []) if s]
    if not states or states == ["International"] or not cards:
        return False
    if area_known(profile, known_area, active, searches, messages, notes, user_context):
        return False
    if any((q or {}).get("id") == "area" for q in profile_questions or ()):
        return False                                  # the page asks it, with tap answers
    if area_asked_before(messages):
        return False                                  # asked once in this chat already
    return True


def model_question_stays(text):
    """The reply already ends with a question of the model's own that is not about style or area: it is the more useful one."""
    ss = _sentences(str(text or "").rstrip().split("\n")[-1])
    last = ss[-1] if ss else ""
    return last.rstrip("*_\"') ").endswith("?") and not WORDS["style"].search(last) and not WORDS["area"].search(last)


def question_for(kind, states):
    return area_question(states) if kind == "area" else STYLE_QUESTION


WORDS = {"area": re.compile(r"which (?:part|area|city|region)|where in|near which|hoping to be near|want to be (?:near|close)", re.I),
         "style": re.compile(r"\bvibe|\bfeel\b|\bstyle|picturing|aesthetic|look and feel|atmosphere", re.I)}


_STYLE_WORDS = re.compile(r"\b(?:rustic|elegant|modern|boho|bohemian|romantic|vintage|industrial|classic|cozy|intimate|luxur\w+|"
                          r"glam\w*|barn|garden|ballroom|beach|waterfront|rooftop|loft|historic|whimsical|minimalist|vibe|vibes|style|"
                          r"feel|aesthetic|theme|black[- ]tie|casual|formal|relaxed|outdoor|mansion|estate|vineyard|winery|woods|forest)\b", re.I)


def style_applies(profile, active, searches, messages, notes, user_context, profile_questions, cards):
    """True when venues were shown, the profile holds no vibe or style, none has been given in this chat, and it has not been asked."""
    if not cards:
        return False
    p = profile or {}
    if p.get("wedding_vibes") or str(p.get("venue_customization") or "").strip():
        return False
    for f in [active or {}] + [(s.get("filters") or {}) for s in searches or []]:
        if f.get("vibes") or f.get("venue_types"):
            return False
    if any((q or {}).get("id") == "style" for q in profile_questions or ()):
        return False                                  # the page asks it, with tap answers
    if _STYLE_WORDS.search(" ".join(_texts(messages, "user"))):
        return False
    if re.search(r"\b(?:style|vibe|feel|setting|aesthetic)\b", (json.dumps(notes or []) + " " + str(user_context or "")).lower()):
        return False
    for t in _texts(messages, "assistant"):
        last = [s for s in re.split(r"(?<=[.!?])\s+", t.strip()) if s][-1:] or [""]
        if STYLE_QUESTION in t or (last[0].endswith("?") and WORDS["style"].search(last[0])):
            return False                              # asked once in this chat already
    return True


def pick(profile, states, known_area, active, searches, messages, notes, user_context, profile_questions, cards, text=""):
    """The ONE question to end the reply with: "area", else "style", else "". Never both."""
    if area_applies(profile, states, known_area, active, searches, messages, notes, user_context, profile_questions, cards):
        return "area"
    if style_applies(profile, active, searches, messages, notes, user_context, profile_questions, cards):
        return "style"
    return ""
