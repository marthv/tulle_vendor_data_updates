"""Upload comparison message for #(configured channel): hands the reviewer the answer when a couple uploads a pricing PDF.

For every new pending upload (Xano table 6, wptp_pending_uploads) the bot posts ONE message, information only (no
buttons, nothing changes from it; owner rule "the bot proposes, never changes"):

  1. what was uploaded (venue name as typed, category, address as typed, year, time, file size, Drive link)
  2. up to 3 listings that may be the same venue, with a plain label (strong match / possible / none) and how it matched
  3. the PDFs we already hold for the top listing (newest first, 5 shown)
  4. an "exact copy" line: the new file's size (and md5 once Make has copied it to Drive) against the held PDFs'
     Drive metadata. Three outputs only: "Exact copy of ...", "Not an exact copy of any PDF we hold for these
     listings", "Could not check: <why>". Never "duplicate" on similarity.

PRIVACY: the Upload record below has NO field for the couple's name or email. from_row() reads the email only to
make a short one-way key (sender_key) used to spot a double submit, and never keeps it. Nothing personal can reach
the message, the logs or the stored state (the state holds table-6 ids and Slack timestamps only).

Read-only everywhere: table 6 through xano_ro (GET), listings from the public ep258 index, PDFs through xano_search's
filtered read, Drive through drive_ro (metadata only, no downloads). OFF unless UPLOAD_COMPARE_SLACK=1 and
UPLOAD_COMPARE_CHANNEL is set; it never posts anywhere else. Not wired to any live service until the owner says so.
"""
from __future__ import annotations

import concurrent.futures as cf
import hashlib
import json
import logging
import re
import threading
import time
import unicodedata
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path

import requests

import cards
import config
import drive_ro

log = logging.getLogger("slack_qa.upload_compare")

TABLE_PENDING = 6
INDEX_URL = "https://xqtb-2ma7-ijfy.n7e.xano.io/api:GynP5T1B/venue/suggest_index"
VENDOR_PAGE = "https://www.tulletogether.app/vendors/"
INDEX_TTL = 6 * 3600
MAX_CANDIDATES = 3
MAX_PDFS_SHOWN = 5
MAX_PDFS_COMPARED = 15
DRIVE_SECONDS = 25
EMPTY_MD5 = "d41d8cd98f00b204e9800998ecf8427e"

# the popup's Category values are not documented anywhere I could read; unknown ones fall through to "no index"
CATEGORY_INDEX = {"venue": "Venue", "food and beverage": "Food and Beverage", "food & beverage": "Food and Beverage",
                  "catering": "Food and Beverage", "caterer": "Food and Beverage", "flowers": "Flowers",
                  "florist": "Flowers", "floral": "Flowers", "photography": "Photography",
                  "photographer": "Photography", "videography": "Photography", "beauty": "Beauty", "hair": "Beauty",
                  "makeup": "Beauty", "entertainment": "Entertainment", "band": "Entertainment",
                  "dj": "Entertainment", "music": "Entertainment"}

STATES = {"AL": "Alabama", "AK": "Alaska", "AZ": "Arizona", "AR": "Arkansas", "CA": "California", "CO": "Colorado",
          "CT": "Connecticut", "DE": "Delaware", "DC": "District of Columbia", "FL": "Florida", "GA": "Georgia",
          "HI": "Hawaii", "ID": "Idaho", "IL": "Illinois", "IN": "Indiana", "IA": "Iowa", "KS": "Kansas",
          "KY": "Kentucky", "LA": "Louisiana", "ME": "Maine", "MD": "Maryland", "MA": "Massachusetts",
          "MI": "Michigan", "MN": "Minnesota", "MS": "Mississippi", "MO": "Missouri", "MT": "Montana",
          "NE": "Nebraska", "NV": "Nevada", "NH": "New Hampshire", "NJ": "New Jersey", "NM": "New Mexico",
          "NY": "New York", "NC": "North Carolina", "ND": "North Dakota", "OH": "Ohio", "OK": "Oklahoma",
          "OR": "Oregon", "PA": "Pennsylvania", "RI": "Rhode Island", "SC": "South Carolina", "SD": "South Dakota",
          "TN": "Tennessee", "TX": "Texas", "UT": "Utah", "VT": "Vermont", "VA": "Virginia", "WA": "Washington",
          "WV": "West Virginia", "WI": "Wisconsin", "WY": "Wyoming"}
CITY_ALIASES = {"new york": ("ny", "nyc", "new york city")}     # "620 5th Ave, Ny, Ny" is New York
STATE_NAMES = {v.lower(): k for k, v in STATES.items()}


# --- the upload (no personal fields exist here) -----------------------------------------------------------------------
@dataclass(frozen=True)
class Upload:
    id: int
    name: str                  # venue name as typed
    category: str
    venue_type: str
    address: str               # venue address as typed
    state: str
    years: str
    submitted_ms: int | None
    drive_link: str
    sizes: tuple               # bytes of each attached file, as Xano stored them (names are never kept)
    sender_key: str = field(default="", repr=False, compare=False)   # one-way, only for spotting a double submit


def _s(v) -> str:
    return re.sub(r"\s+", " ", str(v if v is not None else "")).strip()


def from_row(row: dict) -> Upload:
    files = row.get("Files") or []
    if isinstance(files, str):
        try:
            files = json.loads(files)
        except ValueError:
            files = []
    sizes = tuple(int(f["size"]) for f in files if isinstance(f, dict) and str(f.get("size") or "").isdigit())
    email = _s(row.get("User_Email")).lower()
    key = hashlib.sha256(email.encode()).hexdigest()[:12] if email else ""
    try:
        ts = int(row.get("Time_of_Submission"))
    except (TypeError, ValueError):
        ts = None
    return Upload(id=int(row["id"]), name=_s(row.get("Name")), category=_s(row.get("Category")),
                  venue_type=_s(row.get("Venue_Type")),
                  address=_s(row.get("Address")) or _s(row.get("Location_City_State_or_Country_if_International")),
                  state=_s(row.get("State")), years=_s(row.get("What_year_of_pricing_is_this_for")),
                  submitted_ms=ts, drive_link=_s(row.get("Google_Drive_Link")), sizes=sizes, sender_key=key)


# --- matching ---------------------------------------------------------------------------------------------------------
def norm(s) -> str:
    t = unicodedata.normalize("NFKD", str(s or "")).encode("ascii", "ignore").decode().lower()
    t = re.sub(r"['`’�]", "", t).replace("&", " and ").replace("+", " and ")
    t = re.sub(r"[^a-z0-9]+", " ", t)
    return " ".join(w for w in t.split() if w != "the")


def parse_state(address: str, state_field: str = "") -> str:
    """Two-letter code from the State field, else from the address ("..., Dallas, TX 75203", "Ny, Ny 10020", "..., Texas"). '' = unknown."""
    for cand in (state_field,):
        c = _s(cand)
        if c.upper() in STATES:
            return c.upper()
        if c.lower() in STATE_NAMES:
            return STATE_NAMES[c.lower()]
    a = _s(address)
    m = re.search(r"\b([A-Za-z]{2})\b[\s,]*(?:\d{5}(?:-\d{4})?)?\s*(?:,?\s*(?:USA|US|United States))?\s*$", a)
    if m and m.group(1).upper() in STATES:
        return m.group(1).upper()
    low = " " + norm_keep_the(a) + " "
    for name, code in sorted(STATE_NAMES.items(), key=lambda kv: -len(kv[0])):
        if f" {name} " in low:
            return code
    return ""


def norm_keep_the(s) -> str:
    return " ".join(re.sub(r"[^a-z0-9]+", " ", unicodedata.normalize("NFKD", str(s or "")).encode("ascii", "ignore").decode().lower()).split())


def _sim(a: str, b: str) -> float:
    if not a or not b:
        return 0.0
    try:
        from rapidfuzz import fuzz
        r = max(fuzz.ratio(a, b), fuzz.token_sort_ratio(a, b))
    except ImportError:                         # pragma: no cover - rapidfuzz is in requirements.txt
        import difflib
        r = 100 * difflib.SequenceMatcher(None, a, b).ratio()
    ta, tb = set(a.split()), set(b.split())
    if ta != tb and (ta < tb or tb < ta):       # one name is a strict part of the other: worth a look ("oak barn" in "oak barn weddings", at least 2 words), never "same"
        r = max(min(r, 88.0), 85.0) if len(min(ta, tb, key=len)) >= 2 else min(r, 88.0)
    return float(r)


@dataclass(frozen=True)
class Listing:
    vid: str
    name: str
    state: str                 # full name, as the index has it
    city: str                  # best effort; '' = not on file
    norm: str = field(default="", compare=False)

    @staticmethod
    def from_index(r) -> "Listing":
        return Listing(vid=str(r[1]), name=str(r[2]), state=str(r[3] or ""), city=str(r[4] or ""), norm=norm(r[2]))


@dataclass
class Candidate:
    listing: Listing
    label: str                 # "strong match" | "possible"
    sim: float
    how: str


def match(up: Upload, listings: list[Listing]) -> list[Candidate]:
    """Up to MAX_CANDIDATES listings that may be the same venue. Evidence only: the name, and the state and city read from
    the address. A listing whose state is known to differ is shown only when the name is a near-exact match."""
    n_up = norm(up.name)
    if not n_up:
        return []
    code = parse_state(up.address, up.state)
    up_state = STATES.get(code, "")
    addr = " " + norm_keep_the(up.address) + " "
    scored = []
    for l in listings:
        if not l.norm:
            continue
        city_n = norm_keep_the(l.city)
        # "The Mason Dallas" vs listing "The Mason" in Dallas: also try the typed name without the listing's city at the end
        alt = n_up[: -len(city_n)].strip() if city_n and n_up.endswith(" " + city_n) else ""
        # and the other way round: typed "Deity" vs a listing stored as "Deity Brooklyn" (its own city on the end of the name)
        l_alt = l.norm[: -len(city_n)].strip() if city_n and l.norm.endswith(" " + city_n) else ""
        s = max(_sim(n_up, l.norm), _sim(alt, l.norm) if alt else 0.0,
                _sim(n_up, l_alt) if l_alt else 0.0, _sim(alt, l_alt) if alt and l_alt else 0.0)
        if s >= 80:
            scored.append((s, l))
    out = []
    for s, l in scored:
        st = "unknown" if not (up_state and l.state) else ("same" if up_state.lower() == l.state.lower() else "different")
        city_n = norm_keep_the(l.city)
        if not city_n:
            city = "not on file"
        else:
            names = (city_n,) + CITY_ALIASES.get(city_n, ())
            city = "same" if any(f" {n} " in addr for n in names) else "not seen"
        if st == "different" and s < 95:
            continue
        if s >= 92 and st != "different" and city in ("same", "not on file") and not (st == "unknown" and city == "not on file"):
            label = "strong match"
        else:
            label = "possible"
        bits = [f"name {s:.0f}% alike"]
        bits.append({"same": f"same state ({code})", "different": f"different state (typed {code}, listing {l.state})",
                     "unknown": "state not clear from the address"}[st])
        bits.append({"same": f"city {l.city} is in the address", "not seen": f"city {l.city} not seen in the address",
                     "not on file": "listing has no city on file"}[city])
        out.append((0 if label == "strong match" else 1, -s, 0 if st == "same" else 1, l.vid, Candidate(l, label, s, "; ".join(bits))))
    out.sort(key=lambda t: t[:4])
    return [c for *_, c in out[:MAX_CANDIDATES]]


class ListingIndex:
    """The public ep258 index (id, Vendor_ID, name, state, best-effort city, quality), per category, cached INDEX_TTL.
    It lists only validated (shown-in-app) listings and is itself cached 24 h server-side, so a listing made today may
    not be in it yet."""

    def __init__(self, fetch=None, ttl: float = INDEX_TTL, clock=time.time):
        self._fetch, self.ttl, self.clock = fetch or self._http_fetch, ttl, clock
        self._by_cat: dict[str, tuple[float, list[Listing]]] = {}
        self._lock = threading.Lock()

    @staticmethod
    def _http_fetch(category: str) -> list[list]:
        rows, page = [], 1
        while page <= 12:
            r = requests.get(INDEX_URL, params={"category": category, "page": page}, timeout=30)
            if r.status_code != 200:
                raise RuntimeError(f"listing index HTTP {r.status_code}")
            d = r.json()
            rows += d.get("rows") or []
            if not d.get("has_more"):
                return rows
            page += 1
        raise RuntimeError("listing index: too many pages")

    def get(self, category: str) -> tuple[list[Listing], float]:
        with self._lock:
            hit = self._by_cat.get(category)
            if not hit or self.clock() - hit[0] > self.ttl:
                rows = self._fetch(category)
                hit = (self.clock(), [Listing.from_index(r) for r in rows])
                self._by_cat[category] = hit
            return hit[1], hit[0]


# --- PDFs we hold (table 10) -------------------------------------------------------------------------------------------
def year_key(r: dict) -> int:
    ys = re.findall(r"(?<!\d)20[12345]\d(?!\d)", str(r.get("Year_of_Pricing") or ""))
    return max(int(y) for y in ys) if ys else 0


def newest_first(rows: list[dict]) -> list[dict]:
    return sorted(rows, key=lambda r: (-year_key(r), str(r.get("PDF_ID") or ""), str(r.get("PDF_Link") or "")))


class XanoPdfSource:
    """Production: the bot's existing filtered read of table 10 (xano_search), by Vendor_ID."""

    def __init__(self, xano):
        self.xano = xano

    def for_vendors(self, vids: list[str]) -> dict[str, list[dict]]:
        import xano_search
        out: dict[str, list[dict]] = {v: [] for v in vids}
        for r in xano_search.search(self.xano, 10, "Vendor_ID", list(vids)):
            out.setdefault(str(r.get("Vendor_ID") or "").strip(), []).append(
                {k: r.get(k) for k in ("PDF_ID", "Vendor_ID", "Current_Assignment", "PDF_Link", "Show_PDF", "Year_of_Pricing")})
        return out


# --- the exact-copy line -----------------------------------------------------------------------------------------------
@dataclass
class ExactResult:
    status: str                # "exact" | "not_exact" | "could_not"
    text: str
    md5_used: bool = False     # True only when the NEW file's md5 was read from Drive and compared


def _held_label(r: dict) -> str:
    bits = [b for b in (_s(r.get("Year_of_Pricing")), _s(r.get("Current_Assignment"))) if b]
    return " ".join(bits) or "PDF"


def _link(url: str, label: str) -> str:
    u = _s(url)
    if not u.lower().startswith(("http://", "https://")) or any(c in u for c in "<>| "):
        return cards.esc(label)
    return f"<{u}|{cards.esc(label).replace('|', '/')}>"


def exact_copy(up: Upload, held_rows: list[dict], drive, deadline_s: float = DRIVE_SECONDS) -> ExactResult:
    """New file vs the held PDFs' Drive metadata. md5 when the new file is already in Drive; otherwise size only, which can
    prove two files DIFFER but never that they are the same."""
    cant = lambda why: ExactResult("could_not", f"*Could not check:* {why}")  # noqa: E731
    if not held_rows:
        return cant("we hold no PDFs for the listings above, so there is nothing to compare with.")
    if drive is None:
        return cant("Drive read access is not set up for this bot (GOOGLE_SERVICE_ACCOUNT_JSON).")
    held = newest_first(held_rows)
    truncated = len(held) > MAX_PDFS_COMPARED
    held = held[:MAX_PDFS_COMPARED]
    deadline = time.time() + deadline_s

    def meta(fid):
        if time.time() > deadline:
            raise TimeoutError("deadline")
        return drive.meta(fid)

    new_meta, new_in_drive = None, False
    nfid = drive_ro.file_id(up.drive_link)
    jobs = {}
    with cf.ThreadPoolExecutor(max_workers=4) as ex:
        if nfid:
            jobs["new"] = ex.submit(meta, nfid)
        for i, r in enumerate(held):
            fid = drive_ro.file_id(r.get("PDF_Link"))
            if fid:
                jobs[i] = ex.submit(meta, fid)
        got = {}
        for k, f in jobs.items():
            try:
                got[k] = f.result(timeout=deadline_s + 5)
            except Exception:  # noqa: BLE001 - any Drive problem is "could not check", never a guess
                got[k] = None
    if nfid and got.get("new"):
        new_meta, new_in_drive = got["new"], True
    new_md5 = (new_meta or {}).get("md5Checksum") if new_in_drive else None
    new_md5 = None if new_md5 == EMPTY_MD5 else new_md5
    sizes = [int((new_meta or {}).get("size"))] if new_in_drive and str((new_meta or {}).get("size") or "").isdigit() else list(up.sizes)
    if not sizes and not new_md5:
        return cant("the upload carries no file size, and the file is not in Drive.")
    basis = "md5 and size" if new_md5 else "size only: the file is not in Drive yet, and a file of a different size cannot be the same file"

    same, same_size_only, different, unread = [], [], 0, []
    for i, r in enumerate(held):
        hm = got.get(i)
        if not hm:
            unread.append(r)
            continue
        h_md5, h_size = hm.get("md5Checksum"), str(hm.get("size") or "")
        if new_md5 and h_md5:
            if h_md5 == new_md5 and h_md5 != EMPTY_MD5:
                same.append(r)
            else:
                different += 1
            continue
        if h_size.isdigit() and sizes:
            if int(h_size) in sizes:
                same_size_only.append(r)                  # same size, md5 of the new file unknown: not proof
            else:
                different += 1
            continue
        unread.append(r)
    if same:
        r = same[0]
        more = f" (and {len(same) - 1} more)" if len(same) > 1 else ""
        return ExactResult("exact", f":warning: *Exact copy of* {_link(r.get('PDF_Link'), _held_label(r))} "
                                    f"({cards.esc(r.get('Vendor_ID'))}){more}: same md5 and same size.", md5_used=True)
    if same_size_only:
        r = same_size_only[0]
        return cant(f"the new file is the same size as {_link(r.get('PDF_Link'), _held_label(r))} "
                    f"({cards.esc(r.get('Vendor_ID'))}) and is not in Drive yet, so its md5 cannot be compared. "
                    f"This is not a finding of an exact copy; it is worth a look.")
    if unread or truncated:
        why = []
        if unread:
            why.append(f"{len(unread)} of the {len(held)} held PDFs could not be read from Drive (link not a Drive file, or Drive refused)")
        if truncated:
            why.append(f"only the newest {MAX_PDFS_COMPARED} held PDFs were compared")
        return cant("; ".join(why) + f". The {different} that were read all differ.")
    return ExactResult("not_exact", f"*Not an exact copy of any PDF we hold for these listings* "
                                    f"(compared with {different} PDF{'s' if different != 1 else ''}, by {basis}). "
                                    f"A re-saved or edited version of a held PDF would not be caught by this check.",
                       md5_used=bool(new_md5))


# --- the stored-fingerprint lookup (UPLOAD_COMPARE_STORED_MD5=1; owner 2026-12-13) ------------------------------------------
# exact_copy() above compares the new file with the Drive metadata of the held PDFs of the matched listings ONLY. Table 10
# now stores drive_md5 for nearly every PDF, so when the new file's md5 is known the same md5 can be looked up across ALL
# venues: an exact copy on the matched venue, an exact copy on another venue (which), or no match. It is an addition: it never
# changes ExactResult, the saved bot_exact_copy word, or what couples see.
@dataclass
class StoredResult:
    status: str                 # "same_venue" | "other_venue" | "none" | "could_not"
    text: str
    md5: str = ""
    same: list = field(default_factory=list)      # stored rows on the matched listing(s)
    other: list = field(default_factory=list)     # stored rows on any other listing


class StoredMd5Source:
    """Production: the bot's filtered read of table 10 by drive_md5 (xano_search), read-only."""

    def __init__(self, xano):
        self.xano = xano

    def find(self, md5: str) -> list[dict]:
        import xano_search
        return [{k: r.get(k) for k in ("id", "PDF_ID", "Vendor_ID", "Current_Assignment", "PDF_Link", "Show_PDF", "Year_of_Pricing", "drive_md5")}
                for r in xano_search.search(self.xano, 10, "drive_md5", [md5])]


def _stored_line(r: dict) -> str:
    hidden = " (hidden in the app)" if r.get("Show_PDF") is False else ""
    return f"{_link(r.get('PDF_Link'), _held_label(r))} ({cards.esc(r.get('Vendor_ID'))}){hidden}"


def stored_lookup(c: "Comparison", drive, source) -> StoredResult:
    cant = lambda why: StoredResult("could_not", f"*Stored fingerprints: could not check:* {why}")  # noqa: E731
    up = c.up
    nfid = drive_ro.file_id(up.drive_link)
    if not nfid:
        return cant("the file is not in Drive yet, so its md5 is not known.")
    if drive is None:
        return cant("Drive read access is not set up for this bot (GOOGLE_SERVICE_ACCOUNT_JSON).")
    try:
        m = drive.meta(nfid)
    except Exception as e:  # noqa: BLE001
        log.warning("upload %s stored md5: Drive read failed (%s)", up.id, type(e).__name__)
        return cant("Drive could not be read just now.")
    md5 = str(m.get("md5Checksum") or "").strip().lower()
    if not re.fullmatch(r"[0-9a-f]{32}", md5) or md5 == EMPTY_MD5:
        return cant("Drive gave no usable md5 for the new file.")
    try:
        rows = source.find(md5)
    except Exception as e:  # noqa: BLE001 - never a guess
        log.warning("upload %s stored md5: lookup failed (%s)", up.id, type(e).__name__)
        return cant("the stored fingerprints could not be read just now.")
    vids = {x.listing.vid for x in c.candidates}
    # the filter is applied by Xano; re-check every returned row so a stray row can never be reported as a copy
    rows = [r for r in rows if str(r.get("drive_md5", md5)).strip().lower() == md5]
    same = [r for r in rows if str(r.get("Vendor_ID") or "").strip() in vids]
    other = [r for r in rows if str(r.get("Vendor_ID") or "").strip() not in vids]
    lines = []
    if same:
        lines.append(f":warning: *Exact copy on the same venue:* {_stored_line(same[0])}" + (f" and {len(same) - 1} more" if len(same) > 1 else ""))
    if other:
        lines.append(f":warning: *Exact copy on another venue:* " + "; ".join(_stored_line(r) for r in other[:3]) + (f" and {len(other) - 3} more" if len(other) > 3 else ""))
    if lines:
        return StoredResult("same_venue" if same else "other_venue", "*Stored fingerprints (all venues):*\n" + "\n".join(lines), md5, same, other)
    return StoredResult("none", "*Stored fingerprints (all venues): no match.* No PDF we hold has this file's md5. "
                                "A few hundred PDFs have no stored fingerprint yet, and a re-saved or edited copy would not match.", md5)


# --- repeat submissions ------------------------------------------------------------------------------------------------
def repeat_of(up: Upload, all_pending: list[Upload]) -> int | None:
    """Id of an earlier pending row from the same sender for the same venue name and file size (a double submit would earn a
    second 7 days). The sender is never named."""
    if not up.sender_key:
        return None
    n = norm(up.name)
    for o in sorted(all_pending, key=lambda x: x.id):
        if o.id >= up.id:
            break
        if o.sender_key == up.sender_key and norm(o.name) == n and o.sizes and o.sizes == up.sizes:
            return o.id
    return None


# --- the message -------------------------------------------------------------------------------------------------------
def fmt_time(ms) -> str:
    """A true epoch (e.g. time.time() * 1000), shown in UTC."""
    if ms is None:
        return "time unknown"
    return datetime.fromtimestamp(ms / 1000, tz=timezone.utc).strftime("%Y-%m-%d %H:%M UTC")


def _nth_sunday(year: int, month: int, n: int) -> datetime:
    d = datetime(year, month, 1)
    first = (6 - d.weekday()) % 7                      # weekday(): Monday=0, Sunday=6
    return d.replace(day=1 + first + 7 * (n - 1))


def fmt_received(ms) -> str:
    """Table 6's Time_of_Submission is US Eastern wall-clock time stored as if it were UTC (the notifier shows the same
    clock reading), so reading the components gives the Eastern time; EDT/EST follows the US rule (2nd Sunday of March
    02:00 to 1st Sunday of November 02:00), with no timezone database needed."""
    if ms is None:
        return "time unknown"
    wall = datetime.fromtimestamp(ms / 1000, tz=timezone.utc).replace(tzinfo=None)
    dst = _nth_sunday(wall.year, 3, 2).replace(hour=2) <= wall < _nth_sunday(wall.year, 11, 1).replace(hour=2)
    return wall.strftime("%Y-%m-%d %H:%M ") + ("EDT" if dst else "EST") + " (US Eastern)"


def fmt_size(sizes) -> str:
    if not sizes:
        return "size unknown"
    return " + ".join(f"{s / 1_000_000:.1f} MB ({s:,} bytes)" for s in sizes)


@dataclass
class Comparison:
    up: Upload
    category_index: str | None            # ep258 category used, or None when there is no index for this category
    candidates: list[Candidate]
    held: dict                            # vid -> [table 10 rows]
    exact: ExactResult
    index_read_at: float | None = None
    repeat_of: int | None = None
    error: str = ""                       # why the match step could not run
    stored: "StoredResult | None" = None  # UPLOAD_COMPARE_STORED_MD5=1 only: the new file's md5 against table 10's stored fingerprints, all venues


def compare(up: Upload, index: ListingIndex, pdfs, drive, all_pending: list[Upload] | None = None, stored=None) -> Comparison:
    """The comparison. `stored` (a StoredMd5Source) is only used when UPLOAD_COMPARE_STORED_MD5=1; with the flag off this is
    exactly _compare_base."""
    c = _compare_base(up, index, pdfs, drive, all_pending)
    if stored is not None and config.upload_compare_stored_md5():
        try:
            c.stored = stored_lookup(c, drive, stored)
        except Exception as e:  # noqa: BLE001 - an addition: it must never break the comparison
            log.warning("upload %s stored md5 check failed (%s)", up.id, type(e).__name__)
            c.stored = StoredResult("could_not", "*Stored fingerprints: could not check.*")
        log.info("upload %s stored md5: %s", up.id, c.stored.status)
    return c


def _compare_base(up: Upload, index: ListingIndex, pdfs, drive, all_pending: list[Upload] | None = None) -> Comparison:
    cat = CATEGORY_INDEX.get(up.category.lower())
    if cat is None:
        return Comparison(up, None, [], {}, ExactResult("could_not", "*Could not check:* no listing was matched (see above)."),
                          repeat_of=repeat_of(up, all_pending or []))
    try:
        listings, at = index.get(cat)
    except Exception as e:  # noqa: BLE001
        log.warning("upload %s: listing index unavailable (%s)", up.id, type(e).__name__)
        return Comparison(up, cat, [], {}, ExactResult("could_not", "*Could not check:* the listing index could not be read."),
                          error="the listing index could not be read just now", repeat_of=repeat_of(up, all_pending or []))
    cands = match(up, listings)
    held: dict = {}
    if cands:
        try:
            held = pdfs.for_vendors([c.listing.vid for c in cands])
        except Exception as e:  # noqa: BLE001
            log.warning("upload %s: PDF list unavailable (%s)", up.id, type(e).__name__)
            held = None
    if not cands:
        ex = ExactResult("could_not", "*Could not check:* no matching listing, so no held PDFs to compare with.")
    elif held is None:
        ex, held = ExactResult("could_not", "*Could not check:* the PDFs we hold could not be read just now."), {}
    else:
        rows = [r for c in cands for r in held.get(c.listing.vid, [])]
        ex = exact_copy(up, rows, drive)
    return Comparison(up, cat, cands, held, ex, index_read_at=at, repeat_of=repeat_of(up, all_pending or []))


# --- saving the result on the upload's own row (Xano table 6, bot_* columns) -----------------------------------------
EXACT_WORDS = {"exact": "exact", "not_exact": "not exact", "could_not": "could not check"}


def check_fields(c: Comparison, now: float | None = None) -> dict:
    """The six values saved on the upload row. Same facts as the Slack message, nothing personal.
    More than one strong match is saved as "possible": the bot never picks one listing silently."""
    if c.category_index is None or c.error:
        label, vid, held = "could not check", "", None
    elif not c.candidates:
        label, vid, held = "none", "", None
    else:
        top = c.candidates[0]
        strong = [x for x in c.candidates if x.label == "strong match"]
        label = "possible" if len(strong) > 1 else top.label
        vid = top.listing.vid
        held = len((c.held or {}).get(vid, []))
    return {"upload_id": c.up.id, "match_label": label, "match_vendor_id": vid, "held_pdf_count": held,
            "exact_copy": EXACT_WORDS.get(c.exact.status, "could not check"), "repeat_of": c.repeat_of,
            "checked_at": int((now if now is not None else time.time()) * 1000)}


def write_check(c: Comparison, now: float | None = None) -> bool:
    """POST the six values to Xano ep599 upload/bot_check (writes only the bot_* columns of that one row).
    False on any refusal or failure; never raises."""
    import appliers
    sec = config.vendor_edit_secret()
    if not sec:
        log.warning("upload %s result not saved: no bot key configured", c.up.id)
        return False
    try:
        res = appliers._post(config.vendor_edit_base() + "/upload/bot_check", {**check_fields(c, now), "secret": sec})
    except Exception as e:  # noqa: BLE001
        log.warning("upload %s result not saved (%s)", c.up.id, type(e).__name__)
        return False
    if not res.get("ok"):
        log.warning("upload %s result not saved: %s", c.up.id, res.get("error"))
    return bool(res.get("ok"))


def render(c: Comparison) -> tuple[str, list[dict]]:
    """(fallback text, blocks). No buttons. Escaped for Slack; contains only fields of Upload (no personal data)."""
    up = c.up
    head = cards.clip(f"Upload #{up.id}: {(up.name or 'no venue name').replace('<', '').replace('>', '')}", cards.MAX_HEADER)
    cat = up.category + (f" ({up.venue_type})" if up.venue_type else "")
    where = f"in Drive: {_link(up.drive_link, 'open the file')}" if up.drive_link else "not in Drive yet (Make has not copied it)"
    lines = [
        "*What was uploaded*",
        f"• Venue as typed: {cards.esc(cards.clip(up.name, 120)) or '_blank_'}",
        f"• Category: {cards.esc(cat) or '_blank_'}",
        f"• Address as typed: {cards.esc(cards.clip(up.address, 160)) or '_blank_'}",
        f"• Pricing year given: {cards.esc(up.years) or '_blank_'}",
        f"• Received: {fmt_received(up.submitted_ms)} · file {fmt_size(up.sizes)} · {where}",
    ]
    if c.repeat_of:
        lines.append(f":repeat: Same sender, same venue name and same file size as row #{c.repeat_of}: probably one upload submitted twice.")
    blocks = [{"type": "header", "text": {"type": "plain_text", "text": head}},
              {"type": "section", "text": {"type": "mrkdwn", "text": cards.clip("\n".join(lines), cards.MAX_SECTION)}}]

    # listing match
    if c.category_index is None:
        m = [f"*Listing match: not looked up.* There is no listing index for the category “{cards.esc(up.category)}”. Search for it by hand."]
    elif c.error:
        m = [f"*Listing match: could not check.* {c.error}."]
    elif not c.candidates:
        m = ["*Listing match: no listing found by the bot. Search by hand* (the venue name, then the city) before treating this "
             "as a new venue: the bot can miss a listing whose name is written differently, and a venue Tulle lists but has "
             "not made visible, or created today, would not show here."]
    else:
        top = c.candidates[0]
        strong = [x for x in c.candidates if x.label == "strong match"]
        # more than one listing fits strongly: show them all as possible matches, never pick one silently
        m = [f"*Listing match: possible matches ({len(strong)} listings fit; check which one)*" if len(strong) > 1
             else f"*Listing match: {top.label}*"]
        for x in c.candidates:
            l = x.listing
            place = ", ".join(p for p in (l.city, l.state) if p) or "place not on file"
            m.append(f"• *{x.label}:* {_link(VENDOR_PAGE + l.vid, l.name)} ({cards.esc(l.vid)}), {cards.esc(place)}\n"
                     f"     _how: {cards.esc(x.how)}_")
        if len(strong) > 1:
            m.append(":warning: Two listings both match strongly: they may be duplicate listings of one venue.")
    blocks.append({"type": "section", "text": {"type": "mrkdwn", "text": cards.clip("\n".join(m), cards.MAX_SECTION)}})

    # PDFs held for the top match
    if c.candidates:
        l = c.candidates[0].listing
        rows = newest_first(c.held.get(l.vid, []))
        if not rows:
            p = [f"*PDFs we hold for {cards.esc(l.name)} ({cards.esc(l.vid)}):* none."]
        else:
            p = [f"*PDFs we hold for {cards.esc(l.name)} ({cards.esc(l.vid)}): {len(rows)}*"]
            for r in rows[:MAX_PDFS_SHOWN]:
                hidden = " · hidden in the app" if r.get("Show_PDF") is False else ""
                p.append(f"• {_link(r.get('PDF_Link'), _held_label(r))}{hidden}")
            if len(rows) > MAX_PDFS_SHOWN:
                p.append(f"…and {len(rows) - MAX_PDFS_SHOWN} more.")
        blocks.append({"type": "section", "text": {"type": "mrkdwn", "text": cards.clip("\n".join(p), cards.MAX_SECTION)}})

    blocks.append({"type": "section", "text": {"type": "mrkdwn", "text": cards.clip("*Exact copy?*\n" + c.exact.text, cards.MAX_SECTION)}})
    if c.stored is not None:                                   # only ever set when UPLOAD_COMPARE_STORED_MD5=1
        blocks.append({"type": "section", "text": {"type": "mrkdwn", "text": cards.clip(c.stored.text, cards.MAX_SECTION)}})

    foot = ["_Tulle Bot (automated). Information only: nothing changes from this message._",
            "_Match = name similarity plus the state and city read from the address typed, against the app's public listing index"
            + (f" (read {fmt_time(c.index_read_at * 1000)})" if c.index_read_at else "") + ". Judging whether the PDF qualifies is still a person's call._"]
    sheet = config.upload_compare_sheet_url()
    if sheet:
        foot.append(f"Next step: the row in the sheet, <{sheet}|PDF Pending Uploads tab>, found by the Drive link.")
    blocks.append({"type": "context", "elements": [{"type": "mrkdwn", "text": cards.clip("\n".join(foot), 1500)}]})
    top = c.candidates[0].label if c.candidates else "no listing found"
    ex = {"exact": "exact copy of a held PDF", "not_exact": "not an exact copy", "could_not": "exact-copy check could not run"}[c.exact.status]
    return f"Upload #{up.id} {cards.esc(up.name)}: {top}; {ex}", blocks


def to_plain(blocks: list[dict]) -> str:
    """Slack mrkdwn as stored (for the dry-run files and the preview)."""
    out = []
    for b in blocks:
        if b["type"] == "header":
            out.append("## " + b["text"]["text"])
        elif b["type"] == "section":
            out.append(b["text"]["text"])
        elif b["type"] == "context":
            out += [e["text"] for e in b["elements"]]
        out.append("")
    return "\n".join(out).rstrip() + "\n"


# --- the poller --------------------------------------------------------------------------------------------------------
class PostedStore:
    """table-6 id -> {channel, ts, drive, replied, gave_up}. Ids, Slack timestamps and flags only."""

    def __init__(self, path: Path | None = None):
        self.path = path or (config.state_dir() / "upload_compare_posted.json")
        self._lock = threading.Lock()

    def _load(self) -> dict:
        try:
            return json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {}

    def _save(self, d: dict) -> None:
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps(d, indent=1, sort_keys=True), encoding="utf-8")
        tmp.replace(self.path)

    def get(self, uid) -> dict | None:
        with self._lock:
            return self._load().get(str(uid))

    def all(self) -> dict:
        with self._lock:
            return self._load()

    def put(self, uid, channel: str, ts: str, drive: bool = True, written: bool | None = None) -> None:
        """written: None = saving to Xano was not asked for; False = asked and failed (tried again later); True = saved."""
        with self._lock:
            d = self._load()
            d[str(uid)] = {"channel": channel, "ts": ts, "drive": bool(drive), "replied": False}
            if written is not None:
                d[str(uid)]["written"] = bool(written)
            self._save(d)

    def mark(self, uid, **flags) -> None:
        with self._lock:
            d = self._load()
            if str(uid) in d:
                d[str(uid)].update(flags)
                self._save(d)


class UploadCompare:
    def __init__(self, slack, xano, pdfs=None, index: ListingIndex | None = None, drive="auto", store: PostedStore | None = None,
                 clock=time.time, writer=None, stored=None):
        self.slack, self.xano = slack, xano
        self.stored_src = stored or StoredMd5Source(xano)   # used only when UPLOAD_COMPARE_STORED_MD5=1
        self.pdfs = pdfs or XanoPdfSource(xano)
        self.index = index or ListingIndex()
        self.drive = drive_ro.get() if drive == "auto" else drive
        self.store = store or PostedStore()
        self.clock = clock
        self._mem: set[int] = set()
        self._replied_mem: set[int] = set()
        self._last_try: dict[int, float] = {}
        self._last_write_try: dict[int, float] = {}
        self.writer = writer or write_check                # (Comparison, now) -> bool; saves the result on the upload row

    def pending(self) -> list[Upload]:
        rows, _trunc = self.xano.rows(TABLE_PENDING)
        out = []
        for r in rows:
            try:
                out.append(from_row(r))
            except Exception as e:  # noqa: BLE001 - one malformed row must not stop the others; its content is never logged
                log.error("upload row could not be read (%s)", type(e).__name__)
        return out

    def due(self, ups: list[Upload]) -> list[Upload]:
        """Not yet posted and newer than MAX_AGE_H. No waiting for Drive: the message posts at once (the exact-copy
        result is added later as a thread reply, see poll_drive)."""
        now = self.clock()
        out = []
        for u in sorted(ups, key=lambda x: x.id):
            if self.store.get(u.id) or u.id in self._mem:
                continue
            age_h = (now - (u.submitted_ms or 0) / 1000) / 3600 if u.submitted_ms else 0.0
            if u.submitted_ms and age_h > config.upload_compare_max_age_h():
                continue
            out.append(u)
        return out

    def poll(self) -> list[str]:
        channel = config.upload_compare_channel() if config.upload_compare_slack() else ""
        write = config.upload_compare_write()
        if not channel and not write:                      # never posts anywhere unless a channel is configured
            return []
        try:
            ups = self.pending()
        except Exception as e:  # noqa: BLE001
            log.warning("upload compare: pending uploads unreadable (%s)", type(e).__name__)
            return []
        posted = []
        for u in self.due(ups):
            if len(posted) >= config.upload_compare_max_per_poll():
                break
            try:
                c = compare(u, self.index, self.pdfs, self.drive, ups, self.stored_src)
                text, blocks = render(c)
            except Exception as e:  # noqa: BLE001
                log.error("upload %s message could not be built (%s)", u.id, type(e).__name__)
                continue
            res = {"ok": True, "channel": "", "ts": ""}    # no Slack channel: the result is only saved on the upload row
            if channel:
                if cards.validate(blocks):
                    log.error("upload %s message invalid: %s", u.id, cards.validate(blocks))
                    continue
                res = self.slack.post_blocks(channel, text, blocks)
            if res.get("ok"):
                self._mem.add(u.id)                        # remembered in memory first, so a failed save cannot re-post
                posted.append(str(u.id))
                written = self._write(c) if write else None
                try:
                    self.store.put(u.id, (res.get("channel") or channel) if channel else "", res.get("ts") or "",
                                   drive=bool(u.drive_link), written=written)
                except Exception as e:  # noqa: BLE001
                    log.error("upload %s posted but not saved (%s); stopping this poll", u.id, type(e).__name__)
                    break
            else:
                log.warning("upload %s not posted: %s", u.id, res.get("error"))
        if write:
            try:
                self.retry_writes(ups)
            except Exception as e:  # noqa: BLE001
                log.error("upload compare write retry failed (%s)", type(e).__name__)
        try:
            self.poll_drive(ups)
        except Exception as e:  # noqa: BLE001
            log.error("upload compare drive follow-up failed (%s)", type(e).__name__)
        return posted

    def _write(self, c: Comparison) -> bool:
        try:
            return bool(self.writer(c, self.clock()))
        except Exception as e:  # noqa: BLE001 - saving the result must never stop the poll
            log.warning("upload %s result not saved (%s)", c.up.id, type(e).__name__)
            return False

    def retry_writes(self, ups: list[Upload]) -> list[str]:
        """Uploads whose result could not be saved the first time (written is False): try again, at most once per
        retry interval, until the row is gone or older than MAX_AGE_H. Entries from before this feature have no
        "written" key and are left alone (no backfill)."""
        by_id = {u.id: u for u in ups}
        now = self.clock()
        done = []
        for key, st in self.store.all().items():
            if st.get("written") is not False:
                continue
            uid = int(key)
            u = by_id.get(uid)
            age_h = (now - (u.submitted_ms or 0) / 1000) / 3600 if u is not None and u.submitted_ms else 0.0
            if u is None or age_h > config.upload_compare_max_age_h():
                self.store.mark(uid, written=None)
                continue
            if now - self._last_write_try.get(uid, 0) < config.upload_compare_drive_retry_s():
                continue
            self._last_write_try[uid] = now
            if self._write(compare(u, self.index, self.pdfs, self.drive, ups, self.stored_src)):
                self.store.mark(uid, written=True)
                done.append(str(uid))
        return done

    def poll_drive(self, ups: list[Upload]) -> list[str]:
        """For messages posted before the file reached Drive: once the pending row has a Google_Drive_Link and the md5
        comparison actually ran, add the exact-copy result ONCE as a reply in that message's thread. A thread reply (not
        an edit) because it cannot overwrite what the reviewer already read or any reaction/reply context, needs no
        stored copy of the message, and fails harmlessly. A row deleted first is just left alone."""
        by_id = {u.id: u for u in ups}
        now = self.clock()
        done = []
        for key, st in self.store.all().items():
            uid = int(key)
            if st.get("drive", True) or st.get("replied") or st.get("gave_up") or uid in self._replied_mem:
                continue
            u = by_id.get(uid)
            if u is None:                                   # row deleted or approved before the file arrived
                self.store.mark(uid, gave_up=True)
                continue
            if not u.drive_link:
                age_h = (now - (u.submitted_ms or 0) / 1000) / 3600 if u.submitted_ms else 0.0
                if u.submitted_ms and age_h > config.upload_compare_max_age_h():
                    self.store.mark(uid, gave_up=True)
                continue
            if now - self._last_try.get(uid, 0) < config.upload_compare_drive_retry_s():
                continue
            self._last_try[uid] = now
            c = compare(u, self.index, self.pdfs, self.drive, ups, self.stored_src)
            if not c.exact.md5_used:                        # file in Drive but md5 not readable (yet): try again later
                continue
            if config.upload_compare_write():               # the saved result now carries the md5 answer too
                self.store.mark(uid, written=self._write(c))
            if not st.get("channel") or not st.get("ts"):   # nothing was posted to Slack for this upload
                self._replied_mem.add(uid)
                self.store.mark(uid, replied=True)
                continue
            text = f"Upload #{u.id}: exact-copy result now that the file is in Drive"
            reply = "*Exact copy? (update: the file is now in Drive)*\n" + c.exact.text
            if c.stored is not None:                        # UPLOAD_COMPARE_STORED_MD5=1 only
                reply += "\n" + c.stored.text
            blocks = [{"type": "section", "text": {"type": "mrkdwn", "text": cards.clip(reply, cards.MAX_SECTION)}}]
            if cards.validate(blocks):
                continue
            res = self.slack.post_blocks(st.get("channel"), text, blocks, thread_ts=st.get("ts"))
            if res.get("ok"):
                self._replied_mem.add(uid)
                done.append(str(uid))
                self.store.mark(uid, replied=True)
            else:
                log.warning("upload %s drive reply not posted: %s", uid, res.get("error"))
        return done
