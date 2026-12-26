"""Auto-merge of the bot's own scan pairs (owner 2026-11-29: "autonomy must increase"). OFF unless MERGE_AUTO=1.

A pair is applied WITHOUT a click only when ALL of these hold; anything else stays an ordinary card for a person:
  * it was found by the bot's scheduled scan (payload origin "suggested"), never a pair someone named;
  * every strict rule passes: the scan's rules again on rows read live (Interactions._rules, run inside the same gate), no gold-chip
    refusal, no unanswered "Needs your OK";
  * the price check is "ok" (status ok, no alert, not "can't compute", not transient), OR it is a price note/alert whose every headline price
    change for couples is under MERGE_AUTO_MAX_PRICE_PCT (default 10, owner 2026-11-29), in absolute value; never a failed or can't-compute
    check, never a headline change of 10% or more, never a price shown <-> not shown, never a hand-reviewed price rule that would stop applying;
  * the PDF check is clean: status ok, no duplicate/flag to decide, no pair it "couldn't tell", nothing "not fully checked";
  * today's auto-merges are under MERGE_AUTO_DAILY_CAP (default 10, UTC day): the count is claimed under ONE lock, re-read just before each click.
Runs ONLY from the scheduler's nightly scan (scheduler.run_dedupe(auto=True)), never from a person's "scan duplicates".
It then goes through Interactions._approve: the SAME checked queue as a click, so the live rules, the PDF gate, the price gate, the
before-check, the merge and the after-check all run. A failed before-check leaves the card for a person; an after-check failure PAUSES
the queue exactly as for a click. The bot posts ONE message per day listing every auto-merge with its card link and an Undo button.
Needs MERGE_QUEUE=1 and MERGE_QUEUE_VERIFY on (never an unchecked path)."""
from __future__ import annotations

import logging
import threading
from datetime import datetime, timezone

import cards
import config

log = logging.getLogger("slack_qa.merge_auto")
DAY_KEY = "merge_auto_day"          # store meta: {"day": "YYYY-MM-DD", "items": [{id, survivor, losers}], "ts": summary message ts, "chan": ...}
USER = cards.AUTO_USER              # who "approved" it (the card says "Merged automatically by Tulle Bot (passed every check)")
PER_MESSAGE = 10                    # Undo buttons / lines per summary message (Slack allows 25 buttons per actions block, 3000 chars per section)
_DAY_LOCK = threading.RLock()       # EVERY read-modify-write of DAY_KEY happens under this lock (the cap can never be passed)
_MSG_LOCK = threading.RLock()       # one summary draw at a time (it makes Slack calls; the day lock is never held across them)
# price kinds that are never "under 10%" whatever the numbers say: not computable, a price that appears/disappears, a hand rule that stops applying
NEVER_KINDS = {"can't compute", "price shown or not", "hand-reviewed rule"}
# Owner 2026-11-29 (QA auto-finish point 2): only a small change to the HEADLINE price may auto-merge. Any other alert kind
# (room, opening room, own figures or estimate, guest count, search filter, ...) stays a card for a person.
ALLOWED_KINDS = {"opening price"}


def pdf_clean(pl: dict) -> str:
    """'' = the PDF check is clean; else why not. Clean = it ran (status ok), nothing for a person to decide, and every part was checked."""
    c = pl.get("pdf_check")
    if not isinstance(c, dict) or c.get("status") != "ok":
        return "the PDF check did not run or did not finish"
    if c.get("flags"):
        return "the PDF check found possible duplicate PDFs for a person to decide"
    if int(c.get("cant") or 0) > 0:
        return "the PDF check could not tell some pairs apart"
    if c.get("files") != "checked" or c.get("text") != "checked":      # owner QA 2026-12-13 (M2): "none" = no files were read; not clean for an automatic merge
        return "the PDF check did not read the files and their text"
    if c.get("prices", "none") not in ("checked", "none"):
        return "the PDF check was not complete (some prices were not read)"
    return ""


def price_ok(priced: str, p: dict) -> str:
    """'' = the price is fine for an automatic merge; else why not. "ok" always passes (ListRunner.price_hold's own rule). A price note/alert passes
    only when every headline change is under MERGE_AUTO_MAX_PRICE_PCT (absolute value) and nothing in it is a NEVER_KINDS item."""
    import merge_lists as ml
    r = ml.ListRunner.price_hold(priced, p)
    if not r:
        return ""
    pr = (p.get("payload") or {}).get("price")
    if r != ml.PRICE_CHANGES or not isinstance(pr, dict):
        return "the price could not be checked"
    kinds, head = pr.get("kinds"), pr.get("headline")
    if pr.get("refusals"):
        return "Xano would refuse the merge as it stands"
    if not isinstance(kinds, list) or not isinstance(head, list):
        return "the price check shows an alert and does not say how big the headline change is"
    if NEVER_KINDS & set(kinds):
        return "the price check shows an alert that is not a small headline change (" + ", ".join(sorted(NEVER_KINDS & set(kinds))) + ")"
    other = set(kinds) - ALLOWED_KINDS
    if other:
        return "the price check shows a change couples would notice besides the headline price (" + ", ".join(sorted(other)) + ")"
    if not head:
        return "the price check shows an alert but no headline numbers"     # QA 11-29 fix 1: an empty list must never pass
    lim = config.merge_auto_max_price_pct()
    for h in head:
        try:
            ok = h is not None and abs(float(h)) < lim          # NaN compares false: held (M4)
        except (TypeError, ValueError):
            ok = False
        if not ok:
            return f"the headline price changes by {lim:g}% or more for couples (or from nothing)"
    return ""


def hold(priced: str, p: dict) -> str:
    """'' = eligible for an automatic merge; else the plain reason it stays a card for a person."""
    import merge_lists as ml
    pl = p.get("payload") or {}
    if p.get("kind") != "merge" or p.get("status") != "pending":
        return "the card is not an open merge card"
    if pl.get("origin") != "suggested":
        return "it was not found by the bot's own scan"
    if not pl.get("snapshots"):
        return "the card has no records to check"
    import dedupe
    r = dedupe.strict_identity(list((pl.get("snapshots") or {}).values()))
    if r:                                          # owner QA 2026-12-13 (M1)
        return r
    r = price_ok(priced, p)
    if r:
        return r
    return pdf_clean(pl)


class AutoMerger:
    def __init__(self, it, clock=None):
        self.it = it
        self.clock = clock or (lambda: datetime.now(timezone.utc))

    # -- state: every write goes through _update, under ONE lock -------------------------------------------------------
    def today(self) -> dict:
        """A fresh copy of today's record, read from the store each time (never a copy held from earlier)."""
        import copy
        day = self.clock().strftime("%Y-%m-%d")
        st = self.it.store.meta(DAY_KEY)
        if not isinstance(st, dict) or st.get("day") != day:
            return {"day": day, "items": [], "held": [], "msgs": []}
        st = copy.deepcopy(st)
        st.setdefault("items", [])
        st.setdefault("held", [])
        st.setdefault("msgs", [])
        return st

    def cap(self) -> int:
        """The daily limit this pass works to (the sweep overrides it; the nightly pass reads MERGE_AUTO_DAILY_CAP)."""
        return config.merge_auto_daily_cap()

    def _update(self, fn):
        """read -> change -> write of the day record, atomically (the cap can never be passed, whoever else is writing)."""
        with _DAY_LOCK:
            st = self.today()
            out = fn(st)
            self.it.store.set_meta(DAY_KEY, st)
            return out

    def _claim(self, pid: str, survivor, losers, cap: int) -> str:
        """'' = this card now counts against today's cap (the count is re-read HERE, just before the click); else why not."""
        def f(st):
            if any(i["id"] == pid for i in st["items"]):
                return "it was already counted today"
            if len(st["items"]) >= cap:
                st["held"].append({"id": pid, "why": f"today's cap of {cap} automatic merges is used up"})
                return "cap"
            st["items"].append({"id": pid, "survivor": survivor, "losers": list(losers or [])})
            return ""
        return self._update(f)

    def _unclaim(self, pid: str, why: str) -> None:
        def f(st):
            st["items"] = [i for i in st["items"] if i["id"] != pid]
            st["held"].append({"id": pid, "why": why})
        self._update(f)

    def _hold(self, pid: str, why: str) -> None:
        self._update(lambda st: st["held"].append({"id": pid, "why": why}))

    def ready(self) -> str:
        """'' = may run; else why not."""
        if not config.merge_auto():
            return "off"
        if not (config.merge_queue() and config.merge_queue_verify()):
            return "needs MERGE_QUEUE and MERGE_QUEUE_VERIFY"
        return ""

    # -- one pass over the cards the scheduled scan just posted ----------------------------------------------------------
    def run(self, pids: list[str], chan: str, thread: str | None = None) -> str:
        why = self.ready()
        if why:
            return f"auto:{why}"
        cap = self.cap()
        done, held = 0, 0
        for pid in pids:
            if len(self.today()["items"]) >= cap:
                self._hold(pid, f"today's cap of {cap} automatic merges is used up")
                continue
            if self.it.store.meta("merge_queue_paused"):
                self._hold(pid, "the merge queue is paused")
                continue
            p = self.it.store.get(pid)
            if not p:
                continue
            out = self._one(p, chan, thread, cap)
            if out.startswith("held"):
                held += 1
            else:
                done += 1
        self.summary(chan, thread)
        return f"auto:{done} applied or queued, {held} left for a person"

    def _one(self, p: dict, chan: str, thread: str | None, cap: int) -> str:
        it = self.it
        pid = p["id"]
        it._mute.on = True                       # nobody is sent an ephemeral note for an automatic click
        it._capture.said = []
        claimed = False
        try:
            priced = it._price(pid, USER, chan, thread)
            p = it.store.get(pid) or p
            why = hold(priced, p)
            if why:
                self._hold(pid, why)
                return "held:" + why
            pl = p.get("payload") or {}
            c = self._claim(pid, pl.get("survivor"), pl.get("losers"), cap)       # re-reads the count under the lock; stored BEFORE the click
            if c:                                                                # (a restart after this never clicks it twice, and the cap counts it)
                return "held:" + c
            claimed = True
            out = it._approve(p, USER, chan, thread, "")
            if not str(out).startswith(("approved:", "queued")):      # refused by a gate (rules, PDF, price) or not checkable: a person decides
                self._unclaim(pid, f"the checks before the merge stopped it ({out})")
                return "held:" + str(out)
        except Exception:  # noqa: BLE001 - one bad card must not stop the pass; it stays a card for a person
            log.exception("auto-merge failed on %s", pid)
            if claimed:
                st = self.it.store.get(pid) or {}
                if st.get("status") == "pending":                        # nothing was sent: give the slot back
                    self._unclaim(pid, "an error before the merge, so it stays a card for a person")
            return "held:error"
        finally:
            it._mute.on = False
            it._capture.said = None
        return out

    def refresh(self) -> None:
        """Called every minute by the sweeper: redraws today's messages when a queued/merging item has settled. Touches message fields only."""
        if not config.merge_auto():
            return
        st = self.today()
        if st.get("msgs") and st.get("items"):
            self.summary(None, None)

    # -- the daily messages (one per PER_MESSAGE merges; every auto-merge has its own Undo) -----------------------------
    def summary(self, chan: str | None, thread: str | None = None) -> None:
        import plain_msgs as pm
        with _MSG_LOCK:
            st = self.today()
            items = st["items"]
            if not items and not st["held"]:
                return
            chunks = [items[k:k + PER_MESSAGE] for k in range(0, len(items), PER_MESSAGE)] or [[]]
            for idx, chunk in enumerate(chunks):
                lines = []
                for n, i in enumerate(chunk, idx * PER_MESSAGE + 1):
                    p = self.it.store.get(i["id"]) or {}
                    name = pm.venue_name(p, i.get("survivor") or "a pair")
                    link = pm.card_link(self.it.store.with_thread(p), name) if p else "(card not found)"
                    state = {"applied": "merged", "queued": "waiting in the queue", "applying": "merging now"}.get(
                        p.get("status"), "NOT merged, it is a card for a person" if p.get("status") in ("pending", "dry_run")
                        else "NOT merged (rejected by a person)" if p.get("status") == "rejected" else "NOT merged (it failed)" if p.get("status") == "failed"
                        else f"status: {p.get('status')}")
                    lines.append(f"{n}. {name} ({i.get('survivor')} with {', '.join(i.get('losers') or [])}): {state}. {link}")
                not_merged = sum(1 for i in items if (self.it.store.get(i["id"]) or {}).get("status") in ("pending", "dry_run", "failed", "rejected"))
                extra = f" ({not_merged} of them NOT merged, see below)" if not_merged else ""
                head = (f"*Automatic merges, {st['day']} (UTC): {len(items)}*{extra} (limit {self.cap()} a day). Each passed every rule, "
                        "a clean price check (or a headline price change under "
                        f"{config.merge_auto_max_price_pct():g}%) and a clean PDF check, and was checked before and after like any merge. Undo is on each"
                        f"{' merged pair' if not_merged else ''}.\n"
                        if idx == 0 else f"*Automatic merges, {st['day']} (UTC), continued*\n")
                text = head + "\n".join(lines)
                if idx == len(chunks) - 1 and st["held"]:
                    text += f"\n{len(st['held'])} other suggested pair{'s' if len(st['held']) != 1 else ''} stayed as cards for a person."
                blocks = [cards._section(text[:2900])]
                undo = [cards._btn(cards.ACTION_UNDO, i["id"], f"Undo {n}", confirm=cards.UNDO_CONFIRM)
                        for n, i in enumerate(chunk, idx * PER_MESSAGE + 1)
                        if (self.it.store.get(i["id"]) or {}).get("status") == "applied"]
                if undo:
                    blocks.append({"type": "actions", "elements": undo})
                self._draw(idx, text[:2900], blocks, chan or (st["msgs"][0].get("chan") if st["msgs"] else None), thread)

    mention_summary = True            # a sweep turns this off: its own summary message already carries the one mention

    def _post_notify(self, chan, text, blocks, thread):
        return self.it.slack.post_blocks(chan, text, blocks, thread_ts=thread, notify=True)

    def _draw(self, idx: int, text: str, blocks: list, chan: str | None, thread: str | None) -> None:
        msgs = self.today()["msgs"]
        cur = msgs[idx] if idx < len(msgs) else {}
        key = repr((text, blocks))
        if cur.get("last") == key:                   # nothing changed since the last post/update: no new Slack call
            return
        try:
            if cur.get("ts") and cur.get("chan"):
                self.it.slack.update_message(cur["chan"], cur["ts"], text, blocks)
                ts, ch = cur["ts"], cur["chan"]
            else:
                if not chan:
                    return
                if idx == 0 and self.mention_summary and config.notify_mention(chan):       # OPS_NOTIFY_USER: the summary's first post only, never an edit
                    res = self._post_notify(chan, text, blocks, thread)
                else:
                    res = self.it.slack.post_blocks(chan, text, blocks, thread_ts=thread)
                if not (isinstance(res, dict) and res.get("ts")):
                    return
                ts, ch = res["ts"], res.get("channel") or chan
        except Exception:  # noqa: BLE001 - the stored list is the record
            log.exception("auto-merge summary not posted")
            return

        def f(st):                                   # message fields ONLY: the count is never written from here
            while len(st["msgs"]) <= idx:
                st["msgs"].append({})
            st["msgs"][idx] = {"ts": ts, "chan": ch, "last": key}
        self._update(f)
