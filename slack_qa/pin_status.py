"""Read-only: which live Xano functions differ from the pinned copies (pins.py)? Writes nothing in Xano and never edits pins.

    XANO_METADATA_TOKEN=... python slack_qa/pin_status.py [--save <folder OUTSIDE this repo>]

--save writes each live function's source there, to compare with the previous copy before porting (this repo is public, so a
folder inside it is refused). Exit 0 = all match, 1 = something differs, 3 = could not read.
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

import merge_checker as mc
import pins
import price_impact as pi

REPO = Path(__file__).resolve().parent.parent


def status(source=mc.source) -> list[dict]:
    out = []
    for fid in sorted(set(pins.MERGE_CHECKER) | set(pins.PRICE_IMPACT)):
        src = source(fid)
        row = {"fn": fid, "name": pins.NAMES.get(fid, ""), "source": src}
        if fid in pins.MERGE_CHECKER:
            row["merge_checker"] = (mc.pin(src, fid), pins.MERGE_CHECKER[fid])
        if fid in pins.PRICE_IMPACT:
            row["price_impact"] = (pi.fingerprint(src, fid), pins.PRICE_IMPACT[fid])
        row["ok"] = all(row[k][0] == row[k][1] for k in ("merge_checker", "price_impact") if k in row)
        out.append(row)
    return out


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--save")
    x = ap.parse_args(argv)
    save = Path(x.save).resolve() if x.save else None
    if save and (save == REPO or REPO in save.parents):
        print("refused: --save must be outside this repo (it is public)")
        return 3
    try:
        rows = status()
    except Exception as e:  # noqa: BLE001
        print(f"could not read the live functions ({type(e).__name__}: {str(e)[:200]})")
        return 3
    for r in rows:
        print(f"fn{r['fn']} {r['name']}: {'matches' if r['ok'] else 'DIFFERS'}")
        for k in ("merge_checker", "price_impact"):
            if k in r and r[k][0] != r[k][1]:
                print(f"    {k}: live {r[k][0]}, pinned {r[k][1]}")
        if save:
            save.mkdir(parents=True, exist_ok=True)
            (save / f"live_fn{r['fn']}.xs").write_text(r["source"], encoding="utf-8", newline="")
    return 0 if all(r["ok"] for r in rows) else 1


if __name__ == "__main__":
    sys.exit(main())
