"""The listings report (spec 2026-12-27, slice 2): venues and vendors, pricing PDFs, price on file, typical venue fee,
by state, city and category. Code counts; the model only says that this report is wanted and which figure.

Definitions follow what the app shows couples:
  visible listing  table 11 Validated_Data = "1", merged duplicates out (the search, ep119)
  category         table 11 Category, exact text (the search's category filter)
  state            table 11 flt_states (the search's state filter): a listing naming two states counts in both;
                   states switched off for a category (table 61) show couples nothing
  city             read from the listing's address (table 11 has no city column)
  pricing PDF      table 10 row with Show_PDF on and a file link, filed on that listing (the venue page, ep93)
  price on file    a peak-season Saturday venue fee, food-and-beverage minimum or per-person figure (the three the
                   search price filters use; fn21 rebuilds them without hidden PDFs)
  venue fee        flt_min_venue_fee: the lowest peak-season Saturday venue fee on the listing's primary pricing PDF

The guard against a wrong number: every word of the question must be understood. A word this code can't apply
("outdoor", "under 5,000", "this month", "near") means "I can't count that yet", never a silently dropped filter."""
from __future__ import annotations

import re
import statistics
import time
from collections import Counter
from datetime import datetime, timezone

from dedupe import US_STATES

CANT = "I can't count that yet"
METRICS = ("count", "with_pdf", "without_pdf", "with_price", "without_price", "pdf_no_price", "missing",
           "typical_fee", "pdf_files")
LISTED_METRICS = ("without_pdf", "without_price", "pdf_no_price", "missing")
PRICE_FIELDS = ("flt_min_venue_fee", "flt_min_ppfb", "flt_min_fbmin")
PRICED_CATEGORIES = ("Venue", "Photography", "Entertainment")
MAX_NAMES = 15

# A question that wants a number or list about listings: it must never be answered from the change history.
_NOUN = r"(?:venues?|vendors?|listings?|photographers?|florists?|caterers?|planners?|djs?|pdfs?|venue fees?)"
_MISSING_IN = r"\bwhat(?:'s|s| is| are)? missing (?:in|for)\b"
# "why did the average venue fee change?" is about a change, so a question opening with why / when / did is left alone.
LISTING_ASK = re.compile(
    r"^(?!\W*(?:why|when|did|has|was)\b)(?:"
    rf".*?\b(?:how many|number of|count of|average|avg|median|typical)\b[^.?!\n]*\b{_NOUN}\b"
    r"|\W*(?:which|list|show me)\b[^.?!\n]*\b(?:venues|vendors|listings|photographers|florists|pdfs)\b"
    r"[^.?!\n]*\b(?:have|has|with|without|missing|lack|show|no)\b"
    rf"|.*?{_MISSING_IN})", re.I | re.S)
# Wider net for what is shown to the router (it may still say "none").
DATA_HINT = re.compile(r"^(?=.*\b(?:venues?|vendors?|listings?|photograph\w*|florists?|flowers|entertainment|djs?|bands?|"
                       r"beauty|caterers?|catering|planners?|pdfs?|fees?|prices?)\b)"
                       r"(?=.*\b(?:how|number|count|total|which|list|show|what|what's|whats|percent|percentage|share|average|avg|"
                       r"median|mean|typical|usual|missing|any|do we|give)\b)|" + _MISSING_IN, re.I | re.S)

_CATEGORY_WORDS = (
    ("Food and Beverage", r"food\s+(?:and|&)\s+beverage(?:\s+(?:vendors?|listings?))?|caterers?|catering"),
    ("Wedding Planner", r"wedding\s+planners?|planners?"),
    ("Venue", r"(?:wedding\s+)?venues?"),
    ("Photography", r"photographers?|photography"),
    ("Entertainment", r"entertainment|djs?|bands?"),
    ("Flowers", r"florists?|flowers?"),
    ("Beauty", r"beauty"),
)
_VOCAB = set("""a about all also am an and any are aren't arent as at be breakdown broken but by called can category
categories cities city cost costs count could couple couples csv currently do does doesn't doesnt don't dont down each
every export fee fees file files find for from get give got guide guides has have haven't havent having how i i'd if in is
isn't isnt it its just know lack lacking lacks like list listed listing listings look many me mean median much name names
need no none not now number of on one or our out peak per percent percentage please price priced prices pricing pdf pdfs
proportion right saturday season see share sheet sheets show showing shown shows split spreadsheet state states still
tell than that the their them there these they this those to today total tulle bot typical up us usual average avg we
what what's whats where which who whose with within without wedding weddings yet you your vendor vendors app live visible
missing lists can't cant hey hi hello thanks thank pls plz""".split())
_MOST = {"most", "fewest", "least"}
_PDF = r"(?:(?:pricing|price)\s+(?:pdfs?|guides?|sheets?)|pdfs?)"
_NEG = r"(?:no|not|without|missing|lack(?:s|ing)?|don'?t|doesn'?t|isn'?t|aren'?t|haven'?t|can'?t)"
_PRICE = r"(?:prices?|priced|pricing|fees?|costs?)"


class Cannot(Exception):
    """Refuse with a reason; the reply starts "I can't count that yet"."""


def _norm(q: str) -> str:
    q = (q or "").replace("’", "'").replace("‘", "'")
    q = re.sub(r"<[^|>]+\|([^>]+)>", r"\1", q)
    return " ".join(q.split())


def _cut(text: str, start: int, end: int) -> str:
    return text[:start] + " " * (end - start) + text[end:]


def countries(rows: list[dict]) -> list[str]:
    return sorted({t[8:] for r in rows for t in (r.get("flt_states") or []) if str(t).startswith("country:")})


def find_places(text: str, rows: list[dict]) -> tuple[list[str], str]:
    """(state / country tokens named in the text, the text with them blanked out)."""
    found: list[str] = []
    names: list[tuple[str, str]] = [(r"washington,?\s+d\.?\s?c\.?|district of columbia", "Washington DC"),
                                    (r"washington\s+state", "Washington")]
    for n in sorted(US_STATES, key=len, reverse=True):
        if n not in ("district of columbia",) and not n.startswith("washington d") and not n.startswith("washington,"):
            names.append((re.escape(n), " ".join(w.capitalize() for w in n.split())))
    names.append((r"international", "International"))
    for c in sorted(countries(rows), key=len, reverse=True):
        if c.lower() not in US_STATES and c != "United States":
            names.append((re.escape(c.lower()), "country:" + c))
    for pat, token in names:
        while True:
            m = re.search(rf"(?<![\w-])(?:{pat})(?![\w-])", text, re.I)
            if not m:
                break
            found.append(token)
            text = _cut(text, *m.span())
    by_code = {v.upper(): " ".join(w.capitalize() for w in k.split()) for k, v in US_STATES.items()}
    by_code["DC"] = "Washington DC"
    # two-letter codes only when written in capitals after "in" or a comma ("in TX", "Austin, TX")
    while True:
        m = next((m for m in re.finditer(r"(?:\bin\s+|,\s*)([A-Z]{2}|D\.C\.)(?![\w])", text)
                  if m.group(1).replace(".", "") in by_code), None)
        if not m:
            break
        found.append(by_code[m.group(1).replace(".", "")])
        text = _cut(text, *m.span(1))
    return list(dict.fromkeys(found)), text


def derive_metric(q: str) -> str:
    """The figure the words ask for. Cannot() when the words don't settle it."""
    low = q.lower()
    pdf_spans = [m.span() for m in re.finditer(rf"\b{_PDF}\b", low)]
    has_pdf = bool(pdf_spans)
    rest = re.sub(rf"\b{_PDF}\b", " pdfword ", low)
    has_price = bool(re.search(rf"\b{_PRICE}\b", rest))
    gap = r"(?:\s+(?!pdfword\b|price|prices|fee|fees|cost|and\b|but\b|or\b)[\w']+){0,3}\s+"
    neg = bool(re.search(rf"\b{_NEG}\b", rest))
    neg_pdf = bool(re.search(rf"\b{_NEG}\b{gap}pdfword\b", rest))
    neg_price = bool(re.search(rf"\b{_NEG}\b{gap}{_PRICE}\b", rest))
    if re.search(r"\b(typical|usual|average|avg|median|mean)\b", low):
        if neg or has_pdf or re.search(r"\b(total|per)\b", low) or not has_price:
            raise Cannot("the only typical figure I have is the venue fee")
        return "typical_fee"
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
    if has_pdf and has_price:
        raise Cannot("ask about pricing PDFs or about price on file, one at a time")
    if has_pdf:
        counted = re.search(r"\b(?:how many|number of|count of|count|total)\s+(?:of\s+)?(?:the\s+|our\s+)?(?:\w+\s+)??pdfword", rest)
        return "pdf_files" if counted and not re.search(rf"\b{_NOUN}\b.*pdfword", rest) else "with_pdf"
    if re.search(r"\bfees?\b|\bcosts?\b", rest) and not re.search(r"\b(with|have|has|having|show|shows)\b", rest):
        raise Cannot("for a fee, ask for the typical (average or median) venue fee")
    if has_price:
        return "with_price"
    return "count"


def parse(question: str, route: dict, rows: list[dict]) -> dict:
    """The checked request: metric, category ("" = all), states, city, by, listing wanted. Raises Cannot."""
    q = _norm(question)
    if re.search(r"(?<![\w.])(?:US|U\.S\.A?\.?|USA)(?![\w])|\bunited states\b|\bamerica\b", q):
        raise Cannot("I can't count \"the US\" as one place yet; name a state")
    if re.search(r"\d", q):
        raise Cannot("I can't filter by a number, date or price yet")
    city = " ".join(str(route.get("city") or "").split())
    rest = q
    if city.lower() in US_STATES and not re.search(rf"{re.escape(city)}(?:\s+city\b|,\s*[A-Z]{{2}}\b)", q, re.I):
        city = ""                                       # "in New York" is the state
    if city:
        m = re.search(rf"(?<![\w-]){re.escape(city)}(?:\s+city\b)?(?![\w-])", rest, re.I)
        if not m:
            raise Cannot("I couldn't match the city to your words")
        rest = _cut(rest, *m.span())
    states, rest = find_places(rest, rows)
    routed_state = str(route.get("state") or "").strip()
    if routed_state and not states and not city:
        raise Cannot("I couldn't match the place to your words; write the state's full name")
    if len(states) > 1:
        raise Cannot("one place at a time, please")
    low = rest.lower()
    cats = []
    for name, pat in _CATEGORY_WORDS:
        if re.search(rf"\b(?:{pat})\b", low):
            cats.append(name)
            low = re.sub(rf"\b(?:{pat})\b", " ", low)
    if len(cats) > 1:
        raise Cannot("one category at a time, please")
    by = ""
    whole = q.lower()
    if re.search(r"\b(by|per|each|every) states?\b|\bwhich states?\b", whole):
        by = "state"
    elif re.search(r"\b(by|per|each|every) categor(y|ies)\b|\bwhich categor(y|ies)\b", whole):
        by = "category"
    unknown = [w for w in re.findall(r"[a-z]+(?:'[a-z]+)?", low)
               if w not in _VOCAB and not (by and w in _MOST)]
    if unknown:
        raise Cannot(f"I don't know how to apply \"{' '.join(unknown[:4])}\"")
    metric = derive_metric(q)
    routed = str(route.get("metric") or "")
    if routed and routed != metric and not {routed, metric} <= {"without_price", "pdf_no_price", "missing"}:
        raise Cannot("I'm not sure which figure you want")
    if cats:
        category = cats[0]
    elif metric == "pdf_files" or by == "category" or re.search(r"\b(vendors?|listings?)\b", whole):
        category = ""
    else:
        category = "Venue"
    if metric in ("with_price", "without_price", "pdf_no_price", "missing") and category not in PRICED_CATEGORIES:
        raise Cannot("price on file is only defined for venues, photography and entertainment")
    if metric == "typical_fee" and category != "Venue":
        raise Cannot("the only typical figure I have is the venue fee")
    if metric == "typical_fee" and by == "category":
        raise Cannot("the venue fee is for venues only")
    listing = metric in LISTED_METRICS or bool(re.search(r"\b(which|list|name|names|csv|export|spreadsheet)\b|\bshow me\b|\bgive me\b",
                                                         whole)) and metric not in ("typical_fee", "pdf_files")
    return {"metric": metric, "category": category, "state": states[0] if states else "", "city": city, "by": by,
            "list": bool(listing) and not by}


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


def has_price(r: dict) -> bool:
    return any((r.get(f) or 0) > 0 for f in PRICE_FIELDS)


def _when(t: float) -> str:
    return datetime.fromtimestamp(t or time.time(), tz=timezone.utc).strftime("%b %d %H:%M UTC")


def _place(state: str) -> str:
    return state[8:] if state.startswith("country:") else state


def _noun(category: str, n: int) -> str:
    base = {"Venue": "venue", "": "listing"}.get(category, f"{category} listing")
    return base + ("" if n == 1 else "s")


def _pct(a: int, b: int) -> str:
    if not b:
        return "0%"
    p = 100.0 * a / b
    return "under 1%" if 0 < p < 1 else "over 99%" if 99 < p < 100 else f"{p:.0f}%"


class Result:
    def __init__(self, text: str, rows: list[dict] | None = None, columns=None, values: dict | None = None):
        self.text, self.rows, self.values = text, rows or [], values or {}
        self.columns = columns or (list(self.rows[0]) if self.rows else [])


def run(req: dict, rows: list[dict], pdfs: dict, whitelist: list[dict], rows_at: float, pdfs_at: float,
        esc=lambda s: str(s or "")) -> Result:
    metric, category, state, city, by = (req[k] for k in ("metric", "category", "state", "city", "by"))
    base = [r for r in visible(rows) if not category or r.get("Category") == category]
    deny = denied_states(whitelist, category)
    where, notes = "", []
    if state:
        base = [r for r in base if state in (r.get("flt_states") or [])]
        where = f" in {_place(state)}"
        if ("International" if state.startswith("country:") else state) in deny:
            base, notes = [], [f"{_place(state)} is switched off for this category, so couples see none."]
    elif deny:
        allowed = {str(w.get("Location") or "").strip() for w in whitelist} - deny
        base = [r for r in base if allowed & set(r.get("flt_states") or [])]
        notes.append("Places switched off for this category are left out.")
    if state in ("Washington", "Washington DC"):
        both = sum(1 for r in base if {"Washington", "DC"} <= set(r.get("flt_states") or []))
        missed = sum(1 for r in visible(rows) if (not category or r.get("Category") == category)
                     and {"Washington", "DC"} <= set(r.get("flt_states") or []))
        if state == "Washington" and both:
            notes.append(f"This includes {both} saved as \"Washington, DC\": the app's state filter counts them in Washington.")
        if state == "Washington DC" and missed:
            notes.append(f"{missed} more are saved as \"Washington, DC\": the app's filter counts those under Washington, not here.")
    city_states: Counter = Counter()
    if city:
        where = f" in {city.title()}" + (f", {_place(state)}" if state else "")
        read = [(r, city_is(r.get("Address"), city)) for r in base]
        word = re.compile(rf"(?<![\w]){re.escape(city)}(?![\w])", re.I)
        code = US_STATES.get(_place(state).lower(), "")
        unread = sum(1 for r, (hit, s) in read if not hit and (
            (not s and word.search(str(r.get("Address") or ""))) or (s and nearly_in(r.get("Address"), city, code))))
        base = [r for r, (hit, _s) in read if hit]
        city_states = Counter(s for _r, (hit, s) in read if hit)
        if not base:
            raise Cannot(f"no {_noun(category, 1)}{' in ' + _place(state) if state else ''} has an address I read as {city.title()}")
        notes.append("City is read from each listing's address, so a listing with a badly written address can be missed."
                     + (f" {unread:,} more {'listing mentions' if unread == 1 else 'listings mention'} {city.title()} in an address I can't read: "
                        "not counted." if unread else ""))
        if not state and len(city_states) > 1:
            names = {}
            for k, v in US_STATES.items():
                names.setdefault(v, "Washington DC" if v == "dc" else k.title())
            notes.append(f"{city.title()} is in more than one state: " + ", ".join(
                f"{names.get(s, s)} {n:,}" for s, n in city_states.most_common()) + ".")

    pdf_n = {r.get("Vendor_ID"): len(shown_pdfs(pdfs, r.get("Vendor_ID"))) for r in base}
    with_pdf = [r for r in base if pdf_n[r.get("Vendor_ID")]]
    groups = {
        "count": base,
        "with_pdf": with_pdf,
        "without_pdf": [r for r in base if not pdf_n[r.get("Vendor_ID")]],
        "with_price": [r for r in base if has_price(r)],
        "without_price": [r for r in base if not has_price(r)],
        "pdf_no_price": [r for r in with_pdf if not has_price(r)],
        "missing": [r for r in base if not pdf_n[r.get("Vendor_ID")] or not has_price(r)],
    }
    total = len(base)
    n_of = f"{total:,} {_noun(category, total)}{where}"
    values: dict = {"total": total}
    if metric == "typical_fee":
        fees = sorted(r["flt_min_venue_fee"] for r in base if (r.get("flt_min_venue_fee") or 0) > 0)
        values["n"] = len(fees)
        if not fees:
            raise Cannot(f"no {_noun(category, 1)}{where} has a venue fee on file")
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
        head = f"*{total:,}* {_noun(category, total)}{where}."
    elif metric == "missing":
        a, b = len(groups["without_pdf"]), len(groups["pdf_no_price"])
        values.update(without_pdf=a, pdf_no_price=b, missing=len(groups["missing"]))
        head = (f"Of {n_of}: *{a:,}* {'has' if a == 1 else 'have'} no pricing PDF and *{b:,}* "
                f"{'has' if b == 1 else 'have'} a PDF but no price on file.")
    else:
        hit = len(groups[metric])
        values["n"] = hit
        what = {"with_pdf": "a pricing PDF", "without_pdf": "no pricing PDF", "with_price": "a price on file",
                "without_price": "no price on file", "pdf_no_price": "a pricing PDF but no price on file"}[metric]
        verb = "has" if hit == 1 else "have"
        head = f"*{hit:,}* of {n_of} {verb} {what} ({_pct(hit, total)})."

    out_rows: list[dict] = []
    cols = None
    lines = [head]
    if by:
        keys: Counter = Counter()
        base_keys: Counter = Counter()
        fee_by: dict = {}
        picked = {id(r) for r in groups.get(metric, base)}
        for r in base:
            ks = ([_place(t) for t in (r.get("flt_states") or []) if not str(t).startswith("country:")]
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
        if metric == "typical_fee":
            out_rows = [{by: k, "venues_with_fee": len(v), "median_fee": round(statistics.median(v)),
                         "average_fee": round(sum(v) / len(v)), "venues": base_keys[k]}
                        for k, v in sorted(fee_by.items())]
            lines.append(f"By {by}: the full table is in the file.")
        else:
            label = {"count": "listings", "pdf_files": "pdfs"}.get(metric, metric)
            order = sorted(base_keys, key=lambda k: (-keys[k], k))
            top = [k for k in order if keys[k]]
            out_rows = [{by: k, label: keys[k], "all": base_keys[k]} for k in order]
            lines.append(f"Top {by}s:" if by == "state" else "By category:")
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
    if metric not in ("count", "typical_fee") or req.get("list"):
        src.append(f"PDF files (table 10), read {_when(pdfs_at)}")
    how = [("Counted: " + (f"listings in category {category}" if category else "listings in every category")
            + " that couples can see (Validated_Data = 1, merged duplicates out)")]
    if state:
        how.append("state by the app's state filter, so a listing naming two states counts in both")
    if metric in ("with_pdf", "without_pdf", "pdf_no_price", "missing", "pdf_files"):
        how.append("pricing PDF = shown on the listing with a file link (hidden PDFs out)")
    if metric in ("with_price", "without_price", "pdf_no_price", "missing"):
        how.append("price on file = a peak-season Saturday venue fee, food-and-beverage minimum or per-person figure "
                   "(only off-peak, ceremony or menu figures count as none)" if category == "Venue" else
                   "price on file = a package price or hourly rate the search price filter uses")
    if metric == "typical_fee":
        how.append("venue fee = the lowest peak-season Saturday venue fee on the listing's primary pricing PDF, no food "
                   "or drink, one figure per venue")
    lines += notes
    lines.append("_Source: " + "; ".join(src) + ". " + "; ".join(how) + "._")
    return Result("\n".join(lines), out_rows, cols, values)


def csv_bytes(result: Result) -> bytes:
    import reports
    return reports.Report("listings", "", result.rows, result.columns).csv_bytes()
