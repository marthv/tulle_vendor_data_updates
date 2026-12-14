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
PER_MESSAGE = 10               # pairs per message (and its buttons)
MAX_MESSAGES = 5               # per group per sweep (owner 2026-12-13, F7): 50 pairs; the rest wait for the next sweep
MESSAGE_CHARS = 2700           # one Slack section holds 3000
EXPIRE_S = 7 * 86400           # a review list older than this is gone; its unposted cards are put away
_now = time.time               # patched in tests
_sleep = time.sleep
_PEOPLE = 0                    # clicks being handled right now; the sweep's checks wait for them (F6)
_PLOCK = threading.Lock()      # its own small lock: counting a click never waits for the sweep's (L3)
_LOCK = threading.RLock()
_ALL_RUNNING: set = set()
# group key -> (label, may a pair in it ever be approved all at once). Which pairs actually may is decided from what each pair PASSED (pair_info), never from
# the words of the reason (F3): a pair that did not pass the strict identity rule, or has no known price move under the limit, or whose checks did not
# finish, is in a "<group>_one" group: Approve one only.
GROUPS = {"price_moves": ("The price couples see would change by 10% or more (or in another way)", False),
          "price_unknown": ("The price could not be checked", False),
          "pdf": ("The PDF check is not clean", True),
          "identity": ("The names or addresses do not match closely enough for an automatic merge", False),
          "rules": ("The scan's rules failed on the live listings", True),
          "other": ("Other", True)}
NOT_SHOWN_NOTE = "\n      _Not shown in full, so no Approve button for this pair._"
ONE_AT_A_TIME = " (each one needs a person to look: Approve one only)"


def label_of(key: str) -> str:
    return GROUPS[key.removesuffix("_one")][0] + (ONE_AT_A_TIME if key.endswith("_one") else "")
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
            age = _now() - float(cur.get("t") or 0)
            if age < STALE_S:
                return "A sweep is already running (or was cut off by a restart less than 6 hours ago). Wait for it to finish."
        store.set_meta(RUN_KEY, {"id": sid, "status": "running", "t": _now()})
        return ""


def touch(store, sid: str) -> None:
    """Refresh the 'sweep running' claim while the sweep works, so a long sweep is never taken for a stale one and doubled (F6)."""
    with _LOCK:
        cur = store.meta(RUN_KEY)
        if isinstance(cur, dict) and cur.get("id") == sid and cur.get("status") == "running":
            store.set_meta(RUN_KEY, dict(cur, t=_now()))


def end(store, sid: str, status: str = "done") -> None:
    """Only a sweep still 'running' is closed: an 'error' status is never overwritten by the normal exit (F5)."""
    with _LOCK:
        cur = store.meta(RUN_KEY)
        if isinstance(cur, dict) and cur.get("id") == sid and cur.get("status") == "running":
            store.set_meta(RUN_KEY, dict(cur, status=status))


# ---- yielding to people (F6) ----------------------------------------------------------------------------------------------------
class person_click:
    """Wrap a person's button click: while any is being handled, the sweep's checks wait (a person's price check or Approve goes first)."""
    def __enter__(self):
        global _PEOPLE
        with _PLOCK:
            _PEOPLE += 1

    def __exit__(self, *a):
        global _PEOPLE
        with _PLOCK:
            _PEOPLE = max(0, _PEOPLE - 1)


def wait_for_people(max_s: float = 300.0) -> float:
    """Block the sweep while a person's click is being handled, up to max_s. Returns the seconds waited."""
    waited = 0.0
    while _PEOPLE > 0 and waited < max_s:
        _sleep(0.5)
        waited += 0.5
    return waited


# ---- review lists: keep, expire, put away (F5) ------------------------------------------------------------------------------------
def put_away(store, pids, note: str) -> int:
    """Unposted open cards of a sweep are put away (post_failed) so the pairs can be suggested again. Posted cards (they have a message) are left alone.
    One store write for the whole batch; never called while holding the sweep lock (L3)."""
    pids = [x for x in (pids or []) if x]
    if hasattr(store, "void_unposted"):
        return store.void_unposted(pids, note)
    n = 0
    for pid in pids:
        p = store.get(pid)
        if p and p.get("status") == "pending" and not p.get("ts"):
            _void(store, pid, note)
            n += 1
    return n


def save_review(store, sid: str, **fields) -> None:
    """Write (merge into) this sweep's review entry NOW, so a restart mid-sweep still knows which cards it made. Entries past 5, or older than 7 days, expire:
    their unposted cards are put away (after the lock is let go)."""
    gone_cards = []
    with _LOCK:
        revs = dict(store.meta(REVIEWS_KEY) or {})
        revs[sid] = dict(revs.get(sid) or {"groups": {}, "created": [], "posted": False, "t": _now()}, **fields)
        gone = [k for k in revs if k != sid and _now() - float(revs[k].get("t") or 0) > EXPIRE_S]
        gone += [k for k in sorted(revs, key=lambda k: revs[k].get("t", 0))[:-5] if k not in gone and k != sid]
        for k in gone:
            gone_cards += revs.pop(k).get("created") or []
        store.set_meta(REVIEWS_KEY, revs)
    put_away(store, gone_cards, "sweep: its review list expired; the pair can be suggested again")


def startup(store) -> int:
    """At start-up, whatever DEDUPE_SWEEP says (L2). Switch ON: a sweep a restart cut off is closed ('interrupted'); lists never fully posted, lists of a run left
    'running' or 'error', and lists past their time are dropped and their unposted cards put away. Switch OFF: every list is closed and every unposted sweep card
    put away (their buttons would only answer 'switched off'). Returns the number of cards put away."""
    cards_away, why = [], "sweep: cut off or expired; the pair can be suggested again"
    with _LOCK:
        cur = store.meta(RUN_KEY)
        revs = dict(store.meta(REVIEWS_KEY) or {})
        off = not config.dedupe_sweep()
        bad = cur.get("id") if isinstance(cur, dict) and cur.get("status") in ("running", "error") else None
        cut = cur.get("id") if isinstance(cur, dict) and cur.get("status") == "running" else None
        if isinstance(cur, dict) and cur.get("status") == "running":
            store.set_meta(RUN_KEY, dict(cur, status="interrupted"))
        for k in list(revs):
            e = revs[k]
            keep = (config.sweep_resume() and not off and k == cut and not e.get("posted") and e.get("created")      # SWEEP_RESUME: the next sweep adopts these
                    and _now() - float(e.get("t") or 0) <= 3600.0 * config.sweep_resume_max_age_h())
            if keep:
                continue
            if off or k == bad or not e.get("posted") or _now() - float(e.get("t") or 0) > EXPIRE_S:
                cards_away += revs.pop(k).get("created") or []
        if len(revs) != len(store.meta(REVIEWS_KEY) or {}):
            store.set_meta(REVIEWS_KEY, revs)
    return put_away(store, cards_away, why)


def adopt_cut_off(store, sid: str, have: set) -> list:
    """SWEEP_RESUME: the still-pending, never-posted cards of review entries a restart cut off (not older than SWEEP_RESUME_MAX_AGE_H) are handed to this sweep,
    which checks them like its own; their old entries are closed. Everything else is left alone."""
    out, cutoff = [], _now() - 3600.0 * config.sweep_resume_max_age_h()
    with _LOCK:
        revs = dict(store.meta(REVIEWS_KEY) or {})
        for k in [k for k, e in revs.items() if k != sid and not e.get("posted") and float(e.get("t") or 0) >= cutoff]:
            for pid in revs[k].get("created") or []:
                q = store.get(pid)
                if q and q.get("status") == "pending" and not q.get("ts") and pid not in have and all(pid != x["id"] for x in out):
                    out.append(q)
            revs.pop(k)
        if len(revs) != len(store.meta(REVIEWS_KEY) or {}):
            store.set_meta(REVIEWS_KEY, revs)
    return out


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

    mention_summary = False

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


# ---- progress: heartbeat log lines and a few short messages to whoever started the sweep (2026-12-14) -----------------------------
# Why: a sweep reads reference tables, builds one card per group (a Drive/PDF check of up to 42 s each) and then prices every pair (a preview of 14-65 s
# each, one at a time), and said nothing until the very end. Nothing here merges anything or changes a rule; SWEEP_PROGRESS=0 / SWEEP_PROGRESS_DM=0 switch it off.
STAGE_WORDS = {"read": "reading the vendor list", "refs": "counting what refers to each vendor", "build": "building and PDF-checking one card per pair",
               "check": "price-checking each pair"}
EST_BUILD_S, EST_CHECK_S = 40.0, 45.0          # ESTIMATES used only before a step has a measurement: card build (PDF check up to 42 s), price preview (14-65 s, one at a time)


def _mins(sec: float) -> str:
    sec = max(0.0, float(sec))
    return f"{int(round(sec))} seconds" if sec < 90 else f"about {int(round(sec / 60))} minutes" if sec < 5400 else f"about {sec / 3600:.1f} hours"


class Progress:
    """Counts what the sweep has done, logs a heartbeat every SWEEP_LOG_EVERY items, and sends the requester a few short messages. Never raises."""

    def __init__(self, slack, user: str, sid: str, dm: bool = True, log_every: int | None = None, minutes: float | None = None, max_dm: int | None = None):
        self.slack, self.user, self.sid = slack, user or "", sid
        self.dm = bool(dm and user)
        self.every = log_every or config.sweep_log_every()
        self.gap = 60.0 * (minutes if minutes is not None else config.sweep_dm_minutes())
        self.max_dm = config.sweep_dm_max() if max_dm is None else max_dm
        self.t0 = _now()
        self.stage, self.done, self.total, self.stage_t0 = "", 0, 0, self.t0
        self.errors = self.cards_built = self.sent = 0
        self.last_dm = self.last_log = self.t0
        self.bucket = -1
        self.card_ids: list = []
        self.on_beat = None                      # set by the sweep: called with each heartbeat (refreshes the 'sweep running' claim)
        self.on_card = None                      # set by the sweep: called with the ids made so far (saved, so a restart can put them away)
        self.total_groups = 0

    # -- text -------------------------------------------------------------------------------------------------------------------
    def eta(self) -> str:
        """Plain words: how long this step has left, and an ESTIMATE for the one after it."""
        el = _now() - self.stage_t0
        left = max(0, self.total - self.done)
        if self.stage in ("build", "check") and self.done >= 3 and el > 0:
            per, how = el / self.done, "at the speed so far"
        else:
            per, how = (EST_BUILD_S if self.stage == "build" else EST_CHECK_S), "an estimate, not yet measured"
        now = left * per
        out = f"{_mins(now)} left in this step ({how})"
        if self.stage == "build":
            out += f"; then the price checks, roughly {_mins(max(self.total, 1) * EST_CHECK_S)} more (an estimate)"
        return out

    def line(self) -> str:
        if self.stage in ("build", "check"):
            return f"{STAGE_WORDS[self.stage]}: {self.done} of {self.total} done, {_mins(_now() - self.t0)} so far. {self.eta()}."
        return f"{STAGE_WORDS.get(self.stage, self.stage)}, {_mins(_now() - self.t0)} so far."

    # -- events -----------------------------------------------------------------------------------------------------------------
    def __call__(self, stage: str, done: int, total: int, pid=None) -> None:       # the scan's callback (dedupe.scan progress=)
        try:
            if stage == "card":
                self.cards_built += 1
                self.card_ids.append(pid)
                if self.on_card:
                    self.on_card(list(self.card_ids))
                return
            if stage == "error":
                self.errors += 1
                return
            self.tick(stage, done, total)
        except Exception:  # noqa: BLE001 - progress must never stop the sweep
            log.exception("sweep progress failed")

    def tick(self, stage: str, done: int, total: int) -> None:
        now = _now()
        if stage != self.stage:
            self.stage, self.stage_t0, self.bucket = stage, now, -1
            log.info("sweep %s: step '%s' starts (%s items) after %s", self.sid, stage, total, _mins(now - self.t0))
            self.last_log = now
        self.done, self.total = done, total
        if (done and done % self.every == 0) or now - self.last_log >= 120:
            self.last_log = now
            log.info("sweep %s: %s", self.sid, self.line())
            if self.on_beat:
                self.on_beat()
        if self.dm and self.sent < self.max_dm and stage in ("build", "check") and total:
            b = int(10 * done / total)
            if now - self.last_dm >= self.gap or (b > self.bucket >= 0 and now - self.last_dm >= 60):
                self.say(f"Duplicate sweep, {self.line()}")
            self.bucket = max(self.bucket, b) if self.bucket >= 0 else b

    def say(self, text: str) -> None:
        self.last_dm = _now()
        if not self.dm:
            return
        self.sent += 1
        try:
            self.slack.post_message(self.user, text)
        except Exception:  # noqa: BLE001
            log.warning("sweep progress message not sent")

    def start(self, in_list: int, groups: int | None) -> None:
        self.total_groups = groups or 0
        if groups is None:
            text = f"Duplicate sweep started. I could not count the groups first, so I have no estimate; I will tell you when it ends."
        elif groups == 0:
            text = f"Duplicate sweep started: nothing new to check ({in_list} groups in the whole list are already handled or held). Finishing now."
        else:
            est = groups * (EST_BUILD_S + EST_CHECK_S)
            text = (f"Duplicate sweep started: {groups} new groups to check ({in_list} in the whole list). Rough estimate, not measured yet: {_mins(est)} "
                    f"(about {int(EST_BUILD_S)} s to build and PDF-check each card, then about {int(EST_CHECK_S)} s to price-check each pair). "
                    f"I will message you about every {int(self.gap // 60)} minutes or each 10%, and again when it ends.")
        log.info("sweep %s: %s", self.sid, text)
        self.say(text)

    def finish(self, text: str) -> None:
        log.info("sweep %s: finished after %s: %s", self.sid, _mins(_now() - self.t0), text)
        self.say(f"Duplicate sweep finished after {_mins(_now() - self.t0)}. {text}")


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
    sid = f"sw{int(_now())}"
    why = begin(store, sid)
    if why:
        slack.post_message(chan, why, thread_ts=thread)
        return "sweep:busy"
    prog = None
    try:
        try:
            prog = Progress(slack, user, sid, dm=config.sweep_progress_dm()) if config.sweep_progress() else None
        except Exception:  # noqa: BLE001 - a bad setting must never leave the claim on: the sweep runs without progress messages
            log.exception("sweep %s: progress could not start (bad setting?); running without it", sid)
            prog = None
        return _run(bot, it, store, slack, sid, chan, thread, now, prog, user)
    except Exception:  # noqa: BLE001 - the claim must never stay stuck
        log.exception("sweep failed")
        end(store, sid, "error")
        try:                                   # L1: the pairs this sweep made must not stay blocked
            e = (store.meta(REVIEWS_KEY) or {}).get(sid) or {}
            put_away(store, e.get("created"), "sweep: stopped with an error; the pair can be suggested again")
        except Exception:  # noqa: BLE001
            log.exception("sweep clean-up after an error failed")
        try:
            slack.post_message(chan, "The duplicate sweep stopped with an error. Nothing was merged after the error; look at the log.", thread_ts=thread)
        except Exception:  # noqa: BLE001
            pass
        if prog:
            prog.finish("It stopped with an error, so it did not finish. Nothing was merged after the error; the log has the details. Run it again to retry.")
        elif user:
            try:
                slack.post_message(user, "The duplicate sweep stopped with an error, so it did not finish. Nothing was merged after the error; the log has the details. Run it again to retry.")
            except Exception:  # noqa: BLE001
                pass
        return "sweep:error"
    finally:
        end(store, sid)


def _run(bot, it, store, slack, sid, chan, thread, now, prog=None, user: str = "") -> str:
    import dedupe
    import plain_msgs as pm
    sweep_max = config.dedupe_sweep_max()
    block = merging_blocked(it, sweep_max)
    if prog:
        prog.tick("read", 0, 1)
    t_read = _now()
    rows, truncated = bot.xano.rows(11)
    log.info("sweep %s: read %s vendor rows in %.0f s%s", sid, len(rows or []), _now() - t_read, " (cut short)" if truncated else "")
    if truncated:
        slack.post_message(chan, "The vendor table read was cut short, so the sweep did not run.", thread_ts=thread)
        if prog:
            prog.finish("The vendor table read was cut short, so it did not run.")
        return "sweep:truncated"
    all_groups, held = dedupe.find_groups_held(rows)
    held_by = Counter(h["reason"] for h in held)
    max_id_before = store.meta("dedupe_max_id", 0)
    fresh_n = None
    if prog:
        try:                                                    # the same count the scan makes: groups without a card yet, up to the scan's limit
            byid = {r["id"]: r for r in rows}
            skip = store.handled_keys("merge")
            fresh_n = min(config.dedupe_sweep_scan_max(), sum(1 for g in all_groups if dedupe.group_key([str(byid[i].get("Vendor_ID")) for i in g["ids"]]) not in skip))
        except Exception:  # noqa: BLE001
            log.warning("sweep %s: could not count the new groups first", sid)
        log.info("sweep %s: %s groups in the list, %s without a card yet, %s held back", sid, len(all_groups), fresh_n, len(held))
        prog.start(len(all_groups), fresh_n)
        prog.on_beat = lambda: touch(store, sid)
        prog.on_card = lambda ids: save_review(store, sid, created=ids, t=_now())      # cards are known as they are made: a restart can put them away
    res = dedupe.scan(bot.xano, store, mode="weekly", max_cards=config.dedupe_sweep_scan_max(), max_pages=config.dedupe_max_pages(),
                      page_delay=config.dedupe_page_delay(), vendor_rows=rows, **({"progress": prog} if prog else {}))
    if res.get("busy"):
        slack.post_message(chan, "A duplicate scan is already running; try the sweep again when it finishes.", thread_ts=thread)
        if prog:
            prog.finish("A duplicate scan was already running, so this sweep did not start. Try again when it finishes.")
        return "sweep:scan-busy"
    if block:                                                   # a dry run must not move the nightly scan's marker (F5)
        store.set_meta("dedupe_max_id", max_id_before)
    props = res.get("proposals") or []
    if config.sweep_resume():                                   # SWEEP_RESUME: cards a cut-off sweep already built are checked now instead of being rebuilt
        adopted = adopt_cut_off(store, sid, {p["id"] for p in props})
        if adopted:
            log.info("sweep %s: adopted %s cards built by a sweep that was cut off", sid, len(adopted))
            props = props + adopted
    save_review(store, sid, created=[p["id"] for p in props], groups={}, posted=False, t=_now())     # known from here on, so a restart can put them away
    log.info("sweep %s: scan done, %s cards to check, %s groups in the list", sid, len(props), res.get("groups"))
    definite, unsure, infos = [], {}, {}
    pause = config.dedupe_sweep_pause()
    for n_done, p in enumerate(props):
        pid = p["id"]
        if prog:
            prog.tick("check", n_done, len(props))
        t_pair = _now()
        waited = wait_for_people()                              # a person's click goes first (F6)
        touch(store, sid)
        why, priced, crashed = "", "", False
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
            why, crashed = f"the checks on this pair did not finish ({type(e).__name__})", True
        finally:
            it._mute.on = False
            it._capture.said = None
        if why:
            info = pair_info(store.get(pid) or p, priced, crashed)
            infos[pid] = info
            unsure.setdefault(group_key(why, info), []).append((pid, why))
        else:
            definite.append(pid)
        if _now() - t_pair > 180:
            log.warning("sweep %s: pair %s took %.0f s to check (%.0f s of it waiting for people)", sid, pid, _now() - t_pair, waited)
        if pause > 0:
            _sleep(pause)
    if prog:
        prog.tick("check", len(props), len(props))
    # -- merge the definite ones (or list them) ---------------------------------------------------------------------------------
    n_allow, limit_why = allowance(it, sweep_max, now) if not block else (0, "")
    merged_n = stopped = 0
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
    # -- the review list for the unsure ones (not in a dry run): at most MAX_MESSAGES messages a group, the rest put away ---------
    groups, more_total = {}, 0
    if not block:
        for k, items in unsure.items():
            msgs, more = layout([pid for pid, _ in items], infos, store)
            if more:
                put_away(store, more, "sweep: more than the list holds; the next sweep finds it again")
                more_total += len(more)
            shown = [pid for m in msgs for pid in m["pids"]]
            if shown:
                groups[k] = {"label": label_of(k), "all": all(infos[x]["elig"] for x in shown) and not k.endswith("_one") and GROUPS[k][1],
                             "pids": shown, "more": len(more), "msgs": msgs, "pairs": {x: {kk: infos[x][kk] for kk in ("stamp", "pdf", "fp", "elig", "shown", "row")} for x in shown}}
        save_review(store, sid, groups=groups, t=_now())
    n_unsure = sum(len(v) for v in unsure.values())
    text = summary_text(res, len(props), len(definite), merged_n, stopped, over_limit, unsure, held_by, block, limit_why, would, sweep_max, more_total)
    if config.notify_mention(chan) and (props or definite or unsure):      # OPS_NOTIFY_USER: one mention; a sweep that found and did nothing stays quiet
        slack.post_message(chan, text, thread_ts=thread, notify=True)
    else:
        slack.post_message(chan, text, thread_ts=thread)
    post_errors = []
    if groups:
        post_errors = post_review(it, chan, thread, sid, groups)
        save_review(store, sid, posted=True)         # kept even when a post failed: the pairs stay saved for `sweep review`
        if post_errors:
            tell_post_failed(slack, user, chan, sid, post_errors)
    log.info("sweep %s: %s groups, %s definite, %s unsure, %s held", sid, len(props), len(definite), n_unsure, sum(held_by.values()))
    if prog:
        if not props and not n_unsure and not definite:
            prog.finish(f"Nothing found: no new possible duplicate pairs among {res.get('groups', 0)} groups in the whole list ({sum(held_by.values())} held back by the scan's rules).")
        else:
            prog.finish(f"{len(props)} pairs checked: {len(definite)} passed every rule" + (f" ({merged_n} merged)" if not block else " (dry run, nothing merged)")
                        + f", {n_unsure} waiting for a person. The summary is in the sweep's channel." + (f" {prog.errors} pair(s) could not be built and were skipped." if prog.errors else "") + (" The review list did NOT post fully: type `sweep review`." if post_errors else ""))
    return f"sweep:{'dry' if block else 'live'}:{len(definite)}:{n_unsure}"


def summary_text(res, n_cards, n_def, merged, stopped, over, unsure, held_by, block, limit_why, would, sweep_max, more=0) -> str:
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
        lines.append(f"*Waiting for a person: {n_unsure}*" + ("" if block else " (nothing in the review list merges without a click; if it does not appear below, type `sweep review`)") + ":")
        for k, items in unsure.items():
            if items:
                lines.append(f"• {len(items)}: {label_of(k)}")
        if more:
            lines.append(f"{more} of them did not fit the list (at most {MAX_MESSAGES * PER_MESSAGE} pairs per group); they wait: run the sweep again after you have gone through these.")
    else:
        lines.append("*Waiting for a person: 0*.")
    nh = sum(held_by.values())
    lines.append(f"*Held back by the scan with no card: {nh}*" + (" (" + ", ".join(f"{n} {HELD_WORDS.get(r, r)}" for r, n in held_by.most_common()) + "). Name them to merge: `merge V1 and V2`." if nh else "."))
    return "\n".join(lines)


# ---- what each pair PASSED, and what the row shows (F1, F3) -------------------------------------------------------------------------
def _num(h):
    try:
        return f"{float(h):+.0f}%"
    except (TypeError, ValueError):
        return "an unreadable number"


def price_note(p: dict, priced: str, crashed: bool) -> str:
    import merge_lists as ml
    pr = (p.get("payload") or {}).get("price")
    if crashed or not isinstance(pr, dict):
        return "could not be checked"
    r = ml.ListRunner.price_hold(priced, p)
    if r == ml.PRICE_UNKNOWN:
        return "could not be checked"
    if not r:
        return "no change for couples"
    head = pr.get("headline")
    out = "moves " + (", ".join(_num(h) for h in head) if isinstance(head, list) and head else "by an amount that was not stated")
    kinds = pr.get("kinds")
    if isinstance(kinds, list) and kinds:
        out += " (" + ", ".join(str(k) for k in kinds[:4]) + ")"
    if pr.get("refusals"):
        out += "; Xano would refuse the merge as it stands"
    return out


def _hide_labels(pl: dict) -> list[str]:
    import pdf_dupes
    out = []
    for f in pdf_dupes._chosen(pl):
        h = f.get("hide") if isinstance(f.get("hide"), dict) else {}
        out.append(f"{h.get('label') or f.get('hide_pdf_id') or 'a PDF'} ({f.get('type') or 'duplicate'})")
    return out


def pdf_note(pl: dict) -> str:
    c = pl.get("pdf_check")
    if not isinstance(c, dict) or c.get("status") != "ok":
        return "the check did not run or did not finish"
    flags = c.get("flags") or []
    bits = [f"{c.get('visible', 0)} visible"]
    bits.append("no likely duplicates" if not flags else f"{len(flags)} likely duplicate{'s' if len(flags) != 1 else ''}")
    hides = _hide_labels(pl)
    if hides:
        bits.append("the merge WILL HIDE: " + "; ".join(hides[:3]))
    elif flags:
        bits.append("none hidden (keep both)")
    if int(c.get("cant") or 0) > 0:
        bits.append(f"{c['cant']} pair(s) could not be told apart")
    if c.get("files") != "checked" or c.get("text") != "checked":
        bits.append("files or text not fully checked")
    return ", ".join(bits)


def pair_info(p: dict, priced: str, crashed: bool) -> dict:
    """What the pair PASSED (never read from the words of a reason) + the stamps of the answers it was judged on + the row a person will read.
    elig = strict identity passed AND a known price move under the limit AND checks finished AND no PDF is hidden by default."""
    import dedupe
    import pdf_dupes
    from proposals import short_fingerprint
    pl = p.get("payload") or {}
    snaps = pl.get("snapshots") or {}
    try:
        ident = dedupe.strict_identity(list(snaps.values())) if snaps else "no records"
    except Exception:  # noqa: BLE001
        ident = "identity check failed"
    try:
        pe = "" if (not crashed and merge_auto.price_ok(priced, p) == "") else "x"
    except Exception:  # noqa: BLE001
        pe = "x"
    try:
        hides = bool(pdf_dupes._chosen(pl))
    except Exception:  # noqa: BLE001
        hides = True
    vids = [str(v) for v in [pl.get("survivor")] + list(pl.get("losers") or []) if v]
    names = [(v, str((snaps.get(v) or {}).get("Name") or "").strip(), str((snaps.get(v) or {}).get("Address") or "").strip()) for v in vids]
    shown = bool(names) and all(n for _, n, _ in names) and len(names) >= 2
    try:
        pdfv, fp = pdf_dupes.version(pl), short_fingerprint(pl)
    except Exception:  # noqa: BLE001
        pdfv, fp, shown = "", "", False
    sides = " with ".join(f"*{cards.esc(n)}* ({cards.esc(v)}), {cards.esc(a[:80]) or 'no address on file'}" for v, n, a in names)
    row = f"{sides}\n      Price: {cards.esc(price_note(p, priced, crashed))}. PDFs: {cards.esc(pdf_note(pl))}."
    return {"elig": bool(not crashed and not ident and not pe and not hides and shown), "stamp": str((pl.get("price") or {}).get("stamp")),
            "pdf": pdfv, "fp": fp, "shown": shown, "row": row}


def group_key(why: str, info: dict) -> str:
    base = group_of(why)
    return base if info["elig"] or not GROUPS[base][1] else base + "_one"


def layout(pids: list, infos: dict, store) -> tuple[list, list]:
    """Pack a group's pairs into at most MAX_MESSAGES messages (by pairs and by characters). Returns ([{"pids", "text"}], pairs that did not fit)."""
    msgs, cur, size = [], [], 0
    for pid in pids:
        row = infos[pid]["row"] + ("" if infos[pid].get("shown", True) else NOT_SHOWN_NOTE)
        if cur and (len(cur) >= PER_MESSAGE or size + len(row) + 8 > MESSAGE_CHARS):
            msgs.append(cur)
            cur, size = [], 0
        if len(msgs) >= MAX_MESSAGES:
            break
        cur.append(pid)
        size += len(row) + 8
    else:
        if cur:
            msgs.append(cur)
    if len(msgs) > MAX_MESSAGES:
        msgs = msgs[:MAX_MESSAGES]
    placed = {x for m in msgs for x in m}
    return [{"pids": m} for m in msgs], [x for x in pids if x not in placed]


def one_id(n: int) -> str:
    """Slack wants every action_id in ONE message to be different (invalid_blocks otherwise, live 2026-12-14): the Approve button of pair n is 'tb_sweep_one:n'.
    interactions.handle strips the ':n' (like tb_swap:n), so the handler and the pair (the button's value) are unchanged."""
    return f"{cards.ACTION_SWEEP_ONE}:{n}"


def no_id(n: int) -> str:
    return f"{cards.ACTION_SWEEP_NO}:{n}"


def review_blocks(g: dict, key: str, sid: str, mi: int, n0: int) -> tuple[list, int]:
    """The blocks of review message mi of group g; pair numbers start at n0+1. Returns (blocks, last pair number). Pure: it posts nothing."""
    m, pids, n = g["msgs"][mi], g["pids"], n0
    lines, btns = [], []
    for pid in m["pids"]:
        n += 1
        info = g["pairs"][pid]
        lines.append(f"{n}. {info['row']}" + ("" if info["shown"] else NOT_SHOWN_NOTE))
        if info["shown"]:
            btns.append(cards._btn(one_id(n), pid, f"Approve {n}"))
    more = f"\n_{g['more']} more waiting: type `sweep review` after you have gone through these._" if g.get("more") and mi == len(g["msgs"]) - 1 else ""
    head = f"*Review: {g['label']}* ({len(pids)} pair{'s' if len(pids) != 1 else ''} shown)\n" if mi == 0 else f"*{g['label']}, continued*\n"
    blocks = [cards._section((head + "\n".join(lines) + more)[:2950])]
    if btns:
        blocks.append({"type": "actions", "elements": btns})
    if mi == 0:
        extra_btns = []
        if g["all"]:
            extra_btns.append(cards._btn(cards.ACTION_SWEEP_ALL, f"{sid}|{key}", f"Approve all {len(pids)}", "primary", confirm={
                "title": {"type": "plain_text", "text": f"Merge all {len(pids)}?"[:100]},
                "text": {"type": "plain_text", "text": (f"Queue {len(pids)} merges. Reason they are here: {g['label']}. Every pair passed the name, address and price "
                                                         "rules. Each is re-checked on the live listings; a pair whose price or PDF answer differs from this list is skipped and reported.")[:300]},
                "confirm": {"type": "plain_text", "text": f"Merge {len(pids)}"}, "deny": {"type": "plain_text", "text": "Not yet"}}))
        extra_btns.append(cards._btn(cards.ACTION_SWEEP_DISMISS, f"{sid}|{key}", "Dismiss group", confirm={
            "title": {"type": "plain_text", "text": "Dismiss this group?"},
            "text": {"type": "plain_text", "text": f"Marks the {len(pids)} shown as rejected (not duplicates, or not now). Nothing is merged."},
            "confirm": {"type": "plain_text", "text": "Dismiss"}, "deny": {"type": "plain_text", "text": "Cancel"}}))
        blocks.append({"type": "actions", "elements": extra_btns})
    return blocks, n


def post_review(it, chan, thread, sid: str, groups: dict) -> list:
    """Grouped review messages. EVERY row shows both (all) listings' names and addresses, the price note and the PDF note; a row that cannot show them has
    no Approve button. The group's first message also has Approve all (only where every pair passed, with a confirm showing count and reason) and Dismiss.
    Returns the Slack errors of the messages that did NOT post ([] = all posted); one failed message never stops the others."""
    mention_left = [True]                 # at most one mention in all the review messages of a sweep: the first one that needs a decision
    errors = []
    for key, g in groups.items():
        n = 0
        for mi in range(len(g["msgs"])):
            blocks, n = review_blocks(g, key, sid, mi, n)
            try:
                if mention_left[0] and config.notify_mention(chan):
                    mention_left[0] = False
                    r = it.slack.post_blocks(chan, f"Duplicate review: {g['label']}", blocks, thread_ts=thread, notify=True)
                else:
                    r = it.slack.post_blocks(chan, f"Duplicate review: {g['label']}", blocks, thread_ts=thread)
            except Exception as e:  # noqa: BLE001
                r = {"ok": False, "error": type(e).__name__}
            if not isinstance(r, dict) or not r.get("ok"):
                errors.append(str((r or {}).get("error") if isinstance(r, dict) else "no_answer"))
    return errors


def tell_post_failed(slack, user: str, chan: str, sid: str, errors: list) -> None:
    """Loud: a review list that did not post is logged at ERROR and the requester gets one plain line (never a silent summary)."""
    why = ", ".join(sorted(set(errors))[:3])
    log.error("sweep %s: %s review message(s) did not post: %s", sid, len(errors), why)
    try:
        slack.post_message(user or chan, f"I could not post the review list: {why}. The pairs are saved: type `sweep review` to see them.")
    except Exception:  # noqa: BLE001
        log.error("sweep %s: could not tell the requester the review list failed", sid)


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


def _info_for(it, pid: str, sid: str | None = None, key: str | None = None):
    """The stamped record of this pair from a review list that is still kept (None = not in any)."""
    revs = it.store.meta(REVIEWS_KEY) or {}
    for k, r in revs.items():
        if sid is not None and k != sid:
            continue
        for gk, g in (r.get("groups") or {}).items():
            if (key is None or gk == key) and pid in (g.get("pairs") or {}):
                return g["pairs"][pid]
    return None


def _one(it, p: dict, user, chan, thread, info: dict | None) -> tuple[str, str]:
    """('merged'|'skipped', why). The same per-pair path as any click, but only against the answers the list SHOWED (F2): the pair's price stamp, PDF
    choices and fingerprint must be the ones stamped when the list was posted, else it is skipped. The stamps also go in as the button's block id, so the
    existing price and PDF gates refuse a stale answer too. A pair the list did not show in full is never approved from it (F1)."""
    if p.get("status") != "pending":
        return "skipped", f"it is already {p.get('status')}"
    if not info or not info.get("shown"):
        return "skipped", "this pair was not shown in full in the list"
    import pdf_dupes
    from proposals import short_fingerprint
    pl = p.get("payload") or {}
    if str((pl.get("price") or {}).get("stamp")) != info["stamp"]:
        return "skipped", "its price answer is not the one the list showed"
    if pdf_dupes.version(pl) != info["pdf"] or short_fingerprint(pl) != info["fp"]:
        return "skipped", "its PDF choices or card changed since the list was posted"
    why = changed_since(it, pl)
    if why:
        return "skipped", why
    out = str(it._approve(p, user, chan, thread, f"tb:{p['id']}:{info['pdf']}:{info['stamp']}:{info['fp']}"))
    return ("merged", out) if out.startswith(("approved:", "queued")) else ("skipped", f"not merged ({out})")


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
        info = _info_for(it, value)
        if not p or info is None:
            it._ephemeral(chan, user, "That pair is not in a review list any more.", thread)
            return "sweep:missing"
        st, why = _one(it, p, user, chan, thread, info)
        if st == "skipped":
            it._ephemeral(chan, user, f"Not merged: {why}", thread)
        return f"sweep:one:{st}"
    if aid == cards.ACTION_SWEEP_NO:
        p = it.store.get(value)
        if not p or p.get("status") != "pending" or _info_for(it, value) is None:         # only a pair a kept sweep list holds, like Approve
            it._ephemeral(chan, user, "That pair is not waiting any more.", thread)
            return "sweep:missing"
        it._mute.on = True
        try:
            out = it._reject(p, user, chan, thread)
        finally:
            it._mute.on = False
        it._ephemeral(chan, user, "Rejected: not merged." if out == "rejected" else f"Not rejected ({out}).", thread)
        return f"sweep:no:{out}"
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
    if not g["all"]:                                           # a group where some pair did not pass identity AND a known price under the limit: one at a time only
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
            info = g["pairs"].get(pid)
            it._mute.on = True
            it._capture.said = []
            try:
                if not info or not info.get("elig"):
                    st, why = "skipped", "it did not pass every rule for Approve all"
                else:
                    st, why = _one(it, p, user, chan, thread, info)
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
REVIEW = re.compile(r"^\s*sweep\s+review(\s+next)?\s*[.!]?\s*$", re.I)
REVIEW_KEY = "dedupe_sweep_review_shown"      # {"sid": ..., "shown": [pids already shown by `sweep review`]}
REVIEW_BATCH = 10


def _plain(question: str) -> str:
    return re.sub(r"<@[^>]+>", " ", question or "").strip()


def waiting_pairs(store) -> tuple[str, list]:
    """(sid, [(group key, pid, info)]) of the newest kept review list: the pairs still pending, in list order. ('', []) = no list is kept."""
    revs = store.meta(REVIEWS_KEY) or {}
    ok = {k: e for k, e in revs.items() if e.get("groups")}
    if not ok:
        return "", []
    sid = max(ok, key=lambda k: float(ok[k].get("t") or 0))
    out = []
    for gk, g in ok[sid]["groups"].items():
        for pid in g.get("pids") or []:
            p = store.get(pid)
            info = (g.get("pairs") or {}).get(pid)
            if p and p.get("status") == "pending" and info:
                out.append((gk, pid, info))
    return sid, out


def review_batch_blocks(items: list, n0: int, total: int, left: int) -> list:
    """Pure: the blocks of one `sweep review` batch (an Approve and a Reject per pair; pair numbers n0+1...)."""
    blocks = [cards._section(f"*Pairs waiting for a person: {total}.* Showing {n0 + 1} to {n0 + len(items)}.")]
    for i, (gk, pid, info) in enumerate(items, start=n0 + 1):
        blocks.append(cards._section(f"{i}. {info['row']}"[:2990]))
        btns = []
        if info.get("shown"):
            btns.append(cards._btn(one_id(i), pid, f"Approve {i}"))
        btns.append(cards._btn(no_id(i), pid, f"Reject {i}"))
        blocks.append({"type": "actions", "elements": btns})
    blocks.append(cards._section(f"{left} more after these: type `sweep review next`." if left else "That is all of them."))
    return blocks


def review_command(bot, question: str, ev: dict) -> str:
    """`sweep review` = the first batch of the pairs still waiting from the last sweep (nothing is rebuilt or re-checked); `sweep review next` = the next batch."""
    channel, reply_ts = ev["channel"], ev.get("thread_ts") or ev.get("ts")
    if ev.get("user") not in config.approvers():
        bot.post(channel, "Only approvers can see the sweep's review list.", reply_ts, footer=False)
        return "sweep:review-denied"
    if not (str(channel).startswith("D") or ev.get("channel_type") == "im"):
        bot.post(channel, "Ask me in a DM: the review list is only shown there.", reply_ts, footer=False)
        return "sweep:review-not-dm"
    store = bot.store
    sid, items = waiting_pairs(store)
    if not items:
        bot.post(channel, "No pairs are waiting from a sweep (none was kept, or all were decided). Type `sweep duplicates` to run a new one.", reply_ts, footer=False)
        return "sweep:review-empty"
    m = REVIEW.match(_plain(question))
    nxt = bool(m and m.group(1))
    cur = store.meta(REVIEW_KEY)
    shown = list(cur.get("shown") or []) if isinstance(cur, dict) and cur.get("sid") == sid and nxt else []
    fresh = [x for x in items if x[1] not in set(shown)]
    if not fresh:
        store.set_meta(REVIEW_KEY, {"sid": sid, "shown": []})
        bot.post(channel, "That was the last batch. Type `sweep review` to start again from the first pair that is still waiting.", reply_ts, footer=False)
        return "sweep:review-done"
    batch = fresh[:REVIEW_BATCH]
    n0 = len(shown)
    blocks = review_batch_blocks(batch, n0, len(items), len(fresh) - len(batch))
    r = bot.slack.post_blocks(channel, f"Pairs waiting for a person ({len(batch)} shown)", blocks, thread_ts=reply_ts)
    if not isinstance(r, dict) or not r.get("ok"):
        err = (r or {}).get("error") if isinstance(r, dict) else "no_answer"
        log.error("sweep review: could not post: %s", err)
        bot.post(channel, f"I could not post the review list: {err}", reply_ts, footer=False)
        return "sweep:review-failed"
    store.set_meta(REVIEW_KEY, {"sid": sid, "shown": shown + [x[1] for x in batch]})
    return f"sweep:review:{len(batch)}"


def command(bot, question: str, ev: dict) -> str | None:
    """None = not this command, or the sweep is off (then the command does not exist). Approvers only."""
    if config.dedupe_sweep() and REVIEW.match(_plain(question)):
        return review_command(bot, question, ev)
    if not config.dedupe_sweep() or not is_command(question):
        return None
    channel, reply_ts = ev["channel"], ev.get("thread_ts") or ev.get("ts")
    if ev.get("user") not in config.approvers():
        bot.post(channel, "Only approvers can start a duplicate sweep.", reply_ts, footer=False)
        return "sweep:denied"
    out_chan = config.ops_cards_channel() or config.dedupe_channel()      # OPS_CARDS_CHANNEL wins when set (owner 2026-12-13)
    start = getattr(bot, "sweep_start", None)
    if not out_chan or start is None:
        bot.post(channel, "The duplicate sweep isn't wired up here yet (DEDUPE_CHANNEL or the sweep hook is missing).", reply_ts, footer=False)
        return "sweep:no-channel"
    dry = merging_blocked_hint()
    bot.post(channel, f"Starting a duplicate sweep of the whole vendor list; the summary lands in {'this chat' if out_chan == channel else config.place_text(out_chan)}."
             + (" It will be a dry run (nothing merged)." if dry else ""), reply_ts, footer=False)
    start(out_chan, None, ev.get("user") or "")
    return "sweep:started"


def merging_blocked_hint() -> bool:
    return config.dedupe_sweep_max() <= 0 or not config.merge_auto() or config.merge_dry_run()
