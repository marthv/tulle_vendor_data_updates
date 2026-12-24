"""Reviewed merge lists (owner 2026-11-29): "@Tulle Bot merge list kate-1129" posts ONE summary card with an "Approve list"
button (approvers only). On approve every merge in the list goes through the SAME path a single card click does, one at a
time: live rule checks, PDF gate, price check, the before-check, the merge, the after-check, and the whole queue pauses
on anything but a clean pass. The list only replaces the per-card click; it adds nothing that skips a check.

At each item's turn (not at approval time) the listings are read LIVE; a pair already merged, missing, hidden or chained
is skipped with the reason. State lives in the proposal store's meta (survives a restart): a restart mid-list carries on
with the next item, or pauses if the item in flight did not end cleanly.

Off unless MERGE_LISTS=1. Needs MERGE_QUEUE=1 and MERGE_QUEUE_VERIFY on (the after-check is what lets a list stop itself).
"""
from __future__ import annotations

import json
import logging
import re
import threading
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path

import cards
import config

log = logging.getLogger("slack_qa.merge_lists")
LIST_DIR = Path(__file__).resolve().parent / "merge_lists"
NAME = re.compile(r"^[a-z0-9][a-z0-9_-]{0,40}$")
VID = re.compile(r"^V\d{1,7}$")
MAX_LOSERS = 3                      # ep578 takes at most 3 duplicates per kept record (merge_requests.MAX_VENDORS - 1)
COMMAND = re.compile(r"^\s*merge\s+list\s+(\S+?)\s*[.!?]*\s*$", re.I)
RUN_KEY = "merge_list_run"          # store meta: the one active run
DONE_KEY = "merge_list_done"        # store meta: {name: one-line result} of finished runs
PRICE_CHANGES = "needs a person: price changes"
PRICE_UNKNOWN = "needs a person: price could not be checked"
PRICE_REASONS = (PRICE_CHANGES, PRICE_UNKNOWN)
BEFORE_FAIL = "needs a person: before-check failed"


def before_fail_note(reason: str) -> str:
    """The text on a card (and the item's skip reason) when its check BEFORE the merge failed: nothing was sent."""
    r = " ".join(str(reason or "").split())[:240] or "no reason given"
    return f"{BEFORE_FAIL} ({r})"
DETAILS_TAG = "Details: "


def before_fail_card_note(name: str, b: dict, link: str = "") -> str:
    """The card's note when its pre-merge check failed: plain words first (what happened, nothing changed, what happens next);
    the technical reason after 'Details:' (it still contains BEFORE_FAIL, which _settle looks for)."""
    import plain_msgs as pm
    tech = before_fail_note(b.get("text", ""))
    return pm.skipped_before(name, pm.before_fail_reason(b.get("text", ""), b.get("fails")), link) + f" _{DETAILS_TAG}{tech}_"


def cant_pair_card_note(name: str, b: dict) -> str:
    """The card's note when the checker can't check this pair at all. Carries BEFORE_FAIL so a list skips it and carries on."""
    import plain_msgs as pm
    return pm.skipped_cant_pair(name) + f" _{DETAILS_TAG}{before_fail_note(b.get('text', ''))}_"


def before_fail_reason_of(note: str) -> str:
    """The short technical reason (BEFORE_FAIL ...) back out of a card note, for the list's result line."""
    i = note.find(BEFORE_FAIL)
    return note[i:].rstrip("_ ")[:300] if i >= 0 else note[:300]


WAIT_NOTE_S = 600                  # one thread line when the same item has waited this long
MAX_TRIES = 3                       # live reads that fail this many times in a row pause the list


def _age_s(iso) -> float:
    try:
        return (datetime.now(timezone.utc) - datetime.fromisoformat(str(iso))).total_seconds()
    except (TypeError, ValueError):
        return 0.0


def pm_name(card: dict) -> str:
    import plain_msgs as pm
    return pm.venue_name(card)


class ListError(ValueError):
    """A list that doesn't exist or doesn't validate: the message is shown to the approver as is."""


def parse_command(question: str) -> str | None:
    """'merge list kate-1129' -> 'kate-1129' (lower-cased); None = not this command."""
    m = COMMAND.match(re.sub(r"<[^|>]+\|([^>]+)>", r"\1", question or ""))
    return m.group(1).lower() if m else None


def known_lists(directory: Path | None = None) -> list[str]:
    d = directory or LIST_DIR
    return sorted(p.stem for p in d.glob("*.json")) if d.is_dir() else []


def validate(data, name: str) -> dict:
    if not isinstance(data, dict):
        raise ListError(f"merge list {name}: the file is not a JSON object")
    if str(data.get("name") or "") != name:
        raise ListError(f"merge list {name}: the file's name is {data.get('name')!r}, not {name!r}")
    merges = data.get("merges")
    if not isinstance(merges, list) or not merges:
        raise ListError(f"merge list {name}: `merges` must be a non-empty list")
    seen: set[str] = set()
    for n, m in enumerate(merges, 1):
        where = f"merge list {name}, item {n}"
        if not isinstance(m, dict):
            raise ListError(f"{where}: not an object")
        s, ls = m.get("survivor"), m.get("losers")
        if not isinstance(s, str) or not VID.match(s):
            raise ListError(f"{where}: survivor {s!r} is not a vendor ID like V123")
        if not isinstance(ls, list) or not 1 <= len(ls) <= MAX_LOSERS or not all(isinstance(x, str) and VID.match(x) for x in ls):
            raise ListError(f"{where}: `losers` must be 1-{MAX_LOSERS} vendor IDs")
        for v in [s] + ls:
            if v in seen:
                raise ListError(f"{where}: {v} appears twice in the list (a listing may be in one merge only)")
            seen.add(v)
    if not isinstance(data.get("source"), str) or not data["source"].strip():
        raise ListError(f"merge list {name}: `source` (where the list came from) is required")
    url = data.get("source_url")
    if url is not None and not (isinstance(url, str) and re.fullmatch(r"https://[^\s<>|]+", url)):
        raise ListError(f"merge list {name}: `source_url` must be an https link")
    return data


def load_list(name: str, directory: Path | None = None) -> dict:
    """The validated list, or a ListError saying what is wrong (an unknown name lists the known ones)."""
    name = str(name or "").strip().lower()
    known = known_lists(directory)
    if not NAME.match(name) or name not in known:
        raise ListError(f"I don't have a merge list called `{cards.esc(name[:40])}`." +
                        (f" Known lists: {', '.join(known)}." if known else " There are no merge lists on this server."))
    path = (directory or LIST_DIR) / f"{name}.json"
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as e:
        raise ListError(f"merge list {name} could not be read ({type(e).__name__})") from e
    return validate(data, name)


def live_rows(xano, vids: list[str]) -> dict[str, dict]:
    """Table 11 rows for these Vendor_IDs, read live now (merged rows included: they keep `merged_into`). Raises on any problem."""
    import xano_search
    out: dict[str, dict] = {}
    for i in range(0, len(vids), 50):
        for r in xano_search.search(xano, 11, "Vendor_ID", vids[i:i + 50]):
            out[str(r.get("Vendor_ID"))] = r
    return out


def _merged_into(r: dict | None) -> str:
    return str((r or {}).get("merged_into") or "").strip()


def count_done(lst: dict, rows: dict[str, dict]) -> int:
    """Groups whose every loser is already merged into the survivor (as of `rows`)."""
    return sum(1 for m in lst["merges"] if all(_merged_into(rows.get(x)) == m["survivor"] for x in m["losers"]))


def classify(item: dict, rows: dict[str, dict]) -> tuple[list[str], str, str]:
    """Live check of one item -> (losers still to merge, skip reason or '', note about what was left out).
    Reasons: already merged, missing, hidden, chained."""
    import dedupe
    s = item["survivor"]
    sr = rows.get(s)
    if sr is None:
        return [], "missing", f"{s} is not in the listings"
    if _merged_into(sr):
        return [], "chained", f"{s} was itself merged into {_merged_into(sr)}"
    if dedupe.is_hidden(sr):
        return [], "hidden", f"{s} is hidden from couples"
    keep, left = [], []
    for x in item["losers"]:
        r = rows.get(x)
        if r is None:
            left.append(("missing", f"{x} is not in the listings"))
        elif _merged_into(r) == s:
            left.append(("already merged", f"{x} is already merged into {s}"))
        elif _merged_into(r):
            left.append(("chained", f"{x} was merged into {_merged_into(r)}"))
        elif dedupe.is_hidden(r):
            left.append(("hidden", f"{x} is hidden from couples"))
        else:
            keep.append(x)
    note = "; ".join(t for _, t in left)
    if keep:
        return keep, "", note
    kinds = [k for k, _ in left]
    return [], ("chained" if "chained" in kinds else kinds[0]), note


# --- the Slack card + progress line -----------------------------------------------------------------------------------
def card_blocks(lst: dict, done: int | None, state: str = "", user: str = "") -> tuple[str, list[dict]]:
    name, total = lst["name"], len(lst["merges"])
    src = lst["source"].strip()
    src = f"<{lst['source_url']}|{cards.esc(src)}>" if lst.get("source_url") else cards.esc(src)
    donetxt = "" if state else "I could not read the live listings just now, so I can't say how many are already merged." if done is None \
        else f"Already merged: {done}."
    text = (f"*Merge list `{name}`*: {total} merges ({sum(len(m['losers']) for m in lst['merges'])} duplicate listings). "
            f"{donetxt}\nSource: {src}\n"
            "Each merge runs one at a time through the same checks as a single card (live rules, PDF check, price check, "
            "before and after checks), and the whole list stops at the first one that does not pass. Pairs already merged, "
            "missing, hidden or chained are skipped with a note. *A merge whose price check is an alert, failed or could not "
            "be worked out is never merged by this list: it is skipped and marked \"needs a person\", its card stays open "
            "for someone to decide, and the list carries on with the next pair.* Every merge gets its own card, with its own Undo.")
    blocks = [cards._section(text)]
    if state == "approved":
        blocks.append(cards._context(f":white_check_mark: Approved by <@{user}>. Progress is in the thread."))
    elif state == "finished":
        blocks.append(cards._context("This list has finished. The result is in the thread."))
    else:
        blocks.append({"type": "actions", "elements": [cards._btn(
            cards.ACTION_LIST_APPROVE, name, "Approve list", "primary",
            confirm={"title": {"type": "plain_text", "text": f"Approve list {name}?"[:100]},
                     "text": {"type": "plain_text", "text": f"This queues {total} merges, one at a time, each checked before and "
                                                             "after. It stops at the first problem. Any pair whose price changes (or can't be checked) is skipped, not merged."[:300]},
                     "confirm": {"type": "plain_text", "text": "Approve list"},
                     "deny": {"type": "plain_text", "text": "Not yet"}})]})
    return f"Merge list {name}: {total} merges. Approve to queue them.", blocks


UNCHECKED = "merged_unchecked"            # merged, but a restart cut off its after-check (owner 2026-11-29, QA fix 1)
NOT_CHECKED = "Not checked:"              # prefix of the card note interactions._recover_restart writes for such a merge
UNCHECKED_WORDS = "merged, after-check not completed"


def _unchecked_part(c: Counter) -> str:
    return f", {c[UNCHECKED]} {UNCHECKED_WORDS}" if c[UNCHECKED] else ""


def progress_text(run: dict) -> str:
    c = Counter(i["status"] for i in run["items"])
    t = f"Merge list {run['name']}: {c['merged']} of {len(run['items'])} merged{_unchecked_part(c)}, {c['paused']} paused"
    t += f", {c['skipped']} skipped" if c["skipped"] else ""
    at = str(run.get("updated") or run.get("started") or "")
    return t + (f" (last updated {at[11:16]} UTC)" if len(at) >= 16 else "")


def result_text(run: dict, link_for=None) -> str:
    c = Counter(i["status"] for i in run["items"])
    why = Counter(i.get("reason") or "other" for i in run["items"] if i["status"] == "skipped")
    skipped = f"{c['skipped']} skipped" + (f" ({', '.join(f'{n} {r}' for r, n in why.most_common())})" if why else "")
    t = f"Merge list {run['name']} finished: {c['merged']} merged{_unchecked_part(c)}, {skipped}, {c['paused']} paused."
    held = [i for i in run["items"] if i["status"] == "skipped" and str(i.get("reason") or "") in PRICE_REASONS]
    if held:
        def _lk(i):
            if not link_for:
                return ""
            try:
                return " " + str(link_for(i) or "")
            except Exception:  # noqa: BLE001 - a link that can't be built must not stop the result line
                return " (card not found)"
        shown = "; ".join(f"{i['survivor']} ({i['reason'].replace('needs a person: ', '')}){_lk(i)}" for i in held[:60])
        more = f"; and {len(held) - 60} more" if len(held) > 60 else ""
        t += f"\nNeeds a person, not merged ({len(held)}): {shown}{more}. Their merge cards are still open."
    return t


PLAIN_SKIP = {PRICE_CHANGES: "the price couples see would change, so a person should look",
              PRICE_UNKNOWN: "the price could not be checked",
              "already merged": "already merged, nothing to do", "missing": "one of the listings is not in the database any more",
              "hidden": "one of the listings is hidden from couples", "chained": "one listing was already merged into another",
              "a card is already open": "a merge card for this pair is already open",
              "refused by the merge rules": "the merge rules refused it (see its card)"}
NO_ACTION = ("already merged", "chained")          # nothing for a person to do


def plain_skip(item: dict) -> str:
    r = str(item.get("reason") or "")
    if r.startswith(BEFORE_FAIL):
        import plain_msgs as pm
        why = r[len(BEFORE_FAIL):].strip(" ()")
        return "the check before the merge did not pass" + (f" ({pm.before_fail_reason(why)})" if why else "")
    return PLAIN_SKIP.get(r) or r or "skipped"


def needs_person_text(run: dict, link_for=None, name_for=None, limit: int = 40) -> str:
    """ONE message: every skipped pair that a person has to decide, with its plain reason and a link to its card (owner 2026-11-29).
    Pairs that need nothing (already merged) are only counted. '' = no list ran; a clear 'nothing needs a person' otherwise."""
    items = [i for i in (run or {}).get("items") or [] if i.get("status") == "skipped"]
    todo = [i for i in items if str(i.get("reason") or "") not in NO_ACTION]
    quiet = len(items) - len(todo)
    head = f"*Merge list {run.get('name')}: {len(todo)} pair{'s' if len(todo) != 1 else ''} need{'' if len(todo) != 1 else 's'} a person*"
    if not todo:
        return f"Merge list {run.get('name')}: nothing needs a person." + (f" ({quiet} already merged.)" if quiet else "")
    lines = []
    for i in todo[:limit]:
        try:
            link = str(link_for(i) or "") if link_for else ""
        except Exception:  # noqa: BLE001
            link = "(card not found)"
        nm = ""
        try:
            nm = str(name_for(i) or "") if name_for else ""
        except Exception:  # noqa: BLE001
            nm = ""
        lines.append(f"\u2022 {nm or i.get('survivor')} ({i.get('survivor')} with {', '.join(i.get('losers') or [])}): {plain_skip(i)}"
                     + (f" {link}" if link else ""))
    more = f"\nand {len(todo) - limit} more." if len(todo) > limit else ""
    tail = f"\n{quiet} more were already merged and need nothing." if quiet else ""
    return head + "\n" + "\n".join(lines) + more + tail


RESUME_NOTE = "Picked up again after a restart."


class ListRunner:
    """Runs the one active list through the owning Interactions' own approve path. `lookup(vids) -> {vid: live row}` and
    the card maker (`it.list_proposer`, Bot._propose_merge) are injectable for tests."""

    def __init__(self, it, lookup=None):
        self.it = it
        self._lookup = lookup
        self._lock = threading.Lock()              # one runner at a time (a click's thread, the sweeper's)
        self.async_kick = True                      # production: a worker thread; tests turn it off
        self.booted = True                          # app.py sets False at start-up; resume_after_restart() sets it True after the warm-up

    # -- state ------------------------------------------------------------------------------------------------------
    def active(self) -> dict | None:
        r = self.it.store.meta(RUN_KEY)
        return r if isinstance(r, dict) and r.get("items") and not r.get("finished") else None

    def lookup(self, vids):
        return (self._lookup or (lambda v: live_rows(self.it.xano, v)))(vids)

    def start(self, lst: dict, user: str, chan: str, card_ts: str) -> tuple[dict | None, str]:
        """Create the run (once). Returns (run, '') or (None, why not)."""
        cur = self.active()
        if cur:
            return None, f"Merge list `{cur['name']}` is already running. Wait for it to finish."
        items = [{"i": n, "survivor": m["survivor"], "losers": list(m["losers"]), "status": "todo", "tries": 0}
                 for n, m in enumerate(lst["merges"], 1)]
        run = {"name": lst["name"], "approver": user, "channel": chan, "thread": card_ts, "items": items, "progress_ts": None,
               "started": self.it.clock().isoformat(timespec="seconds")}
        res = self.it.slack.post_message(chan, progress_text(run), thread_ts=card_ts)
        run["progress_ts"] = res.get("ts") if isinstance(res, dict) else None
        self.it.store.set_meta(RUN_KEY, run)
        return run, ""

    def _save(self, run: dict, progress: bool = True) -> None:
        """Store the run; with progress=True also UPDATE the thread's progress line (chat.update, same message) so it follows every
        merged / skipped / paused item (owner 2026-11-29), stamped with the time of this update (UTC)."""
        if progress:
            run["updated"] = self.it.clock().astimezone(timezone.utc).isoformat(timespec="seconds")
        self.it.store.set_meta(RUN_KEY, run)
        if not progress:
            return
        text = progress_text(run)
        try:
            if run.get("progress_ts"):
                res = self.it.slack.update_message(run["channel"], run["progress_ts"], text, [cards._section(text)])
                if isinstance(res, dict) and res.get("ok") is False:
                    log.warning("merge list progress line not updated: %s", res.get("error"))
            else:                                     # the first post failed: try again, so the line exists from now on
                res = self.it.slack.post_message(run["channel"], text, thread_ts=run.get("thread"))
                if isinstance(res, dict) and res.get("ts"):
                    run["progress_ts"] = res["ts"]
                    self.it.store.set_meta(RUN_KEY, run)
        except Exception:  # noqa: BLE001 - a progress line that fails to draw must not stop a list
            log.warning("merge list progress line not updated")

    # -- running ----------------------------------------------------------------------------------------------------
    def kick(self) -> None:
        """Carry the active list forward without blocking the caller (a click, the minute sweeper)."""
        if not config.merge_lists() or not self.active() or not self.booted:
            return                                   # not booted: the start-up resume (after the warm-up) decides, with its note
        if self.async_kick:
            threading.Thread(target=self.step, name="merge-list", daemon=True).start()
        else:
            self.step()

    def is_paused(self, run: dict | None = None) -> bool:
        """A list the queue (or one of its items) has stopped: it waits for an approver's Resume, never for a restart."""
        run = run or self.active()
        return bool(self.it.store.meta("merge_queue_paused")) or bool(run and any(i.get("status") == "paused" for i in run.get("items", [])))

    def resume(self, why: str = RESUME_NOTE) -> str:
        """Pick up the active list that is running (not paused, not finished): a thread note, then carry on. Pairs already merged are
        skipped by step() (classify reads the live listings at each item's turn). Safe to call twice: a step already running makes it a no-op."""
        run = self.active()
        if not run:
            return "idle"
        if self.is_paused(run):
            return "paused"
        if self._lock.locked():
            return "running"                         # a worker is on it right now: nothing to pick up
        try:
            self.it.slack.post_message(run["channel"], why, thread_ts=run.get("thread"))
        except Exception:  # noqa: BLE001 - the note is a courtesy; the list still continues
            log.warning("merge list resume note not posted")
        self.kick()
        return "resumed"

    def release_paused_items(self, user: str = "") -> int:
        """Owner 2026-11-29: a pair left 'paused' inside the list (e.g. in flight when the bot restarted) blocked the list even when the
        queue itself was not paused, and neither Resume nor re-sending the list command cleared it. An approver's Resume / list command
        now puts such pairs back to 'todo': at their turn step() re-reads the live listings, so a pair that did merge is skipped as
        already merged and one that did not goes through every check again. Returns how many were released."""
        run = self.active()
        if not run or self.it.store.meta("merge_queue_paused"):
            return 0
        n = 0
        for i in run.get("items", []):
            if i.get("status") == "paused":
                i.update(status="todo", tries=0, released_by=user, released_at=self.it.clock().isoformat(timespec="seconds"))
                n += 1
        if n:
            self._save(run)
        return n

    def resume_after_restart(self) -> str:
        """Once, at start-up AFTER the warm-up (app.py): a list that was running when the bot restarted carries on by itself;
        a list that was paused stays paused until an approver presses Resume."""
        self.booted = True
        if not config.merge_lists():
            return "off"
        return self.resume()

    def step(self) -> str:
        """Advance the active list as far as it can go right now. Returns what happened (for logs and tests)."""
        if not config.merge_lists():
            return "off"                           # the flag was switched off mid-list: nothing more runs (safe)
        if not self._lock.acquire(blocking=False):
            return "busy"
        try:
            while True:
                run = self.active()
                if not run:
                    return "idle"
                cur = next((i for i in run["items"] if i["status"] == "active"), None)
                if cur is not None:
                    if self._settle(run, cur) == "wait":
                        return "waiting"
                    continue
                item = next((i for i in run["items"] if i["status"] == "todo"), None)
                if item is None:
                    self._finish(run)
                    return "finished"
                if self.it.store.meta("merge_queue_paused"):
                    return "paused"                # waits for an approver's Resume; nothing new is started
                if self._start_item(run, item) == "retry":
                    return "retry"
        finally:
            self._lock.release()

    def _start_item(self, run: dict, item: dict) -> str:
        it, chan, thread, user = self.it, run["channel"], run["thread"], run["approver"]
        try:
            rows = self.lookup([item["survivor"]] + item["losers"])      # LIVE, at this item's turn
        except Exception as e:  # noqa: BLE001
            item["tries"] = item.get("tries", 0) + 1
            log.warning("merge list live read failed (%s), try %s", type(e).__name__, item["tries"])
            if item["tries"] >= MAX_TRIES:
                self._problem(run, item, "I could not read the live listings for this pair, so it was not merged.", None)
                return "next"
            self._save(run, progress=False)
            return "retry"
        losers, reason, note = classify(item, rows)
        if not losers:
            item.update(status="skipped", reason=reason, why=note)
            self._save(run)
            return "next"
        item["use"] = losers
        if note:
            item["why"] = note                       # some losers left out; the rest still merge
        proposer = getattr(it, "list_proposer", None)
        if proposer is None:
            self._problem(run, item, "The merge-card maker is not wired in on this server.", None)
            return "next"
        said: list[str] = []
        try:
            code = proposer([rows[item["survivor"]]] + [rows[x] for x in losers], {"ts": thread, "channel": chan, "user": user},
                            chan, thread, said.append, survivor_vid=item["survivor"])
        except Exception as e:  # noqa: BLE001
            log.exception("merge list: card not made")
            self._problem(run, item, f"I could not make the merge card ({type(e).__name__}).", None)
            return "next"
        code = str(code or "")
        text = " ".join(dict.fromkeys(str(s).strip() for s in said if str(s).strip()))[:200]
        card = self._find_card(item["survivor"], losers)
        if code.startswith("merge:proposed") and "post-failed" not in code and card:
            item["card"] = card["id"]
        elif code == "merge:already-merged":
            item.update(status="skipped", reason="already merged", why=text)
            self._save(run)
            return "next"
        elif code in ("merge:duplicate", "merge:approved-dry-run"):
            item.update(status="skipped", reason="a card is already open", why=text)
            self._save(run)
            return "next"
        elif code in ("merge:refused", "merge:gold-refused", "merge:name-turned-down"):
            item.update(status="skipped", reason="refused by the merge rules", why=text)
            self._save(run)
            return "next"
        else:
            self._problem(run, item, f"No merge card was made ({code or 'no answer'}). {text}".strip(), card)
            return "next"
        item["status"], item["approved"] = "active", False
        self._save(run, progress=False)
        self._approve_item(run, item)
        return "next"

    def _approve_item(self, run: dict, item: dict) -> None:
        """The per-card click, done by the list: the price shown first (the gate needs it), then Approve through the queue."""
        it, chan, thread, user = self.it, run["channel"], run["thread"], run["approver"]
        p = it.store.get(item["card"])
        if not p:
            self._problem(run, item, "The merge card disappeared.", None)
            return
        it._mute.on = True                            # the approver is not sent 189 ephemeral notes; reasons are kept on the item
        it._capture.said = []
        try:
            priced = it._price(p["id"], user, chan, thread)
            p = it.store.get(p["id"]) or p
            held = self.price_hold(priced, p)
            if held == PRICE_CHANGES and config.merge_list_small_price_ok():
                import merge_auto                      # owner 2026-11-29: a list follows the auto-merge rule - a headline change under
                if not merge_auto.price_ok(priced, p): #   MERGE_AUTO_MAX_PRICE_PCT with no other alert kind merges; anything else is held
                    held = ""
                    item["small_price_change"] = True
            if held:                                   # owner 2026-11-29: a price-changing merge never goes through a list
                item.update(status="skipped", reason=held, why=self.price_why(p)[:300], out=str(priced))
                self._save(run)
                return
            item["approved"] = True                   # stored before the click: a restart after this never re-clicks blindly
            self._save(run, progress=False)
            out = it._approve(p, user, chan, thread, "")
            said = list(it._capture.said or [])
        finally:
            it._mute.on = False
            it._capture.said = None
        item["out"] = out
        item["why"] = " ".join(dict.fromkeys(str(s).strip() for s in said if str(s).strip()))[:300] or item.get("why", "")
        self._save(run, progress=False)

    @staticmethod
    def price_hold(priced: str, p: dict) -> str:
        """'' = the price check is a clean pass; else the reason this item is NOT merged by a list. Only status 'ok' with no
        alert counts as clean: an alert, a failure, 'can't compute', a missing answer or a superseded one are all held."""
        pr = (p.get("payload") or {}).get("price")
        if not isinstance(pr, dict) or str(priced) not in ("price:ok", "price:alert"):
            return PRICE_UNKNOWN
        if pr.get("status") != "ok" or pr.get("cant") or pr.get("transient"):
            return PRICE_UNKNOWN
        if pr.get("alert") or priced == "price:alert":
            return PRICE_CHANGES
        return ""

    @staticmethod
    def price_why(p: dict) -> str:
        pr = (p.get("payload") or {}).get("price")
        t = str((pr or {}).get("confirm_text") or "") if isinstance(pr, dict) else ""
        return t or "The price check gave no usable answer."

    def _settle(self, run: dict, item: dict) -> str:
        """The item in flight: wait while its card is queued or running IN THIS PROCESS; applied = merged; anything else = a
        problem (a visible pause). A card nobody is working on any more (a restart left it) is never waited on silently
        (owner 2026-11-29, list kate-1129 stalled after restarts)."""
        it = self.it
        p = it.store.get(item.get("card") or "")
        if not p:
            self._problem(run, item, "The merge card disappeared.", None)
            return "next"
        live = p["id"] in it._inflight or p["id"] in it._verifying_local
        st = p.get("status")
        if not live:
            if st == "applied":                      # the start-up order must not matter: a cut-off after-check is noted + paused first
                it._recover_restart()                # (only for a merged card: a pending card with 'checking' may be another thread's)
                p = it.store.get(p["id"]) or p
                st = p.get("status")
            # a restart-leftover 'checking' marker means nothing without a worker. Cards that were never sent (pending / dry_run /
            # partial) keep it: _recover_restart puts those back on the queue and pauses with its own message.
            if p.get("checking") and st not in ("pending", "dry_run", "partial"):
                it.store.clear_checking(p["id"])
                p = it.store.get(p["id"]) or p
            if st in ("applying", "undoing") and _age_s(p.get("status_at")) > config.stale_apply_min() * 60:
                it.store.sweep_stale(config.stale_apply_min())        # cut off by a restart: becomes 'unknown' (never 'failed')
                p = it.store.get(p["id"]) or p
            st = p.get("status")
            if st == "unknown":
                return self._settle_unknown(run, item, p)
        if st in ("queued", "applying", "undoing"):
            blocker = None if live or st != "queued" else self._unknown_blocker(p)
            if blocker:                                    # the queue cannot start this card: say so now, never wait silently
                self._problem(run, item, f"This merge is queued behind another one whose result is not known ({pm_name(blocker)}). "
                                         f"Look at that card (Re-check or Undo), then press Resume. {self._link(blocker)}", p)
                return "next"
            return self._waiting(run, item, p)
        if live or (p.get("checking") and st in ("pending", "dry_run", "partial")):
            return self._waiting(run, item, p)      # another thread has taken it off the queue and is in its pre-check (QA 11-29 #2)
        item.pop("wait_since", None)
        if st == "applied":
            pause = self.it.store.meta("merge_queue_paused") or {}
            note = str(p.get("check_note") or "")
            if note.startswith(NOT_CHECKED):                                   # merged, but a restart cut off its after-check
                item.update(status=UNCHECKED, reason="after-check not completed", why=note[:300])
            elif pause and pause.get("card") == p["id"]:                         # applied, but its after-check stopped the queue
                item.update(status="paused", reason="check did not pass", why=str(pause.get("reason") or "")[:300])
            else:
                item.update(status="merged")
            self._save(run)
            return "next"
        note = str(p.get("queue_note") or "")
        if st in ("pending", "dry_run", "partial") and BEFORE_FAIL in note:
            # its BEFORE check failed (nothing was merged): skip it, leave the card open, carry on with the list (owner 2026-11-29)
            item.update(status="skipped", reason=before_fail_reason_of(note), why=note[:300])
            self._save(run)
            return "next"
        if st == "pending" and not item.get("approved"):
            self._approve_item(run, item)                                       # a restart came before the click: do it now
            return "next"
        why = item.get("why") or p.get("result_text") or p.get("queue_note") or ""
        self._problem(run, item, f"This merge did not go through (card is {st}; {item.get('out') or 'no answer'}). {why}".strip(), p)
        return "next"

    def _unknown_blocker(self, p: dict) -> dict | None:
        """Another merge card the queue is refusing to run behind: half-done or unknown (see Interactions._wait_reason)."""
        if not config.merge_queue():
            return None
        live = self.it._inflight | self.it._verifying_local
        return next((q for q in self.it.store.all() if q.get("kind") == "merge" and q.get("status") in ("partial", "unknown")
                     and q.get("id") != p["id"] and q["id"] not in live), None)

    def _link(self, card: dict) -> str:
        import plain_msgs as pm
        return pm.card_link(self.it.store.with_thread(card), pm.venue_name(card))

    def _settle_unknown(self, run: dict, item: dict, p: dict) -> str:
        """The card's result is not known (a restart cut it off). The Re-check (ep578 status) answers first:
        applied -> merged (flagged "after-check not completed" when a restart cut that check off); none -> approved reset so the normal
        path re-runs price check, queue, before/after checks (but never when the listings show it merged: pause); partial -> a visible
        pause, whatever the listings say; unknown -> the live listings (table 11) decide: all merged = counted as not-checked, else a pause."""
        it = self.it
        pl = p.get("payload") or {}
        sv, losers = str(pl.get("survivor") or item["survivor"]), [str(x) for x in (pl.get("losers") or item.get("use") or item["losers"])]
        try:
            rows = self.lookup([sv] + losers)
        except Exception as e:  # noqa: BLE001
            item["settle_tries"] = item.get("settle_tries", 0) + 1
            log.warning("merge list: live read for an unknown card failed (%s), try %s", type(e).__name__, item["settle_tries"])
            if item["settle_tries"] >= MAX_TRIES:
                self._problem(run, item, "A restart cut this merge off and I could not read the live listings to see whether it went "
                                         "through. It was not sent again.", p)
                return "next"
            self._save(run, progress=False)
            return "wait"
        listed = bool(losers) and all(_merged_into(rows.get(x)) == sv for x in losers)
        it._mute.on = True
        try:
            out = it._recheck(p, run["approver"], run["channel"], run["thread"])      # ep578 status FIRST: it knows 'partial'
        finally:
            it._mute.on = False
        q = it.store.get(p["id"]) or p
        st = q.get("status")
        if st == "applied":
            return self._settle(run, item)
        if st == "pending":
            if listed:                                   # status says 'none' but the listings show merged: never re-send, pause
                self._problem(run, item, "A restart cut this merge off. The merge record says nothing was applied, but the live listings "
                                         "show every duplicate already merged. It was not sent again.", q)
                return "next"
            item["approved"] = False                     # not merged: the normal path re-runs the price check, the queue and both checks
            return self._settle(run, item)
        if st == "unknown" and listed:                   # the status check could not answer (never for 'partial'): the listings decide
            q2, _ = it.store.transition(q["id"], {"unknown"}, "applied", "list", result_text="The live listings show every duplicate "
                                        "merged into the survivor, but the bot restarted before the check after this merge finished, "
                                        "so the after-merge check did not run.")
            if q2:
                if not str(q2.get("check_note") or "").startswith(NOT_CHECKED):
                    q2 = it.store.set_check_note(q2["id"], NOT_CHECKED + " the bot restarted before the check after this merge "
                                                 "finished (the live listings show it merged). Look at it (Details; undo if wrong).") or q2
                it._refresh(q2)
            return self._settle(run, item)
        self._problem(run, item, f"A restart cut this merge off and I cannot tell whether it went through ({out}; card is {st}). "
                                 f"It was not sent again. {q.get('result_text') or ''}".strip(), q)
        return "next"

    def _waiting(self, run: dict, item: dict, p: dict) -> str:
        """Keep waiting, but say so once in the thread when the same item has waited more than WAIT_NOTE_S."""
        now = self.it.clock()
        since = item.get("wait_since")
        if not since or item.get("wait_card") != p["id"]:
            item["wait_since"], item["wait_card"] = now.isoformat(timespec="seconds"), p["id"]
            item.pop("wait_noted", None)
            self._save(run, progress=False)
            return "wait"
        try:
            waited = (now - datetime.fromisoformat(since)).total_seconds()
        except (TypeError, ValueError):
            waited = 0
        if waited > WAIT_NOTE_S and not item.get("wait_noted"):
            item["wait_noted"] = True
            self._save(run, progress=False)
            import plain_msgs as pm
            try:
                row = (self.lookup([item["survivor"]]) or {}).get(item["survivor"]) or {}
            except Exception:  # noqa: BLE001
                row = {}
            nm, stt = pm.venue_name(p, item["survivor"]), str(row.get("State") or "").strip()
            try:
                self.it.slack.post_message(run["channel"], f"Still waiting on {nm}{f' ({stt})' if stt else ''} - {self._link(p)}",
                                           thread_ts=run.get("thread"))
            except Exception:  # noqa: BLE001 - a courtesy note
                log.warning("merge list wait note not posted")
        return "wait"

    def _problem(self, run: dict, item: dict, why: str, card: dict | None) -> None:
        """Anything but a clean merge or a clean skip: this item is 'paused' and the whole queue stops until Resume."""
        item.update(status="paused", reason="did not pass", why=why[:300])
        self._save(run)
        if not self.it.store.meta("merge_queue_paused"):
            import plain_msgs as pm
            c = card or {"id": item.get("card"), "channel": run["channel"], "ts": run["thread"]}
            self.it._pause(pm.cut(pm.paused_list_item(run["name"], item["i"], pm.venue_name(c, item["survivor"]), "", pm.card_link(self.it.store.with_thread(c), pm.venue_name(c, item["survivor"]))), 600), c,
                           run["channel"], run["thread"], detail=f"Details: {item['survivor']}: {why}"[:600])

    def _finish(self, run: dict) -> None:
        run["finished"] = True
        text = result_text(run, self._card_link_for)
        self._save(run)
        done = dict(self.it.store.meta(DONE_KEY) or {})
        done[run["name"]] = text
        self.it.store.set_meta(DONE_KEY, done)
        try:
            if any(i.get("status") == "skipped" and str(i.get("reason") or "") not in NO_ACTION for i in run["items"]):
                self.it.slack.post_message(run["channel"], self.needs_person(run), thread_ts=run["thread"])      # one message, every skipped pair
            self.it.slack.post_message(run["channel"], text, thread_ts=run["thread"])
            t, b = card_blocks(load_list(run["name"]), None, "finished")
            self.it.slack.update_message(run["channel"], run["thread"], t, b)
        except Exception:  # noqa: BLE001 - the stored result is the record
            log.exception("merge list: finish note not posted")

    def needs_person(self, run: dict | None = None) -> str:
        """The needs-a-person message for the active (or last) run."""
        run = run or self.it.store.meta(RUN_KEY)
        if not isinstance(run, dict) or not run.get("items"):
            return "No merge list has run on this server yet."
        import plain_msgs as pm

        def nm(i):
            p = self.it.store.get(i.get("card") or "") if i.get("card") else None
            return pm.venue_name(p, i.get("survivor") or "") if p else ""
        return needs_person_text(run, self._card_link_for, nm)

    def _card_link_for(self, item: dict) -> str:
        import plain_msgs as pm
        p = self.it.store.get(item.get("card") or "") if item.get("card") else None
        return pm.card_link(self.it.store.with_thread(p), pm.venue_name(p, item.get("survivor") or "")) if p else "(card not found)"

    def _find_card(self, survivor: str, losers: list[str]) -> dict | None:
        best = None
        for p in self.it.store.all():
            pl = p.get("payload") or {}
            if p.get("kind") == "merge" and pl.get("survivor") == survivor and sorted(pl.get("losers") or []) == sorted(losers) \
                    and p.get("status") in ("pending", "queued", "applying") and (best is None or p["created_at"] > best["created_at"]):
                best = p
        return best
