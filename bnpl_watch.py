"""Geo-pricing + BNPL experiment watch (Oct 2026) - one section of the daily health DM.

    python bnpl_watch.py              # print the section (needs XANO_METADATA_TOKEN)

The experiment self-activated 2026-10-01 00:00 America/New_York. Three arms, assigned by the
buyer's Wedding_Location_Updated with the SAME rule as the WeWeb Forever button binding
(contains, case-insensitive, comma-packed items split, raised beats Texas):

    raised   New York / California / International   $149, BNPL on
    control  Texas                                   $129, BNPL on
    baseline everyone else                           $129, card only

What this reports, and why each number:
  * New-Forever purchases ("forever weeks" in the payment log) per arm, since launch and in the
    last 24h, against the same arm's daily rate over the 28 days BEFORE launch.
  * RAISED ARM SHARE of new-Forever purchases, pre vs post. Raw daily counts swing with
    traffic; the baseline arm is untreated, so if the $149 price hurts, the raised arm's share
    of purchases falls while the baseline's does not. This is the headline number.
  * Price mismatches: a raised-arm buyer paying the $129 link, or a baseline buyer paying $149,
    means the routing is wrong somewhere. Amounts include sales tax (NY $129 = $140.45), and
    promo codes lower them, so the bands are heuristics - a mismatch is a thing to LOOK AT.
  * BNPL share: the payment log has no method column. ep30's Slack post in #tulle-users ends
    with "Payment Method: ...", so the method is read from there. Best-effort: if the bot
    cannot read the channel, the section says so instead of guessing.
  * ep30 (Stripe webhook) non-200s in the last 24h - a failed webhook = paid but no access.

PHASE 2 (2026-10-02): raised arm also pays 1 week $39 / 4 weeks $69. Set BNPL_PHASE2_FROM_MS
(env) or PHASE2_FROM_MS to the publish time; the revenue table then splits phase 1 / phase 2 and
the routing check also bands 1w/4w amounts. Revenue/day and revenue/buyer per arm over ALL
plans is the headline - Forever counts alone miss buyers who traded down to short passes.

Upgrades ("forever" type, priced by fn63 with a credit) are counted separately and not
arm-compared: their amounts depend on what the buyer already paid.
"""

import datetime as dt
import os
import re
import sys

import requests

META_BASE = os.environ.get("XANO_META_BASE", "https://xqtb-2ma7-ijfy.n7e.xano.io/api:meta")
WORKSPACE_ID = int(os.environ.get("XANO_WORKSPACE_ID", "1"))

LAUNCH_MS = 1790827200000          # 2026-10-01 00:00 America/New_York - same gate as WeWeb/fn63
PAYMENT_LOG_TABLE = 16             # DONATION - Payment Log
USER_TABLE = 1
EP30 = 30                          # Stripe webhook
PRE_DAYS = 28
TULLE_USERS_CHANNEL = os.environ.get("BNPL_SLACK_CHANNEL_ID", "C07D9U0FZF0")
# $129 + max US sales tax (~10.25%) = ~$142.2. $149 with TULLE15 = $126.65, so a discounted
# raised buyer lands in the $129 band - hence mismatches are flagged "check", not "error".
PRICE_149_MIN = 145.0

ARMS = ("raised", "control", "baseline")

# PHASE 2 (2026-10-02, #payments): the raised arm ALSO gets 1 week $39 (was $30) and 4 weeks $69
# (was $55); Texas control and baseline keep $30/$55. It goes live when the WeWeb publish lands,
# so the boundary is set by hand (or env) once that time is known. None = not live yet.
_p2 = os.environ.get("BNPL_PHASE2_FROM_MS", "").strip()
PHASE2_FROM_MS = int(_p2) if _p2 else None
# Amount includes sales tax (NY 8.875%, US max ~10.25%): $30 -> <= $33.1, $39 -> >= $39 before
# promo codes; $55 -> <= $60.7, $69 -> >= $69. The cut points sit in the gaps.
P2_1W_NEW_MIN = 38.0
P2_4W_NEW_MIN = 65.0
# NY TIER (2026-10-07): New York alone moves to 1w $35 / 4w $60 / Forever $135; CA/International
# stay on $39/$69/$149. Live from the table-17 rows + WeWeb publish, ~01:00 UTC 10-07 (override
# with BNPL_NY_FROM_MS). Amounts include tax: NY 8.875% -> $38.11 / $65.33 / $146.98.
_ny = os.environ.get("BNPL_NY_FROM_MS", "").strip()
NY_FROM_MS = int(_ny) if _ny else 1791334800000
# An NY-tier buyer paying at or above these was charged the OLD raised price ($39/$69/$149 + tax).
NY_OLD_PRICE_MIN = {"1 week": 42.0, "4 weeks": 74.0, "forever weeks": 158.0}
PLANS = ("1 week", "4 weeks", "forever weeks", "forever")
PLAN_SHORT = {"1 week": "1w", "4 weeks": "4w", "forever weeks": "F", "forever": "up"}


def plan_of(r):
    t = (r.get("Type") or "").strip().lower()
    return "1 week" if t == "1 weeks" else t


def poisson_cdf(k, lam):
    """P(X <= k) for X ~ Poisson(lam). Tiny k only, so the direct sum is exact enough."""
    import math
    term, tot = math.exp(-lam), 0.0
    for i in range(k + 1):
        if i:
            term *= lam / i
        tot += term
    return tot


def is_ny(location):
    items = location if isinstance(location, list) else ([location] if location else [])
    return any(part.strip().lower() == "new york"
               for it in items for part in str(it if it is not None else "").split(","))


def arm_for(location):
    raw = location
    items = raw if isinstance(raw, list) else ([raw] if raw else [])
    tokens = set()
    for it in items:
        for part in str(it if it is not None else "").split(","):
            t = part.strip().lower()
            if t:
                tokens.add(t)
    if tokens & {"new york", "california", "international"}:
        return "raised"
    if "texas" in tokens:
        return "control"
    return "baseline"


# --------------------------------------------------------------------------- fetching

def _get(path, token, **params):
    r = requests.get(f"{META_BASE}/workspace/{WORKSPACE_ID}{path}",
                     headers={"Authorization": f"Bearer {token}"}, params=params, timeout=60)
    r.raise_for_status()
    return r.json()


def fetch_payments(token, since_ms):
    """Payment-log rows at or after since_ms. The metadata API IGNORES sort/order here
    (2026-09-30: page 1 came back as ids 875-995), so no early stop is safe - read every page
    and filter. ~1.3k rows, growing ~10/day, so this is ~14 small requests."""
    out, page = [], 1
    while page <= 60:
        body = _get(f"/table/{PAYMENT_LOG_TABLE}/content", token, page=page, per_page=100)
        items = body.get("items", [])
        if not items:
            break
        out += items
        if not body.get("nextPage"):
            break
        page += 1
    return [i for i in out if (i.get("Time_of_Payment") or 0) >= since_ms]


def fetch_locations(token, user_ids):
    locs = {}
    for uid in user_ids:
        try:
            u = _get(f"/table/{USER_TABLE}/content/{uid}", token)
            locs[uid] = u.get("Wedding_Location_Updated")
        except Exception:
            locs[uid] = None          # unknown -> baseline, and counted as unresolved
    return locs


def history_time(v):
    """created_at of a Xano request-history row as naive UTC, or None if it cannot be read. Xano sends epoch
    milliseconds (a number) since December 2026; before that it sent 'YYYY-MM-DD HH:MM:SS' text. Both are read."""
    try:
        if isinstance(v, (int, float)) or str(v).isdigit():
            return dt.datetime(1970, 1, 1) + dt.timedelta(milliseconds=float(v))
        return dt.datetime.strptime(str(v)[:19].replace("T", " "), "%Y-%m-%d %H:%M:%S")
    except (ValueError, OverflowError):
        return None


def fetch_ep30_failures(token, hours=24):
    cutoff = dt.datetime.utcnow() - dt.timedelta(hours=hours)
    r = requests.post(f"{META_BASE}/workspace/{WORKSPACE_ID}/request_history/search",
                      headers={"Authorization": f"Bearer {token}"}, timeout=120,
                      json={"page": 1, "per_page": 200, "query_id": EP30,
                            "sort": {"created_at": "desc"}})
    r.raise_for_status()
    items = r.json().get("items", [])
    times = [history_time(i.get("created_at")) for i in items]
    if items and not any(times):
        raise ValueError(f"no webhook history row has a readable time (got {items[0].get('created_at')!r})")
    # A row with no readable time counts as recent: better one false alarm than a hidden failed payment.
    recent = [i for i, t in zip(items, times) if t is None or t >= cutoff]
    return len(recent), [i for i in recent if i.get("status") != 200]


def fetch_slack_methods(since_ms):
    """{email_lower: method} from ep30's posts in #tulle-users since since_ms, or an error
    string. Needs HEALTH_SLACK_BOT_TOKEN with groups:history AND the bot in the channel."""
    token = os.environ.get("HEALTH_SLACK_BOT_TOKEN", "")
    if not token:
        return "HEALTH_SLACK_BOT_TOKEN not set"
    methods, cursor = {}, None
    for _ in range(20):
        params = {"channel": TULLE_USERS_CHANNEL, "oldest": f"{since_ms / 1000:.0f}", "limit": 200}
        if cursor:
            params["cursor"] = cursor
        r = requests.get("https://slack.com/api/conversations.history",
                         headers={"Authorization": f"Bearer {token}"}, params=params, timeout=30)
        body = r.json()
        if not body.get("ok"):
            return body.get("error", f"HTTP {r.status_code}")
        for m in body.get("messages", []):
            text = m.get("text", "")
            if "Payment Method:" not in text:
                continue
            em = re.search(r"mailto:([^|>]+)", text) or re.search(r"\(([^()\s]+@[^()\s]+)\)", text)
            pm = re.search(r"Payment Method:\s*([^\n]+)", text)
            if em and pm:
                methods[em.group(1).strip().lower()] = pm.group(1).strip()
        cursor = (body.get("response_metadata") or {}).get("next_cursor")
        if not cursor:
            break
    return methods


# ep30 writes "BNPL - <provider> (paid over time)"; provider names kept as a backstop.
BNPL_WORDS = ("bnpl", "affirm", "klarna", "afterpay", "clearpay")


def is_bnpl(method):
    m = (method or "").lower()
    return any(w in m for w in BNPL_WORDS)


# --------------------------------------------------------------------------- report

def build(token, now_ms=None, short=False):
    """short=True (daily brief, 2026-10-04): 2 lines, problems in `build.alerts`. The full
    tables are still printed to the logs and shown in the dashboard."""
    now_ms = now_ms or int(dt.datetime.utcnow().timestamp() * 1000)
    k = {"rev": {}, "p": {}}
    live = now_ms >= LAUNCH_MS
    pre_start = LAUNCH_MS - PRE_DAYS * 86400000
    rows = fetch_payments(token, pre_start)
    forever = [r for r in rows if (r.get("Type") or "").strip().lower() in ("forever weeks", "forever")]
    uids = {str(r.get("Client_Reference_ID") or "").strip() for r in rows}
    uids.discard("")
    locs = fetch_locations(token, sorted(uids))

    def arm(r):
        return arm_for(locs.get(str(r.get("Client_Reference_ID") or "").strip()))

    new = [r for r in forever if (r.get("Type") or "").strip().lower() == "forever weeks"]
    pre = [r for r in new if (r["Time_of_Payment"] or 0) < LAUNCH_MS]
    post = [r for r in new if (r["Time_of_Payment"] or 0) >= LAUNCH_MS]
    last24 = [r for r in post if r["Time_of_Payment"] >= now_ms - 86400000]
    upgrades_post = [r for r in forever if (r.get("Type") or "").strip().lower() == "forever"
                     and r["Time_of_Payment"] >= LAUNCH_MS]
    post_days = max((now_ms - LAUNCH_MS) / 86400000, 1e-9)

    def count(rs):
        c = {a: 0 for a in ARMS}
        for r in rs:
            c[arm(r)] += 1
        return c

    cpre, cpost, c24 = count(pre), count(post), count(last24)
    rev_post = {a: sum(float(r.get("Amount") or 0) for r in post if arm(r) == a) for a in ARMS}

    def share(c):
        tot = sum(c.values())
        return (100.0 * c["raised"] / tot) if tot else None

    lines = [f"*Geo pricing + BNPL experiment* "
             f"({'LIVE since 10-01 00:00 ET, day ' + format(post_days, '.1f') if live else 'not live yet - pre-launch baseline only'})"]
    lines.append("```")
    lines.append(f"{'arm':<9}{'pre/day':>8}{'post/day':>9}{'24h':>5}{'total':>6}{'revenue':>10}")
    for a in ARMS:
        lines.append(f"{a:<9}{cpre[a] / PRE_DAYS:>8.2f}{(cpost[a] / post_days if live else 0):>9.2f}"
                     f"{c24[a]:>5}{cpost[a]:>6}{rev_post[a]:>10.2f}")
    lines.append("```")
    sp, sq = share(cpre), share(cpost)
    lines.append(f"Raised-arm share of new-Forever buys: pre {sp:.0f}% (n={sum(cpre.values())})"
                 if sp is not None else "Raised-arm share pre-launch: no purchases")
    if live:
        lines[-1] += (f" -> post {sq:.0f}% (n={sum(cpost.values())})" if sq is not None
                      else " -> post: no purchases yet")
        if sum(cpost.values()) < 30:
            lines.append("_Too few post-launch buys to call a direction (need ~30+); watch the trend, don't act on it._")

    # ARPU by arm and window, ALL plans. This is the team's headline ("ARPU has shifted"): the
    # raised arm can lose Forever buyers yet hold revenue/day by selling more short passes.
    p2 = PHASE2_FROM_MS if (PHASE2_FROM_MS and now_ms >= PHASE2_FROM_MS) else None
    windows = [("pre 28d", pre_start, LAUNCH_MS)]
    if live:
        windows.append(("phase 1", LAUNCH_MS, p2 or now_ms))
    if p2:
        windows.append(("phase 2", p2, now_ms))
    lines.append("Revenue by arm, all plans (rev/day | rev/buyer | mix 1w/4w/F/up):")
    lines.append("```")
    for wname, w0, w1 in windows:
        days = max((w1 - w0) / 86400000, 1e-9)
        lines.append(f"{wname} ({days:.1f}d)")
        for a in ARMS:
            rs = [r for r in rows if w0 <= (r["Time_of_Payment"] or 0) < w1 and arm(r) == a
                  and plan_of(r) in PLANS]
            rev = sum(float(r.get("Amount") or 0) for r in rs)
            buyers = {str(r.get("Client_Reference_ID") or "").strip() for r in rs}
            mix = "/".join(str(sum(1 for r in rs if plan_of(r) == pl)) for pl in PLANS)
            per_b = rev / len(buyers) if buyers else 0.0
            lines.append(f"  {a:<9}${rev / days:>7.2f}/d  ${per_b:>6.2f}  {mix}")
            k["rev"].setdefault(wname, {})[a] = rev / days
    lines.append("```")
    if PHASE2_FROM_MS is None:
        lines.append("_Phase 2 ($39/$69 for raised arm) not live yet - set BNPL_PHASE2_FROM_MS at publish._")

    # Poisson sanity on new-Forever buys: what we'd expect at each arm's pre-launch rate.
    if live:
        pz = []
        for a in ARMS:
            lam = cpre[a] / PRE_DAYS * post_days
            if lam >= 0.5:
                pz.append(f"{a} {cpost[a]} vs {lam:.1f} expected (P<=obs {poisson_cdf(cpost[a], lam):.0%})")
                k["p"][a] = (cpost[a], lam, poisson_cdf(cpost[a], lam))
        if pz:
            lines.append("Forever buys vs pre-launch rate: " + "; ".join(pz)
                         + " _- below ~5% would be a real drop._")

    # Routing check: amount band vs arm.
    mism = []
    def ny_tier(r):
        return ((r["Time_of_Payment"] or 0) >= NY_FROM_MS
                and is_ny(locs.get(str(r.get("Client_Reference_ID") or "").strip())))

    for r in post:
        a, amt = arm(r), float(r.get("Amount") or 0)
        if ny_tier(r):
            continue
        if a == "raised" and amt < PRICE_149_MIN:
            mism.append(f"raised buyer paid ${amt:.2f} (row {r['id']}) - $129 link? or promo code")
        elif a != "raised" and amt >= PRICE_149_MIN:
            mism.append(f"{a} buyer paid ${amt:.2f} (row {r['id']}) - $149 leaked outside raised arm?")
    if p2:
        for r in rows:
            if (r["Time_of_Payment"] or 0) < p2:
                continue
            pl, a, amt = plan_of(r), arm(r), float(r.get("Amount") or 0)
            if ny_tier(r):
                continue
            cut = {"1 week": P2_1W_NEW_MIN, "4 weeks": P2_4W_NEW_MIN}.get(pl)
            if cut is None or amt <= 0:
                continue
            if a == "raised" and amt < cut:
                mism.append(f"raised {pl} paid ${amt:.2f} (row {r['id']}) - old link? or promo code")
            elif a != "raised" and amt >= cut:
                mism.append(f"{a} {pl} paid ${amt:.2f} (row {r['id']}) - raised price leaked?")
    # NY tier: NY-only revenue across its three price periods, and an NY-specific routing check.
    if now_ms >= NY_FROM_MS:
        ny_rows = [r for r in rows if plan_of(r) in PLANS
                   and is_ny(locs.get(str(r.get("Client_Reference_ID") or "").strip()))]
        lines.append("NY only - rev/day | buyers/day | mix 1w/4w/F/up:")
        lines.append("```")
        for wname, w0, w1 in (("pre 28d ($30/$55/$129)", pre_start, LAUNCH_MS),
                              ("raised ($39/$69/$149)", LAUNCH_MS, NY_FROM_MS),
                              ("NY tier ($35/$60/$135)", NY_FROM_MS, now_ms)):
            days = max((w1 - w0) / 86400000, 1e-9)
            rs = [r for r in ny_rows if w0 <= (r["Time_of_Payment"] or 0) < w1]
            rev = sum(float(r.get("Amount") or 0) for r in rs)
            buyers = {str(r.get("Client_Reference_ID") or "").strip() for r in rs}
            mix = "/".join(str(sum(1 for r in rs if plan_of(r) == pl)) for pl in PLANS)
            lines.append(f"  {wname:<24}{days:>5.1f}d ${rev / days:>7.2f}/d {len(buyers) / days:>5.2f}/d  {mix}")
            k.setdefault("ny", {})[wname.split(" (")[0]] = (rev / days, days)
        lines.append("```")
        for r in ny_rows:
            if (r["Time_of_Payment"] or 0) < NY_FROM_MS:
                continue
            pl, amt = plan_of(r), float(r.get("Amount") or 0)
            if amt >= NY_OLD_PRICE_MIN.get(pl, 1e9):
                mism.append(f"NY {pl} paid ${amt:.2f} (row {r['id']}) - old $39/$69/$149 link still reachable?")
        lines.append(f"_NY kill switch: `python .claude/xano_backups/revert_geo_pricing.py --ny-off`_")
    unresolved = sum(1 for u in uids if locs.get(u) is None)
    if live:
        lines.append(f"Routing check: {len(mism)} to look at" + (":" if mism else " :white_check_mark:"))
        lines += [f"  - {m}" for m in mism[:8]]
    if unresolved:
        lines.append(f"_{unresolved} buyer(s) had no readable location - counted as baseline._")
    if upgrades_post:
        lines.append(f"Upgrades to Forever since launch (credit-priced, not arm-compared): {len(upgrades_post)}")

    # BNPL share, from ep30's Slack posts.
    if live:
        methods = fetch_slack_methods(LAUNCH_MS)
        if isinstance(methods, str):
            lines.append(f"BNPL share: _unavailable - could not read #tulle-users ({methods})._")
        else:
            by_arm = {a: [0, 0, 0] for a in ARMS}          # bnpl, matched, unmatched
            for r in post:
                m = methods.get((r.get("User") or "").strip().lower())
                if m is None or m.lower().startswith("unknown"):
                    by_arm[arm(r)][2] += 1
                else:
                    by_arm[arm(r)][1] += 1
                    by_arm[arm(r)][0] += 1 if is_bnpl(m) else 0
            parts = [f"{a} {b}/{n}" for a, (b, n, _) in by_arm.items() if n]
            miss = sum(v[2] for v in by_arm.values())
            lines.append("BNPL share (BNPL/buys with a method): " + (", ".join(parts) or "none yet")
                         + (f" _({miss} buys had no matching Slack post)_" if miss else ""))
            leak = by_arm["baseline"][0]
            k["leak"] = leak
            if leak:
                lines.append(f":warning: {leak} BASELINE buyer(s) paid with BNPL - BNPL is leaking onto "
                             "the card-only link; that collapses the experiment. Check Stripe's "
                             "default payment method configuration.")

    # Webhook health.
    try:
        n30, bad30 = fetch_ep30_failures(token)
        k["bad30"] = len(bad30)
        lines.append(f"Stripe webhook ep30, 24h: {n30} calls, {len(bad30)} non-200"
                     + (" :white_check_mark:" if not bad30 else
                        " :rotating_light: - " + ", ".join(sorted({str(b.get('status')) for b in bad30}))
                        + " (a failed webhook = paid but no access)"))
    except Exception as e:
        k["ep30_error"] = str(e)[:120]
        lines.append(f":warning: Stripe webhook ep30: could not read history ({e})")

    lines.append("_Kill switch (you run it): `python .claude/xano_backups/revert_geo_pricing.py --off`_")
    if not short:
        return "\n".join(lines)
    return _short(k, live, post_days, cpost, mism)


KILL = "`python .claude/xano_backups/revert_geo_pricing.py --off`"
PRICING_DECIDED = "2026-10-25 keep NY/CA/International + Rest/TX prices"


def _short(k, live, post_days, cpost, mism):
    """Two lines for the daily brief. Problems go to build.alerts for the Decisions list."""
    alerts = []
    build.alerts = alerts
    if not live:
        return "*Pricing test* - not live yet."
    n = sum(cpost.values())
    latest = list(k["rev"])[-1] if k["rev"] else None
    rev = k["rev"].get(latest, {})
    pre = k["rev"].get("pre 28d", {})
    money = " · ".join(f"{a} ${rev.get(a, 0):.0f}/d (was ${pre.get(a, 0):.0f})" for a in ("raised", "baseline"))
    fbuys = " · ".join(f"{a} {c} vs {lam:.1f} expected" for a, (c, lam, _) in k["p"].items() if a != "control")
    l1 = f"*Pricing test* (day {post_days:.1f}) - revenue, {latest}: {money}. New Forever buys: {fbuys or 'none yet'}."
    checks = []
    if mism:
        checks.append(f":warning: {len(mism)} price/arm mismatch(es)")
        alerts.append(f"Pricing test: {len(mism)} buyer(s) paid another arm's price - look at the rows (dashboard has the list).")
    if k.get("leak"):
        checks.append(f":warning: {k['leak']} baseline BNPL buy(s)")
        alerts.append("Pricing test: BNPL is reaching the card-only baseline arm - check Stripe's payment method settings.")
    if k.get("ep30_error"):
        checks.append(":warning: Stripe webhook check could not run")
        alerts.append(f"The Stripe webhook check could not run ({k['ep30_error']}) - check Stripe's webhook page by hand.")
    if k.get("bad30"):
        checks.append(f":rotating_light: {k['bad30']} Stripe webhook failure(s)")
        alerts.append(f"Stripe webhook ep30 failed {k['bad30']}x in 24h - someone may have paid without getting access.")
    c_r = k["p"].get("raised")
    # 2026-10-25 owner: "we're keeping the prices ... stop asking". The keep/revert prompts are off; the revenue
    # line, mismatch/BNPL/webhook checks above stay as monitoring. Set PRICING_DECIDED = "" to bring them back.
    if c_r and c_r[2] <= 0.05 and not PRICING_DECIDED:
        alerts.append(f"Pricing test: raised-arm Forever buys are well below the pre-launch rate ({c_r[0]} vs {c_r[1]:.1f}, "
                      f"P={c_r[2]:.0%}). Decide: keep running or revert ({KILL}).")
    if n >= 30 and not PRICING_DECIDED:
        alerts.append(f"Pricing test has {n} post-launch Forever buys - enough to read. Decide: keep the NY/CA/International "
                      "prices or revert.")
    ny = k.get("ny")
    if ny and "NY tier" in ny:
        (r_new, d_new), (r_old, _), (r_pre, _) = ny["NY tier"], ny["raised"], ny["pre 28d"]
        l1 += (f"\nNY tier (day {d_new:.1f}): ${r_new:.0f}/d vs ${r_old:.0f}/d on $149 prices, "
               f"${r_pre:.0f}/d before 10-01.")
    l2 = ("Checks: " + (" · ".join(checks) if checks else "routing, BNPL, Stripe webhook OK :white_check_mark:")
          + (f" · {n} of ~30 buys needed before calling it" if n < 30 and not PRICING_DECIDED else ""))
    return l1 + "\n" + l2


if __name__ == "__main__":
    tok = os.environ.get("XANO_METADATA_TOKEN", "")
    if not tok:
        sys.exit("XANO_METADATA_TOKEN is not set")
    at = None
    if "--as-of" in sys.argv:           # test the post-launch path: --as-of <epoch ms>
        at = int(sys.argv[sys.argv.index("--as-of") + 1])
    print(build(tok, now_ms=at))
