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
    if len(p.get("compare_ids") or []) >= 2:
        cards = [c for c in _POOL.map(card_for, p["compare_ids"]) if c]
        if len(cards) >= 2:
            return cards, "compare"
    if p.get("surface") == "venue" and p.get("vendor_id") and not named:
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
_PLACE_BEFORE = re.compile(r"\b(?:in|near|around|outside of|outside)\s+$", re.I)


def _chunks(text):
    """Runs of words that could be a venue's name: what is left between the ordinary words of a question."""
    words = re.findall(r"[A-Za-z0-9&'’.]+", str(text or ""))
    out, run, start = [], [], 0
    low = str(text or "")
    pos = 0
    for w in words + [""]:
        at = low.find(w, pos) if w else len(low)
        pos = at + len(w)
        plain = lookup.norm(w)
        ordinary = not w or not plain or all(t in _STOP for t in plain.split()) or plain.isdigit()
        if not ordinary:
            if not run:
                start = at
            run.append(w.strip("."))
            continue
        if run:
            phrase = " ".join(run)
            if not _PLACE_BEFORE.search(low[:start]) and not lookup.state_of(phrase) and len(lookup.norm(phrase)) >= 4:
                out.append(phrase)
            run = []
    return out[:4]


def _resolve(token, phrase):
    try:
        found = xano.name_search(phrase, token)
    except Exception:
        return None
    want = [t for t in lookup.norm(phrase).split() if t != "the"]
    best, score = None, 0.0
    for c in found[:12]:
        name = lookup.norm(c.get("name")).split()
        s = lookup.score(phrase, c.get("name"), v2=True)
        holds = all(any(lookup.sim(w, n) >= 0.9 for n in name) or w in "".join(name) for w in want)
        if len(want) == 1 and not phrase[:1].isupper() and [t for t in name if t not in lookup.GENERIC] != want:
            continue        # "work" is not "Bell Works": one lower-case word must be the venue's whole name
        if holds and s > score:
            best, score = c, s
    return best if score >= 0.75 else None


def find_named(token, text, known=()):
    """Cards of the venues this message names, in the order named (at most 3). known: cards already in the chat or saved."""
    t = " %s " % lookup.norm(text)
    hits = []
    for c in known:
        n = lookup.norm(c.get("name"))
        short = " ".join(w for w in n.split() if w not in lookup.GENERIC)
        for key in (n, short):
            if len(key) >= 4 and " %s " % key in t:
                hits.append((t.index(" %s " % key), c))
                break
    parts = [p for p in _chunks(text)
             if not any(lookup.norm(p) in lookup.norm(c.get("name")) or lookup.norm(c.get("name")) in lookup.norm(p)
                        for _, c in hits)]
    for p, c in zip(parts, _POOL.map(lambda x: _resolve(token, x), parts)):
        if c:
            at = t.find(lookup.norm(p))
            hits.append((at if at >= 0 else 999, c))
    out, seen = [], set()
    for _, c in sorted(hits, key=lambda x: x[0]):
        if c.get("vendor_id") and c["vendor_id"] not in seen:
            seen.add(c["vendor_id"])
            out.append(c)
    return out[:3]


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
    r"(?:over|under|above|below|within|less than|more than)\s+\$?\d[\d,.]*\s?k?\b(?!\s*(?:guests|people)))|\$", re.I)
COMPARE_Q = re.compile(r"\b(?:compare|comparison|versus|vs\.?|which (?:one |of )|difference between|cheaper|better)\b|\bor\b.*\?", re.I)
_CATER_Q = re.compile(r"\b(?:cater\w*|food|drinks?|bar|byo\w*|alcohol|menu|kitchen)\b", re.I)
_INCLUDE_Q = re.compile(r"\b(?:includ\w*|covers?|comes with|what do (?:you|we|i) get)\b", re.I)
_REFERS = re.compile(r"\b(?:it|its|that|this|there|they|their|them|those|these|one|ones|which)\b", re.I)
_MORE = re.compile(r"\b(?:more|other|another|else)\b", re.I)


# ---------------------------------------------------------------- facts, never an amount

def _clean_text(s, limit=300):
    """Stored prose with every sentence that holds an amount or price words taken out."""
    out = " ".join(x for x in textsplit.split(str(s or ""))
                   if not free_mode.has_price_talk(x) and not free_mode.has_amount(x))
    return out[:limit]


def _int(v):
    try:
        return int(float(v))
    except (TypeError, ValueError):
        return 0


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
    catering = ("catering is in-house (no outside caterer)" if low.startswith("all") else
                "you can bring an outside caterer" if ("semi" in low or "raw" in low) else "")
    address = str(card.get("address") or "")
    town = address.split(",")[-2].strip() if address.count(",") >= 2 else ""
    vt = card.get("venue_type")
    vt = ", ".join(vt) if isinstance(vt, list) else str(vt or "")
    if "inclusive" in vt.lower() or "raw space" in vt.lower():
        vt = str(about.get("venue_type") or "")
    own = [_LINE_WORDS[str(l.get("line") or "").lower()] for l in panel.get("lines") or []
           if l.get("source") == "venue" and str(l.get("line") or "").lower() in _LINE_WORDS]
    return {"vendor_id": vid, "name": card.get("name"), "town": town, "state": card.get("state") or "",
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


def pick_fact(question, facts, guests, count=0, where=""):
    """Exactly one fact that bears on the question and is not a price, as (kind, sentence)."""
    count_fact = ("count", "%d venue%s %s %s real pricing on Tulle." % (count, "" if count == 1 else "s", where, "has" if count == 1 else "have")) if count and where else ("", "")
    if not facts:
        return count_fact
    f = facts[0]
    if len(facts) > 1:
        have = ["%d for %s" % (x["pdf_count"], x["name"]) for x in facts if x.get("pdf_count")]
        if have:
            return "pdfs", "Tulle holds pricing PDFs from couples for these: %s." % ", ".join(have)
        return count_fact
    seats = f.get("seats")
    if f.get("covers") and (_INCLUDE_Q.search(question) or PRICE_Q.search(question)):
        return "covers", "Tulle has %s's own figures for %s." % (f["name"], _join(f["covers"]))
    s = _pdf_fact(f)
    if s:
        return "pdfs", s
    if guests and seats:
        return ("fit", "Your %d guests fit: %s seats up to %d." % (guests, f["name"], seats) if guests <= seats
                else "%s seats up to %d, fewer than your %d guests." % (f["name"], seats, guests))
    return count_fact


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
        bits = [("seats %d" % f["seats"]) if f.get("seats") else "seating not on file",
                f.get("catering") or "catering rule not on file",
                "outdoor ceremony space" if f.get("outdoor_ceremony") else "no outdoor ceremony space on file",
                _place(f) or "location not on file"]
        style = (f.get("style") or f.get("setting") or "").split(",")[0].strip()
        if style:
            bits.insert(2, style.lower())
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


def clean_model(text, allowed_numbers=(), limit=3):
    """The model's sentences for a free couple: no price, money, rank or pointer word, no amount in any form, and no
    number that is not a fact we gave it."""
    ok = {int(n) for n in allowed_numbers if n}
    out = []
    for line in str(text or "").split("\n"):
        for s in textsplit.split(line):
            s = s.strip().strip("*").strip()
            if not s or s.endswith("?") or _RANK.search(s) or _POINTER.search(s) or full_answers.judges(s):
                continue
            if free_mode.has_amount(s) or free_mode.has_price_talk(s):
                continue
            nums = [int(x.replace(",", "")) for x in re.findall(r"\d[\d,]*", s)]
            if any(n not in ok for n in nums):
                continue
            out.append(free_mode.soften_fit(s)[0])
    return out[:limit]


def clean_block(s):
    """A code-built block: never an amount."""
    return "" if ("$" in s or any(free_mode.has_amount(x) for x in textsplit.split(s))) else s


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
_OTHER_VENDOR = re.compile(r"\b(?:photograph\w*|videograph\w*|florists?|flowers?|dj|djs|band|bands|caterers?|hair|makeup|planner)\b", re.I)
_CITY = re.compile(r"\b(?:in|near|around)\s+([A-Z][A-Za-z.'-]+(?:\s+[A-Z][A-Za-z.'-]+){0,2})")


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
    models = (["Raw Space", "Semi-Inclusive"] if re.search(r"bring (?:our|my|your) own|outside cater|byo", low)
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
            where = "in %s that match" % states[0]
        found, total = r["venues"], r.get("total_matches") or 0
    except Exception as e:
        print("value: search failed:", repr(e)[:160])
        return [], states[0] if states else "", city, "failed", 0, ""
    found = [v for v in found if v.get("vendor_id") not in set(exclude)]
    filters = ", ".join(types + vibes + models + (["outdoor ceremony space"] if kw["outdoor_ceremony"] else []))
    return found[:3], states[0] if states else "", city, filters or "venues", total, where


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
    named = find_named(token, question, list(shown) + saved)
    cards, kind = page_cards(named)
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
        if (page().get("surface") == "discovery" or _WANTS_VENUES.search(question) or town) and not _OTHER_VENDOR.search(question):
            cards, state, city, searched, found_total, found_where = discover(token, user, question, guests,
                                                    exclude=[c.get("vendor_id") for c in shown])
            kind = "discovery"
        else:
            kind = "general"     # budgets, photographers, planning: no venue list they did not ask for
    price_q = bool(PRICE_Q.search(question))
    # a fresh pool: venue_facts submits to _POOL itself, and mapping it over the same pool could fill every worker
    with ThreadPoolExecutor(max_workers=3) as ex:
        facts = list(ex.map(lambda c: venue_facts(token, user, c, light=kind == "discovery"), cards[:3]))
    count, where = (0, "")
    if kind == "general":
        loc = xano.profile_of(user).get("Wedding_Location_Updated") or []
        states = [s for s in ([loc] if isinstance(loc, str) else loc) if s and s != "Not Sure"]
        count, where = nearby_count(token, states[0]) if states else (0, "")
    elif kind == "discovery":
        count, where = found_total, found_where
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
            who = _join([f["name"] for f in facts]) if facts and kind != "discovery" else ""
            lead = ("Prices are part of Forever, so here is what else matters about %s." % who if who
                    else "Prices are part of Forever, so here is the rest." if kind == "general"
                    else "Prices are part of Forever, so here is what fits apart from price.")
        elif kind == "discovery" and cards:
            lead = "Here is what fits in %s." % (city or state)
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
    if not clarify and (kind != "discovery" or cards):
        allowed = _numbers(facts) + [guests, count, 25]
        room = 2 if (price_q or lead) else 3
        payload = json.dumps({"QUESTION": question, "PAGE": page().get("surface") or "", "GUESTS": guests or None,
                              "SEARCHED_FOR": searched, "FACTS": facts, "ALREADY_SHOWN": fact}, ensure_ascii=False)

        def on_text(buf):
            m = re.search(r"^.*(?:[.!?](?=\s)|\n)", buf, re.S)
            if live and m:
                part = clean_model(m.group(0), allowed, room)
                if part:
                    progress.text(" ".join(([lead] if lead else []) + part))

        try:
            text, msg = _stream_answer(payload, SYSTEM + (PRICE_EXTRA if price_q else ""), on_text)
            u = msg.usage
            usage.update(model=getattr(msg, "model", config.MODEL) or config.MODEL, input_tokens=u.input_tokens or 0,
                         output_tokens=u.output_tokens or 0,
                         cache_read_tokens=getattr(u, "cache_read_input_tokens", 0) or 0,
                         cache_write_tokens=getattr(u, "cache_creation_input_tokens", 0) or 0)
            sentences = clean_model(text, allowed, room)
        except Exception as e:
            if not facts:
                raise
            print("value: model failed, facts only:", repr(e)[:160])
        if not sentences and facts and kind == "venue":
            f = facts[0]
            sentences = [s for s in ["%s is in %s." % (f["name"], _place(f)) if _place(f) else "",
                                     "It seats up to %d." % f["seats"] if f.get("seats") else "",
                                     "At this venue %s." % f["catering"] if f.get("catering") else ""] if s][:room]
    result["text"] = assemble(sentences)
    reasons = {f["vendor_id"]: ("Seats up to %d" % f["seats"]) if f.get("seats") else "" for f in facts}
    result["cards"] = [dict(free_mode.card(c), reason=reasons.get(c.get("vendor_id"), "")) for c in cards[:3]]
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
