"""Duplicate sweep (owner 2026-12-13: "attack all potential duplicates now, merge the ones that are definitely duplicates, ask me if it can
merge the ones it's not sure about"). OFF unless DEDUPE_SWEEP=1: then "@Tulle Bot sweep duplicates" (approvers only) exists.

One sweep = the weekly scan over the WHOLE vendor list, every new group made into a card that is NOT posted, then each card is priced and PDF-checked
and sorted by the SAME rules the automatic merge uses (merge_auto.hold, plus the live-rule re-read it._rules; nothing copied or loosened):
  DEFINITE  passes every one. Merged through merge_auto.AutoMerger (the same checked queue as a click: before-check, merge, after-check, pause on a
            failed after-check, an Undo on each), up to the limit below. DEDUPE_SWEEP_MAX=0 (default) = DRY RUN: it lists what it would merge and
            merges nothing; every card is then put away again (post_failed) so the next scan can find the pair.
  UNSURE    anything else the scan rated a likely duplicate. Kept as open, unposted cards and listed in grouped messages: "Approve one" per pair,
            "Approve all N" per group (not for the price-move and identity groups), "Dismiss group". Nothing merges without a click.
  HELD      groups the scan itself held back (different names or places, cross-category, ...) have no card; they are only counted.
Limit: the day's automatic merges (MERGE_AUTO_DAILY_CAP, read from config) and DEDUPE_SWEEP_MAX (per UTC day, all sweeps together, claimed before
each click so two sweeps or a restart cannot pass it). Only a DEDUPE_SWEEP_MAX explicitly ABOVE the daily cap raises the day's limit.
Merging needs MERGE_AUTO=1, MERGE_QUEUE=1, MERGE_QUEUE_VERIFY on and DEDUPE_DRY_RUN=0; if any is missing the sweep is a dry run and says why."""
from __future__ import annotations

import logging
import re
import threading
import time
from collections import Counter
from datetime import datetime, timezone

import cards
import config
import merge_auto

log = logging.getLogger("slack_qa.dedupe_sweep")
USER = cards.AUTO_USER
RUN_KEY, DAY_KEY, REVIEWS_KEY, PIDS_KEY = "dedupe_sweep_run", "dedupe_sweep_day", "dedupe_sweep_reviews", "dedupe_sweep_pids"
COMMAND = re.compile(r"\bsweep\b.{0,20}\b(duplicates?|dupes?)\b", re.I)
STALE_S = 6 * 3600
PER_MESSAGE = 10
_LOCK = threading.RLock()
_ALL_RUNNING: set = set()
# group key -> (label, may offer "Approve all"). Price moves and identity: one at a time only (owner 2026-12-13).
GROUPS = {"price_moves": ("The price couples see would change by 10% or more (or in another way)", False),
          "price_unknown": ("The price could not be checked", True),
          "pdf": ("The PDF check is not clean", True),
          "identity": ("The names or addresses do not match closely enough for an automatic merge", False),
          "rules": ("The scan's rules failed on the live listings", True),
          "other": ("Other", True)}
HELD_WORDS = {"state": "different states", "distance": "too far apart", "place_id": "different Google Place IDs", "name": "different names",
              "office": "a shared office or building", "too_big": "too many listings in one group", "mixed_category": "different categories",
              "bad_ids": "bad vendor IDs", "not_all_match": "not every pair in the group matches", "hidden": "a hidden listing"}


def is_command(question: str) -> bool:
    return bool(COMMAND.search(re.sub(r"<[^>]+>", " ", question or "")))


def group_of(why: str) -> str:
    w = (why or "").lower()
    if "names are not the same" in w or "share neither" in w or "no records to compare" in w or "identity check" in w:
        return "identity"
    if "could not be checked" in w and "price" in w:
        return "price_unknown"
    if "price" in w or "xano would refuse" in w:
        return "price_moves"
    if "pdf" in w:
        return "pdf"
    if "scan's checks" in w or "listing" in w or "listings" in w or "no longer" in w or "re-read" in w:
        return "rules"
    return "other"


# ---- limits and the one-sweep-at-a-time claim ----------------------------------------------------------------------------------
def begin(store, sid: str) -> str:
    """'' = this sweep may run (the claim is stored); else why not. One at a time, stale after 6 h."""
    with _LOCK:
        cur = store.meta(RUN_KEY)
        if isinstance(cur, dict) and cur.get("status") == "running":
            age = time.time() - float(cur.get("t") or 0)
            if age < STALE_S:
                return "A sweep is already running (or was cut off by a restart less than 6 hours ago). Wait for it to finish."
        store.set_meta(RUN_KEY, {"id": sid, "status": "running", "t": time.time()})
        return ""


def end(store, sid: str, status: str = "done") -> None:
    with _LOCK:
        cur = store.meta(RUN_KEY)
        if isinstance(cur, dict) and cur.get("id") == sid:
            store.set_meta(RUN_KEY, dict(cur, status=status))


def sweep_claimed(store, day: str) -> int:
    d = store.meta(DAY_KEY)
    return int(d.get("claimed") or 0) if isinstance(d, dict) and d.get("day") == day else 0


def day_cap(sweep_max: int) -> int:
    """The day's limit this sweep works to: MERGE_AUTO_DAILY_CAP, unless DEDUPE_SWEEP_MAX is explicitly higher."""
    c = config.merge_auto_daily_cap()
    return sweep_max if sweep_max > c else c


def allowance(it, sweep_max: int, now=None) -> tuple[int, str]:
    """(how many merges this sweep may still make today, plain words saying which limit applies)."""
    am = merge_auto.AutoMerger(it, clock=now)
    day = am.clock().strftime("%Y-%m-%d")
    used, claimed, c = len(am.today()["items"]), sweep_claimed(it.store, day), config.merge_auto_daily_cap()
    cap = day_cap(sweep_max)
    by_day, by_sweep = max(0, cap - used), max(0, sweep_max - claimed)
    n = min(by_day, by_sweep)
    if sweep_max > c:
        why = f"DEDUPE_SWEEP_MAX={sweep_max} is above the daily limit of {c}, so it replaces it today ({used} automatic merges already today, {claimed} by sweeps)"
    elif by_day <= by_sweep:
        why = f"the daily limit of {c} (MERGE_AUTO_DAILY_CAP) applies: {used} automatic merges already today; DEDUPE_SWEEP_MAX={sweep_max}"
    else:
        why = f"DEDUPE_SWEEP_MAX={sweep_max} applies ({claimed} already by sweeps today); the daily limit is {c} with {used} used"
    return n, why


class SweepMerger(merge_auto.AutoMerger):
    """AutoMerger with the sweep's own limits: the day's limit may be raised by DEDUPE_SWEEP_MAX, and sweeps together never pass DEDUPE_SWEEP_MAX per day.
    Both counts are claimed under the one day lock BEFORE the click (a restart never clicks twice)."""

    def __init__(self, it, sweep_max: int, clock=None):
        super().__init__(it, clock=clock)
        self.sweep_max = sweep_max

    def cap(self) -> int:
        return day_cap(self.sweep_max)

    def _claim(self, pid, survivor, losers, cap):
        def f(st):
            if any(i["id"] == pid for i in st["items"]):
                return "it was already counted today"
            d = self.it.store.meta(DAY_KEY)
            d = dict(d) if isinstance(d, dict) and d.get("day") == st["day"] else {"day": st["day"], "claimed": 0}
            if len(st["items"]) >= cap or int(d.get("claimed") or 0) >= self.sweep_max:
                st["held"].append({"id": pid, "why": f"the sweep's limit of {self.sweep_max} merges a day (or the daily limit of {cap}) is used up"})
                return "cap"
            st["items"].append({"id": pid, "survivor": survivor, "losers": list(losers or [])})
            d["claimed"] = int(d.get("claimed") or 0) + 1
            self.it.store.set_meta(DAY_KEY, d)
            return ""
        return self._update(f)

    def _unclaim(self, pid, why):
        def f(st):
            if any(i["id"] == pid for i in st["items"]):
                d = self.it.store.meta(DAY_KEY)
                if isinstance(d, dict) and d.get("day") == st["day"]:
                    self.it.store.set_meta(DAY_KEY, dict(d, claimed=max(0, int(d.get("claimed") or 0) - 1)))
            st["items"] = [i for i in st["items"] if i["id"] != pid]
            st["held"].append({"id": pid, "why": why})
        self._update(f)


# ---- the sweep ------------------------------------------------------------------------------------------------------------------
def _void(store, pid: str, note: str) -> None:
    store.transition(pid, {"pending"}, "post_failed", "bot", result_text=note)          # never shown, never blocks a later scan


def merging_blocked(it, sweep_max: int) -> str:
    """'' = this sweep may merge; else the plain reason it is a dry run."""
    if sweep_max <= 0:
        return "DEDUPE_SWEEP_MAX is 0 (dry run by default)"
    if not config.merge_auto():
        return "MERGE_AUTO is off"
    why = merge_auto.AutoMerger(it).ready()
    if why:
        return why
    import interactions
    return interactions.list_unready()


def run(bot, it, chan: str, thread: str | None, user: str = "", now=None) -> str:
    """The whole sweep. Returns a short outcome code. Posts one summary (and, when not a dry run, the review list)."""
    import dedupe
    if not config.dedupe_sweep():
        return "sweep:off"
    store, slack = it.store, it.slack
    sid = f"sw{int(time.time())}"
    why = begin(store, sid)
    if why:
        slack.post_message(chan, why, thread_ts=thread)
        return "sweep:busy"
    try:
        return _run(bot, it, store, slack, sid, chan, thread, now)
    except Exception:  # noqa: BLE001 - the claim must never stay stuck
        log.exception("sweep failed")
        end(store, sid, "error")
        try:
            slack.post_message(chan, "The duplicate sweep stopped with an error. Nothing was merged after the error; look at the log.", thread_ts=thread)
        except Exception:  # noqa: BLE001
            pass
        return "sweep:error"
    finally:
        end(store, sid)


def _run(bot, it, store, slack, sid, chan, thread, now) -> str:
    import dedupe
    import plain_msgs as pm
    sweep_max = config.dedupe_sweep_max()
    block = merging_blocked(it, sweep_max)
    rows, truncated = bot.xano.rows(11)
    if truncated:
        slack.post_message(chan, "The vendor table read was cut short, so the sweep did not run.", thread_ts=thread)
        return "sweep:truncated"
    _, held = dedupe.find_groups_held(rows)
    held_by = Counter(h["reason"] for h in held)
    res = dedupe.scan(bot.xano, store, mode="weekly", max_cards=config.dedupe_sweep_scan_max(), max_pages=config.dedupe_max_pages(),
                      page_delay=config.dedupe_page_delay(), vendor_rows=rows)
    if res.get("busy"):
        slack.post_message(chan, "A duplicate scan is already running; try the sweep again when it finishes.", thread_ts=thread)
        return "sweep:scan-busy"
    props = res.get("proposals") or []
    definite, unsure = [], {k: [] for k in GROUPS}
    for p in props:
        pid = p["id"]
        why = ""
        it._mute.on = True
        it._capture.said = []
        try:
            priced = it._price(pid, USER, chan, thread)
            q = store.get(pid) or p
            why = merge_auto.hold(priced, q)
            if not why:
                why = it._rules(q.get("payload") or {}) or it._live_identity(q.get("payload") or {})
        except Exception as e:  # noqa: BLE001 - one bad pair is UNSURE, never DEFINITE
            log.exception("sweep: checking %s failed", pid)
            why = f"the checks on this pair did not finish ({type(e).__name__})"
        finally:
            it._mute.on = False
            it._capture.said = None
        if why:
            unsure[group_of(why)].append((pid, why))
        else:
            definite.append(pid)
    # -- merge the definite ones (or list them) ---------------------------------------------------------------------------------
    n_allow, limit_why = allowance(it, sweep_max, now) if not block else (0, "")
    merged_n = queued_over = stopped = 0
    would = [pm.venue_name(store.get(i)) for i in definite]
    over_limit = 0
    if not block:
        take, rest = definite[:n_allow], definite[n_allow:]
        for pid in rest:
            _void(store, pid, "sweep: over today's limit; the next sweep finds it again")
        over_limit = len(rest)
        with _LOCK:
            store.set_meta(PIDS_KEY, list(dict.fromkeys(list(store.meta(PIDS_KEY) or []) + take))[-500:])   # M3: a queued sweep item re-checks DEDUPE_SWEEP
        import interactions
        posted = [pid for pid in take if interactions.post_proposal(slack, store, chan, store.get(pid), thread_ts=thread).get("ok")]
        if posted:
            SweepMerger(it, sweep_max, clock=now).run(posted, chan, thread)
        statuses = Counter((store.get(i) or {}).get("status") for i in posted)
        merged_n = sum(statuses[s] for s in ("applied", "queued", "applying"))
        stopped = len(posted) - merged_n
    else:
        for pid in definite:
            _void(store, pid, "sweep dry run")
        for pid in [x for g in unsure.values() for x, _ in g]:
            _void(store, pid, "sweep dry run")
    # -- the review list for the unsure ones (not in a dry run) -----------------------------------------------------------------
    groups = {}
    if not block:
        for k, items in unsure.items():
            if items:
                groups[k] = {"label": GROUPS[k][0], "all": GROUPS[k][1], "pids": [pid for pid, _ in items]}
        with _LOCK:
            revs = store.meta(REVIEWS_KEY) or {}
            revs[sid] = {"groups": groups, "t": time.time()}
            for old in sorted(revs, key=lambda k: revs[k].get("t", 0))[:-5]:
                revs.pop(old)
            store.set_meta(REVIEWS_KEY, revs)
    n_unsure = sum(len(v) for v in unsure.values())
    text = summary_text(res, len(props), len(definite), merged_n, stopped, over_limit, unsure, held_by, block, limit_why, would, sweep_max)
    slack.post_message(chan, text, thread_ts=thread)
    if groups:
        post_review(it, chan, thread, sid, groups)
    log.info("sweep %s: %s groups, %s definite, %s unsure, %s held", sid, len(props), len(definite), n_unsure, sum(held_by.values()))
    return f"sweep:{'dry' if block else 'live'}:{len(definite)}:{n_unsure}"


def summary_text(res, n_cards, n_def, merged, stopped, over, unsure, held_by, block, limit_why, would, sweep_max) -> str:
    n_unsure = sum(len(v) for v in unsure.values())
    head = f"*Duplicate sweep: {n_cards} possible duplicate pairs checked* ({res.get('groups', 0)} groups in the whole list)."
    if block:
        lines = [head, f":mag: *DRY RUN: nothing was merged* ({block}). Set DEDUPE_SWEEP_MAX above 0 and run the sweep again to merge.",
                 f"*Would merge now: {n_def}* (every rule the automatic merge needs passed)."]
        if would:
            lines.append("; ".join(cards.esc(w) for w in would[:25]) + (f"; and {len(would) - 25} more" if len(would) > 25 else ""))
    else:
        lines = [head, f"*Merged: {merged}* of {n_def} that passed every rule. Limit: {limit_why}."]
        if over:
            lines.append(f"{over} more passed but are over today's limit; the next sweep finds them again.")
        if stopped:
            lines.append(f"{stopped} passed but were stopped at the merge step; their cards are in this thread for a person.")
    if n_unsure:
        lines.append(f"*Waiting for a person: {n_unsure}*" + ("" if block else " (the review list is below; nothing in it merges without a click)") + ":")
        for k, items in unsure.items():
            if items:
                lines.append(f"• {len(items)}: {GROUPS[k][0]}")
    else:
        lines.append("*Waiting for a person: 0*.")
    nh = sum(held_by.values())
    lines.append(f"*Held back by the scan with no card: {nh}*" + (" (" + ", ".join(f"{n} {HELD_WORDS.get(r, r)}" for r, n in held_by.most_common()) + "). Name them to merge: `merge V1 and V2`." if nh else "."))
    return "\n".join(lines)


def post_review(it, chan, thread, sid: str, groups: dict) -> None:
    """Grouped review messages: per group, pages of PER_MESSAGE pairs, each with its own Approve button; the group's first page also has Approve all
    (only where allowed, with a confirm that shows the count and the reason) and Dismiss group."""
    import plain_msgs as pm
    store = it.store
    for key, g in groups.items():
        pids = g["pids"]
        for page in range(0, len(pids), PER_MESSAGE):
            chunk = pids[page:page + PER_MESSAGE]
            lines, btns = [], []
            for n, pid in enumerate(chunk, page + 1):
                p = store.get(pid) or {}
                pl = p.get("payload") or {}
                price = (pl.get("price") or {}).get("headline")
                extra = f" (headline price change {', '.join(f'{h:+.0f}%' for h in price if isinstance(h, (int, float)))})" if price else ""
                lines.append(f"{n}. {cards.esc(pm.venue_name(p))} ({pl.get('survivor')} with {', '.join(pl.get('losers') or [])}){extra}")
                btns.append(cards._btn(cards.ACTION_SWEEP_ONE, pid, f"Approve {n}"))
            head = f"*Review: {g['label']}* ({len(pids)} pair{'s' if len(pids) != 1 else ''})\n" if page == 0 else f"*{g['label']}, continued*\n"
            blocks = [cards._section((head + "\n".join(lines))[:2900]), {"type": "actions", "elements": btns}]
            if page == 0:
                extra_btns = []
                if g["all"]:
                    extra_btns.append(cards._btn(cards.ACTION_SWEEP_ALL, f"{sid}|{key}", f"Approve all {len(pids)}", "primary", confirm={
                        "title": {"type": "plain_text", "text": f"Merge all {len(pids)}?"[:100]},
                        "text": {"type": "plain_text", "text": (f"Queue {len(pids)} merges. Reason they are here: {g['label']}. Each pair is re-checked against the live "
                                                                 "listings and goes through the same before and after checks; a pair that changed is skipped and reported.")[:300]},
                        "confirm": {"type": "plain_text", "text": f"Merge {len(pids)}"}, "deny": {"type": "plain_text", "text": "Not yet"}}))
                extra_btns.append(cards._btn(cards.ACTION_SWEEP_DISMISS, f"{sid}|{key}", "Dismiss group", confirm={
                    "title": {"type": "plain_text", "text": "Dismiss this group?"},
                    "text": {"type": "plain_text", "text": f"Marks all {len(pids)} as rejected (not duplicates, or not now). Nothing is merged."},
                    "confirm": {"type": "plain_text", "text": "Dismiss"}, "deny": {"type": "plain_text", "text": "Cancel"}}))
                blocks.append({"type": "actions", "elements": extra_btns})
            it.slack.post_blocks(chan, f"Duplicate review: {g['label']}", blocks, thread_ts=thread)


# ---- the clicks -----------------------------------------------------------------------------------------------------------------
WATCH = ("Name", "Address", "Place_ID", "State", "Validated_Data", "merged_into")


def changed_since(it, pl: dict) -> str:
    """'' = the live rows still match the card's records; else what changed (such a pair is skipped, never merged)."""
    import xano_search
    snaps = pl.get("snapshots") or {}
    vids = [str(v) for v in [pl.get("survivor")] + list(pl.get("losers") or []) if v]
    try:
        live = {str(r.get("Vendor_ID")): r for r in xano_search.search(it.xano, 11, "Vendor_ID", vids)}
    except Exception as e:  # noqa: BLE001
        return f"the live listings could not be read ({type(e).__name__})"
    for v in vids:
        if v not in live:
            return f"{v} is not in the listings any more"
        for f in WATCH:
            if str(snaps.get(v, {}).get(f) or "").strip() != str(live[v].get(f) or "").strip():
                return f"{v} changed since the sweep ({f})"
    return ""


def _one(it, p: dict, user, chan, thread) -> tuple[str, str]:
    """('merged'|'skipped', why). The same per-pair path as any click: live check first, then Interactions._approve (rules, PDF gate, price gate, queue)."""
    if p.get("status") != "pending":
        return "skipped", f"it is already {p.get('status')}"
    why = changed_since(it, p.get("payload") or {})
    if why:
        return "skipped", why
    out = str(it._approve(p, user, chan, thread, ""))
    return ("merged", out) if out.startswith(("approved:", "queued")) else ("skipped", out)


def _find(it, sid: str, key: str):
    return ((it.store.meta(REVIEWS_KEY) or {}).get(sid) or {}).get("groups", {}).get(key)


def handle(it, aid, value, flag_n, user, chan, msg_ts, thread) -> str:
    import interactions
    if not config.dedupe_sweep():
        it._ephemeral(chan, user, "The duplicate sweep is switched off.", thread)
        return "sweep:off"
    why = interactions.list_unready()
    if why:
        it._ephemeral(chan, user, why.replace("Merge lists need", "The review list needs").replace("a list would not move anything", "approving would not move anything"), thread)
        return "sweep:not-ready"
    if aid == cards.ACTION_SWEEP_ONE:
        p = it.store.get(value)
        revs = it.store.meta(REVIEWS_KEY) or {}
        if not p or not any(value in g["pids"] for r in revs.values() for g in r["groups"].values()):
            it._ephemeral(chan, user, "That pair is not in a review list any more.", thread)
            return "sweep:missing"
        st, why = _one(it, p, user, chan, thread)
        if st == "skipped":
            it._ephemeral(chan, user, f"Not merged: {why}", thread)
        return f"sweep:one:{st}"
    g = _find(it, value, flag_n)
    if g is None:
        it._ephemeral(chan, user, "That review list is from an earlier sweep. Use Approve on single pairs, or run the sweep again.", thread)
        return "sweep:missing"
    if aid == cards.ACTION_SWEEP_DISMISS:
        n = 0
        for pid in g["pids"]:
            p = it.store.get(pid)
            if p and p.get("status") == "pending":
                it._mute.on = True
                try:
                    n += it._reject(p, user, chan, thread) == "rejected"
                finally:
                    it._mute.on = False
        it._ephemeral(chan, user, f"Dismissed {n} pair{'s' if n != 1 else ''}. Nothing was merged.", thread)
        return f"sweep:dismissed:{n}"
    if not g["all"]:                                           # price-move and identity groups: one at a time only
        it._ephemeral(chan, user, "This group can only be approved one pair at a time.", thread)
        return "sweep:all-refused"
    token = (value, flag_n)
    with _LOCK:
        if token in _ALL_RUNNING:
            it._ephemeral(chan, user, "That group is already being merged.", thread)
            return "sweep:all-busy"
        _ALL_RUNNING.add(token)
    done, skipped, left = 0, Counter(), 0
    try:
        for i, pid in enumerate(g["pids"]):
            if it.store.meta("merge_queue_paused"):
                left = sum(1 for x in g["pids"][i:] if (it.store.get(x) or {}).get("status") == "pending")
                break
            p = it.store.get(pid)
            if not p:
                continue
            it._mute.on = True
            it._capture.said = []
            try:
                st, why = _one(it, p, user, chan, thread)
            finally:
                it._mute.on = False
                it._capture.said = None
            if st == "merged":
                done += 1
            elif "already" not in why:
                skipped[why[:80]] += 1
    finally:
        with _LOCK:
            _ALL_RUNNING.discard(token)
    text = f"*{g['label']}*: {done} queued or merged by <@{user}>, {sum(skipped.values())} skipped"
    if skipped:
        text += " (" + "; ".join(f"{n} x {w}" for w, n in skipped.most_common(5)) + ")"
    if left:
        text += f". The merge queue paused, so {left} were left untouched (still waiting for a person)"
    it.slack.post_message(chan, text + ".", thread_ts=thread)
    return f"sweep:all:{done}:{sum(skipped.values())}:{left}"


# ---- the command ----------------------------------------------------------------------------------------------------------------
def command(bot, question: str, ev: dict) -> str | None:
    """None = not this command, or the sweep is off (then the command does not exist). Approvers only."""
    if not config.dedupe_sweep() or not is_command(question):
        return None
    channel, reply_ts = ev["channel"], ev.get("thread_ts") or ev.get("ts")
    if ev.get("user") not in config.approvers():
        bot.post(channel, "Only approvers can start a duplicate sweep.", reply_ts, footer=False)
        return "sweep:denied"
    out_chan = config.dedupe_channel()
    start = getattr(bot, "sweep_start", None)
    if not out_chan or start is None:
        bot.post(channel, "The duplicate sweep isn't wired up here yet (DEDUPE_CHANNEL or the sweep hook is missing).", reply_ts, footer=False)
        return "sweep:no-channel"
    dry = merging_blocked_hint()
    bot.post(channel, f"Starting a duplicate sweep of the whole vendor list; the summary lands in <#{out_chan}>."
             + (" It will be a dry run (nothing merged)." if dry else ""), reply_ts, footer=False)
    start(out_chan, None, ev.get("user") or "")
    return "sweep:started"


def merging_blocked_hint() -> bool:
    return config.dedupe_sweep_max() <= 0 or not config.merge_auto() or config.merge_dry_run()
