"""Automatic PDF fingerprints for Xano table 10 (owner 2026-12-13: "continue full fingerprinting for PDF data").

Table 10 carries three fingerprint columns, added 2026-12-09 and filled once by a one-off script:
    drive_md5      md5 of the PDF file (Drive's own md5Checksum, or the md5 of a downloaded file)
    drive_size     size in bytes
    drive_file_id  the Drive file id (empty for a file that is not on Drive)
A row added after that has none of them. This job finds such rows and fills ONLY those columns, nothing else.

OFF unless PDF_FINGERPRINT_FILL=1. PDF_FINGERPRINT_DRY_RUN fails closed (unset, "O", a typo = dry run): a dry run reads the
files and logs what it WOULD write, and sends nothing to Xano. At most once every PDF_FINGERPRINT_INTERVAL_H hours (default 6),
at most PDF_FINGERPRINT_MAX_PER_RUN rows (default 25) per run, newest rows first.

How a row is read:
  * Drive file link  -> Drive file METADATA (md5Checksum + size), no download. Needs GOOGLE_SERVICE_ACCOUNT_JSON on the service;
    without it Drive rows are left for later (not counted as failures).
  * any other http(s) link -> one capped download (60 MB, 30 s wall clock, no more than 5 redirects, public addresses only),
    hashed while it streams and never written to disk. The first bytes must be "%PDF": an HTML page, a sign-in wall or an
    empty file is REFUSED and gets no fingerprint. Such a row keeps drive_file_id empty.
  * empty link, Drive folder link, trashed file, empty file -> nothing to fingerprint.
A row that cannot be read is skipped and tried again later with a backoff (12 h, 24 h, 48 h ... capped at 14 days), unless its
link has changed since, so the same dead link is not fetched on every run. The backoff lives on the volume
(fingerprint_fill_state.json); it holds row ids, a short link hash and a reason, never a link or a file.

THE WRITE: the metadata API's bulk patch of table 10 (the route the 2026-12-09 fill used). FingerprintWriter validates every
item BEFORE any request: the only keys allowed are drive_md5, drive_size, drive_file_id, each of the right shape; anything
else raises. xano_ro.py stays GET-only on purpose; the one write lives here.
"""
from __future__ import annotations

import hashlib
import ipaddress
import json
import logging
import re
import socket
import threading
import time
from urllib.parse import urljoin, urlparse

import requests

import config
import drive_ro

log = logging.getLogger("slack_qa.fingerprint_fill")

TABLE = 10
FP_COLS = ("drive_md5", "drive_size", "drive_file_id")
EMPTY_MD5 = "d41d8cd98f00b204e9800998ecf8427e"
MD5_RE = re.compile(r"^[0-9a-f]{32}$")
FID_RE = re.compile(r"^[A-Za-z0-9_-]{20,}$")
MAX_BYTES = 60 * 1024 * 1024
DOWNLOAD_SECONDS = 30
MAX_REDIRECTS = 5
UA = "Mozilla/5.0 (compatible; file-check)"
BACKOFF_BASE_H = 12.0
BACKOFF_MAX_H = 24.0 * 14
WRITE_PATH = f"/table/{TABLE}/content/bulk/patch"
STATE_FILE = "fingerprint_fill_state.json"


# --- helpers ----------------------------------------------------------------------------------------------------------
def has_fingerprint(row: dict) -> bool:
    return bool(str(row.get("drive_md5") or "").strip())


def link_of(row: dict) -> str:
    return str(row.get("PDF_Link") or "").strip()


def link_key(link: str) -> str:
    """Short one-way key of a link, so a changed link is noticed without storing the link."""
    return hashlib.sha256(link.encode("utf-8", "ignore")).hexdigest()[:12]


def clean_updates(upd: dict) -> dict:
    """Validate one row's update dict. Raises ValueError for any key outside FP_COLS or any value of the wrong shape."""
    if not isinstance(upd, dict) or not upd:
        raise ValueError("fingerprint update must be a non-empty dict")
    bad = set(upd) - set(FP_COLS)
    if bad:
        raise ValueError(f"fingerprint update has keys outside the fingerprint columns: {sorted(bad)}")
    md5 = upd.get("drive_md5")
    if not isinstance(md5, str) or not MD5_RE.match(md5) or md5 == EMPTY_MD5:
        raise ValueError("drive_md5 must be a real 32-hex md5 (not the md5 of an empty file)")
    size = upd.get("drive_size")
    if not isinstance(size, int) or isinstance(size, bool) or size <= 0:
        raise ValueError("drive_size must be a positive integer")
    out = {"drive_md5": md5, "drive_size": size}
    if "drive_file_id" in upd:
        fid = upd["drive_file_id"]
        if not isinstance(fid, str) or not FID_RE.match(fid):
            raise ValueError("drive_file_id must be a Drive file id")
        out["drive_file_id"] = fid
    return out


# --- the one write ----------------------------------------------------------------------------------------------------
class FingerprintWriter:
    """Bulk patch of table 10, fingerprint columns only. Built on the same base, workspace and token as ReadOnlyXano."""

    def __init__(self, xano):
        self.xano = xano

    def patch(self, items: list[dict]) -> tuple[list[int], list]:
        """items: [{"row_id": "123", "updates": {...}}]. Returns (row ids written, errors). Validates all items first."""
        clean = []
        for it in items:
            if set(it) != {"row_id", "updates"}:
                raise ValueError("a patch item has exactly row_id and updates")
            rid = str(it["row_id"]).strip()
            if not rid.isdigit():
                raise ValueError("row_id must be a table-10 row id")
            clean.append({"row_id": rid, "updates": clean_updates(it["updates"])})
        if not clean:
            return [], []
        if not getattr(self.xano, "token", ""):
            raise RuntimeError("no Xano token")
        r = self.xano.http.post(self.xano.root + WRITE_PATH, json={"items": clean}, timeout=120,
                                headers={"Authorization": f"Bearer {self.xano.token}", "Content-Type": "application/json"})
        if r.status_code != 200:
            raise RuntimeError(f"Xano bulk patch t{TABLE} -> HTTP {r.status_code}")
        d = r.json()
        return [int(x) for x in d.get("success", [])], list(d.get("error", []))


# --- reading one file -------------------------------------------------------------------------------------------------
def _public(host: str) -> bool | None:
    """True = every address is public; False = a private/loopback/link-local one; None = does not resolve."""
    try:
        infos = socket.getaddrinfo(host, None)
    except OSError:
        return None
    for info in infos:
        ip = ipaddress.ip_address(info[4][0])
        if ip.is_private or ip.is_loopback or ip.is_link_local or ip.is_reserved or ip.is_multicast:
            return False
    return True


def download_fingerprint(url: str, allow_private: bool = False, clock=time.time, http=None) -> tuple[str, object]:
    """('ok', {"md5","size"}) or ('fail', reason). Streams, hashes, keeps nothing. Never opens the file."""
    http = http or requests
    deadline = clock() + DOWNLOAD_SECONDS
    cur = url
    try:
        for _ in range(MAX_REDIRECTS + 1):
            u = urlparse(cur)
            if u.scheme not in ("http", "https") or not u.hostname:
                return "fail", "not an http(s) link"
            if not allow_private:
                pub = _public(u.hostname)
                if pub is None:
                    return "fail", "dns failure"
                if not pub:
                    return "fail", "refused: non-public address"
            r = http.get(cur, headers={"User-Agent": UA, "Accept": "application/pdf,*/*"}, stream=True,
                         timeout=(10, 15), allow_redirects=False)
            try:
                if r.status_code in (301, 302, 303, 307, 308) and r.headers.get("Location"):
                    cur = urljoin(cur, r.headers["Location"])
                    continue
                if r.status_code != 200:
                    return "fail", f"http {r.status_code}"
                cl = r.headers.get("Content-Length")
                if cl and str(cl).isdigit() and int(cl) > MAX_BYTES:
                    return "fail", "over the 60 MB cap"
                h, n, head = hashlib.md5(), 0, b""
                for chunk in r.iter_content(65536):
                    if not chunk:
                        continue
                    if len(head) < 5:
                        head += chunk[:5 - len(head)]
                    n += len(chunk)
                    if n > MAX_BYTES:
                        return "fail", "over the 60 MB cap"
                    if clock() > deadline:
                        return "fail", "timed out"
                    h.update(chunk)
            finally:
                r.close()
            if n == 0:
                return "fail", "empty file"
            if not head.startswith(b"%PDF"):
                return "fail", "not a PDF"
            return "ok", {"md5": h.hexdigest(), "size": n}
        return "fail", "too many redirects"
    except requests.RequestException as e:
        return "fail", f"network ({type(e).__name__})"


def read_row(row: dict, drive, downloader=download_fingerprint) -> tuple[str, object]:
    """('ok', updates) | ('fail', reason) | ('skip', reason). 'skip' = not the row's fault (no Drive key): no backoff."""
    link = link_of(row)
    if not link:
        return "fail", "empty link"
    if re.match(r"https?://(?:drive|docs)\.google\.com/", link):
        if "/folders/" in link:
            return "fail", "Drive folder link"
        fid = drive_ro.file_id(link)
        if not fid:
            return "fail", "Drive link without a file id"
        if drive is None:
            return "skip", "no Drive credential on this service"
        try:
            m = drive.meta(fid)
        except Exception as e:  # noqa: BLE001
            return "fail", f"Drive read failed ({type(e).__name__})"
        if m.get("trashed"):
            return "fail", "Drive file trashed"
        md5, size = m.get("md5Checksum"), str(m.get("size") or "")
        if not md5 or not size.isdigit():
            return "fail", "Drive file has no md5/size"
        if md5 == EMPTY_MD5 or int(size) == 0:
            return "fail", "empty file"
        return "ok", {"drive_md5": md5, "drive_size": int(size), "drive_file_id": fid}
    st, v = downloader(link)
    if st != "ok":
        return "fail", v
    return "ok", {"drive_md5": v["md5"], "drive_size": v["size"]}      # not a Drive file: drive_file_id stays empty


# --- the job ----------------------------------------------------------------------------------------------------------
class State:
    def __init__(self, path=None):
        self.path = path or (config.state_dir() / STATE_FILE)
        self._lock = threading.Lock()

    def load(self) -> dict:
        try:
            d = json.loads(self.path.read_text(encoding="utf-8"))
            return d if isinstance(d, dict) else {}
        except (OSError, ValueError):
            return {}

    def save(self, d: dict) -> None:
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps(d, sort_keys=True), encoding="utf-8")
        tmp.replace(self.path)


class FingerprintFill:
    def __init__(self, xano, drive="auto", writer=None, state: State | None = None, clock=time.time, downloader=download_fingerprint):
        self.xano = xano
        self.drive = drive_ro.get() if drive == "auto" else drive
        self.writer = writer or FingerprintWriter(xano)
        self.state = state or State()
        self.clock = clock
        self.downloader = downloader
        self.last_summary: dict = {}

    def _rows(self) -> list[dict]:
        cache = getattr(self.xano, "_cache", None)
        if isinstance(cache, dict):
            cache.pop(("rows", TABLE), None)              # a fresh read: never write over a value filled in the last 10 minutes
        rows, truncated = self.xano.rows(TABLE)
        if truncated:
            log.warning("fingerprint fill: table 10 only partly read; filling the rows that were read")
        return rows

    def poll(self) -> str | None:
        """One line when a run happened, else None. Safe to call every minute."""
        if not config.pdf_fingerprint_fill():
            return None
        dry = config.pdf_fingerprint_dry_run()
        now = self.clock()
        d = self.state.load()
        key = "last_run_dry" if dry else "last_run"
        if d.get(key) and now - float(d[key]) < config.pdf_fingerprint_interval_h() * 3600:
            return None
        if not getattr(self.xano, "enabled", False):
            return None
        d[key] = now                                     # marked first: a crash mid-run must not loop every minute
        self.state.save(d)
        try:
            rows = self._rows()
        except Exception as e:  # noqa: BLE001
            line = f"fingerprint fill: table 10 unreadable ({type(e).__name__}); nothing done"
            log.warning(line)
            return line
        line = self._run(rows, d, now, dry)
        log.info(line)
        return line

    def _run(self, rows: list[dict], d: dict, now: float, dry: bool) -> str:
        cap = max(0, config.pdf_fingerprint_max_per_run())
        backoff = d.setdefault("rows", {})
        seen = d.setdefault("dry_seen", {})
        todo = [r for r in rows if not has_fingerprint(r) and str(r.get("id") or "").isdigit()]
        todo.sort(key=lambda r: int(r["id"]), reverse=True)        # newest rows first
        waiting = tried = 0
        picked: list[dict] = []
        for r in todo:
            rid, lk = str(r["id"]), link_key(link_of(r))
            b = backoff.get(rid)
            if b and b.get("link") == lk and now < float(b.get("next", 0)):
                waiting += 1
                continue
            if dry and seen.get(rid) == lk:
                continue
            if len(picked) < cap:
                picked.append(r)
        items, fails, skipped = [], {}, 0
        for r in picked:
            tried += 1
            rid, lk = str(r["id"]), link_key(link_of(r))
            try:
                st, v = read_row(r, self.drive, self.downloader)
            except Exception as e:  # noqa: BLE001 - one row must never stop the run
                st, v = "fail", f"unexpected ({type(e).__name__})"
            if st == "ok":
                items.append({"row_id": rid, "updates": v})
            elif st == "skip":
                skipped += 1
            else:
                fails[rid] = (lk, str(v)[:60])
        written = write_failed = 0
        if items and not dry:
            try:
                ok_ids, err = self.writer.patch(items)
                written = len(ok_ids)
                for it in items:
                    if int(it["row_id"]) in ok_ids:
                        backoff.pop(it["row_id"], None)
                    else:
                        fails[it["row_id"]] = (link_key(link_of(next(x for x in picked if str(x["id"]) == it["row_id"]))), "write refused")
                write_failed = len(items) - written
            except Exception as e:  # noqa: BLE001
                log.warning("fingerprint fill: write failed (%s)", type(e).__name__)
                write_failed = len(items)
                for it in items:
                    fails[it["row_id"]] = (link_key(link_of(next(x for x in picked if str(x["id"]) == it["row_id"]))), "write failed")
        elif items and dry:
            for it in items:
                seen[it["row_id"]] = link_key(link_of(next(x for x in picked if str(x["id"]) == it["row_id"])))
        for rid, (lk, why) in fails.items():
            n = int((backoff.get(rid) or {}).get("fails", 0)) + 1
            delay_h = min(BACKOFF_MAX_H, BACKOFF_BASE_H * 2 ** (n - 1))
            backoff[rid] = {"fails": n, "next": now + delay_h * 3600, "link": lk, "why": why}
        self.state.save(d)
        self.last_summary = {"dry_run": dry, "candidates": len(todo), "tried": tried, "readable": len(items),
                             "written": written, "failed_read": len(fails) - write_failed, "write_failed": write_failed,
                             "in_backoff": waiting, "skipped_no_drive_key": skipped}
        s = self.last_summary
        return (f"fingerprint fill ({'DRY RUN, nothing written' if dry else 'live'}): {s['candidates']} rows without a fingerprint, "
                f"{s['in_backoff']} waiting in backoff, tried {s['tried']}, readable {s['readable']}, "
                f"{'would write' if dry else 'written'} {s['readable'] if dry else s['written']}, "
                f"unreadable {s['failed_read']}, write failures {s['write_failed']}, skipped (no Drive key) {s['skipped_no_drive_key']}")
