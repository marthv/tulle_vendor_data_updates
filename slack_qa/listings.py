"""The listings report (spec 2026-12-27, slice 2): venues and vendors, pricing PDFs, price on file, typical venue fee,
by state, city and category. Code reads the question and code counts; no model is involved, so the report router keeps
exactly the words it had before this report existed.

Definitions follow what the app shows couples:
  visible listing  table 11 Validated_Data = "1", merged duplicates out (the search, ep119)
  category         table 11 Category, exact text (the search's category filter)
  DJs / bands      Entertainment listings whose Type_of_Entertainment says DJ / Band; listings with no type are said
  state            table 11 flt_states (the search's state filter): a listing naming two states counts in both;
                   states switched off for a category (table 61) show couples nothing
  city             read from the listing's address (table 11 has no city column)
  pricing PDF      table 10 row with Show_PDF on and a file link, filed on that listing (the venue page, ep93)
  price on file    a peak-season Saturday venue fee, food-and-beverage minimum or per-person figure (the three the
                   search price filters use; fn21 rebuilds them without hidden PDFs)
  venue fee        flt_min_venue_fee: the lowest peak-season Saturday venue fee on the listing's primary pricing PDF.
                   Typical fees are US only: fees elsewhere are stored in more than one currency.

The guard against a wrong number: every word of the question must be understood. A word this code can't apply
("outdoor", "under 5,000", "this month", "near") means "I can't count that yet", never a silently dropped filter. Words
that can change a question ("same", "one", "state", "all") count as understood only inside a phrase the code applies
(PHRASES). A place that only looks like one I know is asked about, not guessed. What the code reads differently from
what was typed ("tx", a typo), and a place kept from earlier in the thread, is said in the answer."""
from __future__ import annotations

import difflib
import re
import statistics
import time
from collections import Counter
from datetime import datetime, timezone

from dedupe import US_STATES

CANT = "I can't count that yet"
LISTED_METRICS = ("without_pdf", "without_price", "pdf_no_price", "missing", "without_fee", "pdf_no_fee",
                  "price_no_fee")
PRICE_FIELDS = ("flt_min_venue_fee", "flt_min_ppfb", "flt_min_fbmin")
PRICED_CATEGORIES = ("Venue", "Photography", "Entertainment")
MAX_NAMES = 15

# --- is this a question about listings at all? --------------------------------------------------------------------
_NOUN = (r"(?:venues?|vendors?|listings?|photographers?|photography|florists?|flowers|caterers?|catering|planners?|"
         r"djs?|bands?|entertainment|beauty|pdfs?|pricing\s+(?:guides?|sheets?)|(?:venue\s+)?fees?)")
_MISSING_IN = r"\bwhat(?:'s|s| is| are)? missing (?:in|for)\b"
_SHAPE = (r"\b(?:how many|how much|number of|count|total|which|list|show|average|avg|median|mean|typical|usual|with|without|"
          r"no|not|missing|lack\w*|coverage|percent\w*|share|breakdown|split|by|per|in|have|has|give|gimme|any|cost)\b")
# A question about what was built or changed belongs to the change history.
_HISTORY_CUE = re.compile(
    r"^\W*(?:why|when|did|has|was|were|is there|are we|do couples|how do(?:es)?|(?:is|are) (?:the|our|that|this|it))\b|"
    r"\bon or off\b|\bstill (?:on|off|live)\b|\b(?:why|changed?|changes|"
    r"ship(?:ped|s)?|deploy\w*|publish\w*|launch\w*|released?|filters?|page|button|screen|pop-?up|card|banner|experiment\w*|"
    r"tests?|bugs?|fixed|feature|work(?:s|ing|ed)|go(?:es)? live|went live|should|can we|could we|log ?in|portal|emails?|"
    r"paywall|sort(?:ed|ing)?|decided?|said|notes)\b", re.I)
# A question for one of the other reports, or for a bot command.
_OTHER_CUE = re.compile(
    r"\b(?:requests?|lookups?|looked|view(?:s|ed)?|open(?:ed|s)?|export\w*|table|payments?|paid|pay|revenue|sign-?ups?|"
    r"users?|couples?(?!\s+(?:can\s+)?see)|usage|nps|ratings?|save offer|tt60|tt20|saved?|downloads?|clicks?|merged?|"
    r"merges|duplicates?|waiting|approvals?|applied|report|asked for|searched)\b|^\W*(?:hide|unhide|restore|merge|change|"
    r"set|update|correct)\b", re.I)
_COUNT_PHRASE = re.compile(r"\b(?:how many|number of|count of)\b", re.I)
_METRIC_WORD = re.compile(r"\b(?:pdfs?|pric\w+|fees?|costs?|missing|average|avg|median|mean|typical|usual|how much|coverage)\b",
                          re.I)
_DATA_NOUN = re.compile(r"\b(?:venues?|vendors?|listings?|photographers?|florists?|caterers?|planners?|djs?|bands?|pdfs?|"
                        r"couples?|sign-?ups?|users?|payments?|fees?|cit(?:y|ies)|states)\b", re.I)
_OPENER = re.compile(r"^\W*(?:(?:ok|okay|cool|great|nice|thanks|and|so)\b[\s,.!]*)*?(?:and|what about|how about|same|also|now|"
                     r"then)\b", re.I)

_CATEGORY_WORDS = (
    ("Food and Beverage", r"food\s+(?:and|&)\s+beverage(?:\s+(?:vendors?|listings?))?|caterers?|catering"),
    ("Wedding Planner", r"wedding\s+planners?|planners?"),
    ("Venue", r"(?:wedding\s+)?venues?"),
    ("Photography", r"photographers?|photography"),
    ("Entertainment", r"entertainment"),
    ("Flowers", r"florists?|flowers?"),
    ("Beauty", r"beauty"),
)
_SUBTYPES = (("DJ", r"(?:wedding\s+)?dj'?s?"), ("Band", r"(?:wedding\s+|live\s+)?bands?"))
_VOCAB = set("""a about all also altogether am an and any are aren't arent as at be both breakdown broken but by called can
category categories cities city cost costs could count counted counts couple couples coverage csv currently do does
doesn't doesnt don't dont down each every exist exists export fee fees file files find for from get gimme give got guide
guides has have haven't havent having hello hey hi how i i'd if in instead is isn't isnt it its just know lack lacking
lacks like list listed listing listings lists look many me mean median much name names need no none not now number of ok
okay on one ones or our out overall peak per percent percentage please pls plz price priced prices pricing pdf pdfs
proportion right saturday same season see share sheet sheets show showing shown shows split spreadsheet state states
still tell than thank thanks that the their them then there there's theres these they this those to today too total
tulle bot typical up us usual average avg we what what's whats where which who whose with within without wedding
weddings would yet you your vendor vendors app live visible missing can't cant w""".split())
# Words the bot knows (for typos, places and the name check) but that must not be read past on their own: each can change
# what is being asked. They count only inside the phrases below.
_PHRASE_ONLY = set("""share same one just right city cities name names state states all each every file files guide guides
hi category categories list saturday peak season out need couple couples wedding weddings than where sheet sheets
none broken down split breakdown called""".split())
_FREE = _VOCAB - _PHRASE_ONLY
_MOST = {"most", "fewest", "least"}
# Parts of a state and areas: a few addresses name them, so counting those as a "city" would badly undercount.
_AREA_WORDS = {"north", "south", "east", "west", "northern", "southern", "eastern", "western", "central", "coastal",
               "downtown", "upstate"}
_AREAS = ("bay area", "hudson valley", "napa valley", "wine country", "hill country", "cape cod", "long island",
          "lake tahoe", "new england", "midwest", "hamptons")
_PDF = r"(?:(?:pricing|price)\s+(?:pdfs?|guides?|sheets?)|pdfs?)"
_NEG = r"(?:no|not|without|missing|lack(?:s|ing)?|don'?t|doesn'?t|isn'?t|aren'?t|haven'?t|can'?t)"
_PRICE = r"(?:prices?|priced|pricing|fees?|costs?)"
# Keywords a typo may be read as. Only words whose near misses are not words of their own: "estate" must never become
# "states", "pricey" "price", or "indian" "Indiana" - that would drop a filter without saying so.
_KEYWORDS = "venues vendors photographers photography florists caterers planners entertainment pricing average".split()
# Phrases that use one of _PHRASE_ONLY in a way this code does apply. Blanked before the unknown-word check.
_PHRASES = (
    r"\b(?:list )?(?:them|these|those) all\b", r"^\W*(?:hi|hey|hello)\b", r"\bjust (?:curious|wondering|checking)\b", r"\bright now\b",
    r"^\W*(?:and\s+)?same\s+(?:for|in|but|question)\b",
    r"\b(?:pricing|price)\s+(?:pdfs?|guides?|sheets?)\b", r"\bpdfs?\s+files?\b", r"\bon file\b",
    r"\b(?:as|in) a (?:csv )?file\b", r"\b(?:find|broken) out\b", r"\bout of(?=\s+(?:the|our|these|them|all)\b)",
    r"\bi need(?: to know)?\b",
    r"\b(?:to )?couples? (?:can |could )?see\b", r"\b(?:shown|visible) to couples\b",
    r"\bwedding(?=\s+(?:vendors?|listings?|pdfs?)\b)",
    r"(?<!\bno )(?<!missing )(?<!without )(?<!lacking )\b(?:list|give(?: me)?|show(?: me| us)?|send(?: me)?|what are|with)"
    r" (?:the |their |all (?:the )?)?names?\b", r"\bnames? of(?= (?:the|all|our|those|these)\b)",
    r"(?<!no )(?<!missing )(?<!without )(?<!lacking )\btheir names?\b",
    r"^\W*(?:please |pls |can you |could you )?list\b", r"(?<!price )(?<!pricing )\blist of\b",
    r"(?<!price )(?<!pricing )\b(?:a|the) list\b", r"\blist (?:them|the|all|those|these|our)\b",
    r"\bfile (?:of|with)\b", r"\bin all\b(?=\s*\??\s*$)",
    r"\ball(?=\s+(?:of\s+)?(?:the|our|these|those|them)\b)",
    r"\ball(?=\s+(?:wedding\s+)?(?:venues?|vendors?|listings?|photographers?|florists?|caterers?|planners?|djs?|bands?)\b)",
    r"\ball (?:the )?categories\b", r"\b(?:in )?all (?:the )?states\b", r"\beverywhere\b",
    r"\bwhat(?:'s| is)? the share\b", r"\b(?:what|the) share of\b", r"\bwhat share\b",
)
_BY_PHRASE = r"\b(?:by|per|each|every|which|what)\s+(?:the\s+)?(?:states?|categor(?:y|ies))\b"
_FEE_DAY = r"\b(?:peak(?:[- ]season)?|saturdays?|season)\b"
# Said in a thread: the earlier place is not to be kept.
_OVERALL = r"\b(?:overall|in total|altogether|everywhere|all states|across the board)\b|\bin all\b(?=\s*\??\s*$)"
# Wordings that turn a question round or join two: refused before anything is counted.
_TURNED = (
    (r"\bwith (?:and|or) without\b|\bor not\b", "ask for with or without, one at a time"),
    (r"\b(?:not|aren'?t|isn'?t|don'?t|doesn'?t)\s+(?:missing|without|lacking|lack)\b",
     "say it the plain way round (\"with a price\", \"with a PDF\")"),
    (r"(?:\bnot|n't)\s+(?:located\s+)?(?:in|from|at)\b", "I can't count everywhere except one place"),
    (r"\bat (?:least|most)\b", "I can't count \"at least\" or \"at most\""),
)
# State codes that are also everyday words: only read as a state right after "in" or a comma.
_WORD_CODES = {"in", "or", "me", "hi", "ok", "oh", "la", "al", "de", "co", "id", "ma", "pa", "mo", "ne", "ms"}
_CITY_ALIASES = {"new york city": ("new york", "New York"), "nyc": ("new york", "New York"), "atx": ("austin", "Texas"),
                 "philly": ("philadelphia", "Pennsylvania"), "vegas": ("las vegas", "Nevada"),
                 "sf": ("san francisco", "California"), "nola": ("new orleans", "Louisiana")}
# Where a word code is written as a place: straight before a listing word ("ok venues").
_BEFORE_NOUN = r"(?:^\W*|\b(?:how many|number of|count of|count|list|the|all|our|any|and|about|for|which|of)\s+)$"
# Openers that say nothing. "hi" is not here: _PHRASES handles it, and "HI venues" is Hawaii.
_FILLER = re.compile(r"^\W*(?:(?:yo|hey|so|ok\s+so|okay\s+so)\b[\s,.!]*)+(?=\w)", re.I)
# Words that need a date. Neither the PDF table nor the listing table says when a row was added.
_WHEN = (r"\b(?:today|tonight|yesterday|tomorrow|(?<!\bin )new|newly|newest|recent|recently|latest|lately|added|since|ago|"
         r"(?:this|last|past|previous) (?:morning|afternoon|week|weekend|month|quarter|year|few)|weeks?|months?|years?|days?)\b")
# Venues we don't hold: there is nothing to count them from.
_HELD = r"(?!\s+(?:(?:a|an|any|the)\s+)?(?:venue\s+)?(?:pdfs?|pric\w*|fees?))"     # "... a price for" = ones we hold
_NOT_HELD = (rf"\bmissing from\b|\b(?:are|is) (?:we|tulle) (?:still )?missing\b{_HELD}|"
             rf"\b(?:we(?: are|'re)|tulle is) (?:still )?missing\b{_HELD}|"
             r"\bmissing (?:venues?|vendors?|listings?|photographers?|florists?|caterers?|planners?)\b(?!\s+fees?)|"
             rf"\b(?:don'?t|do not|doesn'?t|does not) (?:we|tulle) (?:yet )?have\b{_HELD}|"
             rf"\b(?:we|tulle) (?:don'?t|do not|doesn'?t|does not) (?:yet )?have\b{_HELD}|"
             r"(?:\bnot|n't) (?:yet )?(?:listed\b|(?:on|in) (?:tulle|(?:the|our) (?:app|site|list|database)))")
# "of those": the thing asked about is what the earlier answer counted.
_REF = r"\b(?:those|these|them|ones|their)\b|\bof (?:that|which)\b"
# Figures that are a set of listings a follow-up can narrow.
_SETS = ("with_pdf", "without_pdf", "with_price", "without_price", "pdf_no_price", "missing", "with_fee", "without_fee",
         "with_both", "pdf_no_fee", "price_no_fee")
_SET_WORDS = {"with_pdf": "with a pricing PDF", "without_pdf": "with no pricing PDF", "with_price": "with a price on file",
              "without_price": "with no price on file", "pdf_no_price": "with a pricing PDF but no price on file",
              "missing": "missing a pricing PDF or a price", "with_fee": "with a venue fee on file",
              "without_fee": "with no venue fee on file", "with_both": "with both a pricing PDF and a price on file",
              "pdf_no_fee": "with a pricing PDF but no venue fee", "price_no_fee": "with a price on file but no venue fee"}
_YES = {"yes", "yep", "yeah", "y"}
_NO = {"no", "nope", "n"}
US = "US"
_NOT_STATES = ("International", "Mexico", "Canada", "Australia")


class Cannot(Exception):
    """Refuse with a reason; the reply starts "I can't count that yet". meant = (typed, [what it may be]) when the
    reason is a "did you mean" question."""
    meant: tuple | None = None


class NotListing(Exception):
    """Looked like it might be about listings but isn't a count: the change history gets it."""


def _norm(q: str) -> str:
    q = (q or "").replace("’", "'").replace("‘", "'")
    q = re.sub(r"<[^|>]+\|([^>]+)>", r"\1", q)
    q = re.sub(r"(?<!\w)w/o(?!\w)", "without", q, flags=re.I)
    q = re.sub(r"(?<!\w)w/\s*", "with ", q, flags=re.I)
    return _FILLER.sub("", " ".join(q.split()))


def _cut(text: str, start: int, end: int) -> str:
    return text[:start] + " " * (end - start) + text[end:]


def is_listing_ask(question: str) -> bool:
    """A question that wants a number or list about listings: it must never be answered from the change history."""
    q = _fix_keywords(_norm(question))[0]
    if _HISTORY_CUE.search(q) or _OTHER_CUE.search(q):
        return False
    if re.search(_MISSING_IN, q, re.I) or re.search(r"\ball[- ]in\s+(?:price|pricing|cost)", q, re.I):
        return True                                   # "all in price in texas" names no listing: refused, not guessed
    return bool(re.search(rf"\b{_NOUN}\b", q, re.I) and re.search(_SHAPE, q, re.I))


def is_data_count(question: str) -> bool:
    """A count the report router didn't place: better refused than answered from the change history."""
    q = _norm(question)
    return bool(_COUNT_PHRASE.search(q) and _DATA_NOUN.search(q) and not _HISTORY_CUE.search(q))


def is_follow_up(question: str) -> bool:
    """Shaped like "and in ohio?" / "which ones have no price?" (only used under an earlier listings question)."""
    q = _norm(question)
    if _HISTORY_CUE.search(q) or _OTHER_CUE.search(q) or len(q.split()) > 12:
        return False
    return bool(_OPENER.search(q) or re.search(r"\b(?:ones|those|them|is that from)\b", q, re.I) or len(q.split()) <= 4)


def _fix_keywords(q: str) -> tuple[str, list[str]]:
    """Read close typos of the report's own words ("veneus" -> "venues")."""
    said: list[str] = []

    def fix(m):
        w = m.group(0)
        low = w.lower()
        before = q[: m.start()].lower().split()
        if len(low) < 5 or low in _VOCAB or low in _KEYWORDS or low + "s" in _KEYWORDS or low == "venue" \
                or (before and before[-1] in ("in", "at")):
            return w
        hit = difflib.get_close_matches(low, _KEYWORDS, n=1, cutoff=0.82)
        if not hit or hit[0][:2] != low[:2]:
            return w
        said.append(f"{w} as {hit[0]}")
        return hit[0]

    return re.sub(r"(?<![\w'])[A-Za-z]+(?![\w'])", fix, q), said


def countries(rows: list[dict]) -> list[str]:
    """Country names saved on listings. One that is also a city in our addresses ("Paris") is a data slip, not a
    country."""
    cities = known_cities(rows)
    return sorted({t[8:] for r in rows for t in (r.get("flt_states") or [])
                   if str(t).startswith("country:") and _city_key(t[8:]) not in cities})


def _state_names() -> list[str]:
    return [n for n in US_STATES if n != "district of columbia" and not n.startswith("washington d")
            and not n.startswith("washington,")]


def _title(n: str) -> str:
    return " ".join(w.capitalize() for w in n.split())


def _code_state(code: str) -> str:
    code = code.replace(".", "").lower()
    if code == "dc":
        return "Washington DC"
    return next((_title(k) for k, v in US_STATES.items() if v == code), "")


def find_places(text: str, rows: list[dict], said: list[str] | None = None) -> tuple[list[str], str]:
    """(state / country tokens named in the text, the text with them blanked out)."""
    said = [] if said is None else said
    found: list[str] = []
    names: list[tuple[str, str]] = [(r"washington,?\s+d\.?\s?c\.?|district of columbia", "Washington DC"),
                                    (r"washington\s+state", "Washington")]
    names += [(re.escape(n), _title(n)) for n in sorted(_state_names(), key=len, reverse=True)]
    names.append((r"international", "International"))
    for c in sorted(countries(rows), key=len, reverse=True):
        if c.lower() not in US_STATES and c != "United States":
            names.append((re.escape(c.lower()), "country:" + c))
    names.append((r"(?:the\s+)?(?:united states(?: of america)?|usa|u\.s\.a?\.?)|the\s+us|(?<=\bin )us|america", US))
    for pat, token in names:
        while True:
            m = re.search(rf"(?<![\w-])(?:{pat})(?![\w-])", text, re.I)
            if not m:
                break
            found.append(token)
            text = _cut(text, *m.span())
    m = re.search(r"(?<![\w])US(?![\w])", text)
    if m:
        found.append(US)
        text = _cut(text, *m.span())
    # two-letter codes: any case; the ones that are also words only right after "in" or a comma
    pos = 0
    while True:
        m = re.compile(r"(?<![\w'.&/-])(D\.C\.|[A-Za-z]{2})(?![\w'&/-])").search(text, pos)
        if not m:
            break
        pos = m.end()
        raw = m.group(1)
        code = raw.replace(".", "").lower()
        state = _code_state(code)
        if not state:
            continue
        if code == "la":                             # LA is Los Angeles as often as Louisiana
            before = text[: m.start()].rstrip()
            town = q_before = re.sub(r",\s*$", "", before).lower()
            written = raw == "LA" and (before.endswith(",") and not re.search(r"\bin\s*,$", before, re.I)
                                       or any(q_before.endswith(c) for c in known_cities(rows)))
            if written:
                found.append(state)
                text = _cut(text, *m.span(1))
            elif re.search(r"(?:\b(?:in|at)|,)$", before, re.I) or re.match(r"\s*(?:venues?|vendors?|listings?)\b",
                                                                            text[m.end():], re.I):
                e = Cannot("did you mean Louisiana or Los Angeles? Write it in full")
                e.meant = (raw, ["Louisiana", "Los Angeles"])
                raise e
            continue
        if code in _WORD_CODES:
            before, after = text[: m.start()], text[m.end():]
            # one space: "in texas in total" leaves a gap where Texas was, and that "in" is not Indiana
            after_in = re.search(r"\bin $", before, re.I) and not re.match(r"\s+(?:a|an|the|total|all)\b", after)
            # "Tulsa, OK" (or a place already blanked, then a comma); "..., ok?" is not Oklahoma
            stem = before.rstrip(" ,").lower()
            after_city = re.search(r",\s*$", before) and (re.search(r"\s{2,},\s*$", before)
                                                           or any(stem.endswith(c) for c in known_cities(rows))) \
                and not (raw != raw.upper() and (re.match(r"\s*\?", after) or code in ("in", "or", "me", "hi"))) \
                and not re.match(r"\s+(?:a|an|the|total|all)\b", after)
            before_noun = re.match(rf"\s+{_NOUN}\b", after, re.I) and re.search(_BEFORE_NOUN, before, re.I) \
                and (raw == raw.upper() or code in ("ok", "oh"))
            if not (after_in or after_city or before_noun):
                continue
        if raw != raw.upper():
            said.append(f"{raw} as {state}")
        found.append(state)
        text = _cut(text, *m.span(1))
    return list(dict.fromkeys(found)), text


_CITY_CACHE: tuple = (None, {})


def known_cities(rows: list[dict]) -> dict[str, int]:
    """city (as city_of reads it) -> listings. Built once per loaded list."""
    global _CITY_CACHE
    if _CITY_CACHE[0] is not rows:
        c = Counter(city_of(r.get("Address"))[0] for r in rows if str(r.get("Validated_Data")) == "1")
        _CITY_CACHE = (rows, {k: n for k, n in c.items() if re.fullmatch(r"[a-z][a-z' -]{2,}", k) and len(k.split()) <= 4})
    return _CITY_CACHE[1]


def _swapped(word: str, name: str) -> bool:
    return any(word[:i] + word[i + 1] + word[i] + word[i + 2:] == name for i in range(len(word) - 1))


def _sure(typed: str, name: str) -> bool:
    """A typo safe to read without asking: two letters swapped or one letter left out, in a long name."""
    typed, name = typed.lower(), name.lower()
    if len(name.replace(" ", "")) < 8:
        return False
    return (len(typed) == len(name) and _swapped(typed, name)) or (
        len(typed) == len(name) - 1 and any(name[:i] + name[i + 1:] == typed for i in range(len(name))))


def _near(typed: str, name: str, said: list[str]) -> str:
    """Take the near miss as `name` (and say so), or ask."""
    if not _sure(typed, name):
        e = Cannot(f"I don't know \"{typed}\". Did you mean {name}? Reply \"yes\", or ask again with the spelling you mean")
        e.meant = (typed, [name])
        raise e
    said.append(f"{typed} as {name}")
    return name


def _fix_places(q: str, rows: list[dict], said: list[str]) -> str:
    """Close misses of state names, and of a city written after "in": read them only when certain, else ask."""
    cities = known_cities(rows)
    states = _state_names()
    state_words = {w for n in states for w in n.split()}
    known = _VOCAB | state_words | {w for c in cities for w in c.split()} | {c.lower() for c in countries(rows)}
    for n in (x for x in states if " " in x):                       # "new yrok", "north carlina"
        k = len(n.split())
        words = list(re.finditer(r"[A-Za-z]+", q))
        for i in range(len(words) - k + 1):
            part = q[words[i].start(): words[i + k - 1].end()]
            low = part.lower()
            if low != n and low.split()[0] == n.split()[0] and low not in states and any(w not in known for w in low.split()) \
                    and difflib.SequenceMatcher(None, low, n).ratio() >= 0.85:
                q = q[: words[i].start()] + _near(part, _title(n), said) + q[words[i + k - 1].end():]
                break
    for m in reversed(list(re.finditer(r"(?<![\w'])[A-Za-z]+(?![\w'])", q))):
        w, low = m.group(0), m.group(0).lower()
        if low in known or len(low) < 4:
            continue
        single = [n for n in states if " " not in n]
        hit = [n for n in single if len(n) == len(low) and _swapped(low, n)]
        if not hit and len(low) >= 5:
            # "marine venues" is not Maine: a looser match counts only where a place is written, or when it is very close
            placed = re.search(r"(?:\b(?:in|at)\s+|,\s*)$", q[: m.start()], re.I)
            hit = difflib.get_close_matches(low, single, n=1, cutoff=0.8 if placed else 0.9 if len(low) >= 8 else 1.0)
        new = _title(hit[0]) if hit else ""
        if not new and len(low) >= 5 and re.search(r"\b(?:in|at)\s+$", q[: m.start()], re.I):
            near = [c for c in difflib.get_close_matches(low, list(cities), n=3, cutoff=0.83)
                    if c[:2] == low[:2] and cities[c] >= 10]
            if len(near) == 1:
                new = near[0].title()
        if new:
            q = q[: m.start()] + _near(w, new, said) + q[m.end():]
    return q


def _find_city(text: str, q: str, rows: list[dict], only_state_named: bool = False) -> tuple[str, str]:
    """(city named in the text, text with it blanked). only_state_named: cities like "Kansas City" or "Virginia Beach",
    which must be taken before the state name inside them is."""
    cities = known_cities(rows)
    states = set(_state_names())
    words = list(re.finditer(r"[A-Za-z][A-Za-z'-]*\.?", text))
    for n in (4, 3, 2, 1):
        for i in range(len(words) - n + 1):
            span = text[words[i].start(): words[i + n - 1].end()].rstrip(".")
            key = _city_key(span)
            if key not in cities or len(key.split()) != n or key in states or key in _AREA_WORDS or key in _AREAS:
                continue
            if only_state_named and not any(re.search(rf"\b{s}\b", key) for s in states):
                continue
            if all(w in _VOCAB for w in key.split()) or any(re.fullmatch(p, key) for _n, p in _CATEGORY_WORDS + _SUBTYPES):
                continue
            before = re.findall(r"[a-z']+", q[: q.lower().find(span.lower())].lower())
            after = q[q.lower().find(span.lower()) + len(span):].lstrip(" ,.").lower()
            nxt = (re.findall(r"[a-z]+", after) or [""])[0]
            big = cities[key] >= 10
            state_next = nxt in US_STATES.values() and nxt not in _WORD_CODES or any(after.startswith(s) for s in states)
            if (before and before[-1] in ("in", "at")) or state_next or nxt == "city" \
                    or big and (re.fullmatch(_NOUN, nxt) or (before and before[-1] in ("and", "about"))):
                end = words[i + n - 1].start() + len(words[i + n - 1].group(0).rstrip("."))
                text = _cut(text, words[i].start(), end)
                m = re.compile(r"\s*\bcity\b").match(text, end)
                if m:
                    text = _cut(text, *m.span())
                return span, text
    return "", text


def derive_metric(q: str) -> str:
    """The figure the words ask for. Cannot() when the words don't settle it."""
    low = q.lower()
    has_pdf = bool(re.search(rf"\b{_PDF}\b", low))
    rest = re.sub(rf"\b{_PDF}\b", " pdfword ", low)
    has_price = bool(re.search(rf"\b{_PRICE}\b", rest))
    fee = bool(re.search(r"\bfees?\b", rest))
    gap = r"(?:\s+(?!pdfword\b|price|prices|fee|fees|cost|and\b|but\b|or\b)[\w']+){0,3}\s+"
    neg = bool(re.search(rf"\b{_NEG}\b", rest))
    neg_pdf = bool(re.search(rf"\b{_NEG}\b{gap}pdfword\b", rest))
    neg_price = bool(re.search(rf"\b{_NEG}\b{gap}(?:venue\s+)?{_PRICE}\b", rest))
    neg_fee = bool(re.search(rf"\b{_NEG}\b{gap}(?:venue\s+)?fees?\b", rest))
    other = re.sub(r"\b(?:venue\s+)?fees?\b", " feeword ", rest)     # what is left is a price apart from the fee
    other_price = bool(re.search(rf"\b{_PRICE}\b", other))
    other_neg = bool(re.search(rf"\b{_NEG}\b{gap}{_PRICE}\b", other))
    if re.search(r"\btotal\s+(?:of\s+)?(?:the\s+)?(?:venue\s+)?(?:fees?|prices?|costs?)\b", low):
        raise Cannot("I don't add fees or prices up; ask for the typical (average or median) venue fee")
    much = bool(re.search(r"\bhow much\b|\bwhat (?:does|do|would)\b.*\bcosts?\b", low))
    if much or re.search(r"\b(typical|usual|average|avg|median|mean)\b", low):
        if neg or has_pdf or re.search(r"\btotal\b|\bper\b(?!\s+(?:state|categor))", low) or not (has_price or much):
            raise Cannot("the only typical figure I have is the venue fee")
        return "typical_fee"
    if neg and fee:
        # "a PDF but no venue fee" / "a price but no venue fee" each have their own count; nothing else is guessed
        if neg_fee and not neg_pdf and not other_neg and not re.search(r"\bor\b", low) and not (has_pdf and other_price):
            return "pdf_no_fee" if has_pdf else "price_no_fee" if other_price else "without_fee"
        raise Cannot("with a venue fee I can count: no venue fee, a PDF but no venue fee, or a price but no venue fee")
    if neg:
        if not has_pdf and not has_price:
            if re.search(r"\bmissing\b", low):
                return "missing"
            raise Cannot("I don't know what \"not\" refers to there")
        if has_pdf and has_price:
            if neg_price and not neg_pdf:
                return "pdf_no_price"
            if neg_price and neg_pdf and re.search(r"\bor\b", low):
                return "missing"
            raise Cannot("I can count venues with no PDF, no price, or a PDF and no price")
        if has_pdf and neg_pdf:
            return "without_pdf"
        if has_price and neg_price:
            return "without_price"
        raise Cannot("I don't know what \"not\" refers to there")
    if fee and (has_pdf or (other_price and re.search(r"\bor\b", low))):
        raise Cannot("ask about pricing PDFs or about the venue fee, one at a time")
    if has_pdf and has_price:
        if re.search(r"\bor\b", low):
            raise Cannot("ask about pricing PDFs or about price on file, one at a time")
        return "with_both"
    if re.search(r"\bboth\b", low):
        raise Cannot("\"both\" works for a pricing PDF and a price on file")
    if has_pdf:
        counted = re.search(r"\b(?:how many|number of|count of|count|total)\s+(?:of\s+)?(?:the\s+|our\s+)?(?:\w+\s+)??pdfword", rest)
        return "pdf_files" if counted and not re.search(rf"\b{_NOUN}\b.*pdfword", rest) else "with_pdf"
    if re.search(r"\bvenue fees?\b", rest) or fee and re.search(r"\b(with|have|has|having|show|shows|coverage)\b", rest):
        return "with_fee"
    if re.search(r"\bfees?\b|\bcosts?\b", rest) and not re.search(r"\b(with|have|has|having|show|shows|coverage)\b", rest):
        raise Cannot("for a fee, ask for the typical (average or median) venue fee")
    if has_price:
        return "with_price"
    return "count"


def _read(question: str, rows: list[dict]) -> dict:
    """What the words name: place, city, category, DJ/band. `left` = the words nothing has claimed yet."""
    said: list[str] = []
    q = _norm(question)
    q, typos = _fix_keywords(q)
    said += typos
    area = re.search(rf"\b(?:{'|'.join(_AREAS)})\b|\b(?:{'|'.join(sorted(_AREA_WORDS))})\s+(?=(?:{'|'.join(map(re.escape, _state_names()))})\b)",
                     q, re.I)
    if area and not re.search(r"\bwest\s+virginia\b", area.group(0) + q[area.end():area.end() + 8], re.I):
        raise Cannot(f"I can't count an area (\"{area.group(0).strip()}\"), only a state or a city")
    city, alias_state, rest = "", "", q
    for alias, (name, state) in _CITY_ALIASES.items():
        m = re.search(rf"(?<![\w-]){alias}(?![\w-])", rest, re.I)
        if m:
            city, alias_state = name.title(), state
            rest = _cut(rest, *m.span())
            said.append(f"{m.group(0)} as {city}, {state}")
            break
    if not city:
        q = _fix_places(q, rows, said)
        rest = q
        city, rest = _find_city(rest, q, rows, only_state_named=True)
    states, rest = find_places(rest, rows, said)
    if alias_state and alias_state not in states:
        states.append(alias_state)
    if not city:
        city, rest = _find_city(rest, q, rows)
    if not city:
        # "Montana City", "Mexico City": not the whole state or country
        places = _state_names() + [c.lower() for c in countries(rows)]
        m = re.search(rf"\b(?:{'|'.join(map(re.escape, sorted(places, key=len, reverse=True)))})\s+city\b", q, re.I)
        if m and _city_key(m.group(0)) not in ("new york city", "washington city"):
            raise Cannot(f"I don't read any listing address as {m.group(0).title()}, so I can't count it (and I won't "
                         "count the whole state or country instead)")
    low = rest.lower()
    for pat in _PHRASES:
        low = re.sub(pat, lambda m: " " * len(m.group(0)), low)
    if re.search(r"\bfees?\b|\bprice", low):              # the fee and price on file are peak-season Saturday figures
        low = re.sub(_FEE_DAY, " ", low)
    cats, subs = [], []
    for name, pat in _SUBTYPES:
        if re.search(rf"\b(?:{pat})\b", low):
            subs.append(name)
            low = re.sub(rf"\b(?:{pat})\b", " ", low)
    for name, pat in _CATEGORY_WORDS:
        if re.search(rf"\b(?:{pat})\b", low):
            cats.append(name)
            low = re.sub(rf"\b(?:{pat})\b", " ", low)
    if subs and "Entertainment" not in cats:
        cats.append("Entertainment")
    return {"q": q, "said": said, "states": states, "city": city, "cats": cats, "subs": subs, "low": low}


def suggest(state: str = "", city: str = "") -> str:
    where = city.title() if city else _place(state) if state and state != US else "Texas"
    return f"Try: \"how many venues in {where} have a pricing PDF?\""


def parse(question: str, rows: list[dict], prior: dict | None = None, follow: bool = True) -> dict:
    """The checked request: metric, category ("" = all), sub (DJ / Band), state, city, by, order, whether a list is
    wanted, what was read differently from what was typed, and what was kept from earlier in the thread ("still").
    `prior` = the request this one comes after in a thread. follow=True: it follows that one up ("and in ohio?"), so the
    figure carries over too. follow=False: a new question, which keeps only the place and category it doesn't name.
    Raises Cannot, or NotListing."""
    asked = _norm(question).lower()
    if re.search(_NOT_HELD, asked):
        raise Cannot("I can't count venues or vendors we don't hold. I can count the ones we do hold that lack a price "
                     "or a pricing PDF: ask \"which venues in Austin are missing a price or a PDF?\"")
    r = _read(question, rows)
    q, low, states, city, cats, subs = r["q"], r["low"], r["states"], r["city"], r["cats"], r["subs"]
    whole = q.lower()
    if re.search(_WHEN, low):
        raise Cannot("the PDF and listing tables carry no date added, so I can't count by when something was added. "
                     "Ask without the time words for the count as it stands now")
    hint = suggest(states[0] if states else "", city)
    strict = bool(states or city or _COUNT_PHRASE.search(q) or _METRIC_WORD.search(q)
                  or re.search(rf"\b{_NEG}\b|{_BY_PHRASE}", whole))
    carry = prior if follow else None

    def no(why: str, tip: str = "") -> Exception:
        why = why.rstrip(".")
        if not why.endswith("?"):
            why += "."
        return Cannot(f"{why} {tip or hint}") if strict or prior else NotListing()

    if re.search(r"\d", q):
        raise no("I can't filter by a number, date or price yet")
    if len(states) > 1:
        raise no("one place at a time, please")
    if len(cats) > 1 or len(subs) > 1:
        raise no("one category at a time, please")
    for pat, why in _TURNED:
        if re.search(pat, whole):
            raise no(why)
    if not prior and re.search(r"\bof (?:those|these|them)\b|\bis that from\b|^\W*(?:and )?(?:which|how many) (?:of )?"
                               r"(?:those|these)\b", whole):
        raise no("I don't know which ones you mean; name them in the question")
    ref = re.search(_REF, whole) if prior else None
    if re.search(r"\b(?:have|has|with|without|got) (?:one|it|that)\b", whole) and prior:
        raise no("I don't know what \"one\" or \"it\" is there; say the filter (a PDF, a price or a venue fee)")
    if ref:
        head = whole[: ref.start()]
        if re.search(r"pdf|pric|\bfees?\b", head) and re.search(r",|\.|\band\b|\bor\b", head):
            raise no("one question at a time, please")
    by = ""
    by_state = bool(re.search(r"\b(by|per|each|every) (?:the )?states?\b|\b(which|what) states?\b", whole))
    by_cat = bool(re.search(r"\b(by|per|each|every) (?:the )?categor(y|ies)\b|\b(which|what) categor(y|ies)\b", whole))
    if by_state and by_cat:
        raise no("one breakdown at a time: by state or by category")
    by = "state" if by_state else "category" if by_cat else ""
    other_by = re.search(r"\b(?:by|per)\s+(?!state|categor|the state|the categor)([a-z]+)", whole)
    if other_by and not (other_by.group(1) == "person" and "per person" in whole):
        raise no(f"I can't break it down by \"{other_by.group(1)}\"; only by state or by category",
                 "Or ask for one city: \"how many venues in Austin?\"")
    if re.search(r"\b(breakdown|split|broken down)\b", whole) and not by:
        raise no("say what to break it down by: by state or by category")
    order = "up" if re.search(r"\b(fewest|least)\b", whole) else "down"
    if by:
        low = re.sub(rf"{_BY_PHRASE}|\bbroken (?:down|out)\b|\bbreakdown\b|\bsplit\b", " ", low)
    unknown = [w for w in re.findall(r"[a-z]+(?:'[a-z]+)?", low) if w not in _FREE and not (by and w in _MOST)]
    if unknown:
        word = " ".join(unknown[:4])
        if {"state", "states", "city", "cities"} & set(unknown):
            raise no("I can't count states or cities, or find listings missing one",
                     "Ask by state instead: \"how many venues by state?\"")
        if not city and re.search(rf"\b(?:in|at)\s+{re.escape(unknown[0])}\b", whole):
            raise no(f"I don't know a place called \"{word}\" (no listing has an address I read that way)",
                     "Write the state's full name or a city: \"how many venues in Austin?\"")
        raise no(f"I don't know how to apply \"{word}\"", "Leave it out and " + hint[0].lower() + hint[1:])
    named_metric = bool(_METRIC_WORD.search(q) or re.search(rf"\b{_NEG}\b", whole) or re.search(r"\bboth\b", whole))
    either = None
    if re.search(r"\bor\b", low) and named_metric:
        either = _union(whole)
    wants_list = bool(re.search(r"\b(which(?! states?| categor)|list|name|names|csv|export|spreadsheet)\b|\bshow me\b|"
                                r"\bgive me\b|\bshow us\b", whole))
    overall = bool(re.search(_OVERALL, whole)) and not ref
    if carry and not (ref or states or city or cats or subs or by or named_metric or wants_list or overall
                      or re.search(r"\bis that from\b", whole)):
        raise NotListing()
    if prior and (prior.get("lost") and not (states or city or overall or by == "state")):
        raise no("I couldn't read the place in your last message, so say the place again, or say \"overall\"")
    if prior and prior.get("lost_cat") and not (cats or subs or re.search(r"\b(vendors?|listings?)\b", whole)):
        raise no("I couldn't tell which category your last message meant, so say it again")
    within = list(prior.get("within") or []) if carry and not named_metric else []
    keep = carry                                        # the earlier request whose figure is repeated
    if ref:
        if prior.get("metric") is None or not prior.get("fresh", True):
            raise no("I can't tell which ones you mean after that last message; say the whole filter in one question")
        sets = list(prior.get("within") or []) + ([prior["metric"]] if prior["metric"] in _SETS else [])
        if not named_metric:
            keep, within = prior, list(prior.get("within") or [])
        elif sets and (prior["by"] or prior["metric"] not in _SETS + ("count",)):
            raise no("I can't narrow that answer; say the whole filter in one question")
        elif prior["metric"] not in _SETS + ("count",):
            raise no("I can't narrow that answer; say the whole filter in one question")
        else:
            keep, within = None, sets
        narrowed = sets or prior["metric"] == "typical_fee"
        elsewhere = (narrowed or prior["state"] or prior["city"]) and (
            (states and states[0] != prior["state"]) or (city and city.lower() != prior["city"].lower()))
        other_kind = (narrowed or prior["category"]) and (
            (cats and cats[0] != prior["category"]) or (subs and subs[0] != prior["sub"]))
        if by and (narrowed or prior["state"] or prior["city"]):
            raise no("I can't break down the ones I just counted; say the whole filter with \"by state\" or \"by category\"")
        if elsewhere or other_kind:
            raise no("\"those\" means the ones I just counted; for another place or category, say the whole filter")
    if keep and not named_metric and keep["metric"] is None:
        if not (_COUNT_PHRASE.search(q) and re.search(rf"\b{_NOUN}\b", whole)):
            raise no("I couldn't answer your last message, so say what to count")
        keep = None
    try:
        if either:
            metric = either
        else:
            metric = derive_metric(q) if named_metric or not keep else keep["metric"]
    except Cannot as e:
        raise no(str(e)) from None
    category = cats[0] if cats else None
    sub = subs[0] if subs else ""
    state = states[0] if states else ""
    every_kind = bool(re.search(r"\b(vendors?|listings?)\b", whole))
    if ref:                                             # "those vendors" are the ones counted, not every category
        every_kind = False
        if category is None:
            category, sub = prior["category"], prior["sub"]
    kept_cat = kept_place = False
    if prior:
        if (category is None or ref and not cats) and not every_kind:
            category, sub, kept_cat = prior["category"], prior["sub"], True
        if not state and not city and not overall and by != "state":
            state, city = prior["state"], prior["city"]
            kept_place = bool(state or city)
        if carry:
            if not by and not states and not city and not overall:
                by = carry["by"]
            if not wants_list and not re.search(r"\bhow many\b", whole):
                wants_list = carry["list"]
    if by == "category":
        if kept_cat:
            category, sub, kept_cat = None, "", False
        if category not in (None, "Venue", "") or sub or metric == "typical_fee":
            raise no("by category covers every category at once, so leave the category out")
        category = ""
    if category is None:
        category = "" if metric == "pdf_files" or every_kind else "Venue"
    if city and by == "state":
        raise no("a city and \"by state\" don't go together")
    if re.search(r"\b(percent\w*|proportion|share)\b", whole) and not by and metric in ("count", "pdf_files", "typical_fee"):
        raise no("I can give a percentage only for how many have (or lack) a PDF, a price or a venue fee")
    if by and metric == "typical_fee" and re.search(r"\b(fewest|least|most)\b", whole):
        raise no("I can't rank states by fee; ask for the average venue fee by state and the file has them all")
    priced = ("with_price", "without_price", "pdf_no_price", "missing", "with_both", "price_no_fee")
    if metric in priced and by != "category" and category not in PRICED_CATEGORIES:
        raise no("price on file is only defined for venues, photography and entertainment")
    if within and (any("fee" in k for k in within) and category != "Venue"
                   or any(k in priced for k in within) and category not in PRICED_CATEGORIES):
        raise no("that filter doesn't apply to this category; say the whole question")
    if metric in ("typical_fee", "with_fee", "without_fee", "pdf_no_fee", "price_no_fee") and category != "Venue":
        raise no("the venue fee is for venues only")
    if metric == "typical_fee" and (state.startswith("country:") or state == "International"):
        raise no("fees outside the US are stored in more than one currency, so I give no typical figure for them",
                 "Try: \"average venue fee in Texas\"")
    listing = metric in LISTED_METRICS or wants_list
    listing = listing and metric not in ("typical_fee", "pdf_files") and not by
    still = ""
    if kept_place or kept_cat and category != "Venue":
        what = f"{sub} listings" if sub else {"Venue": "", "": "all listings"}.get(category, f"{category} listings")
        where = ""
        if kept_place:
            where = city.title() + (f", {_place(state)}" if state else "") if city else _place(state)
        still = ("Still " + (f"in {where}" if where else "on " + what) + (f" ({what})" if where and what else "")
                 + (" (say \"overall\" for everywhere)" if where else ""))
    return {"metric": metric, "category": category, "sub": sub, "state": state, "city": city, "by": by, "order": order,
            "list": bool(listing), "said": r["said"], "still": still, "within": within}


def _union(whole: str) -> str:
    """"or" between filters: the one reading that is safe is the union "no PDF or no price". Anything else is refused,
    never read as "and"."""
    parts = re.split(r"\bor\b", re.sub(rf"\b{_PDF}\b", "pdfword", whole))
    if len(parts) == 2 and not re.search(r"\bfees?\b", whole):
        a, b = parts
        kinds = lambda x: [k for k, p in (("pdf", r"\bpdfword\b"), ("price", rf"\b{_PRICE}\b")) if re.search(p, x)]
        ka, kb = kinds(a), kinds(b)
        missing = re.search(r"\bmissing\b", a)          # "missing a price or a PDF"; "don't have a or b" may mean neither
        both_said = re.search(rf"\b{_NEG}\b", a) and re.search(rf"\b{_NEG}\b", b)
        bare = re.match(rf"\s*(?:(?:a|an|any|the)\s+)?(?:pdfword|{_PRICE})\b", b)
        if len(ka) == 1 and len(kb) == 1 and ka != kb and (both_said or missing and bare):
            return "missing"
    raise Cannot("I can't count \"or\" that way. I can count venues missing a price or a PDF (either or both), or one "
                 "filter at a time")


def is_elliptic(question: str) -> bool:
    """A count or list asked in a thread without naming what of: "how many have no price?"."""
    q = _norm(question)
    if _HISTORY_CUE.search(q) or _OTHER_CUE.search(q) or len(q.split()) > 14:
        return False
    return bool(re.search(r"\b(how many|number of|count|what (?:percent\w*|percentage|share|proportion)|which|list|show)\b",
                          q, re.I)
                and (_METRIC_WORD.search(q) or re.search(rf"\b(?:{_NEG}|{_NOUN})\b|\bis that from\b|{_WHEN}", q, re.I)))


def resolve(question: str, rows: list[dict], ctx: dict | None = None) -> dict | None:
    """The request this message asks for, given the thread's earlier listings request. None = not a listings message."""
    pending = ctx.get("pending") if ctx else None
    if pending:                                         # the bot just asked "did you mean ...?"
        reply = " ".join(re.sub(r"[^a-z ]", " ", _norm(question).lower()).split())
        typed, names = pending["typed"], pending["names"]
        pick = [n for n in names if reply in (n.lower(), "yes " + n.lower())]
        if not pick and reply in _YES:
            if len(names) > 1:
                raise Cannot(f"which one: {' or '.join(names)}?")
            pick = names
        if pick:
            text = re.sub(rf"(?<![\w]){re.escape(typed)}(?![\w])", pick[0], _norm(pending["text"]), flags=re.I)
            return resolve(text, rows, pending["prior"])
        if reply in _NO:
            raise Cannot("what did you mean? Ask the whole question again with the state's full name or the city")
    if ctx and is_follow_up(question):
        return parse(question, rows, prior=ctx)
    if ctx and (is_listing_ask(question) or is_elliptic(question)):
        return parse(question, rows, prior=ctx, follow=False)
    return parse(question, rows) if is_listing_ask(question) else None


def context(earlier: list[str], rows: list[dict]) -> dict | None:
    """The listings question a follow-up carries on from: the thread's earlier messages, read in order. A later message
    that asked for something else clears it. A refused one hands on its place and category, but no figure and no set;
    if it named a place or category that can't be read, the next question has to say it again."""
    ctx = None
    for text in earlier:
        try:
            req = resolve(text, rows, ctx)
            if req:
                ctx = dict(req, fresh=True)
            elif _OTHER_CUE.search(text) or _HISTORY_CUE.search(text):
                ctx = None
            elif ctx:
                ctx = dict(ctx, fresh=False, pending=None)
        except (Cannot, NotListing) as e:
            ctx = _after_refusal(text, rows, ctx, e)
    return ctx


def _after_refusal(text: str, rows: list[dict], prev: dict | None, exc: Exception) -> dict | None:
    whole = _norm(text).lower()
    meant = getattr(exc, "meant", None)
    try:
        r, read = _read(text, rows), True
    except Cannot:
        r, read = {"states": [], "city": "", "cats": [], "subs": [], "low": ""}, False
    states, city, cats, subs = r["states"], r["city"], r["cats"], r["subs"]
    unread = bool(re.search(r"\b(?:near|around|outside)\b", whole)) or any(
        w not in _VOCAB for w in re.findall(r"\b(?:in|at) +(?:the )?([a-z']+)", r["low"]))
    if isinstance(exc, NotListing) and read and not (states or city or cats or subs or unread):
        return dict(prev, fresh=False, pending=None) if prev else None
    out = dict(prev or {"category": None, "sub": "", "state": "", "city": "", "by": "", "list": False})
    out.update(metric=None, within=[], by="", list=False, fresh=False, pending=None)
    if re.search(_OVERALL, whole):
        out.update(state="", city="", lost=False)
    elif not read or unread or len(states) > 1:
        out.update(state="", city="", lost=True)
    elif states or city:
        out.update(state=states[0] if states else "", city=city, lost=False)
    if len(cats) > 1 or len(subs) > 1:
        out.update(category=None, sub="", lost_cat=True)
    elif cats:
        out.update(category=cats[0], sub=subs[0] if subs else "", lost_cat=False)
    elif re.search(r"\b(vendors?|listings?)\b", whole):
        out.update(category="", sub="", lost_cat=False)
    if meant:
        out["pending"] = {"text": text, "typed": meant[0], "names": meant[1], "prior": prev}
    return out


# --- reading a city out of an address ----------------------------------------------------------------------------
# Addresses are free text ("..., Austin, TX 78701, USA", "9 Oak Rd. Austin TX 78736"). The city is what stands just
# before the US state; with no comma, it must follow a street word or a number, so "West Austin" is not "Austin".
_ABBR = "|".join(v.upper() for v in US_STATES.values())
_FULL = "|".join(sorted((re.escape(x) for x in US_STATES), key=len, reverse=True))
_COUNTRY_TAIL = re.compile(r"[\s,]+(?:usa|us|u\.s\.a?\.?|united states(?: of america)?|\d{5}(?:-\d{4})?)$", re.I)
_STATE_TAIL = re.compile(rf"(?:(?P<comma>,)\s*|\s+)(?:(?P<abbr>(?i:{_ABBR}))\.?|(?P<full>(?i:{_FULL})))(?P<zip>[\s,]+\d{{4,5}}(?:-\d{{4}})?)?$")
_STREET = r"(?:st|street|rd|road|ave|av|avenue|blvd|boulevard|dr|drive|ln|lane|way|trail|trl|hwy|highway|pkwy|parkway|cir|circle|ct|court|pl|place|sq|square|pike|run|loop|terrace|ter|floor|fl|suite|ste|unit|n|s|e|w|ne|nw|se|sw)"


def _city_key(t: str) -> str:
    t = " ".join(str(t or "").lower().replace(".", " ").split())
    return re.sub(r"\bsaint\b", "st", re.sub(r"\bfort\b", "ft", re.sub(r"\bmount\b", "mt", t)))


def city_of(address) -> tuple[str, str]:
    """(the text just before the state, state code): ("austin", "tx"). ("", "") when there is no US state to read from."""
    t = " ".join(str(address or "").split()).strip(" \"',")
    state = ""
    while True:
        t = t.strip(" ,|")
        m = _COUNTRY_TAIL.search(t)
        if m:
            t = t[:m.start()]
            continue
        m = _STATE_TAIL.search(t)
        if not m:
            break
        code = (m.group("abbr") or "").lower() or US_STATES.get((m.group("full") or "").lower(), "")
        if not state:
            # a bare two-letter word ("Oak Ct") counts as a state only after a comma, before a zip, or in capitals
            tail_zip = bool(m.group("zip")) or bool(re.search(r"\d{5}", str(address or "")))
            if m.group("abbr") and not (m.group("comma") or tail_zip or m.group("abbr").isupper()):
                break
            state = code
        elif not (code == state and (m.group("abbr")       # a repeated "TX" / "Missouri" is dropped; "New York, NY" and
                                     or code not in ("ny", "wa"))):     # "Washington, WA" keep the city
            break
        t = t[:m.start()]
    if not state or not t:
        return "", ""
    parts = [x.strip() for x in re.split(r"[,|]", t) if x.strip()]
    if not parts:
        return "", ""
    last = _city_key(parts[-1])
    if len(parts) == 1 and re.match(r"\d", last) and not re.search(rf"(?:\b{_STREET}|\d\w*)\s", last):
        return "", ""
    return last, state


def nearly_in(address, city: str, state: str) -> bool:
    """The address has "<city> <state>" but written so city_is() won't take it ("W Fulton Chicago IL"): counted out
    loud as not read. "West Chicago" is another city, not a miss."""
    a = str(address or "")
    codes = [state] if state else [v for v in US_STATES.values()]
    names = [k for k, v in US_STATES.items() if v in codes] + [v.upper() for v in codes]
    m = re.search(rf"{re.escape(city)}[\s,|]+(?:{'|'.join(map(re.escape, names))})\b", a, re.I)
    return bool(m) and not re.search(r"\b(?:west|east|north|south|new|lake|port|fort)\s+$", a[: m.start()], re.I)


def city_is(address, want: str) -> tuple[bool, str]:
    """(is this address in the city `want`, state code). Also False when the address can't be read."""
    last, state = city_of(address)
    want = _city_key(want)
    if not last:
        return False, ""
    if last == want:
        return True, state
    if last.endswith(" " + want) and re.search(rf"(?:\b{_STREET}|\d\w*|#\w+)$", last[: -len(want)].strip()):
        return True, state
    return False, state


# --- counting ----------------------------------------------------------------------------------------------------
def denied_states(whitelist: list[dict], category: str) -> set[str]:
    cols = {"Venue": ["Venue"], "Photography": ["Photography"], "Entertainment": ["Entertainment"],
            "Flowers": ["Flowers"], "Beauty": ["Beauty"], "Food and Beverage": ["Food_and_Beverage", "Food_and_Beveerage"],
            "Wedding Planner": ["Wedding_Planner"]}.get(category)
    if not cols or not whitelist:
        return set()
    cols = [c for c in cols if c in whitelist[0]]
    if not cols:
        return set()
    return {str(r.get("Location") or "").strip() for r in whitelist
            if str(r.get("Location") or "").strip() and not any(r.get(c) for c in cols)}


def visible(rows: list[dict]) -> list[dict]:
    return [r for r in rows if str(r.get("Validated_Data")) == "1" and not str(r.get("merged_into") or "").strip()]


def shown_pdfs(by_vendor: dict, vendor_id) -> list[dict]:
    return [p for p in by_vendor.get(str(vendor_id or "").strip().upper(), [])
            if p.get("Show_PDF") is True and str(p.get("PDF_Link") or "").strip()]


def abroad(r: dict) -> bool:
    return any(t in ("International", "Mexico", "Canada", "Australia") or str(t).startswith("country:")
               for t in (r.get("flt_states") or []))


def has_price(r: dict) -> bool:
    return any((r.get(f) or 0) > 0 for f in PRICE_FIELDS)


def _when(t: float) -> str:
    return datetime.fromtimestamp(t or time.time(), tz=timezone.utc).strftime("%b %d %H:%M UTC")


def _place(state: str) -> str:
    if state == US:
        return "the US"
    return state[8:] if state.startswith("country:") else state


def _noun(category: str, n: int) -> str:
    base = {"Venue": "venue", "": "listing"}.get(category, f"{category} listing")
    return base + ("" if n == 1 else "s")


def _pct(a: int, b: int) -> str:
    if not b:
        return "0%"
    p = 100.0 * a / b
    return "under 1%" if 0 < p < 1 else "over 99%" if 99 < p < 100 else f"{p:.0f}%"


def _state_name(code: str) -> str:
    return "Washington DC" if code == "dc" else next((_title(k) for k, v in US_STATES.items() if v == code), code.upper())


class Result:
    def __init__(self, text: str, rows: list[dict] | None = None, columns=None, values: dict | None = None):
        self.text, self.rows, self.values = text, rows or [], values or {}
        self.columns = columns or (list(self.rows[0]) if self.rows else [])


def run(req: dict, rows: list[dict], pdfs: dict, whitelist: list[dict], rows_at: float, pdfs_at: float,
        esc=lambda s: str(s or "")) -> Result:
    metric, category, state, city, by = (req[k] for k in ("metric", "category", "state", "city", "by"))
    sub = req.get("sub") or ""
    every = [r for r in visible(rows) if not category or r.get("Category") == category]
    base = every
    deny = denied_states(whitelist, category)
    where, notes = "", []
    if state == US:
        where = " in the US"
        base = [r for r in base if r.get("flt_states") and not abroad(r)]
        notes.append("\"The US\" = every listing not marked International.")
    elif state:
        base = [r for r in base if state in (r.get("flt_states") or [])]
        where = f" in {_place(state)}"
        if ("International" if state.startswith("country:") else state) in deny:
            base, notes = [], [f"{_place(state)} is switched off for this category, so couples see none."]
    if deny and state in ("", US):
        allowed = {str(w.get("Location") or "").strip() for w in whitelist} - deny
        base = [r for r in base if allowed & set(r.get("flt_states") or [])]
        notes.append("Places switched off for this category are left out.")
    if metric == "typical_fee" and state in ("", US):
        base = [r for r in base if not abroad(r)]
        if state == "":
            notes.append("International listings are left out: their fees are stored in other currencies.")
    if sub:
        untyped = sum(1 for r in base if not str(r.get("Type_of_Entertainment") or "").strip())
        total_ent = len(base)
        base = [r for r in base if re.search(rf"\b{sub}s?\b", str(r.get("Type_of_Entertainment") or ""), re.I)]
        note = "Counted by the listing's entertainment type."
        if untyped:
            note += (f" {untyped:,} of {total_ent:,} entertainment listings{where} have no type saved, so some of those "
                     f"may be {sub}s too.")
        notes.append(note)
    kind = f"{sub} listing" if sub else ""
    noun = (lambda n: kind + ("" if n == 1 else "s")) if sub else (lambda n: _noun(category, n))
    city_states: Counter = Counter()
    if city:
        where = f" in {city.title()}" + (f", {_place(state)}" if state else "")
        no_address = sum(1 for r in base if not str(r.get("Address") or "").strip())
        if no_address:
            notes.append(f"*Treat this as a minimum:* {no_address:,} of {len(base):,} {noun(len(base))}"
                         f"{' in ' + _place(state) if state else ''} have no address saved, so a city count can't include them.")
        read = [(r, city_is(r.get("Address"), city)) for r in base]
        word = re.compile(rf"(?<![\w]){re.escape(city)}(?![\w])", re.I)
        code = US_STATES.get(_place(state).lower(), "")
        unread = sum(1 for r, (hit, s) in read if not hit and (
            (not s and word.search(str(r.get("Address") or ""))) or (s and nearly_in(r.get("Address"), city, code))))
        base = [r for r, (hit, _s) in read if hit]
        city_states = Counter(s for _r, (hit, s) in read if hit)
        if not base:
            raise Cannot(f"no {noun(1)}{' in ' + _place(state) if state else ''} has an address I read as {city.title()}. "
                         + suggest(state))
        if not state and len(city_states) == 1:
            where += f", {_state_name(next(iter(city_states)))}"
        elif not state:                                      # several places share the name: each is named
            where += " (" + ", ".join(f"{_state_name(c)} {n:,}" for c, n in city_states.most_common()) + ")"
        notes.append("City is read from each listing's address, so a listing with a badly written address can be missed."
                     + (f" {unread:,} more {'listing mentions' if unread == 1 else 'listings mention'} {city.title()} in an address outside the US or one I can't read: "
                        "not counted." if unread else ""))
        if city.lower() == "new york":
            notes.append("Addresses that name a borough instead (Brooklyn, Queens) are not in it.")
    if state in ("Washington", "Washington DC"):
        if state == "Washington":
            both = sum(1 for r in base if {"Washington", "DC"} <= set(r.get("flt_states") or []))
            if both:
                notes.append(f"This includes {both} saved as \"Washington, DC\": the app's state filter counts them in Washington.")
        elif not city:
            missed = sum(1 for r in every if {"Washington", "DC"} <= set(r.get("flt_states") or []))
            if missed:
                notes.append(f"{missed} more are saved as \"Washington, DC\": the app's filter counts those under Washington, not here.")
    if by == "category" and metric in ("with_price", "without_price", "pdf_no_price", "missing", "with_both"):
        base = [r for r in base if r.get("Category") in PRICED_CATEGORIES]
        notes.append("Price on file is only defined for venues, photography and entertainment, so only those are shown.")

    pdf_n = {r.get("Vendor_ID"): len(shown_pdfs(pdfs, r.get("Vendor_ID"))) for r in base}
    within = req.get("within") or []
    for k in within:                                    # "of those": only the listings the earlier answer counted
        keep = {"with_pdf": lambda r: pdf_n[r.get("Vendor_ID")], "without_pdf": lambda r: not pdf_n[r.get("Vendor_ID")],
                "with_price": has_price, "without_price": lambda r: not has_price(r),
                "with_fee": lambda r: (r.get("flt_min_venue_fee") or 0) > 0,
                "without_fee": lambda r: not (r.get("flt_min_venue_fee") or 0) > 0,
                "with_both": lambda r: pdf_n[r.get("Vendor_ID")] and has_price(r),
                "pdf_no_fee": lambda r: pdf_n[r.get("Vendor_ID")] and not (r.get("flt_min_venue_fee") or 0) > 0,
                "price_no_fee": lambda r: has_price(r) and not (r.get("flt_min_venue_fee") or 0) > 0,
                "pdf_no_price": lambda r: pdf_n[r.get("Vendor_ID")] and not has_price(r),
                "missing": lambda r: not pdf_n[r.get("Vendor_ID")] or not has_price(r)}[k]
        base = [r for r in base if keep(r)]
        where += " " + _SET_WORDS[k]
    with_pdf = [r for r in base if pdf_n[r.get("Vendor_ID")]]
    groups = {
        "count": base,
        "with_pdf": with_pdf,
        "without_pdf": [r for r in base if not pdf_n[r.get("Vendor_ID")]],
        "with_price": [r for r in base if has_price(r)],
        "without_price": [r for r in base if not has_price(r)],
        "with_fee": [r for r in base if (r.get("flt_min_venue_fee") or 0) > 0],
        "without_fee": [r for r in base if not (r.get("flt_min_venue_fee") or 0) > 0],
        "with_both": [r for r in with_pdf if has_price(r)],
        "pdf_no_fee": [r for r in with_pdf if not (r.get("flt_min_venue_fee") or 0) > 0],
        "price_no_fee": [r for r in base if has_price(r) and not (r.get("flt_min_venue_fee") or 0) > 0],
        "pdf_no_price": [r for r in with_pdf if not has_price(r)],
        "missing": [r for r in base if not pdf_n[r.get("Vendor_ID")] or not has_price(r)],
    }
    total = len(base)
    n_of = f"{total:,} {noun(total)}{where}"
    values: dict = {"total": total}
    if metric == "typical_fee":
        fees = sorted(r["flt_min_venue_fee"] for r in base if (r.get("flt_min_venue_fee") or 0) > 0)
        values["n"] = len(fees)
        if not fees:
            raise Cannot(f"no {noun(1)}{where} has a venue fee on file. " + suggest(state))
        med, avg = statistics.median(fees), sum(fees) / len(fees)
        values.update(median=med, average=avg)
        head = (f"Typical venue fee{where}: median *${med:,.0f}*, average ${avg:,.0f}, from {len(fees):,} of "
                f"{n_of} with a venue fee on file.")
        if len(fees) < 5:
            head += " That is very few to call typical."
    elif metric == "pdf_files":
        files = sum(pdf_n.values())
        values.update(files=files, listings=len(with_pdf))
        head = f"*{files:,}* pricing PDF{'s' if files != 1 else ''} on {len(with_pdf):,} of {n_of}."
    elif metric == "count":
        head = f"*{total:,}* {noun(total)}{where}."
    elif metric == "missing":
        a, b = len(groups["without_pdf"]), len(groups["pdf_no_price"])
        values.update(without_pdf=a, pdf_no_price=b, missing=len(groups["missing"]))
        head = (f"Of {n_of}: *{a:,}* {'has' if a == 1 else 'have'} no pricing PDF and *{b:,}* "
                f"{'has' if b == 1 else 'have'} a PDF but no price on file.")
    else:
        hit = len(groups[metric])
        values["n"] = hit
        what = {"with_pdf": "a pricing PDF", "without_pdf": "no pricing PDF", "with_price": "a price on file",
                "without_price": "no price on file", "pdf_no_price": "a pricing PDF but no price on file",
                "with_fee": "a venue fee on file", "without_fee": "no venue fee on file",
                "with_both": "both a pricing PDF and a price on file",
                "pdf_no_fee": "a pricing PDF but no venue fee on file",
                "price_no_fee": "a price on file but no venue fee"}[metric]
        verb = "has" if hit == 1 or total == 1 else "have"
        head = f"*{hit:,}* of {n_of} {verb} {what} ({_pct(hit, total)})."

    out_rows: list[dict] = []
    cols = None
    if req.get("still"):
        head = f"{req['still']}: {head}"
    lines = [head]
    if by:
        keys: Counter = Counter()
        base_keys: Counter = Counter()
        fee_by: dict = {}
        picked = {id(r) for r in groups.get(metric, base)}
        for r in base:
            ks = ([_place(t) for t in (r.get("flt_states") or [])
                   if not str(t).startswith("country:") and t not in _NOT_STATES]
                  if by == "state" else [str(r.get("Category") or "(none)")])
            for k in ks:
                base_keys[k] += 1
                if metric == "typical_fee":
                    if (r.get("flt_min_venue_fee") or 0) > 0:
                        fee_by.setdefault(k, []).append(r["flt_min_venue_fee"])
                elif metric == "pdf_files":
                    keys[k] += pdf_n[r.get("Vendor_ID")]
                elif id(r) in picked:
                    keys[k] += 1
        if by == "state":
            lines.append("US states, DC and Puerto Rico only: listings abroad are not in this.")
        if metric == "typical_fee":
            out_rows = [{by: k, "venues_with_fee": len(v), "median_fee": round(statistics.median(v)),
                         "average_fee": round(sum(v) / len(v)), "venues": base_keys[k]}
                        for k, v in sorted(fee_by.items())]
            lines.append(f"By {by}: the full table is in the file.")
        else:
            label = {"count": "listings", "pdf_files": "pdfs"}.get(metric, metric)
            up = req.get("order") == "up"
            order = sorted(base_keys, key=lambda k: (keys[k] if up else -keys[k], k))
            top = order if up else [k for k in order if keys[k]]
            out_rows = [{by: k, label: keys[k], "all": base_keys[k]} for k in order]
            values["first"] = [(k, keys[k]) for k in top[:10]]
            many = "states" if by == "state" else "categories"
            lines.append(f"Fewest first (only {many} with at least one listing):" if up else
                         "Top states:" if by == "state" else "By category:")
            lines += [f"• {esc(k)}: {keys[k]:,}" + ("" if metric in ("count", "pdf_files") else f" of {base_keys[k]:,}")
                      for k in top[:10]]
            if len(order) > len(top[:10]):
                lines.append(f"…all {len(order)} in the file.")
    elif req.get("list"):
        picked = groups.get(metric, base)
        for r in sorted(picked, key=lambda r: str(r.get("Name") or "").lower()):
            vid = r.get("Vendor_ID")
            gaps = ([] if pdf_n[vid] else ["no pricing PDF"]) + ([] if has_price(r) or category not in PRICED_CATEGORIES
                                                                 else ["no price on file"])
            out_rows.append({"Vendor_ID": vid, "name": r.get("Name"), "state": r.get("State"),
                             "category": r.get("Category"), "missing": "; ".join(gaps)})
        for o in out_rows[:MAX_NAMES]:
            lines.append(f"• {esc(o['name'])} ({o['Vendor_ID']})" + (f": {o['missing']}" if o["missing"] else ""))
        if len(out_rows) > MAX_NAMES:
            lines.append(f"…and {len(out_rows) - MAX_NAMES:,} more: all {len(out_rows):,} are in the file.")

    src = [f"Xano listings (table 11), read {_when(rows_at)}"]
    if metric not in ("count", "typical_fee", "with_fee", "without_fee", "price_no_fee") or req.get("list") \
            or any("pdf" in k or k in ("with_both", "missing") for k in within):
        src.append(f"PDF files (table 10), read {_when(pdfs_at)}")
    how = [("Counted: " + (f"listings in category {category}" if category else "listings in every category")
            + " that couples can see (Validated_Data = 1, merged duplicates out)")]
    if state and state != US:
        how.append("state by the app's state filter, so a listing naming two states counts in both")
    if metric in ("with_pdf", "without_pdf", "pdf_no_price", "missing", "pdf_files", "with_both", "pdf_no_fee"):
        how.append("pricing PDF = shown on the listing with a file link (hidden PDFs out)")
    if metric in ("with_price", "without_price", "pdf_no_price", "missing", "with_both", "price_no_fee"):
        how.append("price on file = a peak-season Saturday venue fee, food-and-beverage minimum or per-person figure "
                   "(only off-peak, ceremony or menu figures count as none)" if category == "Venue" else
                   "price on file = a package price or hourly rate the search price filter uses")
    if metric in ("typical_fee", "with_fee", "without_fee", "pdf_no_fee", "price_no_fee"):
        how.append("venue fee = the lowest peak-season Saturday venue fee on the listing's primary pricing PDF, no food "
                   "or drink")
    if metric == "typical_fee":
        how.append("one figure per venue here, while the app's benchmark counts every price row and the Assistant "
                   "counts every space, so those three figures differ on purpose")
    if req.get("said"):
        lines.append("Reading " + ", ".join(dict.fromkeys(req["said"])) + ".")
    lines += notes
    lines.append("_Source: " + "; ".join(src) + ". " + "; ".join(how) + "._")
    return Result("\n".join(lines), out_rows, cols, values)


def csv_bytes(result: Result) -> bytes:
    import reports
    return reports.Report("listings", "", result.rows, result.columns).csv_bytes()
