"""Who has the AI Assistant once it is Forever-only for new buyers (owner decision 2026-12-13).

ONE function answers it for every route: has_assistant(user). It returns True (carry on with the route's own rules,
exactly as before) or False (the route answers with refusal()). With the switch off - REC_ASSISTANT_FOREVER_ONLY unset
or 0, or REC_ASSISTANT_FOREVER_ONLY_FROM missing / not a date - it returns True at once, reads nothing and changes
nothing, so today's behaviour is byte-for-byte unchanged.

The rule when on (cutoff = REC_ASSISTANT_FOREVER_ONLY_FROM):
  1. an account in REC_ASSISTANT_ALWAYS_USER_IDS (internal / test)        -> yes
  2. forever_access_purchased                                             -> yes (an upgrade is yes the moment it lands)
  3. no active plan (a free couple, or a plan that ended)                 -> yes: the route's existing free rules apply
  4. an active 1 / 4 week (or other timed) plan, from the payment log (Xano table 16: Time_of_Payment, Type):
       - no payment at or after the cutoff              -> yes (everything still running was paid for before it)
       - payments at or after the cutoff, none before   -> no
       - both                                           -> yes until the time paid for BEFORE the cutoff would have
                                                           ended (pre-cutoff payments stacked end to end, capped at the
                                                           real access date). A renewal after the cutoff therefore
                                                           never cuts off time already paid for.
       - a pre-cutoff payment whose length cannot be read, or the log cannot be read -> yes (fail open: a paying couple
         is never cut off by a data problem)
  5. active access and NO payment on file (free weeks, the December 2025 accounts): REC_ASSISTANT_UNPAID_ACCESS.
The server only ever sees the account row from auth/me (access date, Forever flag, total_amount_paid, created_at ...)
plus table 16; there is no "last payment" field on the account, which is why table 16 is read.
"""
import datetime as dt
import re
import threading
import time

import config
import xano

REASON = "assistant_forever_only"
HEADLINE = "The AI Assistant comes with Forever"
BODY = "The AI Assistant is part of the Forever plan. See the plans to add it."
CTA = "See plans"

_WEEKS = re.compile(r"^(\d{1,3})\s*weeks?$", re.I)
_NOT_ACCESS = ("database", "roadmap")        # other products in the same log: they never gave Assistant access
GRACE = dt.timedelta(days=1)                 # measured 2026-12-13: date_until_access = payment day + length + 1 day

_CACHE = {}                                  # (user id, access date) -> (decided at, answer)
_LOCK = threading.Lock()
CACHE_S = 30


def cutoff():
    """The switch date as an aware datetime, or None (setting off, no date, or not a date = feature inactive)."""
    if not config.ASSISTANT_FOREVER_ONLY:
        return None
    raw = (config.ASSISTANT_FOREVER_ONLY_FROM or "").strip()
    if not raw:
        return None
    try:
        d = dt.datetime.fromisoformat(raw.replace("Z", "+00:00"))
    except ValueError:
        print("assistant_access: REC_ASSISTANT_FOREVER_ONLY_FROM is not an ISO time, feature stays off:", raw[:40])
        return None
    return d if d.tzinfo else d.replace(tzinfo=dt.timezone.utc)


def active():
    return cutoff() is not None


def payments_for(user_id):
    """[(paid at (aware), Type string)] for this account from the payment log (table 16). Raises on a read failure."""
    uid = str(user_id)
    out = []
    for r in xano._search_all(16, [{"Client_Reference_ID": uid}]):
        if str(r.get("Client_Reference_ID") or "").strip() != uid:
            continue
        t = r.get("Time_of_Payment")
        if not isinstance(t, (int, float)) or t <= 0:
            continue
        out.append((dt.datetime.fromtimestamp(t / 1000 if t > 1e11 else t, dt.timezone.utc), str(r.get("Type") or "").strip()))
    return sorted(out)


def _weeks(typ):
    m = _WEEKS.match((typ or "").strip())
    return dt.timedelta(weeks=int(m.group(1))) if m else None


def _decide(user, cut, now):
    """(answer, why)."""
    if xano._as_dt(user.get("date_until_access")) is None and not user.get("forever_access_purchased"):
        return True, "no_plan"
    try:
        uid = int(user.get("id"))
    except (TypeError, ValueError):
        uid = None
    if uid is not None and uid in config.ASSISTANT_ALWAYS_USER_IDS:
        return True, "always_user"
    if xano.has_forever(user):
        return True, "forever"
    if not xano.has_paid_access(user):
        return True, "no_active_plan"
    until = xano._as_dt(user.get("date_until_access"))
    try:
        pays = [(t, ty) for t, ty in payments_for(user.get("id")) if ty.lower() not in _NOT_ACCESS]
    except Exception as e:
        print("assistant_access: payment log not readable, keeping access:", repr(e)[:160])
        return True, "log_unreadable"
    if not pays:
        mode = config.ASSISTANT_UNPAID_ACCESS
        if mode == "keep":
            return True, "unpaid_keep"
        if mode == "refuse":
            return False, "unpaid_refuse"
        made = xano._as_dt(user.get("created_at"))
        return (made is None or made < cut), "unpaid_before_cutoff" if (made is None or made < cut) else "unpaid_after_cutoff"
    pre = [(t, ty) for t, ty in pays if t < cut]
    post = [(t, ty) for t, ty in pays if t >= cut]
    if not post:
        return True, "paid_before_cutoff"
    if not pre:
        return False, "paid_after_cutoff"
    end = None
    for t, ty in pre:                                   # pre-cutoff time, stacked end to end
        d = _weeks(ty)
        if d is None:
            return True, "pre_cutoff_length_unknown"
        end = (max(t, end) if end else t) + d
    end = end + GRACE
    if until is not None and end > until:
        end = until
    return (end > now), "pre_cutoff_time_left" if end > now else "pre_cutoff_time_over"


def has_assistant(user, now=None):
    """True = the route carries on with its own rules; False = answer with refusal(). Always True with the switch off."""
    cut = cutoff()
    if cut is None:
        return True
    now = now or dt.datetime.now(dt.timezone.utc)
    key = (user.get("id"), str(user.get("date_until_access")), bool(user.get("forever_access_purchased")))
    t0 = time.time()
    with _LOCK:
        hit = _CACHE.get(key)
    if hit and t0 - hit[0] < CACHE_S:
        return hit[1]
    ans, why = _decide(user, cut, now)
    with _LOCK:
        if len(_CACHE) > 5000:
            _CACHE.clear()
        _CACHE[key] = (t0, ans)
    if not ans:
        print("assistant_access: refused user %s (%s)" % (user.get("id"), why))
    return ans


def refusal(user=None):
    """The one refusal every route uses (or wraps). No prices, no figures: it is built from fixed text."""
    return {"status": REASON, "reason": REASON, "assistant_locked": True, "paywall": True, "upsell": "forever",
            "plan": "forever", "headline": HEADLINE, "body": BODY, "cta": CTA, "cta_target": "plans",
            "forever": False, "has_access": bool(user and xano.has_paid_access(user))}


def locked_widget():
    """The same refusal as a widget, for routes that answer with widgets (/rec/tool)."""
    return {"type": "member_feature", "locked": True, "reason": REASON, "headline": HEADLINE, "body": BODY, "cta": CTA,
            "cta_target": "plans"}


def status_keys(user):
    """Extra /rec/status keys, only while the switch is on (absent otherwise, so the off response is unchanged)."""
    if not active():
        return {}
    ok = has_assistant(user)
    return {"assistant_access": ok, "assistant_locked": not ok, **({"assistant_refusal": refusal(user)} if not ok else {})}


def clear_cache():
    with _LOCK:
        _CACHE.clear()
