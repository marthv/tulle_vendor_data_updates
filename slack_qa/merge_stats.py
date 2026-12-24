"""Read-only merge numbers for the Q&A (owner 2026-11-29: Tulle Bot could not answer "how many merges have we made so far?").

Two sources, nothing written anywhere:
  1. Xano table 72 (admin_audit) rows with source "tulle_bot_merge" and column_name "merged_into": one row per retired listing,
     note JSON {"merge": <proposal id>, "table_id": 11, "restored": true once undone}, new_value = the survivor's Vendor_ID
     (JSON-encoded), target_id = the retired t11 row id. One merge = one proposal id (it may retire up to 3 listings).
  2. The proposal store's merge-list run (merge_lists.RUN_KEY / DONE_KEY): merged / skipped (with reasons) / needs a person /
     paused / remaining, per list.
Every answer says when the numbers were read. The Xano read is cached a few minutes so questions do not hammer Xano.
"""
from __future__ import annotations

import json
import logging
import re
import threading
import time
from collections import Counter
from datetime import datetime, timedelta, timezone

log = logging.getLogger("slack_qa.merge_stats")

TTL_S = 180
LATEST_N = 5

COUNT_Q = re.compile(r"\bhow many\b[^?.!]*\b(merges?|merged|duplicates?\s+(?:have\s+we\s+)?(?:merged|removed|retired|fixed)|"
                     r"listings?\s+(?:have\s+we\s+)?(?:merged|retired))\b|\b(merge|merging)\s+(stats|statistics|numbers|count|totals?)\b|"
                     r"\bmerges?\s+(?:so far|to date|today|this week)\b|\b(latest|last|recent)\s+\d*\s*merges?\b", re.I)
LIST_Q = re.compile(r"\bmerge[\s-]*lists?\b[^?.!]*\b(status|progress|up to|at|done|finished|complete|skip(?:ped)?|paused|stuck|left|remaining|"
                    r"how far)\b|\b(what|which|why)\b[^?.!]*\b(list|merges?)\b[^?.!]*\b(skip(?:ped)?|paused|held back|needs? a person)\b|"
                    r"\bwhere\b[^?.!]*\bmerge[\s-]*list\b|\bhow far\b[^?.!]*\b(merge|list)", re.I)


NEEDS_Q = re.compile(r"\bneeds?\s+a\s+person\b|\bneed(?:s|ing)?\s+(?:a\s+)?(?:human|someone|attention)\b|\bwaiting\s+for\s+a\s+person\b", re.I)


def is_needs_person_question(question: str) -> bool:
    return bool(NEEDS_Q.search(re.sub(r"<[^>]+>", " ", str(question or ""))))


def is_stats_question(question: str) -> bool:
    q = re.sub(r"<[^>]+>", " ", str(question or ""))
    return bool(COUNT_Q.search(q) or LIST_Q.search(q))


def _when(v) -> datetime | None:
    """Xano timestamps: epoch ms (usual), epoch s, or an ISO string. None = unreadable."""
    try:
        if isinstance(v, (int, float)) or (isinstance(v, str) and re.fullmatch(r"\d+(\.\d+)?", v.strip())):
            x = float(v)
            return datetime.fromtimestamp(x / 1000 if x > 1e11 else x, timezone.utc)
        s = str(v or "").strip().replace("Z", "+00:00")
        d = datetime.fromisoformat(s) if s else None
        return d if d is None or d.tzinfo else d.replace(tzinfo=timezone.utc)
    except (ValueError, OverflowError, OSError):
        return None


def _json(v):
    if isinstance(v, (dict, list)) or v is None:
        return v
    try:
        return json.loads(v)
    except (TypeError, ValueError):
        return v


def compute(rows: list[dict], now: datetime) -> dict:
    """Counts from the audit rows. A merge is live while any of its rows is not restored; undone when all are."""
    groups: dict[str, list[dict]] = {}
    for r in rows:
        note = _json(r.get("note"))
        note = note if isinstance(note, dict) else {}
        gid = str(note.get("merge") or f"row{r.get('id')}")
        sv = _json(r.get("new_value"))
        groups.setdefault(gid, []).append({"at": _when(r.get("created_at")), "restored": bool(note.get("restored")),
                                           "survivor": str(sv or "").strip(), "retired_row": str(r.get("target_id") or "")})
    day0 = now.astimezone(timezone.utc).replace(hour=0, minute=0, second=0, microsecond=0)
    merges = []
    for gid, rs in groups.items():
        ats = [x["at"] for x in rs if x["at"]]
        merges.append({"merge": gid, "at": max(ats) if ats else None, "undone": all(x["restored"] for x in rs),
                       "survivor": next((x["survivor"] for x in rs if x["survivor"]), ""),
                       "retired_rows": [x["retired_row"] for x in rs], "listings": len(rs)})
    live = [m for m in merges if not m["undone"]]
    since_w = now - timedelta(days=7)
    merges.sort(key=lambda m: m["at"] or datetime.min.replace(tzinfo=timezone.utc), reverse=True)
    return {"total": len(merges), "live": len(live), "undone": len(merges) - len(live),
            "listings_retired_live": sum(m["listings"] for m in live),
            "today": sum(1 for m in live if m["at"] and m["at"] >= day0),
            "week": sum(1 for m in live if m["at"] and m["at"] >= since_w), "latest": merges[:LATEST_N]}


def run_state(store) -> dict:
    """Per merge list: from the stored run (the active or last one) plus the one-line results of finished lists."""
    from merge_lists import DONE_KEY, PRICE_REASONS, RUN_KEY
    out = {"runs": [], "done": dict(store.meta(DONE_KEY) or {})}
    run = store.meta(RUN_KEY)
    if isinstance(run, dict) and run.get("items"):
        items = run["items"]
        c = Counter(i.get("status") for i in items)
        why = Counter(str(i.get("reason") or "other") for i in items if i.get("status") == "skipped")
        out["runs"].append({
            "name": run.get("name"), "total": len(items), "merged": c["merged"], "skipped": c["skipped"], "skip_reasons": dict(why),
            "needs_person": [i.get("survivor") for i in items if i.get("status") == "skipped" and str(i.get("reason") or "") in PRICE_REASONS],
            "paused": [(i.get("i"), i.get("survivor"), str(i.get("why") or i.get("reason") or "")[:140]) for i in items if i.get("status") == "paused"],
            "remaining": c["todo"] + c["active"], "finished": bool(run.get("finished")),
            "queue_paused": bool(store.meta("merge_queue_paused")), "updated": run.get("updated") or run.get("started")})
    return out


class MergeStats:
    """Cached (TTL_S) reader. `fetch()` -> audit rows and `names(vids, row_ids)` are injectable for tests."""

    def __init__(self, xano, store, clock=None, fetch=None, names=None, ttl: float = TTL_S):
        self.xano, self.store, self.ttl = xano, store, ttl
        self.clock = clock or (lambda: datetime.now(timezone.utc))
        self._fetch, self._names = fetch, names
        self._cache: tuple[float, dict] | None = None
        self._lock = threading.Lock()

    def audit(self) -> dict:
        """{'stats': compute(...), 'at': datetime, 'error': str}. A failed read gives error and no stats (never a made-up zero)."""
        with self._lock:
            if self._cache and time.time() - self._cache[0] < self.ttl:
                return self._cache[1]
        now = self.clock()
        try:
            if self._fetch:
                rows = self._fetch()
            else:
                import merge_audit_ro
                if not getattr(self.xano, "enabled", False):
                    raise RuntimeError("no Xano token")
                rows = merge_audit_ro.merge_audit_rows(self.xano)
            st = compute(rows, now)
            st["names"] = self._name_map(st["latest"])
            res = {"stats": st, "at": now, "error": ""}
        except Exception as e:  # noqa: BLE001 - say it could not be read; never guess a number
            log.warning("merge stats: audit read failed (%s)", type(e).__name__)
            res = {"stats": None, "at": now, "error": type(e).__name__}
        with self._lock:
            self._cache = (time.time(), res)
        return res

    def _name_map(self, latest: list[dict]) -> dict:
        vids = sorted({m["survivor"] for m in latest if m["survivor"]})
        rows = sorted({r for m in latest for r in m["retired_rows"] if r})
        try:
            if self._names:
                return self._names(vids, rows)
            import merge_audit_ro
            return merge_audit_ro.vendor_names(self.xano, vids, rows)
        except Exception:  # noqa: BLE001 - names are a nicety; the ids still show
            return {}

    def answer(self, question: str) -> str:
        a, rs = self.audit(), run_state(self.store)
        q = str(question or "")
        want_list = bool(LIST_Q.search(q))
        want_count = bool(COUNT_Q.search(q)) or not want_list
        stamp = a["at"].astimezone(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
        lines: list[str] = []
        if want_count:
            st = a["stats"]
            if st is None:
                lines.append(f"I could not read the merge history just now ({a['error']}), so I won't guess a number.")
            else:
                lines.append(f"*Merges so far: {st['live']}* still in place ({st['listings_retired_live']} duplicate listings retired). "
                             f"{st['undone']} more were undone, {st['total']} ever made. "
                             f"Today (UTC): {st['today']}; last 7 days: {st['week']}.")
                nm = st.get("names") or {}
                for m in st["latest"]:
                    when = m["at"].strftime("%m-%d %H:%M UTC") if m["at"] else "time unknown"
                    keep = nm.get(m["survivor"]) or m["survivor"] or "?"
                    gone = ", ".join(nm.get("row" + r) or f"listing row {r}" for r in m["retired_rows"][:3])
                    lines.append(f"• {when}: kept {keep}, retired {gone}" + (" (undone)" if m["undone"] else ""))
        if want_list:
            for r in rs["runs"]:
                state = "finished" if r["finished"] else ("paused" if r["queue_paused"] else "running")
                t = (f"*Merge list {r['name']}* ({state}): {r['merged']} of {r['total']} merged, {r['remaining']} remaining, "
                     f"{len(r['paused'])} paused, {r['skipped']} skipped")
                if r["skip_reasons"]:
                    t += " (" + ", ".join(f"{n} {why}" for why, n in sorted(r["skip_reasons"].items(), key=lambda x: -x[1])) + ")"
                t += "."
                if r["needs_person"]:
                    t += f" Needs a person ({len(r['needs_person'])}): {', '.join(r['needs_person'][:12])}" + ("..." if len(r["needs_person"]) > 12 else "") + "."
                for n, sv, why in r["paused"][:3]:
                    t += f"\n  Paused at item {n} ({sv}): {why}"
                lines.append(t)
            if not rs["runs"]:
                lines.append("No merge list has run on this server yet." + ("".join(f"\n{v}" for v in rs["done"].values())[:600]))
        try:
            import merge_timing
            tl = merge_timing.line(self.store) if want_count else ""
            if tl:
                lines.append(tl)
        except Exception:  # noqa: BLE001 - a timing line must never break the numbers
            pass
        lines.append(f"_Numbers read {stamp}; cached up to {int(self.ttl // 60)} min._")
        return "\n".join(lines)
