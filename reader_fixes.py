"""
reader_fixes.py - deterministic post-processing for four known reader errors.

Three independent switches, all default OFF (round 3, QA2):
  TULLE_READER_FIXES_HOURLY    hourly rentals as "Per hour" (+ the "Per hour" prompt line)
  TULLE_READER_FIXES_TOKENS    output ceiling scaled to page count (+ long-call timeout)
  TULLE_READER_FIXES_CURRENCY  non-USD suppression (+ the currency prompt field)
  TULLE_READER_FIXES_INCLUDED_FEE  (own switch, off) fee included in the minimum
With every switch unset nothing in extract_core.py changes: every hook checks its switch
first and returns immediately.

The four errors (evidence: .claude/v3_dryrun_2026-11-28/grade.md and grade_v4.md):

1. Non-USD prices stored as dollars (P1616 AUD; P5730, P6677, P5111 EUR).
   Owner rule D4: suppress the dollar price, keep the raw text with its currency.
2. Hourly rentals stored as a flat rental or a per-person fee (P7973 flat; P9475, P17189
   per person). Stored as Venue_Fee_Type "Per hour" (fn54 reads that as no flat fee).
3. A fee counted twice (P1440): the reader copies the room rental into Ceremony_Fee, so
   the rental is charged twice. Also: when the text says the minimum already includes
   the rental/venue fee, the fee is not added on top.
4. Long or dense PDFs cut off (59 "parse_failed (truncated?)"): output ceiling scaled to
   page count.

Everything here is pure (no network, no model calls) so it is testable on stored rows.
"""
import json
import os
import re

import reader_r2

EXTRAS_FLAG = "TULLE_READER_EXTRAS"
HOURLY_FLAG = "TULLE_READER_FIXES_HOURLY"
TOKENS_FLAG = "TULLE_READER_FIXES_TOKENS"
CURRENCY_FLAG = "TULLE_READER_FIXES_CURRENCY"
INCLUDED_FEE_FLAG = "TULLE_READER_FIXES_INCLUDED_FEE"
_ON = ("1", "true", "yes", "on")


def _flag(name):
    return os.environ.get(name, "").strip().lower() in _ON


def hourly_enabled():
    return _flag(HOURLY_FLAG)


def tokens_enabled():
    return _flag(TOKENS_FLAG)


def currency_enabled():
    return _flag(CURRENCY_FLAG)


def included_fee_enabled():
    return _flag(INCLUDED_FEE_FLAG)


def extras_enabled():
    """TULLE_READER_EXTRAS (default off): extra summary-pass fields stored as extra_facts."""
    return _flag(EXTRAS_FLAG)


def ceiling_enabled():
    """The output ceiling is scaled when TOKENS is on, or when QUOTES is on (quotes add output)."""
    return tokens_enabled() or reader_r2.quotes_enabled()


def enabled():
    """True when ANY switch is on (used only to decide whether to call apply())."""
    return hourly_enabled() or tokens_enabled() or currency_enabled() or included_fee_enabled()


# ── 4. output ceiling scaled to page count ───────────────────────────────────

BASE_MAX_TOKENS = 16000          # today's fixed ceiling
UNKNOWN_PAGES_MAX_TOKENS = 32000  # page count not known (reused upload): output bills as used
TOKENS_PER_PAGE = 2000           # measured: a 14-page dense PDF needed ~22,900 (~1,640/page); +~22% headroom
CEILING_MAX_TOKENS = 48000
# The SDK refuses non-streaming calls whose ceiling implies >10 minutes (~21,333 tokens),
# unless a timeout is passed explicitly. Batch requests are not affected.
NONSTREAM_SDK_LIMIT = 21333
LONG_CALL_TIMEOUT_S = 900.0


def scaled_max_tokens(page_count, base=BASE_MAX_TOKENS, pricing=False):
    """Flag off -> `base`, always. Flag on -> clamp(base, 2000*pages, 48000);
    unknown or invalid page count -> 32,000. Never below `base`.
    `pricing=True` (the venue pricing steps only) also scales when TULLE_READER_QUOTES is on,
    because quotes add output; package (photography/entertainment) calls follow TOKENS only."""
    if not (ceiling_enabled() if pricing else tokens_enabled()):
        return base
    try:
        n = int(page_count)
    except (TypeError, ValueError):
        return max(base, UNKNOWN_PAGES_MAX_TOKENS)
    if n <= 0:
        return max(base, UNKNOWN_PAGES_MAX_TOKENS)
    return max(base, min(CEILING_MAX_TOKENS, TOKENS_PER_PAGE * n))


def call_timeout_for(max_tokens):
    """Explicit timeout only when the flag is on and the ceiling would trip the SDK's
    non-streaming guard; None otherwise (the call is then made exactly as today)."""
    if ceiling_enabled() and (max_tokens or 0) > NONSTREAM_SDK_LIMIT:
        return LONG_CALL_TIMEOUT_S
    return None


def pdf_page_count(pdf_bytes):
    try:
        import fitz  # PyMuPDF, already used by _downsample_pdf
        with fitz.open(stream=pdf_bytes, filetype="pdf") as d:
            return d.page_count
    except Exception:
        return None


def pdf_text(pdf_bytes, max_chars=200000):
    """Plain text of the PDF for currency detection, or '' if it cannot be read."""
    try:
        import fitz
        with fitz.open(stream=pdf_bytes, filetype="pdf") as d:
            out = []
            n = 0
            for page in d:
                t = page.get_text() or ""
                out.append(t)
                n += len(t)
                if n >= max_chars:
                    break
            return "\n".join(out)[:max_chars]
    except Exception:
        return ""


# ── prompt additions (flag on only; flag off leaves every prompt byte-identical) ──

_CURRENCY_FIELD_OLD = '"contact_information":{"value":"","confidence":"high"},"confidentiality_risk"'
_CURRENCY_FIELD_NEW = ('"currency":{"value":"","confidence":"high"},'
                       '"contact_information":{"value":"","confidence":"high"},"confidentiality_risk"')
_CURRENCY_RULE = (
    "- Currency: leave empty for US dollars. Give an ISO code (\"EUR\", \"GBP\", \"AUD\", "
    "\"CAD\", \"MXN\") only when the prices are printed with another currency's code or "
    "symbol (\u20ac, \u00a3, EUR, MXN, pesos), or the venue is in Australia, Canada or New "
    "Zealand and prices are in $. A $ price at a resort in Mexico or the Caribbean is USD. "
    "Never convert amounts.\n\n"
)
_HOURLY_OLD = '- Venue_Fee_Type: "Flat" or "Per Person"'
_HOURLY_NEW = ('- Venue_Fee_Type: "Flat", "Per Person" or "Per hour". Use "Per hour" when the '
               'rental is priced by the hour ($450/hr, "per hour"): put the hourly rate in '
               'Venue_Fee, never as Flat or Per Person.')


_EXTRAS_ANCHOR = '"confidentiality_risk":{"value":"no"'
_EXTRAS_FIELD = (
    '"extra_facts":{"outside_caterer_allowed":{"value":"unknown","condition":"","source_quote":""},'
    '"lodging_on_site":{"value":"unknown","rooms":"","source_quote":""},'
    '"end_time":"","hours_included":"",'
    '"deposit":{"amount":"","percent":"","terms":""},'
    '"price_lines":[{"name":"","price":"","unit":"","per_person":false}]},')
_EXTRAS_RULE = (
    "- extra_facts (extra details; same PDF, no extra work). Rules: NEVER invent. Leave a "
    "field blank (or \"unknown\") when the PDF does not state it. For every yes/no, copy the "
    "exact source text into source_quote; with no quote the answer is \"unknown\".\n"
    "  * outside_caterer_allowed: \"yes\", \"no\" or \"unknown\"; condition = a short "
    "condition if stated (e.g. \"with buyout fee\", \"approved list only\").\n"
    "  * lodging_on_site: \"yes\", \"no\" or \"unknown\"; rooms = number of guest rooms if "
    "stated.\n"
    "  * end_time and hours_included: music/event end time and hours of rental included, as "
    "written.\n"
    "  * deposit: amount in dollars OR percent, plus the payment terms as written.\n"
    "  * price_lines: up to 40 short lines for menu, bar, add-on and package items that show "
    "a price: name, price (number, no symbol), unit (e.g. \"per person\", \"each\", "
    "\"per hour\", \"flat\"), per_person (true/false). Skip anything without a price.\n\n"
)


def apply_prompt_additions(summary_prompt, pricing_prompt, pricing_prompt_direct):
    """Returns the three prompts with the minimal flag-on additions. Flag off returns them
    unchanged (same objects)."""
    sp, pp, pd = summary_prompt, pricing_prompt, pricing_prompt_direct
    if currency_enabled() and _CURRENCY_FIELD_OLD in sp:
        sp = sp.replace(_CURRENCY_FIELD_OLD, _CURRENCY_FIELD_NEW, 1)
        marker = "Return this JSON for VENUES"
        if marker in sp:
            sp = sp.replace(marker, _CURRENCY_RULE + marker, 1)
    # TULLE_READER_EXTRAS_SEPARATE: the extras are asked in their own call, so the summary
    # prompt stays byte-identical to origin/main even if TULLE_READER_EXTRAS is also set.
    if extras_enabled() and not reader_r2.extras_separate_enabled() and _EXTRAS_ANCHOR in sp:
        sp = sp.replace(_EXTRAS_ANCHOR, _EXTRAS_FIELD + _EXTRAS_ANCHOR, 1)
        marker = "Return this JSON for VENUES"
        if marker in sp:
            sp = sp.replace(marker, _EXTRAS_RULE + marker, 1)
    if reader_r2.quotes_enabled():
        pp = reader_r2.add_quotes_rule(pp)
        pd = reader_r2.add_quotes_rule(pd)
    if hourly_enabled():
        pp = pp.replace(_HOURLY_OLD, _HOURLY_NEW, 1)
        pd = pd.replace(_HOURLY_OLD, _HOURLY_NEW, 1)
    return sp, pp, pd


# ── helpers ──────────────────────────────────────────────────────────────────

def _val(e, key):
    v = (e or {}).get(key, "")
    if isinstance(v, dict):
        v = v.get("value", "")
    return "" if v is None else str(v)


def _set_val(e, key, value):
    cur = e.get(key)
    if isinstance(cur, dict):
        cur["value"] = value
    else:
        e[key] = {"value": value, "confidence": "high"}


def _num(s):
    try:
        return float(str(s).replace(",", "").replace("$", "").strip())
    except (TypeError, ValueError):
        return 0.0


# ── 1. currency detection ────────────────────────────────────────────────────

_CODES = ("EUR", "AUD", "GBP", "CAD", "MXN", "NZD", "CHF")
_CODE_ALT = "|".join(_CODES)
# A code only counts when it is ATTACHED to a price: "EUR 5,500", "AUD$25,190", "4.000 EUR".
# A bare "CAD" / "Euro-style service" in running text is not evidence of anything.
_CODE_PRICE_RE = re.compile(
    r"(?<![A-Za-z])(" + _CODE_ALT + r")\s{0,3}\$?\s{0,3}\d|\d\s{0,3}(" + _CODE_ALT + r")(?![A-Za-z])")
_USD_RE = re.compile(r"(?<![A-Za-z])USD(?![A-Za-z])|US\$|U\.S\. dollars?", re.I)
_SYMBOL_PRICE_RES = (
    (re.compile(r"€\s{0,3}\d|\d\s{0,3}€"), "EUR"),
    (re.compile(r"£\s{0,3}\d|\d\s{0,3}£"), "GBP"),
)
# A bare "$" price ("$5,000", "$ 5,000") that is not US$ / AUD$ / CAD$ etc. Non-USD markers must outnumber these.
_BARE_DOLLAR_RE = re.compile(r"(?<![A-Za-z])\$\s{0,3}\d")
# The venue's OWN website (labelled "Website:"), in the header of the PDF text only. Never an email
# address (a florist partner's @petals.co.uk is not the venue) and never the reply text.
_TLD_RULES = (
    (re.compile(r"\b(?:website|web|url)\b[^\n]{0,60}?[\w.\-]*\.(?:com|net|org|co)\.au\b", re.I), "AUD"),
    (re.compile(r"\b(?:website|web|url)\b[^\n]{0,60}?[\w.\-]*\.co\.uk\b", re.I), "GBP"),
    (re.compile(r"\b(?:website|web|url)\b[^\n]{0,60}?[\w.\-]*\.co\.nz\b", re.I), "NZD"),
)
_HEADER_CHARS = 1500


def _marker_counts(blob):
    counts = {c: 0 for c in _CODES}
    for m in _CODE_PRICE_RE.finditer(blob):
        counts[m.group(1) or m.group(2)] += 1
    for rx, code in _SYMBOL_PRICE_RES:
        counts[code] += len(rx.findall(blob))
    return counts


def _bare_dollars(blob):
    return len(_BARE_DOLLAR_RE.findall(blob))


def detect_currency(texts, pdf_text_value=""):
    """texts: iterable of reply strings (the reply's own "currency" field must NOT be included);
    pdf_text_value: text of the PDF if available.
    Returns (code, evidence). code is None when nothing non-USD is found or the
    evidence is ambiguous. Deliberately conservative: a miss leaves today's behaviour,
    a false hit blanks a USD price, so explicit evidence is required: a currency symbol or
    ISO code attached to a price that outnumbers BOTH bare "$" prices and "USD" mentions, or the
    venue's own .com.au/.co.uk/.co.nz website in the PDF header with no USD anywhere."""
    reply = "\n".join(t for t in texts if t)
    blob = reply + "\n" + (pdf_text_value or "")
    if not blob.strip():
        return None, ""
    counts = _marker_counts(blob)
    usd = len(_USD_RE.findall(blob))
    bare = _bare_dollars(blob)
    best = max(counts, key=lambda c: counts[c])
    if counts[best] > 0 and counts[best] > usd and counts[best] > bare:
        return best, f"{best} marker attached to prices x{counts[best]} (USD x{usd}, bare $ x{bare})"
    head = (pdf_text_value or "")[:_HEADER_CHARS]
    for rx, code in _TLD_RULES:
        if usd == 0 and rx.search(head):
            return code, f"venue website domain implies {code}"
    return None, ""


def stated_currency_supported(code, texts, pdf_text_value=""):
    """Cross-check for a reply-stated non-USD currency. The reply's word is never enough alone:
    with the PDF text in hand it needs markers for that code that outnumber USD and bare "$"
    (or the website domain); without PDF text it needs the reply itself to show a symbol or
    code for that currency attached to a price, outnumbering bare "$" prices and USD."""
    reply = "\n".join(t for t in texts if t)
    blob = reply + "\n" + (pdf_text_value or "")
    usd = len(_USD_RE.findall(blob))
    bare = _bare_dollars(blob)
    n = _marker_counts(blob).get(code, 0)
    if n > 0 and n > usd and n > bare:
        return True
    if (pdf_text_value or "").strip():
        c2, _ = detect_currency(texts, pdf_text_value)
        return c2 == code
    return False


_SUMMARY_PRICE_KEYS = (
    "ceremony_fee", "venue_fee_high_sat", "fb_min_high_sat", "per_person_fb_high_sat",
    "venue_fee_low_sat", "fb_min_low_sat", "per_person_fb_low_sat",
    "base_menu_per_person", "base_bar_per_person", "additional_fees",
)
_GRID_PRICE_KEYS = (
    "Venue_Fee", "FB_Min", "Per_Person_FB", "Base_Menu_Per_Person", "Base_Bar_Per_Person",
    "Ceremony_Fee", "Additional_Fees",
)


def _raw_stamp(code, parts):
    items = "; ".join(f"{k} {v}" for k, v in parts if str(v).strip())
    return f"Prices as printed in {code} (not converted to dollars): {items}." if items else \
        f"Prices as printed in {code} (not converted to dollars)."


def _append(text, add):
    text = (text or "").strip()
    return f"{text} {add}".strip() if text else add


# ── 2/3 helpers on grid rows ─────────────────────────────────────────────────

_HOUR_AFTER = r"\s*(?:/\s*(?:hr|hour|h)\b|per\s+hour|an\s+hour|each\s+hour|hourly|/\s*hour)"


def _amount_patterns(amount):
    """Regex alternatives matching `amount` as printed: 1200, 1,200, 1,200.00."""
    a = float(amount)
    if a <= 0:
        return []
    whole = int(a)
    forms = {str(whole), f"{whole:,}"}
    pats = []
    for f in forms:
        pats.append(re.escape(f) + r"(?:\.00)?")
    return pats


# Overage / surcharge wording BEFORE the rate ("Site Fee increases by $1,500 per hour",
# "arrival earlier than 8:00 am ... is $300/hour", "overtime charges of $300/hour").
_EXTRA_BEFORE = re.compile(
    r"(?:extra|additional|add'?l|overtime|over-time|extended|surcharge|beyond|exceed\w*"
    r"|increas\w*\s+(?:by|to)|(?:earlier|later)\s+than|prior\s+to|late\s+(?:fee|charge|check)"
    r"|early\s+(?:fee|charge|arrival)|each\s+extra)", re.I)
# Wording AFTER the rate in the same sentence ("$400.00 per hour over", "$30/hour after 4 hours",
# "$750 PER HOUR (... IF DECIDED DAY OF EVENT)").
_EXTRA_AFTER = re.compile(
    r"^[\s)(,:\-]{0,4}(?:over|after|beyond|thereafter|past|extra|additional|overtime"
    r"|if\s+(?:decided|booked|requested|added))\b", re.I)
_SENT_END = re.compile(r"\.(?:\s|$)|;|\n")


def _is_hourly_fee(fee, text):
    """True when the text prices `fee` by the hour ($1,200/hour, $450 per hour). An overage or
    surcharge rate ("Extra hour: $1,000 an hour", "overtime $500/hr", "$400 per hour over",
    "increases by $1,500 per hour") does not make an equal FLAT fee hourly."""
    if fee <= 0 or not text:
        return False
    for p in _amount_patterns(fee):
        for m in re.finditer(r"\$?\s?(?<![\d,.])" + p + _HOUR_AFTER, text, re.I):
            before = text[max(0, m.start() - 45):m.start()]
            parts = _SENT_END.split(before)
            before = parts[-1] if parts else before
            if _EXTRA_BEFORE.search(before):
                continue
            after = text[m.end():m.end() + 30]
            after = _SENT_END.split(after)[0]
            if _EXTRA_AFTER.search(after):
                continue
            return True
    return False


_INCLUDES_RES = (
    # "minimum includes the room rental fee", "F&B minimum includes venue fee"
    re.compile(r"minimum[^.;]{0,60}\bincludes?\b[^.;]{0,30}\b(?:room|venue|space|site|rental)\b[^.;]{0,20}\bfee", re.I),
    re.compile(r"minimum[^.;]{0,60}\bincludes?\b[^.;]{0,30}\b(?:room|venue|space|site)\s+rental", re.I),
    # "room rental fee is included in / credited toward the food and beverage minimum"
    re.compile(r"\b(?:room|venue|space|site|rental)\b[^.;]{0,20}\bfee\b[^.;]{0,30}\b(?:is|are)?\s*(?:included|applied|credited|counted)\s+(?:in|toward|towards|to|against)\b[^.;]{0,30}minimum", re.I),
)


_NEGATION = re.compile(r"\b(?:not|never|no|excludes?|excluding|without|except)\b|n't", re.I)


def minimum_includes_fee(text):
    """True only for a positive statement. "does not include", "not included in", "excludes"
    anywhere inside the matched phrase makes it False."""
    if not text:
        return False
    for r in _INCLUDES_RES:
        for m in r.finditer(text):
            if not _NEGATION.search(m.group(0)):
                return True
    return False


def _grid_text(row):
    return " ".join(str(row.get(k, "") or "") for k in
                    ("Notes", "Additional_Fees_Description", "Venue_Space_Name"))


def _fix_grid_rows(rows, audit):
    """Mutates flat t37-style dict rows in place. Returns the set of hourly amounts.
    Hourly handling needs TULLE_READER_FIXES_HOURLY; the included-fee rule its own switch."""
    hourly_amounts = {}   # space name (lower) -> set of hourly amounts
    do_hourly = hourly_enabled()
    for row in rows or []:
        if not isinstance(row, dict):
            continue
        text = _grid_text(row)
        fee = _num(row.get("Venue_Fee"))
        # 2. hourly rentals
        t = str(row.get("Venue_Fee_Type", "") or "").strip().lower()
        if do_hourly and fee > 0 and (t.startswith("per hour") or t == "hourly" or _is_hourly_fee(fee, text)):
            if t != "per hour":
                row["Venue_Fee_Type"] = "Per hour"
                audit.append(("hourly", row.get("Venue_Space_Name", ""), fee))
            hourly_amounts.setdefault(str(row.get("Venue_Space_Name", "") or "").strip().lower(), set()).add(fee)
            continue   # an hourly row is never a flat fee: skip the include/ceremony checks on the fee
        # (the ceremony-copy blanking was REMOVED in round 2: it deleted a real printed fee)
        # the minimum already includes the room/venue fee: own switch, default OFF
        if included_fee_enabled() and fee > 0 and _num(row.get("FB_Min")) > 0 and minimum_includes_fee(text):
            row["Venue_Fee"] = ""
            row["Venue_Fee_Type"] = ""
            row["Notes"] = _append(row.get("Notes", ""),
                                   f"Room fee (${int(fee):,}) is included in the minimum, not added.")
            audit.append(("fee_included_in_minimum", row.get("Venue_Space_Name", ""), fee))
    return hourly_amounts


def _fix_summary_entry(e, hourly_amounts, audit):
    space = _val(e, "venue_space")
    outside = _val(e, "outside_ceremony_space")
    desc = _val(e, "additional_fees_description")
    fees = {k: _num(_val(e, k)) for k in ("venue_fee_high_sat", "venue_fee_low_sat")}
    # 2. hourly: t36 has no fee-type column, so a venue fee that is really an hourly rate
    # is blanked here and the rate kept in the text; the "Per hour" row in t37 is the record.
    if not hourly_enabled():
        hourly_amounts = {}
    spaces = {x.strip().lower() for x in space.split("|") if x.strip()}
    mine = set()
    for sp_name, amts in hourly_amounts.items():
        if sp_name in spaces:
            mine |= amts
    hourly_hits = [k for k, v in fees.items() if v > 0 and v in mine]
    if not hourly_hits and hourly_enabled():
        hourly_hits = [k for k, v in fees.items() if v > 0 and _is_hourly_fee(v, desc)]
    if hourly_hits:
        shown = sorted({int(fees[k]) for k in hourly_hits})
        for k in hourly_hits:
            _set_val(e, k, "")
        _set_val(e, "additional_fees_description",
                 _append(desc, "Rental is billed by the hour: " + " / ".join(f"${s:,}/hour" for s in shown) + "."))
        audit.append(("hourly_summary", space, shown))
        return
    # minimum already includes the fee: own switch, default OFF
    fb = max(_num(_val(e, "fb_min_high_sat")), _num(_val(e, "fb_min_low_sat")))
    if included_fee_enabled() and fb > 0 and any(v > 0 for v in fees.values()) and minimum_includes_fee(desc):
        for k in fees:
            _set_val(e, k, "")
        _set_val(e, "additional_fees_description",
                 _append(desc, "Room fee is included in the minimum, not added."))
        audit.append(("fee_included_in_minimum_summary", space, fb))


def _suppress_non_usd(summary_entries, grid_rows, code, evidence, audit):
    """D4: blank every dollar amount, keep the printed text with its currency."""
    for e in summary_entries or []:
        parts = []
        for k in _SUMMARY_PRICE_KEYS:
            v = _val(e, k)
            if not v.strip():
                continue
            # additional_fees is usually a list of fee NAMES; only a bare amount is a price
            if k == "additional_fees" and not re.fullmatch(r"[\d.,\s$]+", v.strip()):
                continue
            parts.append((k.replace("_", " "), v))
            _set_val(e, k, "")
        _set_val(e, "additional_fees_description",
                 _append(_val(e, "additional_fees_description"), _raw_stamp(code, parts)))
        _set_val(e, "currency", code)
    for row in grid_rows or []:
        if not isinstance(row, dict):
            continue
        parts = []
        for k in _GRID_PRICE_KEYS:
            v = str(row.get(k, "") or "").strip()
            if v and _num(v) and re.fullmatch(r"[\d.,\s$]+", v):
                parts.append((k.replace("_", " "), v))
                row[k] = ""
        row["Notes"] = _append(row.get("Notes", ""), _raw_stamp(code, parts)) if parts else row.get("Notes", "")
    audit.append(("non_usd", code, evidence))


def apply(summary_entries, grid_rows, pdf_text_value="", pdf_currency=None):
    """Entry point used by extract_core. Mutates `summary_entries` (list of {value,confidence}
    dicts) and `grid_rows` (list of flat dicts) in place and returns an audit list.
    All switches off: returns [] and touches nothing.

    pdf_currency (batch path): {"code": "EUR" or "", ...} worked out from the PDF bytes at
    submit time, or None when unknown (reused upload, recovery ingest, image-only PDF). When
    known it decides the currency; the reply's own words never override it."""
    audit = []
    if not enabled():
        return audit
    summary_entries = [e for e in (summary_entries or []) if isinstance(e, dict)]
    grid_rows = [r for r in (grid_rows or []) if isinstance(r, dict)]

    if currency_enabled():
        texts = []
        for e in summary_entries:
            for k, v in e.items():
                if k == "currency":      # the reply's own currency field is NOT evidence of USD
                    continue
                vv = v.get("value", "") if isinstance(v, dict) else v
                if isinstance(vv, str):
                    texts.append(vv)
        for r in grid_rows:
            for v in r.values():
                if isinstance(v, str):
                    texts.append(v)
        code, evidence = None, ""
        if (pdf_text_value or "").strip():
            stated = ""
            for e in summary_entries:
                c = _val(e, "currency").strip().upper()
                if c and c != "USD" and stated_currency_supported(c, texts, pdf_text_value):
                    stated = c
                    break
            code, evidence = (stated, "reply currency field") if stated else detect_currency(texts, pdf_text_value)
        elif isinstance(pdf_currency, dict):
            code = (pdf_currency.get("code") or "").strip().upper() or None
            evidence = pdf_currency.get("evidence", "") or "PDF text at submit"
        else:
            # no PDF evidence at all: a stated non-USD currency needs a symbol/code next to a price
            stated = ""
            for e in summary_entries:
                c = _val(e, "currency").strip().upper()
                if c and c != "USD" and stated_currency_supported(c, texts, ""):
                    stated = c
                    break
            code, evidence = (stated, "reply currency field with symbol/code next to a price") if stated \
                else detect_currency(texts, "")
        if code and code != "USD":
            _suppress_non_usd(summary_entries, grid_rows, code, evidence, audit)
            return audit

    hourly = _fix_grid_rows(grid_rows, audit)
    for e in summary_entries:
        _fix_summary_entry(e, hourly, audit)
    return audit


def submit_currency(pdf_bytes):
    """Batch path, at submit time (PDF bytes in hand): the currency from the PDF text, as a small
    dict to carry in pdf_map, or None when the text cannot be read (image-only) so ingest falls
    back to the reply-only rule. Needs TULLE_READER_FIXES_CURRENCY."""
    if not currency_enabled():
        return None
    text = pdf_text(pdf_bytes)
    if not text.strip():
        return None
    code, evidence = detect_currency([], text)
    return {"code": code or "", "evidence": evidence}


# ── model-reply JSON parsing (always on; strict parse first, so valid JSON is unchanged) ──

def parse_model_json(text):
    """Parse a model reply that should be one JSON value. Strict json.loads first (after
    stripping ``` fences). If that fails because the reply has prose before or after the
    JSON, decode the first JSON object/array found inside it. Raises json.JSONDecodeError
    when there is none, so existing retry/except paths behave exactly as before."""
    clean = re.sub(r'```json|```', '', text or '').strip()
    try:
        return json.loads(clean)
    except json.JSONDecodeError as first:
        dec = json.JSONDecoder()
        for m in re.finditer(r'[\{\[]', clean):
            try:
                val, _end = dec.raw_decode(clean, m.start())
            except json.JSONDecodeError:
                continue
            if isinstance(val, (dict, list)) and val:
                return val
        raise first


# ── extra_facts (flag TULLE_READER_EXTRAS) ───────────────────────────────────

_YN = ("yes", "no", "unknown")
MAX_PRICE_LINES = 40
_MAX_STR = 300


def _s(v, n=_MAX_STR):
    if isinstance(v, dict):
        v = v.get("value", "")
    return ("" if v is None else str(v)).strip()[:n]


def _n(v):
    if isinstance(v, dict):
        v = v.get("value", "")
    if isinstance(v, bool) or v is None:
        return None
    if isinstance(v, (int, float)):
        return v
    t = re.sub(r"[,$\s]", "", str(v))
    try:
        return float(t) if "." in t else int(t)
    except ValueError:
        return None


def _yn(obj, extra_key):
    """{value, <extra_key>, source_quote}: a yes/no without a source quote becomes unknown."""
    obj = obj if isinstance(obj, dict) else {}
    v = _s(obj.get("value")).lower()
    if v not in _YN:
        v = "unknown"
    quote = _s(obj.get("source_quote"), 500)
    if v in ("yes", "no") and not quote:
        v = "unknown"
    out = {"value": v, "source_quote": quote if v != "unknown" else ""}
    if extra_key == "rooms":
        out["rooms"] = _n(obj.get("rooms"))
    else:
        out["condition"] = _s(obj.get("condition")) if v != "unknown" else ""
    return out


def validate_extra_facts(raw):
    """Clean one model-supplied extra_facts object. Returns a dict in the stored shape, or
    None when nothing usable was stated (so no empty object is stored). Never invents:
    unstated fields stay blank/None, unquoted yes/no become unknown."""
    if not isinstance(raw, dict):
        return None
    dep = raw.get("deposit") if isinstance(raw.get("deposit"), dict) else {}
    pct = _n(dep.get("percent"))
    if pct is not None and not (0 < pct <= 100):
        pct = None
    amt = _n(dep.get("amount"))
    if amt is not None and amt <= 0:
        amt = None
    lines = []
    pl = raw.get("price_lines")
    for it in (pl if isinstance(pl, list) else [])[:MAX_PRICE_LINES]:
        if not isinstance(it, dict):
            continue
        name, price = _s(it.get("name"), 120), _n(it.get("price"))
        if not name or price is None or price <= 0:
            continue
        pp = it.get("per_person")
        if isinstance(pp, str):
            pp = pp.strip().lower() in ("true", "yes", "1")
        lines.append({"name": name, "price": price, "unit": _s(it.get("unit"), 40),
                      "per_person": bool(pp)})
    out = {
        "outside_caterer_allowed": _yn(raw.get("outside_caterer_allowed"), "condition"),
        "lodging_on_site": _yn(raw.get("lodging_on_site"), "rooms"),
        "end_time": _s(raw.get("end_time"), 60),
        "hours_included": _s(raw.get("hours_included"), 60),
        "deposit": {"amount": amt, "percent": pct, "terms": _s(dep.get("terms"), 400)},
        "price_lines": lines,
    }
    has = (out["outside_caterer_allowed"]["value"] != "unknown"
           or out["lodging_on_site"]["value"] != "unknown"
           or out["end_time"] or out["hours_included"] or amt is not None or pct is not None
           or out["deposit"]["terms"] or lines)
    return out if has else None
