"""
propose_vibe_tags.py - PROPOSES Mountain / Beach / Modern / Castle tags from STORED venue
descriptions. Written 2026-11-29, NOT RUN. No new reader field, no model call, no network, no
database write: it reads a local export and writes a local CSV for a person to review.

Why this exists: .claude/reader_extras_2026-11-29/vibe_gap.md found the data gap is small
(2.0% of free-typed Planner questions) so no new field is read from PDFs; stored descriptions may
already carry these words. This lists proposals so they can be checked against a held-out sample.

Input  : CSV or JSON export with columns/keys  vendor_id, name, description
         (for example an export of table 11 / 36; the export step is not part of this script).
Output : CSV  vendor_id, name, proposed_tags, evidence   (evidence = the matched words)
Check  : --sample N --seed S draws a fixed, reproducible sample of rows (default seed 1129) so a
         person can hand-label them blind and compare. The proposer's rules are fixed in this file
         BEFORE that sample is drawn; do not tune the rules on the sample (CLAUDE.md 12.6f).

Usage:
    python propose_vibe_tags.py export.csv out.csv [--sample 100 --seed 1129]
"""
import csv
import json
import random
import re
import sys

# Rules are deliberately narrow: a tag is proposed only when the description says the thing about
# the venue itself. Words used as part of a name ("Mountain Star", "Castle Hill Inn") still match;
# that is a known false-positive source and is why a person reviews the output.
RULES = {
    "Mountain": [r"\bmountains?\b", r"\bmountaintop\b", r"\bsummit\b", r"\bblue ridge\b", r"\bsmoky mountains?\b",
                 r"\brockies\b", r"\balpine\b", r"\bfoothills?\b"],
    "Beach": [r"\bbeach(?:front|side)?\b", r"\boceanfront\b", r"\boceanside\b", r"\bsandy shore\b",
              r"\bseaside\b", r"\bon the sand\b", r"\bcoastline\b"],
    "Modern": [r"\bmodern\b", r"\bcontemporary\b", r"\bmid-?century\b", r"\bsleek\b", r"\bminimalist\b",
               r"\bindustrial[- ]chic\b"],
    "Castle": [r"\bcastle\b", r"\bchateau\b", r"\bch[aâ]teau\b", r"\bfortress\b", r"\bmanor house\b",
               r"\bturret", r"\bmedieval\b"],
}
_COMPILED = {tag: [re.compile(p, re.I) for p in pats] for tag, pats in RULES.items()}


def propose(description):
    """-> (sorted list of proposed tags, dict tag -> matched words). Pure; no I/O."""
    text = str(description or "")
    tags, ev = [], {}
    for tag, pats in _COMPILED.items():
        hits = sorted({m.group(0).lower() for p in pats for m in p.finditer(text)})
        if hits:
            tags.append(tag)
            ev[tag] = hits
    return sorted(tags), ev


def load_rows(path):
    if path.lower().endswith(".json"):
        with open(path, encoding="utf-8") as fh:
            data = json.load(fh)
        return data if isinstance(data, list) else data.get("items", [])
    with open(path, encoding="utf-8", newline="") as fh:
        return list(csv.DictReader(fh))


def sample_rows(rows, n, seed=1129):
    """Fixed-seed reproducible sample (same rows every run for the same input order)."""
    rows = list(rows)
    if n is None or n >= len(rows):
        return rows
    return random.Random(seed).sample(rows, n)


def main(argv):
    if len(argv) < 3:
        print(__doc__)
        return 2
    src, dst = argv[1], argv[2]
    n = seed = None
    if "--sample" in argv:
        n = int(argv[argv.index("--sample") + 1])
    seed = int(argv[argv.index("--seed") + 1]) if "--seed" in argv else 1129
    rows = sample_rows(load_rows(src), n, seed)
    with open(dst, "w", encoding="utf-8", newline="") as fh:
        w = csv.writer(fh)
        w.writerow(["vendor_id", "name", "proposed_tags", "evidence"])
        for r in rows:
            tags, ev = propose(r.get("description") or r.get("Description"))
            w.writerow([r.get("vendor_id") or r.get("Vendor_ID") or r.get("id") or "",
                        r.get("name") or r.get("Name") or "", ";".join(tags),
                        json.dumps(ev, sort_keys=True)])
    print("wrote", dst, "rows:", len(rows))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
