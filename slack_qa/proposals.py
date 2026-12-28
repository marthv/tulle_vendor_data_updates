"""Proposal store + the approve / reject / undo / re-check state machine.

One JSON file on the volume (proposals.json) plus an append-only decision log (decisions.jsonl). A proposal is
created BEFORE its card is posted, so the button's id always resolves. Transitions are made under one lock with a
compare-and-set on `status`, which is what makes a double click (or Slack retrying the interaction) safe:

    pending --approve--> applying --> applied | dry_run | failed | unknown
    pending --reject---> rejected
    unknown --re-check-> applied | pending (confirmed nothing happened) | unknown
    applied --undo-----> undoing  --> undone | applied (undo refused) | unknown
    pending --card post failed--> post_failed   (not shown to anyone: may be proposed again, not counted in caps)
    pending | dry_run | partial --approve while busy--> queued --its turn--> back to where it was, then approve as above
    queued --cancel--> back to where it was    (merge approval queue, owner 2026-11-28; order in data["queue"])

`dry_run` is fixed at creation: Approve on a card posted while dry run was on only dry-runs, even if the flag is
turned off later (the approver approved a card that said "nothing is written"). Exception (owner 2026-11-22): a MERGE
card approved during the dry run gets an "Apply for real" button (with a confirm) once DEDUPE_DRY_RUN is off; a second,
deliberate click runs it live. Merges re-read the live rows at apply time; other kinds don't, so they need a new card.
"""
from __future__ import annotations

import json
import os
import secrets
import threading
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

import config
from sanitize import scrub

ACTIVE = {"pending", "queued", "applying", "applied", "undoing", "unknown", "partial"}   # on screen / in flight / done
NEVER_AGAIN = ACTIVE | {"rejected"}


def _never(kind: str) -> set[str]:
    """Statuses that block the same key being proposed again. A merge a human UNDID was wrong, so it is as final as a
    Reject (2026-11-22); a person asking for it by name gets a new ':asked:' key (bot.merge_request)."""
    if kind == "merge":
        return NEVER_AGAIN | {"undone"}
    if kind == "pdf_hide":
        # sticky per pair (review 2026-12-09): a card that was answered in a dry run, refused at click time (failed) or
        # undone must not come back as a new card 6 h later. A dry-run answer blocks only while dry run is on: once it is
        # switched off, that approved-in-dry-run pair may get its first real card.
        return NEVER_AGAIN | {"undone", "failed"} | ({"dry_run"} if config.pdf_hide_dry_run() else set())
    return NEVER_AGAIN


# Merge cards carry the build that made them. A pending / approved-in-dry-run card from an older build was made under older
# rules: it can't be approved any more (QA 2026-11-23) and doesn't block a fresh card for the same listings.
BUILD = MIN_MERGE_BUILD = "2026-11-23.1"


def is_void(p: dict) -> bool:
    return (p.get("kind") == "merge" and p.get("status") in ("pending", "dry_run")
            and str(p.get("build") or "") < MIN_MERGE_BUILD)


def fingerprint(payload: dict) -> dict:
    """Everything an approver decides on: direction, PDF choices, explicit OKs, and the price answer shown."""
    price = payload.get("price") or {}
    return {"survivor": payload.get("survivor"), "losers": list(payload.get("losers") or []),
            "pdfs": [[f.get("hide_pdf_id"), f.get("keep_pdf_id"), f.get("choice")]
                     for f in (payload.get("pdf_check") or {}).get("flags") or []],
            "allow": sorted(k for k, v in (payload.get("allow") or {}).items() if v),
            "price": [price.get("status"), price.get("stamp"), price.get("survivor"), price.get("hide")]}


def short_fingerprint(payload: dict) -> str:
    import hashlib
    return hashlib.sha256(json.dumps(fingerprint(payload), sort_keys=True, default=str).encode()).hexdigest()[:12]


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def default_dry_run(kind: str) -> bool:
    return {"merge": config.merge_dry_run, "vendor_edit": config.vendor_edit_dry_run,
            "task": config.task_dry_run, "visibility": config.visibility_dry_run,
            "pdf_hide": config.pdf_hide_dry_run,
            "pdf_report": config.wrong_pdf_dry_run,
            "location_fix": lambda: config.location_fix_dry_run() or config.vendor_edit_dry_run(),
            "price_report": lambda: False}.get(kind, lambda: True)()


class Store:
    def __init__(self, path: Path | None = None):
        self.path = path or (config.state_dir() / "proposals.json")
        self.log_path = self.path.with_name("decisions.jsonl")
        self._lock = threading.Lock()
        self._data = self._load()

    def _load(self) -> dict:
        try:
            return json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {"proposals": {}, "meta": {}}

    def _save(self) -> None:
        """The store-write boundary: every email-looking string (values and keys) is redacted before it hits disk."""
        self._data = scrub(self._data)
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps(self._data, indent=1, sort_keys=True), encoding="utf-8")
        os.replace(tmp, self.path)

    def _log(self, rec: dict) -> None:
        with open(self.log_path, "a", encoding="utf-8") as f:
            f.write(json.dumps(scrub({"ts": _now(), **rec})) + "\n")

    # --- create / read ------------------------------------------------------------------------------
    def create(self, kind: str, title: str, what: str, why: str, next_steps: str, payload: dict,
               touches: str = "", key: str = "", source: str = "", dry_run: bool | None = None,
               plain: dict | None = None) -> dict | None:
        """New proposal, or None if an active/rejected proposal with the same key exists (checked under the lock,
        so two scans racing can't both create it)."""
        pid = f"{kind[:2]}{int(time.time())}{secrets.token_hex(3)}"
        p = {"id": pid, "kind": kind, "title": title, "what": what, "why": why, "touches": touches,
             "next_steps": next_steps, "payload": payload, "key": key, "source": source,
             "dry_run": default_dry_run(kind) if dry_run is None else bool(dry_run),
             "status": "pending", "created_at": _now(), "status_at": _now(), "seq": time.time_ns()}
        if plain:
            p["plain"] = plain
        if kind == "merge":
            p["build"] = BUILD
        with self._lock:
            if key and any(q.get("key") == key and q.get("status") in _never(q.get("kind")) and not is_void(q)
                           for q in self._data["proposals"].values()):
                return None
            self._data["proposals"][pid] = p
            self._save()
        self._log({"event": "proposed", "id": pid, "kind": kind, "key": key, "title": title, "dry_run": p["dry_run"]})
        return dict(p)

    def all(self) -> list[dict]:
        """Copies of every proposal (for the read-only 'what's waiting / what was applied' lists)."""
        with self._lock:
            return [dict(p) for p in self._data["proposals"].values()]

    def get(self, pid: str) -> dict | None:
        with self._lock:
            p = self._data["proposals"].get(pid)
            return json.loads(json.dumps(p)) if p else None

    def set_message(self, pid: str, channel: str, ts: str, thread_ts: str | None = None) -> None:
        """Remember where the card lives. thread_ts = the thread parent when the card was posted as a reply (a link to such a
        card needs it: Slack's own reply links carry ?thread_ts=...&cid=...)."""
        with self._lock:
            p = self._data["proposals"].get(pid)
            if p:
                p["channel"], p["ts"] = channel, ts
                if thread_ts and str(thread_ts) != str(ts):
                    p["thread_ts"] = str(thread_ts)
                self._save()

    def with_thread(self, p: dict | None) -> dict | None:
        """The card with thread_ts filled in at READ time where it is knowable: cards posted before thread_ts was stored belong
        to the active/last merge list run (the run keeps the thread parent and each item's card id). Never writes."""
        if not p or p.get("thread_ts"):
            return p
        run = self.meta("merge_list_run")
        if isinstance(run, dict) and run.get("thread") and str(run.get("channel") or "") == str(p.get("channel") or "")                 and any(i.get("card") == p.get("id") for i in (run.get("items") or [])):
            return dict(p, thread_ts=str(run["thread"]))
        return p

    def by_key(self, key: str, active_only: bool = False) -> list[dict]:
        with self._lock:
            return [dict(p) for p in self._data["proposals"].values() if p.get("key") == key
                    and (not active_only or p.get("status") in _never(p.get("kind")))]

    def open_or_rejected_keys(self, kind: str) -> set[str]:
        """Keys never to propose again: on screen, in flight, applied, or rejected (a human said no)."""
        with self._lock:
            return {p["key"] for p in self._data["proposals"].values()
                    if p.get("kind") == kind and p.get("key") and p.get("status") in _never(kind)}

    def handled_keys(self, kind: str) -> set[str]:
        """Keys a scan or 'find duplicates' must not suggest again: open, in flight, applied, rejected, undone (merges), or
        approved while dry run was on (owner 2026-11-22: Kate's hand-check approves cards in dry run; re-posting them every
        scan would bury her). 'asked again' keys count for their group."""
        with self._lock:
            out = set()
            for p in self._data["proposals"].values():
                if p.get("kind") == kind and p.get("key") and p.get("status") in (_never(kind) | {"dry_run"}) \
                        and not is_void(p):
                    out.add(str(p["key"]).split(":asked:")[0])
            return out

    def count_since(self, kind: str, iso_day: str) -> int:
        with self._lock:
            return sum(1 for p in self._data["proposals"].values()
                       if p.get("kind") == kind and p.get("status") != "post_failed"
                       and str(p.get("created_at", "")).startswith(iso_day))

    def count_source_since(self, prefix: str, iso_day: str) -> int:
        with self._lock:
            return sum(1 for p in self._data["proposals"].values()
                       if str(p.get("source", "")).startswith(prefix) and p.get("status") != "post_failed"
                       and str(p.get("created_at", "")).startswith(iso_day))

    def meta(self, k: str, default=None):
        with self._lock:
            return self._data.setdefault("meta", {}).get(k, default)

    def set_meta(self, k: str, v) -> None:
        with self._lock:
            self._data.setdefault("meta", {})[k] = v
            self._save()

    def incr_meta(self, k: str, by: float = 1) -> float:
        with self._lock:
            m = self._data.setdefault("meta", {})
            m[k] = (m.get(k) or 0) + by
            self._save()
            return m[k]

    def audit(self, event: str, p: dict, user: str) -> None:
        """One line per write or undo: who, what, before and after, and the card it came from."""
        pl = p.get("payload") or {}
        keys = ("vendor_id", "pdf_id", "pdf_row_id", "field", "old_value", "new_value", "action", "report", "effect", "verdict", "picked", "changes")
        name = {"pdf_report": "wrong_pdf_audit", "location_fix": "location_audit"}.get(p.get("kind"), "listing_undo_audit")
        self._log({"event": name, "what": event, "id": p["id"], "user": user, "source": p.get("source", ""),
                   **{k: pl[k] for k in keys if k in pl}})

    # --- transitions --------------------------------------------------------------------------------
    CHANGED = "The card changed while you were clicking."

    def transition(self, pid: str, frm: set[str], to: str, user: str, expect: dict | None = None,
                   **fields) -> tuple[dict | None, str]:
        """Compare-and-set. Returns (proposal, "") on success or (proposal|None, reason) when refused. `expect` (merges
        about to run): the fingerprint of the card the approver clicked; anything different is refused, under the lock."""
        with self._lock:
            p = self._data["proposals"].get(pid)
            if not p:
                return None, "I can't find that proposal any more (it may be from before a reset)."
            if p.get("status") not in frm:
                who = (" automatically by Tulle Bot" if p.get("decided_by") == "tulle-bot-auto" else f" by <@{p['decided_by']}>") if p.get("decided_by") else ""
                return dict(p), f"That one is already {p.get('status')}{who}."
            if expect is not None and fingerprint(p.get("payload") or {}) != expect:
                return json.loads(json.dumps(p)), self.CHANGED
            p["status"], p["status_at"] = to, _now()
            if to in ("applying", "rejected"):
                p["decided_by"], p["decided_at"] = user, _now()
            if to == "undoing":
                p["undo_by"] = user
            p.update(fields)
            self._save()
            out = dict(p)
        self._log({"event": to, "id": pid, "user": user, **{k: v for k, v in fields.items() if k != "payload"}})
        return out, ""

    def void_unposted(self, pids, note: str) -> int:
        """Put away (post_failed) every still-pending card of `pids` that was never posted, in ONE store write. Returns how many."""
        n = 0
        with self._lock:
            for pid in pids or []:
                p = self._data["proposals"].get(pid)
                if p and p.get("status") == "pending" and not p.get("ts"):
                    p["status"], p["status_at"], p["result_text"] = "post_failed", _now(), note
                    n += 1
            if n:
                self._save()
        if n:
            self._log({"event": "post_failed", "id": "*", "user": "bot", "count": n, "result_text": note})
        return n

    def set_pdf_check(self, pid: str, result: dict) -> tuple[dict | None, str]:
        """Attach / replace the duplicate-PDF result, only while the merge hasn't run."""
        with self._lock:
            p = self._data["proposals"].get(pid)
            if not p or p.get("status") not in ("pending", "dry_run"):
                return (json.loads(json.dumps(p)) if p else None), "That card has already been decided."
            p["payload"]["pdf_check"] = result
            self._save()
            return json.loads(json.dumps(self._data["proposals"][pid])), ""

    def set_pdf_choice(self, pid: str, n: int, choice: str, user: str) -> tuple[dict | None, str]:
        """hide / keep for one duplicate-PDF flag, only while the merge hasn't run. Logged."""
        with self._lock:
            p = self._data["proposals"].get(pid)
            if not p or p.get("status") not in ("pending", "dry_run"):
                return (json.loads(json.dumps(p)) if p else None), "That card has already been decided."
            flag = next((f for f in ((p.get("payload") or {}).get("pdf_check") or {}).get("flags") or []
                         if f.get("n") == n), None)
            if flag is None or choice not in ("hide", "keep"):
                return json.loads(json.dumps(p)), "I can't find that PDF on the card any more."
            flag["choice"], flag["choice_by"] = choice, user
            rec = {"event": "pdf_choice", "id": pid, "user": user, "choice": choice, "type": flag.get("type"),
                   "keep_pdf_id": flag.get("keep_pdf_id"), "hide_pdf_id": flag.get("hide_pdf_id")}
            self._save()
            out = json.loads(json.dumps(self._data["proposals"][pid]))
        self._log(rec)
        return out, ""

    def merges_touching(self, vids, exclude: str = "") -> list[str]:
        """Unfinished merges of this bot with one of these listings: ep578 v4 refuses a new merge on them until they are
        finished or cleanly undone. A finished merge never blocks a later one into the same listing."""
        want, say = {str(v) for v in vids if v}, {"partial": "a merge stopped part-way",
                                                  "unknown": "a merge whose outcome isn't known (Re-check it)",
                                                  "applying": "a merge is running", "undoing": "an undo is running",
                                                  "undone": "a merge that couldn't be fully undone"}
        out = []
        with self._lock:
            for q in self._data["proposals"].values():
                pl = q.get("payload") or {}
                ids = {str(x) for x in [pl.get("survivor")] + list(pl.get("losers") or []) if x}
                if q.get("status") == "undone" and not (q.get("result") or {}).get("warnings"):
                    continue
                if q.get("kind") == "merge" and q.get("id") != exclude and q.get("status") in say and want & ids:
                    out.append(f"{', '.join(sorted(want & ids))}: {say[q['status']]} ({' + '.join(sorted(ids))})")
        return out

    def set_price(self, pid: str, result: dict, only_if=None) -> tuple[dict | None, str]:
        """Attach the price answer while the merge hasn't run. `only_if(payload)` is checked under the lock, so an answer
        for an older choice never overwrites a newer one."""
        with self._lock:
            p = self._data["proposals"].get(pid)
            if not p or p.get("status") not in ("pending", "dry_run"):
                return (json.loads(json.dumps(p)) if p else None), "That card has already been decided."
            if only_if is not None and not only_if(p["payload"]):
                return json.loads(json.dumps(p)), "superseded"
            p["payload"]["price"] = result
            self._save()
            return json.loads(json.dumps(self._data["proposals"][pid])), ""

    def set_allow(self, pid: str, key: str, user: str) -> tuple[dict | None, str]:
        """Toggle one explicit approver OK (hidden / unhide / gold) while the merge hasn't run. Logged."""
        import listing_compare
        with self._lock:
            p = self._data["proposals"].get(pid)
            if not p or p.get("status") not in ("pending", "dry_run"):
                return (json.loads(json.dumps(p)) if p else None), "That card has already been decided."
            if key not in {k for k, _t, _b in listing_compare.allow_needed(p.get("payload") or {})}:
                return json.loads(json.dumps(p)), "That isn't needed on this card."
            allow = p["payload"].setdefault("allow", {})
            allow[key] = not allow.get(key)
            on = allow[key]
            self._save()
            out = json.loads(json.dumps(self._data["proposals"][pid]))
        self._log({"event": "allow", "id": pid, "user": user, "key": key, "on": on})
        return out, ""

    def replace_merge(self, pid: str, pr: dict, user: str, was_survivor: str) -> tuple[dict | None, str]:
        """Swap which listing is kept: the rebuilt proposal replaces the old one. Pending cards only, and only if nobody
        swapped it meanwhile. Logged."""
        with self._lock:
            p = self._data["proposals"].get(pid)
            if not p or p.get("status") != "pending" or (p.get("payload") or {}).get("survivor") != was_survivor:
                return (json.loads(json.dumps(p)) if p else None), "That card changed or was already decided."
            for k in ("title", "what", "why", "touches", "next_steps", "payload", "plain"):
                if k in pr:
                    p[k] = pr[k]
            p.pop("details_ts", None)                   # the old Details reply describes the other survivor
            self._save()
            out = json.loads(json.dumps(self._data["proposals"][pid]))
        self._log({"event": "swapped", "id": pid, "user": user, "from": was_survivor, "to": pr["payload"].get("survivor")})
        return out, ""

    def claim_details(self, pid: str) -> bool:
        """True once per proposal (the caller then posts the Details reply)."""
        with self._lock:
            p = self._data["proposals"].get(pid)
            if not p:
                return False
            if p.get("details_ts") == "posting":           # a claim that never finished expires after 5 minutes
                try:
                    stale = datetime.now(timezone.utc) - datetime.fromisoformat(p.get("details_claimed_at")) \
                        > timedelta(minutes=5)
                except (TypeError, ValueError):
                    stale = True
                if not stale:
                    return False
            elif p.get("details_ts"):
                return False
            p["details_ts"], p["details_claimed_at"] = "posting", _now()
            self._save()
            return True

    def finish_details(self, pid: str, ts: str | None) -> None:
        with self._lock:
            p = self._data["proposals"].get(pid)
            if p:
                if ts:
                    p["details_ts"] = ts
                else:
                    p.pop("details_ts", None)        # post failed: allow another try
                self._save()

    def sweep_stale(self, minutes: int) -> list[str]:
        """At start-up: anything still applying/undoing after `minutes` was interrupted (restart mid-apply). We can't
        know whether the write happened, so it becomes `unknown` (the card offers Re-check), never `failed`."""
        cutoff = datetime.now(timezone.utc) - timedelta(minutes=minutes)
        hit = []
        with self._lock:
            for p in self._data["proposals"].values():
                if p.get("status") not in ("applying", "undoing"):
                    continue
                try:
                    at = datetime.fromisoformat(p.get("status_at") or p.get("decided_at") or p["created_at"])
                except (KeyError, ValueError):
                    at = cutoff
                if at <= cutoff:
                    was = p["status"]
                    p["status"], p["status_at"] = "unknown", _now()
                    p["result_text"] = (f"The bot restarted while this was {was}, so I can't tell whether it went "
                                        "through. Press Re-check before doing anything else.")
                    p["unknown_from"] = was
                    hit.append(p["id"])
            if hit:
                self._save()
        for pid in hit:
            self._log({"event": "unknown", "id": pid, "user": "sweep"})
        return hit

    # --- merge approval queue (owner 2026-11-28) ------------------------------------------------------------------
    # The order lives in data["queue"] (proposal ids) and each queued card keeps what its approval was (who, which card
    # version they saw, the status it came from) in p["queued"], all in proposals.json, so a restart loses nothing.
    def _queue(self) -> list[str]:
        """Under the lock: the queue in order, re-hydrated from the cards themselves (a card marked queued but missing
        from the list is put back by approval time; an id whose card isn't queued any more is dropped)."""
        props = self._data["proposals"]
        q = [i for i in dict.fromkeys(self._data.get("queue") or []) if (props.get(i) or {}).get("status") == "queued"]
        lost = sorted((p for i, p in props.items() if p.get("status") == "queued" and i not in q),
                      key=lambda p: ((p.get("queued") or {}).get("seq") or 0, str((p.get("queued") or {}).get("at") or "")))
        q += [p["id"] for p in lost]
        if q != self._data.get("queue"):
            self._data["queue"] = q
        return q

    def queue_ids(self) -> list[str]:
        with self._lock:
            return list(self._queue())

    def queue_position(self, pid: str) -> int:
        with self._lock:
            q = self._queue()
            return q.index(pid) + 1 if pid in q else 0

    def enqueue(self, pid: str, frm: set[str], user: str, entry: dict, expect: dict | None = None,
                front: bool = False) -> tuple[dict | None, str, int]:
        """Compare-and-set frm -> queued and add to the queue (the end, or the front for a card whose turn came but Xano
        was still busy). Returns (proposal, reason, position)."""
        with self._lock:
            p = self._data["proposals"].get(pid)
            if not p:
                return None, "I can't find that proposal any more.", 0
            if p.get("status") not in frm:
                return dict(p), f"That one is already {p.get('status')}.", 0
            if expect is not None and fingerprint(p.get("payload") or {}) != expect:
                return json.loads(json.dumps(p)), self.CHANGED, 0
            q = self._queue()
            was = p["status"]
            meta = self._data.setdefault("meta", {})
            meta["queue_seq"] = (meta.get("queue_seq") or 0) + 1          # approval order survives a reload (ids are random)
            p["queued"] = dict(entry, was=entry.get("was") or was, user=user, at=entry.get("at") or _now(),
                               seq=entry.get("seq") or meta["queue_seq"])
            p["status"], p["status_at"] = "queued", _now()
            p.pop("queue_note", None)
            p.pop("checking", None)
            q.insert(0, pid) if front else q.append(pid)
            self._data["queue"] = q
            self._save()
            out, pos = json.loads(json.dumps(p)), q.index(pid) + 1
        self._log({"event": "queued", "id": pid, "user": user, "position": pos, "from": p["queued"]["was"]})
        return out, "", pos

    def dequeue(self, pid: str, note: str = "", user: str = "queue", checking: bool = False) -> tuple[dict | None, dict]:
        """Take a card off the queue: queued -> the status it was approved from. Returns (proposal, its queue entry);
        (None, {}) if it wasn't queued (cancelled meanwhile)."""
        with self._lock:
            p = self._data["proposals"].get(pid)
            q = self._queue()
            if not p or p.get("status") != "queued":
                return None, {}
            entry = p.pop("queued", None) or {}
            p["status"], p["status_at"] = entry.get("was") or "pending", _now()
            if note:
                p["queue_note"] = note
            if checking:                   # its turn came and the pre-merge check runs: the card says so, and a restart can recover it
                p["checking"] = {"at": _now(), "entry": entry, "decided_at": p.get("decided_at") or ""}   # the last send BEFORE this turn
            if pid in q:
                q.remove(pid)
            self._data["queue"] = q
            self._save()
            out = json.loads(json.dumps(p))
        self._log({"event": "dequeued", "id": pid, "user": user, "to": out["status"], **({"note": note} if note else {})})
        return out, entry

    def clear_checking(self, pid: str) -> None:
        with self._lock:
            p = self._data["proposals"].get(pid)
            if p and p.pop("checking", None) is not None:
                self._save()

    def set_check_note(self, pid: str, note: str) -> dict | None:
        """A line on the card about its check ("not checked ..."), shown whatever the card's status. '' clears it."""
        with self._lock:
            p = self._data["proposals"].get(pid)
            if not p:
                return None
            if note:
                p["check_note"] = note
            else:
                p.pop("check_note", None)
            self._save()
            return json.loads(json.dumps(p))

    def set_queue_note(self, pid: str, note: str) -> dict | None:
        with self._lock:
            p = self._data["proposals"].get(pid)
            if not p:
                return None
            if note:
                p["queue_note"] = note
            else:
                p.pop("queue_note", None)
            self._save()
            return json.loads(json.dumps(p))
