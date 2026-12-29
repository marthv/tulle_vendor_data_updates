"""Location and price reports from #feedback (spec 2026-12-27, slice 4 step 2). Both OFF by default.

LOCATION (FEEDBACK_LOCATION_FIX=1): a report that a venue's state, city or address is wrong -> a card with before and
after, offered only when the venue's own PDF prints one full address on the same page as the venue's name. Approve writes
through the listing edit that already exists (stage + apply), reads every field back, and can be undone. Dry run unless
LOCATION_FIX_DRY_RUN=0 (and VENDOR_EDIT_DRY_RUN=0). The map pin has no write, so it is never changed.
PRICE (FEEDBACK_PRICE_CARD=1): PROPOSE ONLY. There is no price write; the card has no Approve.
The listing is always the ID in the post. The couple's words are never repeated. No model call."""
from __future__ import annotations

import logging
import re
import time

import config
import dedupe
import trends
import wrong_pdf as wp
import xano_search
from cards import esc

log = logging.getLogger("slack_qa.data_fix")
LOCATION, PRICE = "location_fix", "price_report"
ACTION_LOC_EDIT = "tb_loc_edit"
NO_ID = re.compile(r"reported an issue with (?P<vendor>[^\n(]{3,120}?)\s*\.?\s*Details:\s*(?P<details>.+)", re.S | re.I)
STATE_WORD = "|".join(sorted(wp.STATES.values(), key=len, reverse=True))
LOC_RX = re.compile(r"(?:wrong|incorrect)\s+(?:state|city|town|address|location)|(?:address|location|state|city)\s+(?:is\s+|listed\s+is\s+)?"
                    r"(?:wrong|incorrect|off)|(?:is|it'?s)\s+(?:actually\s+)?(?:located\s+)?in\s+(?:" + STATE_WORD + r")\b|"
                    r"\bnot\s+in\s+(?-i:[A-Z][a-z]+)|\bon\s+the\s+map\b|wrong\s+pin|shows?\s+up\s+in\b|\b(?:near\s+me|too\s+far|far\s+from)\b|"
                    r"\b(?-i:[A-Z][a-z]+)\s+not\s+(?:" + STATE_WORD + r")\b|show(?:s|ing)\s+up\s+(?:on|in)\b[^.]{0,30}\bmap\b",
                    re.I)
VAGUE = re.compile(r"\b(?:near\s+me|near\s+us|too\s+far|far\s+from)\b", re.I)
NOT_ITS = re.compile(r"\b(?:office|corporate|headquarters|hq|mailing|owne[dr]|managed?|management|llc|inc|group|hospitality|"
                     r"caterer|catering|hotel|partner|nearby)\b", re.I)          # an address under such a line is not the venue's own
PIN_ONLY = re.compile(r"\b(?:pin|map)\b", re.I)
PRICE_RX = re.compile(r"(?:price|prices|pricing|cost|fee|rate|minimum|quote)[^.]{0,60}(?:wrong|incorrect|old|outdated|out\s+of\s+date|"
                      r"increased|changed|higher|lower|not\s+accurate|inaccurate)|(?:wrong|incorrect|old|outdated)\s+"
                      r"(?:price|prices|pricing|cost|fee|rate)|\binaccurate\s+(?:price|prices|pricing)|^\W*(?:out\s+of\s+date|outdated)\W*$|"
                      r"\b20\d\d\s+(?:pricing|prices),?\s+not\s+20\d\d|double[\s-]+count", re.I)
# the report disputes no particular figure, so "every stored figure is printed in the file" answers it
GENERAL = re.compile(r"out\s+of\s+date|outdated|^\W*inaccurate\s+pric\w*\W*$|double[\s-]+count", re.I)
MAPPISH = re.compile(r"\b(?:map|pin|pinning)\b|show(?:s|ing)?\s+up\b|\bstate\s+is\s+(?:wrong|incorrect)|\b(?-i:[A-Z][a-z]+)\s+not\s+[A-Z]", re.I)
ABOUT_ADDRESS = re.compile(r"\b(?:address|city|town|street|zip)\b", re.I)
NO_PRICE = re.compile(r"\bno\s+(?:useful\s+|real\s+)?pric", re.I)
FULL_ADDR = re.compile(r"(\d{1,6}[ \t]+[A-Za-z0-9 .'#-]{2,40}?)[ \t]*[,\n|•·]\s*([A-Z][A-Za-z .'-]{1,29}),[ \t]*([A-Z]{2})[ \t]+(\d{5})\b")
# stored price column -> (what it is, words a PDF line must have to be about it)
FIELDS = {"Venue_Fee_on_a_Peak_Season_Saturday": ("venue fee, peak Saturday", r"rental|venue fee|site fee|facility fee"),
          "Package_Price": ("package price", r"package"),
          "Per_Person_Food_and_Beverage_on_a_Peak_Season_Saturday": ("food and drink per guest", r"per person|per guest|/\s?(?:person|guest)|\bpp\b"),
          "Food_and_Beverage_Min_on_a_Peak_Season_Saturday": ("food and drink minimum", r"minimum|\bmin\b"),
          "Hourly_Rate": ("hourly rate", r"per hour|hourly|/\s?h(?:ou)?r")}
AMOUNT = re.compile(r"\$\s?(\d[\d,]*(?:\.\d\d)?)")
EURO = re.compile(r"[€£]\s?(\d{1,3}(?:[.,]\d{3})+|\d+)|\b(\d{1,3}(?:[.,]\d{3})+|\d+)\s?€")
YEAR = re.compile(r"\b20[2-3]\d\b")
# the only words a price line or the heading above it may have, besides the stored space's or the listing's own name
PLAIN = set("""saturday saturdays rental venue fee site facility price prices pricing rate rates peak season wedding weddings the a an
for of our per person guest hour hourly hr pp package food beverage drink and minimum min is usd plus tax""".split())
TOUCHES = ("*A correction would touch:* the price row (table 36 Extracted PDF Data) and its copy in venue_pricing (table "
           "37); the listing's filter figures flt_min_venue_fee, flt_max_venue_fee, flt_min_ppfb, flt_max_ppfb, "
           "flt_min_fbmin, flt_max_fbmin and flt_glance (fn21); venue_spaces (table 62, fn54); market and state benchmarks "
           "and so the percentile position (fn55 / fn20, and fn49 for photography and entertainment, nightly); price by date (fn178, fn180); the saved list and "
           "comparison prices (ep74, ep149); search results, map and the Railway index (ep119, ep121, ep318); the sign-up "
           "preview (ep309), the price rows on the listing (ep142, ep173) and the vendor portal (ep246, ep254); and what the "
           "Price Report (fn56 via ep230, and ep231 stored 4 h) and the Assistant (stored 12 h) then show.")


def classify(details: str) -> str | None:
    if PRICE_RX.search(details) and not NO_PRICE.search(details):
        return "price"
    if re.search(r"\b(?:pdf|pric\w*)\b", details, re.I):
        return None
    return "location" if LOC_RX.search(details) else None


def handle(watcher, ev: dict, text: str) -> str | None:
    """None = not ours (the usual path runs)."""
    m = trends.ISSUE.search(text or "")
    m2 = None if m else NO_ID.search(text or "")
    if not (m or m2):
        return None
    details = " ".join((m or m2).group("details").split())
    kind = classify(details)
    if not kind or not (config.feedback_location_fix() if kind == "location" else config.feedback_price_card()):
        return None
    if not wp.couple_report(ev, text):
        return None if ev.get("user") else f"feedback:{kind}:team-or-test"
    store, today = watcher.store, time.strftime("%Y-%m-%d", time.gmtime())
    if store.meta(f"fb_seen:fb:{ev['channel']}:{ev['ts']}"):
        return "feedback:already-proposed"
    if watcher._used_today(today) >= config.feedback_daily_cap():
        return "feedback:daily-cap"

    def ask(said: str) -> str:
        store.set_meta(f"fb_seen:fb:{ev['channel']}:{ev['ts']}", today)
        watcher._reply(ev, f"{kind.title()} report: {said}", today)
        return f"feedback:{kind}:asked"
    said = (m or m2).group("vendor").strip()
    rows = watcher.directory.rows()
    same = [r for r in rows if dedupe.norm(r.get("Name")) == dedupe.norm(said)]
    if not m:
        ids = ", ".join(esc(r.get("Vendor_ID")) for r in same[:8]) or "none by that name"
        return ask(f"the post has no listing ID, so I have not picked one. Listings with that name: {ids}.")
    vid = m.group("vid").upper()
    hits = watcher.directory.resolve(vid)
    if len(hits) != 1:
        return ask(f"I can't find {vid} as one listing (merged or removed?). Which listing is meant?")
    listing = hits[0]
    if said.lower() in ("undefined", "null"):
        said, same = "", []
    a, b = set(wp._words(listing.get("Name"))) - wp.GENERIC, set(wp._words(said)) - wp.GENERIC
    own = dedupe.norm(listing.get("Name"))
    if (a and b and not a & b) or (said and dedupe.norm(said) != own and any(r is not listing for r in same)):
        return ask(f"the report's venue name does not match {vid} ({esc(listing.get('Name'))}). Which listing is meant?")
    if kind == "location":
        if VAGUE.search(details) and not re.search(rf"\b(?:{STATE_WORD}|state|city|address)\b", details, re.I):
            return ask(f"the report on {vid} doesn't say what is wrong. Which state, city or address should it be?")
        city = lambda r: dedupe.city(str(r.get("Address") or ""))
        for r in same:
            if r.get("Vendor_ID") != vid and city(r) and city(r) != city(listing) and re.search(rf"\b{re.escape(city(r))}\b", details, re.I):
                return ask(f"the city in the report matches {esc(r.get('Vendor_ID'))}, not {vid}, and both have this name. "
                           "Which is meant?")
    try:
        visible = wp.shown(wp.pdf_rows(watcher.xano, vid))
        pr = location_card(watcher, listing, details, visible) if kind == "location" else price_card(watcher.xano, listing, visible, details)
    except Exception as e:  # noqa: BLE001 - no read = no card
        log.warning("%s report read failed: %s", kind, type(e).__name__)
        return ask(f"I could not read what we hold for {vid} just now, so nothing is proposed.")
    pkind = LOCATION if kind == "location" else PRICE
    p = store.create(pkind, pr["title"], pr["plain"]["headline"], pr["plain"]["why"], pr["plain"]["happens"], pr["payload"],
                     key=f"{kind}:{vid}", source=f"fb:{ev['channel']}:{ev['ts']}", plain=pr["plain"])
    store.set_meta(f"fb_seen:fb:{ev['channel']}:{ev['ts']}", today)
    if p is None:
        watcher._reply(ev, f"Another {kind} report on {vid}. There is already a card for it.", today)
        return f"feedback:{kind}:already-carded"
    from interactions import post_proposal
    res = post_proposal(watcher.slack, store, ev["channel"], p, thread_ts=ev["ts"])
    return f"feedback:{kind}:proposed" + ("" if res.get("ok") else f":post-failed:{res.get('error')}")


def _card(listing: dict, what: str, seen: list[str], lines: list[str], payload: dict) -> dict:
    vid, name = str(listing.get("Vendor_ID")), esc(listing.get("Name"))
    head = f"*{what}* · {name} ({vid})\nA couple reports it (unverified)."
    return {"title": f"{name} ({vid}): {what.lower()}"[:140],
            "plain": {"headline": head, "why": "*What I checked*\n" + "\n".join(seen), "happens": "\n".join(lines)},
            "payload": dict(payload, vendor_id=vid)}


# --- location ----------------------------------------------------------------------------------------------------
def _states_said(details: str, stored: set) -> set:
    """States the report says the venue IS in ("not in X" and the stored one, when another is named too, are left out)."""
    said = {s for s in wp.STATES.values() if re.search(rf"(?<!not in )(?<!not )\b{s}\b", details, re.I)}
    said |= {wp.STATES[c] for c in re.findall(r"(?:\b[Ii]n|\b[Bb]e|\b[Tt]o|,)\s+([A-Z]{2})\b", details) if c in wp.STATES}
    return (said - stored) or said


# the words a "not <State>" report may use without naming somewhere else
NOT_A_PLACE = set("""this that the a an venue listing it its is isn t s are be being not but and or in on of at to for from as
with has have here there map pin pinned pinning pins show shows showing shown up location located state listed wrong incorrect
please fix put place says say actually""".split())


def _names_elsewhere(listing: dict, details: str, stored: set, denied: set) -> bool:
    """True when a word of the report could be a place other than the listing's own or the state it rules out."""
    known = " ".join([str(listing.get("Name") or ""), dedupe.city(str(listing.get("Address") or "")), *stored, *denied])
    codes = {c.lower() for c, s in wp.STATES.items() if s in stored | denied}
    return bool(set(re.findall(r"[a-z]+", details.lower())) - NOT_A_PLACE - set(re.findall(r"[a-z]+", known.lower())) - codes)


def already_says(listing: dict, details: str, stored: set) -> str:
    """The sentence when the listing already holds what a map-style report asks for, else "". Never for a report about
    the address or city: the right state says nothing about those."""
    if not stored or ABOUT_ADDRESS.search(details) or not MAPPISH.search(details):
        return ""
    def named(pre: str) -> set:
        out = {s for s in wp.STATES.values() if re.search(rf"{pre}\s+{s}\b", details, re.I)}
        return out | {wp.STATES[c] for c in re.findall(rf"(?i:{pre})\s+([A-Z]{{2}})\b", details) if c in wp.STATES}
    is_in = named(r"(?<!not )\b(?:is|it'?s)\s+(?:actually\s+)?(?:located\s+)?in")
    denied = named(r"\bnot(?:\s+in)?")
    city = dedupe.city(str(listing.get("Address") or ""))
    other_city = re.search(r"\bin\s+(?-i:([A-Z][a-z]+))", details)
    if other_city and other_city.group(1).lower() not in city and \
            not any(other_city.group(1).lower() in s for s in wp.STATES.values()):
        return ""
    now = esc(str(listing.get("State") or ""))
    if denied & stored:
        return ""
    if is_in and is_in <= stored:
        return f"The listing already says State “{now}”, which is where the report says it is."
    if not is_in and denied and not _names_elsewhere(listing, details, stored, denied):
        return f"The listing says State “{now}”, not the state the report rules out."
    return ""


def location_card(watcher, listing: dict, details: str, visible: list[dict]) -> dict:
    name = str(listing.get("Name") or "")
    core = set(w for w in wp._words(name) if w not in wp.GENERIC) or set(wp._words(name))
    old_addr, old_state = str(listing.get("Address") or ""), str(listing.get("State") or "")
    seen = [f"• listing: State “{esc(old_state or '(empty)')}”, Address “{esc(old_addr or '(empty)')}”"]
    stored = {wp.STATES.get(t.strip().upper(), t.strip().lower()) for t in old_state.split(",") if t.strip()}
    found, others = {}, 0
    for r in visible[:4]:
        got = wp.file_text(r)
        if got["state"] != "text":
            seen.append(f"• {wp.label(r)}: I could not read its text")
            continue
        for n, page in enumerate(got["text"].split("\f"), 1):
            for hit in FULL_ADDR.finditer(page):
                street, town, st, zip_ = hit.groups()
                above = [x for x in page[:hit.start()].split("\n") if x.strip()][-2:]      # the lines the address stands under
                if st not in wp.STATES:
                    continue
                addr = f"{' '.join(street.split())}, {' '.join(town.split())}, {st} {zip_}"
                if above and core <= set(wp._words(above[-1])) and not NOT_ITS.search(" ".join(above)):
                    found.setdefault(addr, (st, f"{wp.label(r)} page {n}"))
                else:
                    others += 1
                    seen.append(f"• {wp.label(r)} page {n} has an address, but not directly under this venue's name")
    seen += [f"• {w} prints “{esc(a)}”" for a, (_s, w) in list(found.items())[:4]]
    seen.append("• not checked: the venue's website, and the map pin (I can't turn a pin into a state)")
    said = _states_said(details, stored)
    changes, verdict = [], "unsure"
    if len(found) == 1 and not others:
        addr, (st, _w) = next(iter(found.items()))
        key = lambda a: (re.match(r"\s*(\d+)\s+(\w+)", (a or "").lower()), re.findall(r"\b\d{5}\b", a or "")[-1:])
        (m1, z1), (m2, z2) = key(addr), key(old_addr)
        same = bool(m2) and m1.group(1, 2) == tuple(x for x in m2.group(1, 2)) and z1 == z2
        state = wp.STATES[st]
        state_same = state in stored
        town = dedupe.city(addr)
        agrees = state in said or bool(town and re.search(rf"\b{re.escape(town)}\b", details, re.I)) or \
            bool(re.search(rf"\b{m1.group(1)}\s+{m1.group(2)}\b", details, re.I))
        if same and state_same:
            verdict = "match"                      # the file prints what we store, whatever the report says
        elif said and state not in said:
            seen.append("• the report and the file point to different states")
        elif not agrees:
            seen.append("• the report does not name the place this file prints, and the file may be out of date")
        else:
            verdict = "other"
            if not state_same:
                import vendor_actions as va
                new_state = va.clean_state(state, watcher.directory.rows())
                if new_state:
                    changes.append({"field": "State", "old_value": old_state, "new_value": new_state})
                else:
                    verdict = "unsure"
            if not same and verdict == "other":
                changes.append({"field": "Address", "old_value": old_addr, "new_value": addr})
    pin = "The map pin is not changed: there is no write for it."
    if verdict == "other" and changes:
        lines = ["*Proposal:*"] + [f"• {c['field']}: before “{esc(c['old_value'] or '(empty)')}”, after “{esc(c['new_value'])}”" for c in changes]
        lines += [f"Also changes: the state filter and searches by state, and the address on the venue's page. {pin} "
                  "Searches can show the old value for up to a day.", "*Confidence:* likely (the venue's own file)"]
    elif not changes and not others and len(found) <= 1 and already_says(listing, details, stored) \
            and (verdict == "match" or not found):
        lines = [f"*Proposal:* no listing change. {already_says(listing, details, stored)} If a map shows it somewhere "
                 "else, that is the map pin, which I can't check or change.", "*Confidence:* likely (the listing's own fields)"]
    elif verdict == "match":
        lines = ["*Proposal:* none. The file prints the address we already store, but it may be older than a move, so I can't "
                 "tell whether the report is right. Use Edit to type a new value. " + pin, "*Confidence:* cannot tell"]
    else:
        lines = ["*Proposal:* none. I can't tell what the right location is from what we hold. Use Edit to type it. " + pin,
                 "*Confidence:* cannot tell"]
    return _card(listing, "Location report", seen, lines,
                 {"changes": changes, "no_approve": verdict != "other" or not changes})


def edit_help(clicks, p: dict, chan: str, thread) -> str:
    clicks.slack.post_message(chan, "To type the value yourself, reply in this thread: `@Tulle Bot change state to <state>` or "
                              "`@Tulle Bot change address to <full address>`. That makes its own card with Approve and Undo.",
                              thread_ts=thread or p.get("ts"))
    return "location:edit-help"


def _row(xano, vid: str) -> dict:
    return next(iter(xano_search.search(xano, 11, "Vendor_ID", [vid])), {})


def not_as(xano, payload: dict, which: str) -> list[str]:
    """Fields whose live value is not the card's `which` (old_value / new_value). Raises if the listing can't be read."""
    row = _row(xano, payload["vendor_id"])
    return [c["field"] for c in payload["changes"]
            if str(row.get(c["field"]) or "").strip() != str(c[which] or "").strip()] if row else ["listing"]


def approve_gate(clicks, p: dict) -> str:
    pl = p.get("payload") or {}
    if not config.feedback_location_fix():
        return "The location card is switched off, so nothing happened."
    if pl.get("no_approve") or not pl.get("changes"):
        return "This card has no proposal to approve."
    try:
        moved = not_as(clicks.xano, pl, "old_value")
    except Exception:  # noqa: BLE001
        return "I could not re-read the listing just now, so nothing was sent."
    return f"{', '.join(moved)} changed since this card was posted, so nothing was sent." if moved else ""


def _read(xano):
    if xano is None:
        from xano_ro import ReadOnlyXano
        xano = ReadOnlyXano(cache_ttl=0)
    return xano


def apply(payload: dict, user: str, proposal_id: str, dry_run: bool = True, mode: str = "apply", xano=None) -> dict:
    """Each field goes through appliers.vendor_edit (stage, drift check, apply). A failure part-way puts back what moved."""
    import appliers
    undo = mode == "undo"
    changes = payload["changes"]
    if dry_run or config.location_fix_dry_run() or config.vendor_edit_dry_run():
        return wp._out(True, "Dry run: would " + ("put back " if undo else "change ")
                       + ", ".join(c["field"] for c in changes) + ". Nothing was written.", dry=True)
    done = []
    for c in changes:
        old, new = (c["new_value"], c["old_value"]) if undo else (c["old_value"], c["new_value"])
        one = {"vendor_id": payload["vendor_id"], "field": c["field"], "old_value": old, "new_value": new,
               "note": "location report undo" if undo else "from #feedback location report"}
        r = appliers.vendor_edit(one, user, proposal_id, False)
        if r.get("dry_run") or not r.get("ok"):
            back = [appliers.vendor_edit(dict(d, old_value=d["new_value"], new_value=d["old_value"]), user, proposal_id, False)
                    for d in reversed(done)]
            stuck = r.get("unknown") or not all(b.get("ok") and not b.get("dry_run") for b in back)
            return wp._out(False, r.get("text", "") + (" Check the listing: not everything may be as it was." if stuck else
                           (" The other field was put back." if done else "")), unknown=bool(stuck))
        done.append(one)
    try:
        row = _row(_read(xano), payload["vendor_id"])
        want = "old_value" if undo else "new_value"
        line = "Read back: " + "; ".join(f"{c['field']} is “{esc(row.get(c['field']))}”" for c in changes) + "."
        if any(str(row.get(c["field"]) or "").strip() != str(c[want] or "").strip() for c in changes):
            return wp._out(False, "Sent, but the read-back does not show it. " + line, unknown=True)
    except Exception as e:  # noqa: BLE001
        return wp._out(False, f"Sent, but I could not read the listing back ({type(e).__name__}).", unknown=True)
    return wp._out(True, ("Put back. " if undo else "Changed. ") + line, result={"fields": [c["field"] for c in changes]})


def status(payload: dict) -> dict:
    try:
        xano = _read(None)
        if not not_as(xano, payload, "new_value"):
            return {"state": "applied", "text": "Confirmed: the new values are live."}
        if not not_as(xano, payload, "old_value"):
            return {"state": "none", "text": "Confirmed: the old values are live."}
    except Exception as e:  # noqa: BLE001
        return {"state": "unknown", "text": f"Reading the listing failed ({type(e).__name__})."}
    return {"state": "unknown", "text": "The listing shows neither the old nor the new values; check it by hand."}


# --- price: propose only -------------------------------------------------------------------------------------------
def _money(v, sym: str = "$") -> str:
    return f"{sym}{v:,.0f}" if float(v) == int(float(v)) else f"{sym}{v:,.2f}"


def _currency(text: str) -> str:
    """The sign the file's own amounts carry. Dollars unless it prints none and does print euros or pounds."""
    if AMOUNT.search(text) or not EURO.search(text):
        return "$"
    return "£" if "£" in text else "€"


def _clean(line: str) -> str:
    """A quoted line with addresses and phone numbers taken out."""
    line = trends.EMAIL.sub("[email]", " ".join(line.split()))
    return esc(re.sub(r"\(?\d{3}\)?[\s.-]?\d{3}[\s.-]?\d{4}", "[phone]", line)[:110])


def pdf_lines(text: str) -> tuple[list[dict], list[str]]:
    """Every line with a $ amount: {page, line, amounts, year}. year = the last year printed above it."""
    out, year, years = [], "", []
    for n, page in enumerate(text.split("\f"), 1):
        head = ""                                     # the last short heading above that says more than price words
        for line in page.split("\n"):
            hit = YEAR.findall(EURO.sub(" ", AMOUNT.sub(" ", line)))
            if hit:
                year = hit[-1]
                years += hit
            amounts = [float(a.replace(",", "")) for a in AMOUNT.findall(line)]
            amounts += [float(re.sub(r"[.,](?=\d{3})", "", a or b)) for a, b in EURO.findall(line)]
            if amounts:
                out.append({"page": n, "line": line, "amounts": amounts, "year": year, "head": head})
            elif 0 < len(line.split()) <= 6 and not line.rstrip().endswith(".") and set(re.findall(r"[a-z]+", line.lower())) - PLAIN:
                head = line
    return out, sorted(set(years))


def plainly(x: dict, col: str, own: set) -> bool:
    """The line and its heading name nothing but this price: no deposit, other room, other day, season or discount."""
    words = lambda s: set(re.findall(r"[a-z]+", s.lower()))
    if col.endswith("Saturday") and not words(x["line"]) & {"saturday", "saturdays"}:
        return False
    return not (words(x["line"]) | words(x["head"])) - PLAIN - own


def wrong_year(row: dict, details: str, text: str) -> str:
    """The sentence when we label a file with a year it never prints and the report names one it does, else ""."""
    label = str(row.get("Year_of_Pricing") or "").strip()
    printed = set(YEAR.findall(AMOUNT.sub(" ", text)))
    said = set(YEAR.findall(details))
    if label not in said or label in printed or not (said - {label}) & printed:
        return ""
    return f"we label it {esc(label)}, the only years it prints are {', '.join(sorted(printed))}"


def price_card(xano, listing: dict, visible: list[dict], details: str = "") -> dict:
    priced = wp.price_rows(xano, str(listing.get("Vendor_ID")))
    seen, lines, proposals, cant = [], [], [], False
    printed_all, checked, year_note = True, 0, ""
    if not visible:
        seen.append("• no PDF is shown on this listing, so I cannot check the price against a source")
    for r in visible[:4]:
        mine = [p for p in priced if p.get("PDF_ID") == r.get("PDF_ID") and p.get("VENDOR_ID")]
        got = wp.file_text(r)
        if got["state"] == "text" and not year_note:
            year_note = wrong_year(r, details, got["text"])
            if year_note:
                seen.append(f"• {wp.label(r)}: {year_note}")
        if got["state"] != "text" or not mine:
            seen.append(f"• {wp.label(r)}: " + ("I could not read its text" if got["state"] != "text" else "no stored price from it"))
            cant = True
            printed_all = printed_all and got["state"] == "text" and not mine
            continue
        found, years = pdf_lines(got["text"])
        sym = _currency(got["text"])
        cash = lambda v: _money(v, sym)
        every = {a for x in found for a in x["amounts"]}
        for col, (what, words) in FIELDS.items():
            stored = sorted({float(p[col]) for p in mine if p.get(col) not in (None, "", 0)})
            if not stored:
                continue
            checked += 1
            printed_all = printed_all and set(stored) <= every
            about = [x for x in found if re.search(words, x["line"], re.I)]
            if years:                                              # several years printed: read the latest only
                about = [x for x in about if x["year"] == years[-1]]
            own = {w for p in mine if p.get(col) not in (None, "", 0) for w in wp._words(p.get("Venue_Space_Name") or "")} | \
                set(wp._words(listing.get("Name")))
            read = f", {years[-1]} figures (the file prints {' and '.join(years)})" if len(years) > 1 else ""
            sat = [x for x in about if re.search(r"saturday", x["line"], re.I)]
            about = sat or about
            amounts = sorted({a for x in about for a in x["amounts"]})
            head = f"• {wp.label(r)}, {what}{read}: we store {', '.join(cash(s) for s in stored)}"
            quote = "; ".join(f"page {x['page']}: “{_clean(x['line'])}”" for x in about[:3])
            if len(stored) == 1 and amounts == stored:
                seen.append(f"{head}; the file matches ({quote})")
            elif len(stored) == 1 and len(amounts) == 1 and stored[0] / 2 <= amounts[0] <= stored[0] * 2 \
                    and all(plainly(x, col, own) for x in about):
                seen.append(f"{head}; {quote}")
                proposals.append(f"Proposed correction: {cash(stored[0])} -> {cash(amounts[0])} ({what}{read})")
            else:
                cant = True
                if set(stored) <= every:
                    seen.append(f"{head}; printed in the file, but I can't tell which line is this price")
                else:
                    seen.append(f"{head}; I can't tell which printed figure it is"
                                + (f" ({quote})" if quote else " (no line about it)"))
    if len(visible) > 4:                                   # nothing is vouched for on the strength of a part of the files
        seen.append(f"• I checked the first 4 of {len(visible)} PDFs only")
        cant, printed_all = True, False
    if proposals:
        lines = proposals + ["*Not applied:* price changes are switched off until the write and its read-back are built.",
                             "*Confidence:* read by a simple line match; check the page before believing it."]
    elif year_note:
        lines = ["*Proposal:* the year label looks wrong. There is no write for it here: correct it by hand.",
                 "*Confidence:* likely (the years printed in the file)"]
    elif GENERAL.search(details) and checked and printed_all:
        lines = ["*Proposal:* none. Every figure we store from the file(s) is printed in them (I have not checked each sits "
                 "under the right label). A changed price would need a newer file.",
                 "*Confidence:* likely the stored figures are the file's"]
    elif not visible:
        lines = ["*Proposal:* none. There is no PDF to check against, so I cannot check this price."]
    elif cant or not seen:
        lines = ["*Proposal:* none. I can't tell what the right figure is. Open the file."]
    else:
        lines = ["*Proposal:* no change. The stored figures match what the file prints; a newer price would need a newer file."]
    lines += [TOUCHES, "There is no re-read queue I can send this to."]
    return _card(listing, "Price report", seen, lines, {"no_approve": True, "proposals": proposals})
