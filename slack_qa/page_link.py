"""Which page a low rating was given on, with a link to it, for the reply card and the bot's own alert.

Order: (a) the address and venue id saved on the rating row (columns page_url and vendor_id, when they exist);
(b) the account's last page address in Mixpanel before the rating, labelled "likely page". Neither: nothing.

A raw address is never shown or stored: its query can carry anything (tags, tokens, an email). Only our own host, a
venue id and a plain word path are kept, and the link is built again from those."""
from __future__ import annotations

import logging
import re
from datetime import datetime, timedelta, timezone
from urllib.parse import parse_qs, urlsplit

import xano_search
from cards import esc

log = logging.getLogger("slack_qa.page_link")

SITE = "https://www.tulletogether.app"
HOSTS = ("tulletogether.app", "www.tulletogether.app", "go.tulletogether.app")
LOOK_BACK_S = 6 * 3600           # how long before the rating a Mixpanel page view still counts
AFTER_S = 60                     # the page view and the rating are stamped by two different servers
VENDOR_PATH = re.compile(r"^/vendors/(V\d{1,7})(-copy)?/?$", re.I)
# The only pages besides a venue's that are ever linked: couple pages of the app. Admin, vendor, password, invite and
# code pages, and anything new, show the page name with no link until it is added here.
COUPLE_PAGES = frozenset({"/", "/discovery", "/planner", "/pricing", "/cost-research", "/venue-calculator",
                          "/user-profile-page", "/roadmap-complete", "/connect-claude", "/terms", "/home", "/home-page",
                          "/sign-up", "/lp/ask-tulle", "/lp/new-york", "/lp/real-prices"})
VID = re.compile(r"^V\d{1,7}$", re.I)


def parse(url: str) -> dict | None:
    """{"vid", "copy"} for a vendor page, {"path"} for another page of ours, None for anything else."""
    try:
        u = urlsplit(str(url or "").strip())
        if u.scheme not in ("http", "https") or (u.hostname or "").lower() not in HOSTS:
            return None
        q = parse_qs(u.query)
    except ValueError:
        return None
    if u.path.lower().startswith("/vendors/"):               # WeWeb also makes /vendors/undefined?Vendor_ID=V1
        m = VENDOR_PATH.match(u.path)
        asked = next((v for k, v in q.items() if k.lower() == "vendor_id"), [""])[0].strip()
        vid = asked if VID.match(asked) else (m.group(1) if m else "")
        if not vid:
            return None
        return {"vid": vid.upper(), "copy": u.path.rstrip("/").lower().endswith("-copy")}
    return {"path": u.path.rstrip("/").lower() or "/"}


def _is_vendor_page(name: str) -> bool:
    return "vendor page" in str(name or "").lower()


def from_events(events: list[tuple[float, str]], rated_at: float, page_name: str) -> dict | None:
    """The newest page view at or just before the rating that fits the page name on the row: a vendor address for a
    vendor page, any other address for another page. A link that contradicts the saved page name is not shown."""
    for at, url in sorted(events, reverse=True):
        if not rated_at - LOOK_BACK_S <= at <= rated_at + AFTER_S:
            continue
        hit = parse(url)
        if hit and (not page_name or ("vid" in hit) == _is_vendor_page(page_name)):
            return hit
    return None


def listing(xano, vid: str) -> dict:
    """{"vid", "name", "row", "category", "hidden"} of the listing couples see for this id: a merged one gives the kept
    one. {} when it cannot be read."""
    try:
        seen = set()
        while vid not in seen and len(seen) < 6:
            seen.add(vid)
            rows = xano_search.search(xano, 11, "Vendor_ID", [vid])
            if not rows:
                return {}
            r = rows[0]
            kept = str(r.get("merged_into") or "").strip().upper()
            if not kept:
                return {"vid": vid, "name": str(r.get("Name") or "").strip(), "row": int(r.get("id") or 0),
                        "category": str(r.get("Category") or ""), "hidden": str(r.get("Validated_Data")) != "1"}
            if not VID.match(kept):
                return {}
            vid = kept
    except Exception as e:  # noqa: BLE001 - the card still shows the page
        log.info("listing read failed: %s", type(e).__name__)
    return {}


def vendor_url(vid: str, row: int = 0, copy: bool = False) -> str:
    query = f"?Vendor_ID={vid}" + (f"&vendor_idx={row}" if row else "")
    return f"{SITE}/vendors/{vid}{'-copy' if copy else ''}/{query}"


def locate(row: dict, xano=None, mixpanel=None) -> dict:
    """{"source": "saved" | "likely" | "", "url", "name"}. Never raises. "name" is a venue name or a plain path."""
    none = {"source": "", "url": "", "name": ""}
    try:
        page = str(row.get("page") or "")
        saved_vid = str(row.get("vendor_id") or "").strip().upper()
        hit, source = parse(row.get("page_url")), "saved"
        if VID.match(saved_vid) and (not hit or "vid" not in hit):
            hit = {"vid": saved_vid, "copy": False}
        if not hit:
            uid, rated = int(row.get("user_id") or 0), float(row.get("created_at") or 0) / 1000
            if mixpanel is None or not uid or not rated:
                return none
            day = datetime.fromtimestamp(rated, timezone.utc).date()
            events = mixpanel.page_views(uid, day - timedelta(days=1), day + timedelta(days=1))
            hit, source = from_events(events, rated, page), "likely"
        if not hit:
            return none
        if "path" in hit:
            if hit["path"] not in COUPLE_PAGES:              # never shown: such a path can hold a code
                return {"source": source, "url": "", "name": ""}
            return {"source": source, "url": SITE + hit["path"], "name": hit["path"]}
        v = listing(xano, hit["vid"])
        if not v:                                            # it may have been merged away: no link unless checked
            return {"source": source, "url": "", "name": f"venue {hit['vid']} (could not be checked, so no link)"}
        name = v["name"] if v["name"] and "@" not in v["name"] else v["vid"]
        if v["hidden"]:
            return {"source": source, "url": "", "name": f"{name} (hidden from couples, so no link)"}
        other = bool(v["category"]) and v["category"] != "Venue"
        return {"source": source, "url": vendor_url(v["vid"], v["row"], copy=other), "name": name}
    except Exception as e:  # noqa: BLE001 - never stop a draft over the page line
        log.warning("could not work out the page (%s)", type(e).__name__)
        return none


def line(page_name: str, where: dict) -> str:
    """One Slack mrkdwn line. page_name is what the rating row saved; where is locate()'s answer."""
    name = esc(" ".join(str(page_name or "").split())[:80])
    if not where or not where.get("source"):
        return f"Page: {name} (address not recorded)" if name else "Page not recorded"
    if not where.get("url") and not where.get("name"):
        return f"Page: {name} (no link)" if name else "Page not recorded"
    label = esc(where["name"][:120]).replace("|", "/")
    shown = f"<{where['url']}|{label}>" if where.get("url") else label
    kind = "likely page" if where["source"] == "likely" else "page saved with the rating"
    return "Page: " + " · ".join(x for x in (name, shown, kind) if x)
