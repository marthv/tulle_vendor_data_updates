"""Environment settings. Read at call time (not import time) so a Railway variable change or a test's
monkeypatch takes effect without a restart of the module."""
from __future__ import annotations

import os
import re
from pathlib import Path


def _s(name: str, default: str = "") -> str:
    v = os.environ.get(name)
    return default if v is None or v.strip() == "" else v.strip()


def _flag(name: str, default: bool) -> bool:
    v = os.environ.get(name)
    if v is None or v.strip() == "":
        return default
    return v.strip().lower() in ("1", "true", "yes", "on")


def _dry(name: str) -> bool:
    """Dry-run flags FAIL CLOSED: only an explicit 0/false/no/off turns dry run off. A typo ("O", "flase") stays dry."""
    v = os.environ.get(name)
    return not (v is not None and v.strip().lower() in ("0", "false", "no", "off"))


def _f(name: str, default: float) -> float:
    try:
        return float(_s(name, str(default)))
    except ValueError:
        return default


def enabled() -> bool:                 # QA_ENABLED=0 -> kill switch: ack Slack, do nothing
    return _flag("QA_ENABLED", True)


def default_muted() -> bool:           # QA_DEFAULT_MUTED=1 (default): new channels answer @-mentions only
    return _flag("QA_DEFAULT_MUTED", True)


def daily_usd_cap() -> float:          # QA_DAILY_USD: estimated Claude spend cap per UTC day
    return _f("QA_DAILY_USD", 2.0)


def scan_threshold() -> float:         # QA_SCAN_THRESHOLD: min confidence to answer unprompted
    return _f("QA_SCAN_THRESHOLD", 0.75)


def channel_hourly_cap() -> int:       # QA_CHANNEL_HOURLY: max bot replies per channel per rolling hour
    return int(_f("QA_CHANNEL_HOURLY", 6))


def daily_report_cap() -> int:         # QA_DAILY_REPORTS: Xano report runs per UTC day
    return int(_f("QA_DAILY_REPORTS", 30))


def signing_secret() -> str:
    return _s("SLACK_SIGNING_SECRET")


def bot_token() -> str:
    return _s("SLACK_BOT_TOKEN")


def bot_user_id() -> str:              # optional; normally read from the event's authorizations[]
    return _s("SLACK_BOT_USER_ID")


def rules_token() -> str:              # QA_RULES_TOKEN: shared with the #deployment notifier (GET /style-rules)
    return _s("QA_RULES_TOKEN")


def owner_user_id() -> str:           # Vivek: never auto-answered in scan mode
    return _s("QA_OWNER_USER_ID", "U05UJMCHUV6")


def deploy_channel() -> str:           # #deployment (WeWeb staging publish notes)
    return _s("QA_DEPLOY_CHANNEL", "C0AML8KKF4Z")


def blocked_channels() -> set[str]:    # never answer or read here (outside people). Default: #ext-rimal-tulle
    return {c.strip() for c in _s("QA_BLOCKED_CHANNELS", "C0AM6UJHA5A").split(",") if c.strip()}


def team_id() -> str:                  # messages from another workspace (Slack Connect / external users) are ignored
    return _s("QA_TEAM_ID", "T05U8AWH14Z")


def answer_model() -> str:
    return _s("QA_MODEL", "claude-sonnet-5-5")


def triage_model() -> str:
    return _s("QA_TRIAGE_MODEL", "claude-haiku-5-5")


def answer_effort() -> str:
    return _s("QA_EFFORT", "low")


def github_token() -> str:
    return _s("GITHUB_TOKEN")


def github_repos() -> list[str]:
    raw = _s("QA_GITHUB_REPOS", "marthv/tulle_vendor_data_updates,marthv/ww-price-report,marthv/ww-planner-chat")
    return [r.strip() for r in raw.split(",") if r.strip()]


def user_names() -> dict[str, str]:    # QA_USER_NAMES="U05UJMCHUV6=Vivek,U0XXXX=Des" (fallback if users:read missing)
    out = {"U05UJMCHUV6": "Vivek"}
    for pair in _s("QA_USER_NAMES").split(","):
        if "=" in pair:
            k, v = pair.split("=", 1)
            out[k.strip()] = v.strip()
    return out


def state_dir() -> Path:
    """STATE_DIR (a Railway volume, e.g. /data) -> /data if it exists and is writable -> slack_qa/.state."""
    for cand in (_s("STATE_DIR"), "/data"):
        if cand:
            p = Path(cand)
            try:
                p.mkdir(parents=True, exist_ok=True)
                probe = p / ".slack_qa_probe"
                probe.write_text("ok")
                probe.unlink()
                return p
            except OSError:
                continue
    p = Path(__file__).resolve().parent / ".state"
    p.mkdir(parents=True, exist_ok=True)
    return p


# --- v2 (2026-11-20): approvals, dedupe, #feedback watch, roll-up, engine ----------------------------------
# Every capability that can post or write is OFF until its variable is set. Every apply path is a DRY RUN until
# its *_DRY_RUN variable is explicitly 0 (dry run = log + say what would happen; no network write).

def bot_dm_commands() -> bool:         # BOT_DM_COMMANDS=1 (default off): an approver's one-to-one DM with the bot is handled like a mention (owner 2026-12-13)
    return _flag("BOT_DM_COMMANDS", False)


def approvers() -> list[str]:          # QA_APPROVERS="U05UJMCHUV6,U0...": who may press Approve / Reject / Undo
    raw = _s("QA_APPROVERS", owner_user_id())
    return [u.strip() for u in raw.split(",") if u.strip()]


def merge_dry_run() -> bool:           # DEDUPE_DRY_RUN=0 -> Approve calls the Xano merge endpoint for real
    return _dry("DEDUPE_DRY_RUN")


def merge_url() -> str:                # XANO_MERGE_URL: Xano ep578 POST /vendor/merge (api group 3)
    return _s("XANO_MERGE_URL")


def merge_secret() -> str:             # XANO_MERGE_SECRET: that endpoint's `secret` body gate
    return _s("XANO_MERGE_SECRET")


def ops_cards_channel() -> str:        # OPS_CARDS_CHANNEL (owner 2026-12-13): where merge cards, repeated-PDF cards, their "done" notes, the weekly
    return _s("OPS_CARDS_CHANNEL")     # "Duplicate vendors" notice and the sweep summary/review lists go. Empty (default) = each keeps its own channel.
                                       # Set it to the owner's bot DM id (D098L487ZNZ). It only MOVES a feature that is already on; it never turns one on.


def route_ops(base: str) -> str:
    """The channel an ops card feature posts to: its own setting, or OPS_CARDS_CHANNEL when that is set. A feature whose own
    channel is empty stays off (empty in, empty out)."""
    return ops_cards_channel() if base and ops_cards_channel() else base


def is_dm(channel: str) -> bool:
    return bool(channel) and str(channel).startswith("D")


def place_text(channel: str) -> str:
    """How a person is told where something will land: a link for a channel, plain words for a private chat."""
    return "the owner's private chat with me (not this channel)" if is_dm(channel) else f"<#{channel}>"


def ops_notify_user() -> str:          # OPS_NOTIFY_USER (owner 2026-12-13): a Slack user id. Unset = today's behaviour, byte for byte.
    u = _s("OPS_NOTIFY_USER")           # Messages in a bot DM do not notify, so a few ops messages carry one <@id> mention of this person.
    return u if re.fullmatch(r"[UW][A-Z0-9]{2,}", u) else ""


def notify_mention(channel: str) -> str:
    """'<@ID>' only when OPS_NOTIFY_USER is set AND the destination is OPS_CARDS_CHANNEL; '' otherwise (never in a team channel)."""
    u, ops = ops_notify_user(), ops_cards_channel()
    return f"<@{u}>" if u and ops and channel == ops and is_dm(ops) else ""      # a direct message only: a channel (C or G) never gets one


_GATE = {"t": 0.0}
GATE_SECONDS = 30 * 60


def notify_gate(channel: str) -> bool:
    """For standalone cards (duplicate-PDF cards, automatic hides): True at most once per 30 minutes, kept in memory. Only the caller that gets True adds the mention."""
    import time
    if not notify_mention(channel):
        return False
    now = time.time()
    if now - _GATE["t"] < GATE_SECONDS:
        return False
    _GATE["t"] = now
    return True


def dedupe_channel() -> str:           # DEDUPE_CHANNEL: where merge suggestions are posted. Empty = scan never posts
    return route_ops(_s("DEDUPE_CHANNEL"))


def dedupe_max_cards() -> int:         # DEDUPE_MAX_CARDS: suggestions per post (hard max 10). 0 = no scan cards at all
    return max(0, min(10, int(_f("DEDUPE_MAX_CARDS", 10))))


def dedupe_scheduled_scan() -> bool:   # DEDUPE_SCHEDULED_SCAN=0 -> no nightly / weekly scan. ON by default (owner 2026-11-23)
    return _flag("DEDUPE_SCHEDULED_SCAN", True)


def dedupe_max_pages() -> int:         # DEDUPE_MAX_PAGES: Xano read budget (500-row pages) per scan for reference counts
    return int(_f("DEDUPE_MAX_PAGES", 300))


def dedupe_page_delay() -> float:      # seconds between Xano pages during a scan (keeps load off the live app)
    return _f("DEDUPE_PAGE_DELAY", 0.3)


def dedupe_weekly_dow() -> int:        # 0=Mon .. 6=Sun, full scan day (UTC)
    return int(_f("DEDUPE_WEEKLY_DOW", 0))


def dedupe_hour_utc() -> int:          # hour (UTC) the nightly / weekly scan runs; 08 UTC = 3-4am US Eastern
    return int(_f("DEDUPE_HOUR_UTC", 8))


def feedback_channel() -> str:         # FEEDBACK_CHANNEL: #feedback id. Empty = no watching, no roll-up
    return _s("FEEDBACK_CHANNEL")


def feedback_watch() -> bool:          # FEEDBACK_WATCH=1 -> propose fixes in #feedback threads
    return _flag("FEEDBACK_WATCH", False)


def feedback_daily_cap() -> int:       # FEEDBACK_DAILY_CAP: max proposed-fix cards per UTC day
    return int(_f("FEEDBACK_DAILY_CAP", 15))


def detractor_reply() -> bool:         # DETRACTOR_REPLY=1 (default off): draft a reply to a low rating in its #feedback thread (detractor.py)
    return _flag("DETRACTOR_REPLY", False)


def detractor_send_mode() -> str:      # DETRACTOR_REPLY_SEND=test|live; anything else = Approve sends nothing
    v = _s("DETRACTOR_REPLY_SEND").lower()
    return v if v in ("test", "live") else ""


def detractor_test_to() -> str:        # DETRACTOR_REPLY_TEST_TO: the only address test mode sends to
    return _s("DETRACTOR_REPLY_TEST_TO")


def low_ratings_auto() -> bool:        # DETRACTOR_AUTO=1 (default off): alert and draft every low rating (low_ratings.py); needs DETRACTOR_REPLY=1
    return detractor_reply() and _flag("DETRACTOR_AUTO", False)


def auto_since() -> str:               # DETRACTOR_AUTO_SINCE=2026-12-31 or ...T15:00:00Z: older ratings get nothing. Empty = nothing at all
    return _s("DETRACTOR_AUTO_SINCE")


def auto_grace_minutes() -> int:       # DETRACTOR_AUTO_GRACE_MIN: wait this long for Xano's own alert before posting one
    return int(_f("DETRACTOR_AUTO_GRACE_MIN", 15))


def auto_daily_cap() -> int:           # DETRACTOR_AUTO_DAILY_CAP: most drafts (and most alerts of the bot's own) per UTC day
    return int(_f("DETRACTOR_AUTO_DAILY_CAP", 10))


def reply_approvers() -> list[str]:    # REPLY_APPROVERS="U...,U...": who may press Approve / Change. Empty = nobody
    return [u.strip() for u in _s("REPLY_APPROVERS").split(",") if u.strip()]


def detractor_mail_url() -> str:       # DETRACTOR_MAIL_URL: the Xano endpoint that sends the reply
    return _s("DETRACTOR_MAIL_URL")


def detractor_mail_secret() -> str:    # DETRACTOR_MAIL_SECRET: the shared machine secret that endpoint checks
    return _s("DETRACTOR_MAIL_SECRET")


def vendor_edit_dry_run() -> bool:     # VENDOR_EDIT_DRY_RUN=0 -> Approve stages + applies via Xano ep280/ep281
    return _dry("VENDOR_EDIT_DRY_RUN")


def visibility_dry_run() -> bool:     # VISIBILITY_DRY_RUN=0 -> Approve on a hide/unhide card calls Xano ep279
    return _dry("VISIBILITY_DRY_RUN")


def vendor_edit_base() -> str:        # Xano api group 3 (the Tulle Ops bot's staged-edit endpoints)
    return _s("VENDOR_EDIT_BASE", "https://xqtb-2ma7-ijfy.n7e.xano.io/api:aow91bcd")


def vendor_edit_secret() -> str:       # VENDOR_EDIT_SECRET: same `secret` the Tulle Ops bot sends (XANO_API_KEY there)
    return _s("VENDOR_EDIT_SECRET")


def feedback_wrong_pdf() -> bool:       # FEEDBACK_WRONG_PDF=1 (default OFF): the wrong-PDF card in #feedback threads (wrong_pdf.py; needs FEEDBACK_WATCH=1)
    return _flag("FEEDBACK_WRONG_PDF", False)


def wrong_pdf_dry_run() -> bool:        # WRONG_PDF_DRY_RUN=0 -> Approve / Undo on that card calls Xano /pdf/report_hide (NOT CREATED YET)
    return _dry("WRONG_PDF_DRY_RUN")


def pdf_report_secret() -> str:        # PDF_REPORT_SECRET: the wrong-PDF endpoint's own secret (= Xano env tulle_bot_pdf_hide_secret)
    return _s("PDF_REPORT_SECRET")


def feedback_location_fix() -> bool:   # FEEDBACK_LOCATION_FIX=1 (default off): the location card (data_fix.py; needs FEEDBACK_WATCH=1)
    return _flag("FEEDBACK_LOCATION_FIX", False)


def location_fix_dry_run() -> bool:     # LOCATION_FIX_DRY_RUN=0 -> its Approve writes (VENDOR_EDIT_DRY_RUN must be 0 too)
    return _dry("LOCATION_FIX_DRY_RUN")


def feedback_price_card() -> bool:      # FEEDBACK_PRICE_CARD=1 (default off): the price card. Propose only: it has no write
    return _flag("FEEDBACK_PRICE_CARD", False)


def task_dry_run() -> bool:            # TASK_DRY_RUN=0 -> Approve files a GitHub issue
    return _dry("TASK_DRY_RUN")


def task_repo() -> str:
    return _s("TASK_REPO", "marthv/tulle_vendor_data_updates")


def task_github_token() -> str:        # TASK_GITHUB_TOKEN: issues:write only. Kept apart from the read-only GITHUB_TOKEN
    return _s("TASK_GITHUB_TOKEN")


def merge_queue_dm() -> bool:         # MERGE_QUEUE_DM=1 -> merge-queue waiting / resumed / finished notes go to the owner's DM
    return _flag("MERGE_QUEUE_DM", False)


def queue_note_target(channel: str, thread_ts: str | None = None) -> tuple[str, str | None]:
    """Where a merge-queue note goes. A channel note moves to the owner's DM (no thread); a note already in a DM stays."""
    if merge_queue_dm() and owner_user_id() and not str(channel or "").startswith("D"):
        return owner_user_id(), None
    return channel, thread_ts


def rollup_enabled() -> bool:          # ROLLUP_ENABLED=1 -> daily #feedback roll-up by venue
    return _flag("ROLLUP_ENABLED", False)


def rollup_target() -> str:            # ROLLUP_CHANNEL: default = the owner's DM with the bot (a draft for review)
    return _s("ROLLUP_CHANNEL", owner_user_id())


def rollup_hour_utc() -> int:
    return int(_f("ROLLUP_HOUR_UTC", 13))


def scheduler_enabled() -> bool:       # QA_SCHEDULER=1 -> run the in-process scheduler (dedupe + roll-up)
    return _flag("QA_SCHEDULER", False)


def engine_url() -> str:               # EXP_ENGINE_URL: http://experiments-engine.railway.internal:8080
    return _s("EXP_ENGINE_URL")


def engine_key() -> str:               # EXP_API_KEY (reference the engine service's variable)
    return _s("EXP_API_KEY")


def feedback_daily_usd() -> float:     # FEEDBACK_DAILY_USD: #feedback fix calls' own budget, inside QA_DAILY_USD
    return _f("FEEDBACK_DAILY_USD", 0.5)


def feedback_page_budget() -> int:     # pages read to count references on a duplicate reported in #feedback
    return int(_f("FEEDBACK_PAGE_BUDGET", 60))


def merge_card_fast() -> bool:         # MERGE_CARD_FAST=1: "@Tulle Bot merge X into Y" counts PDFs with one filtered read
    # instead of paging all of t10/t36 (60 pages, ~1 min per card, minutes when several arrive together), and the price
    # check gives a slow Xano read more time (20 s, then 30 s; 90 s per card) before it says "can't compute". Off = as before.
    return _flag("MERGE_CARD_FAST", False)


def ondemand_scan_cooldown_min() -> int:
    return int(_f("DEDUPE_ONDEMAND_COOLDOWN_MIN", 30))


def stale_apply_min() -> int:          # an apply/undo still "in progress" after this long is marked unknown at start-up
    # never shorter than a merge can take (its 300 s timeout) plus two minutes
    return max(int(_f("QA_STALE_APPLY_MIN", 10)), int(merge_timeout() // 60) + 2)


def merge_timeout() -> float:
    return _f("XANO_MERGE_TIMEOUT", 300)     # a merge plans, locks, writes and rebuilds; measured previews alone 14-65 s


def merge_recheck_grace() -> float:    # seconds after Approve during which "no merge recorded" proves nothing (the
    return _f("XANO_MERGE_RECHECK_GRACE", 120)  # request may not have reached Xano yet; ep578 v3 takes its lock first)


def feedback_venue_requests() -> bool:  # FEEDBACK_VENUE_REQUESTS=0 turns off the "Venue not in Tulle" triage (needs FEEDBACK_WATCH=1)
    return _flag("FEEDBACK_VENUE_REQUESTS", True)


def asked_for_list() -> bool:        # ASKED_FOR_LIST=1: the Monday digest's asked-for list reads the lookup log too, and venue
    return _flag("ASKED_FOR_LIST", False)   # requests make no add-vendor card (only while TREND_DIGEST_CHANNEL is set)


def trend_digest_channel() -> str:     # TREND_DIGEST_CHANNEL: where the weekly #feedback trend digest goes. Empty = off
    base = _s("TREND_DIGEST_CHANNEL")
    return _s("FEEDBACK_TRENDS_CHANNEL") if base and _s("FEEDBACK_TRENDS_CHANNEL") else base   # FEEDBACK_TRENDS_CHANNEL (2026-12-13) moves it, never turns it on


def trend_digest_dow() -> int:         # 0=Mon .. 6=Sun (UTC)
    return int(_f("TREND_DIGEST_DOW", 0))


def trend_digest_hour_utc() -> int:    # 14 UTC = 9-10am US Eastern
    return int(_f("TREND_DIGEST_HOUR_UTC", 14))


def trend_digest_configured() -> bool:   # what the scheduler needs before it can ever post the weekly digest
    return bool(trend_digest_channel() and feedback_channel() and 0 <= trend_digest_dow() <= 6
                and trend_digest_hour_utc() <= 23)


def asked_for_list_will_post() -> bool:  # will the Monday list really go out? Only then is a venue request's card dropped
    return (asked_for_list() and enabled() and scheduler_enabled() and trend_digest_configured()
            and bool(re.fullmatch(r"[UW][A-Z0-9]{2,}", owner_user_id())))     # held names need the owner's DM


def trend_digest_max_pages() -> int:   # conversations.history pages (200 messages each) read per digest
    return int(_f("TREND_DIGEST_MAX_PAGES", 10))


# --- merge approval queue (owner 2026-11-28: "the fact that these are one at a time is not ideal") -----------------------
def merge_queue() -> bool:             # MERGE_QUEUE unset/0 (default, owner-approved plan 2026-11-28): Approve while a merge runs is
    return _flag("MERGE_QUEUE", False)  # refused by ep578 as before (no queue). MERGE_QUEUE=1 switches the queue on.


def slack_domain() -> str:            # the workspace in card links: https://<domain>.slack.com/archives/... (QA 2026-11-29: a bare slack.com link
    d = re.sub(r"[^a-z0-9-]", "", _s("SLACK_WORKSPACE_DOMAIN", "tulletogether").lower())   # may open in the wrong workspace)
    return d or "tulletogether"


def merge_lists() -> bool:             # MERGE_LISTS=1 (default OFF, owner-approved 2026-11-29): "@Tulle Bot merge list <name>" exists. Off = the
    return _flag("MERGE_LISTS", False)  # command is unknown. Needs MERGE_QUEUE=1 and MERGE_QUEUE_VERIFY on: a list never skips the safety path.


def founder_direct_actions() -> bool:  # FOUNDER_DIRECT_ACTIONS=1 (default off): a founder's request is applied without a second
    return _flag("FOUNDER_DIRECT_ACTIONS", False)   # click (founder_actions.py); off = every request is a card, as before


def founder_ids() -> list[str]:      # FOUNDER_SLACK_IDS="U..,U..,U..": owner, Des, Kate. Default: the owner only.
    return [u.strip() for u in _s("FOUNDER_SLACK_IDS", owner_user_id()).split(",") if u.strip()]


def pin_alert() -> bool:               # PIN_ALERT=1 (default off): the scheduler checks daily that the live Xano functions are still the
    return _flag("PIN_ALERT", False)   # copies the merge checks expect, and messages the owner once when they are not


def pin_alert_hour_utc() -> int:       # PIN_ALERT_HOUR_UTC
    return int(_f("PIN_ALERT_HOUR_UTC", 13))


def merge_queue_keep_going() -> bool:  # MERGE_QUEUE_KEEP_GOING=1 (default OFF, owner 2026-12-26: "it's very halting"): a doubt about ONE pair where nothing
    return _flag("MERGE_QUEUE_KEEP_GOING", False)   # was sent (before-check failed / could not run, restart mid-check, price answer moved) no longer stops the queue


def merge_queue_verify() -> bool:      # MERGE_QUEUE_VERIFY=0: queued merges are not checked after they apply (tests / emergencies only)
    return _flag("MERGE_QUEUE_VERIFY", True)


# --- merge speed (owner 2026-11-29 "make merges faster without weakening safety"; both flags default OFF = behaviour as before) ---
def merge_check_fast() -> bool:        # MERGE_CHECK_FAST=1: the before/after checker reads in parallel, waits for the rebuild with a short
    return _flag("MERGE_CHECK_FAST", False)   # quiet window first, and if that first look FAILS it waits the full window and looks again


def merge_check_quiet() -> int:        # seconds of "no rebuild write" the fast first look needs (the full window is 60 s)
    return max(10, int(_f("MERGE_CHECK_QUIET", 20)))


def merge_price_retry() -> bool:       # MERGE_PRICE_RETRY=1: a card whose price check failed on a slow/dropped Xano read tries once more by itself
    return _flag("MERGE_PRICE_RETRY", False)


# --- auto-merge of the bot's own scan pairs (owner 2026-11-29: "autonomy must increase"; default OFF) ---
def merge_auto() -> bool:              # MERGE_AUTO=1: a pair found by the scheduled scan that passes EVERY strict rule, has a price check of exactly
    return _flag("MERGE_AUTO", False)  # "ok" (no alert) and a clean PDF check is applied without a click, through the same checked queue.


def dedupe_sweep() -> bool:            # DEDUPE_SWEEP=1 (default OFF): "@Tulle Bot sweep duplicates" exists (dedupe_sweep.py). Off = the command is unknown.
    return _flag("DEDUPE_SWEEP", False)


def dedupe_sweep_max() -> int:         # DEDUPE_SWEEP_MAX: automatic merges a sweep may make per UTC day. 0 / unset / junk = dry run (list only)
    try:
        return min(SWEEP_MAX_CEILING, max(0, int(_s("DEDUPE_SWEEP_MAX", "0"))))      # F4: never above 50 in code, whatever the variable says
    except ValueError:
        return 0


SWEEP_MAX_CEILING = 50


def dedupe_sweep_pause() -> float:     # DEDUPE_SWEEP_PAUSE: seconds between the sweep's price checks (default 2), so people's clicks and the site are not starved
    v = _f("DEDUPE_SWEEP_PAUSE", 2)
    return 2.0 if v != v else max(0.0, min(60.0, float(v)))


def dedupe_sweep_scan_max() -> int:    # DEDUPE_SWEEP_SCAN_MAX: most groups one sweep builds cards for (default 2000)
    return max(1, int(_f("DEDUPE_SWEEP_SCAN_MAX", 2000)))


SWEEP_DM_MAX_CEILING = 30


def sweep_progress() -> bool:          # SWEEP_PROGRESS (default ON): the sweep logs a heartbeat line every few groups and skips a group whose build fails instead of stopping. Changes no merge rule.
    return _flag("SWEEP_PROGRESS", True)


def sweep_progress_dm() -> bool:       # SWEEP_PROGRESS_DM (default ON): short progress messages to whoever started the sweep (start, about every 10 minutes or 10%, final). Never merges anything.
    return _flag("SWEEP_PROGRESS_DM", True)


def _safe_int(name: str, default: int) -> int:
    v = _f(name, default)
    try:
        return int(v) if v == v and abs(v) != float("inf") else default       # "nan", "inf", "1e999" -> the default
    except (TypeError, ValueError, OverflowError):
        return default


def sweep_log_every() -> int:          # SWEEP_LOG_EVERY: one heartbeat log line per this many groups (default 10)
    return max(1, _safe_int("SWEEP_LOG_EVERY", 10))


def sweep_dm_minutes() -> float:       # SWEEP_DM_MINUTES: longest gap between progress messages (default 10)
    v = _f("SWEEP_DM_MINUTES", 10)
    return 10.0 if v != v else max(1.0, min(120.0, float(v)))


def sweep_dm_max() -> int:             # SWEEP_DM_MAX: most progress messages one sweep sends before its final one (default 12)
    return max(0, min(SWEEP_DM_MAX_CEILING, _safe_int("SWEEP_DM_MAX", 12)))


def sweep_resume() -> bool:            # SWEEP_RESUME (default OFF): after a restart the next sweep adopts the cards the cut-off sweep already built (instead of putting them away and rebuilding)
    return _flag("SWEEP_RESUME", False)


def sweep_resume_max_age_h() -> float: # SWEEP_RESUME_MAX_AGE_H: adopted cards older than this are put away and rebuilt (default 12)
    v = _f("SWEEP_RESUME_MAX_AGE_H", 12)
    return 12.0 if v != v else max(0.5, min(72.0, float(v)))


def merge_auto_max_price_pct() -> float:   # owner 2026-11-29: also auto-merge when every headline price change for couples is under this % (default 10)
    v = _f("MERGE_AUTO_MAX_PRICE_PCT", 10)          # owner QA 2026-12-13 (M4): never above 10 in code; NaN -> 10
    return 10.0 if v != v else max(0.0, min(10.0, float(v)))


def merge_auto_daily_cap() -> int:     # at most this many auto-merges per UTC day (default 10); 0 = none
    return max(0, int(_f("MERGE_AUTO_DAILY_CAP", 10)))


# When merges must not start (PILOT_RUNBOOK.md): :10-:20 past every hour (hourly sync) and 09:30-10:00 UTC (nightly rebuild).
# "HH:MM-HH:MM" or "*:MM-*:MM" (every hour), comma-separated, UTC, end exclusive. MERGE_QUIET_WINDOWS=off = none.
QUIET_DEFAULT = "*:10-*:20=the hourly sync,07:50-08:20=the early-morning job,09:30-10:00=the nightly rebuild"


def merge_quiet_windows() -> list[tuple[str, str, str]]:
    raw = os.environ.get("MERGE_QUIET_WINDOWS")
    raw = QUIET_DEFAULT if raw is None else raw.strip()
    if raw.lower() in ("", "0", "off", "none", "no"):
        return []
    out = []
    for part in raw.split(","):
        span, _, label = part.partition("=")
        a, _, b = span.strip().partition("-")
        if a and b:
            out.append((a.strip(), b.strip(), label.strip() or "a quiet window"))
    return out


def merge_hold() -> str:               # MERGE_HOLD="<why>" (e.g. a PDF batch job is running): queued merges wait. Empty = none
    return _s("MERGE_HOLD")


def merge_list_small_price_ok() -> bool:   # MERGE_LIST_SMALL_PRICE_OK=1: merge lists also merge pairs whose only price change is a headline
    return _flag("MERGE_LIST_SMALL_PRICE_OK", False)  # move under MERGE_AUTO_MAX_PRICE_PCT (same rule as auto-merge). Off by default.


# --- vendor submission review buttons (vendor_review.py; shares vendor_review_core.py at the repo root) -----------------
def vendor_review_slack() -> bool:     # VENDOR_REVIEW_SLACK=1 -> the bot posts review cards for new pending submissions. OFF by default.
    return _flag("VENDOR_REVIEW_SLACK", False)


def vendor_review_channel() -> str:    # #tulle-vendors (private); the bot must be a member
    return _s("VENDOR_REVIEW_CHANNEL", "C0BQF1ALZFH")


def vendor_reviewers() -> list[str]:   # VENDOR_REVIEWERS="U...,U...": who may press Approve / Reject / Undo (default = QA_APPROVERS)
    raw = _s("VENDOR_REVIEWERS")
    return [u.strip() for u in raw.split(",") if u.strip()] if raw else approvers()


def vendor_review_max_cards() -> int:  # cards posted per poll (a flood guard)
    return int(_f("VENDOR_REVIEW_MAX_CARDS", 5))


def vendor_review_max_age_h() -> float:   # only submissions newer than this get a card (no backlog flood when first switched on)
    return _f("VENDOR_REVIEW_MAX_AGE_H", 72.0)


# --- upload comparison message (upload_compare.py): one information-only message per new pending PDF upload ------------
def upload_compare_slack() -> bool:    # UPLOAD_COMPARE_SLACK=1 -> the bot posts the comparison message. OFF by default.
    return _flag("UPLOAD_COMPARE_SLACK", False)


def upload_compare_channel() -> str:   # UPLOAD_COMPARE_CHANNEL: where it posts. No default: empty = never posts.
    return _s("UPLOAD_COMPARE_CHANNEL")


def upload_compare_write() -> bool:    # UPLOAD_COMPARE_WRITE=1 -> the result is also saved on the upload's own row (table 6
    return _flag("UPLOAD_COMPARE_WRITE", False)   # bot_* columns, Xano ep599 upload/bot_check). OFF by default. Works without Slack.


def upload_compare_max_per_poll() -> int:   # a flood guard
    return int(_f("UPLOAD_COMPARE_MAX_PER_POLL", 5))


def upload_compare_max_age_h() -> float:    # only uploads newer than this get a message (no backlog flood when first switched on)
    return _f("UPLOAD_COMPARE_MAX_AGE_H", 72.0)


def upload_compare_drive_retry_s() -> float:   # how often to look again for a file that has reached Drive (md5 follow-up reply)
    return _f("UPLOAD_COMPARE_DRIVE_RETRY_S", 600.0)


def upload_compare_sheet_url() -> str:      # optional link to Kate's sheet, shown as "next step". Empty = no link.
    return _s("UPLOAD_COMPARE_SHEET_URL")


# --- exact-copy PDFs shown twice on one venue page (dup_pdf_proposals.py): one proposal card per venue ----------------
def dup_pdf_slack() -> bool:           # DUP_PDF_PROPOSALS_SLACK=1 -> the bot posts the proposals. OFF by default.
    return _flag("DUP_PDF_PROPOSALS_SLACK", False)


def dup_pdf_channel() -> str:          # DUP_PDF_PROPOSALS_CHANNEL: where the cards go. No default: empty = never posts.
    return route_ops(_s("DUP_PDF_PROPOSALS_CHANNEL"))      # OPS_CARDS_CHANNEL moves it (see ops_cards_channel)


def dup_pdf_max_per_run() -> int:      # cards per run (a flood guard)
    return int(_f("DUP_PDF_PROPOSALS_MAX_PER_RUN", 3))


def dup_pdf_interval_h() -> float:     # hours between runs (a run reads the whole PDF table)
    return _f("DUP_PDF_PROPOSALS_INTERVAL_H", 6.0)


def dup_pdf_auto_hide() -> bool:       # DUP_PDF_AUTO_HIDE=1: the bot hides a byte-identical copy on the SAME listing WITHOUT a click (owner 2026-12-09). OFF by default.
    return _flag("DUP_PDF_AUTO_HIDE", False)


def dup_pdf_auto_hide_daily_cap() -> int:   # at most this many automatic hides per UTC day (default 10); 0 = none
    return max(0, int(_f("DUP_PDF_AUTO_HIDE_DAILY_CAP", 10)))


def pdf_hide_dry_run() -> bool:        # PDF_HIDE_DRY_RUN: stays on until a single-listing PDF-hide endpoint exists (see dup_pdf_proposals.py)
    return _dry("PDF_HIDE_DRY_RUN")


# --- automatic PDF fingerprints for table 10 (fingerprint_fill.py, owner 2026-12-13) --------------------------------
def pdf_fingerprint_fill() -> bool:    # PDF_FINGERPRINT_FILL=1 -> fill drive_md5 / drive_size / drive_file_id on table-10 rows that lack them. OFF by default.
    return _flag("PDF_FINGERPRINT_FILL", False)


def pdf_fingerprint_dry_run() -> bool:  # PDF_FINGERPRINT_DRY_RUN=0 -> really write. Fails closed: unset / a typo = read and log only.
    return _dry("PDF_FINGERPRINT_DRY_RUN")


def pdf_fingerprint_interval_h() -> float:   # hours between runs
    return _f("PDF_FINGERPRINT_INTERVAL_H", 6.0)


def pdf_fingerprint_max_per_run() -> int:    # rows read (and written) per run
    return max(0, int(_f("PDF_FINGERPRINT_MAX_PER_RUN", 25)))


def upload_compare_stored_md5() -> bool:     # UPLOAD_COMPARE_STORED_MD5=1 -> the upload check also looks the file's md5 up in table 10's stored fingerprints, all venues. OFF by default.
    return _flag("UPLOAD_COMPARE_STORED_MD5", False)

# --- weekly funnel messages for the team channel (funnels.py, owner 2026-12-13). Both OFF by default. ------------------
def funnel_channel() -> str:           # WEEKLY_FUNNEL_CHANNEL: where both funnel messages go (the team channel, C06UB2V74GG). Empty = neither posts.
    return _s("WEEKLY_FUNNEL_CHANNEL")


def weekly_email_funnel() -> bool:     # WEEKLY_EMAIL_FUNNEL=1 -> the weekly email funnel message
    return _flag("WEEKLY_EMAIL_FUNNEL", False)


def weekly_ad_funnel() -> bool:        # WEEKLY_AD_FUNNEL=1 -> the weekly ad funnel message
    return _flag("WEEKLY_AD_FUNNEL", False)


def funnel_dow() -> int:               # 0=Mon .. 6=Sun (UTC)
    return int(_f("FUNNEL_DOW", 0))


def funnel_hour_utc() -> int:          # 14 UTC = 9-10am US Eastern
    return int(_f("FUNNEL_HOUR_UTC", 14))


def email_funnel_brevo() -> bool:      # EMAIL_FUNNEL_BREVO=1 -> read sent / delivered / opened / clicked from Brevo (needs BREVO_API_KEY). OFF: those lines say "not connected".
    return _flag("EMAIL_FUNNEL_BREVO", False)


def brevo_api_key() -> str:            # BREVO_API_KEY: not set on this service today (read-only key is enough)
    return _s("BREVO_API_KEY")


def ad_funnel_meta() -> bool:          # AD_FUNNEL_META=1 -> read spend / clicks from the Meta Marketing API (needs the two settings below). OFF: spend lines say "not connected".
    return _flag("AD_FUNNEL_META", False)


def meta_ads_token() -> str:           # META_ADS_TOKEN: a read-only (ads_read) token. Not set on this service today.
    return _s("META_ADS_TOKEN")


def meta_api_version() -> str:         # META_API_VERSION. Default v25.0 = the latest Marketing API version in Meta's own version table
    return _s("META_API_VERSION", "v25.0")    # (developers.facebook.com/docs/graph-api/changelog/versions, read 2026-12-13; that page also lists Graph API v26.0
                                              # and a docs example uses v27.0, so check it again before relying on this)


def meta_ad_account_id() -> str:       # META_AD_ACCOUNT_ID: digits only or act_<digits>
    return _s("META_AD_ACCOUNT_ID")


# --- the open bot (owner 2026-12-29: "tullebot open and available for use") -------------------------------------
def bot_open() -> bool:             # BOT_OPEN=1 (default off): the request kinds in open_asks.py. Unset = the bot as before.
    return _s("BOT_OPEN") == "1"


def bot_ask() -> bool:              # BOT_ASK=1 (default off): count and Mixpanel questions read into a form (ask.py)
    return _s("BOT_ASK") == "1"


def ask_effort() -> str:            # QA_ASK_EFFORT: effort of the question-to-form call (owner 2026-12-30: medium)
    return _s("QA_ASK_EFFORT", "medium")


def couple_send_mode() -> str:      # COUPLE_EMAIL_SEND=test|live; anything else = Approve on an email draft sends nothing
    v = _s("COUPLE_EMAIL_SEND").lower()
    return v if v in ("test", "live") else ""


def couple_mail_url() -> str:       # COUPLE_MAIL_URL / _SECRET: ready/couple_email_endpoint.xs (NOT CREATED)
    return _s("COUPLE_MAIL_URL")


def couple_mail_secret() -> str:
    return _s("COUPLE_MAIL_SECRET")


def brevo_stats_url() -> str:       # BREVO_STATS_URL / _SECRET: ready/brevo_stats_endpoint.xs (NOT CREATED)
    return _s("BREVO_STATS_URL")


def brevo_stats_secret() -> str:
    return _s("BREVO_STATS_SECRET")
