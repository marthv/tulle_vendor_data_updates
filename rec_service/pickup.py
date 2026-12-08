"""Pick up where you left off (owner goal 2026-12-08: members come back to the Assistant).

GET /rec/pickup (flag REC_PICKUP, default OFF; off = 404, exactly as if the route did not exist). No model call, no
spend, nothing counted. Members only (an active plan); a free couple gets the same 404.

It states only what the couple entered or did themselves:
  place    the area they tapped in the preference questions ("Dallas, Texas"), else the states on their profile
  guests   Wedding_Guest_Count, budget  Wedding_Budget
  saved    how many VENUES they have saved (the heart) and the names of the 3 most recent
  last_chat  the newest chat (id + title, for the existing "Continue" chip)
  search   one question built from place + guests, from a fixed template (also the allow-list for ?ask= deep links)
A field that is missing or 0 is left out, never sent as 0 or "". Saved notes, memory lines, the couple's free-text
context and anything the model wrote are never read here.
"""
from concurrent.futures import ThreadPoolExecutor

import prefs

MAX_NAMES = 3
MAX_SAVED_READ = 30   # xano.saved_vendor_ids caps the list at 30

# The only question templates a link may pre-fill (the component re-checks the same ids). {place} / {guests} come from
# the member's own profile, never from the link.
ASK_TEMPLATES = {
    "venues_near": ("Show me venues in {place} for {guests} guests", "Show me venues in {place}", "Show me venues for {guests} guests"),
}


def _int(v):
    try:
        n = int(float(v))
    except (TypeError, ValueError, OverflowError):
        return 0
    return n if n > 0 else 0


def place_of(user, answers):
    area = ((answers or {}).get("area") or [""])[0]
    area = " ".join(str(area or "").split())[:60]
    if area:
        return area
    loc = (user or {}).get("Wedding_Location_Updated") or []
    if isinstance(loc, str):
        loc = [loc]
    out = []
    for l in loc:
        for x in str(l or "").split(","):
            x = x.strip()
            if x and x != "International" and x not in out:
                out.append(x)
    return " and ".join(out[:2])[:60]


def search_question(place, guests):
    """(label, text) of the profile search, or None when there is neither a place nor a guest count."""
    both, only_place, only_guests = ASK_TEMPLATES["venues_near"]
    if place and guests:
        text = both.format(place=place, guests=guests)
    elif place:
        text = only_place.format(place=place)
    elif guests:
        text = only_guests.format(guests=guests)
    else:
        return None
    return text.replace("Show me venues", "Venues", 1), text


def build(user, xano, memory_notes, chats, card_of=None):
    """The payload. memory_notes is read only for the couple's own tapped answers (prefs.from_notes), never shown."""
    card_of = card_of or xano.cached_vendor_card
    out = {}
    place = place_of(user, prefs.from_notes(memory_notes))
    guests = _int((user or {}).get("Wedding_Guest_Count"))
    budget = _int((user or {}).get("Wedding_Budget"))
    if place:
        out["place"] = place
    if guests:
        out["guests"] = guests
    if budget:
        out["budget"] = budget
    ids = list(reversed(xano.saved_vendor_ids(user)))[:MAX_SAVED_READ]   # newest first
    if ids:
        def one(v):
            try:
                return card_of(v)
            except Exception:
                return None
        with ThreadPoolExecutor(max_workers=6) as pool:
            cards = list(pool.map(one, ids))
        venues, seen = [], set()
        for c in cards:
            if c and (c.get("category") or "Venue") == "Venue" and c.get("vendor_id") not in seen:
                seen.add(c.get("vendor_id"))
                venues.append(c)
        if venues:
            out["saved"] = {"count": len(venues),
                            "names": [str(c.get("name")).strip() for c in venues if str(c.get("name") or "").strip()][:MAX_NAMES]}
    last = next((c for c in chats or [] if c.get("id") and str(c.get("title") or "").strip()), None)
    if last:
        out["last_chat"] = {"id": last["id"], "title": str(last["title"]).strip()[:120]}
    q = search_question(place, guests)
    if q:
        out["search"] = {"id": "venues_near", "label": q[0], "text": q[1]}
    return out
