"""Everything that talks to Xano. Read-only against app data; the only write is one rec_usage row
per request. Data calls go out WITH THE USER'S OWN TOKEN, so Xano's existing auth and paywall
rules apply unchanged - the service can never see more than the user could in the app."""
from collections import OrderedDict
import copy
import datetime as dt
from concurrent.futures import ThreadPoolExecutor
import math
import re
import contextvars
import threading
import time

import requests

import config
import gap_fixes
import geo_sanity
import estimate
import prefs
import railway_search

TIMEOUT = 20
# A caller may shorten the Xano metadata timeout for one call (a request made on a user-facing path that has its own limit).
TIMEOUT_OVERRIDE = contextvars.ContextVar("xano_timeout_override", default=None)

_SESSION = None
_SESSION_LOCK = threading.Lock()


def _http():
    """The object Xano GET/meta calls go through: the `requests` module (a new connection per call, today's behaviour) or,
    with REC_HTTP_SESSION=1, one shared Session whose pool keeps connections open (no TCP+TLS handshake per call)."""
    global _SESSION
    if not config.HTTP_SESSION:
        return requests
    if _SESSION is None:
        with _SESSION_LOCK:
            if _SESSION is None:
                s = requests.Session()
                ad = requests.adapters.HTTPAdapter(pool_connections=8, pool_maxsize=32)
                s.mount("https://", ad)
                s.mount("http://", ad)
                _SESSION = s
    return _SESSION


class XanoError(Exception):
    pass


def _get(url, token=None, params=None, extra_headers=None):
    headers = {"Authorization": "Bearer " + token} if token else {}
    headers.update(extra_headers or {})
    r = _http().get(url, headers=headers, params=params, timeout=TIMEOUT)
    if r.status_code == 401:
        raise XanoError("unauthorized")
    if not r.ok:
        raise XanoError("%s %s" % (r.status_code, r.text[:200]))
    return r.json()


def _meta(method, path, **kw):
    if not config.XANO_METADATA_TOKEN:
        raise XanoError("XANO_METADATA_TOKEN not set")
    r = _http().request(method, config.XANO_META + path, timeout=TIMEOUT_OVERRIDE.get() or TIMEOUT,
                         headers={"Authorization": "Bearer " + config.XANO_METADATA_TOKEN}, **kw)
    if not r.ok:
        raise XanoError("meta %s %s: %s %s" % (method, path, r.status_code, r.text[:200]))
    return r.json() if r.text else None


# ---------------------------------------------------------------- auth + entitlement

def update_profile(token, fields):
    """Write wedding profile fields for the signed-in couple (2026-10-31, Planner chat: "quick profile updates").
    PATCH user/update_record (ep21, auth=user, the WeWeb group) with the couple's OWN token - the same endpoint the
    WeWeb profile pages use, so its guards (no self-granted access or free views, 2026-10-28) apply here as well,
    and no metadata write to the user table is ever made from this service. Only the fields given are sent; ep21
    keeps every other column. Returns ep21's response (the updated row) or {} on an empty body."""
    r = requests.patch(config.API_APP_GROUP + "/user/update_record", json=fields,
                       headers={"Authorization": "Bearer " + token}, timeout=TIMEOUT)
    if r.status_code == 401:
        raise XanoError("unauthorized")
    if not r.ok:
        raise XanoError("update_profile %s %s" % (r.status_code, r.text[:200]))
    try:
        return r.json() if r.text else {}
    except ValueError:
        return {}


def pdf_rows(token, vendor_id):
    """The vendor's pricing PDFs: ep93 GET wptp_updated_mappings_pdf_specific?vendor_id= in the search group - the
    collection the vendor page's "Pricing Submitted by Couples" table reads (2026-11-01, Planner card "Open pricing
    PDF"). Sent with the couple's own token (Authorization + the Auth_Token header the page sends)."""
    d = _get(config.API_SEARCH_GROUP + "/wptp_updated_mappings_pdf_specific", token, params={"vendor_id": vendor_id},
             extra_headers={"Auth_Token": token or ""})
    rows = d if isinstance(d, list) else ((d.get("items") if isinstance(d, dict) else None) or [])
    return [r for r in rows if isinstance(r, dict)]


def primary_pdf(rows):
    """The row the vendor page lists first (its Table Budget sort): Current_Assignment "Primary" first, then the latest
    Year_of_Pricing, then the highest id. None when no row has a PDF_Link."""
    def key(r):
        prim = 1 if str(r.get("Current_Assignment") or "").strip().lower() == "primary" else 0
        years = [int(y) for y in re.findall(r"\d{4}", str(r.get("Year_of_Pricing") or ""))]
        try:
            rid = int(r.get("id") or 0)
        except (TypeError, ValueError):
            rid = 0
        return (prim, max(years or [0]), rid)
    rows = [r for r in rows or [] if r.get("PDF_Link")]
    return max(rows, key=key) if rows else None


def pdf_summary(rows):
    """{count, years} for the Planner card (2026-11-14): the PDFs the vendor page lists - rows with a PDF_Link that are
    not hidden (Show_PDF false) - and their distinct pricing years, newest first."""
    rows = [r for r in rows or [] if r.get("PDF_Link") and r.get("Show_PDF") is not False]
    years = set()
    for r in rows:
        years.update(int(y) for y in re.findall(r"(?:19|20)\d{2}", str(r.get("Year_of_Pricing") or "")))
    return {"count": len(rows), "years": sorted(years, reverse=True)}


def record_vendor_view(token, user, vendor_id, vendor_name=""):
    """PATCH user/update_vendor_views with the couple's token - the request every Discovery vendor card makes on
    click (total_vendor_views + 1, vendor_id, vendor_name), so a PDF opened from the Planner counts as a vendor page
    visit too (owner 2026-11-01)."""
    body = {"id": user.get("id"), "vendor_id": vendor_id, "vendor_name": vendor_name or "",
            "total_vendor_views": int(user.get("total_vendor_views") or 0) + 1}
    r = requests.patch(config.API_APP_GROUP + "/user/update_vendor_views", json=body,
                       headers={"Authorization": "Bearer " + token}, timeout=TIMEOUT)
    if not r.ok:
        raise XanoError("update_vendor_views %s %s" % (r.status_code, r.text[:200]))
    return True


def verify_user(token):
    """The user's own Xano auth token -> their user row, or None. This is the ONLY identity check."""
    if not token:
        return None
    try:
        return _get(config.API_AUTH_GROUP + "/auth/me", token)
    except XanoError:
        return None


def _as_dt(v):
    if v in (None, "", 0):
        return None
    if isinstance(v, (int, float)):
        return dt.datetime.fromtimestamp(v / 1000 if v > 1e11 else v, dt.timezone.utc)
    try:
        d = dt.datetime.fromisoformat(str(v).replace("Z", "+00:00"))
    except ValueError:
        return None
    # date_until_access is a Xano DATE ("2026-10-20"): naive. Comparing it with an aware now() raised
    # TypeError (found 2026-10-08 in tests). A bare date is read at FACE VALUE (00:00 UTC that day), like
    # ep230 and the WeWeb gates: the free-PDF-limit handler writes TODAY into date_until_access to expire a
    # free user, so "end of day" would hand them the full assistant until midnight. Cost (accepted app-wide
    # since 2026-08-16): a buyer's access ends at the start of their last day.
    if d.tzinfo is None:
        d = d.replace(tzinfo=dt.timezone.utc)
    return d


def has_paid_access(user):
    """Entitlement model (memory reference_access_entitlement_model): forever_access_purchased OR
    date_until_access in the future. Read from auth/me, which reads live."""
    if user.get("forever_access_purchased"):
        return True
    until = _as_dt(user.get("date_until_access"))
    return bool(until and until > dt.datetime.now(dt.timezone.utc))


def has_forever(user):
    """User decision 2026-10-03: the Planning Assistant is UNLIMITED only on Forever. Free users and
    1-week / 4-week buyers get the opening picks + 3 questions for life, then a Forever upsell.
    (1w/4w buyers still get exact prices in answers - has_paid_access - since they can open PDFs.)"""
    return bool(user.get("forever_access_purchased"))


def beta_member(user):
    """Full assistant: Forever always; any active paid plan when REC_BETA_AUDIENCE=paid (2026-10-08)."""
    if has_forever(user):
        return True
    if config.BETA_AUDIENCE == "paid" and has_paid_access(user):
        return True
    if config.VENDOR_YEAR_ASSISTANT:      # owner 2026-12-14: a vendor year gets the FULL Assistant exactly like Forever (2nd gate)
        import assistant_access           # lazy: assistant_access imports this module
        return assistant_access.vendor_year_active(user)
    return False


def plan_label(user):
    """'Forever', or the Type of the user's latest payment-log row (table 16, e.g. '4 weeks', '1 week'),
    so beta feedback says who it came from. 'free' without access; 'unknown' if the log can't be read."""
    if has_forever(user):
        return "Forever"
    if not has_paid_access(user):
        return "free"
    try:
        uid = str(user.get("id"))
        rows = [r for r in _search_all(16, [{"Client_Reference_ID": uid}])
                if str(r.get("Client_Reference_ID") or "").strip() == uid]
        if rows:
            return str(max(rows, key=lambda r: r.get("Time_of_Payment") or 0).get("Type") or "unknown").strip()
    except Exception:
        pass
    return "unknown"


PROFILE_FIELDS = ["first_name", "Planning_Phase", "Wedding_Location_Updated", "Wedding_Guest_Count",
                  "Wedding_Budget", "Wedding_Date", "Peak_Season", "Major_City", "Age_Range",
                  "wedding_vibes", "venue_customization"]


def profile_of(user):
    return {k: user.get(k) for k in PROFILE_FIELDS if user.get(k) not in (None, "", [], 0)}


# ---------------------------------------------------------------- usage log (table 79)

def today():
    return dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%d")


def _search_all(table_id, search):
    """search = list of single-key dicts, ANDed. MEASURED 2026-10-03: the metadata search honours
    [{"a": 1}, {"b": 2}] and {"a": 1}, but a dict with TWO keys is silently ignored and returns the
    WHOLE table, and a value containing '|' is parsed as an operator (400). Callers still re-filter
    rows in code, so an ignored filter can never leak other users' rows into a limit check."""
    rows, page = [], 1
    while page <= 50:
        d = _meta("POST", "/table/%d/content/search" % table_id,
                  json={"search": search, "page": page, "per_page": 500})
        items = (d or {}).get("items", [])
        rows += items
        if not d or not d.get("nextPage"):
            break
        page += 1
    return rows


USAGE_MEMO = contextvars.ContextVar("rec_usage_memo", default=None)     # REC_FAST_START: {user id: rows} for one request


def user_usage(user_id):
    """All of this user's rec_usage rows (small: a few per user)."""
    uid = int(user_id)
    memo = USAGE_MEMO.get()
    if memo is not None and uid in memo:
        return list(memo[uid])
    rows = [r for r in _search_all(config.USAGE_TABLE_ID, [{"user_id": uid}]) if int(r.get("user_id") or 0) == uid]
    if memo is not None:
        memo[uid] = rows
    return list(rows)


def spend_today_usd():
    return spend_today()[0]


def spend_today():
    """(all spend today, free users' spend today) in USD, from one read of today's rec_usage rows.
    Free = tier "free" (dropped by Xano until table 79 gets a tier column) or counted_as_free."""
    d = today()
    rows = [r for r in _search_all(config.USAGE_TABLE_ID, [{"usage_day": d}]) if r.get("usage_day") == d]
    total = sum(float(r.get("cost_usd") or 0) for r in rows)
    free = sum(float(r.get("cost_usd") or 0) for r in rows if r.get("tier") == "free" or r.get("counted_as_free"))
    return total, free


# 2026-11-11 (owner): which surface sent the request - 'planner' (the Planner page) or 'bubble:<path>' (the floating Ask
# Tulle chat). Set per request by app.py's middleware from the component's ?surface= param; '' for older component
# versions. Written on every usage row (table 79 'surface') and shown in the Planner sheet's Flag column.
SURFACE = contextvars.ContextVar("rec_surface", default="")


def log_usage(row):
    row = dict(row, usage_day=today(), surface=row.get("surface") or SURFACE.get())
    _meta("POST", "/table/%d/content" % config.USAGE_TABLE_ID, json=row)


# ---------------------------------------------------------------- data the tools read

# Exact vocabularies of the denormalized tag columns ep119 filters on (measured 2026-10-03 over 12,323
# validated venues). venue_types -> flt_venue_types (96% filled), vibes -> flt_venue_attributes (85%),
# pricing_models -> flt_venue_offerings (96%). Values must match EXACTLY or the overlap matches nothing.
VENUE_TYPES = ["Dedicated Event Venue", "Hotel / Resort", "Estate / Mansion", "Barn / Ranch", "Restaurant / Bar",
               "Country Club / Private Club", "Winery / Brewery / Distillery", "Museum / Gallery", "Civic / Public",
               "Garden / Botanical Garden", "Performing Arts Venue", "Religious", "University / College",
               "Zoo / Aquarium"]   # same 14 as Discovery's Venue Type filter (variable e7c238b6/11c6a903)
VIBES = ["Scenic / Nature Views", "Natural Light / Large Windows", "Historic Architecture", "Ballroom",
         "Tall / Vaulted Ceilings", "Waterfront", "Tented", "Rooftop / Skyline Views", "Industrial / Warehouse",
         "Greenhouse"]
PRICING_MODELS = ["All-Inclusive", "Semi-Inclusive", "Raw Space"]


def search_venues(token, *, states, page_size=8, search_log=None, **filters):
    """Several states -> one ep119 search PER STATE, results interleaved. MEASURED 2026-10-04: a single
    multi-state search sorted by popularity hands every slot to the most-clicked state (Georgia+Illinois
    top 12 = 12 Illinois; Louisiana+California+Florida top 12 = 0 Louisiana), so couples comparing states
    got picks from one of them and the model told them they hadn't picked a state.
    search_log: a railway_search.SearchLog (2026-10-26) - Railway arm users' searches go to the Railway search-api
    first, ep119 on any failure; None = ep119 only, exactly as before."""
    if search_log is None:
        return _interleave(_search_one, token, states, page_size, "venues", **filters)
    t = time.time()
    try:
        return _interleave(_search_one, token, states, page_size, "venues", search_log=search_log, **filters)
    finally:
        search_log.add_wall((time.time() - t) * 1000)


def _interleave(search_one, token, states, page_size, key, **filters):
    """One search per state, results interleaved round-robin (see search_venues for why)."""
    states = [s for s in (states or []) if s]
    if len(states) <= 1:
        return search_one(token, states=states, page_size=page_size, **filters)
    per = max(3, -(-int(page_size) // len(states)))
    def one(s):   # one state failing (Xano blip) must not sink the others
        try:
            return search_one(token, states=[s], page_size=per, **filters)
        except Exception as e:
            return e
    with ThreadPoolExecutor(max_workers=len(states)) as ex:
        got = list(ex.map(one, states))
    if all(isinstance(r, Exception) for r in got):
        raise got[0]
    states, results = zip(*[(s, r) for s, r in zip(states, got) if not isinstance(r, Exception)])
    venues, seen = [], set()
    for i in range(per):
        for r in results:
            if i < len(r[key]) and r[key][i].get("vendor_id") not in seen:
                seen.add(r[key][i].get("vendor_id"))
                venues.append(r[key][i])
    out = {"total_matches": sum(r["total_matches"] or 0 for r in results),
           "matches_by_state": {s: r["total_matches"] for s, r in zip(states, results)}, key: venues}
    for extra in ("keyword_matches",):
        if any(extra in r for r in results):
            out[extra] = sum(r.get(extra) or 0 for r in results)
    return out


def _search_one(token, *, states, guests=0, max_venue_fee=0, max_food_per_person=0,
                venue_types=None, vibes=None, pricing_models=None, keyword="", sort_by="popular_desc",
                outdoor_ceremony=False, page_size=8, page=1, search_log=None):
    """ep119 - the same search the Vendor Discovery grid uses. `states` match the multi-value State
    field server-side (never equality). max_capacity means 'seats AT LEAST N'."""
    params = venue_search_params(states=states, guests=guests, max_venue_fee=max_venue_fee,
                                 max_food_per_person=max_food_per_person, venue_types=venue_types, vibes=vibes,
                                 pricing_models=pricing_models, keyword=keyword, sort_by=sort_by,
                                 outdoor_ceremony=outdoor_ceremony, page_size=page_size, page=page)
    d = railway_search.fetch(lambda tk, p: _get(config.API_SEARCH_GROUP + "/wptp_updated_mappings_search", tk, p),
                             token, params, search_log)
    return _venue_result(d)


def venue_search_params(*, states, guests=0, max_venue_fee=0, max_food_per_person=0, venue_types=None, vibes=None,
                        pricing_models=None, keyword="", sort_by="popular_desc", outdoor_ceremony=False, page_size=8,
                        page=1):
    """The exact ep119 query of one venue search (also sent, unchanged, to the Railway search-api; and used by
    evals/railway_search_parity.py so the parity check runs the queries the assistant really sends)."""
    params = {"Category_Input": "Venue", "page": max(1, int(page or 1)), "page_size": max(1, min(int(page_size), 60)),
              "states[]": list(states or []), "State_Input": (states or [""])[0],
              "max_capacity": int(guests or 0), "capacity_ceiling": 10000,
              "base_fee_max": int(max_venue_fee or 0), "fb_per_person_max": int(max_food_per_person or 0),
              "Search_Input": keyword or "", "sort_by": sort_by or "", "fallback_all": "false"}
    vt = [v for v in (venue_types or []) if v in VENUE_TYPES]
    vb = [v for v in (vibes or []) if v in VIBES]
    pm = [v for v in (pricing_models or []) if v in PRICING_MODELS]
    if vt:
        params["venue_types[]"] = vt
    if vb:
        params["vibes[]"] = vb
    if pm:
        params["pricing_models[]"] = pm
    if outdoor_ceremony:
        params["outdoor_ceremony"] = "yes"   # ep119 -> flt_outdoor_ceremony == true (from table 36 Outside_Ceremony_Space)
    return params


def _hidden(it):
    """{"price_hidden": True} when the search emptied this listing's prices for a caller without access and says it holds
    one (has_price, sent only on emptied answers, 2026-12-31). Empty then means locked, never "no price". Else {}."""
    return {"price_hidden": True} if it.get("has_price") is True else {}


def _venue_result(d):
    out = []
    for it in d.get("items", []):
        out.append({
            "vendor_id": it.get("Vendor_ID"), "vendor_idx": it.get("id"),  # page route needs both
            "name": it.get("Name"), "state": it.get("State"),
            "address": it.get("Address"), "venue_type": it.get("Venue_Type"),
            "max_capacity_seated": it.get("Max_Capacity_Seated"),
            "venue_fee_range": [it.get("flt_min_venue_fee"), it.get("flt_max_venue_fee")],
            # lowest peak-Saturday food & drink minimum across the venue's spaces; 0 = none OR not known
            "food_minimum": it.get("min_fb_min_peak_sat") or 0,
            "at_a_glance": it.get("flt_glance"), "image": it.get("image_1"),
            "description": (it.get("Description") or "")[:300],
            **({"setting_tags": glance_tags(_glance_of(it))} if config.PHOTO_FIRST else {}), **_hidden(it),
        })
    return {"total_matches": d.get("itemsTotal"), "venues": out}


def _glance_of(it):
    """The live ep119 (v24) unsets flt_glance and lifts its keys to the item (venue_types, venue_attributes, ...); the
    Railway search and older shapes still carry flt_glance. Either way: {venue_types, venue_attributes}."""
    g = dict(it.get("flt_glance") or {}) if isinstance(it.get("flt_glance"), dict) else {}
    for k in ("venue_types", "venue_attributes"):
        if it.get(k):
            g[k] = it[k]
    return g


def glance_tags(g):
    """REC_PHOTO_FIRST: setting words from flt_glance - the venue's types and attributes (spaces' attributes are joined with
    ';'), never its offerings (all-inclusive and the like) and never a guest minimum."""
    g = g if isinstance(g, dict) else {}
    out = []
    for x in list(g.get("venue_types") or []) + [p for a in g.get("venue_attributes") or [] for p in str(a or "").split(";")]:
        x = str(x or "").strip()
        if x and x not in out and "inclusive" not in x.lower():
            out.append(x)
    return out[:12]


# ---------------------------------------------------------------- near a town (radius search)
# 2026-10-21 chat 247: "Stay close to flower mound tx" -> "We hold no venues in Flower Mound that seat 175, and none
# in Lewisville, Denton or Southlake either". The city filter only kept addresses NAMING the town, out of the state's
# top 60 by popularity; measured the same day, 17 Texas venues seating 175+ are within 15 miles of Flower Mound and
# 71 within 25. A town is now geocoded and searched by distance.

GEOCODE_URL = "https://geocoding-api.open-meteo.com/v1/search"   # free, no key; GeoNames places
_GEO = {}


def geocode_city(city, states=()):
    """A town or city the couple named -> (lat, lng, label), or None when unsure. Populated places only (a
    region such as "Hudson Valley" comes back as a mobile-home park), and the place must be in one of the
    couple's states when they have any - "Flower Mound" alone also matches New Jersey. Only the place name
    leaves the service."""
    name = re.sub(r"\s+", " ", (city or "").split(",")[0]).strip()
    if config.GAP_GEO_DC:        # REC_GAP_GEO_DC: "Washington" / "DMV" with DC, Maryland or Virginia = Washington DC
        dc = gap_fixes.dc_alias(name, states)
        if dc:
            return dc
    states = [s for s in (states or []) if s and s != "International"]
    key = (name.lower(), tuple(sorted(states)))
    if not name:
        return None
    if key in _GEO:
        return _GEO[key]
    r = requests.get(GEOCODE_URL, params={"name": name, "count": 10, "countryCode": "US", "language": "en"},
                     timeout=5)
    r.raise_for_status()
    same = lambda s: re.sub(r"[^a-z]", "", (s or "").lower())
    hits = [h for h in r.json().get("results") or [] if str(h.get("feature_code") or "").startswith("PPL")
            and same(h.get("name")) == same(name)]   # "Hudson Valley" must not land on a "...Mobile Home Park"
    if states:
        hits = [h for h in hits if h.get("admin1") in states]
    hit = max(hits, key=lambda h: h.get("population") or 0) if hits else None
    out = (hit["latitude"], hit["longitude"], "%s, %s" % (hit["name"], hit.get("admin1"))) if hit else None
    _GEO[key] = out
    return out


def miles(lat1, lng1, lat2, lng2):
    p1, p2 = math.radians(lat1), math.radians(lat2)
    a = math.sin((p2 - p1) / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(math.radians(lng2 - lng1) / 2) ** 2
    return 2 * 3958.8 * math.asin(math.sqrt(a))


def venues_near(lat, lng, radius, *, guests=0, max_venue_fee=0, max_food_per_person=0, venue_types=None,
                vibes=None, pricing_models=None, keyword="", outdoor_ceremony=False):
    """Validated venues within `radius` miles of a point, nearest first, in search_venues' shape plus
    distance_miles. One table-11 box query, then ep119's own filters on the same flt_* columns: seats at least
    `guests` (unknown capacity left out, as ep119/ep121 do), types / vibes / pricing models any-of, price caps
    on the lowest known figure (unknown left out when capped), outdoor ceremony. Across state lines on purpose:
    near a town means near it. MEASURED 2026-10-21: 25 miles around Flower Mound = 186 rows in 2.0s."""
    dlat = radius / 69.0
    dlng = radius / (69.0 * max(0.2, math.cos(math.radians(lat))))
    box = [{"lat|>=": lat - dlat}, {"lat|<=": lat + dlat}, {"lng|>=": lng - dlng}, {"lng|<=": lng + dlng},
           {"Category": "Venue"}]
    rows, page = [], 1
    while page <= 4:    # 2,000 rows at most: an ignored box filter must not page through the whole table
        d = _meta("POST", "/table/11/content/search", json={"search": box, "page": page, "per_page": 500})
        rows += (d or {}).get("items", [])
        if not d or not d.get("nextPage"):
            break
        page += 1
    vt = set(v for v in (venue_types or []) if v in VENUE_TYPES)
    vb = set(v for v in (vibes or []) if v in VIBES)
    pm = set(v for v in (pricing_models or []) if v in PRICING_MODELS)
    kw = (keyword or "").lower().strip()
    out = []
    for it in rows:
        if str(it.get("Validated_Data")) != "1" or it.get("lat") is None or it.get("lng") is None:
            continue
        # 2026-11-02: a row whose coordinates fall far outside its own State is a bad geocode (chat 930: a Maryland
        # venue "20 miles" from Cape Cod). Left out of radius results until re-geocoded; state searches are unaffected.
        if not geo_sanity.coords_match_state(it.get("State"), it.get("lat"), it.get("lng")):
            continue
        d = miles(lat, lng, float(it["lat"]), float(it["lng"]))
        cap = it.get("Max_Capacity_Seated") or 0
        fee, ppfb = it.get("flt_min_venue_fee") or 0, it.get("flt_min_ppfb") or 0
        if (d > radius or (guests and cap < guests)
                or (vt and not vt & set(it.get("flt_venue_types") or []))
                or (vb and not vb & set(it.get("flt_venue_attributes") or []))
                or (pm and not pm & set(it.get("flt_venue_offerings") or []))
                or (outdoor_ceremony and it.get("flt_outdoor_ceremony") is not True)
                or (max_venue_fee and not 0 < fee <= max_venue_fee)
                or (max_food_per_person and not 0 < ppfb <= max_food_per_person)
                or (kw and kw not in ("%s %s" % (it.get("Name") or "", it.get("Description") or "")).lower())):
            continue
        out.append({
            "vendor_id": it.get("Vendor_ID"), "vendor_idx": it.get("id"),
            "name": it.get("Name"), "state": it.get("State"),
            "address": it.get("Address"), "venue_type": it.get("Venue_Type"),
            "max_capacity_seated": cap,
            "venue_fee_range": [it.get("flt_min_venue_fee"), it.get("flt_max_venue_fee")],
            "food_minimum": (it.get("flt_glance") or {}).get("min_fb_min_peak_sat") or 0,
            "at_a_glance": None, "image": it.get("image_1"),
            "description": (it.get("Description") or "")[:300],
            "distance_miles": round(d, 1),
            **({"setting_tags": list(it.get("flt_venue_attributes") or [])} if config.PHOTO_FIRST else {}),
        })
    out.sort(key=lambda v: v["distance_miles"])
    return {"total_matches": len(out), "venues": out}


def venue_pricing(token, vendor_id, paid):
    """Pricing Intelligence panel payload. Paid users get ep230 (exact figures); everyone else gets
    ep231 (ranges only). Xano decides what is in the payload - the paywall is not ours to enforce here."""
    path = "/venue/pricing_intelligence_full" if paid else "/venue/pricing_intelligence"
    d = _get(config.API_SEARCH_GROUP + path, token if paid else None, {"vendor_id": vendor_id})
    sp = d.get("space") or {}
    rows = [{"line": c.get("title"), "detail": c.get("sentence"), "source": c.get("source"),
             "vs_market": c.get("badge_label"), "amount": c.get("amount"), "pct": c.get("pct")}
            for c in sp.get("components", []) if c.get("key") != "total"]
    band = sp.get("band") or {}
    return {"vendor_id": vendor_id, "headline": sp.get("headline_prefix"), "guest_minimum": sp.get("guest_floor"),
            "verdict": estimate.neutral_band_sentence(band), "lines": rows, "source_note": sp.get("footer"),
            # raw figures for estimate.compute (paid payload only; ep231 has ranges, not these)
            "cost_inputs": estimate.inputs_from_panel(d) if paid else None,
            # ep230 only: which entitlement Xano rendered this payload for (forever / paid / below_threshold /
            # never_paid). The pricing cache checks it before storing a paid response (cached_venue_pricing).
            "access_reason": d.get("access_reason") if paid else None}


# ---------------------------------------------------------------- pricing cache (2026-10-26 speed pass)
# WHAT THE PANEL DEPENDS ON (read from the live endpoints 2026-10-26, workspace 1 group 10):
#   ep231 /venue/pricing_intelligence (free): called WITHOUT a token, inputs vendor_id / space_key / cache_v only, and
#     already Xano-response-cached for everyone -> the payload depends on vendor_id alone.
#   ep230 /venue/pricing_intelligence_full (paid): auth=user, but the user is used for ONE thing - entitlement,
#     `forever_access_purchased || total_amount_paid >= 50` (read live from the user row) - which is passed with
#     vendor_id / space_key to fn56 utils/venue_pricing_panel (no $auth, no clock, DB reads by vendor only).
#     The only other user-specific key is access_reason, which follows from the same two fields.
# So the key is (endpoint, vendor_id, ep230 entitlement). We never pass space_key. A paid user whose entitlement
# can't be read off the auth/me row is NOT cached, and a paid response is only STORED when its own access_reason
# agrees with the key (a purchase or refund between auth/me and ep230 can't file a payload under the wrong key).
_ENTITLED_REASONS = {"forever", "paid"}
_LOCKED_REASONS = {"below_threshold", "never_paid"}
PI_PAID_THRESHOLD = 50   # ep230's PAID_THRESHOLD (dollars, total_amount_paid)


def pi_entitled(user):
    """ep230's entitlement, computed the way ep230 does it; None when the row doesn't carry the fields."""
    if not isinstance(user, dict):
        return None
    if user.get("forever_access_purchased"):
        return True
    if "total_amount_paid" not in user:
        return None
    try:
        paid = float(user.get("total_amount_paid") or 0)
    except (TypeError, ValueError):
        return None
    if paid != paid:   # NaN: JS Number(...) || 0 -> 0
        paid = 0
    return paid >= PI_PAID_THRESHOLD


def pricing_cache_key(vendor_id, paid, user=None):
    """The cache key for one venue_pricing call, or None = do not cache."""
    vid = str(vendor_id or "").strip()
    if not vid:
        return None
    if not paid:
        return ("ep231", vid)
    ent = pi_entitled(user)
    if ent is None:
        return None
    return ("ep230", vid, "entitled" if ent else "locked")


def _cacheable(key, p):
    if not isinstance(p, dict) or not (p.get("lines") or p.get("headline") or p.get("guest_minimum")):
        return False   # empty panel (no spaces / not found): don't pin it for an hour
    if key[0] == "ep230":
        reason = p.get("access_reason")
        return reason in (_ENTITLED_REASONS if key[2] == "entitled" else _LOCKED_REASONS)
    return True


class _TTLCache:
    """Thread-safe TTL + LRU (oldest-used evicted first) map. Values are deep-copied in and out."""

    def __init__(self, ttl_s, max_entries):
        self.ttl, self.max = ttl_s, max_entries
        self._d = OrderedDict()
        self._lock = threading.Lock()

    def get(self, key):
        now = time.monotonic()
        with self._lock:
            hit = self._d.get(key)
            if hit is None:
                return None
            if hit[0] <= now:
                del self._d[key]
                return None
            self._d.move_to_end(key)
            val = hit[1]
        return copy.deepcopy(val)

    def put(self, key, value):
        val = copy.deepcopy(value)
        with self._lock:
            self._d[key] = (time.monotonic() + self.ttl, val)
            self._d.move_to_end(key)
            while len(self._d) > self.max:
                self._d.popitem(last=False)

    def clear(self):
        with self._lock:
            self._d.clear()

    def __len__(self):
        return len(self._d)


PRICING_CACHE = _TTLCache(config.PRICING_CACHE_S, config.PRICING_CACHE_MAX)

# Prefetch caches (2026-10-27 speed pass, owner OK #1). Paid openings spent a median 3.1 s (p90 4.9 s) in the prefetch
# before the first model call: table 63 benchmarks per state + one table-11 search per saved vendor, both uncached
# Xano metadata reads. Neither read uses the user's token or entitlement - every user gets the same rows for the same
# key - so the keys carry no tier: benchmarks by (state, capacity band), cards by vendor id. The tier rules stay where
# they were (agent.py: LIGHT/FREE never get benchmarks; _light_card / _pe_card strip figures per request).
BENCH_CACHE = _TTLCache(config.BENCH_CACHE_S, 500)
CARD_CACHE = _TTLCache(config.CARD_CACHE_S, 5000)


def cached_market_benchmarks(state, guests=0, stats=None):
    """market_benchmarks through BENCH_CACHE, keyed by state + the capacity band the guest count falls in (the only
    inputs market_benchmarks reads). A result without metrics (unknown state, Xano blip) is not cached."""
    band = capacity_band(guests)
    key = ("bench", str(state or ""), band[0] if band else "") if BENCH_CACHE.ttl > 0 else None
    if key is not None:
        hit = BENCH_CACHE.get(key)
        if hit is not None:
            if stats:
                stats.add("bench_hits")
            return hit
    if stats:
        stats.add("bench_misses")
    b = market_benchmarks(state, guests)   # module lookup on purpose: tests monkeypatch it
    if key is not None and isinstance(b, dict) and b.get("metrics"):
        BENCH_CACHE.put(key, b)
    return b


def cached_vendor_card(vendor_id, stats=None):
    """vendor_card through CARD_CACHE (table-11 row -> card; no token, no entitlement in it). None (not found or a
    failed read) is not cached."""
    vid = str(vendor_id or "").strip()
    key = ("card", vid) if vid and CARD_CACHE.ttl > 0 else None
    if key is not None:
        hit = CARD_CACHE.get(key)
        if hit is not None:
            if stats:
                stats.add("card_hits")
            return hit
    if stats:
        stats.add("card_misses")
    c = vendor_card(vendor_id)   # module lookup on purpose: tests monkeypatch it
    if key is not None and c:
        CARD_CACHE.put(key, c)
    return c


class CacheStats:
    """Per-request prefetch cache counters (rec_server_request bench_cache_* / card_cache_*). Thread-safe."""

    KINDS = ("bench_hits", "bench_misses", "card_hits", "card_misses")

    def __init__(self):
        self._lock = threading.Lock()
        self._n = dict.fromkeys(self.KINDS, 0)

    def add(self, kind):
        with self._lock:
            self._n[kind] += 1

    def as_dict(self):
        with self._lock:
            return dict(self._n)


class PricingStats:
    """Per-request cache counters (rec_server_request pricing_cache_*). Thread-safe: pricing runs in pools."""

    def __init__(self):
        self._lock = threading.Lock()
        self.hits = self.misses = self.bypass = 0

    def add(self, kind):
        with self._lock:
            setattr(self, kind, getattr(self, kind) + 1)

    def as_dict(self):
        with self._lock:
            return {"hits": self.hits, "misses": self.misses, "bypass": self.bypass}


def cached_venue_pricing(token, vendor_id, paid, user=None, stats=None):
    """venue_pricing through PRICING_CACHE (see the key notes above). Errors and empty panels are not cached.
    stats (PricingStats): hits / misses (cacheable, fetched) / bypass (not cacheable: cache off or unknown
    entitlement)."""
    key = pricing_cache_key(vendor_id, paid, user) if PRICING_CACHE.ttl > 0 else None
    if key is not None:
        hit = PRICING_CACHE.get(key)
        if hit is not None:
            if stats:
                stats.add("hits")
            return hit
    if stats:
        stats.add("misses" if key is not None else "bypass")
    p = venue_pricing(token, vendor_id, paid)   # module lookup on purpose: tests monkeypatch venue_pricing
    if key is not None and _cacheable(key, p):
        PRICING_CACHE.put(key, p)
    return p


# table 63 capacity bands (venue seated capacity). The pricing panel compares each venue with ITS OWN band, so
# two venues in one chat quoted different "Connecticut averages" ($205 vs $146 a head, user 1437, 2026-10-13).
# The assistant states ONE set of typical figures per state: the band a wedding of the couple's size books.
CAPACITY_BANDS = (("cap_0_75", 0, 75), ("cap_76_150", 76, 150), ("cap_151_250", 151, 250),
                  ("cap_251_400", 251, 400), ("cap_401_plus", 401, 10 ** 6))
MIN_BAND_SPACES = 8     # a band metric from fewer spaces than this falls back to the whole state


def capacity_band(guests):
    g = int(guests or 0)
    if g <= 0:
        return None
    return next((b for b in CAPACITY_BANDS if b[1] <= g <= b[2]), None)


def band_label(state, band):
    if not band:
        return "all %s venues" % state
    lo, hi = band[1], band[2]
    size = "up to %d" % hi if lo == 0 else "%d or more" % lo if hi >= 10 ** 6 else "%d-%d" % (lo, hi)
    return "%s venues that seat %s" % (state, size)


def market_benchmarks(state, guests=0):
    """table 63: what venues cost in a state (per-guest all-in at 75/125/200, fees, F&B). Medians and
    quartiles only - never the mean (long right tail). With guests: the capacity band a wedding that size
    books (each metric falls back to the whole state when the band has under MIN_BAND_SPACES spaces)."""
    band = capacity_band(guests)
    rows = _search_all(config.BENCHMARK_TABLE_ID, [{"State": state}])
    overall, banded = {}, {}
    for r in rows:
        if r.get("State") != state:
            continue
        m = {"p25": r.get("p25"), "median": r.get("median"), "p75": r.get("p75"),
             "n_spaces": r.get("n_spaces"), "n_vendors": r.get("n_vendors")}
        if r.get("Dimension") == "overall" and r.get("Bucket") == "all":
            overall[r["Metric"]] = m
        elif band and r.get("Dimension") == "capacity_band" and r.get("Bucket") == band[0]:
            banded[r["Metric"]] = m
    out, scope = {}, {}
    for k, m in overall.items():
        b = banded.get(k)
        use_band = bool(b and (b.get("n_spaces") or 0) >= MIN_BAND_SPACES)
        out[k] = dict(b if use_band else m, scope=band_label(state, band if use_band else None))
    return {"state": state, "metrics": out,
            "note": "all_in_pg_N = all-in cost per guest at N guests, before tax and gratuity. Each metric's "
                    "scope says which venues it covers - quote it with that scope."}


# ---------------------------------------------------------------- photographers + entertainment (ep119 P/E path)
# ep119 routes its venue params to a PACKAGE pre-pass on table 36 when Category_Input is Photography or
# Entertainment (memory project_package_grain_filters): base_fee_max -> Package_Price, venue_types[] ->
# Package_Type (photo) / Service_Type (ent), pricing_models[] -> Timing_List (photo hour bands + Engagement/
# Elopement), vibes[] -> Offers_List. Vocab below = ep119's own facet keys, read live 2026-10-11 (CA photo,
# NY ent). Values must match EXACTLY or the overlap matches nothing.
PE_CATEGORIES = ("Photography", "Entertainment")
PHOTO_TYPES = ["Wedding Day", "Engagement", "Elopement", "Other"]
PHOTO_HOUR_BANDS = ["6 Hours or Less", "7-10 Hours", "11+ Hours"]
PHOTO_OFFERS = ["Full Gallery Rights", "Prints", "Engagement Session", "Second Shooter", "Album", "Videography",
                "Drone", "Rehearsal Dinner", "Content Creation"]
ENT_TYPES = ["DJ", "Live Band", "Ensemble", "Solo Performer", "Other Entertainment"]
ENT_OFFERS = ["Sound & Lighting Provided", "Ceremony Sound", "Photo Booth", "Monogram / Projection", "Special Effects"]
_TYPE_ALIAS = {"other": "Other Entertainment", "band": "Live Band", "soloist": "Solo Performer",
               "solo": "Solo Performer", "dj": "DJ"}

PE_FETCH = 20          # ep119 page_size cap; keyword ranking happens over these
_KW_SKIP = {"the", "and", "for", "with", "wedding", "music", "musician", "player", "our", "ceremony", "reception"}


def _pe_vocab(category):
    if category == "Photography":
        return PHOTO_TYPES, PHOTO_OFFERS, PHOTO_HOUR_BANDS
    return ENT_TYPES, ENT_OFFERS, []


def _clean_types(category, types):
    allowed, _, _ = _pe_vocab(category)
    out = []
    for t in types or []:
        t = t if t in allowed else _TYPE_ALIAS.get(str(t).strip().lower(), "")
        if t in allowed and t not in out:
            out.append(t)
    return out


def _stems(keyword):
    """'pianist' -> 'pian' (matches piano/pianist), 'harpist' -> 'harp', 'string quartet' -> string, quartet.
    ep119's Search_Input does NOT search packages or blurbs (measured 2026-10-11: NY Solo Performer +
    'piano' -> 0 results, while 7 of the top 20 Solo Performers list a piano package), so keywords are
    matched HERE, over name + blurb + description + package names."""
    out = []
    for w in re.findall(r"[a-z]+", (keyword or "").lower()):
        if len(w) < 3 or w in _KW_SKIP:
            continue
        if len(w) > 5:
            w = re.sub(r"(?:ists?|s)$", "", w)
        if w not in out:
            out.append(w)
    return out


def _kw_text(it):
    return " ".join([it.get("Name") or "", it.get("vendor_blurb") or "", it.get("pdf_description") or "",
                     it.get("Type_of_Entertainment") or "", it.get("Type_of_Photography") or ""]
                    + [p.get("name") or "" for p in it.get("matched_packages") or []])


def _kw_hit(text, stems):
    return bool(stems) and any(re.search(r"\b" + re.escape(st), text or "", re.I) for st in stems)


def _kw_score(text, stems):
    """How many of the keyword's words a text mentions ('String Quartet' beats 'String Trio' for "string quartet")."""
    return sum(1 for st in stems or [] if re.search(r"\b" + re.escape(st), text or "", re.I))


def _from_price(packages, stems, matched_min):
    """The ONE starting price the card shows and the model is told to quote. With a keyword it is the cheapest
    package that matches it (2026-10-11 eval pe02: a pianist card said "From $500" - a violin package - while
    the reply quoted the $800 piano package; same class of bug as the Village Big Sur card, 2026-10-04)."""
    if stems:
        best = max((_kw_score(p.get("name") or "", stems) for p in packages), default=0)
        priced = [p["price"] for p in packages if p.get("price") and _kw_score(p.get("name") or "", stems) == best]
        if best and priced:
            return min(priced)
    return matched_min or None


def _pe_state(raw, searched):
    """P/E vendors list every state they serve ('Georgia, Massachusetts, ... California'); the card shows the
    state the couple searched when the vendor serves it (memory reference_table11_state_multivalue)."""
    toks = [t.strip() for t in str(raw or "").split(",") if t.strip()]
    if searched and searched in toks:
        return searched
    return toks[0] if toks else (searched or "")


def _pe_package(p):
    return {"name": p.get("name"), "price": p.get("price") or None, "hours": p.get("hours") or None,
            "type": p.get("package_type") or p.get("service_type") or None,
            "team": p.get("team_size") or None,
            "included": [x for x in (p.get("included") or []) if x][:6],
            "addons": [x for x in (p.get("addons") or []) if x][:4]}


def _pe_item(it, category, searched_state, stems):
    pk = [_pe_package(p) for p in it.get("matched_packages") or []]
    # Keyword packages first (a pianist's piano package, not their violin one), then cheapest first, so the
    # "from $X" the card shows is always among the top packages the model reads.
    pk.sort(key=lambda p: (-_kw_score(p.get("name") or "", stems), p.get("price") or float("inf")))
    hrs = sorted({p["hours"] for p in pk if p.get("hours")})
    types = []
    for p in pk:
        if p.get("type") and p["type"] not in types:
            types.append(p["type"])
    return {
        "vendor_id": it.get("Vendor_ID"), "vendor_idx": it.get("id"),
        "name": it.get("Name"), "state": _pe_state(it.get("State"), searched_state), "category": category,
        "vendor_tags": (it.get("Type_of_Photography") if category == "Photography"
                        else it.get("Type_of_Entertainment")) or "",
        "package_types": types[:4],
        "package_count": int(it.get("matched_package_count") or len(pk)),
        "price_range": [it.get("matched_min_price"), it.get("matched_max_price")],
        "from_price": _from_price(pk, stems, it.get("matched_min_price")),
        "hours_range": [hrs[0], hrs[-1]] if hrs else None,
        "offers": [o for o in (it.get("venue_attributes") or []) if o and ";" not in o][:8],
        "packages": pk, "image": it.get("image_1"),
        "blurb": (it.get("vendor_blurb") or it.get("pdf_description") or it.get("Description") or "")[:400],
        "keyword_match": _kw_hit(_kw_text(it), stems) if stems else None, **_hidden(it),
    }


def _search_pe_one(token, *, states, category, max_price=0, types=None, offers=None, hour_bands=None,
                   keyword="", sort_by="popular_desc", page_size=8):
    _, offer_vocab, band_vocab = _pe_vocab(category)
    base = {"Category_Input": category, "states[]": list(states or []), "State_Input": (states or [""])[0],
            "max_capacity": 0, "capacity_ceiling": 10000, "base_fee_max": int(max_price or 0),
            "fb_per_person_max": 0, "Search_Input": "", "sort_by": sort_by or "", "fallback_all": "false"}
    tp = _clean_types(category, types)
    of = [v for v in (offers or []) if v in offer_vocab]
    hb = [v for v in (hour_bands or []) if v in band_vocab]
    if tp:
        base["venue_types[]"] = tp
    if of:
        base["vibes[]"] = of
    if hb:
        base["pricing_models[]"] = hb
    stems = _stems(keyword)
    items, total = [], 0
    for page in (1, 2) if stems else (1,):
        d = _get(config.API_SEARCH_GROUP + "/wptp_updated_mappings_search", token,
                 dict(base, page=page, page_size=PE_FETCH if stems else max(1, min(int(page_size), PE_FETCH))))
        items += d.get("items") or []
        total = d.get("itemsTotal") or 0
        hits = sum(1 for it in items if _kw_hit(_kw_text(it), stems))
        if not stems or hits >= 3 or not d.get("nextPage"):
            break
    st = (states or [""])[0]
    out = [_pe_item(it, category, st, stems) for it in items]
    res = {"total_matches": total}
    if stems:   # keyword matches first, in popularity order; the rest stay as closest alternatives
        out.sort(key=lambda v: not v["keyword_match"])
        res["keyword_matches"] = sum(1 for v in out if v["keyword_match"])
    res["vendors"] = out[:max(1, int(page_size))]
    return res


def search_pe(token, category, *, states, max_price=0, types=None, offers=None, hour_bands=None, keyword="",
              sort_by="popular_desc", page_size=8):
    """Photographers or entertainers via ep119 (the Discovery search, user's own token). One search per
    state, interleaved, like venues. Returns vendors with their MATCHED packages (price, hours, type, team,
    included, add-ons). ep119 returns EXACT package prices to any signed-in user (no paid check), so
    DETAIL: LIGHT is enforced by the caller (agent._light_pe)."""
    if category not in PE_CATEGORIES:
        raise ValueError("category must be Photography or Entertainment")
    return _interleave(_search_pe_one, token, states, page_size, "vendors", category=category,
                       max_price=max_price, types=types, offers=offers, hour_bands=hour_bands, keyword=keyword,
                       sort_by=sort_by)


def _bucket(b):
    if not b:
        return None
    return {k: b.get(k) for k in ("bucket", "scope", "n_packages", "n_vendors", "p25", "median", "p75")
            if b.get(k) not in (None, "")}


def pe_benchmarks(category, state):
    """ep207 (public, precomputed nightly from table 59): package-price quartiles for a state, per package
    type / coverage band (photo) or service type (ent). A bucket under 5 packages / 3 vendors falls back to
    the national pool PER ROW - each row carries its own scope ("state" or "US-wide")."""
    d = _get(config.API_SEARCH_GROUP + "/pe_benchmarks", None,
             {"category": category, "state": state or "", "state_fallback": ""})
    if not d or d.get("overall") is None:
        return {"category": category, "state": state, "available": False}
    h = d.get("headline") or {}
    return {"category": category, "state": d.get("resolved_state") or state, "available": True,
            "headline": dict(_bucket(h) or {}, basis=h.get("basis")) if h else _bucket(d.get("overall")),
            "overall": _bucket(d.get("overall")),
            "by_package_type": [b for b in map(_bucket, d.get("by_package_type") or []) if b],
            "by_coverage_hours": [b for b in map(_bucket, d.get("by_coverage") or []) if b],
            "by_service_type": [b for b in map(_bucket, d.get("by_service_type") or []) if b],
            "note": "Package prices from vendors' pricing PDFs: p25-p75 = the middle half. scope 'US-wide' = too "
                    "few packages in the state, national figure used. Medians, never averages."}


def pe_bucket_for(bench, package_type):
    """The benchmark row a package should be compared with: its own package/service type when the market
    has one, else the headline."""
    if not bench or not bench.get("available"):
        return None
    for b in (bench.get("by_package_type") or []) + (bench.get("by_service_type") or []):
        if package_type and b.get("bucket") == package_type:
            return b
    return bench.get("headline")


# ---------------------------------------------------------------- listings-only categories (2026-10-26)
# Owner 2026-10-26: "roll in other vendors into the planner now, don't limit to just venues". These are the other
# Discovery categories ep119 serves (its whitelist COLS: Flowers, Beauty, Food and Beverage, Wedding Planner).
# Table 11 rows counted 2026-10-26 (Xano MCP, all Validated_Data): Flowers 739, Food and Beverage 150, Beauty 73,
# Wedding Planner 9 (vs Venue 13,120 / Entertainment 3,010 / Photography 2,365). NONE of them has structured
# pricing: the extraction pipeline only extracts Venue / Photography / Entertainment PDFs
# (extract_core.SUPPORTED_CATEGORIES) and every sampled row has flt_min_venue_fee 0 and pricing_row_count 0. So
# these are LISTINGS: name, state, address, image, a description - the PDF is on the vendor page, the price is not
# in our data. Description is couple-typed free text that sometimes quotes a price ("Stations Menu $109.49") - it
# is never verified, so money sentences are stripped from it for every user (agent._listing_card / _listing_row).
LISTING_CATEGORIES = ("Flowers", "Beauty", "Food and Beverage", "Wedding Planner")
LISTING_FETCH = 20


def listing_search_params(*, category, states, page_size=8, page=1, sort_by="popular_desc"):
    """The exact ep119 query of one listings search: the venue query with every venue/price filter off and
    Category_Input = the category (ep119's generic table-11 path; Railway's search-api indexes Category too)."""
    return {"Category_Input": category, "page": max(1, int(page or 1)), "page_size": max(1, min(int(page_size), 60)),
            "states[]": list(states or []), "State_Input": (states or [""])[0],
            "max_capacity": 0, "capacity_ceiling": 10000, "base_fee_max": 0, "fb_per_person_max": 0,
            "Search_Input": "", "sort_by": sort_by or "", "fallback_all": "false"}


def _listing_text(it):
    g = it.get("flt_glance") if isinstance(it.get("flt_glance"), dict) else {}
    return " ".join([it.get("Name") or "", it.get("Description") or "", g.get("pdf_description") or "",
                     it.get("Type_of_Beauty") or "", it.get("Address") or ""])


def florist_pricing(it):
    """typical_total is Tulle's ESTIMATE (stated spend or quote total, else worked out from the minimum or item prices).
    The florals fields table 11 carries for a florist (flt_fl_*, written 2026-10-27 from the florists' pricing
    PDFs) -> {tier, tiers, typical_total, min_spend, no_minimum, from: {bouquet, centerpiece, ...}}, or None.
    flt_fl_min_eff: stated $, 1 = no minimum, 0 = not stated (see the florals filter notes)."""
    if not any(str(k).startswith("flt_fl_") for k in it):
        return None
    pos = lambda x: int(x) if isinstance(x, (int, float)) and x > 1 else None
    frm = {k: pos(it.get("flt_fl_%s_from" % k)) for k in ("bouquet", "centerpiece", "centerpiece_tall",
                                                         "bridesmaid", "boutonniere", "arch", "aisle")}
    frm = {k: v for k, v in frm.items() if v}
    me = it.get("flt_fl_min_eff")
    out = {"tier": it.get("flt_fl_tier") or None, "tiers": it.get("flt_fl_tiers") or None,
           "typical_total": pos(it.get("flt_fl_est")), "min_spend": pos(me),
           "no_minimum": me == 1 or it.get("flt_fl_no_min") is True, "from": frm or None}
    out = {k: v for k, v in out.items() if v not in (None, False, [], {})}
    return out or None


def _listing_item(it, category, searched_state, stems):
    g = it.get("flt_glance") if isinstance(it.get("flt_glance"), dict) else {}
    out = {"vendor_id": it.get("Vendor_ID"), "vendor_idx": it.get("id"), "name": it.get("Name"),
           "state": _pe_state(it.get("State"), searched_state), "category": category,
           "address": it.get("Address") or "", "subtype": it.get("Type_of_Beauty") or "",
           "image": it.get("image_1"),
           "description": (g.get("pdf_description") or it.get("Description") or "")[:400],
           "keyword_match": _kw_hit(_listing_text(it), stems) if stems else None, **_hidden(it)}
    if category == "Flowers" and "has_price" not in it and "flt_fl_est" in it and it["flt_fl_est"] is None and it.get(
            "flt_fl_min_eff") is None:
        out["price_unknown"] = True    # emptied by Xano's own search, which sends no mark (a full answer has 0, never None)
    if category == "Flowers" and config.FLORIST_PRICING:
        fp = florist_pricing(it)
        if fp:
            out["florist_pricing"] = fp
    return out


def _search_listing_one(token, *, states, category, keyword="", sort_by="popular_desc", page_size=8,
                        search_log=None):
    """One state. ep119's Search_Input is a full-text match on table 11 that misses most descriptions, so (as for
    P/E) a keyword ranks results HERE instead of filtering them away: matches first, the rest as alternatives."""
    stems = _stems(keyword)
    params = listing_search_params(category=category, states=states, sort_by=sort_by,
                                   page_size=LISTING_FETCH if stems else max(1, min(int(page_size), LISTING_FETCH)))
    d = railway_search.fetch(lambda tk, p: _get(config.API_SEARCH_GROUP + "/wptp_updated_mappings_search", tk, p),
                             token, params, search_log,
                             use_railway=not (category == "Flowers" and config.FLORIST_PRICING))   # it has no florist prices
    st = (states or [""])[0]
    out = [_listing_item(it, category, st, stems) for it in d.get("items") or [] if it.get("Vendor_ID")]
    res = {"total_matches": d.get("itemsTotal") or 0}
    if stems:
        out.sort(key=lambda v: not v["keyword_match"])
        res["keyword_matches"] = sum(1 for v in out if v["keyword_match"])
    res["vendors"] = out[:max(1, int(page_size))]
    return res


def search_listings(token, category, *, states, keyword="", sort_by="popular_desc", page_size=8, search_log=None):
    """Florists, beauty, caterers, planners via the Discovery search (ep119; Railway first for Railway-arm users with
    ep119 as the fallback, exactly like venues). One search per state, interleaved. Prices: florists only, and only from ep119, so florists
    skip Railway (2026-12-31)."""
    if category not in LISTING_CATEGORIES:
        raise ValueError("category must be one of %s" % ", ".join(LISTING_CATEGORIES))
    sort_by = sort_by if sort_by in ("popular_desc", "recent_desc") else "popular_desc"
    if search_log is None:
        return _interleave(_search_listing_one, token, states, page_size, "vendors", category=category,
                           keyword=keyword, sort_by=sort_by)
    t = time.time()
    try:
        return _interleave(_search_listing_one, token, states, page_size, "vendors", category=category,
                           keyword=keyword, sort_by=sort_by, search_log=search_log)
    finally:
        search_log.add_wall((time.time() - t) * 1000)


def saved_vendor_ids(user):
    """The couple's saved vendors = user.favorited_vendors (what the Saved tab shows). 2026-10-03: the old
    wptp_updated_mappings_favorites GET returned [] for a user with 4 saved vendors, so the assistant said
    'I can't see a saved list'. auth/me already carries the list - read it from there."""
    ids, seen = [], set()
    for v in user.get("favorited_vendors") or []:
        v = str(v).strip()
        if v and v not in seen:
            seen.add(v)
            ids.append(v)
    return ids[:30]


def follow_merge(row):
    """A merged duplicate's table-11 row (merged_into = the kept vendor's Vendor_ID) -> the kept vendor's row; any other
    row unchanged and without a read (2026-11-22, vendor merges: old chats, page bubbles and saved lists still name the
    duplicate, whose PDFs and pricing moved). ONE hop: ep578 refuses chained merges. Kept row missing -> the row itself."""
    kept = str((row or {}).get("merged_into") or "").strip()
    if not kept or kept == row.get("Vendor_ID"):
        return row
    rows = [r for r in _search_all(11, [{"Vendor_ID": kept}]) if r.get("Vendor_ID") == kept]
    return rows[0] if rows else row


def unique_cards(cards):
    """One card per vendor, first kept: a saved list naming both a merged duplicate and its kept vendor gives one."""
    out, seen = [], set()
    for c in cards:
        k = c.get("vendor_id")
        if k is None or k not in seen:
            seen.add(k)
            out.append(c)
    return out


def vendor_card(vendor_id):
    """One vendor as a card (same shape search_venues returns), looked up by Vendor_ID in table 11. A merged duplicate
    gives the KEPT vendor's card (its vendor_id / vendor_idx, not the one asked for)."""
    rows = [r for r in _search_all(11, [{"Vendor_ID": vendor_id}]) if r.get("Vendor_ID") == vendor_id]
    if not rows:
        return None
    return card_from_row(follow_merge(rows[0]))


_IDX_CACHE = OrderedDict()   # vendor_idx -> (time, card or None); REC_PAGE_VENUE, 2026-11-18
_IDX_LOCK = threading.Lock()


def vendor_card_by_idx(vendor_idx, ttl_s=3600):
    """One vendor by its table-11 ROW id (the `vendor_idx` WeWeb links carry as ?vendor_idx=, and the bubble sends as
    ?v=) -> the vendor_card shape, or None. Metadata GET of that one row; cached an hour (500 entries)."""
    try:
        idx = int(vendor_idx)
    except (TypeError, ValueError):
        return None
    if idx <= 0:
        return None
    now = time.time()
    with _IDX_LOCK:
        hit = _IDX_CACHE.get(idx)
        if hit and now - hit[0] < ttl_s:
            return hit[1]
    try:
        it = _meta("GET", "/table/11/content/%d" % idx)
        if isinstance(it, dict) and it.get("Vendor_ID"):
            it = follow_merge(it)
    except XanoError:
        it = None
    card = card_from_row(it) if isinstance(it, dict) and it.get("Vendor_ID") else None
    with _IDX_LOCK:
        _IDX_CACHE[idx] = (now, card)
        while len(_IDX_CACHE) > 500:
            _IDX_CACHE.popitem(last=False)
    return card


def listed_venue(vendor_id):
    """The card of a venue couples can see (a merged duplicate -> the kept one), or None: hidden, not a venue, not found."""
    rows = [r for r in _search_all(11, [{"Vendor_ID": vendor_id}]) if r.get("Vendor_ID") == vendor_id]
    it = follow_merge(rows[0]) if rows else None
    if not it or it.get("Category") != "Venue" or str(it.get("Validated_Data")) != "1":
        return None
    return card_from_row(it)


def listed_vendor(vendor_id):
    """listed_venue for ANY category (REC_COMPARE_ANY_CATEGORY): the card of a vendor couples can see, or None."""
    rows = [r for r in _search_all(11, [{"Vendor_ID": vendor_id}]) if r.get("Vendor_ID") == vendor_id]
    it = follow_merge(rows[0]) if rows else None
    if not it or not it.get("Category") or str(it.get("Validated_Data")) != "1":
        return None
    return card_from_row(it)


def card_from_row(it):
    """A table-11 row -> the card shape vendor_card returns (venue or photographer / entertainer)."""
    img = it.get("image_1")
    if it.get("Category") in PE_CATEGORIES:   # photographer / entertainer shown earlier in this chat
        cat = it["Category"]
        lo, hi = it.get("flt_min_venue_fee"), it.get("flt_max_venue_fee")   # P/E: primary PDF package prices
        return {"vendor_id": it.get("Vendor_ID"), "vendor_idx": it.get("id"), "name": it.get("Name"),
                "state": _pe_state(it.get("State"), ""), "category": cat,
                "venue_type": (it.get("Type_of_Photography") if cat == "Photography"
                               else it.get("Type_of_Entertainment")) or cat,
                "price_range": [lo, hi] if lo else None, "image": img,
                "description": (it.get("Description") or "")[:300]}
    if it.get("Category") in LISTING_CATEGORIES:   # florist / beauty / caterer / planner shown earlier: no pricing
        c = dict(_listing_item(it, it["Category"], "", []), image=img)
        c.pop("florist_pricing", None)   # saved/earlier cards stay figure-free for every tier, as before
        return c
    return {"vendor_id": it.get("Vendor_ID"), "vendor_idx": it.get("id"), "name": it.get("Name"),
            "state": it.get("State"), "address": it.get("Address"), "category": it.get("Category"),
            "venue_type": it.get("flt_venue_types") or it.get("Venue_Type"),
            "max_capacity_seated": it.get("Max_Capacity_Seated"),
            "venue_fee_range": [it.get("flt_min_venue_fee"), it.get("flt_max_venue_fee")],
            "image": img, "description": (it.get("Description") or "")[:300],
            **({"setting_tags": list(it.get("flt_venue_attributes") or [])} if config.PHOTO_FIRST else {})}


NAME_SEARCH_PAGE = 20   # venues per name search


def name_search(term, token="", per_page=NAME_SEARCH_PAGE, category="Venue"):
    """Venue lookup by name (lookup.py, 2026-10-26): the Discovery venue search (Search_Input = the name or one of
    its words, all states, most clicked first), from the Railway search-api for EVERY user (milliseconds) with ep119
    as the fallback. The first version read table 11 through the metadata API: a full scan returning ~15 KB rows,
    measured 2026-10-26 at >20 s per call (timeouts), so every lookup fell back to the model after 6 s.
    term: words, e.g. "kohl mansion" / "oheka". Returns the card shape (+ google_name "" - not on this path)."""
    term = re.sub(r"[^a-z0-9 ]", " ", (term or "").lower())
    term = re.sub(r"\s+", " ", term).strip()
    if len(term) < 2:
        return []
    params = venue_search_params(states=[], keyword=term, sort_by="popular_desc", page_size=int(per_page))
    params["Category_Input"] = category or "Venue"    # 2026-11-07: photographers, florists, ... by name too
    d, why = railway_search.railway_get(token, params) if token else (None, "no_token")
    if d is None:
        d = _get(config.API_SEARCH_GROUP + "/wptp_updated_mappings_search", token, params)
    out = []
    for v in _venue_result(d or {})["venues"]:
        if v.get("vendor_id"):
            out.append(dict(v, category=category or "Venue", google_name=""))
    return out


_WEDDING_WORDS = re.compile(r"wedding|reception|ceremony|bride|groom|married|our event|rehearsal", re.I)


def top_venues_for_warm(per_state=40, max_pages=4):
    """Vendor ids for the pricing warmer (pricing_warm.py, 2026-11-02): validated venues with pricing, most clicked
    first, through the METADATA token (ep119 is auth=user, so the warmer has no user token to search with). Takes
    up to `per_state` per state from the national most-clicked list, so small states keep their top venues. The
    metadata search sorts server-side when it honours `sort`; when it does not, the rows still are priced venues and
    the per-state cap still applies. Up to 2,000 rows read, once per warm-up."""
    rows, page = [], 1
    while page <= max_pages:
        d = _meta("POST", "/table/11/content/search",
                  json={"search": [{"Category": "Venue"}, {"flt_space_count|>": 0}],
                        "sort": {"Clicks_on_Venue": "desc"}, "page": page, "per_page": 500})
        rows += (d or {}).get("items", [])
        if not d or not d.get("nextPage"):
            break
        page += 1
    rows.sort(key=lambda it: -int(it.get("Clicks_on_Venue") or 0))
    per, out, seen = {}, [], set()
    for it in rows:
        vid = it.get("Vendor_ID")
        if not vid or vid in seen or str(it.get("Validated_Data")) != "1":
            continue
        st = it.get("State")
        st = (st[0] if isinstance(st, list) and st else str(st or "")).split(",")[0].strip() or "?"
        if per.get(st, 0) >= per_state:
            continue
        per[st] = per.get(st, 0) + 1
        seen.add(vid)
        out.append(vid)
    return out


def hidden_pdf_ids(vendor_id, pdf_ids):
    """Which of these PDF ids are hidden FOR THIS LISTING? (owner 2026-12-18: hiding a PDF takes its prices off the listing.)
    PDF_ID is NOT unique in table 10 (7 ids have two rows, 6 of them on two different listings), so the id alone is not enough:
    an id counts as hidden only when a table-10 row with that PDF_ID and Show_PDF false sits on this listing or on a listing
    merged into it (table 11 merged_into). One table-10 read per listing (the (Vendor_ID, PDF_ID) index), one per merged-in
    listing (normally none), never one per PDF. An id with no hidden row on the listing is not hidden. Two rows on the same
    listing: hidden if either is."""
    ids = {str(p) for p in pdf_ids or [] if p not in (None, "")}
    if not ids or not vendor_id:
        return set()
    listings = [vendor_id] + [r.get("Vendor_ID") for r in _search_all(11, [{"merged_into": vendor_id}])
                              if r.get("merged_into") == vendor_id and r.get("Vendor_ID")]
    hidden = set()
    for lid in listings:
        for r in _search_all(10, [{"Vendor_ID": lid}]):
            if r.get("Vendor_ID") == lid and r.get("Show_PDF") is False and str(r.get("PDF_ID")) in ids:
                hidden.add(str(r.get("PDF_ID")))
    return hidden


def venue_details(vendor_id, with_amounts, with_currency=False):
    """Facts we already extracted but the PI panel doesn't show: per-space menu/bar per person, off-peak
    (lowest Saturday) prices, peak months, other fees, preferred vendors, outdoor ceremony space - from
    table 36 (latest extraction per PDF) - plus Google rating/reviews from table 11's google_data_cache.

    Reads tables directly with the metadata token, so the paywall is enforced HERE: amounts only when
    with_amounts (Forever, DETAIL: FULL)."""
    t11 = [r for r in _search_all(11, [{"Vendor_ID": vendor_id}]) if r.get("Vendor_ID") == vendor_id]
    if t11:   # merged duplicate -> the kept vendor's facts (its PDFs moved there)
        t11 = [follow_merge(t11[0])]
        vendor_id = t11[0].get("Vendor_ID") or vendor_id
    rows = [r for r in _search_all(36, [{"VENDOR_ID": vendor_id}]) if r.get("VENDOR_ID") == vendor_id]
    hid = hidden_pdf_ids(vendor_id, (r.get("PDF_ID") for r in rows))   # 2026-12-18: a hidden PDF's prices are not shown or used
    rows = [r for r in rows if str(r.get("PDF_ID")) not in hid]
    latest = {}
    for r in rows:   # dedupe: latest extraction per (PDF, space)
        k = (r.get("PDF_ID"), r.get("Venue_Space_Name") or "")
        if k not in latest or (r.get("last_extracted_at") or "") > (latest[k].get("last_extracted_at") or ""):
            latest[k] = r
    money = ("Venue_Fee_on_a_Peak_Season_Saturday", "Venue_Fee_on_Lowest_Saturday",
             "Per_Person_Food_and_Beverage_on_a_Peak_Season_Saturday", "Per_Person_Food_and_Beverage_on_Lowest_Saturday",
             "Food_and_Beverage_Min_on_a_Peak_Season_Saturday", "Food_and_Beverage_Min_on_Lowest_Saturday",
             "Base_Menu_Fee_Per_Person", "Base_Bar_Package_Per_Person", "Ceremony_Fee", "Admin_Service_Fee")
    plain = ("Months__Highest_Pricing", "Months__Lowest_Pricing", "FB_Spend_Min_Type", "Additional_Fees",
             "Outside_Ceremony_Space", "Preferred_Vendors", "Guest_Min_Highest_Sat", "Guest_Min_Lowest_Sat",
             "Max_Capacity_Seated", "Pricing_Year", "Venue_Offering")
    spaces = []
    for r in list(latest.values())[:6]:
        sp = {"space": r.get("Venue_Space_Name") or ""}
        if with_currency and r.get("Currency"):     # table 36 holds it for non-USD readings only
            sp["Currency"] = r["Currency"]
        for f in plain:
            if r.get(f) not in (None, "", 0):
                sp[f] = r[f]
        desc = r.get("Additional_Fees_Description") or ""
        if with_amounts:
            for f in money:
                if r.get(f) not in (None, "", 0):
                    sp[f] = r[f]
            if desc:
                sp["Additional_Fees_Description"] = desc[:300]
        spaces.append(sp)
    out = {"vendor_id": vendor_id, "spaces": spaces,
           "note": "Peak = peak-season Saturday; 'Lowest' = the cheapest Saturday rate in the PDF. 0/blank = not in the PDF."}
    # What the place is like (2026-11-07, venue questions beyond price): the type, vibes and description our
    # extraction already holds in table 36 - and where each part of this answer comes from, for the SOURCES rule.
    first = next(iter(latest.values()), {}) if latest else {}
    about = {k: first.get(f) for k, f in (("venue_type", "Venue_Type"), ("vibes", "Venue_Attributes"),
                                          ("offering", "Venue_Offering"), ("description", "Description"),
                                          ("about", "Vendor_Blurb"), ("name", "VENUE_NAME")) if first.get(f)}
    if about:
        out["about"] = about
    year = next((r.get("Pricing_Year") for r in latest.values() if r.get("Pricing_Year")), "")
    vname = first.get("VENUE_NAME") or "this venue"
    out["sources"] = {"spaces_and_about": "%s pricing PDF on Tulle%s" % (vname, " (%s)" % year if year else ""),
                      "google": "Google reviews of %s" % vname}
    g = (t11[0].get("google_data_cache") or {}) if t11 else {}
    if g.get("rating"):
        revs = []
        for rv in (g.get("reviews") or [])[:5]:
            text = (rv.get("text") or "").strip()
            if text:
                revs.append({"rating": rv.get("rating"), "when": rv.get("relative_time_description"),
                             "about_a_wedding": bool(_WEDDING_WORDS.search(text)), "text": text[:400]})
        out["google"] = {"rating": g.get("rating"), "review_count": g.get("user_ratings_total"),
                         "note": "Rating covers ALL Google reviews of the place, not only weddings; we hold at most 5 review texts.",
                         "reviews": revs}
    return out


DETAILS_CACHE = _TTLCache(config.PRICING_CACHE_S, 1000)


def cached_venue_details(vendor_id, with_amounts):
    """venue_details through a TTL cache, keyed by (vendor, amounts): no token and no user in it. For the side-by-side
    compare (2026-11-22), where a guest-count what-if re-reads the same venues."""
    key = (str(vendor_id or "").strip(), bool(with_amounts))
    if DETAILS_CACHE.ttl > 0:
        hit = DETAILS_CACHE.get(key)
        if hit is not None:
            return hit
    d = venue_details(vendor_id, with_amounts)   # module lookup on purpose: tests monkeypatch it
    if DETAILS_CACHE.ttl > 0 and d and (d.get("spaces") or d.get("google")):
        DETAILS_CACHE.put(key, d)
    return d


# ---------------------------------------------------------------- conversations (tables 42/43) + memory (80)
# Written by the SERVICE with the metadata token, never by the browser, and every read checks ownership,
# so one couple can never load another couple's chat by guessing an id.

CHATS_TABLE, MESSAGES_TABLE, MEMORY_TABLE = 42, 43, 80


def create_chat(user_id, title):
    return _meta("POST", "/table/%d/content" % CHATS_TABLE, json={"user_id": int(user_id), "title": title[:120]})


def replace_compare_widget(chat_id, widget, text=None, match_ids=None):
    """REC_COMPARE_MEMORY: a what-if on a Compare saved in this chat swaps the stored side by side (the newest one for the
    SAME venues) for the new one, in place: no new turn, so a reopened chat shows one Compare, and the model reads the
    figures the couple now sees. `match_ids`: the venues of the Compare being replaced when the what-if CHANGED the venues
    (default: the new widget's own venues). True when a row was changed."""
    cid = int(chat_id)
    ids = sorted(str(v) for v in match_ids) if match_ids else sorted(
        str(v.get("vendor_id")) for v in (widget or {}).get("venues") or [] if isinstance(v, dict))
    rows = [r for r in _search_all(MESSAGES_TABLE, [{"chat_id": cid}]) if int(r.get("chat_id") or 0) == cid]
    rows.sort(key=lambda r: (r.get("created_at") or 0, r.get("id") or 0), reverse=True)
    for r in rows:
        cards = r.get("cards") or []
        hit = next((i for i, c in enumerate(cards) if isinstance(c, dict) and c.get("meta") == "widget"
                    and isinstance(c.get("widget"), dict) and c["widget"].get("type") == (widget or {}).get("type")
                    and sorted(str(v.get("vendor_id")) for v in c["widget"].get("venues") or [] if isinstance(v, dict)) == ids), None)
        if hit is None:
            continue
        new = list(cards)
        new[hit] = {"meta": "widget", "widget": widget}
        changes = {"cards": new}
        if text:
            changes["content"] = text
        _put_full(MESSAGES_TABLE, r, changes)
        return True
    return False


def _put_full(table_id, row, changes):
    """Metadata PATCH silently no-ops (memory: reference_xano_write_access) - PUT the full record."""
    body = {k: v for k, v in row.items() if k not in ("id",)}
    body.update(changes)
    _meta("PUT", "/table/%d/content/%d" % (table_id, int(row["id"])), json=body)


def touch_chat(chat_row):
    _put_full(CHATS_TABLE, chat_row, {"updated_at": int(dt.datetime.now(dt.timezone.utc).timestamp() * 1000)})


def list_chats(user_id):
    uid = int(user_id)
    rows = [r for r in _search_all(CHATS_TABLE, [{"user_id": uid}]) if int(r.get("user_id") or 0) == uid]
    rows.sort(key=lambda r: r.get("updated_at") or r.get("created_at") or 0, reverse=True)
    return [{"id": r["id"], "title": r.get("title") or "", "updated_at": r.get("updated_at"),
             "created_at": r.get("created_at")} for r in rows]


def get_chat(user_id, chat_id):
    """Chat row if it belongs to this user, else None."""
    try:
        r = _meta("GET", "/table/%d/content/%d" % (CHATS_TABLE, int(chat_id)))
    except XanoError:
        return None
    return r if r and int(r.get("user_id") or 0) == int(user_id) else None


# ---------------------------------------------------------------- "My wedding" budget items (table 33, 2026-11-08)
def package_add(row):
    return _meta("POST", "/table/33/content", json=row)


def package_set_selected(user_id, item_id, selected):
    """Soft remove / restore one of the couple's budget items. False when it isn't theirs."""
    r = _meta("GET", "/table/33/content/%d" % int(item_id))
    if not r or int(r.get("user_id") or 0) != int(user_id):
        return False
    _put_full(33, r, {"Selected": bool(selected)})
    return True


def package_update(user_id, item_id, changes, price=None, paid=None):
    """Edit one of the couple's budget items (notes / file / price / paid). False when it isn't theirs.
    Balance_Left is recomputed whenever price or paid moves."""
    try:
        r = _meta("GET", "/table/33/content/%d" % int(item_id))
    except XanoError:
        return False                     # no such row -> the endpoint answers 404, not 500
    if not r or int(r.get("user_id") or 0) != int(user_id):
        return False
    ch = dict(changes or {})
    if price is not None or paid is not None:
        tot = max(0, min(int(price if price is not None else (r.get("total_cost") or 0)), 10_000_000))
        pd = max(0, min(int(paid if paid is not None else (r.get("Balance_Paid") or 0)), tot))
        ch.update({"total_cost": tot, "Balance_Paid": pd, "Balance_Left": tot - pd})
    if ch:
        _put_full(33, r, ch)
    return True


# ---------------------------------------------------------------- "My wedding" plan (table 90, 2026-11-07)
PLAN_TABLE = 90


PICK_SOURCE = "pick"      # the couple's pick from Compare (compare.set_pick); never a row of the old plan


def plan_items(user_id, include_removed=False, picks=False):
    """The old plan's rows; picks=True = only the Compare pick's rows. The two never mix."""
    uid = int(user_id)
    rows = [r for r in _search_all(PLAN_TABLE, [{"user_id": uid}]) if int(r.get("user_id") or 0) == uid
            and (r.get("source") == PICK_SOURCE) == bool(picks)]
    if not include_removed:
        rows = [r for r in rows if (r.get("status") or "active") == "active"]
    return sorted(rows, key=lambda r: (r.get("created_at") or 0, r.get("id") or 0))


def plan_add(row):
    return _meta("POST", "/table/%d/content" % PLAN_TABLE, json=row)


def plan_remove(user_id, item_id):
    """Soft delete (kept for the A/B read). False when the item isn't this couple's."""
    r = _meta("GET", "/table/%d/content/%d" % (PLAN_TABLE, int(item_id)))
    if not r or int(r.get("user_id") or 0) != int(user_id):
        return False
    _put_full(PLAN_TABLE, r, {"status": "removed",
                              "removed_at": int(dt.datetime.now(dt.timezone.utc).timestamp() * 1000)})
    return True


def add_message(chat_id, role, content, cards=None, chips=None):
    _meta("POST", "/table/%d/content" % MESSAGES_TABLE,
          json={"chat_id": int(chat_id), "role": role, "content": content or "",
                "cards": cards or [], "chips": chips or []})


def get_messages(chat_id):
    cid = int(chat_id)
    rows = [r for r in _search_all(MESSAGES_TABLE, [{"chat_id": cid}]) if int(r.get("chat_id") or 0) == cid]
    rows.sort(key=lambda r: (r.get("created_at") or 0, r.get("id") or 0))
    # "Show 3 more" cards are stored in the same cards column flagged more=True (no schema change) and
    # split back out here, so `cards` is exactly what it was before the feature for any older client.
    # A turn written by POST /rec/more (the couple paid a question for 3 more) has its cards flagged
    # via_more=True; it is reported as is_more so it never becomes the source of a new "more" pool.
    return [parse_message_row(r) for r in rows]


def parse_message_row(r):
    """One rec_messages row -> a turn. Also reads the hidden {"meta": "search"} entry (2026-10-14): the search
    filters this answer used (location, city, guests, price caps), so "Show 3 more" and the next question keep
    them. It is never a card; `filters` is server-side state the page doesn't get (app.chat_detail drops it)."""
    allc = [c for c in (r.get("cards") or []) if isinstance(c, dict)]
    meta = next((c for c in allc if c.get("meta") == "search"), None)
    widgets = [c["widget"] for c in allc if c.get("meta") == "widget" and isinstance(c.get("widget"), dict)]
    qmeta = next((c for c in allc if c.get("meta") == "questions"), None)   # thin-profile questions (2026-10-26)
    upsold = any(c.get("meta") == "upsell" for c in allc)
    smeta = next((c for c in allc if c.get("meta") == "sources"), None)   # the answer's sources (2026-11-07)
    allc = [c for c in allc if not c.get("meta")]
    strip = lambda c: {k: v for k, v in c.items() if k not in ("more", "via_more")}
    turn = {"id": r.get("id"), "role": r["role"], "text": r.get("content") or "",
            "cards": [strip(c) for c in allc if not c.get("more")],
            "more_cards": [strip(c) for c in allc if c.get("more")],
            "is_more": any(c.get("via_more") for c in allc),
            "chips": r.get("chips") or [],
            "widgets": widgets,   # cost-tool widgets (2026-10-25), stored as hidden {"meta": "widget"} entries
            # 2026-10-26: the opening's thin-profile questions (answers to them are saved on the next turn) and
            # whether this answer carried the price-question upgrade prompt (at most once per chat).
            "questions": list(qmeta.get("questions") or []) if qmeta else [],
            "upsell_shown": upsold,
            "sources": list(smeta.get("sources") or []) if smeta else []}
    if meta and isinstance(meta.get("filters"), dict):
        turn["filters"] = meta["filters"]
    if any(isinstance(c, dict) and c.get("meta") == "full" for c in (r.get("cards") or [])):   # REC_FULL_ANSWERS
        turn["full_answer"] = True
    pmeta = next((c for c in (r.get("cards") or []) if isinstance(c, dict) and c.get("meta") == "pf"), None)   # REC_PHOTO_FIRST rows only
    if pmeta:
        turn["pf_meta"] = {k: pmeta.get(k) for k in ("lookup", "venue_request", "unmatched_name")}
    return turn


def get_memory(user_id):
    uid = int(user_id)
    rows = [r for r in _search_all(MEMORY_TABLE, [{"user_id": uid}]) if int(r.get("user_id") or 0) == uid]
    return rows[0] if rows else None


# Entries the model-note cap never trims: preference answers, the skip marker, and the opening's thin-profile
# question markers (pref_asked, 2026-10-26: a question is asked on at most profile_questions.MAX_ASKS openings).
_HIDDEN_KINDS = ("pref", "pref_skipped", "pref_asked")


def add_memory_note(user_id, note, cap=20):
    row = get_memory(user_id)
    notes = list((row or {}).get("notes") or [])
    note = note.strip()[:200]
    if not note or any(n.get("note", "").lower() == note.lower() for n in notes):
        return
    # The cap trims the model's own notes only - never the couple's preference answers (kind pref/pref_skipped).
    kept = [n for n in notes if n.get("kind") in _HIDDEN_KINDS]
    own = [n for n in notes if n.get("kind") not in _HIDDEN_KINDS]
    notes = kept + (own + [{"note": note, "at": today()}])[-cap:]
    now_ms = int(dt.datetime.now(dt.timezone.utc).timestamp() * 1000)
    if row:
        _put_full(MEMORY_TABLE, row, {"notes": notes, "updated_at": now_ms})
    else:
        _meta("POST", "/table/%d/content" % MEMORY_TABLE, json={"user_id": int(user_id), "notes": notes})


def set_preferences(user_id, answers, skipped=False):
    """Replace the couple's preference answers in rec_memory.notes (kind="pref", one entry per question).
    skipped=True with no answers stores a hidden pref_skipped marker so the questions aren't pushed again.
    Returns the new pref entries (what the page tells the couple was added)."""
    row = get_memory(user_id)
    notes = list((row or {}).get("notes") or [])
    # Answers to the opening's inline questions with no questionnaire question (area, guests - 2026-10-26) survive
    # a questionnaire save unless it sets them itself.
    keep_inline = [n for n in notes if n.get("kind") == "pref" and n.get("key") in prefs.INLINE_IDS
                   and n.get("key") not in (answers or {})]
    notes = [n for n in notes if n.get("kind") not in ("pref", "pref_skipped")]
    new = [dict(n, at=today()) for n in prefs.to_notes(answers)]
    if not new and skipped:
        new = [{"kind": "pref_skipped", "at": today()}]
    notes = new + keep_inline + notes
    _write_notes(user_id, row, notes)
    return new


def _write_notes(user_id, row, notes):
    now_ms = int(dt.datetime.now(dt.timezone.utc).timestamp() * 1000)
    if row:
        _put_full(MEMORY_TABLE, row, {"notes": notes, "updated_at": now_ms})
    else:
        _meta("POST", "/table/%d/content" % MEMORY_TABLE, json={"user_id": int(user_id), "notes": notes})


def merge_preferences(user_id, answers, src="chat"):
    """Add / replace ONLY the given answers (the opening's thin-profile questions, 2026-10-26: a tap or a typed
    reply), keeping every other answer and note. Same rec_memory row and note shape as set_preferences; entries
    carry src="chat" so prefs.asked() still offers the full questionnaire. Returns the new pref entries."""
    new = [dict(n, at=today(), src=src) for n in prefs.to_notes(answers)]
    if not new:
        return []
    row = get_memory(user_id)
    keys = {n["key"] for n in new}
    notes = [n for n in list((row or {}).get("notes") or [])
             if not (n.get("kind") == "pref" and n.get("key") in keys)]
    _write_notes(user_id, row, new + notes)
    return new


def mark_questions_asked(user_id, ids):
    """Hidden pref_asked markers (no "note", so not shown in the panel) for the thin-profile questions an opening
    showed. profile_questions.questions() stops asking one after MAX_ASKS markers."""
    if not ids:
        return
    row = get_memory(user_id)
    notes = list((row or {}).get("notes") or []) + [{"kind": "pref_asked", "key": i, "at": today()} for i in ids]
    _write_notes(user_id, row, notes)


# ---------------------------------------------------------------- Mixpanel (server side)

def mp_track(user_id, event, props):
    """Fire-and-forget Mixpanel event, distinct_id = String(user.id) like the client. "ip": "0" so
    Mixpanel doesn't geolocate the user to the Railway server. Never raises."""
    if not config.MIXPANEL_TOKEN:
        return
    try:
        if str(event).startswith("rec_"):
            import plan as _plan     # 2026-11-07: every Planner event carries the plan A/B arm
            props = dict(props, ab_plan=_plan.arm(user_id))
            import photo_first as _pf  # 2026-11-27: and the photo-first 50/50 arm ('photo_first' | 'control' | 'off')
            props = dict(props, pf_arm=_pf.arm(user_id))
        import free_trial as _ft  # 2026-12-27: the free-question experiment's half, on every event of an account in it
        if _ft.event_arm(user_id):
            props = dict(props, **{_ft.ARM_PROP: _ft.event_arm(user_id)})
        body = [{"event": event, "properties": dict(props, token=config.MIXPANEL_TOKEN,
                                                    distinct_id=str(user_id), ip="0",
                                                    time=int(dt.datetime.now(dt.timezone.utc).timestamp()))}]
        requests.post("https://api.mixpanel.com/track?ip=0", json=body, timeout=10)
    except Exception:
        pass



CONTEXT_MAX = 1000


def set_user_context(user_id, text):
    """The couple's own free-text context (max 1,000 chars), read into every conversation."""
    text = (text or "").strip()[:CONTEXT_MAX]
    row = get_memory(user_id)
    now_ms = int(dt.datetime.now(dt.timezone.utc).timestamp() * 1000)
    if row:
        _put_full(MEMORY_TABLE, row, {"user_context": text, "updated_at": now_ms})
    else:
        _meta("POST", "/table/%d/content" % MEMORY_TABLE,
              json={"user_id": int(user_id), "notes": [], "user_context": text})
    return text


def has_beta_feedback(user_id):
    uid = int(user_id)
    return any(int(r.get("user_id") or 0) == uid for r in _search_all(config.FEEDBACK_TABLE_ID, [{"user_id": uid}]))


def add_beta_feedback(row):
    return _meta("POST", "/table/%d/content" % config.FEEDBACK_TABLE_ID, json=row)


def delete_memory_note(user_id, index):
    row = get_memory(user_id)
    notes = list((row or {}).get("notes") or [])
    # `index` counts VISIBLE notes (the panel lists only entries with a "note"); hidden markers such as
    # pref_skipped must not shift which one gets deleted.
    visible = [i for i, n in enumerate(notes) if n.get("note")]
    if not row or not (0 <= int(index) < len(visible)):
        return notes
    notes.pop(visible[int(index)])
    _put_full(MEMORY_TABLE, row, {"notes": notes})
    return notes


# ---------------------------------------------------------------- cost tools (2026-10-25)
# The same GETs the WeWeb Cost tools / Budget tabs make, with the user's own token. WeWeb sends the token in an
# Auth_Token header as well as Authorization, so we send both (Xano reads Authorization; Auth_Token is harmless).
# Reference tables (state averages, guest modifiers, categories) change rarely: cached in process for an hour.

_REF_TTL_S = 3600
_REF = {}


def _app_get(path, token, params=None):
    return _get(config.API_APP_GROUP + path, token, params, extra_headers={"Auth_Token": token or ""})


def _cached(key, fetch):
    hit = _REF.get(key)
    now = dt.datetime.now(dt.timezone.utc).timestamp()
    if hit and now - hit[0] < _REF_TTL_S:
        return hit[1]
    val = fetch()
    _REF[key] = (now, val)
    return val


def state_average_rows(token):
    """Xano table 4 via GET /admin_location_adjustment: [{State, Cost_of_Average_Wedding, ...}] (53 rows)."""
    return _cached("t4", lambda: _app_get("/admin_location_adjustment", token) or [])


def guest_modifier(token, guest_count):
    """Xano table 3 via GET /number_of_guests?Guest_count=N (exact match on "0".."300" in steps of 5) ->
    the Modifier as a float, or None (no row - e.g. 7 - or not a number)."""
    def fetch():
        d = _app_get("/number_of_guests", token, {"Guest_count": int(guest_count)})
        first = d[0] if isinstance(d, list) and d else (d.get("items") or [None])[0] if isinstance(d, dict) else None
        try:
            v = float((first or {}).get("Modifier"))
        except (TypeError, ValueError):
            return None
        return v if v > 0 else None
    return _cached(("t3", int(guest_count)), fetch)


def budget_categories(token):
    """Xano table 19 via GET /budget_breakdown_current_budget_breakdown: 13 categories with Budget_Focus_* %."""
    return _cached("t19", lambda: _app_get("/budget_breakdown_current_budget_breakdown", token) or [])


def user_packages(token, user_id):
    """The couple's budget items (Xano table 33) via GET /packages?user_id=, re-filtered to this user in code."""
    uid = int(user_id)
    rows = _app_get("/packages", token, {"user_id": uid}) or []
    return [r for r in rows if isinstance(r, dict) and int(r.get("user_id") or 0) == uid]


def venue_quotes(token, email):
    """The couple's manually entered venue quotes (Venue Calculator, venue_calculator_entries_v1, ep196) via the
    app's GET ?user_email=&page=&per_page=. NOTE ep196 is PUBLIC and filters by the email it is given; we only
    ever pass the verified user's own email, and re-filter in code."""
    email = (email or "").strip().lower()
    if not email:
        return []
    out, page = [], 1
    while page <= 10:
        d = _app_get("/venue_calculator_entries_v1", token, {"user_email": email, "page": page, "per_page": 50}) or {}
        items = d.get("items") if isinstance(d, dict) else d
        out += [r for r in items or [] if (r.get("user_email") or "").strip().lower() == email]
        if not isinstance(d, dict) or not d.get("nextPage"):
            break
        page += 1
    return out
