"""REC_DEAD_END_FIXES (2026-12-08): three Assistant dead ends found in the usage study (decisions_2026-12-07/assistant_usage).
Pure helpers, no network. Everything here is reached only when config.DEAD_END_FIXES is on.

1. A request for the SOURCE document ("the source pdf and not ai summary", "where does this number come from") is answered
   with the venue's card and its existing "Open pricing PDF" control (app._source_fast).
2. A control message ("nevermind", "start over", "stop") or an exclusion ("exclude New York City", "not in Ohio") is never a
   venue name: app._lookup_fast skips the name lookup for it and the model reads it as a change to the search.
3. DEAD_END_RULES: no bare refusals (prompt text, appended in agent.system_prompt).
"""
import re

# ---------------------------------------------------------------- 1. the page's venue id ("undefined")
# The bubble builds its surface as "bubble:/vendors/<page param>?v=<vendor_idx>"; the page param (and, if the page variable
# is empty, the value after v=) arrives as the literal text "undefined" (usage rows: "bubble:/vendors/undefined-copy").
_JUNK = {"", "undefined", "null", "none", "nan", "false", "0", "[object object]"}
_V = re.compile(r"[?&]v=([^&#]*)")


def real_id(value):
    """The id as text, or None when it is empty or one of the placeholder strings a page sends when its variable is unset."""
    if value is None or isinstance(value, bool):
        return None
    s = str(value).strip()
    return None if s.lower() in _JUNK else s


def page_vendor_idx(surface):
    """The vendor_idx (digits) the bubble's surface carries after ?v=, else None ("undefined", "", "abc", "0" -> None)."""
    m = _V.search(surface or "")
    s = real_id(m.group(1)) if m else None
    return s if s and s.isdigit() else None


def page_vendor_ref(surface):
    """("idx", digits) or ("id", Vendor_ID text) from the surface's ?v=, else None. The bubble sends the FIRST of the page's
    vendor_id / vendor_idx / vendor / id query parameters, so ?v= is a Vendor_ID (e.g. "V1675") as often as a row index."""
    m = _V.search(surface or "")
    s = real_id(m.group(1)) if m else None
    if not s:
        return None
    return ("idx", s) if s.isdigit() else ("id", s)


# ---------------------------------------------------------------- 2. commands are not venue names
_CONTROL_WORDS = (r"never ?mind|nvm|disregard|forget (?:it|that|about it)|ignore (?:it|that)|cancel|stop|start over|"
                  r"start again|restart|reset|undo|go back|back|clear(?: (?:all|filters|everything))?|no|nope|nah|"
                  r"no thanks|no thank you|not now|skip|skip it|ok|okay|done|that'?s all|exit|quit")
_CONTROL = re.compile(r"^(?:please\s+|just\s+)?(?:%s)(?:\s*(?:[-,;.:!]+|and|then)\s*(?:%s|thanks|thank you|please))*$"
                      % (_CONTROL_WORDS, _CONTROL_WORDS), re.I)
_EXCLUDE = re.compile(r"^(?:(?:please|just|can you|could you)\s+)?(?:exclude|excluding|without|except|avoid|skip|not in|not|"
                      r"no|anywhere but|anything but|nothing in|remove|drop|ignore)\s+\S", re.I)


def _norm(text):
    t = " ".join(str(text or "").replace("’", "'").replace("–", "-").replace("—", "-").split())
    return t.strip(" .!?")


def classify(text):
    """"control" (nevermind / start over / stop / no), "exclusion" (exclude NYC / not in Ohio / no Texas) or None."""
    t = _norm(text)
    if not t or len(t) > 80:
        return None
    if _CONTROL.match(t):
        return "control"
    if _EXCLUDE.match(t) and len(t.split()) <= 8:
        return "exclusion"
    return None


# ---------------------------------------------------------------- 2b. a missed "name" that is evidently not a venue name
# 2026-12-08, usage study: 20 of the 90 "We don't have <their words> in Tulle yet" answers were not venue names
# ("pricing", "estate multi day", "im looking for a bar tender", "Texas city", "Algonquin Illinois", an area list...).
# lookup.py already holds the rules that catch most of them, but behind flags that default off (LOOKUP_GUARD,
# NAME_MATCH_V2, LOOKUP_V3 / LOOKUP_EDITS). With REC_DEAD_END_FIXES on, a MISS is re-read with those rules on. Applied
# only after the search found nothing, so a venue we do have is still answered whatever it is called.
# Two small additions, both about places: one distinctive word + a full state name ("Algonquin Illinois"), and a name
# ending in a place-type word ("Murrells inlet"). Anything else keeps today's reply: a wrongly kept "we don't have it"
# is the status quo; a wrongly dropped one hides a real venue from the data team's request list.
_PLACE_SUFFIX = {"inlet", "township", "borough"}


def not_a_name(text, q):
    """True when a lookup that MISSED was not a venue name, so the model should answer it and no add-request is sent.
    text: the message as typed; q: lookup.detect's result for it. Pure, no network."""
    import lookup     # local: dead_ends stays importable on its own
    if not q:
        return False
    strict = lookup.detect(text, "", v2=True, guard=True, dym=True, v3=True, edits=True, strict=True)
    if strict is None or strict.get("soft") == "exact":
        return True                       # area list / question / need words only / "gluten free wedding cake"
    if q.get("location") or q.get("cue"):
        return False                      # "do you have pricing for X" names X
    alt = lookup.norm(q.get("alt_location") or "")
    alt_ws = lookup.tokens(q.get("alt_name") or "")
    if alt in lookup.US_STATES and len(alt_ws) == 1 and alt_ws[0] not in lookup.GENERIC:
        return True                       # "Algonquin Illinois": one word and a state is a town
    ws = lookup.tokens(q.get("name") or "")
    return 2 <= len(ws) <= 3 and ws[-1] in _PLACE_SUFFIX and not any(w in lookup.GENERIC for w in ws)


# ---------------------------------------------------------------- 1. asking for the source document
_SOURCE = (
    re.compile(r"\b(?:source|original|actual|real|raw|underlying)\s+(?:pdf|document|doc|sheet|file|pricing|price sheet|"
               r"pricing sheet|price list|brochure)", re.I),
    re.compile(r"\bpdf\b.{0,30}\b(?:not|instead of|rather than|and not|without)\b.{0,20}\b(?:ai|summary|summar\w+)\b", re.I),
    re.compile(r"\b(?:not|instead of|rather than|without)\b.{0,12}\b(?:ai|an ai|the ai)\b.{0,12}\b(?:summary|summar\w+)\b", re.I),
    re.compile(r"\b(?:show|see|open|view|get|send|give|pull up|read)\b.{0,25}\b(?:the |its |their )?"
               r"(?:pricing |price )?(?:pdf|pricing sheet|price sheet|price list|pricing document)\b", re.I),
    re.compile(r"\bwhere (?:does|did|do|is) (?:this|that|the|these|those|it|they|your)\b.{0,40}\b(?:number|numbers|figure|"
               r"figures|price|prices|pricing|cost|costs|estimate|data|info|information)\b.{0,20}\b(?:come|coming|from)\b", re.I),
    re.compile(r"\bwhere (?:are|is) (?:you|this|that|these|those|the)\b.{0,30}\b(?:getting|got|pulling|from)\b", re.I),
    re.compile(r"\b(?:can|could|may) i (?:see|get|view|have|read|open)\b.{0,25}\b(?:the |its |their )?(?:pricing |price )?"
               r"(?:sheet|pdf|document|price list|brochure)\b", re.I),
    re.compile(r"\b(?:proof|evidence|backup|back up)\b.{0,20}\b(?:price|prices|number|numbers|figure|pricing)\b", re.I),
)
_MEDIA_ONLY = re.compile(r"\b(?:pdfs? (?:for|of) (?:photographers?|djs?|florists?|bands?))\b", re.I)


def is_source_request(text):
    t = _norm(text)
    if not t or len(t) > 240:
        return False
    return any(p.search(t) for p in _SOURCE) and not _MEDIA_ONLY.search(t)


def name_after(text):
    """A venue name typed after for / of / from / at ("show me the actual pdf for Kohl Mansion" -> "Kohl Mansion"), else ""."""
    t = _norm(text)
    m = re.search(r"\b(?:for|of|from|at|about|on)\s+(?:the\s+)?(?!(?:this|that|it|them|these|those|here|my|our|a|an|the)\b)"
                  r"(.{3,70})$", t, re.I)
    if not m:
        return ""
    name = re.sub(r"\s+(?:please|thanks|thank you)$", "", m.group(1).strip(" ,.-"), flags=re.I)
    return name if 1 <= len(name.split()) <= 7 else ""


def single_card_vendor(cards):
    """The one vendor of a turn's cards, else None (zero or several: which one is not known)."""
    seen = {}
    for c in cards or []:
        if isinstance(c, dict) and real_id(c.get("vendor_id")):
            seen.setdefault(str(c["vendor_id"]), c)
    return next(iter(seen.values())) if len(seen) == 1 else None


# ---------------------------------------------------------------- 3. no bare refusals
DEAD_END_RULES = (
    "NO BARE REFUSALS. When you cannot do what the couple asked (a vendor type or region Tulle holds no data for, a figure "
    "no tool returned, a document we do not have), the reply has three parts, in this order: (1) the FIRST sentence says "
    "plainly what you cannot do, in their terms, with no apology paragraph; (2) the next sentence gives the part you CAN do "
    "or the closest thing Tulle does hold, from a tool result (use whats_in_state or a search when it helps); (3) the reply "
    "ENDS with one concrete next step the couple can take (a named search to run, a place to look in Discover Vendors, or "
    "the one fact you need from them). Never end on the refusal, never refuse a whole question when part of it can be "
    "answered, and never invent data to fill the gap.\n"
    "- A message that only says to exclude, skip or stop something (\"exclude New York City\", \"not in Ohio\", \"no "
    "Texas\") changes the current search: apply it and show the result. It is never a venue name.\n"
    "- A message that is only a control (\"nevermind\", \"start over\", \"stop\") needs one short sentence back, ending "
    "with what they can ask next. It is never a venue name and never gets venue cards.")
