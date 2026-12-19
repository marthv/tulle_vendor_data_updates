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


def area_applies(profile, states, known_area, active, searches, messages, notes, user_context, profile_questions, cards):
    """True when the reply showed venues for a couple whose location is only a state and nobody has named an area yet."""
    states = [s for s in (states or []) if s]
    if not states or states == ["International"] or not cards:
        return False
    if (profile or {}).get("Wedding_Location") or known_area or (active or {}).get("city"):
        return False
    if any((s.get("filters") or {}).get("city") for s in searches or []):
        return False
    if any((q or {}).get("id") == "area" for q in profile_questions or ()):
        return False                                  # the page asks it, with tap answers
    users = " ".join(_texts(messages, "user")).lower()
    if _STATEWIDE.search(users) or any(re.search(r"\b%s\b" % re.escape(n), users) for n in _area_names()):
        return False
    if re.search(r"stay near|wants to be near|near:|which part of", (json.dumps(notes or []) + " " + str(user_context or "")).lower()):
        return False
    if any(AREA_MARKER in t for t in _texts(messages, "assistant")):
        return False                                  # asked once in this chat already
    return True


def question_for(kind, states):
    return area_question(states) if kind == "area" else STYLE_QUESTION


WORDS = {"area": re.compile(r"which (?:part|area|city|region)|where in|near which|hoping to be near|want to be (?:near|close)", re.I),
         "style": re.compile(r"\bvibe|\bfeel\b|\bstyle|picturing|aesthetic|look and feel|atmosphere", re.I)}


def pick(profile, states, known_area, active, searches, messages, notes, user_context, profile_questions, cards, text=""):
    """The ONE question to end the reply with: "area", or "" (style is added in its own step)."""
    if area_applies(profile, states, known_area, active, searches, messages, notes, user_context, profile_questions, cards):
        return "area"
    return ""
