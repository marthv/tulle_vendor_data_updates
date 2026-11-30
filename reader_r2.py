"""
reader_r2.py - round 2 of the reader extras (2026-11-29). Everything here is behind flags that
default OFF; with every flag unset nothing in extract_core.py changes.

  TULLE_READER_EXTRAS_SEPARATE  extras (outside caterer, lodging, end time, hours, deposit,
                                price lines, indoor/outdoor) are asked in their OWN small call
                                after the pricing steps. The summary and pricing prompts stay
                                byte-identical to origin/main. Implies the extra_facts write.
  TULLE_READER_QUOTES           the pricing-grid step also returns, per price, the verbatim
                                source quote and page. Code (no AI) checks the number is in the
                                quote; a price that fails is NOT stored, it is flagged.
  TULLE_READER_IMAGE_WRAP       JPG/PNG/HEIC submissions (by magic bytes) are wrapped into a
                                one-page-per-image PDF in the download step.

Why: .claude/reader_extras_2026-11-29/grade.md (one-pass extras put new wrong prices on 5 venues
and invented 12 outside-caterer / 6 lodging answers).

Pure functions, no network, no model calls: testable on stored rows.
"""
import threading as _threading

# PyMuPDF (fitz) is not thread-safe, even on separate documents, and a crash takes the whole
# process down. Batch ingest runs several PDFs at once (2026-11-30), so every fitz block in
# extract_core / reader_fixes / reader_r3 holds this one lock. RLock: nested use is fine.
FITZ_LOCK = _threading.RLock()

import io
import json
import os
import re

EXTRAS_SEPARATE_FLAG = "TULLE_READER_EXTRAS_SEPARATE"
QUOTES_FLAG = "TULLE_READER_QUOTES"
IMAGE_WRAP_FLAG = "TULLE_READER_IMAGE_WRAP"
_ON = ("1", "true", "yes", "on")


def _flag(name):
    return os.environ.get(name, "").strip().lower() in _ON


def extras_separate_enabled():
    return _flag(EXTRAS_SEPARATE_FLAG)


def quotes_enabled():
    """RETIRED in round 3 (2026-11-29): asking for quotes inside the pricing prompts changed
    the model's prices, so the pricing prompts are now byte-identical to origin/main whatever
    this variable says. The quote check lives in reader_r3 (TULLE_READER_VERIFY), a separate
    step run after pricing."""
    return False


def image_wrap_enabled():
    return _flag(IMAGE_WRAP_FLAG)


# ── (b) quotes: prompt addition + deterministic check ────────────────────────

PRICE_FIELDS = ("Venue_Fee", "FB_Min", "Per_Person_FB", "Base_Menu_Per_Person",
                "Base_Bar_Per_Person", "Ceremony_Fee")

# Appended AFTER the whole pricing prompt (nothing before it is edited, so every extraction
# instruction and the existing key list are exactly as today). It only asks for one more output
# key per row. It tells the model not to let the quote change any value.
QUOTES_RULE = (
    "\n\nSOURCE QUOTES (an added output field only; every extraction rule above is unchanged and "
    "alone decides which rows and values you return - never change, add or drop a row or a value "
    "because of this section). Each row carries one extra key, \"Price_Quotes\": an object with "
    "one entry for each of these price fields that you filled with a number: Venue_Fee, FB_Min, "
    "Per_Person_FB, Base_Menu_Per_Person, Base_Bar_Per_Person, Ceremony_Fee. Each entry is "
    "{\"quote\":\"<the exact words printed in the PDF that show this price, copied character for "
    "character, the shortest span that contains the dollar amount>\",\"page\":<page number>}. "
    "If you had to calculate the value (for example a per-hour rate times the hours), quote the "
    "words the numbers came from. Leave out the entry for any field that is \"Not listed\"."
)


def add_quotes_rule(prompt):
    """Flag-on pricing prompt = original prompt + QUOTES_RULE (appended, never edited in place)."""
    return prompt + QUOTES_RULE


# A number may touch a unit: "$295pp", "$15pp++", "$300/hr", "45pph", "10%", "1.8k". Letters may
# follow it only when they are one of these units (never "5th", "3rd", "2x4").
_UNIT_AFTER = r"(?:pph|pp|hrs?|ea|pax|pers|ppl)(?![A-Za-z0-9])"
_NUM_RE = re.compile(
    r"(?<![\w.])(\d{1,3}(?:,\d{3})+|\d+)(?:\.(\d+))?\s*([kK](?![A-Za-z]))?"
    r"(?=" + _UNIT_AFTER + r"|(?![A-Za-z0-9]))")


def numbers_in(text):
    """All numbers in a text as floats, normalised: '$1,800' -> 1800, '1.8k' / '1.8K' -> 1800,
    '$300/hr' -> 300. Used for both the quote and the stored value."""
    out = []
    for m in _NUM_RE.finditer(str(text or "")):
        whole = m.group(1).replace(",", "")
        val = float(whole + ("." + m.group(2) if m.group(2) else ""))
        if m.group(3):
            val *= 1000
        out.append(val)
    return out


def _has_number(quote_nums, v):
    return any(abs(q - v) < 0.005 for q in quote_nums)


def check_price_quotes(rows):
    """Deterministic check, in place. For every price field of every pricing row that holds a
    number: the quote the model gave for that field must exist and contain that number.
    A price that fails is replaced with "Not listed" (it is NOT stored as a price) and recorded
    in row["Flagged_Prices"] = [{field, value, quote, page, reason}]. Non-numeric values
    ("Not listed", "Included", "") are not prices and are left alone. Returns the flat list of
    flagged items (each with the row's space/day/month) for the log."""
    flagged_all = []
    for row in rows if isinstance(rows, list) else []:
        if not isinstance(row, dict):
            continue
        pq = row.get("Price_Quotes")
        pq = pq if isinstance(pq, dict) else {}
        flagged = []
        for f in PRICE_FIELDS:
            raw = row.get(f)
            vals = numbers_in(raw)
            if not vals:
                continue
            ent = pq.get(f)
            quote = str(ent.get("quote", "")).strip() if isinstance(ent, dict) else ""
            page = ent.get("page") if isinstance(ent, dict) else None
            if not quote:
                reason = "no source quote"
            else:
                qn = numbers_in(quote)
                missing = [v for v in vals if not _has_number(qn, v)]
                reason = "" if not missing else "number not in its quote: %s" % ", ".join(
                    ("%g" % v) for v in missing)
            if reason:
                flagged.append({"field": f, "value": raw, "quote": quote[:300], "page": page,
                                "reason": reason})
                row[f] = "Not listed"
        if flagged:
            row["Flagged_Prices"] = flagged
            for it in flagged:
                flagged_all.append({**it, "space": row.get("Venue_Space_Name", ""),
                                    "day": row.get("Day_of_Week", ""), "month": row.get("Month", "")})
    return flagged_all


def flagged_to_text(flagged):
    """Short JSON text for the optional Flagged_Prices column on a stored row."""
    return json.dumps(flagged, separators=(",", ":"))[:2000] if flagged else ""


# ── (a) separate extras call ─────────────────────────────────────────────────

EXTRAS_SYSTEM = """You read one wedding-venue PDF and report a few facts that couples ask about. Return ONLY a valid JSON object. No markdown, no explanation.

RULES (they matter more than completeness):
- NEVER invent and NEVER infer. If the PDF does not say it in words, the answer is "unknown" (or blank).
- Every yes/no answer needs a source_quote: the exact words printed in the PDF, copied character for character. The quote must itself STATE the policy. A price, a menu line, a service-charge or tax line, a "sample menu" disclaimer, or a vendor-approval line is NOT a statement of the policy. If you only have such a line, the answer is "unknown".
- Do not add commentary, brackets or your own words inside a quote.

Return this JSON:
{"outside_caterer_allowed":{"value":"unknown","condition":"","source_quote":""},
 "lodging_on_site":{"value":"unknown","rooms":"","source_quote":""},
 "indoor_outdoor":{"setting":"unknown","setting_quote":"","rain_backup":"unknown","rain_quote":""},
 "end_time":"","hours_included":"",
 "deposit":{"amount":"","percent":"","terms":""},
 "price_lines":[{"name":"","low":"","high":"","unit":"","per_person":false,"waived":false}]}

FIELD RULES:
- outside_caterer_allowed.value: "yes" (outside caterers may be used), "no" (the venue's own catering is required), "approved_list_only" (only caterers from the venue's approved or preferred list), or "unknown". condition = short condition if stated (for example a buyout fee).
- lodging_on_site.value: "yes" only when the venue itself has guest rooms, suites or overnight stays on the property; "no" only when the PDF says there are none; otherwise "unknown". A required room block at a nearby hotel is NOT on-site lodging. A bridal suite or getting-ready room is NOT lodging. rooms = number of guest rooms if stated.
- indoor_outdoor.setting: "indoor", "outdoor", "both" or "unknown", from what the PDF says about the ceremony and reception spaces, with setting_quote. rain_backup: "yes", "no" or "unknown" with rain_quote (an indoor or tented rain plan, or a statement that there is none).
- end_time and hours_included: music/event end time and hours of rental included, as written.
- deposit: amount in dollars OR percent, plus payment terms as written.
- price_lines: up to 40 short lines for menu, bar, add-on and package items that show a price. low and high are numbers with no symbol. For a RANGE ("$85-$110 per person") put 85 in low and 110 in high - never a midpoint. For a single price put it in low and leave high blank. unit = "per person", "each", "per hour", "flat". waived = true if the item is stated as complimentary, waived or included at no charge (then low and high are blank). Skip anything without a price or a waiver statement."""

EXTRAS_USER = 'Report the facts for "{name}". Return only the JSON object.'

_YN_VALUES = ("yes", "no", "approved_list_only", "unknown")
_YN_ONLY = ("yes", "no", "unknown")
_SETTINGS = ("indoor", "outdoor", "both", "unknown")
_MAX_STR = 300

# A quote counts as STATING the policy only when it has policy words. A bare price or a
# service-charge line has none, so inference ("food and beverage minimum, so catering is
# in-house") cannot get through. Heuristic: it can also drop a legitimate statement phrased in
# unusual words, which becomes "unknown" (safe side). Recall is UNMEASURED until a held-out run.
_CATERER_POLICY = re.compile(
    r"outside\s+(?:caterer|catering|food|vendor|alcohol)|external\s+(?:caterer|catering|vendor)"
    r"|(?:your|their)\s+own\s+(?:caterer|catering|food)|bring\s+(?:in\s+)?(?:your|a|an)\s+(?:own\s+)?(?:caterer|food)"
    r"|in-?house\s+(?:caterer|catering|kitchen|chef)|exclusive\s+(?:caterer|catering)"
    r"|(?:approved|preferred|authori[sz]ed|recommended|selected)\s+(?:caterer|catering|vendor|list)"
    r"|catering\s+(?:is\s+)?(?:provided|required|exclusive|handled|done)"
    r"|(?:must|required\s+to|may\s+only|can\s+only|only)\s+(?:use|hire|be\s+catered|have)\b.{0,40}(?:caterer|catering|kitchen|our\s+chef)"
    r"|no\s+outside|not\s+(?:allow|permit)\w*\s+(?:outside|external)|all\s+(?:food|catering)\s+(?:is\s+)?(?:provided|prepared)",
    re.I | re.S)
_LODGING_YES = re.compile(
    r"\bovernight|\blodging\b|\bsuites?\b|\bcottages?\b|\bcabins?\b|\bvillas?\b|\bguest\s+rooms?\b|\bsleeps?\s+\d|\bon-?site\s+(?:hotel|lodging|accommodations?|rooms?|suites?)"
    r"|\b\d+\s+(?:[\w-]+\s+){0,2}(?:guest\s+)?(?:rooms|suites|bedrooms)\b|\bbed\s+and\s+breakfast\b|\binn\s+rooms?\b"
    r"|\bhotel\b|\baccommodations?\b|\b\d+[- ]nights?\b|\bnights?\b",
    re.I)
_LODGING_NO = re.compile(
    r"\b(?:do(?:es)?\s+not|don't|doesn't|cannot|can't|no)\s+(?:allow|permit|offer|have|provide|available)?\W*(?:\w+\W+){0,3}"
    r"(?:overnight|lodging|accommodations?|guest\s+rooms?|on-?site\s+(?:lodging|rooms))", re.I)
_ROOM_BLOCK = re.compile(r"room\s+block|block\s+of\s+rooms", re.I)
_SETTING_WORDS = re.compile(
    r"\bindoor|\boutdoor|\binside\b|\boutside\b|\bgarden|\blawn|\bterrace|\bpatio|\bcourtyard|\btent|\bballroom"
    r"|\bpavilion|\bgazebo|\bdeck\b|\brooftop", re.I)
_RAIN_WORDS = re.compile(r"\brain|\binclement|\bweather|\bbackup|\bback-?up|\bplan\s+b\b|\bmoved\s+inside|\btent", re.I)


def _s(v, n=_MAX_STR):
    if isinstance(v, dict):
        v = v.get("value", "")
    return ("" if v is None else str(v)).strip()[:n]


def _num(v):
    if isinstance(v, bool) or v is None:
        return None
    if isinstance(v, (int, float)):
        return v
    t = re.sub(r"[,$\s]", "", str(v))
    try:
        return float(t) if "." in t else int(t)
    except ValueError:
        return None


def _norm_ws(t):
    """Whitespace, hyphen-linebreak, curly-quote and case normalisation for quote matching."""
    t = str(t or "").replace("’", "'").replace("‘", "'").replace("“", '"').replace("”", '"')
    t = t.replace("–", "-").replace("—", "-").replace(" ", " ")
    t = re.sub(r"-\s*\n\s*", "", t)
    return re.sub(r"\s+", " ", t).strip().lower()


def quote_in_text(quote, norm_text):
    """True when the quote (after the same normalisation) is a substring of the PDF text."""
    q = _norm_ws(quote)
    return len(q) >= 8 and q in norm_text


def _yn_checked(obj, policy_re, norm_text, allowed, extra=None, reject_re=None, no_re=None):
    """One yes/no object. Kept only when the quote is in the PDF text AND states the policy.
    Otherwise (or when there is no readable PDF text to check against) it becomes unknown."""
    obj = obj if isinstance(obj, dict) else {}
    v = _s(obj.get("value")).lower()
    if v not in allowed:
        v = "unknown"
    quote = _s(obj.get("source_quote"), 500)
    why = ""
    if v != "unknown":
        if not quote:
            why = "no quote"
        elif not norm_text:
            why = "PDF text not readable, quote cannot be checked"
        elif not quote_in_text(quote, norm_text):
            why = "quote not in PDF text"
        elif reject_re is not None and reject_re.search(quote) and not (no_re and no_re.search(quote)):
            why = "quote is about a room block, not on-site lodging"
        elif not (policy_re.search(quote) or (no_re is not None and no_re.search(quote))):
            why = "quote does not state the policy"
    if why:
        out = {"value": "unknown", "source_quote": "", "dropped": why}
        v = "unknown"
    else:
        out = {"value": v, "source_quote": quote if v != "unknown" else ""}
    if extra == "rooms":
        out["rooms"] = _num(obj.get("rooms")) if v == "yes" else None
    elif extra == "condition":
        out["condition"] = _s(obj.get("condition")) if v != "unknown" else ""
    return out


def validate_extras_v2(raw, pdf_text, caterer_policy=None):
    """Clean the separate-call reply into the stored extra_facts shape. `pdf_text` is the PDF's
    text layer ('' when unreadable: then no yes/no can be verified and all become unknown).
    Returns (facts_or_None, dropped) where dropped lists {field, why} for the log."""
    if not isinstance(raw, dict):
        return None, []
    norm = _norm_ws(pdf_text)
    dropped = []

    oc = _yn_checked(raw.get("outside_caterer_allowed"), caterer_policy or _CATERER_POLICY, norm, _YN_VALUES, "condition")
    _w = oc.pop("dropped", None)
    if _w:
        dropped.append({"field": "outside_caterer_allowed", "why": _w})
    lod = _yn_checked(raw.get("lodging_on_site"), _LODGING_YES, norm, _YN_ONLY, "rooms",
                      reject_re=_ROOM_BLOCK, no_re=_LODGING_NO)
    _w = lod.pop("dropped", None)
    if _w:
        dropped.append({"field": "lodging_on_site", "why": _w})

    io_raw = raw.get("indoor_outdoor") if isinstance(raw.get("indoor_outdoor"), dict) else {}
    setting = _s(io_raw.get("setting")).lower()
    sq = _s(io_raw.get("setting_quote"), 500)
    if setting not in _SETTINGS:
        setting = "unknown"
    if setting != "unknown" and not (sq and norm and quote_in_text(sq, norm) and _SETTING_WORDS.search(sq)):
        dropped.append({"field": "indoor_outdoor.setting", "why": "quote missing, not in PDF text, or not about the space"})
        setting, sq = "unknown", ""
    rain = _s(io_raw.get("rain_backup")).lower()
    rq = _s(io_raw.get("rain_quote"), 500)
    if rain not in _YN_ONLY:
        rain = "unknown"
    if rain != "unknown" and not (rq and norm and quote_in_text(rq, norm) and _RAIN_WORDS.search(rq)):
        dropped.append({"field": "indoor_outdoor.rain_backup", "why": "quote missing, not in PDF text, or not about rain"})
        rain, rq = "unknown", ""
    indoor_outdoor = {"setting": setting, "setting_quote": sq, "rain_backup": rain, "rain_quote": rq}

    dep = raw.get("deposit") if isinstance(raw.get("deposit"), dict) else {}
    pct = _num(dep.get("percent"))
    if pct is not None and not (0 < pct <= 100):
        pct = None
    amt = _num(dep.get("amount"))
    if amt is not None and amt <= 0:
        amt = None

    lines = []
    pl = raw.get("price_lines")
    for it in (pl if isinstance(pl, list) else [])[:40]:
        if not isinstance(it, dict):
            continue
        name = _s(it.get("name"), 120)
        low, high = _num(it.get("low")), _num(it.get("high"))
        waived = it.get("waived")
        waived = (waived.strip().lower() in ("true", "yes", "1")) if isinstance(waived, str) else bool(waived)
        if not name:
            continue
        if waived:
            low = high = None
        elif low is None or low <= 0:
            continue
        elif high is not None and (high <= 0 or high < low):
            dropped.append({"field": "price_lines." + name, "why": "high below low, dropped"})
            continue
        elif high == low:
            high = None
        pp = it.get("per_person")
        pp = (pp.strip().lower() in ("true", "yes", "1")) if isinstance(pp, str) else bool(pp)
        lines.append({"name": name, "low": low, "high": high, "unit": _s(it.get("unit"), 40),
                      "per_person": pp, "waived": waived})

    out = {
        "outside_caterer_allowed": oc, "lodging_on_site": lod, "indoor_outdoor": indoor_outdoor,
        "end_time": _s(raw.get("end_time"), 60), "hours_included": _s(raw.get("hours_included"), 60),
        "deposit": {"amount": amt, "percent": pct, "terms": _s(dep.get("terms"), 400)},
        "price_lines": lines,
    }
    has = (oc["value"] != "unknown" or lod["value"] != "unknown" or setting != "unknown"
           or rain != "unknown" or out["end_time"] or out["hours_included"] or amt is not None
           or pct is not None or out["deposit"]["terms"] or lines)
    return (out if has else None), dropped


# ── (c) image wrap ───────────────────────────────────────────────────────────

_HEIF_BRANDS = (b"heic", b"heix", b"hevc", b"hevx", b"heim", b"heis", b"mif1", b"msf1")
MAX_IMAGE_SIDE = 2400
# Round 3: refusal is by real legibility, not by one short side. A 624x181 strip (P5600) is
# legible; it is upscaled before reading. Only an image with fewer than MIN_IMAGE_PIXELS pixels,
# or a longest side under MIN_IMAGE_LONG_SIDE, is refused.
MIN_IMAGE_LONG_SIDE = 200
MIN_IMAGE_PIXELS = 20000
UPSCALE_TARGET_LONG_SIDE = 1600
MAX_UPSCALE = 4.0


def image_kind(data):
    """'jpeg' / 'png' / 'heic' by magic bytes (never by file extension), else None."""
    if data[:3] == b"\xff\xd8\xff":
        return "jpeg"
    if data[:8] == b"\x89PNG\r\n\x1a\n":
        return "png"
    if data[4:8] == b"ftyp" and data[8:12] in _HEIF_BRANDS:
        return "heic"
    return None


def wrap_images_to_pdf(data):
    """Wrap ONE downloaded image (jpeg/png/heic by magic bytes) into a one-page PDF (page size =
    the image). Returns (pdf_bytes, None) or (None, reason). Unreadable images (corrupt,
    truncated, too small to read, HEIC without the decoder) return a reason and NO bytes: the
    caller records the PDF as failed with that reason, so nothing is ever guessed."""
    kind = image_kind(data)
    if not kind:
        return None, "not an image"
    try:
        from PIL import Image, ImageOps
    except Exception:
        return None, "Pillow is not installed, image cannot be wrapped"
    if kind == "heic":
        try:
            import pillow_heif
            pillow_heif.register_heif_opener()
        except Exception:
            return None, "HEIC image but the HEIC decoder (pillow-heif) is not installed; needs a person"
    try:
        im = Image.open(io.BytesIO(data))
        im.load()                      # forces a full decode: truncated files raise here
        im = ImageOps.exif_transpose(im)
        if im.mode in ("RGBA", "LA", "P"):
            im = im.convert("RGBA")
            bg = Image.new("RGB", im.size, (255, 255, 255))
            bg.paste(im, mask=im.split()[-1])
            im = bg
        elif im.mode != "RGB":
            im = im.convert("RGB")
    except Exception as e:
        return None, "unreadable image (%s: %s)" % (type(e).__name__, str(e)[:120])
    if max(im.size) < MIN_IMAGE_LONG_SIDE or im.size[0] * im.size[1] < MIN_IMAGE_PIXELS:
        return None, "image too small to read (%dx%d)" % im.size
    if max(im.size) < UPSCALE_TARGET_LONG_SIDE:
        # upscale (bicubic/Lanczos, capped) so small print renders at a size the model can read
        f = min(MAX_UPSCALE, UPSCALE_TARGET_LONG_SIDE / float(max(im.size)))
        im = im.resize((max(1, int(im.size[0] * f)), max(1, int(im.size[1] * f))), Image.LANCZOS)
    if max(im.size) > MAX_IMAGE_SIDE:
        s = MAX_IMAGE_SIDE / float(max(im.size))
        im = im.resize((max(1, int(im.size[0] * s)), max(1, int(im.size[1] * s))), Image.LANCZOS)
    buf = io.BytesIO()
    try:
        im.save(buf, "PDF", resolution=150.0)
    except Exception as e:
        return None, "could not write PDF (%s)" % type(e).__name__
    return buf.getvalue(), None
