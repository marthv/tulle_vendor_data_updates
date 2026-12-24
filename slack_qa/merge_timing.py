"""Per-merge phase timings (owner 2026-11-29: "speed must be measurable"). One record per queued merge that was checked:
before_s (the before-check, Xano reads + preview), apply_s (the ep578 call = the card's "Took N s"), after_s (the after-check:
wait for the rebuild + read + verify), total_s, and what the after-check saw (drain waits, looks). Kept in the proposal store's meta
(last CAP records, survives a restart) and summarised as medians, so MERGE_CHECK_FAST can be judged on measured numbers, not a guess.
Read-only for everything else: nothing here changes how a merge runs."""
from __future__ import annotations

import statistics

KEY = "merge_timing_log"
CAP = 300
PHASES = ("before_s", "apply_s", "after_s", "total_s")


def record(store, pid: str, **phases) -> dict:
    rec = {"pid": str(pid)}
    for k, v in phases.items():
        if isinstance(v, (int, float, bool, str)) or v is None or isinstance(v, dict):
            rec[k] = v
    rec["total_s"] = round(sum(float(rec.get(k) or 0) for k in ("before_s", "apply_s", "after_s")), 1)
    log = list(store.meta(KEY) or [])
    log.append(rec)
    store.set_meta(KEY, log[-CAP:])
    return rec


def summary(store, fast: bool | None = None) -> dict:
    """{n, median: {phase: s}, fast_n} over the stored records (optionally only fast=True / fast=False ones)."""
    rows = [r for r in (store.meta(KEY) or []) if isinstance(r, dict) and (fast is None or bool(r.get("fast")) == fast)]
    med = {k: round(statistics.median([float(r[k]) for r in rows if isinstance(r.get(k), (int, float))]), 1)
           for k in PHASES if any(isinstance(r.get(k), (int, float)) for r in rows)}
    return {"n": len(rows), "median": med}


def line(store) -> str:
    """One plain sentence for the merge-numbers answer; '' when nothing was measured yet."""
    s = summary(store)
    if not s["n"]:
        return ""
    m = s["median"]
    return (f"Typical time per merge (median of {s['n']}): {m.get('total_s', 0):.0f} s in all "
            f"({m.get('before_s', 0):.0f} s check before, {m.get('apply_s', 0):.0f} s merge, {m.get('after_s', 0):.0f} s check after).")
