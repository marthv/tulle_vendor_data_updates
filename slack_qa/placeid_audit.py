"""READ-ONLY audit (never writes): table 11 Place_IDs with stray edge whitespace / invisible characters, and which of them collide with
another listing's cleaned Place_ID. Needs XANO_METADATA_TOKEN in the environment (read via ReadOnlyXano, GET only).
Run:  python placeid_audit.py > out.json   (prints counts + 10 examples + the colliding pairs; no secrets)"""
import json
import sys
from collections import defaultdict

import ident
from xano_ro import ReadOnlyXano


def main() -> int:
    x = ReadOnlyXano()
    if not x.enabled:
        print("XANO_METADATA_TOKEN is not set", file=sys.stderr)
        return 2
    rows, complete = x.rows(11)
    by = defaultdict(list)
    stray = []
    for r in rows:
        raw = r.get("Place_ID")
        c = ident.clean(raw)
        if c and c.lower() not in ("n/a", "na"):
            by[c].append(r.get("Vendor_ID"))
        if isinstance(raw, str) and raw != c:
            stray.append({"Vendor_ID": r.get("Vendor_ID"), "raw": raw, "clean": c, "Validated_Data": r.get("Validated_Data"),
                          "merged_into": r.get("merged_into")})
    coll = [dict(s, others=[v for v in by[s["clean"]] if v != s["Vendor_ID"]]) for s in stray if len(by.get(s["clean"], [])) > 1]
    print(json.dumps({"rows_read": len(rows), "complete": complete, "stray_count": len(stray), "stray_examples": stray[:10],
                      "collide_count": len(coll), "collisions": coll}, indent=1, ensure_ascii=True))
    return 0


if __name__ == "__main__":
    sys.exit(main())
