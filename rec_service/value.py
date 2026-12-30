"""Assistant value, owner 2026-12-29. Every piece sits behind its own switch (default off) with a preview list:
  REC_FREE_VALUE    a free account's typed question: a short price-free answer, one "only on Tulle" fact, and a line on what
                    Forever adds for that question (free_run)
  REC_PAGE_SURFACE  the request says which page it was opened on: surface / vendor_id / compare_ids (set_page, page_note)
  REC_FOREVER_SHAPE an even comparison shape and budget as two numbers, for Forever
  REC_NUDGE         one line per chat leading to Saved or My wedding
  REC_FAST_START    a named venue is looked up before the first model turn; account reads are reused within a request

Free answers are price-free by construction: no price payload is ever handed to the model (only line NAMES are read from
ep230), and every block is checked again on the way out (clean_block)."""
import contextvars
import json
import re
import time
from concurrent.futures import ThreadPoolExecutor

import config
import free_mode
import full_answers
import lookup
import textsplit
import xano

PAGE = contextvars.ContextVar("rec_value_page", default=None)        # {"surface", "vendor_id", "compare_ids"} this request
PRELOOK = contextvars.ContextVar("rec_value_prelook", default=())    # vendor ids to price before the first model turn
NOTE = contextvars.ContextVar("rec_value_note", default="")          # page words for the model
_POOL = ThreadPoolExecutor(max_workers=8)


def _on(flag, ids, user):
    if flag:
        return True
    try:
        return int((user or {}).get("id")) in ids
    except (TypeError, ValueError):
        return False


def free_on(user):
    return _on(config.FREE_VALUE, config.FREE_VALUE_PREVIEW_IDS, user)


def page_on(user):
    return _on(config.PAGE_SURFACE, config.PAGE_SURFACE_PREVIEW_IDS, user)


def shape_on(user):
    return _on(config.FOREVER_SHAPE, config.FOREVER_SHAPE_PREVIEW_IDS, user)


def nudge_on(user):
    return _on(config.NUDGE, config.NUDGE_PREVIEW_IDS, user)


def fast_on(user):
    return _on(config.FAST_START, config.FAST_START_PREVIEW_IDS, user)


def applies_free(user, ticket):
    """A counted free question from an account with no plan (never paid or lapsed). Short plans keep today's trial answer."""
    return bool(ticket and not ticket.auto and ticket.plan in ("free", "lapsed_plan") and free_on(user))


# ---------------------------------------------------------------- the page it was opened on

def set_page(user, surface, vendor_id, compare_ids):
    PAGE.set(None)
    PRELOOK.set(())
    NOTE.set("")
    if not page_on(user):
        return
    s = str(surface or "").strip().lower()
    s = s if s in ("discovery", "venue", "assistant") else ""
    vid = str(vendor_id or "").strip()[:20]
    ids = []
    for x in compare_ids or []:
        x = str(x or "").strip()[:20]
        if x and x not in ids and x.lower() not in ("undefined", "null"):
            ids.append(x)
    vid = "" if vid.lower() in ("undefined", "null", "0") else vid
    PAGE.set({"surface": s, "vendor_id": vid, "compare_ids": ids[:3]})


def page():
    return PAGE.get() or {}


def settle(history):
    """Comparison ids left over from earlier in the chat never outrank the venue page the couple is on now: on a venue page,
    compare ids that leave that venue out AND were already shown in this chat are dropped."""
    p = PAGE.get()
    if not p or p.get("surface") != "venue" or not p.get("vendor_id") or len(p.get("compare_ids") or []) < 2:
        return
    here = card_for(p["vendor_id"])
    shown = set()
    for t in history or ():
        shown.update(str(c.get("vendor_id")) for c in (t.get("cards") or []) + (t.get("more_cards") or []) if isinstance(c, dict))
        if t.get("widgets"):
            import compare
            for w in t["widgets"]:
                shown.update(str(v) for v in compare.vendor_ids_of(w))
    if here and here.get("vendor_id") not in p["compare_ids"] and set(p["compare_ids"]) <= shown:
        PAGE.set(dict(p, compare_ids=[]))


def card_for(vid):
    """A card for a Vendor_ID or a WeWeb row id (digits)."""
    try:
        if str(vid).isdigit():
            return xano.vendor_card_by_idx(vid)
        return xano.cached_vendor_card(vid)
    except Exception as e:
        print("value: card unreadable:", repr(e)[:160])
        return None


def page_cards(named=()):
    """(cards the page points at, kind): "compare" | "venue" | "". A venue named in the message wins over the venue page."""
    p = page()
    if named:
        return [], ""      # a venue named in the question outranks compare and the page
    if len(p.get("compare_ids") or []) >= 2:
        cards = [c for c in _POOL.map(card_for, p["compare_ids"]) if c]
        if len(cards) >= 2:
            return cards, "compare"
    if p.get("surface") == "venue" and p.get("vendor_id"):
        c = card_for(p["vendor_id"])
        if c:
            return [c], "venue"
    return [], ""


# ---------------------------------------------------------------- finding the venues a message names

_STOP = set("""a about all am an and any are around as at be been best book budget but by can capacity cater catering cheap
cheaper cheapest come comes compare compared comparison cost costs could date day details did do does dollars dry estimate
exactly expensive fee fees fit fits for forever free friday from get give good great guest guests has have hello help hi
how i if in include included includes inclusive info is it its just like list looking lot me meet minimum month more
most my near need of offer on one ones options or our outdoor outside over package people per place places please price
prices pricing quote rental roughly saturday seat seats see should show so some space spaces sunday tell than thanks
that the their them there these they this those tier to total under up us vendor vendors venue venues versus vs want was we
wedding weddings week what whats when where which who why will with without would year yes you your much many is it's
which's k grand deal another other around about photographer photographers dj band florist caterer barn barns rustic
modern industrial rooftop waterfront beach garden winery vineyard hotel ballroom estate mansion restaurant loft tented
greenhouse historic small big large intimate indoor ceremony reception city town area state new near allow allows
bring own food drink bar alcohol parking tax service charge ok okay thank pick picks ideas find search work works working
tour visit date dates hold open view room rooms style space spaces help plan planning first second third last
afford affordable choose pick think know want got going married fall spring summer winter june july august september october
have spend split work pay paying know look consider check ask asking should would could tell info compare""".split())
# Words that are part of venue names: never treated as "just a word of the question".
_TYPE_WORDS = set("""hotel house hall barn barns garden gardens library rooftop loft winery vineyard vineyards ballroom estate mansion
restaurant place places room rooms space spaces club museum park beach lake river ocean farm farms ranch manor center centre inn
resort waterfront greenhouse historic modern rustic industrial spot country city town grand""".split())
_STOP |= set("""average typical usual lowest highest least priciest number dollars pay paying wallet splurge save saving figures little
order friendly deposit percent plate""".split())
_ORDINARY = _STOP - _TYPE_WORDS
_JOINS = ("and", "on", "at", "by", "of", "the")     # a name may carry on past one of these ("... on the Ocean")


def _words(text):
    return lookup.norm(text).split()


def _terms(text):
    """What to search for: the runs of words that are not ordinary question words, and the same without type words.
    Retrieval only: a venue found this way still has to be named in FULL in the message."""
    out, run = [], []
    for w in _words(text) + [""]:
        if w and w not in _ORDINARY and not w.isdigit():
            run.append(w)
            continue
        if run:
            for term in (" ".join(run), " ".join(x for x in run if x not in _TYPE_WORDS)):
                if len(term) >= 4 and term not in out and not lookup.state_of(term):
                    out.append(term)
            run = []
    return out[:6]


def _name_words(name):
    w = _words(name)
    return w[1:] if w[:1] == ["the"] and len(w) > 1 else w


def _spans(words, name):
    n = len(name)
    return [(i, i + n) for i in range(len(words) - n + 1) if words[i:i + n] == name]


def _proper(text, word):
    """The word is written as a name in the message: capitalised, and not just because it starts a sentence."""
    for m in re.finditer(r"[A-Za-z0-9'’]+", str(text or "")):
        if lookup.norm(m.group(0)) == word and any(ch.isupper() for ch in m.group(0)) and str(text)[:m.start()].strip()[-1:] not in ("", ".", "?", "!"):
            return True
    return False


def _whole(words, span, starts):
    """True when the words around the span cannot be more of the same name."""
    i, j = span
    if i and words[i - 1] == "the":
        i -= 1
    before = words[i - 1] if i else ""
    if before and before not in _ORDINARY and not before.isdigit() and not any(e == i for _, e in starts):
        return False
    after = words[j] if j < len(words) else ""
    if not after or after.isdigit() or any(s == j for s, _ in starts):
        return True
    if after in _JOINS:
        k = j + 1
        while k < len(words) and words[k] in ("the", "and", "of"):
            k += 1
        return k >= len(words) or words[k] in _ORDINARY or words[k].isdigit() or any(s in (j + 1, k) for s, _ in starts)
    return after in ("in", "near") or after in _ORDINARY


def said_states(text, states=()):
    """The state the message names, else the couple's own."""
    low = lookup.norm(text)
    said = [s for s in sorted(lookup.US_STATES, key=len, reverse=True) if re.search(r"\b%s\b" % re.escape(s), low)]
    named = [lookup.state_of(s) for s in said]
    return [s for s in named if s] or [s for s in states or () if s and s != "Not Sure"]


def states_of(user):
    loc = (user or {}).get("Wedding_Location_Updated") or []
    return [loc] if isinstance(loc, str) else list(loc)


def find_named(token, text, known=(), states=(), on_page=False):
    """Cards of the venues this message names IN FULL, in the order named (at most 3). A name is taken only when exactly one
    venue carries it where the couple is looking; no word is ever dropped from a name to make it match. known: cards already
    in the chat or saved. states: the couple's own; a state named in the message wins."""
    words = _words(text)
    where = said_states(text, states)
    found = list(known)
    for r in _POOL.map(lambda t: _search(token, t), _terms(text)):
        found += r
    by_name = {}
    for c in found:
        n = _name_words(c.get("name"))
        if n and c.get("vendor_id") and _spans(words, n):
            by_name.setdefault(tuple(n), {})[c["vendor_id"]] = c
    spans = {n: _spans(words, list(n))[0] for n in by_name}
    # a shorter name inside a longer one the message also holds is not what they asked for
    spans = {n: s for n, s in spans.items()
             if not any(o != s and o[0] <= s[0] and s[1] <= o[1] for o in spans.values())}
    out = []
    for n, s in sorted(spans.items(), key=lambda x: x[1]):
        if len(n) == 1 and (n[0] in _STOP or n[0] in lookup.GENERIC or len(n[0]) < 4 or not (
                _proper(text, n[0]) or (not on_page and re.search(r"\b(?:about|is|at|for|of)\s+(?:the\s+)?%s\b" % n[0], " ".join(words))))):
            continue
        if not _whole(words, s, list(spans.values())):
            continue
        here = list(by_name[n].values())
        if len(here) > 1:     # several venues share the name: where the couple is looking picks one, else none
            here = [c for c in here if not where or _state_of_card(c) in where]
        if len(here) == 1:
            out.append(here[0])
    return out[:3]


def _state_of_card(c):
    st = c.get("state")
    return st[0] if isinstance(st, list) and st else st


def _search(token, term):
    try:
        return xano.name_search(term, token)
    except Exception:
        return []


_NOT_A_NAME = set("""january february march april may june july august september october november december monday tuesday
wednesday thursday friday saturday sunday tulle forever pdf discovery english spanish christmas""".split())


def unresolved_name(text, found, on_venue_page):
    """The message seems to name a venue that find_named could not settle: today's path reads it, never this module."""
    words = _words(text)
    used = set()
    for c in found:
        for i, j in _spans(words, _name_words(c.get("name")))[:1]:
            used.update(words[i:j])
    run = 0
    for m in re.finditer(r"[A-Za-z][A-Za-z'’.]*", str(text or "")):
        w = lookup.norm(m.group(0))
        lead = str(text)[:m.start()].strip()
        name_like = (m.group(0)[:1].isupper() and lead[-1:] not in ("", ".", "?", "!") and w and w not in used
                     and w not in _ORDINARY and w not in _NOT_A_NAME and not lookup.state_of(w)
                     and not re.search(r"\b(?:in|near|around)(?:\s+[A-Z][\w'’.]*)*$", lead))
        run = run + 1 if name_like else 0
        if run >= (2 if on_venue_page else 1):
            return True
    if on_venue_page:
        return False
    low = " ".join(w for w in words if w not in used)
    for m in re.finditer(r"\b(?:is|at|about|does|of)\s+(?:the\s+)?(\w+)", low):
        if m.group(1) not in _STOP and m.group(1) not in _NOT_A_NAME and not m.group(1).isdigit() and not lookup.state_of(m.group(1)):
            return True
    return False


def history_cards(history):
    """The venues of this chat's latest answer that showed any, else of earlier ones."""
    for t in reversed(list(history or [])):
        cards = [c for c in (t.get("cards") or []) if isinstance(c, dict) and c.get("vendor_id")]
        if t.get("role") == "assistant" and cards:
            return cards
    return []


# ---------------------------------------------------------------- what a question is about

PRICE_Q = re.compile(
    r"\b(?:how much|what(?:'s| is| are| does)?[^?.]{0,30}\b(?:cost|price|fee|rate|minimum|charge|total)s?|cost|costs|price[ds]?|pricing|fee|fees|"
    r"minimum|budget\w*|afford\w*|cheap\w*|expensive|pricey|deposit|quote|roughly|ballpark|per (?:head|person|guest)|total|"
    r"value|deal|worth|thousand|hundred|grand|service charge|gratuity|tax(?:es)?|"
    r"lowest|highest|how little|could (?:we |i )?pay|pay to|splurge|wallet|priciest|least expensive|most expensive|dollars?|figures|save us|"
    r"(?:over|under|above|below|within|less than|more than)\s+\$?\d[\d,.]*\s?k?\b(?!\s*(?:guests|people)))|\$", re.I)
COMPARE_Q = re.compile(r"\b(?:compare|comparison|versus|vs\.?|which (?:one |of )|difference between|cheaper|better)\b|\bor\b.*\?", re.I)
_CATER_Q = re.compile(r"\b(?:cater\w*|food|drinks?|bar|byo\w*|alcohol|menu|kitchen)\b", re.I)
_INCLUDE_Q = re.compile(r"\b(?:includ\w*|covers?|comes with|what do (?:you|we|i) get)\b", re.I)
_REFERS = re.compile(r"\b(?:it|its|that|this|there|they|their|them|those|these|one|ones|which)\b", re.I)
_MORE = re.compile(r"\b(?:more|other|another|else)\b", re.I)


# ---------------------------------------------------------------- facts, never an amount

_BARE_AMOUNT = re.compile(
    r"\b\d+(?:\.\d+)?\s?k\b|(?<![\d/,.-])(?!(?:19|20)\d\d\b)\d{4,6}(?![\d-])|\b\d{1,3}(?:,\d{3})+\b|\b\d{2,3}\s?pp\b|"
    r"\b(?:one|two|three|four|five|six|seven|eight|nine|ten|eleven|twelve|thirteen|fourteen|fifteen|sixteen|seventeen|eighteen|"
    r"nineteen|twenty|thirty|forty|fifty|sixty|seventy|eighty|ninety|a|a few|few|several)(?:[- ](?:one|two|three|four|five|six|"
    r"seven|eight|nine))?[- ](?:hundred|thousand|grand)\b|\bhalf the\b|\bpercent\b|%", re.I)


def amount_like(s):
    """A venue price could be meant: any form free_mode knows, and bare figures ("9500", "4.5k", "ninety-five hundred")."""
    return bool(free_mode.has_amount(s) or _BARE_AMOUNT.search(str(s or "")))


def scrub(text):
    """The text without any line's sentence that could hold a price."""
    return "\n".join(" ".join(x for x in textsplit.split(l) if not amount_like(x)) if l.strip() else l
                     for l in str(text or "").split("\n")).strip()


def _clean_text(s, limit=300):
    """Stored prose with every sentence that holds an amount or price words taken out."""
    out = " ".join(x for x in textsplit.split(str(s or ""))
                   if not free_mode.has_price_talk(x) and not amount_like(x))
    return out[:limit]


def _int(v):
    try:
        return int(float(v))
    except (TypeError, ValueError):
        return 0


_LIMITS_CATER = re.compile(r"(?:required|must use|requires?|approved|exclusive|preferred|select from|in-house)[^.]{0,50}cater|"
                           r"cater\w*[^.]{0,60}(?:required|approv\w*|exclusive|preferred|in-house|permission)|"
                           r"(?:approv\w*|permission)[^.]{0,40}cater|vendors?[^.]{0,30}(?:approv\w*|permission)|approv\w*[^.]{0,30}vendors?", re.I)
_ALLOWS_CATER = re.compile(r"\b(?:outside|your own|own) cater\w*(?: is| are)? (?:permitted|allowed|welcome)", re.I)


def limits_cater(text):
    """The venue's own words limit which caterers can be used."""
    return bool(_LIMITS_CATER.search(_ALLOWS_CATER.sub(" ", str(text or ""))))


_LINE_WORDS = {"food and drink": "food and drink", "rental fee": "the rental", "ceremony on site": "an on-site ceremony",
               "service charge": "the service charge"}


def venue_facts(token, user, card, light=False):
    """Non-price facts for one venue. From ep230 only the NAMES of the lines the venue itself publishes are read."""
    vid = card["vendor_id"]

    def safe(fn, default):
        try:
            return fn()
        except Exception as e:
            print("value: fact read failed:", repr(e)[:120])
            return default

    f_det = _POOL.submit(safe, lambda: xano.cached_venue_details(vid, False), {})
    # light (a discovery list): the card and the details only; the PDF count and price panel are for a venue they asked about
    f_pdf = None if light else _POOL.submit(safe, lambda: xano.pdf_summary(xano.pdf_rows(token, vid)), {})
    f_lines = None if light else _POOL.submit(safe, lambda: xano.cached_venue_pricing(token, vid, False, user=user), {})
    d = f_det.result() or {}
    pdfs, panel = (f_pdf.result() or {}) if f_pdf else {}, (f_lines.result() or {}) if f_lines else {}
    spaces = d.get("spaces") or []
    about = d.get("about") or {}
    seats = max([_int(s.get("Max_Capacity_Seated")) for s in spaces] + [_int(card.get("max_capacity_seated"))] + [0])
    offering = str(about.get("offering") or next((s.get("Venue_Offering") for s in spaces if s.get("Venue_Offering")), "") or "")
    low = offering.lower()
    # only a positive record: a Semi-Inclusive venue whose own words limit caterers gets no catering statement at all
    limited = limits_cater(" ".join(str(x or "") for x in (about.get("description"), about.get("about"),
                                                                        card.get("description"))))
    catering = ("catering is in-house (no outside caterer)" if low.startswith("all") else
                "you can bring an outside caterer" if ("semi" in low or "raw" in low) and not limited else "")
    address = str(card.get("address") or "")
    town = address.split(",")[-2].strip() if address.count(",") >= 2 else ""
    vt = card.get("venue_type")
    vt = ", ".join(vt) if isinstance(vt, list) else str(vt or "")
    if "inclusive" in vt.lower() or "raw space" in vt.lower():
        vt = str(about.get("venue_type") or "")
    own = [_LINE_WORDS[str(l.get("line") or "").lower()] for l in panel.get("lines") or []
           if l.get("source") == "venue" and str(l.get("line") or "").lower() in _LINE_WORDS]
    included = [_LINE_WORDS[str(l.get("line") or "").lower()] for l in panel.get("lines") or []
                if l.get("included_in_rental") is True and str(l.get("line") or "").lower() in _LINE_WORDS]
    if limited and not catering:
        offering = ""     # the label alone would be read as "outside catering allowed"
    return {"findings": findings(card.get("name"), about.get("description"), spaces), "included_in_rental": included, "vendor_id": vid, "name": card.get("name"), "town": town, "state": card.get("state") or "",
            "setting": vt[:80], "style": str(about.get("vibes") or "").replace(";", ",")[:120],
            "seats": seats or None,
            "spaces": [{"space": _clean_text(s.get("space"), 80), "seats": _int(s.get("Max_Capacity_Seated")) or None}
                       for s in spaces[:3]],
            "tulle_label": offering, "catering": catering,
            "outdoor_ceremony": any(str(s.get("Outside_Ceremony_Space") or "").lower() == "yes" for s in spaces),
            "description": _clean_text(about.get("description") or card.get("description")),
            "pdf_count": pdfs.get("count") or 0, "pdf_years": pdfs.get("years") or [], "covers": own}


def _place(f):
    town = f.get("town") if f.get("town") != f.get("state") else ""
    return ", ".join(x for x in (town, f.get("state")) if x)


def nearby_count(token, state, city=""):
    try:
        if city:
            near = xano.geocode_city(city, [state] if state else [])
            if near:
                return xano.venues_near(near[0], near[1], 25)["total_matches"], "within 25 miles of %s" % near[2].split(",")[0]
        if state:
            return xano.search_venues(token, states=[state], page_size=1)["total_matches"], "in %s" % state
    except Exception as e:
        print("value: count unreadable:", repr(e)[:120])
    return 0, ""


def _pdf_fact(f):
    n, years = f.get("pdf_count") or 0, f.get("pdf_years") or []
    if not n:
        return ""
    s = "Tulle holds %d pricing PDF%s from couples for %s" % (n, "" if n == 1 else "s", f["name"])
    return s + (", the newest for %d." % years[0] if years else ".")


_RULE = re.compile(r"\b(?:required|requires?|must|only|not allowed|not permitted|prohibited|no outside|curfew|ends? (?:at|by)|"
                   r"until \d|last call)\b", re.I)
_TOPICS = (("cater", r"cater|food|menu|kitchen"), ("bar", r"\bbar\b|drink|alcohol"), ("late", r"curfew|late|end|until|music"),
           ("include", r"includ|cover|come with|fee"), ("guests", r"guests?|people|fit|seat|capacity|minimum|small"),
           ("season", r"month|season|date|when|day|saturday|friday|sunday|winter|summer|fall|spring"))


_BLANK = re.compile(r"^\s*(?:|-+|n\s?/?\s?a|none\b.*|no\b.*|not\b.*|unknown\b.*|unspecified|tbd|null|nil|0+)\s*\.?\s*$", re.I)
_MONTHS = ("january february march april may june july august september october november december").split()
_QUALIFIES = re.compile(r"\b(?:approv\w*|only|unless|except|if|with|subject|prior|permission|must)\b", re.I)


def real(value):
    """A field that positively says something: never "Not listed", "N/A", "none", "unknown" or empty."""
    return value not in (None, False) and not _BLANK.match(str(value))


def _from_rule(sentence):
    """The sentence from the clause that holds the rule to its END (never cut at the tail); whole when what would be left out
    qualifies it."""
    m = _RULE.search(sentence)
    if len(sentence) <= 90 or not m:
        return sentence
    cuts = [c.end() for c in re.finditer(r"[,;] ", sentence) if c.end() <= m.start()]
    if not cuts or _QUALIFIES.search(sentence[:cuts[-1]]):
        return sentence
    tail = re.sub(r"^(?:with|and|but)\s+", "", sentence[cuts[-1]:])
    return tail[:1].upper() + tail[1:] if len(tail.split()) >= 4 else sentence


def findings(name, description, spaces):
    """What Tulle holds about a venue that is not a price, as (topic, sentence), most telling first. The listing description is
    Tulle's own writing and is named so; the other fields come from reading the venue's pricing document. Only real positive
    values; anything that could hold an amount is left out."""
    out = []
    for s in textsplit.split(str(description or "")):
        s = s.strip()
        if _RULE.search(s) and not amount_like(s) and not free_mode.has_price_talk(s) and not _RANK.search(s):
            s = _from_rule(s)
            out.append(("rule", "From %s's listing on Tulle: %s" % (name, s if s.endswith(".") else s + ".")))
    years = [str(x.get("Pricing_Year") or "") for x in spaces]
    newest = max(years or [""])
    rows = [x for x in spaces if str(x.get("Pricing_Year") or "") == newest] or list(spaces)
    for x in rows:
        fee = str(x.get("Additional_Fees") or "")
        items = [i.strip() for i in fee.split(";") if real(i)]
        listed = ", ".join(items)
        if items and not re.search(r"\d|\$", listed) and len(listed) < 80:
            out.append(("include", "%s's pricing document lists these separate extras: %s." % (name, listed)))
        low = _int(x.get("Guest_Min_Highest_Sat"))
        if low > 1:
            out.append(("guests", "%s's pricing document asks for at least %d guests on a peak-season Saturday." % (name, low)))
        kind = str(x.get("FB_Spend_Min_Type") or "").lower()
        if real(kind) and "min" in kind:
            out.append(("guests", "%s's pricing document sets a %sminimum for food and drink." % (
                name, "per-guest " if "person" in kind else "")))
        months = str(x.get("Months__Highest_Pricing") or "").strip()
        named = [w for w in re.split(r"[,;\s]+|\band\b", months.lower()) if w]
        if real(months) and named and all(w in _MONTHS for w in named) and len(set(named)) < 12:
            out.append(("season", "%s's pricing document treats these months as peak season: %s." % (name, months)))
    if any(str(x.get("Outside_Ceremony_Space") or "").strip().lower() == "yes" for x in rows):
        out.append(("ceremony", "%s's pricing document lists an outdoor ceremony space." % name))
    seen, unique = set(), []
    for topic, s in out:
        if s not in seen:
            seen.add(s)
            unique.append((topic, s))
    return unique


def pick_finding(question, found):
    """The finding that bears on the question, else the first. "" when the document holds none."""
    for topic, words in _TOPICS:
        if re.search(words, question, re.I):
            for t, s in found:
                if t == topic or (t == "rule" and re.search(words, s, re.I)):
                    return s
    return found[0][1] if found else ""


def pick_fact(question, facts, guests, count=0, where=""):
    """Exactly one fact that bears on the question and is not a price, as (kind, sentence)."""
    count_fact = ("count", "%d venue%s %s %s real pricing on Tulle." % (count, "" if count == 1 else "s", where, "has" if count == 1 else "have")) if count and where else ("", "")
    if not facts:
        return count_fact
    f = facts[0]
    if len(facts) > 1:
        have = ["%d for %s" % (x["pdf_count"], x["name"]) for x in facts if x.get("pdf_count")]
        return ("pdfs", "Tulle holds pricing PDFs from couples for these: %s." % ", ".join(have)) if have else ("", "")
    seats = f.get("seats")
    found = pick_finding(question, f.get("findings") or [])
    if found:
        return "finding", found
    if f.get("covers") and (_INCLUDE_Q.search(question) or PRICE_Q.search(question)):
        return "covers", "Tulle has %s's own figures for %s." % (f["name"], _join(f["covers"]))
    s = _pdf_fact(f)
    return ("pdfs", s) if s else ("", "")     # no finding and no document count: say nothing


def _join(words):
    words = list(words)
    return words[0] if len(words) == 1 else ", ".join(words[:-1]) + " and " + words[-1]


def upgrade_line(question, facts, guests, compare=False):
    g = "%d guests" % guests if guests else "your guest count"
    if not facts:
        return "Forever shows each venue's price for your date and %s." % g
    if compare and len(facts) > 1:
        return "Forever puts the prices for %s side by side at %s." % (_join([f["name"] for f in facts]), g)
    name = facts[0]["name"]
    if _CATER_Q.search(question):
        return "Forever shows what food and drink at %s comes to for %s." % (name, g)
    if _INCLUDE_Q.search(question):
        return "Forever shows what each line at %s costs for %s." % (name, g)
    if PRICE_Q.search(question):
        return "Forever shows %s's price for your date and %s." % (name, g)
    return "Forever shows %s's full price breakdown for %s." % (name, g)


def compare_lines(facts):
    """The same parts in the same order for every venue; "Prices are in Forever" where each amount would be."""
    out = []
    for f in facts:
        bits = [b for b in (("seats %d" % f["seats"]) if f.get("seats") else "", f.get("catering"),
                            "outdoor ceremony space" if f.get("outdoor_ceremony") else "", _place(f)) if b]
        style = (f.get("style") or f.get("setting") or "").split(",")[0].strip()
        if style:
            bits.insert(min(2, len(bits)), style.lower())
        if f.get("covers"):
            bits.append("own figures on Tulle for %s" % _join(f["covers"]))
        out.append("• %s: %s. Prices are in Forever." % (f["name"], "; ".join(bits)))
    return "\n".join(out)


# ---------------------------------------------------------------- the check on the way out

_RANK = re.compile(r"\b(?:cheap\w*|pric(?:e|es|ed|ey|ier|iest|ing)|cost\w*|expensive|afford\w*|budget\w*|value|deal|popular|"
                   r"top[- ](?:rated|pick)|best|highest|lowest|rank\w*|rated|savings?|discount\w*|splurge|luxur\w*|premium|"
                   r"fees?|rates?|minimum|dollars?|forever|upgrade|pay(?:s|ing)?|money)\b|[$€£%]|#\s?\d", re.I)
_POINTER = re.compile(r"\b(?:PDFs?|Discovery|Saved|My wedding|compare tool|filters?|button|tap|click|open the|vendor page|"
                      r"venue page|Price Report|heart)\b", re.I)


def clean_model(text, allowed_numbers=(), limit=3, facts=None):
    """The model's sentences for a free couple: no price, money, rank or pointer word, no amount in any form, and no
    number that is not a fact we gave it."""
    ok = {int(n) for n in allowed_numbers if n}
    out = []
    for line in str(text or "").split("\n"):
        for s in textsplit.split(line):
            s = s.strip().strip("*").strip()
            if not s or s.endswith("?") or not supported(s, facts) or _RANK.search(s) or _POINTER.search(s) or full_answers.judges(s):
                continue
            if amount_like(s) or free_mode.has_price_talk(s):
                continue
            nums = [int(x.replace(",", "")) for x in re.findall(r"\d[\d,]*", s)]
            if any(n not in ok for n in nums):
                continue
            out.append(free_mode.soften_fit(s)[0])
    return out[:limit]


def model_facts(facts):
    """What the model is handed: positive values only. A blank is absent, never "no"; which lines a venue prices is not
    "what is included", so it is left out."""
    return [{k: v for k, v in f.items() if k not in ("covers", "findings") and v not in (None, "", [], {}, False, 0)} for f in facts]


_NEGATIVE = re.compile(r"\b(?:no|not|none|never|without|cannot)\b|n['’]t\b", re.I)
_DONT_HAVE = re.compile(r"\b(?:I don['’]t have|Tulle doesn['’]t have)\b", re.I)
_INCLUDED = re.compile(r"\b(?:includ(?!ing\b)\w*|covers?|covering|comes with)\b", re.I)


def supported(sentence, facts):
    """False when the sentence states something the records do not positively hold: a "no" from a blank, "included" for a
    line not marked included, an outdoor ceremony or an outside caterer nothing on file says."""
    s = str(sentence)
    if facts is None:
        return True
    if re.search(r"\bindoors?\b", s, re.I) and not any(f.get("outdoor_ceremony") for f in facts):
        return False      # "indoor spaces only" is a "no" read from a blank field
    if _DONT_HAVE.search(s):
        return True
    if _INCLUDED.search(s):
        marked = {w for f in facts for w in f.get("included_in_rental") or []}
        if not any(w in s.lower() for w in marked):
            return False
    if re.search(r"outdoor|outside ceremony|ceremon", s, re.I) and not any(f.get("outdoor_ceremony") for f in facts):
        return False
    cater = re.search(r"cater", s, re.I)
    if cater and re.search(r"outside|own|bring", s, re.I) and not _NEGATIVE.search(s) \
            and not any("bring" in (f.get("catering") or "") for f in facts):
        return False
    if _NEGATIVE.search(s):
        in_house = cater and any("in-house" in (f.get("catering") or "") for f in facts)
        room = re.search(r"\b(?:guests?|seats?)\b", s, re.I) and re.search(r"\d", s)
        return bool(in_house or room)
    return True


def clean_block(s):
    """A code-built block: never an amount."""
    return "" if ("$" in s or any(amount_like(x) for x in textsplit.split(s))) else s


def _numbers(obj):
    return [int(x) for x in re.findall(r"\d+", json.dumps(obj).replace(",", " "))]


# ---------------------------------------------------------------- discovery search, price filters never applied

_TYPES = (("barn|ranch|rustic|farm", "Barn / Ranch"), ("vineyard|winery|brewery", "Winery / Brewery / Distillery"),
          ("hotel|resort", "Hotel / Resort"), ("mansion|estate", "Estate / Mansion"), ("garden|botanical", "Garden / Botanical Garden"),
          ("museum|gallery", "Museum / Gallery"), ("restaurant", "Restaurant / Bar"), ("country club", "Country Club / Private Club"))
_VIBES = (("rooftop|skyline", "Rooftop / Skyline Views"), ("waterfront|beach|lake|river", "Waterfront"),
          ("industrial|warehouse|loft", "Industrial / Warehouse"), ("historic", "Historic Architecture"),
          ("ballroom", "Ballroom"), ("greenhouse|conservatory", "Greenhouse"), ("tent\\w*", "Tented"),
          ("scenic|mountain|woods|forest|nature", "Scenic / Nature Views"))
_WANTS_VENUES = re.compile(r"\b(?:venues?|places?|spaces?|spots?|barns?|rooftops?|lofts?|hotels?|wineries|winery|vineyards?|estates?|mansions?|"
                           r"gardens?|ballrooms?|waterfront|options?|show me|find|looking for|recommend|suggest)\b", re.I)
_VENUE_WORDS = re.compile(r"\b(?:venues?|places?|spaces?|barns?|rooftops?|lofts?|hotels?|vineyards?|estates?|mansions?|gardens?|ballrooms?)\b", re.I)
# a question about prices in general, not a request for venues
_ABOUT_PRICES = re.compile(r"\b(?:average|typical|usual|split|allocate)\b|\bbudget breakdown\b", re.I)
_OTHER_VENDOR = re.compile(r"\b(?:photograph\w*|videograph\w*|florists?|flowers?|dj|djs|band|bands|caterers?|hair|makeup|planner)\b", re.I)
_CITY = re.compile(r"\b(?:in|near|around)\s+([A-Z][A-Za-z.'-]+(?:\s+[A-Z][A-Za-z.'-]+){0,2})")


_BYO = re.compile(r"bring (?:in )?(?:our|my|your|their|an? )(?: own| outside)|own cater|outside cater|byo", re.I)


def discover(token, user, text, guests, exclude=()):
    """(cards, state, city, what was searched) from the couple's own words. No price filter or price sort, ever."""
    profile = xano.profile_of(user)
    loc = profile.get("Wedding_Location_Updated") or []
    states = [s for s in ([loc] if isinstance(loc, str) else loc) if s and s != "Not Sure"][:2]
    city = ""
    said = next((s for s in sorted(lookup.US_STATES, key=len, reverse=True)
                 if re.search(r"\b%s\b" % re.escape(s), lookup.norm(text))), "")
    if said:
        states = [lookup.state_of(said) or said.title()]
    m = _CITY.search(text or "")
    if m and lookup.norm(m.group(1)) not in lookup.US_STATES and m.group(1).split()[0] not in (
            "January", "February", "March", "April", "May", "June", "July", "August", "September", "October", "November", "December"):
        city = m.group(1)
    if not states and not city:
        return [], "", "", "", 0, ""
    low = (text or "").lower()
    types = [v for k, v in _TYPES if re.search(r"\b(?:%s)s?\b" % k, low)]
    vibes = [v for k, v in _VIBES if re.search(r"\b(?:%s)s?\b" % k, low)]
    models = (["Raw Space", "Semi-Inclusive"] if re.search(_BYO.pattern, low)
              else ["All-Inclusive"] if "all inclusive" in low.replace("-", " ") else [])
    kw = dict(guests=int(guests or 0), venue_types=types or None, vibes=vibes or None, pricing_models=models or None,
              outdoor_ceremony=bool(re.search(r"outdoor ceremony|ceremony outside|outside ceremony", low)))
    found, total, where = [], 0, ""
    try:
        near = (xano.geocode_city(city, states) or xano.geocode_city(city, [])) if city else None
        if city and not near:
            return [], "", "", "", 0, ""      # a town we cannot place: ask, never show another state's venues as if near it
        if near:
            r = xano.venues_near(near[0], near[1], 25, **kw)
            where = "within 25 miles of %s that match" % near[2].split(",")[0]
        else:
            r = xano.search_venues(token, states=states, page_size=16, **kw)
            where = "in %s that match" % _join(states)
        found, total = r["venues"], r.get("total_matches") or 0
    except Exception as e:
        print("value: search failed:", repr(e)[:160])
        return [], states[0] if states else "", city, "failed", 0, ""
    found = [v for v in found if v.get("vendor_id") not in set(exclude)]
    if "Raw Space" in models:     # they want their own caterer: not a venue whose own words limit caterers
        found = [v for v in found if not limits_cater(v.get("description"))]
    filters = ", ".join(types + vibes + models + (["outdoor ceremony space"] if kw["outdoor_ceremony"] else []))
    keep = 10 if "Raw Space" in models else 3      # bring-your-own is narrowed again on each venue's record
    return found[:keep], states[0] if states else "", city, filters or "venues", total, where


# ---------------------------------------------------------------- the free answer

SYSTEM = """You are Tulle Assistant, answering one question from a couple who is on the free plan. You have no name or persona.
Write the direct answer to their question in 2 or 3 short sentences, at most 50 words, in plain English.
Use only FACTS. If FACTS do not hold what they ask, say in one sentence that you don't have it. When FACTS is empty, this is a planning question: give one or two practical, general wedding-planning points with no numbers.
Never write a price, money amount, percentage or price range, never say or hint whether anything is cheap, expensive, a deal or within a budget, never rank venues (best, top, popular), and never mention fees, rates or minimums.
Do not mention Tulle features, PDFs, buttons, plans or upgrading. Do not ask a question. Do not use headings, lists or bold.
Do not repeat the sentence in ALREADY_SHOWN. Start with what answers the question, not with a description of the venue."""
PRICE_EXTRA = ("\nThey asked about price. The app has already told them that price figures are not included, so say nothing about "
               "price at all: write 1 or 2 sentences of the facts that most help them judge the venue.")


def _stream_answer(payload, system, on_text):
    import agent     # the shared client; imported here so this module stays importable without the SDK
    buf = ""
    with agent.claude_client().messages.stream(
            model=config.MODEL, max_tokens=300, system=system, messages=[{"role": "user", "content": payload}],
            thinking={"type": "between_tools"}, output_config={"effort": "low"}) as s:
        for piece in s.text_stream:
            buf += piece
            on_text(buf)
        msg = s.get_final_message()
    return "".join(b.text for b in msg.content if b.type == "text"), msg


def no_description(card):
    """A free card carries no stored prose: it can hold price talk no filter reads."""
    return {k: v for k, v in card.items() if k != "description"}


def asked_name(text, found):
    """The venue name the message seems to ask about when find_named settled none: the lookup's reading, or a capitalised run."""
    if found:
        return ""
    m = re.search(r"\bvenue\s*#?\s*\d+\b", str(text or ""), re.I)
    if m:
        return m.group(0)
    q = lookup.detect(text, v2=config.NAME_MATCH_V2)
    name = str((q or {}).get("name") or "").strip()
    if not name:
        run = []
        for w in re.finditer(r"[A-Za-z0-9&'’]+", str(text or "")):
            n = lookup.norm(w.group(0))
            lead = str(text)[:w.start()].strip()
            if (any(c.isupper() for c in w.group(0)) and lead[-1:] not in ("", ".", "?", "!") and n not in _ORDINARY
                    and n not in _NOT_A_NAME and not lookup.state_of(n)
                    and not re.search(r"\b(?:in|near|around)(?:\s+[A-Z][\w'’.]*)*$", lead)):
                run.append(w.group(0))
            elif run:
                break
        name = " ".join(run)
    words = [w for w in lookup.norm(name).split() if w not in _STOP]
    return name if words and not lookup.state_of(name) else ""


def close_names(token, name):
    """Venues whose name holds every telling word of the one asked, searched with no location filter."""
    want = [w for w in lookup.norm(name).split() if w not in _STOP and w not in _TYPE_WORDS] or lookup.norm(name).split()
    out = {}
    for term in [lookup.norm(name)] + [" ".join(want)]:
        for c in _search(token, term):
            have = lookup.norm(c.get("name")).split()
            if all(any(lookup.sim(w, h) >= 0.9 for h in have) for w in want):
                out.setdefault(c.get("vendor_id"), c)
    return list(out.values())[:3]


def takes(token, user, text, history=()):
    """A counted free question from a free-value account is always written here (a name we cannot settle included)."""
    return True


def _not_settled(name, close, t0):
    """A reply with no answer in it: which venue did they mean, or we cannot find it. Not one of their questions."""
    name = " ".join(w if any(c.isupper() for c in w) else w.capitalize() for w in name.split())
    if close:
        lines = "\n".join("• %s%s." % (c["name"], ": %s" % _state_of_card(c) if c.get("state") else "") for c in close)
        text = "Which venue do you mean? Send me its full name.\n\n" + lines
    else:
        text = "I can't find a venue called %s on Tulle. Check the spelling or tell me the town." % name
    result = {"text": text, "cards": [no_description(free_mode.card(c)) for c in close], "chips": [], "more_cards": [],
              "search_filters": {}, "notes_saved": [], "widgets": [], "sources": [], "free_value": True, "upgrade_line": "",
              "price_locked": True}
    usage = {"model": "none", "input_tokens": 0, "cache_read_tokens": 0, "cache_write_tokens": 0, "output_tokens": 0,
             "tool_calls": 0, "turns": [], "tools_used": ["lookup:choices"], "categories": ["venue"],
             "latency_ms": int((time.time() - t0) * 1000)}
    return result, usage


def free_run(token, user, messages, history=(), progress=None):
    """(result, usage) shaped like agent.run's, for one free-account typed question."""
    t0 = time.time()
    question = next((m.get("content") for m in reversed(messages) if m.get("role") == "user"), "")
    question = question if isinstance(question, str) else ""
    import agent
    guests = agent.stated_guest_count(question) or _int(user.get("Wedding_Guest_Count"))
    shown = history_cards(history)
    try:
        saved = [c for c in _POOL.map(card_for, xano.saved_vendor_ids(user)[:6]) if c]
    except Exception:
        saved = []
    named = find_named(token, question, list(shown) + saved, states_of(user),
                       on_page=page().get("surface") == "venue" and bool(page().get("vendor_id")))
    cards, kind = page_cards(named)
    if not cards and not named and not (shown and _REFERS.search(question)):
        name = asked_name(question, named)
        if name:
            close = close_names(token, name)
            exact = [c for c in close if _name_words(c.get("name")) == _name_words(name)]
            if len(exact) == 1:      # the name as asked, held once: answer about it
                cards, kind = exact, "venue"
            elif close or re.search(r"\d", name) or len(name.split()) > 1:
                return _not_settled(name, close, t0)
    if not cards:
        if len(named) >= 2:
            cards, kind = named, "compare"
        elif named:
            cards, kind = named, "venue"
        elif shown and COMPARE_Q.search(question) and len(shown) >= 2:
            cards, kind = shown[:3], "compare"
        elif shown and (_REFERS.search(question) or PRICE_Q.search(question)) and not (_MORE.search(question) or _CITY.search(question)):
            cards, kind = shown[:1], "venue"
    if kind == "venue" and COMPARE_Q.search(question) and shown:
        other = [c for c in shown if c.get("vendor_id") != cards[0].get("vendor_id")]
        if other and re.search(r"\bcompare\b|\bversus\b|\bvs\b", question, re.I):
            cards, kind = cards + other[:1], "compare"
    cards = [c if c.get("address") else (card_for(c["vendor_id"]) or c) for c in cards]
    state = city = searched = found_where = ""
    found_total = 0
    if not cards:
        town = _CITY.search(question)
        town = town and lookup.norm(town.group(1)) not in lookup.US_STATES
        if (page().get("surface") == "discovery" or _WANTS_VENUES.search(question) or town) and not (_OTHER_VENDOR.search(question) and not _VENUE_WORDS.search(question)) \
                and not _ABOUT_PRICES.search(question):
            cards, state, city, searched, found_total, found_where = discover(token, user, question, guests,
                                                    exclude=[c.get("vendor_id") for c in shown])
            kind = "discovery"
        else:
            kind = "general"     # budgets, photographers, planning: no venue list they did not ask for
    byo = kind == "discovery" and bool(_BYO.search(question))
    if byo and cards:
        with ThreadPoolExecutor(max_workers=5) as ex:
            ok = list(ex.map(lambda c: "bring" in venue_facts(token, user, c, light=True)["catering"], cards))
        cards = [c for c, yes in zip(cards, ok) if yes][:3]
    price_q = bool(PRICE_Q.search(question))
    # a fresh pool: venue_facts submits to _POOL itself, and mapping it over the same pool could fill every worker
    with ThreadPoolExecutor(max_workers=3) as ex:
        facts = list(ex.map(lambda c: venue_facts(token, user, c, light=kind == "discovery"), cards[:3]))
    count, where = (0, "")
    if kind == "general":
        loc = xano.profile_of(user).get("Wedding_Location_Updated") or []
        states = said_states(question, [loc] if isinstance(loc, str) else loc)
        count, where = nearby_count(token, states[0]) if states else (0, "")
    elif kind == "discovery":
        count, where = (0, "") if byo else (found_total, found_where)     # the search total includes venues that limit caterers
    elif not any(f.get("pdf_count") for f in facts):
        count, where = nearby_count(token, facts[0]["state"] if facts else "")

    clarify = kind == "discovery" and not cards and not (state or city)
    lead, fact_kind, fact = "", "", ""
    if clarify:
        lead = "Which city or area are you looking in? I'll show venues there with real pricing on Tulle."
        line = ""
    else:
        if kind in ("discovery", "general"):
            fact_kind, fact = pick_fact(question, [], guests, count, where)
        else:
            fact_kind, fact = pick_fact(question, facts, guests, count, where)
        line = upgrade_line(question, facts if kind != "discovery" else [], guests, kind == "compare")
        if kind == "general":
            g = "%d guests" % guests if guests else "your guest count"
            line = ("Forever shows real photographer package prices near you." if re.search(r"photograph", question, re.I)
                    else "Forever shows what venues cost for your date and %s, so your budget starts from real figures." % g)
        if price_q:
            lead = "The price itself is in Forever."
        elif kind == "discovery" and cards:
            lead = "Here is what fits %s." % ("near " + city if city else "in " + _join(said_states(question, states_of(user))[:2] or [state]))
        if kind == "discovery" and not cards:
            lead = "I couldn't find a venue that matches all of that there; try one fewer condition."
    table = compare_lines(facts) if kind == "compare" else ""
    if kind == "discovery" and cards:
        table = "\n".join("• %s: %s%s. Prices are in Forever." % (
            f["name"], ("seats %d; " % f["seats"]) if f.get("seats") else "", _place(f)) for f in facts)

    def assemble(sentences):
        answer = " ".join(([lead] if lead else []) + sentences)
        if not answer and kind == "general":
            answer = "I can help you narrow venues by guest count, catering rule and setting."
        return "\n\n".join(b for b in (answer, clean_block(table), clean_block(fact)) if b)

    usage = {"model": config.MODEL, "input_tokens": 0, "cache_read_tokens": 0, "cache_write_tokens": 0, "output_tokens": 0,
             "tool_calls": 0, "turns": [], "tools_used": ["lookup:choices"] if clarify else ["free_value"],
             "categories": ["venue"]}
    result = {"cards": [], "chips": [], "more_cards": [], "search_filters": {}, "notes_saved": [], "widgets": [],
              "sources": [], "free_value": True, "upgrade_line": clean_block(line), "price_locked": True}
    live = progress is not None and hasattr(progress, "full_answer") and (full_answers.first_words_for(user) or fast_on(user))
    if live:
        progress.full_answer(lambda words: words)
        if lead:
            progress.text(lead)
    sentences = []
    # A price question gets the plain first sentence and ONE useful thing, no padding: the venue's fact, the venues that
    # fit, or the count where they asked. Only when none of those exists does the model add one sentence.
    if kind == "general" and re.search(r"\b(?:split|allocate|breakdown)\b", question, re.I):
        fact = ""     # a budget split gets one practical point, not a count of venues
    plain_price = price_q and not clarify and (bool(fact) or (kind == "discovery" and bool(cards)))
    if price_q and kind == "discovery":
        fact = fact if not cards else ""
    if not clarify and not plain_price and (kind != "discovery" or cards):
        allowed = _numbers(facts) + [guests, count, 25]
        room = 1 if price_q else 2 if lead else 3
        payload = json.dumps({"QUESTION": question, "PAGE": page().get("surface") or "", "GUESTS": guests or None,
                              "SEARCHED_FOR": searched, "FACTS": model_facts(facts), "ALREADY_SHOWN": fact}, ensure_ascii=False)

        def on_text(buf):
            m = re.search(r"^.*(?:[.!?](?=\s)|\n)", buf, re.S)
            if live and m:
                part = clean_model(m.group(0), allowed, room, facts or None)
                if part:
                    progress.text(" ".join(([lead] if lead else []) + part))

        try:
            text, msg = _stream_answer(payload, SYSTEM + (PRICE_EXTRA if price_q else ""), on_text)
            u = msg.usage
            usage.update(model=getattr(msg, "model", config.MODEL) or config.MODEL, input_tokens=u.input_tokens or 0,
                         output_tokens=u.output_tokens or 0,
                         cache_read_tokens=getattr(u, "cache_read_input_tokens", 0) or 0,
                         cache_write_tokens=getattr(u, "cache_creation_input_tokens", 0) or 0)
            sentences = clean_model(text, allowed, room, facts or None)
        except Exception as e:
            if not facts:
                raise
            print("value: model failed, facts only:", repr(e)[:160])
        if facts and _INCLUDE_Q.search(question) and not any(f.get("included_in_rental") for f in facts):
            sentences = ["Tulle doesn't have the list of what's included yet."] + sentences[:max(0, room - 1)]
        if not sentences and facts and kind == "venue":
            f = facts[0]
            sentences = [s for s in ["%s is in %s." % (f["name"], _place(f)) if _place(f) else "",
                                     "It seats up to %d." % f["seats"] if f.get("seats") else "",
                                     "At this venue %s." % f["catering"] if f.get("catering") else ""] if s][:room]
    result["text"] = assemble(sentences)
    # A reply with no answer in it is not one of their three: the clarification rule (not counted).
    nothing = (kind == "discovery" and not cards) or (not fact and not table and not cards and not sentences) \
        or (kind == "general" and not fact and all(_DONT_HAVE.search(s) for s in sentences))
    if nothing:
        usage["tools_used"] = ["lookup:choices"]
    reasons = {f["vendor_id"]: ("Seats up to %d" % f["seats"]) if f.get("seats") else "" for f in facts}
    result["cards"] = [dict(no_description(free_mode.card(c)), reason=reasons.get(c.get("vendor_id"), "")) for c in cards[:3]]
    usage["latency_ms"] = int((time.time() - t0) * 1000)
    return result, usage


# ---------------------------------------------------------------- Forever: shape, nudge, page words

SHAPE_RULE = (
    "\n\nCOMPARISONS AND BUDGET (these override other layout rules): when you compare venues, write one line per venue, "
    "each starting \"• Name:\", with the same parts in the same order: total (say estimate), seats, catering rule, one difference. "
    "No other list. When they ask about their budget and have stated one, give both as two numbers on their own, "
    "\"Your budget: $X. Name total: $Y.\", and never say over, under, within, fits, good or bad about it.")


def wants_shape(question):
    return bool(COMPARE_Q.search(question or "") or re.search(r"\bbudget\w*|\bafford\w*", question or "", re.I))


NUDGE_SAVE = "Save the ones you like with the heart to keep them side by side."
NUDGE_WEDDING = "Add your pick to Build my Wedding to see it against your budget."


def nudge(text, question, cards, history):
    """One line, at most once in a chat, only when there is a venue on screen and it fits. Returns the text."""
    if not cards or any(NUDGE_SAVE in str(t.get("text") or "") or NUDGE_WEDDING in str(t.get("text") or "")
                        for t in history or ()):
        return text
    if re.search(r"\bsav(?:e|ed)\b|\bmy wedding\b", question or "", re.I):
        return text
    if re.search(r"\bbudget\w*|\bafford\w*", question or "", re.I):
        line = NUDGE_WEDDING
    elif len(cards) >= 2:
        line = NUDGE_SAVE
    else:
        return text
    return (str(text or "").rstrip() + "\n\n" + line).strip()


def page_note(cards, kind):
    p = page()
    if kind == "compare":
        return ("PAGE: the couple has compare open for %s. Compare those venues; never ask which ones." %
                ", ".join("%s (vendor_id %s)" % (c["name"], c["vendor_id"]) for c in cards))
    if kind == "venue":
        return ("PAGE: the couple is on the venue page of %s (vendor_id %s). Answer about this venue first; never ask which "
                "venue." % (cards[0]["name"], cards[0]["vendor_id"]))
    if p.get("surface") == "discovery":
        return ("PAGE: Discovery. Help them find places: ask at most one narrowing question, and only if you cannot search "
                "without it; otherwise show venue cards now.")
    return ""
