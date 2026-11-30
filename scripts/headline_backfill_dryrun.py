"""DRY RUN of the headline backfill (reader_r3.reconcile_headline) over already-ingested PDFs.

READ-ONLY: this script only issues HTTP GETs (Xano ep199 venue_pricing_dashboard raw_extracted /
raw_pricing, and wptp_pdfs for the optional --before filter). It has no write path to Xano; the only
file it writes is the CSV you name. It does NOT call any model.

For each PDF it reads the table 36 rows (one per room) and table 37 rows, rebuilds the entry shapes
extract_core._post_summary / _post_pricing_grid were fed from ({key: {"value": str}}), runs the real
reader_r3.reconcile_headline on an in-memory copy, and reports every headline that would change.

    python scripts/headline_backfill_dryrun.py --ids ids.txt --out proposed.csv [--before 2026-11-30T02:00:00Z]

Secret: ANALYTICS_EXPORT_SECRET from the environment, else read from ~/.tulle_rec.env by this code
(never `source` it, never printed). Exit code 0 on a completed run.
"""
import argparse
import copy
import csv
import os
import re
import sys
import time
from collections import Counter

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
import reader_r3  # noqa: E402

XANO_BASE = os.environ.get("XANO_BASE", "https://xqtb-2ma7-ijfy.n7e.xano.io/api:GynP5T1B")

# entry key (what reconcile_headline reads) -> table 36 column (what _post_summary wrote)
T36_COL = {
    "venue_space": "Venue_Space_Name",
    "venue_fee_high_sat": "Venue_Fee_on_a_Peak_Season_Saturday",
    "venue_fee_low_sat": "Venue_Fee_on_Lowest_Saturday",
    "fb_min_high_sat": "Food_and_Beverage_Min_on_a_Peak_Season_Saturday",
    "fb_min_low_sat": "Food_and_Beverage_Min_on_Lowest_Saturday",
    "per_person_fb_high_sat": "Per_Person_Food_and_Beverage_on_a_Peak_Season_Saturday",
    "per_person_fb_low_sat": "Per_Person_Food_and_Beverage_on_Lowest_Saturday",
}
HEADLINE_KEYS = [k for k in T36_COL if k != "venue_space"]


def read_secret():
    s = os.environ.get("ANALYTICS_EXPORT_SECRET", "").strip()
    if s:
        return s
    try:
        for line in open(os.path.expanduser("~/.tulle_rec.env"), encoding="utf-8"):
            if line.startswith("ANALYTICS_EXPORT_SECRET="):
                return line.split("=", 1)[1].strip().strip("\"'")
    except OSError:
        pass
    return ""


def _val(x):
    """Stored column -> the string the entry carried. NULL and 0 both come back as 0/None from Xano
    (_to_number stored None for 'not listed'); a headline of 0 is treated as blank so the rule
    never 'corrects' an empty headline."""
    if x is None or x == "" or x == 0 or x == "0":
        return ""
    return str(x)


def row_to_entry(row):
    e = {"pdf_id": {"value": row.get("PDF_ID", "")}, "vendor_id": {"value": row.get("VENDOR_ID", "")}}
    for k, col in T36_COL.items():
        e[k] = {"value": _val(row.get(col)) if k != "venue_space" else (row.get(col) or "")}
    return e


def is_venue_row(row):
    """Photography/Entertainment package rows share table 36; they carry a Package_Name or a
    non-Venue Vendor_Category. Venue rows have neither."""
    cat = str(row.get("Vendor_Category") or "").strip().lower()
    return not row.get("Package_Name") and cat in ("", "venue")


def propose(t36_rows, t37_rows):
    """Pure function: returns (changes, rooms_scanned). changes = list of dicts, one per headline that
    reconcile_headline would replace. Nothing is written anywhere."""
    t36_rows = [r for r in t36_rows if is_venue_row(r)]
    by_pdf36, by_pdf37 = {}, {}
    for r in t36_rows:
        by_pdf36.setdefault(str(r.get("PDF_ID")), []).append(r)
    for r in t37_rows:
        by_pdf37.setdefault(str(r.get("PDF_ID")), []).append(r)
    changes, rooms = [], 0
    for pid, rows in by_pdf36.items():
        entries = [row_to_entry(r) for r in rows]
        pricing = by_pdf37.get(pid, [])
        rooms += sum(1 for e in entries if e["venue_space"]["value"])
        after = copy.deepcopy(entries)
        audit = reader_r3.reconcile_headline(after, pricing, apply=True)   # in-memory copy only
        if not audit:
            continue
        for row, e0, e1 in zip(rows, entries, after):
            room = reader_r3._squash(e0["venue_space"]["value"])
            detail_rows = [p for p in pricing if reader_r3._squash(p.get("Venue_Space_Name")) == room]
            for k in HEADLINE_KEYS:
                old, new = e0[k]["value"], e1[k]["value"]
                if old != new:
                    f37 = {"venue_fee": "Venue_Fee", "fb_min": "FB_Min", "per_person_fb": "Per_Person_FB"}[
                        k.rsplit("_", 2)[0]]
                    detail = sorted({round(n[0], 2) for n in (reader_r3.numbers_in(d.get(f37)) for d in detail_rows) if n})
                    changes.append({
                        "pdf_id": pid, "vendor_id": row.get("VENDOR_ID", ""), "t36_row_id": row.get("id", ""),
                        "space": e0["venue_space"]["value"], "field": T36_COL[k], "old": old, "new": new,
                        "detail_values": " | ".join("%g" % d for d in detail),
                    })
    return changes, rooms


def _get(url, params, attempts=6):
    import requests
    for a in range(attempts):
        try:
            r = requests.get(url, params=params, timeout=90)
            r.raise_for_status()
            return r.json()
        except Exception:
            if a == attempts - 1:
                raise
            time.sleep(2 * (a + 1))


def fetch_raw(section, pdf_ids, secret, batch=40):
    out = []
    for i in range(0, len(pdf_ids), batch):
        chunk, page = pdf_ids[i:i + batch], 1
        while True:
            d = _get(XANO_BASE + "/venue_pricing_dashboard",
                     {"section": section, "pdf_ids[]": chunk, "ts": int(time.time()), "secret": secret,
                      "page": page, "per_page": 1000})
            out += d.get("items") or []
            if not d.get("nextPage"):
                break
            page = d["nextPage"]
    return out


def filter_before(ids, before, secret):
    """Keep ids whose table 10 last_extracted_at is before `before` (ISO, UTC)."""
    from datetime import datetime, timezone
    cut = datetime.fromisoformat(before.replace("Z", "+00:00"))
    rows = _get(XANO_BASE + "/wptp_pdfs", {"page": 1, "per_page": 100000, "secret": secret})
    rows = rows if isinstance(rows, list) else rows.get("items", [])
    keep, miss = [], 0
    want = set(ids)
    for r in rows:
        pid = r.get("PDF_ID")
        if pid not in want:
            continue
        ts = r.get("last_extracted_at")
        try:
            t = datetime.fromisoformat(str(ts).replace("Z", "+00:00"))
            if t.tzinfo is None:
                t = t.replace(tzinfo=timezone.utc)
        except Exception:
            miss += 1
            continue
        if t < cut:
            keep.append(pid)
    return keep, miss


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--ids", required=True, help="file of PDF_IDs, comma or newline separated")
    ap.add_argument("--out", required=True, help="CSV of proposed changes")
    ap.add_argument("--before", help="only PDFs whose table 10 last_extracted_at is before this UTC time")
    a = ap.parse_args(argv)
    ids = [x.strip() for x in re.split(r"[,\s]+", open(a.ids, encoding="utf-8").read()) if x.strip()]
    ids = list(dict.fromkeys(ids))
    secret = read_secret()
    if not secret:
        sys.exit("no ANALYTICS_EXPORT_SECRET in env or ~/.tulle_rec.env")
    n_in = len(ids)
    if a.before:
        ids, miss = filter_before(ids, a.before, secret)
        print("ids in file %d; extracted before %s: %d (unparseable t10 timestamp: %d)" % (n_in, a.before, len(ids), miss))
    t36 = fetch_raw("raw_extracted", ids, secret)
    t37 = fetch_raw("raw_pricing", ids, secret)
    venue_rows = [r for r in t36 if is_venue_row(r)]
    venue_pdfs = {str(r.get("PDF_ID")) for r in venue_rows if r.get("Venue_Space_Name")}
    changes, rooms = propose(t36, t37)
    cols = ["pdf_id", "vendor_id", "t36_row_id", "space", "field", "old", "new", "detail_values"]
    with open(a.out, "w", newline="", encoding="utf-8") as fh:
        w = csv.DictWriter(fh, fieldnames=cols)
        w.writeheader()
        w.writerows(changes)
    print("PDFs requested %d | t36 rows %d (venue rows %d) | t37 rows %d" % (len(ids), len(t36), len(venue_rows), len(t37)))
    print("venue PDFs with named rooms %d | rooms scanned %d" % (len(venue_pdfs), rooms))
    print("proposed headline changes %d across %d PDFs; by field: %s" % (
        len(changes), len({c["pdf_id"] for c in changes}), dict(Counter(c["field"] for c in changes))))
    print("CSV:", a.out, "(DRY RUN: nothing was written to Xano)")


if __name__ == "__main__":
    main()
