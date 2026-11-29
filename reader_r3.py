"""
reader_r3.py - round 3 of the reader (2026-11-29). Everything is behind flags that default OFF.

  TULLE_READER_VERIFY       ONE separate step, run AFTER the pricing passes (which stay byte-identical
                            to origin/main). It reuses the cached PDF and returns, for EVERY stored
                            figure, its verbatim source quote and page (or "not found"), plus the
                            extras (outside caterer, lodging, indoor/outdoor, deposit, price lines).
                            Code (no AI) then checks each quote against the PDF text layer, or, for
                            image-only pages, against the page transcription the model returns.
                            A figure that fails is NEVER deleted or changed (round 4): its value stays
                            exactly as the pricing step stored it, with a status (verified / ocr /
                            unverified) and the reason, and it goes on the flagged list for a person.
  TULLE_READER_ROOMS_PLUS   SEPARATE flag: the summary prompt stops joining room names with "|".
                            It changes a pricing/summary prompt, so it is kept apart from VERIFY and
                            tested on its own later.

TULLE_READER_QUOTES (round 2) is retired: it asked for quotes inside the pricing prompts and that
changed the prices. Pure functions here, no network: testable on stored rows.
"""
import json
import os
import re

import reader_r2
from reader_r2 import numbers_in, _norm_ws, _num, _s

VERIFY_FLAG = "TULLE_READER_VERIFY"
ROOMS_PLUS_FLAG = "TULLE_READER_ROOMS_PLUS"
OWN_SYSTEM_FLAG = "TULLE_VERIFY_OWN_SYSTEM"     # =1: do not share the pricing system prompt (no cache hit)
_ON = ("1", "true", "yes", "on")


def _flag(name):
    return os.environ.get(name, "").strip().lower() in _ON


def verify_enabled():
    return _flag(VERIFY_FLAG)


def rooms_plus_enabled():
    return _flag(ROOMS_PLUS_FLAG)


def own_system_enabled():
    return _flag(OWN_SYSTEM_FLAG)


# ── ROOMS_PLUS: prompt text ──────────────────────────────────────────────────

_ROOMS_OLD = "- Venue Space: Named room/space. Multiple spaces separated by |"
_ROOMS_NEW = (
    "- Venue Space: Named room/space. ONE entry per room: return a separate entry (object) for each "
    "room and put exactly one room name in venue_space. Never join room names with \"|\". Only when "
    "the PDF itself sells several rooms as ONE package at ONE price, name them in a single entry as "
    "\"A + B\"."
)


def apply_rooms_plus(summary_prompt):
    """Flag on: the room-joining line of the summary prompt is replaced. Flag off: unchanged."""
    if rooms_plus_enabled() and _ROOMS_OLD in summary_prompt:
        return summary_prompt.replace(_ROOMS_OLD, _ROOMS_NEW, 1)
    return summary_prompt


# ── fee double count (a fee is stored once) ──────────────────────────────────

_PCT_PRINTED = re.compile(r"(\d{1,3}(?:\.\d+)?)\s*(?:%|percent\b)", re.I)
_FEE_KEYS = ("Admin_Fee_Pct", "Service_Fee_Pct", "Tax_Pct")


def _printed_pcts(text):
    out = set()
    for m in _PCT_PRINTED.finditer(text or ""):
        out.add(round(float(m.group(1)), 2))
    return out


FEE_FIX_FLAG = "TULLE_VERIFY_FEE_FIX"     # =1: rewrite the double-counted fee. Default OFF (round 4:
                                          # pricing output must equal today's; the suspicion is only flagged)


def fee_fix_enabled():
    return _flag(FEE_FIX_FLAG)


def fix_fee_double_count(pricing_rows, summary_entries, pdf_text, apply=None):
    """R2 grade: P15211 stored Admin 26 + Service 16 where the PDF prints 10% + 16%; P4719 stored
    Admin 27 + Service 6 where it prints 6% and 21%. The model had added a second printed fee into
    the first. Rule (needs a text layer): a fee percent that is NOT printed anywhere as a percent,
    but equals (another stored fee on the same row) + (a percent that IS printed), is replaced by
    the printed remainder. Nothing else is touched. Returns audit lines. Image-only PDFs have no
    text to check against: the verify step's quote check catches them (26 is not in the quote)."""
    audit = []
    apply = fee_fix_enabled() if apply is None else apply
    printed = _printed_pcts(pdf_text)
    if not printed:
        return audit
    changed = {}          # old admin value -> new admin value (to carry to the t36 summary)
    for row in pricing_rows if isinstance(pricing_rows, list) else []:
        if not isinstance(row, dict):
            continue
        vals = {k: (numbers_in(row.get(k)) or [None])[0] for k in _FEE_KEYS}
        for k in _FEE_KEYS:
            x = vals[k]
            if x is None or round(x, 2) in printed:
                continue
            for k2 in _FEE_KEYS:
                y = vals[k2]
                if k2 == k or y is None or y <= 0:
                    continue
                rem = round(x - y, 2)
                if rem > 0 and rem in printed:
                    if not apply:
                        audit.append("possible fee double count, value KEPT: %s %g (the PDF prints %g%% and %g%%, "
                                     "not %g%%)" % (k, x, rem, y, x))
                        break
                    row[k] = ("%g" % rem)
                    vals[k] = rem
                    if k == "Admin_Fee_Pct":
                        changed[round(x, 2)] = rem
                    audit.append("fee double count: %s %g -> %g (the PDF prints %g%% and %g%%)" % (
                        k, x, rem, rem, y))
                    break
    if changed:
        for e in summary_entries if isinstance(summary_entries, list) else []:
            ent = e.get("admin_fee_pct") if isinstance(e, dict) else None
            cur = (numbers_in(ent.get("value") if isinstance(ent, dict) else ent) or [None])[0]
            if cur is not None and round(cur, 2) in changed:
                new = "%g" % changed[round(cur, 2)]
                if isinstance(ent, dict):
                    ent["value"] = new
                else:
                    e["admin_fee_pct"] = new
    return audit


# ── figures: every stored number that needs a source ─────────────────────────

T37_FIELDS = {
    "Venue_Fee": "price", "FB_Min": "price", "Per_Person_FB": "price",
    "Base_Menu_Per_Person": "price", "Base_Bar_Per_Person": "price", "Ceremony_Fee": "price",
    "Admin_Fee_Pct": "pct", "Service_Fee_Pct": "pct", "Tax_Pct": "pct",
    "Max_Capacity_Seated": "capacity",
}
T36_MAP = {
    "venue_fee_high_sat": "Venue_Fee", "venue_fee_low_sat": "Venue_Fee",
    "fb_min_high_sat": "FB_Min", "fb_min_low_sat": "FB_Min",
    "per_person_fb_high_sat": "Per_Person_FB", "per_person_fb_low_sat": "Per_Person_FB",
    "base_menu_per_person": "Base_Menu_Per_Person", "base_bar_per_person": "Base_Bar_Per_Person",
    "ceremony_fee": "Ceremony_Fee", "admin_fee_pct": "Admin_Fee_Pct",
    "max_capacity_seated": "Max_Capacity_Seated",
}
MAX_FIGURES = 300


def _ent_value(ent):
    return ent.get("value", "") if isinstance(ent, dict) else ent


def collect_figures(summary_entries, pricing_rows):
    """One figure per DISTINCT (field, numbers) across t36 and t37, so the same printed number is
    asked once. Returns (figures, refs): figures = [{id, field, kind, value, where}], refs maps
    id -> [("t37", row) | ("t36", entry, key)] so a failure can be applied to every place."""
    figs, refs, index = [], {}, {}

    def add(field, raw, where, ref):
        nums = numbers_in(raw)
        if not nums:
            return
        key = (field, tuple(sorted(nums)))
        if key not in index:
            fid = "F%d" % (len(figs) + 1)
            index[key] = fid
            figs.append({"id": fid, "field": field, "kind": T37_FIELDS[field],
                         "value": str(raw).strip(), "where": []})
            refs[fid] = []
        fid = index[key]
        if len(figs[int(fid[1:]) - 1]["where"]) < 3:
            figs[int(fid[1:]) - 1]["where"].append(where)
        refs[fid].append(ref)

    for row in pricing_rows if isinstance(pricing_rows, list) else []:
        if not isinstance(row, dict):
            continue
        label = "t37 %s/%s/%s" % (row.get("Venue_Space_Name", ""), row.get("Day_of_Week", ""), row.get("Month", ""))
        for f in T37_FIELDS:
            add(f, row.get(f), label, ("t37", row, f))
    for e in summary_entries if isinstance(summary_entries, list) else []:
        if not isinstance(e, dict):
            continue
        label = "t36 %s" % _s(e.get("venue_space"))
        for k, f in T36_MAP.items():
            if k in e:
                add(f, _ent_value(e.get(k)), label, ("t36", e, k))
    return figs, refs


# ── the verify call ──────────────────────────────────────────────────────────

VERIFY_SYSTEM = """You check wedding-venue PDF data against the PDF and report a few facts couples ask about. Return ONLY one valid JSON object. No markdown, no explanation.

PART A - SOURCE OF EVERY STORED FIGURE
You are given a numbered list of figures that were already extracted from this PDF (id, field, value). For EACH id, find where the PDF prints it. Never change a value and never suggest a different one.
- quote: the exact words printed in the PDF that show this figure, copied character for character, the shortest span that contains the number. If the figure is not printed as one number (it was calculated, summed, estimated, or comes from a line cut off at the page edge) it is NOT FOUND: status "not_found", empty quote.
- page: the page number the quote is on (1 = first page).
- ocr_line: your own short verbatim transcription of that printed line exactly as you read it from the page (for a text PDF this equals the quote). Never fill it from memory.
- A percent fee is found only if the PDF prints that percent for that fee. Two printed fees are two figures; their sum is NOT found.
- Max_Capacity_Seated is found only if the quote states a capacity (seated, banquet, dinner, maximum guests). Not chairs, not parking, not a sample or example guest count, not a guest minimum.
- Only quote what is printed on the page. If a number appears only in a part of the image that is cut off or illegible, it is not_found.

PART B - FACTS
RULES (they matter more than completeness):
- NEVER invent and NEVER infer. If the PDF does not say it in words, the answer is "unknown" (or blank).
- Every yes/no answer needs a source_quote: the exact words printed in the PDF, copied character for character. The quote must itself STATE the policy. A price, a menu line, a service-charge or tax line, a "sample menu" disclaimer, or a vendor-approval line is NOT a statement of the policy. If you only have such a line, the answer is "unknown".
- When a quote does state the policy, keep the answer; do not drop it.
- Do not add commentary, brackets or your own words inside a quote.
- extras_ocr: your verbatim transcription (all the lines you quote in Part B, joined with newlines), copied as you read it from the page.

Return this JSON:
{"figures":[{"id":"F1","status":"found","quote":"","page":1,"ocr_line":""}],
 "extras":{"outside_caterer_allowed":{"value":"unknown","condition":"","source_quote":""},
  "lodging_on_site":{"value":"unknown","rooms":"","source_quote":""},
  "indoor_outdoor":{"setting":"unknown","setting_quote":"","rain_backup":"unknown","rain_quote":""},
  "end_time":"","hours_included":"",
  "deposit":{"amount":"","percent":"","terms":""},
  "price_lines":[{"name":"","low":"","high":"","unit":"","per_person":false,"waived":false}],
  "extras_ocr":""}}

FIELD RULES for Part B:
- outside_caterer_allowed.value: "yes" (outside caterers may be used), "no" (the venue's own catering is required), "approved_list_only" (only caterers from the venue's approved or preferred list - its own value, never "yes" or "no"), or "unknown". condition = short condition if stated (for example a buyout fee).
- lodging_on_site.value: "yes" only when the venue itself has guest rooms, suites or overnight stays on the property; "no" only when the PDF says there are none; otherwise "unknown". A required room block at a nearby hotel is NOT on-site lodging. A bridal suite or getting-ready room is NOT lodging. rooms = number of guest rooms if stated.
- indoor_outdoor.setting: "indoor", "outdoor", "both" or "unknown", from what the PDF says about the ceremony and reception spaces, with setting_quote. rain_backup: "yes", "no" or "unknown" with rain_quote.
- end_time and hours_included: music/event end time and hours of rental included, as written.
- deposit: amount in dollars OR percent, plus payment terms as written.
- price_lines: up to 40 short lines for menu, bar, add-on and package items that show a price. low and high are numbers with no symbol. For a RANGE put the lower in low and the higher in high - never a midpoint. For a single price put it in low and leave high blank. unit = "per person", "each", "per hour", "flat". waived = true if stated as complimentary, waived or included at no charge. Skip anything without a price or a waiver statement."""

# Used only when the verify call SHARES the pricing step's system prompt (so the cached PDF is
# a prompt-cache hit: the cache key starts with the system prompt). The user text then carries
# the whole instruction and overrides the array-output rule of that system prompt.
VERIFY_SHARED_PREFIX = (
    "NEW TASK FOR THIS MESSAGE (it replaces the extraction task above; do NOT extract pricing and "
    "do NOT return an array): you are now a checker. Follow ONLY the instructions below and return "
    "ONE JSON object as described.\n\n"
)


def verify_system_and_prefix(pricing_system):
    """(system prompt, user-text prefix). Default shares the pricing step's system prompt so the
    PDF block is read from the prompt cache; TULLE_VERIFY_OWN_SYSTEM=1 uses its own (no hit)."""
    if own_system_enabled() or not pricing_system:
        return VERIFY_SYSTEM, ""
    return pricing_system, VERIFY_SHARED_PREFIX + VERIFY_SYSTEM + "\n\n"


def verify_user_text(venue_name, figures, prefix=""):
    items = [{"id": f["id"], "field": f["field"], "value": f["value"], "where": "; ".join(f["where"][:2])}
             for f in figures[:MAX_FIGURES]]
    return (prefix + 'Venue="%s". Figures to find in the PDF:\n%s\n\nReturn only the JSON object.'
            % (venue_name, json.dumps(items, separators=(",", ":"))))


def verify_max_tokens(n_figures):
    return min(16000, 3500 + 170 * max(0, n_figures))


# ── checking the quotes against the source ───────────────────────────────────

def _squash(t):
    """Case, whitespace, punctuation and comma insensitive form for substring matching."""
    t = _norm_ws(t)
    return re.sub(r"[^a-z0-9%$]", "", t)


_LETTER_DIGIT = re.compile(r"(?<=[A-Za-z])(?=\d)|(?<=\d)(?=[A-Za-z])")
_SPLIT_THOUSANDS = re.compile(r"(?<![\d,.])(\d{1,3})(?:,\s+|\s+,\s*|\s{1,3})(\d{3})(?![\d])")


def numbers_loose(text):
    """Tokenizer for QUOTE text only (membership tests, never for stored values). A superset of
    reader_r2.numbers_in: also numbers touching letters ("Parties70person" -> 70) and numbers split
    by a line or column break ("$1,\\n800", "25 000" -> 1800, 25000). Extra candidates are harmless:
    the stored number must still be one of them."""
    t = str(text or "")
    out = list(numbers_in(t))
    out += numbers_in(_LETTER_DIGIT.sub(" ", t))
    for m in _SPLIT_THOUSANDS.finditer(t):
        out.append(float(m.group(1) + m.group(2)))
    return out


def _has(nums, v):
    return any(abs(v - q) < 0.005 for q in nums)


_MIN_TEXT_CHARS = 40       # a page with fewer text characters is treated as image-only


def build_source(pages_text, ocr_pages=None):
    """pages_text: list of per-page text-layer strings. ocr_pages: optional {page_index: text} from a
    LOCAL OCR run of the image-only pages (independent of the model). Returns the source."""
    pages_text = list(pages_text or [])
    pages = [(_squash(p), len(p.strip())) for p in pages_text]
    n_text = sum(1 for _sq, n in pages if n >= _MIN_TEXT_CHARS)
    ocr_pages = ocr_pages or {}
    ocr_join = "\n".join(ocr_pages[k] for k in sorted(ocr_pages))
    return {"pages": pages, "full": "".join(sq for sq, _n in pages),
            "text_doc": bool(pages) and n_text * 2 >= len(pages),
            "n_image_pages": sum(1 for _sq, n in pages if n < _MIN_TEXT_CHARS),
            "norm_text": "\n".join(_norm_ws(p) for p in pages_text),
            "ocr_text": ocr_join, "ocr_full": _squash(ocr_join), "norm_ocr": _norm_ws(ocr_join),
            "ocr_words": set(re.findall(r"[a-z]{3,}", _norm_ws(ocr_join)))}


def _page_state(source, page):
    """'text' / 'image' for a valid page number, None when the page is missing or out of range."""
    try:
        sq, n = source["pages"][int(page) - 1]
    except (TypeError, ValueError, IndexError):
        return None
    return "text" if n >= _MIN_TEXT_CHARS else "image"


# Capacity: a STATED capacity. Accepts "N maximum", "N pers.", "up to N people/guests", "N person
# max", "rounds of N", and table headings (Seated / Banquet / Rounds / Theater / Reception).
_CAP_OK = re.compile(
    r"capacit|seated|seating|banquet|accommodat|\bseats?\b|rounds?\b|theat(?:er|re)|\bsit[- ]?down\b|"
    r"max(?:imum)?\b|holds?\s+(?:up\s+to\s+)?\d|"
    r"up\s+to\s+\d[\d,]*\s*(?:guests?|people|persons?|pers\.?|seated|attendees)|"
    r"\d[\d,]*\s*(?:pers\.?|persons?|people|guests?)\s*(?:max|maximum|capacity)|"
    r"\d[\d,]*\s*(?:max|maximum)\b|for\s+up\s+to\s+\d[\d,]*", re.I)
# a package or ceremony count, a chair count, parking, a sample headcount or a minimum is not a capacity
_CAP_BAD = re.compile(
    r"\bchairs?\b|parking|\bcars?\b|vehicles?|\bsample\b|\bexample\b|"
    r"\bincludes?\b.{0,40}\d+\s*guests|package|ceremony\s+(?:space|capacity|seating)|"
    r"minimum|\bmin\.|\bmin\s|(?<!up to )for\s+\d+\s+guests", re.I)


def capacity_quote_ok(quote):
    """Capacity only from a stated capacity: never chairs, parking, a package guest count, a sample
    headcount or a minimum."""
    q = quote or ""
    return bool(_CAP_OK.search(q)) and not _CAP_BAD.search(q)


_PCT_AFTER = re.compile(r"^\s*(?:%|percent\b|pct\b)", re.I)
_NOT_PRICE_UNIT = re.compile(r"^\s*(?:%|percent\b|guests?\b|people\b|persons?\b|pers\b|seats?\b|seated\b|seating\b|chairs?\b|max(?:imum)?\b|capacity\b)", re.I)
_PCT_WORDS = {
    "Admin_Fee_Pct": r"admin|service|gratuit|facility|house|labor|surcharge|\bfee\b|charge|event\s+fee",
    "Service_Fee_Pct": r"admin|service|gratuit|facility|house|labor|surcharge|\bfee\b|charge",
    "Tax_Pct": r"\btax|sales",
}
_CAP_WORDS_ONLY = re.compile(r"capacit|seated|seating|banquet|max(?:imum)?\s+(?:of\s+)?\d|guests\s+max|rounds", re.I)


def _number_spans(text):
    """[(value, end_index)] for each number in the text (regex of reader_r2)."""
    out = []
    for m in reader_r2._NUM_RE.finditer(str(text or "")):
        v = float(m.group(1).replace(",", "") + ("." + m.group(2) if m.group(2) else ""))
        if m.group(3):
            v *= 1000
        out.append((v, m.end()))
    return out


def _meaning_ok(fig, quote):
    """The quote must belong to the FIELD, not only contain the number. Price fields: the number is
    not a percent or a headcount in the quote. Percent fields: the number is followed by % or
    percent, and the quote is not a capacity line. Capacity: a stated capacity (see above)."""
    kind, want = fig["kind"], numbers_in(fig["value"])
    q = quote or ""
    spans = _number_spans(q)
    if kind == "pct":
        if _CAP_WORDS_ONLY.search(q) and not re.search(r"%|percent|fee|charge|tax|gratuit", q, re.I):
            return False, "a capacity quote cannot support a fee"
        for v in want:
            hits = [e for (x, e) in spans if abs(x - v) < 0.005]
            if not any(_PCT_AFTER.match(q[e:]) for e in hits):
                return False, "the number is not a percent in its quote"
        return True, ""
    if kind == "price":
        if "$" not in q and _CAP_WORDS_ONLY.search(q):
            return False, "a capacity quote cannot support a price"
        for v in want:
            hits = [e for (x, e) in spans if abs(x - v) < 0.005]
            # a hit counts when it is NOT directly a percent / headcount; loose-only hits (split or
            # glued numbers) are not in spans and are accepted
            if hits and all(_NOT_PRICE_UNIT.match(q[e:]) for e in hits):
                return False, "the number in its quote is a percent or a headcount, not a price"
        return True, ""
    if kind == "capacity":
        if not capacity_quote_ok(q):
            return False, "quote does not state a seated capacity"
    return True, ""


def _pct_context_hit(fig, source):
    """Re-check of a percent against the page text itself (a model 'not found', or a bare "22%"
    quote): True when the number is printed as a percent within 90 characters of wording for that
    field (service / admin / gratuity ..., or tax). Returns (ok, mode)."""
    words = _PCT_WORDS.get(fig["field"])
    want = numbers_in(fig["value"])
    if not words or not want:
        return False, ""
    for mode, text in (("text", (source or {}).get("norm_text", "")), ("ocr", (source or {}).get("norm_ocr", ""))):
        if not text:
            continue
        ok_all = True
        for v in want:
            pat = re.compile(r"(?<![\d.])%s(?:\.0+)?\s*(?:%%|percent\b)" % re.escape(("%g" % v)), re.I)
            found = False
            for m in pat.finditer(text):
                ctx = text[max(0, m.start() - 90): m.end() + 90]
                if re.search(words, ctx) and not _CAP_WORDS_ONLY.search(text[max(0, m.start() - 25): m.end() + 5]):
                    found = True
                    break
            ok_all = ok_all and found
        if ok_all:
            return True, mode
    return False, ""


def _ocr_supports(quote, want, source):
    """Is the quote in the LOCAL OCR text of the image pages? Substring, or (OCR is noisy) at least
    85% of its words with every wanted number present in the OCR text."""
    if not source.get("ocr_text"):
        return False
    sq = _squash(quote)
    if sq and sq in source["ocr_full"]:
        return True
    words = re.findall(r"[a-z]{3,}", _norm_ws(quote))
    if len(words) < 2:
        return False
    cover = sum(1 for w in words if w in source["ocr_words"]) / float(len(words))
    on = numbers_loose(source["ocr_text"])
    return cover >= 0.85 and all(_has(on, v) for v in want)


def check_figure(fig, item, source):
    """Returns (ok, reason, mode). The VALUE is never touched by this check; ok only decides the status.
    mode 'text'  = the quote is in the PDF text layer (verified);
    mode 'ocr'   = the quote is in a LOCAL OCR of the image-only pages (independent of the model);
    mode 'self-reported' (ok False) = an image page where the quote matches only the model's own
        transcription: never counted as verified."""
    source = source or build_source([])
    ok, reason, mode = _check_core(fig, item, source)
    if not ok and fig["kind"] == "pct" and mode != "self-reported":
        hit, hmode = _pct_context_hit(fig, source)
        if hit:
            return True, "", hmode
    return ok, reason, mode


def _check_core(fig, item, source):
    if not isinstance(item, dict):
        return False, "verify step returned nothing for this figure", ""
    status = _s(item.get("status")).lower()
    quote = _s(item.get("quote"), 600)
    if status != "found" or not quote:
        return False, "not found in the PDF by the verify step", ""
    want = numbers_in(fig["value"])
    qn = numbers_loose(quote)
    missing = [v for v in want if not _has(qn, v)]
    if missing:
        return False, "number not in its quote: %s" % ", ".join("%g" % v for v in missing), ""
    good, why = _meaning_ok(fig, quote)
    if not good:
        return False, why, ""
    sq = _squash(quote)
    if len(sq) < 4 or (fig["kind"] == "pct" and len(sq) < 8):
        # a bare "22%": only believable when the page text shows it beside the field's own wording
        hit, hmode = _pct_context_hit(fig, source) if fig["kind"] == "pct" else (False, "")
        if hit:
            return True, "", hmode
        return False, "quote too short to check", ""
    if source["full"] and sq in source["full"]:
        return True, "", "text"
    if _ocr_supports(quote, want, source):
        return True, "", "ocr"
    if source["text_doc"]:
        st = _page_state(source, item.get("page"))
        if st != "image":
            return False, "quote is not in the PDF text", ""
        # the cited page is a scanned page inside a text PDF: fall through to the transcription
    ocr_raw = item.get("ocr_line")
    ocr = _squash(ocr_raw)
    if not ocr:
        return False, "image-only page and no transcription of the line", "self-reported"
    if sq not in ocr and ocr not in sq:
        return False, "quote does not match the transcription of the line", "self-reported"
    on = numbers_loose(ocr_raw)
    if not all(_has(on, v) for v in want):
        return False, "number not in the transcription of the line", "self-reported"
    return False, ("image page: the quote matches only the model's own transcription (self-reported), "
                   "no independent OCR available - not counted as verified"), "self-reported"


def verify_figures(figures, reply, source):
    """reply = parsed JSON object from the verify call (or None). Returns {id: {ok, status, reason,
    mode, quote, page}}. status: verified (quote in the text layer), ocr (quote in a local OCR of an
    image page), unverified (everything else, with the reason). A figure beyond MAX_FIGURES, or every
    figure when the reply is unusable, is unverified."""
    items = {}
    if isinstance(reply, dict) and isinstance(reply.get("figures"), list):
        for it in reply["figures"]:
            if isinstance(it, dict) and it.get("id"):
                items[str(it["id"])] = it
    out = {}
    for i, f in enumerate(figures):
        if i >= MAX_FIGURES:
            out[f["id"]] = {"ok": False, "status": "unverified",
                            "reason": "too many figures to check, needs a person",
                            "mode": "", "quote": "", "page": None}
            continue
        it = items.get(f["id"])
        ok, reason, mode = check_figure(f, it, source)
        status = ("ocr" if mode == "ocr" else "verified") if ok else "unverified"
        out[f["id"]] = {"ok": ok, "status": status, "reason": reason, "mode": mode,
                        "quote": _s((it or {}).get("quote"), 300), "page": (it or {}).get("page")}
    return out


def apply_verification(figures, refs, results):
    """NEVER DELETES A VALUE (round 4). Every value stays exactly as the pricing step stored it. The
    result is attached as a status: t37 row["Verify_Status"][field], t36 entry["_verify"][key], each
    {status: verified|ocr|unverified, reason, mode, quote, page}. An unverified figure is also added
    to the row's Flagged_Prices (the list a person reviews) and returned in the flat flagged list."""
    flagged_all = []
    for f in figures:
        r = results.get(f["id"]) or {"ok": False, "status": "unverified", "reason": "not checked",
                                     "mode": "", "quote": "", "page": None}
        st = {"status": r.get("status", "verified" if r.get("ok") else "unverified"), "reason": r.get("reason", ""),
              "mode": r.get("mode", ""), "quote": r.get("quote", ""), "page": r.get("page")}
        for ref in refs.get(f["id"], []):
            if ref[0] == "t37":
                row = ref[1]
                row.setdefault("Verify_Status", {})[ref[2]] = st
                where = "t37 %s/%s/%s" % (row.get("Venue_Space_Name", ""), row.get("Day_of_Week", ""), row.get("Month", ""))
            else:
                ref[1].setdefault("_verify", {})[ref[2]] = st
                where = "t36 %s" % _s(ref[1].get("venue_space"))
            if st["status"] == "unverified":
                item = {"field": f["field"], "value": f["value"], "status": "unverified", "kept": True,
                        "quote": st["quote"], "page": st["page"], "reason": st["reason"], "mode": st["mode"]}
                if ref[0] == "t37":
                    ref[1].setdefault("Flagged_Prices", []).append(item)
                flagged_all.append({**item, "where": where})
    return flagged_all


# ── extras (caterer / lodging) ───────────────────────────────────────────────

_TOPIC = re.compile(r"cater|kitchen|\bchefs?\b|outside\s+(?:vendors?|food|alcohol|bar)|external\s+vendors?|"
                    r"\bbyo\b|bring\s+(?:in\s+)?(?:your|their|own)|(?:own|their)\s+(?:food|catering)", re.I)
_MODAL = re.compile(r"allow|permit|requir|\bmust\b|\bonly\b|exclusive|provid|approved|preferred|prohibit|"
                    r"\bnot\b|\bno\b|\bmay\b|\bcan\b|select|\blist\b|bring|\bown\b|in-?house|outside|external|"
                    r"restrict|welcome|free\s+to|choice|choose|licensed|insured|handled|supplied|done\s+by", re.I)
_SERVICE_CHARGE_ONLY = re.compile(r"service\s+charge|gratuity|\btax\b|\bsample\b.{0,20}\bmenu|per\s+person|\$\s?\d", re.I)


class _CatererPolicy:
    """A quote states the catering policy when it is about caterers/kitchen/outside food AND uses a
    policy word. A bare price, service-charge, tax or sample-menu line has no policy word."""

    def search(self, quote):
        q = quote or ""
        if not _TOPIC.search(q):
            return None
        if not _MODAL.search(q):
            return None
        # a price/charge line that only mentions catering in passing is not a policy
        if _SERVICE_CHARGE_ONLY.search(q) and not re.search(
                r"allow|permit|prohibit|exclusive|approved|preferred|\bmust\b|\bonly\b|not\s+(?:be\s+)?(?:used|allowed)|"
                r"in-?house|outside|external|\bbyo\b|bring|own\s+caterer", q, re.I):
            return None
        return q


CATERER_POLICY = _CatererPolicy()

_CAT_NEG = re.compile(r"no\s+outside|not\s+(?:be\s+)?(?:permitted|allowed)|(?:are|is)\s+prohibited|never\s+(?:permitted|allowed)|not\s+(?:allow|permit)\w*\s+(?:outside|external)|exclusive|in-?house|"
                      r"must\s+(?:use|be\s+catered)|required\s+to\s+use|only\s+(?:use|our)|prohibit", re.I)
_CAT_POS = re.compile(r"outside\s+(?:caterer|catering|food|vendor)s?\s+(?:are\s+)?(?:welcome|allowed|permitted)|"
                      r"bring\s+(?:in\s+)?your\s+own|your\s+own\s+(?:caterer|catering|food)|byo", re.I)
_CAT_LIST = re.compile(r"approved|preferred|authori[sz]ed|recommended|selected|vendor\s+list|caterer\s+list", re.I)


def caterer_value_consistent(value, quote):
    """The answer must not contradict its own quote. approved_list_only is its own value and
    needs list words in the quote."""
    q = quote or ""
    if value == "approved_list_only":
        return bool(_CAT_LIST.search(q))
    if value == "yes":
        if _CAT_LIST.search(q) and not _CAT_POS.search(q):
            return False                      # an approved-list statement is approved_list_only
        return not (_CAT_NEG.search(q) and not _CAT_POS.search(q))
    if value == "no":
        if _CAT_LIST.search(q) and not _CAT_NEG.search(q):
            return False
        return not (_CAT_POS.search(q) and not _CAT_NEG.search(q))
    return True


_SRC_RANK = {"text": 0, "ocr": 1, "self-reported": 2}


def _quote_supported(quote, srcs):
    """Where is this quote printed? srcs = [(name, squashed_text, word_set)] in order of trust.
    Exact (case/space/punctuation/line-break insensitive) substring first; otherwise, for a quote
    that spans table columns or a picture (text extraction interleaves other cells), at least 90% of
    its words (4+ words) must all be present in that source. Returns the source name or None."""
    sq = _squash(quote)
    if len(sq) < 8:
        return None
    words = re.findall(r"[a-z]{3,}", _norm_ws(quote))
    for name, ssq, wset in srcs:
        if not ssq:
            continue
        if sq in ssq:
            return name
        if len(words) >= 4 and sum(1 for w in words if w in wset) / float(len(words)) >= 0.9:
            return name
    return None


_QUOTE_SLOTS = (("outside_caterer_allowed", "source_quote"), ("lodging_on_site", "source_quote"),
                ("indoor_outdoor", "setting_quote"), ("indoor_outdoor", "rain_quote"))


def validate_extras_v3(extras_raw, pdf_text, ocr_text="", local_ocr_text=""):
    """Extras from the verify call. A quote is accepted when it is printed in the PDF text layer, in
    a LOCAL OCR of the image pages (local_ocr_text, independent of the model), or in the model's own
    transcription (`extras_ocr`, weaker: marked "self-reported"). Quotes that span table columns or
    sit in a picture are accepted by word coverage (see _quote_supported). A yes/no whose quote states
    the policy is KEPT (also approved_list_only); an answer that contradicts its own quote is dropped.
    facts["source"] = the weakest source any kept quote needed. Returns (facts_or_None, dropped)."""
    if not isinstance(extras_raw, dict):
        return None, []
    def mk(name, txt):
        n = _norm_ws(txt)
        return (name, _squash(txt), set(re.findall(r"[a-z]{3,}", n)))
    srcs = [mk("text", pdf_text or ""), mk("ocr", local_ocr_text or ""),
            mk("self-reported", ocr_text or extras_raw.get("extras_ocr") or "")]
    supported, weakest = [], "text"
    for fld, key in _QUOTE_SLOTS:
        obj = extras_raw.get(fld)
        q = _s(obj.get(key), 500) if isinstance(obj, dict) else ""
        if q:
            name = _quote_supported(q, srcs)
            if name:
                supported.append(q)
                if _SRC_RANK[name] > _SRC_RANK[weakest]:
                    weakest = name
    # the v2 validator checks quotes against ONE text; give it the text plus every quote we accepted
    eff_text = (pdf_text or "") + "\n" + "\n".join(supported)
    facts, dropped = reader_r2.validate_extras_v2(extras_raw, eff_text, caterer_policy=CATERER_POLICY)
    if facts:
        oc = facts.get("outside_caterer_allowed", {})
        if oc.get("value") in ("yes", "no", "approved_list_only") and not caterer_value_consistent(
                oc["value"], oc.get("source_quote", "")):
            dropped.append({"field": "outside_caterer_allowed", "why": "answer contradicts its own quote"})
            facts["outside_caterer_allowed"] = {"value": "unknown", "source_quote": "", "condition": ""}
        lod = facts.get("lodging_on_site", {})
        if lod.get("value") == "yes" and reader_r2._LODGING_NO.search(lod.get("source_quote", "")):
            dropped.append({"field": "lodging_on_site", "why": "answer contradicts its own quote"})
            facts["lodging_on_site"] = {"value": "unknown", "source_quote": "", "rooms": None}
        facts["source"] = weakest
    return facts, dropped


def pdf_pages_text(pdf_bytes, max_chars=400000):
    """Per-page text layer. Image-only pages give '' (or a few characters). RAISES when the text
    layer cannot be read at all (PyMuPDF missing, unreadable file): an empty list would silently
    send every file down the image path and hide a broken environment."""
    try:
        import fitz
    except Exception as e:
        raise RuntimeError("PyMuPDF (fitz) is not installed or not importable (%s): the source text "
                           "of the PDF cannot be read, verification cannot run" % e)
    if not hasattr(fitz, "open"):
        raise RuntimeError("the installed 'fitz' package is not PyMuPDF (no fitz.open): install pymupdf")
    try:
        kw = {"filetype": "pdf"} if bytes(pdf_bytes[:5]) == b"%PDF-" else {}
        out, n = [], 0
        with fitz.open(stream=pdf_bytes, **kw) as d:
            for page in d:
                t = page.get_text() or ""
                out.append(t)
                n += len(t)
                if n >= max_chars:
                    break
        return out
    except Exception as e:
        raise RuntimeError("PDF text layer could not be read (%s: %s)" % (type(e).__name__, str(e)[:120]))


def ocr_image_pages(pdf_bytes, page_indexes, max_pages=40, dpi=200):
    """LOCAL OCR (pytesseract + the tesseract program) of the given pages: {index: text}, or None
    when no OCR engine is available (then image-page quotes can only be 'self-reported')."""
    try:
        import pytesseract
        from PIL import Image
        import fitz
        pytesseract.get_tesseract_version()
    except Exception:
        return None
    out = {}
    try:
        with fitz.open(stream=pdf_bytes) as d:
            for i in list(page_indexes)[:max_pages]:
                if i >= len(d):
                    continue
                pix = d[i].get_pixmap(dpi=dpi)
                img = Image.frombytes("RGB", (pix.width, pix.height), pix.samples)
                out[i] = pytesseract.image_to_string(img) or ""
    except Exception:
        return None
    return out


def run_verify(call, pricing_system, venue_name, summary, pricing, pdf_bytes, ocr_fn=None):
    """The whole step, with the model call injected (`call(system, user_text, max_tokens)` ->
    (parsed, note, usage)) so it can be tested without a network. NEVER deletes or changes a stored
    value (the optional fee-double-count rewrite is its own flag, default off): it attaches
    statuses and flags. Raises if the PDF text layer cannot be read. Returns dict: facts, dropped,
    flagged, audit, figures, results, note, usage, ran, ocr_available."""
    pages = pdf_pages_text(pdf_bytes)
    text = chr(10).join(pages)
    audit = fix_fee_double_count(pricing, summary, text)
    figures, refs = collect_figures(summary, pricing)
    out = {"facts": None, "dropped": [], "flagged": [], "audit": audit, "figures": figures,
           "results": {}, "note": "", "usage": {}, "ran": False, "ocr_available": False}
    system, prefix = verify_system_and_prefix(pricing_system)
    parsed, note, usage = call(system, verify_user_text(venue_name, figures, prefix),
                               verify_max_tokens(len(figures)))
    out["note"], out["usage"] = note, usage
    if not isinstance(parsed, dict):
        # the checker gave nothing usable: say so loudly; every value stays as stored, nothing is verified
        out["flagged"] = [{"field": "(all)", "value": "", "status": "unverified", "kept": True,
                           "quote": "", "page": None,
                           "reason": "verify step returned no usable reply; figures UNVERIFIED",
                           "where": "whole PDF"}]
        return out
    out["ran"] = True
    image_idx = [i for i, t in enumerate(pages) if len(t.strip()) < _MIN_TEXT_CHARS]
    ocr_pages = (ocr_fn or ocr_image_pages)(pdf_bytes, image_idx) if image_idx else None
    out["ocr_available"] = bool(ocr_pages)
    source = build_source(pages, ocr_pages)
    results = verify_figures(figures, parsed, source)
    out["results"] = results
    out["flagged"] = apply_verification(figures, refs, results)
    ex = parsed.get("extras") if isinstance(parsed.get("extras"), dict) else None
    facts, dropped = validate_extras_v3(ex, text, (ex or {}).get("extras_ocr", ""), source["ocr_text"])
    out["facts"], out["dropped"] = facts, dropped
    return out


def flagged_to_text(flagged):
    return json.dumps(flagged, separators=(",", ":"))[:2000] if flagged else ""
