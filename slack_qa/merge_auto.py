"""Auto-merge of the bot's own scan pairs (owner 2026-11-29: "autonomy must increase"). OFF unless MERGE_AUTO=1.

A pair is applied WITHOUT a click only when ALL of these hold; anything else stays an ordinary card for a person:
  * it was found by the bot's scheduled scan (payload origin "suggested"), never a pair someone named;
  * every strict rule passes: the scan's rules again on rows read live (Interactions._rules, run inside the same gate), no gold-chip
    refusal, no unanswered "Needs your OK";
  * the price check is exactly "ok": status ok, no alert, not "can't compute", not transient (ListRunner.price_hold, the same function
    merge lists use);
  * the PDF check is clean: status ok, no duplicate/flag to decide, no pair it "couldn't tell", nothing "not fully checked";
  * today's auto-merges are under MERGE_AUTO_DAILY_CAP (default 10, UTC day).
It then goes through Interactions._approve: the SAME checked queue as a click, so the live rules, the PDF gate, the price gate, the
before-check, the merge and the after-check all run. A failed before-check leaves the card for a person; an after-check failure PAUSES
the queue exactly as for a click. The bot posts ONE message per day listing every auto-merge with its card link and an Undo button.
Needs MERGE_QUEUE=1 and MERGE_QUEUE_VERIFY on (never an unchecked path)."""
from __future__ import annotations

import logging
from datetime import datetime, timezone

import cards
import config

log = logging.getLogger("slack_qa.merge_auto")
DAY_KEY = "merge_auto_day"          # store meta: {"day": "YYYY-MM-DD", "items": [{id, survivor, losers}], "ts": summary message ts, "chan": ...}
USER = "tulle-bot-auto"             # who "approved" it (shown on the card as an automatic approval)


def pdf_clean(pl: dict) -> str:
    """'' = the PDF check is clean; else why not. Clean = it ran (status ok), nothing for a person to decide, and every part was checked."""
    c = pl.get("pdf_check")
    if not isinstance(c, dict) or c.get("status") != "ok":
        return "the PDF check did not run or did not finish"
    if c.get("flags"):
        return "the PDF check found possible duplicate PDFs for a person to decide"
    if int(c.get("cant") or 0) > 0:
        return "the PDF check could not tell some pairs apart"
    if any(c.get(k, "none") not in ("checked", "none") for k in ("files", "text", "prices")):
        return "the PDF check was not complete (some files, text or prices were not read)"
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
    r = ml.ListRunner.price_hold(priced, p)
    if r:
        return {ml.PRICE_CHANGES: "the price check shows an alert", ml.PRICE_UNKNOWN: "the price could not be checked"}[r]
    return pdf_clean(pl)


class AutoMerger:
    def __init__(self, it, clock=None):
        self.it = it
        self.clock = clock or (lambda: datetime.now(timezone.utc))

    # -- state ---------------------------------------------------------------------------------------------------
    def today(self) -> dict:
        day = self.clock().strftime("%Y-%m-%d")
        st = self.it.store.meta(DAY_KEY)
        if not isinstance(st, dict) or st.get("day") != day:
            st = {"day": day, "items": [], "held": []}
        return st

    def ready(self) -> str:
        """'' = may run; else why not."""
        if not config.merge_auto():
            return "off"
        if not (config.merge_queue() and config.merge_queue_verify()):
            return "needs MERGE_QUEUE and MERGE_QUEUE_VERIFY"
        return ""

    # -- one pass over the cards a scan just posted ----------------------------------------------------------------
    def run(self, pids: list[str], chan: str, thread: str | None = None) -> str:
        why = self.ready()
        if why:
            return f"auto:{why}"
        st = self.today()
        cap = config.merge_auto_daily_cap()
        done, held = 0, 0
        for pid in pids:
            if len(st["items"]) >= cap:
                st["held"].append({"id": pid, "why": f"today's cap of {cap} automatic merges is used up"})
                continue
            if self.it.store.meta("merge_queue_paused"):
                st["held"].append({"id": pid, "why": "the merge queue is paused"})
                continue
            p = self.it.store.get(pid)
            if not p:
                continue
            out = self._one(p, st, chan, thread)
            if out.startswith("held"):
                held += 1
            else:
                done += 1
        self.it.store.set_meta(DAY_KEY, st)
        self.summary(st, chan, thread)
        return f"auto:{done} applied or queued, {held} left for a person"

    def _one(self, p: dict, st: dict, chan: str, thread: str | None) -> str:
        it = self.it
        pid = p["id"]
        it._mute.on = True                       # nobody is sent an ephemeral note for an automatic click
        it._capture.said = []
        try:
            priced = it._price(pid, USER, chan, thread)
            p = it.store.get(pid) or p
            why = hold(priced, p)
            if why:
                st["held"].append({"id": pid, "why": why})
                return "held:" + why
            st["items"].append({"id": pid, "survivor": (p.get("payload") or {}).get("survivor"),
                                "losers": list((p.get("payload") or {}).get("losers") or [])})
            it.store.set_meta(DAY_KEY, st)       # stored BEFORE the click: a restart after this never clicks it twice, and the cap counts it
            out = it._approve(p, USER, chan, thread, "")
            if not str(out).startswith(("approved:", "queued")):      # refused by a gate (rules, PDF, price) or not checkable: a person decides
                st["items"] = [i for i in st["items"] if i["id"] != pid]
                st["held"].append({"id": pid, "why": f"the checks before the merge stopped it ({out})"})
                return "held:" + str(out)
        except Exception:  # noqa: BLE001 - one bad card must not stop the pass; it stays a card for a person
            log.exception("auto-merge failed on %s", pid)
            return "held:error"
        finally:
            it._mute.on = False
            it._capture.said = None
        return out

    def refresh(self) -> None:
        """Called every minute by the sweeper: updates today's message when a queued/merging item has settled."""
        if not config.merge_auto():
            return
        st = self.today()
        if st.get("ts") and st.get("items"):
            self.summary(st, st.get("chan"), None)
            self.it.store.set_meta(DAY_KEY, st)

    # -- the one daily message -------------------------------------------------------------------------------------
    def summary(self, st: dict, chan: str, thread: str | None = None) -> None:
        import plain_msgs as pm
        items = st.get("items") or []
        if not items and not st.get("held"):
            return
        blocks, lines = [], []
        for n, i in enumerate(items, 1):
            p = self.it.store.get(i["id"]) or {}
            name = pm.venue_name(p, i.get("survivor") or "a pair")
            link = pm.card_link(self.it.store.with_thread(p), name) if p else "(card not found)"
            state = {"applied": "merged", "queued": "waiting in the queue", "applying": "merging now"}.get(p.get("status"), f"status: {p.get('status')}")
            lines.append(f"{n}. {name} ({i.get('survivor')} with {', '.join(i.get('losers') or [])}): {state}. {link}")
        text = (f"*Automatic merges, {st['day']} (UTC): {len(items)}* (limit {config.merge_auto_daily_cap()} a day). Each passed every rule, "
                "a clean price check and a clean PDF check, and was checked before and after like any merge. Undo is on each.\n" + "\n".join(lines))
        if st.get("held"):
            text += f"\n{len(st['held'])} other suggested pair{'s' if len(st['held']) != 1 else ''} stayed as cards for a person."
        blocks.append(cards._section(text[:2900]))
        undo = [cards._btn(cards.ACTION_UNDO, i["id"], f"Undo {n}", confirm=cards.UNDO_CONFIRM)
                for n, i in enumerate(items[:5], 1)
                if (self.it.store.get(i["id"]) or {}).get("status") == "applied"]
        if undo:
            blocks.append({"type": "actions", "elements": undo})
        if st.get("last") == text:                  # nothing changed since the last post/update: no new Slack call
            return
        st["last"] = text
        try:
            if st.get("ts") and st.get("chan"):
                self.it.slack.update_message(st["chan"], st["ts"], text[:2900], blocks)
            else:
                res = self.it.slack.post_blocks(chan, text[:2900], blocks, thread_ts=thread)
                if isinstance(res, dict) and res.get("ts"):
                    st["ts"], st["chan"] = res["ts"], res.get("channel") or chan
                    self.it.store.set_meta(DAY_KEY, st)
        except Exception:  # noqa: BLE001 - the stored list is the record
            log.exception("auto-merge summary not posted")
