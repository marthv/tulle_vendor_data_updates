"""In-process scheduler for the bot's daily jobs (QA_SCHEDULER=1). Runs inside the existing tulle-slack-qa service
rather than as a Railway cron service because the jobs need the same volume (proposal store, so a button press can
find its proposal) and the same Slack/Xano clients; a separate cron service would need its own copy of both. The
service runs one uvicorn worker, and "done for <day>" markers on the volume stop a restart from running a job twice.

  dedupe   (unless DEDUPE_SCHEDULED_SCAN=0) daily at DEDUPE_HOUR_UTC: weekly full scan on DEDUPE_WEEKLY_DOW, otherwise the nightly pass over vendors
           added since the last scan. Posts up to DEDUPE_MAX_CARDS cards to DEDUPE_CHANNEL (never posts if unset).
  rollup   daily at ROLLUP_HOUR_UTC (ROLLUP_ENABLED=1 + FEEDBACK_CHANNEL).
  trends   weekly on TREND_DIGEST_DOW at TREND_DIGEST_HOUR_UTC: read-only #feedback trend digest to
           TREND_DIGEST_CHANNEL (never posts if unset).
  funnels  weekly on FUNNEL_DOW at FUNNEL_HOUR_UTC: the email funnel (WEEKLY_EMAIL_FUNNEL=1) and the ad funnel
           (WEEKLY_AD_FUNNEL=1) to WEEKLY_FUNNEL_CHANNEL. Both off by default.
"""
from __future__ import annotations

import logging
import threading
import time
from datetime import datetime, timezone

import config

log = logging.getLogger("slack_qa.scheduler")
TICK = 300


def due(store, job: str, hour: int, now: datetime) -> bool:
    day = now.strftime("%Y-%m-%d")
    return now.hour >= hour and store.meta(f"sched_{job}") != day


def mark(store, job: str, now: datetime) -> None:
    store.set_meta(f"sched_{job}", now.strftime("%Y-%m-%d"))


def run_pin_check(bot, checker=None) -> str:
    """Daily, read-only: do the live Xano functions still match the pins? One message to the owner per distinct difference."""
    if checker is None:
        from batch_checker import Checker
        checker = Checker()
    r = checker.pins()
    if r.get("ok"):
        bot.store.set_meta("pin_alert_told", "")
        return "pins:ok"
    if not r.get("drift"):
        return "pins:cant"                       # could not read: try again tomorrow, say nothing
    import pins
    key = pins.describe(r["drift"])
    if bot.store.meta("pin_alert_told") == key:
        return "pins:drift:already-told"
    res = bot.slack.post_message(config.owner_user_id(), (
        f"Merging is off: {key} in Xano changed and the bot's price check has not been updated to match. Approved merges will "
        f"wait. Whoever changed the function needs to update the bot (slack_qa/pins.py says how)."), sanitize=True)
    if not res.get("ok"):
        return "pins:drift:not-sent"
    bot.store.set_meta("pin_alert_told", key)
    return "pins:drift:told"


def run_dedupe(bot, now: datetime | None = None, mode: str | None = None, max_cards: int | None = None, auto: bool = False) -> str:
    """auto=True ONLY from the Scheduler (the nightly scan): a person's "scan duplicates" posts cards and never auto-merges (owner 2026-11-29)."""
    import dedupe
    from interactions import post_proposal
    now = now or datetime.now(timezone.utc)
    channel = config.dedupe_channel()
    if not channel:
        return "dedupe:no-channel"
    if not getattr(bot.xano, "enabled", False):
        return "dedupe:no-xano"
    mode = mode or ("weekly" if now.weekday() == config.dedupe_weekly_dow() else "nightly")
    limit = config.dedupe_max_cards() if max_cards is None else max_cards
    if max_cards is None and limit == 0:              # DEDUPE_MAX_CARDS=0: no scan cards at all
        return "dedupe:off"
    res = dedupe.scan(bot.xano, bot.store, mode=mode, max_cards=limit,
                      max_pages=config.dedupe_max_pages(), page_delay=config.dedupe_page_delay())
    props = res["proposals"]
    if res.get("busy"):
        return f"dedupe:{mode}:busy"
    if limit == 0:                                    # 'scan duplicates' without a number: count only
        return f"dedupe:{mode}:count:{res.get('fresh', 0)}"
    if not props:
        log.info("dedupe %s: %s", mode, res["note"])
        return f"dedupe:{mode}:0"
    head_text = (
        f"*Duplicate vendors: {len(props)} suggestion{'s' if len(props) != 1 else ''}* ({mode} scan, "
        f"{res['groups']} possible groups in total). Each card says what would move and why; nothing changes until "
        f"someone approves it.\n_Tulle Bot (automated)._")
    if config.notify_mention(channel):             # OPS_NOTIFY_USER: one mention on the batch's first message, none on its cards
        head = bot.slack.post_message(channel, head_text, sanitize=True, notify=True)
    else:
        head = bot.slack.post_message(channel, head_text, sanitize=True)
    thread = head.get("ts") if head.get("ok") else None
    posted = [p["id"] for p in props if post_proposal(bot.slack, bot.store, channel, p, thread_ts=thread).get("ok")]
    ok = len(posted)
    if auto and posted and config.merge_auto() and getattr(bot, "auto_merge", None):
        try:                                           # MERGE_AUTO=1: the pairs that pass every strict rule are merged by the queue, no click
            bot.auto_merge(posted, channel, thread)
        except Exception:  # noqa: BLE001 - the cards are already up for a person
            log.exception("auto-merge pass failed")
    return f"dedupe:{mode}:{ok}/{len(props)}"


class Scheduler:
    def __init__(self, bot, clock=lambda: datetime.now(timezone.utc)):
        self.bot, self.clock = bot, clock
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

    def tick(self) -> list[str]:
        out = []
        now = self.clock()
        store = self.bot.store
        if config.low_ratings_auto():             # every tick, first: a low rating should not wait behind a long scan
            try:
                import low_ratings
                out.append(low_ratings.run(self.bot, now))
            except Exception as e:  # noqa: BLE001 - the type only: a message could hold what a couple wrote
                log.warning("low ratings job failed (%s)", type(e).__name__)
                out.append("low_ratings:error")
        if config.dedupe_scheduled_scan() and config.dedupe_channel() and due(store, "dedupe", config.dedupe_hour_utc(), now):
            mark(store, "dedupe", now)            # mark first: a crash mid-scan must not loop every 5 minutes
            try:
                out.append(run_dedupe(self.bot, now, auto=True))
            except Exception:  # noqa: BLE001
                log.exception("dedupe job failed")
                out.append("dedupe:error")
        if config.pin_alert() and due(store, "pins", config.pin_alert_hour_utc(), now):
            mark(store, "pins", now)
            try:
                out.append(run_pin_check(self.bot))
            except Exception:  # noqa: BLE001
                log.exception("pin check failed")
                out.append("pins:error")
        if config.rollup_enabled() and config.feedback_channel() and due(store, "rollup", config.rollup_hour_utc(), now):
            mark(store, "rollup", now)
            try:
                import rollup
                out.append(rollup.run(self.bot.slack, self.bot.claude, self.bot.state))
            except Exception:  # noqa: BLE001
                log.exception("rollup job failed")
                out.append("rollup:error")
        if (config.trend_digest_configured() and now.weekday() == config.trend_digest_dow()
                and due(store, "trends", config.trend_digest_hour_utc(), now)):
            mark(store, "trends", now)
            try:
                import trends
                out.append(trends.run_digest(self.bot, now.timestamp()))
            except Exception:  # noqa: BLE001
                log.exception("trend digest failed")
                out.append("trends:error")
        for job, flag, fn in (("funnel_email", config.weekly_email_funnel, "run_email"), ("funnel_ads", config.weekly_ad_funnel, "run_ads")):
            if (flag() and config.funnel_channel() and now.weekday() == config.funnel_dow()
                    and due(store, job, config.funnel_hour_utc(), now)):
                mark(store, job, now)                  # mark first: a crash must not repeat the message every 5 minutes
                try:
                    import funnels
                    out.append(getattr(funnels, fn)(self.bot, int(now.timestamp() * 1000)))
                except Exception:  # noqa: BLE001
                    log.exception("%s failed", job)
                    out.append(f"{job}:error")
        if out:
            log.info("scheduler: %s", out)
        return out

    def _loop(self):
        while not self._stop.wait(TICK):
            if config.enabled():
                self.tick()

    def start(self):
        if self._thread is None:
            self._thread = threading.Thread(target=self._loop, name="tb-scheduler", daemon=True)
            self._thread.start()

    def stop(self):
        self._stop.set()
