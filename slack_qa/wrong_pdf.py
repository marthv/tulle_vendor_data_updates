"""The wrong-PDF card (spec 2026-12-27-tulle-bot-data-answers-and-tips, slice 4 step 1). OFF unless FEEDBACK_WRONG_PDF=1.

A couple's "reported an issue" post saying a venue's pricing PDF is for another venue, is not a price sheet, will not open
or is cropped -> the bot takes the venue ID in the post, reads each PDF it has on file for that ID, and posts a card in
the thread: what was reported (by kind only: the couple's words are never repeated), what it checked, and, only when the
file itself supports the report, a proposal to hide that one PDF with the price before and after. No model call.

Never from the report: the venue (only its ID), the choice of file (the file's content decides, or an approver picks) or
any instruction written in it. Approve is offered only when exactly one file fails the check AND the price after hiding
could be worked out. The write is one Xano endpoint, POST /pdf/report_hide (NOT CREATED YET), dry run unless
WRONG_PDF_DRY_RUN=0."""
from __future__ import annotations

import io
import logging
import re
import time

import requests

import config
import dedupe
import drive_ro
import reports
import trends
import xano_search
from cards import esc

log = logging.getLogger("slack_qa.wrong_pdf")
KIND = "pdf_report"
ENDPOINT = "/pdf/report_hide"
ACTION_EDIT, ACTION_PICK = "tb_wp_edit", "tb_wp_pick"
SAID = {"wrong_venue": "the pricing PDF is for a different venue", "not_sheet": "the file is not a price sheet",
        "wont_open": "the PDF will not open", "cropped": "the PDF is cropped or cut off"}
PROPOSES = {"wrong_venue": "other", "wont_open": "broken"}          # "not a price sheet" is never proposed, only picked   # verdict that supports each report
_DOC = r"(?:pdf|price|prices|pricing|sheet|guide|document|file|brochure|packet)"
_OTHER = r"(?:wrong|different|another|other)\s+(?:golf\s+)?"
_NOT = r"(?:\bnot|n['’]t)\s+(?:for\s+)?(?:the\s+|a\s+)?(?:right|correct)\s+"
RULES = (   # first match wins
    ("wrong_venue", _NOT + r"(?:venue|pdf|file|sheet|guide|document)|"
                    rf"\b{_DOC}\b[^.]{{0,60}}\b{_OTHER}(?:venue|location|business|company|place)\b|"
                    rf"\b{_OTHER}venue['’]?s?\s+{_DOC}\b|^\W*(?:this is (?:the |a )?)?{_OTHER}venue\W*$|"
                    r"not\s+(?:a|the)\s+pdf\s+for|isn['’]?t\s+a\s+pdf\s+for|is\s+(?:actually\s+)?the\s+pdf\s+for|"
                    r"(?:sheet|pdf|guide|document)\s+(?:listed\s+here\s+)?is\s+(?:not\s+)?for\s+(?!20\d\d)|"
                    r"\bwrong\s+(?:pdf|file|sheet)\b|"
                    r"\b(?:doc|pdf|sheet|document)\b[^.]{0,120}\bbut\s+the\s+(?:venue|listing)\s+listed\b"),
    ("says_right", r"\bpdf\s+is\s+(?:actually\s+)?(?:the\s+)?(?:right|correct|fine)\b|\b(?:right|correct)\s+(?:venue|pdf)\b"),
    ("not_sheet", r"not\s+(?:a|an|the)\s+(?:price|pricing)\s*(?:sheet|list|guide|pdf|document)|isn['’]?t\s+(?:a\s+)?pric|"
                  r"\b(?:this|it)(?:\s+is|['’]s)\s+not\s+(?:even\s+)?pricing\b(?!\s+for)"),
    ("cropped", rf"\b{_DOC}\b[^.]{{0,40}}(?:cropped|cut\s+off)|^\W*(?:it(?:['’]s| is)\s+)?(?:cropped|cut off)"),
    ("wont_open", r"(?:pdf|file|link|document|guide|sheet)[^.]{0,40}(?:blank|won['’]?t\s+open|will\s+not\s+open|not\s+opening|"
                  r"doesn['’]?t\s+(?:open|work|load)|didn['’]?t\s+open|is\s+(?:dead|broken)|black\s+screen)|\b404\b|"
                  r"(?:won['’]?t|can['’]?t|cannot|doesn['’]?t)\s+(?:open|load)\s+(?:the\s+)?(?:pdf|file)|"
                  r"\b(?:pdf|file|document|doc|sheet|guide|link)\s+(?:is\s+)?(?:not\s+(?:visible|available|viewable|loading)|unavailable)\b|"
                  r"\bno\s+preview\s+available\b|\berror\s+(?:in\s+|while\s+|when\s+)?(?:viewing|opening|loading)\b|"
                  r"\bblank\s+(?:pdf|page|file|document)\b"),
)
# words that don't say WHICH venue
GENERIC = set("""the a an at of and on in by venue venues estate estates farm farms barn barns house hall halls manor club
country golf resort hotel inn lodge gardens garden vineyard vineyards winery events event center centre wedding weddings
collection ranch room rooms park lake view""".split())
ADDR_ST = re.compile(r"\b([A-Z][A-Za-z.'’ -]{2,30}?),\s*([A-Z]{2})\s+\d{5}\b")
STREET = re.compile(r"\b(\d{1,6})\s+([A-Za-z]{3,})")
DOMAIN = re.compile(r"(?:https?://|www\.)([a-z0-9-]+(?:\.[a-z0-9-]+)+)|@([a-z0-9-]+(?:\.[a-z0-9-]+)+)|"
                    r"\b([a-z0-9-]{3,}\.(?:com|net|org|co|us|biz|events|info|example))\b", re.I)
MONEY = re.compile(r"\$\s?\d")
FREE_MAIL = {"gmail.com", "yahoo.com", "outlook.com", "hotmail.com", "icloud.com", "aol.com"}
PLATFORMS = ("honeybook.", "google.", "instagram.", "facebook.", "theknot.", "weddingwire.", "youtube.", "pinterest.",
             "tiktok.", "dubsado.", "canva.", "zola.", "squarespace.", "wix.", "apple.", "dropbox.")
PARENT_CO = re.compile(r"\b(?:hospitality\s+(?:group|company|management|partners)|management\s+(?:group|company)|"
                       r"corporate\s+(?:office|headquarters)|headquarters|head\s+office|(?:estate|hotel|venue)s?\s+collection|"
                       r"collection\s+of\s+(?:venues|properties|estates)|family\s+of\s+(?:venues|brands)|"
                       r"our\s+(?:other\s+)?(?:venues|properties))\b", re.I)
TYPE_WORDS = {"mansion", "ballroom", "chateau", "castle", "pavilion", "loft", "studio", "restaurant", "banquets",
              "banquet", "station", "plantation", "cottage", "terrace"}     # shared by many venues: no proof of which one
KIND_WORDS = {"restaurant", "banquets", "banquet"}          # a place trades under its name without these
# any way an amount gets written; one hit and a file is never called "not a price sheet"
ANY_MONEY = re.compile(r"[$€£¥]\s?\d|\d[\d,.]*\s?(?:€|usd\b|dollars?\b|euros?\b|gbp\b|\+\+)|\b(?:usd|eur|gbp)\s?\d|"
                       r"\b\d{1,3}(?:,\d{3})+\b|\bper\s+(?:person|guest|head)\b|"
                       r"\b(?:saturday|friday|sunday|rental|fee|rate|price|package|minimum)\b[^\n\d]{0,20}\d{3,}", re.I)
# words a price sheet ends lines with; a line ending in the front half of one was cut (see cut_off)
SHEET_WORDS = """service services selection package packages premium celebration information entertainment inclusive
coordinator reception ceremony gratuity beverage cocktail requirements required additional availability consumption
personalized complimentary decorations photography seating catering minimum cancellation deposit""".split()
WHOLE_WORDS = set("""serv pack cock cent enter entertain inform bever select recept cater coord prem addit requ require
decor photo seat posit mini available include inclusive avail person perso celebrate decorate personal complim""".split()) - {"perso"}
STATES = {"AL": "alabama", "AK": "alaska", "AZ": "arizona", "AR": "arkansas", "CA": "california", "CO": "colorado",
          "CT": "connecticut", "DE": "delaware", "FL": "florida", "GA": "georgia", "HI": "hawaii", "ID": "idaho",
          "IL": "illinois", "IN": "indiana", "IA": "iowa", "KS": "kansas", "KY": "kentucky", "LA": "louisiana",
          "ME": "maine", "MD": "maryland", "MA": "massachusetts", "MI": "michigan", "MN": "minnesota",
          "MS": "mississippi", "MO": "missouri", "MT": "montana", "NE": "nebraska", "NV": "nevada", "NH": "new hampshire",
          "NJ": "new jersey", "NM": "new mexico", "NY": "new york", "NC": "north carolina", "ND": "north dakota",
          "OH": "ohio", "OK": "oklahoma", "OR": "oregon", "PA": "pennsylvania", "RI": "rhode island",
          "SC": "south carolina", "SD": "south dakota", "TN": "tennessee", "TX": "texas", "UT": "utah", "VT": "vermont",
          "VA": "virginia", "WA": "washington", "WV": "west virginia", "WI": "wisconsin", "WY": "wyoming",
          "DC": "district of columbia"}


# --- the report --------------------------------------------------------------------------------------------------
def parse(text: str) -> dict | None:
    """{"kind", "vid", "name", "details"} for a form report about a PDF, else None. "details" never leaves this module."""
    m = trends.ISSUE.search(text or "")
    if not m:
        return None
    details = " ".join(m.group("details").split())
    kind = next((k for k, rx in RULES if re.search(rx, details, re.I)), None)
    if not kind:
        return None
    return {"kind": kind, "vid": m.group("vid").upper(), "name": m.group("vendor").strip(), "details": details}


def couple_report(ev: dict, text: str) -> bool:
    """The form posts by webhook. A message a person typed, or one from a team or test account, is not a couple report."""
    if ev.get("user") or not (ev.get("bot_id") or ev.get("subtype") == "bot_message"):
        return False
    em, uid = trends.EMAIL.search(text), trends.USER_ID.search(text)
    return not reports.is_internal(int(uid.group(1)) if uid else None, em.group(0) if em else "")


# --- the file ----------------------------------------------------------------------------------------------------
def file_text(row: dict) -> dict:
    """{"state": "text", "text", "pages"} | {"state": "broken"} (Drive says trashed, or a PDF that does not parse) |
    {"state": "not_pdf"} (a picture or document: not judged) | {"state": "none"} (we could not look: no credential, no
    access, too big). Read-only; nothing is kept."""
    d = drive_ro.get()
    fid = str(row.get("drive_file_id") or "").strip() or drive_ro.file_id(row.get("PDF_Link"))
    if not d or not fid:
        return {"state": "none"}
    mime = ""
    try:
        meta = d.meta(fid)
        if meta.get("trashed"):
            return {"state": "broken"}
        mime = str(meta.get("mimeType") or "")
        if mime != "application/pdf":
            return {"state": "not_pdf"}
        text, pages = d.text(fid, time.time() + 40)
        return {"state": "text", "text": text, "pages": pages, "size": int(meta.get("size") or 0)}
    except Exception as e:  # noqa: BLE001
        # only a parse failure says the FILE is bad; an HTTP or timeout error may be our own access
        bad = mime == "application/pdf" and type(e).__name__ in ("PdfReadError", "PdfStreamError", "EmptyFileError")
        return {"state": "broken" if bad else "none"}


def _words(s: str) -> list[str]:
    return dedupe.norm(s).split()


def _state_of(listing: dict) -> str:
    st = str(listing.get("State") or "").strip()
    return STATES.get(st.upper(), st.lower())


def _domain(s: str) -> str:
    d = re.sub(r"^(?:https?://)?(?:www\.)?", "", str(s or "").strip().lower()).split("/")[0]
    return d if "." in d else ""


def held_elsewhere(listing: dict, pages: list[str], others: list[dict]) -> str:
    """A line naming the OTHER venue we hold that this file belongs to, or "". Page 1 must carry that venue's whole name
    AND its street with ZIP: a name or an address alone may only be a mention (a sister venue, a space, a place to stay)."""
    page1 = f" {' '.join(_words(pages[0]))} "
    for o in others:
        if o.get("Vendor_ID") == listing.get("Vendor_ID") or "venue" not in str(o.get("Category") or "").lower():
            continue
        words = _words(o.get("Name"))
        at = STREET.search(str(o.get("Address") or ""))
        zip_ = re.search(r"\b\d{5}\b(?=[^\d]*$)", str(o.get("Address") or ""))
        if not (at and zip_ and len(words) > 1 and set(words) - GENERIC and page1.startswith(f" {' '.join(words)} ")):
            continue
        street_rx = rf"\b{at.group(1)}\s+{at.group(2)}"
        if re.search(street_rx, pages[0], re.I) and zip_.group(0) in pages[0]:
            return (f"page 1 has the name and street address of another venue we list: {esc(o.get('Name'))} "
                    f"({esc(o.get('Vendor_ID'))})")
    return ""


def cut_off(text: str) -> int:
    """Lines that end part-way through a common word ("WINE SELECTIO", "PREMIU"): what a cropped page leaves."""
    n = 0
    for line in text.split("\n"):
        m = re.search(r"(?:^|\s)([A-Za-z]{4,})$", line.rstrip())
        w = m.group(1).lower() if m else ""
        if w and w not in WHOLE_WORDS and w not in SHEET_WORDS and any(
                v.startswith(w) and v[len(w):] not in ("s", "es", "d", "ed", "ing", "al", "er") for v in SHEET_WORDS):
            n += 1
    return n


def venue_words(name: str) -> set:
    """The words that say which venue. In "X by Y" that is X: Y is who runs it, and prints on their other venues too."""
    head = re.split(r"\s+by\s+", str(name or ""), flags=re.I)[0]
    for s in (head, name):
        core = {w for w in _words(s) if w not in GENERIC and len(w) > 2}
        if core:
            return core
    return set(_words(name))


def is_stub(got: dict) -> bool:
    """A file too small to hold a price sheet, with next to no text and no amount in what text there is."""
    return got["state"] == "text" and 0 < int(got.get("size") or 0) < 10_000 and len(got["text"].strip()) < 80 \
        and not ANY_MONEY.search(got["text"])


def pictures(got: dict) -> bool:
    return got["state"] == "text" and not got["text"].strip() and int(got.get("size") or 0) >= 10_000


def another_identity(listing: dict, text: str) -> str:
    """A line naming the other address or web domain the file carries, or "". Only asked when the file has none of this
    venue's name words, street or domain; it never earns an Approve."""
    if PARENT_CO.search(text):              # a group's own sheet prints its office and its site, and may still be ours
        return ""
    address = str(listing.get("Address") or "")
    my_zip = re.findall(r"\b\d{5}\b", address)[-1:]
    if my_zip and my_zip[0] not in text:
        for m in re.finditer(r"\b([A-Z]{2})\s+(\d{5})\b", text):
            if m.group(1) in STATES and m.group(2) != my_zip[0] and STREET.search(text[max(0, m.start() - 80):m.start()]):
                return f"it prints another street address ({m.group(1)} {m.group(2)}), not this listing's"
    mine = _domain(listing.get("Website"))
    core = venue_words(listing.get("Name"))
    for a, b, c in DOMAIN.findall(text):
        d = (a or b or c).lower().removeprefix("www.")
        if mine and d not in FREE_MAIL and not any(p in d for p in PLATFORMS) and not d.endswith(mine) \
                and not any(w in d for w in core | set(re.findall(r"[a-z]{4,}", mine.split(".")[0]))):
            return f"it prints another web or email domain ({esc(d)}), not this venue's ({esc(mine)})"
    return ""


def check(listing: dict, got: dict, printed: list[str], others: list[dict] = ()) -> dict:
    """{"verdict": match | other | not_sheet | broken | unsure, "saw": [lines for the card]}. `printed` = the venue names
    our earlier price reading stored for this file (used to support "match" only, never to hide on)."""
    name = str(listing.get("Name") or "")
    core = [w for w in _words(name) if w not in GENERIC and len(w) > 2] or _words(name)
    if got["state"] == "broken":
        return {"verdict": "broken", "saw": ["the stored file did not open for me (missing, or not a readable PDF)"]}
    if got["state"] == "not_pdf":
        return {"verdict": "unsure", "saw": ["the stored file is not a PDF (a picture or a document), so I can't judge it"]}
    if got["state"] != "text" or len(got["text"].strip()) < 80:
        saw = ["I could not read the file's text" if got["state"] != "text" else "the file has almost no readable text"]
        stub = is_stub(got)
        if stub:
            saw = [f"the whole file is {max(1, round(got['size'] / 1024))} KB, I can read almost no text in it and no "
                   "prices: an empty placeholder, so the venue needs a real file"]
        elif pictures(got):
            saw = ["I can't read any text in it (likely pictures of pages)"]
        if got["state"] == "text" and printed and any(set(core) <= set(_words(p)) for p in printed):
            return {"verdict": "match", "saw": saw + ["our earlier price reading of it has this venue's name"], "stub": stub}
        return {"verdict": "unsure", "saw": saw, "stub": stub}
    pages = got["text"].split("\f")
    words = set(_words(got["text"]))
    at = lambda rx: next((i + 1 for i, p in enumerate(pages) if re.search(rx, p, re.I)), None)
    full = bool(core) and set(core) <= words
    part = [w for w in core if w in words and len(w) > 3]
    street = STREET.search(str(listing.get("Address") or ""))
    on_street = bool(street) and bool(re.search(rf"\b{street.group(1)}\s+{street.group(2)}", got["text"], re.I))
    mine = _domain(listing.get("Website"))
    theirs = {(a or b or c).lower().removeprefix("www.") for a, b, c in DOMAIN.findall(got["text"])} - FREE_MAIL
    on_domain = bool(mine) and any(t == mine or t.endswith("." + mine) for t in theirs)
    places = [(" ".join(c.split()[-2:]), s)          # two words at most: never a line that could hold a name
               for c, s in ADDR_ST.findall(got["text"]) if s in STATES]
    my_state = _state_of(listing)
    elsewhere = bool(places) and bool(my_state) and all(STATES[s] != my_state for _c, s in places)
    where = ""
    if places:
        c, s = places[0]
        place_rx = rf",\s*{s}\s+[0-9]{{5}}"
        where = f"an address in {esc(c[-30:])}, {s} (page {at(place_rx) or 1})"
    saw = []
    money = bool(MONEY.search(got["text"]))
    if full:
        word = max(core, key=len)
        saw.append(f"page {at(re.escape(word)) or 1} has this venue's name ({esc(name)})")
    elif part:
        saw.append(f"page {at(re.escape(part[0])) or 1} has “{esc(part[0])}” from this venue's name")
    if on_street:
        saw.append("it prints this listing's street address")
    if on_domain:
        saw.append(f"it prints this venue's web domain ({esc(mine)})")
    if where:
        saw.append(("it prints " if not elsewhere else "it prints only ") + where)
    saw.append("it has prices ($ amounts)" if money else "I found no $ amounts in it")
    other = "" if on_street or on_domain else held_elsewhere(listing, pages, others)
    plain = lambda s: re.findall(r"[a-z0-9]+", str(s).lower())            # dedupe.norm drops "the", which matters here
    short = " ".join(w for w in plain(name) if w not in KIND_WORDS)
    trades = short != " ".join(plain(name)) and len(short.split()) > 1 and not elsewhere \
        and bool(set(short.split()) - GENERIC - TYPE_WORDS) \
        and f" {short} " in f" {' '.join(plain(got['text']))} "
    squashed = re.sub(r"[^a-z0-9]", "", got["text"].lower())
    which = venue_words(name) - TYPE_WORDS or venue_words(name)
    named_at_all = which & words or any(len(w) > 4 and w in squashed for w in which)
    foreign = "" if on_street or on_domain or named_at_all else another_identity(listing, got["text"])
    if on_street or on_domain:
        verdict = "match"
    elif other and not set(core) & words:              # not one distinguishing word of this venue's name in the file
        saw.append(other)
        verdict = "other"
    elif full and not elsewhere:
        verdict = "match"
    elif trades:
        saw.append(f"it prints the venue's short name (“{esc(short)}”)")
        verdict = "match"
    elif foreign:
        saw.append(foreign)
        verdict = "likely_other"
    else:
        # the name being absent, one shared word, or an address in another state proves nothing on its own
        verdict = "unsure"
    if not full:
        saw.insert(0, "I could not find this venue's name in the file")
    return {"verdict": verdict, "saw": saw, "money": money, "named": full}


def check_for(kind: str, listing: dict, got: dict, printed: list[str], others: list[dict] = ()) -> dict:
    c = check(listing, got, printed, others)
    if kind == "not_sheet" and c["verdict"] != "broken":
        c = dict(c, verdict="unsure")          # no "$" proves nothing ("6,500 USD"); a person decides through Edit
    text = got.get("text", "") if got["state"] == "text" else ""
    if kind == "not_sheet" and text.strip() and len(text) < 2500 and not ANY_MONEY.search(text):
        c = dict(c, short_note=True, saw=c["saw"] + [f"it is {len(text.strip())} characters of text with no amount of any "
                                                     "kind: likely not a price sheet"])
    if kind == "wont_open":
        # "opens" is only ever said about text this bot read itself; an earlier price reading proves nothing about today
        if got["state"] == "none":
            c = {"verdict": "unsure", "unread": True, "saw": ["I could not open it, so I can't tell"]}
        elif got["state"] == "not_pdf":
            c = dict(c, not_pdf=True)
        elif got["state"] == "text" and pictures(got):
            c = {"verdict": "unsure", "pictures": True, "saw": ["I can't read any text in it (likely pictures of pages)"]}
        elif got["state"] == "text" and len(text.strip()) < 80:
            c = {"verdict": "unsure", "stub": c.get("stub"), "saw": [s for s in c["saw"] if "empty placeholder" in s]
                 or [f"it opens, but shows only {len(text.strip())} characters of text" if text.strip()
                     else "I got no text from it, so I can't tell"]}
        elif got["state"] == "text":
            c = {"verdict": "match", "saw": [f"it opens for me ({got.get('pages', '?')} pages, text readable)"]}
    if kind == "cropped":
        n = cut_off(text)
        if n >= 3:                            # 605 real price PDFs on disk, 2026-12-29: none had more than one such line
            c = dict(c, verdict="unsure", cut=True,
                     saw=c["saw"] + [f"{n} lines stop part-way through a word: the text is cut off"])
        else:
            c = dict(c, verdict="unsure", saw=c["saw"] + ["I can't see cropping: someone has to look at the pages"])
    if got["state"] == "text" and str(got.get("text") or "").strip():
        c["has_text"] = True
    return c


# --- what couples see --------------------------------------------------------------------------------------------
def page_price(xano, vid: str, row_id: int) -> dict:
    """{"now", "after"} as the venue page words them, from the live pricing code run offline (price_impact), or {"cant"}."""
    import price_impact as pi
    try:
        reader = pi.Reader(xano, time.monotonic() + 45)
        code = pi.live_code(reader)
        T = {t: reader.rows(t, [vid]) for t in (10, 11, 36, 37, 62)}
        vend = next(r for r in T[11] if r.get("Vendor_ID") == vid)
        cat = str(vend.get("Category") or "")
        if "venue" not in cat.lower():
            return {"not_venue": True}
        if pi.FN_HIDDEN not in code or not all(code[f]["pin_ok"] for f in (pi.FN_SPACES, pi.FN_PANEL, pi.FN_HIDDEN)):
            return {"cant": "a live pricing function changed since my check was written"}
        merged = [r["Vendor_ID"] for r in reader.merged_into([vid])]
        old10 = reader.rows(10, merged) if merged else []
        run = pi.engine(code[pi.FN_SPACES]["code"], code[pi.FN_PANEL]["code"])
        states = {"__NATIONAL__"} | set([str(t) for t in (vend.get("flt_states") or [])
                                         if t and not str(t).startswith("country:")][:1])
        states |= {str(x) for r in T[62] for x in [y for y in (r.get("state_tokens") or []) if y][:1]}
        bm = reader.rows(63, states)
        rows_now = sorted(T[62], key=lambda r: r.get("sort_rank") or 0)
        now = pi.describe(pi.sim_panel(run, vid, rows_now, cat, bm))
        pdfs = [dict(p, Show_PDF=False) if p.get("id") == row_id else p for p in T[10]]
        ids = [r.get("PDF_ID") for t in (36, 37) for r in T[t]]
        hidden = pi.hidden_pdf_ids({vid, *merged}, ids, pdfs + old10)
        rows_after = pi.sim_spaces(run, vid, T[36], T[37], pdfs, vend, hidden)
        after = pi.describe(pi.sim_panel(run, vid, rows_after, cat, bm))
        return {"now": now["text"], "after": after["text"]}
    except Exception as e:  # noqa: BLE001 - "can't tell" blocks Approve; it is never guessed
        log.warning("price after hiding not worked out: %s", type(e).__name__)
        return {"cant": "the price couples see after hiding could not be worked out"}


def price_rows(xano, vid: str) -> list[dict]:
    return (xano_search.search(xano, 36, "VENDOR_ID", [vid]) + xano_search.search(xano, 37, "Vendor_ID", [vid]))


def pdf_rows(xano, vid: str) -> list[dict]:
    return xano_search.search(xano, 10, "Vendor_ID", [vid])


def shown(rows: list[dict]) -> list[dict]:
    return [r for r in rows if r.get("Show_PDF") is not False]


def effect(xano, vid: str, row: dict, rows: list[dict]) -> dict:
    """Before and after for hiding this one row."""
    visible = shown(rows)
    priced = price_rows(xano, vid)
    hidden = {r.get("PDF_ID") for r in rows if r.get("Show_PDF") is False}
    now = [r for r in priced if r.get("PDF_ID") not in hidden]
    after = [r for r in now if r.get("PDF_ID") != row.get("PDF_ID")]
    return {"pdfs_now": len(visible), "pdfs_after": len(visible) - 1, "prices_now": len(now), "prices_after": len(after),
            "page": page_price(xano, vid, row["id"])}


def effect_lines(e: dict) -> list[str]:
    page = e["page"]
    out = [f"*Before:* {e['pdfs_now']} PDF(s) shown, {e['prices_now']} price line(s) read from PDFs"
           + (f", venue page says {esc(page['now'])}" if page.get("now") else ""),
           f"*After:* {e['pdfs_after']} PDF(s) shown, {e['prices_after']} price line(s) read from PDFs"
           + (f", venue page says {esc(page['after'])}" if page.get("after") else "")]
    if page.get("cant"):
        out.append(f"*Price on the venue page after:* not checked ({esc(page['cant'])}).")
    if page.get("not_venue"):
        out.append("Not a venue, so there is no venue-page price to work out.")
    if page.get("after") == "no price shown":
        out.append(":rotating_light: The venue page would show NO price after this.")
    if e["pdfs_after"] == 0:
        out.append(":warning: This is the only PDF shown for this venue.")
    if e["prices_after"] == 0:
        out.append(":warning: No price read from a PDF would be left. Also needed: put the right PDF in the re-read "
                   "queue (find one and read it). This card does not do that.")
    return out


def approvable(e: dict) -> bool:
    return not e["page"].get("cant")


def label(r: dict) -> str:
    link = str(r.get("PDF_Link") or "").strip()
    text = esc(r.get("PDF_ID") or "PDF")
    link_ok = re.fullmatch(r"https?://[^\s<>|]+", link)
    bits = " · ".join(esc(x) for x in (r.get("Current_Assignment"), r.get("Year_of_Pricing")) if x)
    return (f"<{link}|{text}>" if link_ok else text) + (f" ({bits})" if bits else "")


def build_card(listing: dict, kind: str, row: dict | None, checks: list[dict], e: dict | None, extra: list[str],
               picked: bool = False) -> dict:
    """The proposal. checks = [{"row", "verdict", "saw"}]."""
    vid, name = str(listing.get("Vendor_ID")), str(listing.get("Name") or "")
    seen = [f"• {label(c['row'])}: " + "; ".join(c["saw"]) for c in checks[:6]] or ["• no PDF is shown on this venue"]
    mine = next((c for c in checks if row and c["row"]["id"] == row["id"]), None)
    verdict = mine["verdict"] if mine else ""
    no_approve, confirm, lines = True, "", []
    if row and e:
        lines = [f"*Proposal:* hide {label(row)} from {esc(name)} ({vid}). The file is not deleted."] + effect_lines(e)
        supports = verdict == PROPOSES.get(kind)
        no_approve = not approvable(e) or not (supports or picked)
        if picked and not supports:
            confirm = ("My check could not prove this is another venue's file. Hide it?" if verdict == "likely_other"
                       else "My check of this file did not support the report. Hide it anyway?")
        elif e["pdfs_after"] == 0 or e["prices_after"] == 0:
            confirm = "This takes the only PDF, or the only price read from a PDF, off this venue. Hide it?"
        conf = "your choice, not the bot's" if picked and not supports else \
            ("likely (the file's own text supports the report)" if supports else "cannot tell")
        lines.append(f"*Confidence:* {conf}")
    elif checks and all(c["verdict"] == "match" for c in checks):
        lines = ["*Proposal:* no change. " + ("The file(s) open and read for me, so the file is not the fault; the app may "
                 "have failed to show it." if kind == "wont_open" else
                 "I found a match: the file(s) fit this venue, so the report looks wrong."),
                 "*Confidence:* likely. Use Edit if you have looked and want to hide one anyway."]
    elif any(c["verdict"] == "likely_other" for c in checks):
        odd = ", ".join(label(c["row"]) for c in checks if c["verdict"] == "likely_other")
        lines = [f"*Proposal:* none yet. This may be the wrong file, or a caterer's or parent company's sheet: {odd}. It "
                 "has none of this venue's name and carries another address or domain. There is no Approve: open it, and "
                 "use Edit to hide it if it is not this venue's.", "*Confidence:* cannot tell"]
    elif any(c.get("cut") for c in checks):
        lines = ["*Proposal:* no hide. The text is cut off mid-word, so the file is likely cropped and the venue needs a "
                 "fresh copy. This card does not add it to any list.", "*Confidence:* likely"]
    elif any(c.get("stub") for c in checks):
        lines = ["*Proposal:* this file is an empty placeholder, so the venue needs a real one. There is no Approve: open "
                 "it, and use Edit to hide it.", "*Confidence:* likely"]
    elif any(c.get("short_note") for c in checks):
        lines = ["*Proposal:* this looks like a message, not a price sheet. There is no Approve: open it, and use Edit to "
                 "hide it.", "*Confidence:* likely"]
    else:
        why = ("I can't tell whether it is cropped." if kind == "cropped" else
               _why_shut(checks) if kind == "wont_open" else
               "I can't tell from the file whether it is a price sheet." if kind == "not_sheet" else
               "I could not find this venue's name in the file; I can't tell whether it is the wrong file."
               if any(c.get("named") is False for c in checks) else "I can't tell whether it is the wrong file.")
        lines = [f"*Proposal:* none. {why} Open it and use Edit to choose a PDF to hide, or close with no change.",
                 "*Confidence:* cannot tell"]
        if len(checks) > 1:
            lines[0] += " I have not picked which file is meant."
    head = f"*Wrong PDF report* · {esc(name)} ({vid})\nA couple reports that {SAID[kind]} (unverified)."
    plain = {"headline": head, "why": "*What I checked*\n" + "\n".join(seen + extra), "happens": "\n".join(lines)}
    return {"title": f"{esc(name)} ({vid}): {SAID[kind]}"[:140], "what": head, "why": plain["why"],
            "next_steps": plain["happens"], "plain": plain,
            "payload": {"vendor_id": vid, "name": name, "report": kind, "verdict": verdict,
                        "pdf_id": str(row.get("PDF_ID")) if row else None, "pdf_row_id": row["id"] if row else None,
                        "pdf_link": str(row.get("PDF_Link") or "") if row else "",
                        "no_approve": no_approve, "confirm": confirm, "effect": e, "picked": picked,
                        "checks": [{"row_id": c["row"]["id"], "verdict": c["verdict"], "saw": c["saw"], "named": c.get("named")}
                                   for c in checks]}}


def _why_shut(checks: list[dict]) -> str:
    """The "will not open" card when it can neither say the file opens nor propose anything."""
    if any(c.get("unread") for c in checks):
        return "I could not open " + ("it" if len(checks) == 1 else "every file") + ", so I can't tell."
    if any(c.get("pictures") for c in checks):
        return "It is likely pictures of pages: I can't read text in it, so I can't tell whether it opens properly."
    if any(c.get("not_pdf") for c in checks):
        return "It is not a PDF, so I can't tell whether it opens."
    if any(c.get("has_text") for c in checks):           # "opens" only when this bot got text out of some file
        return "It opens but is almost empty; open it and look."
    return ("The file did not open" if len(checks) == 1 else "The files did not open") + " for me; open and look."


# --- from the post to the card -----------------------------------------------------------------------------------
def handle(watcher, ev: dict, text: str) -> str | None:
    """None = not ours (the usual path runs). Otherwise handled."""
    req = parse(text)
    if not req:
        return None
    if not couple_report(ev, text):
        # an internal tester's form post makes nothing at all; a typed team message keeps the usual path
        return None if ev.get("user") else "feedback:wrong-pdf:team-or-test"
    store, vid, today = watcher.store, req["vid"], time.strftime("%Y-%m-%d", time.gmtime())
    seen = f"fb_seen:fb:{ev['channel']}:{ev['ts']}"
    if store.meta(seen):
        return "feedback:already-proposed"
    log_key = f"wpdf_reports:{vid}"
    earlier = list(store.meta(log_key) or [])
    mine = [p for p in store.all() if p.get("kind") == KIND and (p.get("payload") or {}).get("vendor_id") == vid
            and p.get("status") == "pending"]
    if req["kind"] == "says_right":
        store.set_meta(log_key, (earlier + [{"kind": "says_right", "day": today}])[-20:])
        if not mine:
            return None
        for p in mine:
            dispute(watcher, p)
        store.set_meta(seen, today)
        return "feedback:wrong-pdf:disputed"
    if watcher._used_today(today) >= config.feedback_daily_cap():
        return "feedback:daily-cap"
    hits = watcher.directory.resolve(vid)
    if len(hits) != 1:
        return ask(watcher, ev, today, f"The report names {vid}, which I can't find as one listing (merged or removed?). "
                                       "Which listing is it?")
    listing = hits[0]
    if req["name"].lower() in ("undefined", "null"):             # the form sometimes sends no name
        req["name"] = ""
    a, b = set(_words(listing.get("Name"))) - GENERIC, set(_words(req["name"])) - GENERIC
    if a and b and not a & b:
        return ask(watcher, ev, today, f"The report's venue name does not match {vid} "
                                       f"({esc(listing.get('Name'))}), so I have not picked a venue or a file. "
                                       "Which listing is meant?")
    said, own = dedupe.norm(req["name"]), dedupe.norm(listing.get("Name"))
    twin = next((r for r in watcher.directory.rows() if said and said != own and dedupe.norm(r.get("Name")) == said), None)
    if twin:
        return ask(watcher, ev, today, f"The report gives {vid} ({esc(listing.get('Name'))}) but the name of another "
                                       f"listing, {esc(twin.get('Vendor_ID'))} ({esc(twin.get('Name'))}). Which one is meant?")
    try:
        rows = pdf_rows(watcher.xano, vid)
        visible = shown(rows)
        priced = price_rows(watcher.xano, vid)
    except Exception as e:  # noqa: BLE001 - no read = no card; say so
        log.warning("wrong-pdf read failed: %s", type(e).__name__)
        return ask(watcher, ev, today, f"I could not read the PDFs for {vid} just now, so nothing is proposed.")
    if not visible:
        return ask(watcher, ev, today, f"No PDF is shown on {vid} now, so there is nothing to hide.")
    named = [r for r in visible if str(r.get("PDF_ID") or "") and re.search(
        rf"(?<![\w-]){re.escape(str(r['PDF_ID']))}(?![\w-])", req["details"])
        or drive_ro.file_id(r.get("PDF_Link")) and drive_ro.file_id(r.get("PDF_Link")) in req["details"]]
    others_held = watcher.directory.rows()
    checks = []
    for r in (named or visible)[:6]:
        printed = [str(x.get("VENUE_NAME") or x.get("Venue_Name") or "") for x in priced if x.get("PDF_ID") == r.get("PDF_ID")]
        checks.append(dict(check_for(req["kind"], listing, file_text(r), [p for p in printed if p], others_held), row=r))
    failing = [c for c in checks if c["verdict"] == PROPOSES.get(req["kind"])]
    row = None
    if len(failing) == 1 and len(named or visible) <= 6:
        row = failing[0]["row"]
    extra = []
    if row:
        others = sorted({str(x.get("Vendor_ID")) for x in xano_search.search(watcher.xano, 10, "PDF_ID",
                                                                             [row.get("PDF_ID")])} - {vid})
        if others:
            extra.append(f"• The same PDF id is also on {', '.join(esc(o) for o in others)}; only {vid}'s copy would change.")
    e = effect(watcher.xano, vid, row, rows) if row else None
    disputed = any(x.get("kind") == "says_right" for x in earlier)
    pr = build_card(listing, req["kind"], row, checks, e, extra)
    if disputed:
        pr = _with_dispute(pr)
    key = f"wpdf:{vid}:{row['id'] if row else 'ask'}"
    p = store.create(KIND, pr["title"], pr["what"], pr["why"], pr["next_steps"], pr["payload"], key=key,
                     source=f"fb:{ev['channel']}:{ev['ts']}", plain=pr["plain"])
    store.set_meta(seen, today)
    store.set_meta(log_key, (earlier + [{"kind": req["kind"], "day": today}])[-20:])
    if p is None:
        watcher._reply(ev, f"Another report about the same file on {vid}. There is already a card for it.", today)
        return "feedback:wrong-pdf:already-carded"
    from interactions import post_proposal
    res = post_proposal(watcher.slack, store, ev["channel"], p, thread_ts=ev["ts"])
    return "feedback:wrong-pdf:proposed" + ("" if res.get("ok") else f":post-failed:{res.get('error')}")


def ask(watcher, ev: dict, today: str, text: str) -> str:
    watcher.store.set_meta(f"fb_seen:fb:{ev['channel']}:{ev['ts']}", today)
    watcher._reply(ev, "Wrong PDF report: " + text, today)
    return "feedback:wrong-pdf:asked"


def _with_dispute(pr: dict) -> dict:
    note = "\n:warning: *Two reports disagree* about this file, so there is no Approve. A person has to decide."
    pr = dict(pr, payload=dict(pr["payload"], no_approve=True, disputed=True),
              plain=dict(pr["plain"], happens=pr["plain"]["happens"] + note))
    return pr


def dispute(watcher, p: dict) -> None:
    store = watcher.store
    with store._lock:
        q = store._data["proposals"].get(p["id"])
        if not q or q.get("status") != "pending":
            return
        new = _with_dispute({"payload": q["payload"], "plain": q["plain"]})
        q["payload"], q["plain"] = new["payload"], new["plain"]
        store._save()
    q = store.get(p["id"])
    if q.get("ts"):
        import cards
        text, blocks = cards.render(q)
        watcher.slack.update_message(q["channel"], q["ts"], text, blocks)


# --- buttons -----------------------------------------------------------------------------------------------------
def chooser(clicks, p: dict, chan: str, thread) -> str:
    """Edit: list the files shown on this venue, one button each."""
    pl = p["payload"]
    rows = shown(pdf_rows(clicks.xano, pl["vendor_id"]))[:10]
    if p.get("status") != "pending" or not rows:
        return "wp:nothing"
    blocks = [{"type": "section", "text": {"type": "mrkdwn", "text": "Which file should be hidden? A new card shows the "
               "price before and after; nothing changes yet.\n" + "\n".join(f"{i}. {label(r)}" for i, r in enumerate(rows, 1))}},
              {"type": "actions", "block_id": f"tbwp:{p['id']}", "elements": [
                  {"type": "button", "action_id": f"{ACTION_PICK}:{i}", "value": f"{p['id']}|{r['id']}",
                   "text": {"type": "plain_text", "text": f"File {i}"}} for i, r in enumerate(rows, 1)]}]
    res = clicks.slack.post_blocks(chan, "Choose a file", blocks, thread_ts=thread or p.get("ts"))
    if res.get("ok"):
        with clicks.store._lock:
            clicks.store._data["proposals"][p["id"]]["payload"]["chooser_ts"] = res.get("ts")
            clicks.store._save()
    return "wp:chooser"


def pick(clicks, p: dict, row_id: str, user: str, chan: str) -> str:
    pl = p["payload"]
    vid, kind = pl["vendor_id"], pl["report"]
    rows = pdf_rows(clicks.xano, vid)
    row = next((r for r in shown(rows) if str(r.get("id")) == row_id), None)
    listing = next((r for r in xano_search.search(clicks.xano, 11, "Vendor_ID", [vid])), None)
    if p.get("status") != "pending" or not row or not listing:
        clicks._ephemeral(chan, user, "That card or file is no longer open, so nothing changed.", p.get("thread_ts"))
        return "wp:gone"
    c = next((dict(c, row=row) for c in pl.get("checks") or [] if c["row_id"] == row["id"]), None) or \
        dict(check_for(kind, listing, file_text(row), [], clicks.xano.rows(11)[0]), row=row)
    pr = build_card(listing, kind, row, [c], effect(clicks.xano, vid, row, rows), [], picked=True)
    if pl.get("disputed"):
        pr = _with_dispute(pr)
    old, why = clicks.store.transition(p["id"], {"pending"}, "rejected", user, result_text="Replaced by the card below.")
    if why:
        return "wp:gone"
    clicks._refresh(old)
    new = clicks.store.create(KIND, pr["title"], pr["what"], pr["why"], pr["next_steps"], pr["payload"],
                              key=f"wpdf:{vid}:{row['id']}:{p['id']}", source=p.get("source", ""), plain=pr["plain"])
    from interactions import post_proposal
    post_proposal(clicks.slack, clicks.store, chan, new, thread_ts=p.get("thread_ts"))
    return "wp:picked"


def approve_gate(clicks, p: dict) -> str:
    """'' = Approve may run; else why not. Everything the card showed is read again."""
    pl = p.get("payload") or {}
    if not config.feedback_wrong_pdf():
        return "The wrong-PDF card is switched off, so nothing happened."
    if pl.get("no_approve") or not pl.get("pdf_row_id"):
        return "This card has no proposal to approve."
    try:
        rows = pdf_rows(clicks.xano, pl["vendor_id"])
        row = next((r for r in rows if r.get("id") == pl["pdf_row_id"]), None)
        if not row or row.get("Show_PDF") is False or str(row.get("PDF_ID")) != pl["pdf_id"] \
                or str(row.get("PDF_Link") or "") != pl["pdf_link"]:
            return "The PDF changed since this card was posted (hidden, moved or replaced), so nothing was sent."
        if not pl.get("picked"):               # the bot's own proposal: the file may have been replaced at the same link
            listing = xano_search.search(clicks.xano, 11, "Vendor_ID", [pl["vendor_id"]])[0]
            now = check_for(pl["report"], listing, file_text(row), [], clicks.xano.rows(11)[0])
            if now["verdict"] != PROPOSES.get(pl["report"]):
                return "The file no longer reads the way the card said, so nothing was sent."
        if effect(clicks.xano, pl["vendor_id"], row, rows) != pl["effect"]:
            return "What couples would see has changed since this card was posted, so nothing was sent."
    except Exception as e:  # noqa: BLE001
        log.warning("approve check failed: %s", type(e).__name__)
        return "I could not re-read the PDF just now, so nothing was sent. Try again in a few minutes."
    return ""


# --- the write ---------------------------------------------------------------------------------------------------
def _post(url: str, body: dict) -> dict:
    import appliers
    return appliers._post(url, body, timeout=90)


def _out(ok, text, dry=False, unknown=False, result=None):
    return {"ok": ok, "dry_run": dry, "unknown": unknown, "text": text, "result": result or {}}


def read_back(payload: dict, want_shown: bool, xano=None) -> tuple[bool, str]:
    """(the flag reads as wanted, one line with every figure this change touches)."""
    if xano is None:
        from xano_ro import ReadOnlyXano
        xano = ReadOnlyXano(cache_ttl=0)
    vid = payload["vendor_id"]
    try:
        rows = pdf_rows(xano, vid)
        row = next(r for r in rows if r.get("id") == payload["pdf_row_id"])
        ok = (row.get("Show_PDF") is not False) == want_shown
        t11 = next(iter(xano_search.search(xano, 11, "Vendor_ID", [vid])), {})
        line = (f"Read back: PDF {esc(row.get('PDF_ID'))} is {'shown' if row.get('Show_PDF') is not False else 'hidden'}; "
                f"{len(shown(rows))} PDF(s) shown; search filter venue fee {t11.get('flt_min_venue_fee', 'not set')} to "
                f"{t11.get('flt_max_venue_fee', 'not set')}")
        page = page_price(xano, vid, -1)
        said = page.get("now")
        expect = (payload.get("effect") or {}).get("page", {}).get("now" if want_shown else "after")
        if said:
            line += f"; venue page says {esc(said)}"
            if expect and said != expect:
                line += f" (:warning: the card said {esc(expect)})"
        elif not page.get("not_venue"):
            line += "; venue page price not checked"
        return ok, line + "."
    except Exception as e:  # noqa: BLE001
        return False, f"I could not read the rows back ({type(e).__name__})."


def apply(payload: dict, user: str, proposal_id: str, dry_run: bool = True, mode: str = "apply", xano=None) -> dict:
    undo = mode == "undo"
    pid = esc(payload.get("pdf_id"))
    if dry_run or config.wrong_pdf_dry_run():
        return _out(True, f"Dry run: PDF {pid} would be {'shown again' if undo else 'hidden'}. Nothing was written.", dry=True)
    if not config.pdf_report_secret():
        return _out(False, "PDF_REPORT_SECRET isn't set, so nothing was sent.")
    r = _post(config.vendor_edit_base().rstrip("/") + ENDPOINT,
              {"mode": mode, "vendor_id": payload["vendor_id"], "pdf_id": payload["pdf_id"],
               "pdf_row_id": payload["pdf_row_id"], "proposal_id": proposal_id, "actor_slack_id": user,
               "source": "tulle_bot_pdf_report", "secret": config.pdf_report_secret()})
    if r.get("unknown"):
        return _out(False, f"Xano gave {esc(r['error'])}, so I can't tell whether PDF {pid} changed.", unknown=True)
    if not r.get("ok"):
        return _out(False, f"Xano refused: {esc(r.get('error'))}. Nothing was changed.")
    ok, line = read_back(payload, undo, xano)
    if not ok:
        return _out(False, f"Xano said it worked, but the read-back does not show it. {line}", unknown=True)
    return _out(True, f"PDF {pid} is {'shown again' if undo else 'hidden from the venue'}. {line} Stored copies can show "
                      "the old result for a few hours.", result={"audit_id": r.get("audit_id")})


def status(payload: dict) -> dict:
    ok, line = read_back(payload, False)
    if ok:
        return {"state": "applied", "text": line}
    ok2, line2 = read_back(payload, True)
    return {"state": "none" if ok2 else "unknown", "text": line2}
