"""Slack DMs to the owner (FRAMEWORK.md section 9): format + send.

* :func:`format_digest`    daily, ~14:00 UTC. Returns None when nothing needs action, so the
                           caller sends nothing (calls due, stale, callable, guardrail, unlogged).
* :func:`format_guardrail` urgent, one experiment, once per breach (caller de-duplicates).
* :func:`format_weekly`    Monday "Weekly call" agenda: each rotation experiment's TL;DR and recommended
                           call, the backlog to clear (top 5 with recommended calls), then what was
                           decided in the last 7 days. None when all three are empty.
* :func:`send`             chat.postMessage with ``SLACK_BOT_TOKEN`` to ``SLACK_DM_CHANNEL`` (an
                           existing D... conversation id; Tulle Bot lacks im:write). Never raises.
                           ``DRY_RUN`` (default "1" in code, for safety) logs instead of sending.

Every message ends with a link to the dash (``DASH_URL``, default https://admin.tulletogether.app).
"""
from __future__ import annotations

import datetime as _dt
import logging
import os
import re

log = logging.getLogger("experiments_engine.alerts")

SLACK_URL = "https://slack.com/api/chat.postMessage"
MAX_ITEMS = 5
MAX_CHARS = 3800


def dash_url():
    return (os.environ.get("DASH_URL") or "https://admin.tulletogether.app").rstrip("/")


def dry_run():
    return str(os.environ.get("DRY_RUN", "1")).strip().lower() not in ("0", "false", "no", "off")


def _esc(s):
    """Slack mrkdwn needs &, <, > escaped in user text."""
    return str(s if s is not None else "").replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def _name(row, limit=90):
    n = str(row.get("name") or row.get("id") or "?")
    return _esc(n if len(n) <= limit else n[:limit - 1].rstrip() + "…")


def _pct(x, nd=0):
    try:
        return f"{float(x) * 100:.{nd}f}%"
    except (TypeError, ValueError):
        return "?"


def counts_line(row):
    """'control 12 of 300 (4.0%) vs treatment 20 of 310 (6.5%), 93% chance better'."""
    if row.get("result_hidden"):           # EXP_TAB_V2: nothing is sent before the read date
        return ""
    st = row.get("stats") or {}
    c_n, c_x, t_n, t_x = st.get("c_n"), st.get("c_conv"), st.get("t_n"), st.get("t_conv")
    if c_n is None or t_n is None:
        arms = (row.get("readout") or {}).get("arms") or {}
        c, t = arms.get("control") or {}, arms.get("treatment") or {}
        c_n, c_x, t_n, t_x = c.get("n"), c.get("conv"), t.get("n"), t.get("conv")
    bits = []
    if c_n and t_n is not None and c_x is not None and t_x is not None:
        bits.append(f"before/control {c_x} of {c_n} ({_pct(c_x / c_n, 1)}) vs "
                    f"after/treatment {t_x} of {t_n} ({_pct(t_x / t_n, 1) if t_n else '?'})")
    if st.get("p_beat") is not None:
        bits.append(f"{_pct(st['p_beat'])} chance it's better")
    return ", ".join(bits)


def _bullets(rows, render):
    lines = [render(r) for r in rows[:MAX_ITEMS]]
    if len(rows) > MAX_ITEMS:
        lines.append(f"  ...and {len(rows) - MAX_ITEMS} more on the dash")
    return lines


def _rec_label(row):
    rec = (row.get("verdict") or {}).get("recommend") or {}
    return str(rec.get("label") or row.get("action") or "").rstrip(".?!")


def _exp_line(row, unstick=False):
    line = f"• *{_name(row)}*: {_esc(_rec_label(row))}. {_esc(row.get('reason') or '')}".rstrip()
    c = counts_line(row)
    line += f"\n    {c}" if c else ""
    nxt = (row.get("verdict") or {}).get("unstick")
    if unstick and nxt:
        line += f"\n    Next: {_esc(nxt)}"
    return line


def _stale_line(row):
    return _exp_line(row, unstick=True)


def _change_line(ev):
    ts = str(ev.get("ts") or "")[:16].replace("T", " ")
    where = ", ".join(ev.get("surfaces") or []) or ev.get("source") or "?"
    ref = f" `{_esc(ev.get('ref'))}`" if ev.get("ref") and ev.get("source") != "xano" else ""
    return f"• {ts} UTC · {_esc(where)}{ref}: {_esc(ev.get('title'))}"


def actionable(snapshot, unlogged=None):
    s = (snapshot or {}).get("summary") or {}
    return bool(s.get("needs_call") or s.get("stale") or s.get("guardrail") or unlogged)


def digest_mode():
    """EXP_DIGEST_MODE. "calls" (default since 2026-11-21, owner: fewer Slacks): the daily DM goes out only when a
    NEW call is due, and each call is sent once. Stale tests sit in the Monday agenda; unlogged changes and stale
    tests stay on the dash; guardrail breaches keep their own urgent DM. "all" restores the old every-day digest."""
    m = str(os.environ.get("EXP_DIGEST_MODE", "calls")).strip().lower()
    return m if m in ("calls", "all") else "calls"


def _call_rows(snapshot):
    exps = [r for r in (snapshot or {}).get("experiments") or []
            if isinstance(r, dict) and r.get("health") and not r.get("decision_pending")]
    locks, today = _lock_dates(), _dt.datetime.now(_dt.timezone.utc).date().isoformat()
    return [r for r in exps if r["health"] in ("callable_win", "callable_loss", "needs_call")
            and not (action_style() and (_keep_running(r) or _still_locked(r, locks, today)))]


def _still_locked(row, locks, today):
    """Switch on only: a test with a fixed read date is not asked for before the later of that date and its review date."""
    locked = locks.get(row.get("id")) or row.get("read_date")
    return bool(locked) and max(str(locked)[:10], str(row.get("review_date") or "")[:10]) > today


def call_ids(snapshot):
    """Ids of experiments that need a call now (same rule as the digest's "Calls due")."""
    return sorted(str(r.get("id") or r.get("name")) for r in _call_rows(snapshot))


def action_style():
    """DIGEST_ACTION=1 (owner 2026-12-29): lead with the one thing to decide, at most three lines, a link."""
    return os.environ.get("DIGEST_ACTION", "").strip().lower() in ("1", "true", "yes", "on")


def calls_stopped():
    """EXP_CALLS_STOP=1 (owner 2026-12-29 "stop this message"): no "Experiment calls" DM. Guardrail alerts and the Monday
    "Weekly call" are not touched."""
    return os.environ.get("EXP_CALLS_STOP", "").strip().lower() in ("1", "true", "yes", "on")


def _keep_running(row):
    return _rec_label(row).lower().startswith("keep running")


def _lock_dates():
    """{id: read date fixed at launch} from the registry beside this code; {} when it can't be read."""
    try:
        import json
        import os
        p = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "experiments", "experiment_log.json")
        with open(p, encoding="utf-8") as f:
            exps = json.load(f).get("experiments") or []
        return {e.get("id"): ((e.get("launch_lock") or {}).get("settings") or {}).get("read_date") for e in exps}
    except Exception:  # noqa: BLE001 - the row's own dates still apply
        return {}


def _call_day(row, locks):
    """The row's call date as YYYY-MM-DD (the latest of its review, read and locked dates); "" when it has none."""
    return max(str(d or "")[:10] for d in (row.get("review_date"), row.get("read_date"), locks.get(row.get("id"))))


def format_calls(snapshot, only_ids):
    """Short daily DM for "calls" mode: just the calls in ``only_ids``. None when there are none."""
    want = {str(i) for i in only_ids or []}
    rows = [r for r in _call_rows(snapshot) if str(r.get("id") or r.get("name")) in want]
    if not rows:
        return None
    n = len(rows)
    if action_style():
        first = rows[0]
        out = [f"*Decide: {_name(first)}* ({_esc(_rec_label(first))})"]
        if first.get("reason"):
            out.append(f"• {_esc(str(first['reason'])[:120])}")
        if n > 1:
            out.append(f"• {n - 1} more need a call: " + "; ".join(_name(r, 40) for r in rows[1:3]))
        return "\n".join(out + [f"<{dash_url()}|Make the call>"])
    out = [f"*Experiments: {n} new call{'s' if n != 1 else ''} to make*"] + _bullets(rows, _exp_line)
    out += ["", f"<{dash_url()}|Open the Experiments tab>"]
    return _cap("\n".join(out))


def format_digest(snapshot, unlogged=None):
    """Daily digest text, or None when nothing needs action (section 9). Used in EXP_DIGEST_MODE=all."""
    snap = snapshot or {}
    unlogged = list(unlogged or [])
    if not actionable(snap, unlogged):
        return None
    s = snap.get("summary") or {}
    exps = [r for r in snap.get("experiments") or [] if r.get("health") and not r.get("decision_pending")]
    guard = [r for r in exps if r["health"] == "guardrail_breach"]
    calls = [r for r in exps if r["health"] in ("callable_win", "callable_loss", "needs_call")]
    stale = [r for r in exps if r.get("stale") and r not in calls and r not in guard]
    head = []
    if s.get("needs_call"):
        head.append(f"{s['needs_call']} need{'s' if s['needs_call'] == 1 else ''} a call")
    if s.get("stale"):
        head.append(f"{s['stale']} stale")
    if s.get("guardrail"):
        head.append(f"{s['guardrail']} guardrail alert{'s' if s['guardrail'] != 1 else ''}")
    if unlogged:
        head.append(f"{len(unlogged)} unlogged change{'s' if len(unlogged) != 1 else ''}")
    out = [f"*Experiments today: {', '.join(head)}*"]
    if guard:
        out += ["", "*Guardrail alerts (pause or revert)*"] + _bullets(guard, _exp_line)
    if calls:
        out += ["", "*Calls due*"] + _bullets(calls, _exp_line)
    if stale:
        out += ["", "*Going stale*"] + _bullets(stale, _stale_line)
    if unlogged:
        out += ["", "*Shipped changes not in the registry* (add a changes[] entry, or they confound live tests)"]
        out += _bullets(unlogged, _change_line)
    healthy = s.get("healthy") or 0
    out += ["", f"{healthy} running healthy. <{dash_url()}|Open the Experiments tab>"]
    return _cap("\n".join(out))


def format_guardrail(row):
    lines = [f":rotating_light: *Guardrail breach: {_name(row)}*",
             f"{_esc(row.get('reason') or 'A guardrail crossed its threshold.')}"]
    for g in row.get("guardrails") or []:
        if isinstance(g, dict) and g.get("breached") and not row.get("result_hidden"):
            bits = [str(g.get("key") or "guardrail")]
            if g.get("p_breach") is not None:
                way = "rise" if g.get("max_drop_rel") is None and g.get("max_rise_rel") is not None else "drop"
                bits.append(f"{_pct(g['p_breach'])} chance of a real {way}")
            if g.get("max_drop_rel") is not None:
                bits.append(f"threshold: a drop of more than {_pct(g['max_drop_rel'])}")
            elif g.get("max_rise_rel") is not None:
                bits.append(f"threshold: a rise of more than {_pct(g['max_rise_rel'])}")
            lines.append("• " + _esc(", ".join(bits)))
    c = counts_line(row)
    if c:
        lines.append(c)
    lines.append(f"Recommended: *{_esc(row.get('action') or 'Pause or revert now')}*. <{dash_url()}|Open the dash>")
    return _cap("\n".join(lines))


def _tldr(row, limit=300):
    t = str((row.get("verdict") or {}).get("tldr") or row.get("reason") or "")
    return _esc(t if len(t) <= limit else t[: limit - 1].rstrip() + "…")


def format_weekly(snapshot, today=None):
    """Monday "Weekly call" agenda; None when nothing is in rotation, the backlog is empty and nothing was
    decided in the 7 days before ``today``."""
    snap = snapshot or {}
    today = today or _dt.datetime.now(_dt.timezone.utc).date()
    if isinstance(today, str):
        today = _dt.date.fromisoformat(today[:10])
    lo = today - _dt.timedelta(days=7)
    decided = []
    for d in snap.get("decided") or []:
        try:
            dd = _dt.date.fromisoformat(str(d.get("decided_on"))[:10])
        except ValueError:
            continue
        if lo <= dd < today:
            decided.append(d)
    decided.sort(key=lambda d: str(d.get("decided_on")))
    by_id = {r.get("id"): r for r in snap.get("experiments") or [] if isinstance(r, dict)}
    rot = snap.get("rotation") or {}
    rotation = [by_id[i] for i in rot.get("in_rotation") or [] if i in by_id]
    if rot.get("backlog") is None:     # older snapshot: everything live and undecided is backlog
        backlog = [r for r in by_id.values() if r.get("health") and not r.get("decision_pending")
                   and not r.get("in_rotation")]
    else:
        backlog = [by_id[i] for i in rot.get("backlog") or [] if i in by_id]
    pending = [r for r in by_id.values() if r.get("decision_pending")]
    if not rotation and not backlog and not decided:
        return None
    if action_style():
        return _weekly_action([r for r in rotation + backlog if not r.get("decision_pending")], today)
    out = [f"*Weekly call, {today.isoformat()}: {len(rotation)} in rotation (max {rot.get('max', 3)}), "
           f"{len(backlog)} in the backlog, {len(decided)} decided last week*"]
    if rot.get("over_cap"):
        out.append(":warning: More than the maximum are in rotation: pick which to drop.")
    if rotation:
        out += ["", "*In rotation: call or keep each*"]
        for r in rotation:
            out.append(f"• *{_name(r)}*: {_tldr(r)}\n    Recommended: *{_esc(_rec_label(r))}*")
    else:
        out += ["", "*Nothing in rotation.* Pick up to 3 from the backlog to run this week."]
    if backlog:
        out += ["", f"*Backlog: {len(backlog)} to clear* (top {min(MAX_ITEMS, len(backlog))} with recommended calls)"]
        out += _bullets(backlog, lambda r: f"• *{_name(r)}*: {_esc(_rec_label(r))}")
    if pending:
        out += ["", f"{len(pending)} decided in the dash, waiting for the registry update."]
    if decided:
        out += ["", f"*Decided last week: {len(decided)}*"]
        for d in decided[:MAX_ITEMS * 2]:
            outcome = d.get("outcome") or d.get("status") or "decided"
            take = d.get("takeaway") or d.get("decision") or "no takeaway recorded"
            out.append(f"• *{_name(d)}*: {_esc(outcome)}. {_esc(take)}")
    out += ["", f"To decide: open the experiment in the dash and add a *Decision* note. <{dash_url()}|Open the dash>"]
    return _cap("\n".join(out))


WEEKLY_MAX = 8


# What each live test is about, in everyday words, for the weekly call. Kept here and not in the registry, so the
# Experiments tab does not change. A plain_name in the registry wins.
WEEKLY_NAMES={
"EXP-2026-12-price-anchors":"Higher plan prices for half of new accounts ($39 / $89 / $150)",
"EXP-2027-01-event-qr-offer":"A lower price for couples who scan our code at the DC and Chicago expos",
"EXP-2026-12-signup-consent":"Asking for an optional mobile number on the sign-up form",
"EXP-2027-01-phone-plans-layout":"All three plan prices on the first phone screen",
"EXP-2026-12-price-report-total-first":"Price Report opens on the total price",
"EXP-2027-01-onboarding-abc":"Three versions of the new sign-up welcome steps",
"EXP-2027-01-hide-venue":"Letting couples hide venues and see which they viewed",
"EXP-2026-12-nextday-pdfs":"A next-day email with three venues that have pricing PDFs",
"EXP-2026-12-welcome-body":"A shorter welcome email with one 'Start here' button",
}


def _plain_names():
    """{id: what the test is about in everyday words}: the list above, then any plain_name in the registry."""
    try:
        import json
        p = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "experiments", "experiment_log.json")
        with open(p, encoding="utf-8") as f:
            own = {e.get("id"): e.get("plain_name") for e in json.load(f).get("experiments") or [] if e.get("plain_name")}
        return dict(WEEKLY_NAMES, **own)
    except Exception:  # noqa: BLE001 - the list above still applies
        return dict(WEEKLY_NAMES)


def _weekly_action(rows, today):
    """DIGEST_ACTION=1 (owner 2026-12-29: "say a little more about each test"): the lead line, then one line per test
    that is due or running (what it is, where it stands, the call to make), at most 8, due ones first."""
    locks, plain, iso, items = _lock_dates(), _plain_names(), today.isoformat(), []
    for r in rows:
        day, rec, breach = _call_day(r, locks), _rec_label(r), r.get("health") == "guardrail_breach"
        due = breach or ("" < day <= iso and not _keep_running(r))
        if not day:
            stands = "no date set"
        elif day > iso:
            n = (_dt.date.fromisoformat(day) - today).days
            stands = f"{n} day{'' if n == 1 else 's'} left, due {day[5:]}"
        elif day == iso:
            stands = "due today"
        else:
            stands = f"was due {day[5:]}"
        if breach:
            call = rec or "Pause or revert"
        elif not due:               # nothing is read before its date
            call = "keep running"
        else:
            call = rec or "decide"
        name = str(plain.get(r.get("id")) or r.get("plain_name") or r.get("name") or r.get("id") or "?")
        name = _esc(name if len(name) <= 90 else name[:89].rstrip() + "…")
        call = _esc(re.sub(r"^Keep running.*", "keep running", call))
        items.append((not due, day or "9999", f"• {name}: {stands}. Call: {call}", due))
    items.sort(key=lambda x: x[:2])
    need = sum(1 for x in items if x[3])
    head = (f"*Weekly call, {iso}: decide {need} test{'' if need == 1 else 's'}*" if need else
            f"*Weekly call, {iso}:* nothing to decide; {len(items)} test{'' if len(items) == 1 else 's'} running.")
    out = [head] + [x[2] for x in items[:WEEKLY_MAX]]
    more = len(items) - WEEKLY_MAX
    link = f"<{dash_url()}|Open the dash>"
    out.append(f"and {more} more on the dash · {link}" if more > 0 else link)
    return "\n".join(out)


def _cap(text):
    if len(text) <= MAX_CHARS:
        return text
    return text[: MAX_CHARS - 40].rstrip() + f"\n...(cut; see <{dash_url()}|the dash>)"


def send(text, http=None):
    """Post ``text`` as a DM. Never raises. Returns {ok, dry_run, error}."""
    try:
        if not text:
            return {"ok": False, "dry_run": dry_run(), "error": "empty message"}
        if dry_run():
            log.warning("DRY_RUN: would DM the owner:\n%s", text)
            return {"ok": True, "dry_run": True, "error": None}
        token = os.environ.get("SLACK_BOT_TOKEN", "")
        channel = os.environ.get("SLACK_DM_CHANNEL", "")
        if not token or not channel:
            log.error("Slack not configured (SLACK_BOT_TOKEN / SLACK_DM_CHANNEL); message not sent")
            return {"ok": False, "dry_run": False, "error": "not configured"}
        if http is None:
            import requests as http  # noqa: PLC0415 - lazy so import stays network-free
        r = http.post(SLACK_URL, headers={"Authorization": f"Bearer {token}"},
                      json={"channel": channel, "text": text, "unfurl_links": False,
                            "unfurl_media": False, "mrkdwn": True}, timeout=20)
        try:
            body = r.json()
        except Exception:
            body = {}
        if body.get("ok"):
            return {"ok": True, "dry_run": False, "error": None}
        err = body.get("error") or f"HTTP {getattr(r, 'status_code', '?')}"
        log.error("Slack DM failed: %s", err)
        return {"ok": False, "dry_run": False, "error": err}
    except Exception as exc:  # never raise out of send
        log.error("Slack DM failed: %s: %s", type(exc).__name__, exc)
        return {"ok": False, "dry_run": dry_run(), "error": f"{type(exc).__name__}: {exc}"}
