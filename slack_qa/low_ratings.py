"""Every low rating gets an alert in #feedback and a draft reply, without anybody asking (spec
tulletogether/specs/2026-12-30-tulle-bot-does-the-job.md, slice 2). Off unless DETRACTOR_REPLY=1 and DETRACTOR_AUTO=1.

Xano's own alert posts only when the rating card is completed. So on each scheduler tick the ratings table is read
(read-only) and, for every 1 to 3 star rating since DETRACTOR_AUTO_SINCE:
  * Xano's alert is in #feedback: the draft goes in its thread.
  * none after DETRACTOR_AUTO_GRACE_MIN: the bot posts a short alert of its own and drafts in that thread.
  * Xano's alert arrives afterwards: one line in its thread points at the draft. No second draft. (There are then two
    alerts: only a Xano change can stop that.)
Nothing here sends an email: that is still a send button in detractor.py, one per rating.

A failed or unclear Slack post is safe to retry: before posting, the channel or thread is read for the same post, and
when that read fails nothing is posted. low_ratings.json on the state volume holds rating ids, message times and
counts only.
"""
from __future__ import annotations

import json
import logging
import os
import time
from datetime import datetime, timedelta, timezone

import config
import page_link
import reports
import sanitize
from cards import esc
from detractor import (ALERT, DRAFT_LOCK, MATCH_WINDOW_S, PHONE, Replies, ReplyStore, has_address, hide_contacts,
                       no_meaning, only_banned, thread_link, unslack)

log = logging.getLogger("slack_qa.low_ratings")

MAX_AGE_DAYS = 7          # a rating older than this is left alone, whatever the start date says
HISTORY_PAGES = 10        # of 200 messages: how far back #feedback is read
MISSING_ALERT_S = 1800    # the row says Xano alerted but it is not in #feedback: after this, post one
TRIES = 3                 # draft attempts per rating when the draft breaks a rule; the thread is told after this many
OUTAGE_TRIES = 12         # when the model does not answer: waits of 5, 10, 20 ... up to 6 hours, about a day and a half
STALE_LOCK_S = 900
OWN_MARK = "Low rating "  # must not read as Xano's "Rating N/5 - detractor" (the watcher and the weekly digest count those)


class AutoReplies(Replies):
    """The same drafting, but a failure is not said in the thread on every tick."""

    def say(self, channel: str, thread: str, text: str) -> None:
        log.info("automatic draft held back a notice")


def _since() -> float | None:
    try:
        d = datetime.fromisoformat(config.auto_since().replace("Z", "+00:00"))
    except ValueError:
        return None
    return (d if d.tzinfo else d.replace(tzinfo=timezone.utc)).timestamp()


def _secs(v) -> float:
    try:
        return float(v or 0) / 1000
    except (TypeError, ValueError):
        return 0.0


def _email(row: dict) -> str:
    e = str(row.get("user_email") or "").strip().lower()
    return e if "@" in e else ""


def _load(store: ReplyStore) -> dict:
    p = store.root / "low_ratings.json"
    if not p.exists():
        return {"ratings": {}, "days": {}}
    return json.loads(p.read_text(encoding="utf-8"))       # a damaged file raises: never "nothing posted yet"


def _save(store: ReplyStore, data: dict) -> None:
    p = store.root / "low_ratings.json"
    tmp = p.with_suffix(".tmp")
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f, sort_keys=True)
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp, p)


def _lock_file(store: ReplyStore):
    """One pass at a time across processes too. A lock left by a killed process is taken over after 15 minutes."""
    p = store.root / "low_ratings.lock"
    p.parent.mkdir(parents=True, exist_ok=True)
    for _ in range(2):
        try:
            os.close(os.open(p, os.O_CREAT | os.O_EXCL | os.O_WRONLY))
            return p
        except FileExistsError:
            try:
                if time.time() - p.stat().st_mtime < STALE_LOCK_S:
                    return None
                p.unlink()
            except FileNotFoundError:
                pass
    return None


def _machine(m: dict) -> bool:
    return bool(m.get("bot_id") or m.get("subtype") == "bot_message")


def _text(m: dict) -> str:
    return m.get("text") or next((a.get("text") or a.get("fallback") or "" for a in m.get("attachments") or []), "")


def _own_rid(text: str) -> str:
    """"Low rating 2/5 | rating #227 | ..." -> "227"."""
    head = text.split("\n", 1)[0]
    if OWN_MARK not in head or "| rating #" not in head:
        return ""
    rid = head.split("| rating #", 1)[1].split(" ", 1)[0]
    return rid if rid.isdigit() else ""


def read_alerts(history: list[dict]) -> tuple[list[dict], dict]:
    """(Xano's low-rating alerts, {rating id: ts of the bot's own alert}) among the channel's messages."""
    theirs, own = [], {}
    for m in history:
        if not _machine(m) or (m.get("thread_ts") and m.get("thread_ts") != m.get("ts")):
            continue
        text = _text(m)
        hit = ALERT.match(text)
        if hit:
            who = unslack(hit.group("who")).strip().lower()
            theirs.append({"ts": m["ts"], "score": int(hit.group("n")), "email": who if "@" in who else ""})
        elif _own_rid(text):
            own[_own_rid(text)] = m["ts"]
    return theirs, own


def match(rows: list[dict], alerts: list[dict]) -> dict:
    """{rating id: ts of Xano's alert}. Same stars and same address (or both anonymous); each alert used once. Rows
    Xano stamped are matched first, by the stamp; then rows with no stamp, to a later alert within a day."""
    out: dict = {}
    used: set = set()
    for stamped in (True, False):
        for row in sorted(rows, key=lambda r: _secs(r.get("created_at"))):
            stamp = _secs(row.get("slack_posted_at"))
            if bool(stamp) != stamped:
                continue
            created, best = _secs(row.get("created_at")), None
            for a in alerts:
                if a["ts"] in used or a["score"] != row.get("score") or a["email"] != _email(row):
                    continue
                t = float(a["ts"])
                gap = abs(t - stamp) if stamped else t - created
                if not (gap <= MATCH_WINDOW_S if stamped else -60 <= gap <= 86400):
                    continue
                if best is None or gap < best[0]:
                    best = (gap, a["ts"])
            if best:
                used.add(best[1])
                out[str(row["id"])] = best[1]
    return out


def alert_text(row: dict, where: dict | None = None) -> str:
    """The bot's own alert: no address, no phone, no name. The couple's words only with contact details taken out."""
    page = esc(hide_contacts(row.get("page"))[:80]) or ("unknown page" if where is None or where.get("source")
                                                        else "page not recorded")
    cohort = "paid" if row.get("cohort") == "paid" else "free"
    head = (f":rotating_light: {OWN_MARK}{int(row['score'])}/5 | rating #{int(row['id'])} | {cohort} | {page}")
    words = str(row.get("comment") or "").strip()
    if not words:
        line = "_(no comment left)_"
    else:
        shown = hide_contacts(words)[:600]
        line = ("_(comment not shown: it holds contact details)_" if has_address(shown) or PHONE.search(shown)
                else "> " + esc(" ".join(shown.split())))
    tail = "" if int(row.get("user_id") or 0) else "\nNo account on this rating, so there is nobody to send a reply to."
    link = (f"\n{page_link.line(hide_contacts(row.get('page')), where)}" if where and where.get("source") else "")
    return f"{head}{link}\n{line}{tail}"


def _card_there(replies: list[dict], rid: str) -> str:
    """The ts of this rating's card among a thread's messages, or ""."""
    return next((m.get("ts") or "?" for m in replies for b in m.get("blocks") or []
                 if str(b.get("block_id") or "").startswith(f"tb:{Replies.TAG}:{rid}|")), "")


def _wait(tries: int) -> int:
    return min(300 * 2 ** (tries - 1), 6 * 3600)


def on_request(replies: Replies, channel: str, thread: str) -> str | None:
    """Somebody asked for a draft in the thread of an alert the bot posted. None = not one of those."""
    state = _load(replies.store)["ratings"]
    rid = next((k for k, v in state.items() if v.get("own") == thread), None)
    if rid is None:
        return None
    try:
        row = next((r for r in replies.rating_rows() if str(r.get("id")) == rid), None)
    except Exception as e:  # noqa: BLE001
        log.warning("could not read rating %s (%s)", rid, type(e).__name__)
        replies.say(channel, thread, "I couldn't read the rating just now. Ask me again in a minute.")
        return "detractor:read-failed"
    if row is None or not int(row.get("user_id") or 0):
        replies.say(channel, thread, "That rating has no account on it, so there is nobody to send a reply to.")
        return "detractor:anonymous"
    return replies.draft_for(channel, thread, row)


def run(bot, now: datetime | None = None) -> str:
    """One pass. Returns a short outcome for the log."""
    if not config.low_ratings_auto():
        return "low_ratings:off"
    now = now or datetime.now(timezone.utc)
    channel, since = config.feedback_channel(), _since()
    if not channel or since is None:
        log.warning("low ratings: FEEDBACK_CHANNEL or DETRACTOR_AUTO_SINCE is not set, so nothing is done")
        return "low_ratings:not-configured"
    if not getattr(bot.xano, "enabled", False):
        return "low_ratings:no-xano"
    replies = AutoReplies(bot.slack, claude=bot.claude, xano=bot.xano, state=bot.state)
    if not replies.store.durable():                       # without it a redeploy would draft everything again
        log.warning("low ratings: no storage volume, so nothing is done")
        return "low_ratings:no-volume"
    lock = _lock_file(replies.store)
    if lock is None:
        return "low_ratings:busy"
    try:
        return _pass(replies, channel, since, now.timestamp(), lock)
    finally:
        lock.unlink(missing_ok=True)


def _pass(replies: AutoReplies, channel: str, since: float, now: float, lock) -> str:
    slack, store = replies.slack, replies.store
    try:
        rows = replies.rating_rows()
    except Exception as e:  # noqa: BLE001
        log.warning("low ratings: could not read the ratings (%s)", type(e).__name__)
        return "low_ratings:read-failed"
    cutoff = max(since, now - MAX_AGE_DAYS * 86400)
    low = [r for r in rows if r.get("score") in (1, 2, 3)]
    wanted = sorted((r for r in low if _secs(r.get("created_at")) >= cutoff), key=lambda r: _secs(r.get("created_at")))
    if not wanted:
        return "low_ratings:none"
    history = slack.history_all(channel, days=MAX_AGE_DAYS + 1, max_pages=HISTORY_PAGES)
    if slack.history_error:
        log.warning("low ratings: could not read the channel (%s)", slack.history_error)
        return "low_ratings:history-failed"
    theirs, own = read_alerts(history)
    recent = [r for r in low if _secs(r.get("created_at")) >= now - (MAX_AGE_DAYS + 1) * 86400]
    matched = match(recent, theirs)
    data = _load(store)
    day = data["days"].setdefault(datetime.fromtimestamp(now, timezone.utc).strftime("%Y-%m-%d"), {})
    done = {"alerts": 0, "drafts": 0, "waiting": 0, "failed": 0}
    for row in wanted:
        os.utime(lock)
        rid = str(int(row["id"]))
        st = data["ratings"].setdefault(rid, {})
        try:
            with DRAFT_LOCK:
                _one(replies, channel, row, st, day, done, matched.get(rid), own.get(rid) or st.get("own"), now)
        except Exception as e:  # noqa: BLE001 - one bad row must not stop the others
            log.warning("low ratings: rating %s failed (%s)", rid, type(e).__name__)
            done["failed"] += 1
        _save(store, data)
    if done["waiting"] and not day.get("said"):
        res = slack.post_message(channel, f"Low ratings: today's limit of {config.auto_daily_cap()} is reached. "
                                          f"{done['waiting']} more waiting; I'll carry on tomorrow (UTC).", sanitize=True)
        day["said"] = bool(res.get("ok"))
        _save(store, data)
    return "low_ratings:" + ",".join(f"{k}={v}" for k, v in done.items())


def _one(replies, channel, row, st, day, done, theirs, own, now) -> None:
    if own:
        st["own"] = own
    _late(replies, row, st, now)
    _handle(replies, channel, row, st, day, done, theirs, own, now)
    _point(replies, channel, row, st, theirs, own)


def _point(replies, channel, row, st, theirs, own) -> None:
    """The card was completed after the bot's alert: one line under Xano's, naming a draft only if there is one."""
    if not (own and theirs) or st.get("linked"):
        return
    slack, rid = replies.slack, str(int(row["id"]))
    there = slack.replies(channel, theirs)
    if any(_machine(m) and thread_link(channel, own) in unslack(_text(m)) for m in there):
        st["linked"] = True
        return
    drafted = st.get("card") or (replies.store.get(rid) or {}).get("card_ts")
    note = ("Same rating as the alert I posted earlier" + ("; one draft, in that thread: " if drafted else ": ")
            + thread_link(channel, own))
    if drafted and str(row.get("comment") or "").strip():
        note += " They have written a comment since: read it before you send."
    if there and slack.post_message(channel, note, thread_ts=theirs, sanitize=True).get("ok"):
        st["linked"] = True


def _late(replies, row, st, now) -> None:
    """A comment that arrived after the draft was written: rewrite the draft on its card."""
    rec = replies.store.get(str(int(row["id"])))
    if (not rec or rec.get("saw_words") is not False or rec.get("status") != "drafted" or not rec.get("card_ts")
            or rec.get("made_in") != replies.mode() or no_meaning(row.get("comment"))
            or st.get("late_tries", 0) >= OUTAGE_TRIES or now < st.get("late_next", 0)):
        return
    held = replies.late_comment(rec, rec["card_ts"])
    if held and held[0] == "detractor:held":
        st["late_tries"] = st.get("late_tries", 0) + 1
        st["late_next"] = now + _wait(st["late_tries"])


def _handle(replies, channel, row, st, day, done, theirs, own, now) -> None:
    slack, rid = replies.slack, str(int(row["id"]))
    if st.get("done"):
        return
    uid = int(row.get("user_id") or 0)
    if reports.is_internal(uid, row.get("user_email")) and replies.mode() != "test":
        st["done"] = "team"
        return
    rec = replies.store.get(rid)
    thread = (rec or {}).get("thread") or own or theirs
    if thread is None:
        posted = _secs(row.get("slack_posted_at"))
        if posted:                                          # Xano says it alerted: give the message time to be there
            if now - posted < MISSING_ALERT_S:
                return
        elif now - max(_secs(row.get("created_at")), _secs(row.get("completed_at"))) < config.auto_grace_minutes() * 60:
            return
        count = "alerts" if uid else "anonymous"            # anonymous ratings never use up a couple's limit
        if day.get(count, 0) >= config.auto_daily_cap():
            done["waiting"] += 1
            return
        res = slack.post_message(channel, alert_text(row, replies.where_of(row)), sanitize=True)
        if not res.get("ok") or not res.get("ts"):
            done["failed"] += 1                             # the next pass reads the channel before posting again
            return
        thread = st["own"] = res["ts"]
        day[count] = day.get(count, 0) + 1
        done["alerts"] += 1
    if not uid:                                             # not marked done: its alert is checked again next pass
        return
    if not replies.mode():                                  # sending off: a draft could never be approved
        return
    if rec is None or not st.get("card"):
        there = slack.replies(channel, thread, limit=200)
        if not there:                                       # cannot tell what is in the thread: post nothing
            return
        found = _card_there(there, rid)
        if found:
            st["done"] = st["card"] = True
            if rec and not rec.get("card_ts") and found != "?":
                replies.store.update(rid, lambda r: (dict(r, card_ts=found), None))
            return
    if rec is None:
        if day.get("drafts", 0) >= config.auto_daily_cap():
            done["waiting"] += 1
            return
        if now < st.get("next", 0):
            return
        comment = str(row.get("comment") or "")
        if (not no_meaning(comment) and not only_banned(comment) and replies.state is not None
                and replies.state.over_budget()):
            return
        out = replies.draft_for(channel, thread, row, post=False)
        rec = replies.store.get(rid)
        if out != "detractor:drafted" or rec is None:
            st["tries"] = st.get("tries", 0) + 1
            done["failed"] += 1
            down = replies.model_down
            st["next"] = now + _wait(st["tries"])
            if st["tries"] >= TRIES and not st.get("said"):
                note = ("I couldn't write a draft for this rating" + (" yet. I'll keep trying for about a day and a "
                        "half." if down else ".") + " Mention me here with \"draft a reply\" to try now.")
                st["said"] = bool(slack.post_message(channel, note, thread_ts=thread, sanitize=True).get("ok"))
            if st["tries"] >= (OUTAGE_TRIES if down else TRIES):
                st["done"] = "no-draft"
            return
        day["drafts"] = day.get("drafts", 0) + 1
    if rec.get("status") != "drafted":                      # already sent, rejected or being changed by a person
        st["done"] = True
        return
    if replies.post_card(rec).get("ok"):
        st["done"] = st["card"] = True
        done["drafts"] += 1
    else:
        done["failed"] += 1


def _overdue(at: str, now: datetime) -> bool:
    """More than one working day old (Monday to Friday, UTC)."""
    try:
        due = datetime.fromisoformat(at) + timedelta(days=1)
    except (TypeError, ValueError):
        return False
    while due.weekday() >= 5:
        due += timedelta(days=1)
    return now > due


def waiting_line(now: datetime | None = None, store: ReplyStore | None = None) -> str:
    """For the daily roll-up: drafts nobody has acted on in a working day (the last 14 days of them). "" = none."""
    now = now or datetime.now(timezone.utc)
    waiting = []
    try:
        records = (store or ReplyStore())._load()
    except (OSError, ValueError) as e:                   # never lose the daily message over this line
        log.warning("could not read the reply records (%s)", type(e).__name__)
        return ""
    for rec in records.values():
        drafted = [h.get("at") for h in rec.get("history", []) if h.get("action") == "drafted"]
        if rec.get("status") not in ("drafted", "changing") or not drafted or not _overdue(drafted[-1], now):
            continue
        if now - datetime.fromisoformat(drafted[-1]) <= timedelta(days=14):
            waiting.append(rec)
    if not waiting:
        return ""
    links = ", ".join(f"<{thread_link(r['channel'], r['thread'])}|#{sanitize.scrub_text(str(r['rid']))}>"
                      for r in waiting[:8])
    more = f" and {len(waiting) - 8} more" if len(waiting) > 8 else ""
    return (f"*Replies to low ratings waiting more than one working day: {len(waiting)}* ({links}{more}). "
            "Send, change or reject each in its thread.")
