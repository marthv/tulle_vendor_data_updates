"""READ-ONLY dry run of the upload comparison message against real data. Posts nothing, writes nothing to Xano/Drive/Slack.

    python scripts/upload_compare_dry_run.py OUT_DIR [N=10]

Reads (all GET): the pending uploads (public ep43, the same read Make uses), the public listing index ep258, the table 10
PDF links (ep199 section=pdfs, secret from ~/.tulle_rec.env), and Drive FILE METADATA (md5, size; no downloads) with the
service account in GOOGLE_SERVICE_ACCOUNT_JSON ONLY IF the caller has already put it in the environment (this script
never goes looking for a credential; without it the exact-copy line says "Could not check: Drive read access is not set
up"). The ep199 secret is read from ~/.tulle_rec.env and never printed. The couple's name and email are not written anywhere: the
upload_compare.Upload record has no field for them, and each output file is checked for an '@' before it is kept.
"""
from __future__ import annotations

import json
import os
import re
import sys
import time
from pathlib import Path

import requests

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "slack_qa"))
os.environ.setdefault("STATE_DIR", str(Path(__file__).resolve().parent.parent / ".dry_run_state"))
Path(os.environ["STATE_DIR"]).mkdir(exist_ok=True)

import sanitize  # noqa: E402
import upload_compare as uc  # noqa: E402

B = "https://xqtb-2ma7-ijfy.n7e.xano.io/api:GynP5T1B"


def _get(url, **kw):
    last = None
    for _ in range(12):                                  # this laptop's DNS drops now and then
        try:
            r = requests.get(url, timeout=120, **kw)
            if r.status_code == 200:
                return r
            last = r.status_code
        except requests.RequestException as e:
            last = type(e).__name__
        time.sleep(3)
    raise SystemExit(f"read failed: {last}")


def _envfile(path: str, name: str) -> str:
    p = Path(os.path.expanduser(path))
    if p.exists():
        for line in p.read_text(encoding="utf-8", errors="ignore").splitlines():
            if line.startswith(name + "="):
                return line.split("=", 1)[1].strip().strip("\"'")
    return ""


class Ep199Pdfs:
    """Table 10 links via ep199 (no filter by listing exists there: read once, group by Vendor_ID)."""

    def __init__(self, secret):
        items, page = [], 1
        while page:
            d = _get(f"{B}/venue_pricing_dashboard", params={"section": "pdfs", "page": page, "per_page": 5000, "secret": secret}).json()
            items += d["items"]
            page = d.get("nextPage")
        self.by = {}
        for i in items:
            self.by.setdefault(str(i["Vendor_ID"]).strip(), []).append(i)

    def for_vendors(self, vids):
        return {v: list(self.by.get(v, [])) for v in vids}


def main():
    out = Path(sys.argv[1])
    n = int(sys.argv[2]) if len(sys.argv) > 2 else 10
    out.mkdir(parents=True, exist_ok=True)
    secret = _envfile("~/.tulle_rec.env", "ANALYTICS_EXPORT_SECRET")
    import drive_ro
    drive = drive_ro.get()
    rows = _get(f"{B}/wptp_pending_uploads").json()
    ups = [uc.from_row(r) for r in rows]
    del rows                                             # the raw rows (with emails) are not kept
    pdfs = Ep199Pdfs(secret)
    index = uc.ListingIndex()
    counts = {"rows_read": len(ups), "rendered": 0, "strong": 0, "possible": 0, "none": 0, "no_index": 0,
              "exact": 0, "not_exact": 0, "could_not": 0, "exact_check_ran": 0, "repeat": 0, "drive_enabled": drive is not None}
    for u in sorted(ups, key=lambda x: -x.id)[:n]:
        c = uc.compare(u, index, pdfs, drive, ups)
        text, blocks = uc.render(c)
        plain = sanitize.scrub_text(uc.to_plain(blocks))
        if "@" in plain.replace("<@", ""):               # belt and braces: nothing email-like may be written
            raise SystemExit(f"upload {u.id}: output contains '@'; not written")
        (out / f"upload_{u.id}.txt").write_text(plain, encoding="utf-8")
        counts["rendered"] += 1
        if c.category_index is None:
            counts["no_index"] += 1
        elif not c.candidates:
            counts["none"] += 1
        elif c.candidates[0].label == "strong match":
            counts["strong"] += 1
        else:
            counts["possible"] += 1
        counts[c.exact.status] += 1
        counts["exact_check_ran"] += c.exact.status in ("exact", "not_exact")
        counts["repeat"] += bool(c.repeat_of)
        counts.setdefault("per_upload", []).append(
            {"id": u.id, "match": c.candidates[0].label if c.candidates else ("no index" if c.category_index is None else "none"),
             "candidates": [x.listing.vid for x in c.candidates], "exact": c.exact.status, "repeat_of": c.repeat_of,
             "drive_in": bool(u.drive_link)})
    (out / "SUMMARY.json").write_text(json.dumps(counts, indent=1), encoding="utf-8")
    print(json.dumps({k: v for k, v in counts.items() if k != "per_upload"}))


if __name__ == "__main__":
    main()
