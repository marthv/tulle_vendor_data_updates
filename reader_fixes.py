"""
reader_fixes.py - deterministic post-processing for four known reader errors.

ALL behind one flag, TULLE_READER_FIXES. With it unset (the default) nothing in
extract_core.py changes: every hook calls `enabled()` first and returns immediately.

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
import os
import re

FLAG = "TULLE_READER_FIXES"


def enabled():
    return os.environ.get(FLAG, "").strip().lower() in ("1", "true", "yes", "on")


# ── 4. output ceiling scaled to page count ───────────────────────────────────

BASE_MAX_TOKENS = 16000          # today's fixed ceiling
UNKNOWN_PAGES_MAX_TOKENS = 32000  # page count not known (reused upload): output bills as used
TOKENS_PER_PAGE = 2000           # measured: a 14-page dense PDF needed ~22,900 (~1,640/page); +~22% headroom
CEILING_MAX_TOKENS = 48000
# The SDK refuses non-streaming calls whose ceiling implies >10 minutes (~21,333 tokens),
# unless a timeout is passed explicitly. Batch requests are not affected.
NONSTREAM_SDK_LIMIT = 21333
LONG_CALL_TIMEOUT_S = 900.0


def scaled_max_tokens(page_count, base=BASE_MAX_TOKENS):
    """Flag off -> `base`, always. Flag on -> clamp(base, 2000*pages, 48000);
    unknown or invalid page count -> 32,000. Never below `base`."""
    if not enabled():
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
    if enabled() and (max_tokens or 0) > NONSTREAM_SDK_LIMIT:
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
_CURRENCY_FIELD_NEW = ('"currency":{"value":"USD","confidence":"high"},'
                       '"contact_information":{"value":"","confidence":"high"},"confidentiality_risk"')
_CURRENCY_RULE = (
    "- Currency: the ISO code the prices are printed in (\"USD\", \"EUR\", \"GBP\", \"AUD\", "
    "\"CAD\", \"MXN\"). \"USD\" unless the document shows another currency (an explicit "
    "code, a non-$ symbol, a non-US address or website, or a non-English price sheet). "
    "Never convert amounts.\n\n"
)
_HOURLY_OLD = '- Venue_Fee_Type: "Flat" or "Per Person"'
_HOURLY_NEW = ('- Venue_Fee_Type: "Flat", "Per Person" or "Per hour". Use "Per hour" when the '
               'rental is priced by the hour ($450/hr, "per hour"): put the hourly rate in '
               'Venue_Fee, never as Flat or Per Person.')


def apply_prompt_additions(summary_prompt, pricing_prompt, pricing_prompt_direct):
    """Returns the three prompts with the minimal flag-on additions. Flag off returns them
    unchanged (same objects)."""
    if not enabled():
        return summary_prompt, pricing_prompt, pricing_prompt_direct
    sp = summary_prompt
    if _CURRENCY_FIELD_OLD in sp:
        sp = sp.replace(_CURRENCY_FIELD_OLD, _CURRENCY_FIELD_NEW, 1)
        marker = "Return this JSON for VENUES"
        if marker in sp:
            sp = sp.replace(marker, _CURRENCY_RULE + marker, 1)
    pp = pricing_prompt.replace(_HOURLY_OLD, _HOURLY_NEW, 1)
    pd = pricing_prompt_direct.replace(_HOURLY_OLD, _HOURLY_NEW, 1)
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
    r"(?<![A-Za-z])(" + _CODE_ALT + r")\s?\$?\s?\d|\d\s?(" + _CODE_ALT + r")(?![A-Za-z])")
_USD_RE = re.compile(r"(?<![A-Za-z])USD(?![A-Za-z])|US\$|U\.S\. dollars?", re.I)
_SYMBOL_PRICE_RES = (
    (re.compile(r"€\s?\d|\d\s?€"), "EUR"),
    (re.compile(r"£\s?\d|\d\s?£"), "GBP"),
)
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


def detect_currency(texts, pdf_text_value=""):
    """texts: iterable of reply strings; pdf_text_value: text of the PDF if available.
    Returns (code, evidence). code is None when nothing non-USD is found or the
    evidence is ambiguous. Deliberately conservative: a miss leaves today's behaviour,
    a false hit blanks a USD price, so explicit evidence is required: a currency symbol or
    ISO code attached to a price, or the venue's own .com.au/.co.uk/.co.nz website in the
    PDF header with no USD anywhere."""
    reply = "\n".join(t for t in texts if t)
    blob = reply + "\n" + (pdf_text_value or "")
    if not blob.strip():
        return None, ""
    counts = _marker_counts(blob)
    usd = len(_USD_RE.findall(blob))
    best = max(counts, key=lambda c: counts[c])
    if counts[best] > 0 and counts[best] > usd:
        return best, f"{best} marker attached to prices x{counts[best]} (USD x{usd})"
    head = (pdf_text_value or "")[:_HEADER_CHARS]
    for rx, code in _TLD_RULES:
        if usd == 0 and rx.search(head):
            return code, f"venue website domain implies {code}"
    return None, ""


def stated_currency_supported(code, texts, pdf_text_value=""):
    """Cross-check for a reply-stated non-USD currency. With the PDF text in hand it needs a
    marker for that code (or the website domain) and no USD at least as common; without PDF
    text (batch path) it is accepted only when the reply never mentions USD."""
    reply = "\n".join(t for t in texts if t)
    if not (pdf_text_value or "").strip():
        return not _USD_RE.search(reply)
    blob = reply + "\n" + pdf_text_value
    usd = len(_USD_RE.findall(blob))
    if _marker_counts(blob).get(code, 0) > usd:
        return True
    c2, _ = detect_currency(texts, pdf_text_value)
    return c2 == code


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


_EXTRA_BEFORE = re.compile(r"(?:extra|additional|add'?l|overtime|over-time|extended|each\s+extra)", re.I)


def _is_hourly_fee(fee, text):
    """True when the text prices `fee` by the hour ($1,200/hour, $450 per hour). An overage
    rate ("Extra hour: $1,000 an hour", "overtime $500/hr") does not make an equal FLAT fee hourly."""
    if fee <= 0 or not text:
        return False
    for p in _amount_patterns(fee):
        for m in re.finditer(r"\$?\s?(?<![\d,.])" + p + _HOUR_AFTER, text, re.I):
            before = text[max(0, m.start() - 25):m.start()]
            if _EXTRA_BEFORE.search(before):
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
INCLUDED_FEE_FLAG = "TULLE_READER_FIXES_INCLUDED_FEE"


def included_fee_enabled():
    return enabled() and os.environ.get(INCLUDED_FEE_FLAG, "").strip().lower() in ("1", "true", "yes", "on")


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
    """Mutates flat t37-style dict rows in place. Returns the set of hourly amounts."""
    hourly_amounts = {}   # space name (lower) -> set of hourly amounts
    for row in rows or []:
        if not isinstance(row, dict):
            continue
        text = _grid_text(row)
        fee = _num(row.get("Venue_Fee"))
        # 2. hourly rentals
        t = str(row.get("Venue_Fee_Type", "") or "").strip().lower()
        if fee > 0 and (t.startswith("per hour") or t == "hourly" or _is_hourly_fee(fee, text)):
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
    spaces = {x.strip().lower() for x in space.split("|") if x.strip()}
    mine = set()
    for sp_name, amts in hourly_amounts.items():
        if sp_name in spaces:
            mine |= amts
    hourly_hits = [k for k, v in fees.items() if v > 0 and v in mine]
    if not hourly_hits:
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


def apply(summary_entries, grid_rows, pdf_text_value=""):
    """Entry point used by extract_core. Mutates `summary_entries` (list of {value,confidence}
    dicts) and `grid_rows` (list of flat dicts) in place and returns an audit list.
    Flag off: returns [] and touches nothing."""
    audit = []
    if not enabled():
        return audit
    summary_entries = [e for e in (summary_entries or []) if isinstance(e, dict)]
    grid_rows = [r for r in (grid_rows or []) if isinstance(r, dict)]

    texts = []
    for e in summary_entries:
        for k, v in e.items():
            vv = v.get("value", "") if isinstance(v, dict) else v
            if isinstance(vv, str):
                texts.append(vv)
    for r in grid_rows:
        for v in r.values():
            if isinstance(v, str):
                texts.append(v)
    # a reply-stated currency field wins when it is a real non-USD code
    stated = ""
    for e in summary_entries:
        c = _val(e, "currency").strip().upper()
        if c and c != "USD" and stated_currency_supported(c, texts, pdf_text_value):
            stated = c
            break
    code, evidence = (stated, "reply currency field") if stated else detect_currency(texts, pdf_text_value)
    if code and code != "USD":
        _suppress_non_usd(summary_entries, grid_rows, code, evidence, audit)
        return audit

    hourly = _fix_grid_rows(grid_rows, audit)
    for e in summary_entries:
        _fix_summary_entry(e, hourly, audit)
    return audit
