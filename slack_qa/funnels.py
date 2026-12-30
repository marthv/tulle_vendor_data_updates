"""Two weekly messages for the team channel (owner 2026-12-13): an email funnel and an ad funnel.

Both are OFF by default (WEEKLY_EMAIL_FUNNEL, WEEKLY_AD_FUNNEL) and post only when WEEKLY_FUNNEL_CHANNEL is set.
Everything is read-only. Where a data source is not connected, the message says so on the line it affects; nothing
is guessed and no number is invented.

Data sources this service has today: Xano (users table 1, payment log table 16) through the read-only client.
NOT connected today: Brevo (needs BREVO_API_KEY + EMAIL_FUNNEL_BREVO=1), Meta ads (needs META_ADS_TOKEN +
META_AD_ACCOUNT_ID + AD_FUNNEL_META=1). Mixpanel is not used here at all.

Known limits (also printed in each message footer):
  * The payment log has no Stripe session id, so a payment is matched to an account (Client_Reference_ID), never to
    one checkout. An ad payer is an account that carries an ad tag (utm / fbclid saved at sign-up) and paid in the week,
    whenever it signed up. Accounts with no tag but a landing page under /lp/ may also have come from an ad: they are
    counted only in the high end of every range.
  * No row says which email led to a payment, so "paid" for email is not matched at all.
Internal accounts (the team's emails and ids from reports.is_internal) are left out of every number.
"""
from __future__ import annotations

import datetime as dt
import logging

import requests

import config
import reports

log = logging.getLogger("slack_qa.funnels")
DAY = 86400000
USER_TABLE, PAY_TABLE = 1, 16
AD_SOURCES = {"meta", "ig", "fb", "facebook", "instagram"}
AD_MEDIUMS = {"paid_social", "paid-social", "paid", "cpc"}
BREVO_URL = "https://api.brevo.com/v3/smtp/statistics/aggregatedReport"
META_URL = "https://graph.facebook.com/{version}/act_{acct}/insights"
FAILED = "failed"           # a key is set but the call did not work: the message says "could not reach", not "key missing"


# ---- windows and small formatting helpers -------------------------------------------------------------------------------
def windows(now_ms: int) -> tuple[tuple[int, int], tuple[int, int]]:
    """(this week, the week before): 7 whole UTC days each, ending at the last midnight (today is not counted), and the 7
    whole days before that. Half-open [start, end): the two never share a day."""
    today = now_ms - now_ms % DAY
    return (today - 7 * DAY, today), (today - 14 * DAY, today - 7 * DAY)


def _day(ms: int) -> str:
    return dt.datetime.fromtimestamp(ms / 1000, dt.timezone.utc).strftime("%Y-%m-%d")


def _label(win: tuple[int, int]) -> str:
    a = dt.datetime.fromtimestamp(win[0] / 1000, dt.timezone.utc)
    b = dt.datetime.fromtimestamp((win[1] - 1) / 1000, dt.timezone.utc)
    return f"{a:%b} {a.day} to {b:%b} {b.day}"


def money(v: float) -> str:
    return f"${v:,.0f}"


def money2(v: float) -> str:
    return f"${v:,.2f}"


def rng(lo, hi, fmt=str) -> str:
    """A range as plain words; one number when both ends are the same."""
    return fmt(lo) if lo == hi else f"{fmt(lo)} to {fmt(hi)}"


def vs(cur, prev, fmt=str) -> str:
    """'(week before: 12, up 20%)' for a single number; no percentage when the week before was zero or unknown."""
    if prev is None:
        return "(week before: not available)"
    if not prev:
        return f"(week before: {fmt(prev)})"
    ch = (cur - prev) / prev * 100
    word = "no change" if round(ch) == 0 else (f"up {abs(round(ch))}%" if ch > 0 else f"down {abs(round(ch))}%")
    return f"(week before: {fmt(prev)}, {word})"


def vs_range(prev_lo, prev_hi, fmt=str) -> str:
    return "(week before: " + ("not available" if prev_lo is None else rng(prev_lo, prev_hi, fmt)) + ")"


# ---- Xano side: sign-ups and payers by ad tag ---------------------------------------------------------------------------
def _lc(v) -> str:
    return str(v or "").strip().lower()


def ad_tagged(u: dict) -> bool:
    """An ad tag saved on the account: a Meta/Instagram source, a paid medium, or a Facebook click id."""
    return _lc(u.get("utm_source")) in AD_SOURCES or _lc(u.get("utm_medium")) in AD_MEDIUMS or bool(_lc(u.get("fbclid")))


def maybe_ad(u: dict) -> bool:
    """No tag, but it landed on an ad landing page (/lp/...): may be an ad sign-up whose tag was lost. High end only."""
    return not ad_tagged(u) and "/lp/" in _lc(u.get("landing_page"))


def _uid(v) -> int:
    try:
        return int(str(v or "").strip() or 0)
    except ValueError:
        return 0


def ad_numbers(users: list[dict], pays: list[dict], win: tuple[int, int]) -> dict:
    """Sign-ups created in the window and distinct payers / money paid in the window, each as (low, high)."""
    by_id = {int(u["id"]): u for u in users if str(u.get("id") or "").isdigit()}
    real = lambda u: not reports.is_internal(u.get("id"), u.get("email"))
    su = [u for u in users if win[0] <= (u.get("created_at") or 0) < win[1] and real(u)]
    su_lo = sum(1 for u in su if ad_tagged(u))
    su_hi = su_lo + sum(1 for u in su if maybe_ad(u))
    payers_lo, payers_hi, rev_lo, rev_hi = set(), set(), 0.0, 0.0
    n_lo = n_hi = 0
    for p in pays:
        t = reports.pay_time(p)
        uid = _uid(p.get("Client_Reference_ID"))
        u = by_id.get(uid)
        if not (win[0] <= t < win[1]) or not u or not real(u):
            continue
        amt = float(p.get("Amount") or 0)
        if ad_tagged(u):
            payers_lo.add(uid); rev_lo += amt; n_lo += 1
        if ad_tagged(u) or maybe_ad(u):
            payers_hi.add(uid); rev_hi += amt; n_hi += 1
    return {"signups": (su_lo, su_hi), "payers": (len(payers_lo), len(payers_hi)), "rev": (rev_lo, rev_hi), "npay": (n_lo, n_hi)}


# ---- Meta (stub behind AD_FUNNEL_META) -----------------------------------------------------------------------------------
def fetch_meta(token: str, account: str, win: tuple[int, int], http=None) -> dict | None:
    """{"spend": dollars, "link_clicks": n} for the window from the Marketing API insights, or None on any problem.
    The token travels in the Authorization header, never in the URL (URLs end up in logs)."""
    http = http or requests
    acct = str(account).replace("act_", "").strip()
    if not token or not acct.isdigit():
        return None
    since, until = _day(win[0]), _day(win[1] - 1)       # inclusive dates: 7 whole days
    try:
        r = http.get(META_URL.format(acct=acct, version=config.meta_api_version()), timeout=30, headers={"Authorization": f"Bearer {token}"},
                     params={"fields": "spend,inline_link_clicks", "time_range": f'{{"since":"{since}","until":"{until}"}}', "level": "account"})
        if r.status_code != 200:
            log.warning("meta insights -> HTTP %s", r.status_code)
            return None
        rows = (r.json() or {}).get("data") or []
        row = rows[0] if rows else {}
        return {"spend": float(row.get("spend") or 0), "link_clicks": int(float(row.get("inline_link_clicks") or 0))}
    except Exception as e:  # noqa: BLE001 - a failed read must not stop the message
        log.warning("meta insights failed: %s", type(e).__name__)
        return None


def build_ads(users, pays, now_ms: int, meta=None) -> str:
    """meta = (this week, week before) dicts from fetch_meta, or None when Meta is not connected."""
    this, prev = windows(now_ms)
    a, b = ad_numbers(users, pays, this), ad_numbers(users, pays, prev)
    lines = [f"*Ads: last 7 days* ({_label(this)}, whole days), against the week before"]
    cur_m, prev_m = (meta if isinstance(meta, tuple) else (None, None))
    import os
    if os.environ.get("DIGEST_ACTION", "").strip().lower() in ("1", "true", "yes", "on"):
        return _action_ads(a, cur_m, prev_m, _label(this), b)
    if cur_m is not None:
        lines.append(f"• Spent: {money(cur_m['spend'])} {vs(cur_m['spend'], None if prev_m is None else prev_m['spend'], money)}")
        lines.append(f"• Link clicks: {cur_m['link_clicks']:,} {vs(cur_m['link_clicks'], None if prev_m is None else prev_m['link_clicks'], lambda v: f'{v:,}')}")
    elif meta == FAILED:
        lines.append("• Spent and link clicks: could not reach Meta this time (the token is set, the call failed)")
    else:
        lines.append("• Spent and link clicks: not connected yet (the Meta ads token is missing)")
    lines.append(f"• Sign-ups from ads: {rng(*a['signups'])} {vs_range(*b['signups'])}")
    if cur_m is not None and cur_m["spend"] > 0:
        lo, hi = a["signups"]
        if hi == 0:
            lines.append("• Cost per sign-up: no sign-ups matched to ads")
        elif lo == 0:                       # the low end has no sign-ups, so there is no upper limit on the cost
            lines.append(f"• Cost per sign-up: at least {money2(cur_m['spend'] / hi)} (no sign-up has an ad tag yet, so the top is unknown)")
        else:
            lines.append(f"• Cost per sign-up: {rng(cur_m['spend'] / hi, cur_m['spend'] / lo, money2)}")
    else:
        lines.append("• Cost per sign-up: needs the spend figure")
    lines.append(f"• People who paid: {rng(*a['payers'])} {vs_range(*b['payers'])}")
    lines.append(f"• Money from them: {rng(a['rev'][0], a['rev'][1], money)} {vs_range(b['rev'][0], b['rev'][1], money)}")
    if cur_m is not None and cur_m["spend"] > 0:
        r = [v / cur_m["spend"] for v in a["rev"]]
        lines.append(f"• Money back for each $1 spent: {rng(r[0], r[1], money2)}")
    else:
        lines.append("• Money back for each $1 spent: needs the spend figure")
    lines.append("_How to read it: sign-ups and payers are matched by the ad tag saved on the account, so the low end counts "
                 "tagged accounts only and the high end adds people who came through an ad page without a tag. The payment log "
                 "has no Stripe session id, so a payer is matched to an account, not to one checkout; payers may have signed up "
                 "earlier. Days are UTC for sign-ups and payments; Meta's numbers use the ad account's own time zone. Team "
                 "accounts are left out. Tulle Bot (automated, read-only)._")
    return "\n".join(lines)


def _action_ads(a: dict, cur_m, prev_m, span: str, old: dict) -> str:
    """DIGEST_ACTION=1 (owner 2026-12-29: "the old one was good, just much less content"): the dates, then six figures with
    the week before beside each. A figure that cannot be worked out says why in three words. Spend of zero: one line."""
    was = lambda text: f" (week before {text})"
    spend0 = None if prev_m is None else prev_m["spend"]
    before = "not read" if spend0 is None else money(spend0)
    if cur_m is not None and cur_m["spend"] <= 0:
        line = f"*Ads, {span}:* $0 spent{was(before)}. Sign-ups with an ad mark: {rng(*a['signups'])}{was(rng(*old['signups']))}."
        if a["npay"][1]:            # never drop money that did come in
            line += f" Payments from them: {rng(*a['npay'])}, {rng(*a['rev'], money)}."
        return line

    def per(num, den, spend):
        """spend (or money) divided by the sign-ups, low and high; three words when it cannot be worked out."""
        if spend is None:
            return "spend not read"
        if den[1] == 0:
            return "no ad sign-ups"
        if num is None:                 # cost: fewest sign-ups gives the highest cost
            if spend <= 0:
                return "nothing was spent"
            return f"at least {money2(spend / den[1])}" if den[0] == 0 else rng(spend / den[1], spend / den[0], money2)
        if den[0] == 0:
            return f"at least {money2(num[0] / den[1])}"
        low, high = sorted((num[0] / den[1], num[1] / den[0]))
        return rng(low, high, money2)

    spend = None if cur_m is None else cur_m["spend"]
    return "\n".join([
        f"*Ads, {span}*",
        f"• Spent: {'Meta not read' if spend is None else money(spend)}{was(before)}",
        f"• Sign-ups: {rng(*a['signups'])}{was(rng(*old['signups']))}",
        f"• Payments: {rng(*a['npay'])}{was(rng(*old['npay']))}",
        f"• Money made: {rng(*a['rev'], money)}{was(rng(*old['rev'], money))}",
        f"• Cost / sign-up: {per(None, a['signups'], spend)}{was(per(None, old['signups'], spend0))}",
        f"• Revenue / sign-up: {per(a['rev'], a['signups'], 0)}{was(per(old['rev'], old['signups'], 0))}",
    ])


# ---- Brevo (stub behind EMAIL_FUNNEL_BREVO) ---------------------------------------------------------------------------------
def fetch_brevo(key: str, win: tuple[int, int], http=None) -> dict | None:
    """{"sent","delivered","opened","clicked"} (people, not events) for the window, or None. Brevo's aggregated report
    covers the emails sent through its transactional channel only."""
    if not key:
        return None
    http = http or requests
    try:
        r = http.get(BREVO_URL, timeout=30, headers={"api-key": key, "accept": "application/json"},
                     params={"startDate": _day(win[0]), "endDate": _day(win[1] - 1)})
        if r.status_code != 200:
            log.warning("brevo report -> HTTP %s", r.status_code)
            return None
        d = r.json() or {}
        return {"sent": int(d.get("requests") or 0), "delivered": int(d.get("delivered") or 0),
                "opened": int(d.get("uniqueOpens") or 0), "clicked": int(d.get("uniqueClicks") or 0)}
    except Exception as e:  # noqa: BLE001
        log.warning("brevo report failed: %s", type(e).__name__)
        return None


def paid_this_week(users, pays, win) -> tuple[int, float]:
    by_id = {int(u["id"]): u for u in users if str(u.get("id") or "").isdigit()}
    ids, rev = set(), 0.0
    for p in pays:
        uid = _uid(p.get("Client_Reference_ID"))
        u = by_id.get(uid)
        if u and win[0] <= reports.pay_time(p) < win[1] and not reports.is_internal(u.get("id"), u.get("email")):
            ids.add(uid); rev += float(p.get("Amount") or 0)
    return len(ids), rev


def build_email(users, pays, now_ms: int, brevo=None) -> str:
    """brevo = (this week, week before) dicts from fetch_brevo, or None when Brevo is not connected."""
    this, prev = windows(now_ms)
    cur, old = (brevo if isinstance(brevo, tuple) else (None, None))
    lines = [f"*Email: last 7 days* ({_label(this)}, whole days), against the week before"]
    if cur is not None:
        def row(label, k, extra=""):
            o = None if old is None else old[k]
            return f"• {label}: {cur[k]:,}{extra} {vs(cur[k], o, lambda v: f'{v:,}')}"
        pct = lambda n, d: f" ({round(n / d * 100)}% of delivered)" if d else ""
        lines += [row("Sent", "sent"), row("Delivered", "delivered"),
                  row("Opened", "opened", pct(cur["opened"], cur["delivered"])),
                  row("Clicked", "clicked", pct(cur["clicked"], cur["delivered"]))]
    elif brevo == FAILED:
        lines += ["• Sent, delivered, opened, clicked: could not reach Brevo this time (the key is set, the call failed)"]
    else:
        lines += ["• Sent, delivered, opened, clicked: not connected yet (the Brevo key is missing)"]
    n, rev = paid_this_week(users, pays, this)
    n0, _ = paid_this_week(users, pays, prev)
    lines.append(f"• People who paid this week, from any source: {n} ({money(rev)}) {vs(n, n0)}")
    lines.append("• Paid because of an email: cannot be matched (nothing records which email led to a payment)")
    lines.append("_How to read it: opens and clicks count people, not events. Brevo's report covers the emails sent as "
                 "transactional mail; campaigns and automations built inside Brevo are not included yet. Days are UTC. Team accounts are left "
                 "out of the paid numbers. Tulle Bot (automated, read-only)._")
    return "\n".join(lines)


# ---- running them -------------------------------------------------------------------------------------------------------
def _read(bot):
    users, t1 = bot.xano.rows(USER_TABLE)
    pays, t2 = bot.xano.rows(PAY_TABLE)
    return users, pays, (t1 or t2)


def run_ads(bot, now_ms: int, http=None) -> str:
    chan = config.funnel_channel()
    if not (config.weekly_ad_funnel() and chan):
        return "ads:off"
    if not getattr(bot.xano, "enabled", False):
        return "ads:no-xano"
    users, pays, cut = _read(bot)
    if cut:
        return "ads:truncated"                      # a partly read table would give wrong numbers: say nothing
    meta = None
    if config.ad_funnel_meta() and config.meta_ads_token() and config.meta_ad_account_id():
        this, prev = windows(now_ms)
        m = (fetch_meta(config.meta_ads_token(), config.meta_ad_account_id(), this, http),
             fetch_meta(config.meta_ads_token(), config.meta_ad_account_id(), prev, http))
        meta = m if m[0] is not None else FAILED
    res = bot.slack.post_message(chan, build_ads(users, pays, now_ms, meta), sanitize=True)
    return "ads:ok" if res.get("ok") else f"ads:{res.get('error')}"


def run_email(bot, now_ms: int, http=None) -> str:
    chan = config.funnel_channel()
    if not (config.weekly_email_funnel() and chan):
        return "email:off"
    if not getattr(bot.xano, "enabled", False):
        return "email:no-xano"
    users, pays, cut = _read(bot)
    if cut:
        return "email:truncated"
    brevo = None
    if config.email_funnel_brevo() and config.brevo_api_key():
        this, prev = windows(now_ms)
        m = (fetch_brevo(config.brevo_api_key(), this, http), fetch_brevo(config.brevo_api_key(), prev, http))
        brevo = m if m[0] is not None else FAILED
    res = bot.slack.post_message(chan, build_email(users, pays, now_ms, brevo), sanitize=True)
    return "email:ok" if res.get("ok") else f"email:{res.get('error')}"
