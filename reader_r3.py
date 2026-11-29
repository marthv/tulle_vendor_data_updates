"""
reader_r3.py - round 3 of the reader (2026-11-29). Everything is behind flags that default OFF.

  TULLE_READER_VERIFY       ONE separate step, run AFTER the pricing passes (which stay byte-identical
                            to origin/main). It reuses the cached PDF and returns, for EVERY stored
                            figure, its verbatim source quote and page (or "not found"), plus the
                            extras (outside caterer, lodging, indoor/outdoor, deposit, price lines).
                            Code (no AI) then checks each quote against the PDF text layer, or, for
                            image-only pages, against the page transcription the model returns.
                            A figure that fails is FLAGGED for a person and withheld; it is never
                            stored as if verified.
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


def fix_fee_double_count(pricing_rows, summary_entries, pdf_text):
    """R2 grade: P15211 stored Admin 26 + Service 16 where the PDF prints 10% + 16%; P4719 stored
    Admin 27 + Service 6 where it prints 6% and 21%. The model had added a second printed fee into
    the first. Rule (needs a text layer): a fee percent that is NOT printed anywhere as a percent,
    but equals (another stored fee on the same row) + (a percent that IS printed), is replaced by
    the printed remainder. Nothing else is touched. Returns audit lines. Image-only PDFs have no
    text to check against: the verify step's quote check catches them (26 is not in the quote)."""
    audit = []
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


def build_source(pages_text):
    """pages_text: list of per-page text-layer strings (PDF text)."""
    pages = [(_squash(p), len(p.strip())) for p in (pages_text or [])]
    n_text = sum(1 for _sq, n in pages if n >= _MIN_TEXT_CHARS)
    return {"pages": pages, "full": "".join(sq for sq, _n in pages),
            "text_doc": bool(pages) and n_text * 2 >= len(pages)}


_MIN_TEXT_CHARS = 40       # a page with fewer text characters is treated as image-only


def _page_state(source, page):
    """'text' / 'image' for a valid page number, None when the page is missing or out of range."""
    try:
        sq, n = source["pages"][int(page) - 1]
    except (TypeError, ValueError, IndexError):
        return None
    return "text" if n >= _MIN_TEXT_CHARS else "image"


_CAP_OK = re.compile(r"capacit|seated|seating|banquet|accommodat|maximum\s+(?:of\s+)?\d|holds?\s+(?:up\s+to\s+)?\d|"
                     r"up\s+to\s+\d+\s*(?:guests|people|seated|persons)|max\.?\s*(?:capacity|guests)|\bguests?\s+max", re.I)
_CAP_BAD = re.compile(r"\bchairs?\b|parking|\bcars?\b|vehicles?|\bsample\b|\bexample\b|for\s+\d+\s+guests|"
                      r"minimum|\bmin\.|\bmin\s", re.I)


def capacity_quote_ok(quote):
    """Capacity only from a stated capacity: never chairs, parking, a sample headcount or a minimum."""
    q = quote or ""
    return bool(_CAP_OK.search(q)) and not _CAP_BAD.search(q)


def check_figure(fig, item, source):
    """Returns (ok, reason, mode). mode 'text' = the quote was found in the PDF text layer.
    mode 'ocr' = image-only page: the quote matches the transcription the model returned for that
    line (NOT independent of the model: a weaker check, recorded as such)."""
    if not isinstance(item, dict):
        return False, "verify step returned nothing for this figure", ""
    status = _s(item.get("status")).lower()
    quote = _s(item.get("quote"), 600)
    if status != "found" or not quote:
        return False, "not found in the PDF by the verify step", ""
    want = numbers_in(fig["value"])
    qn = numbers_in(quote)
    missing = [v for v in want if not any(abs(v - q) < 0.005 for q in qn)]
    if missing:
        return False, "number not in its quote: %s" % ", ".join("%g" % v for v in missing), ""
    if fig["kind"] == "capacity" and not capacity_quote_ok(quote):
        return False, "quote does not state a seated capacity", ""
    sq = _squash(quote)
    if len(sq) < 4:
        return False, "quote too short to check", ""
    source = source or {"pages": [], "full": "", "text_doc": False}
    if source["text_doc"]:
        # page numbers from the model are often off by one, so the text may be on any page
        if sq in source["full"]:
            return True, "", "text"
        st = _page_state(source, item.get("page"))
        if st != "image":
            return False, "quote is not in the PDF text", ""
        # the cited page is a scanned page inside a text PDF: fall through to the OCR check
    ocr_raw = item.get("ocr_line")
    ocr = _squash(ocr_raw)
    if not ocr:
        return False, "image-only page and no transcription of the line", ""
    if sq not in ocr and ocr not in sq:
        return False, "quote does not match the transcription of the line", ""
    on = numbers_in(ocr_raw)
    if not all(any(abs(v - q) < 0.005 for q in on) for v in want):
        return False, "number not in the transcription of the line", ""
    return True, "", "ocr"


def verify_figures(figures, reply, source):
    """reply = parsed JSON object from the verify call (or None). Returns {id: {ok, reason, mode,
    quote, page}}. A figure beyond MAX_FIGURES, or every figure when the reply is unusable, is
    NOT ok."""
    items = {}
    if isinstance(reply, dict) and isinstance(reply.get("figures"), list):
        for it in reply["figures"]:
            if isinstance(it, dict) and it.get("id"):
                items[str(it["id"])] = it
    out = {}
    for i, f in enumerate(figures):
        if i >= MAX_FIGURES:
            out[f["id"]] = {"ok": False, "reason": "too many figures to check, needs a person",
                            "mode": "", "quote": "", "page": None}
            continue
        it = items.get(f["id"])
        ok, reason, mode = check_figure(f, it, source)
        out[f["id"]] = {"ok": ok, "reason": reason, "mode": mode,
                        "quote": _s((it or {}).get("quote"), 300), "page": (it or {}).get("page")}
    return out


def apply_verification(figures, refs, results):
    """Withhold every failed figure (t37 value -> "Not listed", t36 value -> ""), record it in the
    row's Flagged_Prices (t37) and return the flat flagged list for the log. A figure that passed
    is left exactly as stored."""
    flagged_all = []
    for f in figures:
        r = results.get(f["id"]) or {"ok": False, "reason": "not checked"}
        if r["ok"]:
            continue
        for ref in refs.get(f["id"], []):
            item = {"field": f["field"], "value": f["value"], "quote": r.get("quote", ""),
                    "page": r.get("page"), "reason": r["reason"]}
            if ref[0] == "t37":
                row = ref[1]
                row[ref[2]] = "Not listed"
                row.setdefault("Flagged_Prices", []).append(item)
                where = "t37 %s/%s/%s" % (row.get("Venue_Space_Name", ""), row.get("Day_of_Week", ""), row.get("Month", ""))
            else:
                ref[1][ref[2]] = {"value": "", "confidence": "low"} if isinstance(ref[1].get(ref[2]), dict) else ""
                where = "t36 %s" % _s(ref[1].get("venue_space"))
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


def validate_extras_v3(extras_raw, pdf_text, ocr_text=""):
    """Extras from the verify call. Source text for quote checks = the PDF text layer, or, when the
    PDF has no text (images), the model's own transcription (`extras_ocr`), recorded as
    source='ocr' (weaker: not independent of the model). A yes/no whose quote states the policy
    is KEPT; the old validator dropped most of them. Returns (facts_or_None, dropped)."""
    if not isinstance(extras_raw, dict):
        return None, []
    has_text = len(_norm_ws(pdf_text)) >= _MIN_TEXT_CHARS
    text = pdf_text if has_text else (ocr_text or extras_raw.get("extras_ocr") or "")
    facts, dropped = reader_r2.validate_extras_v2(extras_raw, text, caterer_policy=CATERER_POLICY)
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
        facts["source"] = "text" if has_text else "ocr"
    return facts, dropped


def pdf_pages_text(pdf_bytes, max_chars=400000):
    """Per-page text layer ([] when unreadable). Image-only pages give '' (or a few characters)."""
    try:
        import fitz
        out, n = [], 0
        with fitz.open(stream=pdf_bytes, filetype="pdf") as d:
            for page in d:
                t = page.get_text() or ""
                out.append(t)
                n += len(t)
                if n >= max_chars:
                    break
        return out
    except Exception:
        return []


def run_verify(call, pricing_system, venue_name, summary, pricing, pdf_bytes):
    """The whole step, with the model call injected (`call(system, user_text, max_tokens)` ->
    (parsed, note, usage)) so it can be tested without a network. Mutates summary/pricing in place
    (fee fix, withheld unverified figures). Returns dict: facts, dropped, flagged, audit, figures,
    results, note, usage, ran."""
    pages = pdf_pages_text(pdf_bytes)
    text = chr(10).join(pages)
    audit = fix_fee_double_count(pricing, summary, text)
    figures, refs = collect_figures(summary, pricing)
    out = {"facts": None, "dropped": [], "flagged": [], "audit": audit, "figures": figures,
           "results": {}, "note": "", "usage": {}, "ran": False}
    system, prefix = verify_system_and_prefix(pricing_system)
    parsed, note, usage = call(system, verify_user_text(venue_name, figures, prefix),
                               verify_max_tokens(len(figures)))
    out["note"], out["usage"] = note, usage
    if not isinstance(parsed, dict):
        # the checker gave nothing usable: say so loudly; nothing is marked verified
        out["flagged"] = [{"field": "(all)", "value": "", "quote": "", "page": None,
                           "reason": "verify step returned no usable reply; figures UNVERIFIED",
                           "where": "whole PDF"}]
        return out
    out["ran"] = True
    source = build_source(pages)
    results = verify_figures(figures, parsed, source)
    out["results"] = results
    out["flagged"] = apply_verification(figures, refs, results)
    facts, dropped = validate_extras_v3(parsed.get("extras"), text,
                                        (parsed.get("extras") or {}).get("extras_ocr", "")
                                        if isinstance(parsed.get("extras"), dict) else "")
    out["facts"], out["dropped"] = facts, dropped
    return out


def flagged_to_text(flagged):
    return json.dumps(flagged, separators=(",", ":"))[:2000] if flagged else ""
