"""Who has Tulle Assistant once it is Forever-only for new buyers (owner decisions 2026-12-13).

verdict(user) -> (allowed, reason code) is the ONE answer every route uses (has_assistant = its first part). With both
switches off it returns (True, "") at once, reads nothing, changes nothing: today's behaviour byte for byte.

Switches: REC_ASSISTANT_MEMBERS_ONLY (no cutoff needed) and REC_ASSISTANT_FOREVER_ONLY + REC_ASSISTANT_FOREVER_ONLY_FROM
(ISO time WITH a UTC offset; a bare date or time is rejected = Forever-only stays off, with a log line).
Order of the rule:
  1. REC_ASSISTANT_ALWAYS_USER_IDS (internal / test)                      -> yes
  2. forever_access_purchased (checked first, never cached, never reads the log) -> yes at once (an upgrade included)
  3. no active access (a free couple, or a plan that ended)               -> refused (assistant_members_only) only when
     the members-only switch is on; otherwise yes (the route's own free rules apply)
  4. active access, Forever-only switch on: read the payment log (Xano table 16), retried once; unreadable twice ->
     refused with assistant_recheck (never cached). Only timed plans of 1, 2, 4, 6, 12, 24 weeks count; Forever rows
     ("forever", "forever weeks", "gift_forever") are judged by the flag, other types ("database", "roadmap", anything
     new) neither grant nor remove access (unknown ones are logged).
       - no plan payment at or after the cutoff            -> yes (what is running was paid for before it)
       - plan payments after the cutoff and none before    -> refused (assistant_forever_only)
       - both                                              -> yes until the time paid for BEFORE the cutoff would have
         ended (stacked end to end, capped at the real access date): a renewal never cuts off time already paid for.
  5. active access, no plan payment on file (legacy accounts, the free week for a PDF) -> REC_ASSISTANT_UNPAID_ACCESS,
     default "refuse"; "keep" reverses it.
The account row from auth/me has no last-payment field, which is why table 16 is read.
"""
import contextvars
import datetime as dt
import json
import re
import threading
import time

import config
import xano

REASON = "assistant_forever_only"          # a short plan gained at or after the cutoff, or access with no purchase
MEMBERS_ONLY = "assistant_members_only"    # a free couple (no active access) while REC_ASSISTANT_MEMBERS_ONLY is on
RECHECK = "assistant_recheck"              # the payment log could not be read twice: not let in, asked to sign in again
HEADLINE = "Tulle Assistant comes with Forever"
BODY = "Tulle Assistant is part of the Forever plan. See the plans to add it."
HEADLINE_ANY_PLAN = "Tulle Assistant comes with a plan"       # members-only on, Forever-only off
BODY_ANY_PLAN = "Tulle Assistant is included with any plan. See the plans to unlock it."
CTA = "See plans"
RECHECK_TEXT = "Please sign out and sign back in to open the Assistant."

_WEEKS = re.compile(r"^(\d{1,3})\s*weeks?$", re.I)
# Timed plans seen in the live payment log (read 2026-12-13, 1,694 rows): 1, 2, 4, 6, 12, 24 weeks. Only these grant or
# remove short-plan time. Forever purchases (types "forever", "forever weeks", "gift_forever") are judged by the Forever
# flag on the receiving account, never by the log row. Everything else ("database", "roadmap", anything new) neither
# grants nor removes access, and an unknown one is logged.
PLAN_WEEKS = (1, 2, 4, 6, 12, 24)
_FOREVER_TYPES = ("forever", "forever weeks", "gift_forever")
_OTHER_PRODUCTS = ("database", "roadmap")
GRACE = dt.timedelta(days=1)                 # added once PER PURCHASE (every purchase = length + 1 day, a renewal extends the stored date)
LOG_TIMEOUT_S = 4                            # per payment-log read (the default Xano timeout is 20 s)                 # measured 2026-12-13: date_until_access = payment day + length + 1 day

_CACHE = {}                                  # (user id, access date) -> (decided at, answer)
_LOCK = threading.Lock()
CACHE_S = 30


def _parse():
    """(cutoff aware datetime or None, status text)."""
    raw = (config.ASSISTANT_FOREVER_ONLY_FROM or "").strip()
    if not config.ASSISTANT_FOREVER_ONLY:
        return None, ("switch off" + (", date set but ignored" if raw else ""))
    if not raw:
        return None, "rejected: REC_ASSISTANT_FOREVER_ONLY_FROM not set"
    try:
        d = dt.datetime.fromisoformat(raw.replace("Z", "+00:00"))
    except ValueError:
        return None, "rejected: not an ISO date-time"
    if d.tzinfo is None:
        return None, "rejected: no UTC offset (use e.g. 2027-01-05T00:00:00-05:00 or ...Z)"
    return d, "ok"


def cutoff():
    """The switch date as an aware datetime, or None (switch off, no date, a bare date, or not a date = Forever-only off)."""
    d, why = _parse()
    if d is None and why.startswith("rejected"):
        print("assistant_access: Forever-only stays off (%s): %r" % (why, (config.ASSISTANT_FOREVER_ONLY_FROM or "")[:40]))
    return d


def state():
    """The live state of both switches, for the start-up log line and /rec/status. No secrets."""
    d, why = _parse()
    return {"forever_only_switch": bool(config.ASSISTANT_FOREVER_ONLY), "members_only_switch": members_only(),
            "forever_only_active": d is not None, "cutoff": d.isoformat() if d else None, "cutoff_status": why,
            "unpaid_access": config.ASSISTANT_UNPAID_ACCESS, "always_user_ids": len(config.ASSISTANT_ALWAYS_USER_IDS)}


def startup_line():
    st = state()
    return ("assistant_access: members_only=%s forever_only_switch=%s forever_only_active=%s cutoff=%s (%s) unpaid_access=%s"
            % (st["members_only_switch"], st["forever_only_switch"], st["forever_only_active"], st["cutoff"],
               st["cutoff_status"], st["unpaid_access"]))


def members_only():
    return bool(config.ASSISTANT_MEMBERS_ONLY)


def active():
    return cutoff() is not None or members_only()


_DEADLINE = contextvars.ContextVar("assistant_log_deadline", default=None)     # time.monotonic() value the whole lookup must end by


def payments_for(user_id):
    """[(paid at (aware), Type string)] for this account from the payment log (table 16). Raises on a read failure or
    when the lookup's deadline passes (see _log). Filters by account here, as xano._search_all callers do."""
    uid = str(user_id)
    out, page = [], 1
    while page <= 50:
        d = _read_page_for(uid, page)
        for r in (d or {}).get("items", []):
            if str(r.get("Client_Reference_ID") or "").strip() != uid:
                continue
            t = r.get("Time_of_Payment")
            if not isinstance(t, (int, float)) or t <= 0:
                continue
            out.append((dt.datetime.fromtimestamp(t / 1000 if t > 1e11 else t, dt.timezone.utc), str(r.get("Type") or "").strip()))
        if not d or not d.get("nextPage"):
            break
        page += 1
    return sorted(out)


def _read_page_for(uid, page):
    # the metadata search honours ONE single-key filter per entry (see xano._search_all)
    deadline = _DEADLINE.get()
    if not config.XANO_METADATA_TOKEN:
        raise xano.XanoError("XANO_METADATA_TOKEN not set")
    r = xano._http().request("POST", config.XANO_META + "/table/16/content/search", stream=True, timeout=LOG_TIMEOUT_S,
                             headers={"Authorization": "Bearer " + config.XANO_METADATA_TOKEN},
                             json={"search": [{"Client_Reference_ID": uid}], "page": page, "per_page": 500})
    try:
        if not r.ok:
            raise xano.XanoError("payment log: %s" % r.status_code)
        buf = bytearray()
        for chunk in r.iter_content(chunk_size=8192):
            buf += chunk
            if deadline is not None and time.monotonic() > deadline:
                raise TimeoutError("payment log read over its deadline")
        return json.loads(bytes(buf).decode("utf-8") or "null")
    finally:
        r.close()


def _weeks(typ):
    m = _WEEKS.match((typ or "").strip())
    return dt.timedelta(weeks=int(m.group(1))) if m and int(m.group(1)) in PLAN_WEEKS else None


def _plan_payments(rows):
    """Only rows of a timed plan with a known length."""
    out = []
    for t, ty in rows:
        low = (ty or "").strip().lower()
        if _weeks(ty) is not None:
            out.append((t, ty))
        elif low not in _FOREVER_TYPES and low not in _OTHER_PRODUCTS:
            print("assistant_access: payment type %r ignored (neither grants nor removes access)" % ty[:40])
    return out


LOG_WALL_S = 8                               # hard wall-clock cap for the whole lookup, both attempts together


def _read_twice(uid, out):
    _DEADLINE.set(time.monotonic() + LOG_WALL_S)       # the HTTP read itself stops (and closes) at this time
    tok = xano.TIMEOUT_OVERRIDE.set(LOG_TIMEOUT_S)
    try:
        try:
            out["rows"] = payments_for(uid)
            return
        except Exception as e:
            print("assistant_access: payment log read failed, retrying once:", repr(e)[:160])
        out["rows"] = payments_for(uid)
    except BaseException as e:
        out["err"] = e
    finally:
        xano.TIMEOUT_OVERRIDE.reset(tok)


def _log(user):
    """The payment log: two reads at most, never more than LOG_WALL_S seconds in total. Raises when it cannot be read.
    Each lookup runs in its own daemon thread (no shared pool a stuck read could starve); the read ends itself at the
    deadline, closing its connection, so an abandoned thread is gone within about LOG_TIMEOUT_S of the cap."""
    out = {}
    th = threading.Thread(target=_read_twice, args=(user.get("id"), out), daemon=True, name="assistant-log")
    th.start()
    th.join(LOG_WALL_S)
    if th.is_alive():
        raise TimeoutError("payment log lookup over %s s" % LOG_WALL_S)
    if "err" in out:
        raise out["err"]
    return out["rows"]


def pre_end(pre):
    """When the time paid for before the cutoff ends: every purchase adds its length PLUS one day, and a renewal
    extends from the stored access date, so purchases stack end to end (one extra day each, not one in total)."""
    end = None
    for t, ty in sorted(pre):
        end = (max(t, end) if end else t) + _weeks(ty) + GRACE
    return end


def _decide(user, cut, now):
    """(answer, code). code is "" when yes, else the reason code the refusal carries."""
    try:
        uid = int(user.get("id"))
    except (TypeError, ValueError):
        uid = None
    if uid is not None and uid in config.ASSISTANT_ALWAYS_USER_IDS:
        return True, ""
    if xano.has_forever(user):                       # Forever never depends on the payment log
        return True, ""
    if not xano.has_paid_access(user):               # a free couple, or a plan that ended
        return (not members_only()), (MEMBERS_ONLY if members_only() else "")
    if cut is None:                                  # only the members-only switch is on
        return True, ""
    until = xano._as_dt(user.get("date_until_access"))
    try:
        pays = _plan_payments(_log(user))
    except Exception as e:
        print("assistant_access: payment log unreadable twice, refusing:", repr(e)[:160])
        return False, RECHECK
    if not pays:                                     # access with no purchase on file (free weeks, legacy accounts)
        return (config.ASSISTANT_UNPAID_ACCESS == "keep"), ("" if config.ASSISTANT_UNPAID_ACCESS == "keep" else REASON)
    pre = [(t, ty) for t, ty in pays if t < cut]
    post = [(t, ty) for t, ty in pays if t >= cut]
    if not post:
        return True, ""
    if not pre:
        return False, REASON
    end = pre_end(pre)
    if until is not None and end > until:
        end = until
    return (end > now), ("" if end > now else REASON)


def verdict(user, now=None):
    """(allowed, code). Always (True, "") with both switches off."""
    if not active():
        return True, ""
    if xano.has_forever(user):                        # never cached, never waits on the log: a Forever purchase counts at once
        return True, ""
    cut = cutoff()
    now = now or dt.datetime.now(dt.timezone.utc)
    key = (user.get("id"), str(user.get("date_until_access")), bool(user.get("forever_access_purchased")),
           cut is not None, members_only())
    t0 = time.time()
    with _LOCK:
        hit = _CACHE.get(key)
    if hit and t0 - hit[0] < CACHE_S:
        return hit[1], hit[2]
    ans, code = _decide(user, cut, now)
    if code != RECHECK:                              # a failed read is never remembered
        with _LOCK:
            if len(_CACHE) > 5000:
                _CACHE.clear()
            _CACHE[key] = (t0, ans, code)
    if not ans:
        print("assistant_access: refused user %s (%s)" % (user.get("id"), code))
    return ans, code


def has_assistant(user, now=None):
    return verdict(user, now)[0]


def message(code):
    r = refusal(None, code)
    return r["headline"] if code == RECHECK else r["headline"] + ". " + r["body"]


def refusal(user=None, code=REASON):
    """The one refusal every route uses (or wraps). Fixed text: no prices, no figures."""
    code = code or REASON
    if code == RECHECK:
        return {"status": code, "reason": code, "assistant_locked": True, "paywall": False, "headline": RECHECK_TEXT,
                "body": RECHECK_TEXT, "cta": "", "forever": False, "has_access": bool(user and xano.has_paid_access(user))}
    head, body, plan = HEADLINE, BODY, "forever"
    if code == MEMBERS_ONLY and cutoff() is None:      # any plan unlocks it in that state: text AND fields say so
        head, body, plan = HEADLINE_ANY_PLAN, BODY_ANY_PLAN, "plans"
    return {"status": code, "reason": code, "assistant_locked": True, "paywall": True, "upsell": plan,
            "plan": plan, "headline": head, "body": body, "cta": CTA, "cta_target": "plans",
            "forever": False, "has_access": bool(user and xano.has_paid_access(user))}


def locked_widget(code=REASON):
    """The same refusal as a widget, for routes that answer with widgets (/rec/tool)."""
    r = refusal(None, code)
    return {"type": "member_feature", "locked": True, "reason": r["reason"], "headline": r["headline"], "body": r["body"],
            "cta": r["cta"], "cta_target": r.get("cta_target", "")}


def status_keys(user):
    """Extra /rec/status keys, only while a switch is on (absent otherwise, so the off response is unchanged)."""
    if not active() and not (config.ASSISTANT_FOREVER_ONLY_FROM or "").strip():
        return {}
    st = {"assistant_switches": state()}
    if not active():
        return st
    ok, code = verdict(user)
    return {**st, "assistant_access": ok, "assistant_locked": not ok, **({"assistant_refusal": refusal(user, code)} if not ok else {})}


def clear_cache():
    with _LOCK:
        _CACHE.clear()
