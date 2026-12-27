"""N free Assistant questions for every account without Forever (owner 2026-12-27: "everyone gets 3 free questions"),
then today's locked state. OFF by default (REC_ASSISTANT_FREE_QUESTIONS=0): every function here is then a no-op.

Only accounts the Assistant refuses today get it (assistant_access: a free couple, a lapsed plan, a short plan bought
after the switch). Forever, anyone let in today, vendors and unreadable payment logs are untouched.
A trial question is its own usage-row kind ("trial_q"), so questions asked before the switch never count, a new chat or
device cannot reset it, and reports can read the experiment apart. "trial_auto" (the automatic details-updated message and
profile-answer waivers, at most AUTO_FREE_MAX together) is not counted; the sign-up question is counted. Counting is per account; one server process, so a lock and an
in-memory tally cover the gap before the background row write lands."""
import contextlib
import contextvars
import hashlib
import re
import threading

from fastapi import HTTPException

import assistant_access
import config
import guards
import xano

REASON = "assistant_free_used"
KIND, AUTO_KIND = "trial_q", "trial_auto"
AUTO_FREE_MAX = 3                        # every uncounted route together (the automatic message, profile answers)
_AUTO_HEAD, _AUTO_TAIL = "I updated my wedding details (", "Refresh my picks with the new details."
TOOL_TEXT = "That tool comes with Forever. You can still ask me a question."

_LOCK = threading.Lock()
_TOTAL, _AUTO, _INFLIGHT = {}, {}, {}    # account id -> counted here / uncounted here / admitted, not finished
_HELD = {}                               # account id -> uncounted places taken by questions still being answered
_TICKET = contextvars.ContextVar("free_trial", default=None)


class Ticket:
    def __init__(self, uid, used, auto_used, code, plan):
        self.uid, self.used, self.auto_used, self.code, self.plan = uid, used, auto_used, code, plan
        self.auto = False            # holds one of the uncounted places
        self.done = self.counted = False

    def left(self):
        return max(0, limit() - self.used - (1 if self.counted else 0))


def limit():
    return max(0, config.ASSISTANT_FREE_QUESTIONS)


# The experiment's two halves (owner 2026-12-27: half, logged, trackable). The half comes from the account id alone
# (split), so it survives a restart and a purchase. While the switch is on every server event carries it: who was
# actually in the test is decided by the exposure events, never by having the property. _ARMS is for the page's tag.
ARM_TEST, ARM_HOLDOUT, ARM_PROP = "free3", "holdout", "free_q_arm"
_ARMS = {}


def split(uid):
    n = int(hashlib.sha256(("assistant-free-3:%d" % int(uid)).encode()).hexdigest(), 16) % 100
    return ARM_TEST if n < config.ASSISTANT_FREE_QUESTIONS_PCT else ARM_HOLDOUT


def arm_of(uid):
    """'free3' | 'holdout' for an account seen as part of the test since the switch went on, else ''."""
    try:
        return _ARMS.get(int(uid), "") if limit() else ""
    except (TypeError, ValueError):
        return ""


def event_arm(uid):
    """The half stamped on an event: from the account id alone, so a buyer keeps it after a restart. '' = switch off."""
    try:
        return split(uid) if limit() else ""
    except (TypeError, ValueError):
        return ""


def _enrolled(user):
    """(refusal code, plan label, arm) for an account in the experiment (either half), else None."""
    if not limit() or xano.has_forever(user) or user.get(assistant_access.VENDOR_FLAG_FIELD) is True:
        return None
    try:
        uid = int(user.get("id"))
    except (TypeError, ValueError):
        return None
    ok, code = assistant_access.verdict(user)
    if ok or code not in (assistant_access.MEMBERS_ONLY, assistant_access.REASON):
        return None
    half = _ARMS[uid] = split(uid)
    if xano.has_paid_access(user):
        return code, "short_plan", half
    return code, ("lapsed_plan" if user.get("date_until_access") else "free"), half


def eligible(user):
    """(refusal code, plan label) for an account that gets the free questions, else None."""
    got = _enrolled(user)
    return got[:2] if got and got[2] == ARM_TEST else None


def _tally(uid):
    """(counted questions, auto messages) from the usage rows and this process. Raises when the rows cannot be read."""
    rows = [r for r in xano.user_usage(uid) if r.get("status") == "ok"]
    asked = sum(1 for r in rows if r.get("kind") == KIND
                and str(r.get("tools") or "") not in guards.FREE_CLARIFY_TOOLS_DYM)
    auto = sum(1 for r in rows if r.get("kind") == AUTO_KIND)
    return max(asked, _TOTAL.get(uid, 0)), max(auto, _AUTO.get(uid, 0))


def _peek(user):
    """(code, plan, used) or None (not covered, or the count is unreadable = no free question)."""
    got = eligible(user)
    if not got:
        return None
    try:
        used = _tally(int(user["id"]))[0]
    except Exception as e:
        print("free_trial: count unreadable:", repr(e)[:160])
        return None
    return got[0], got[1], used


def current(user=None):
    t = _TICKET.get()
    return t if t and (user is None or t.uid == int(user.get("id") or 0)) else None


def is_open(user):
    """Questions remain (read routes stay usable and the page must not be told it is locked)."""
    got = _peek(user)
    return bool(got and got[2] < limit())


def covered(user):
    """An account the trial covers, used up or not: its card's pricing PDF button keeps working."""
    return bool(eligible(user))


def may_read_chat(user, chat):
    """A trial account may reopen only a conversation begun at or after its first trial question, while questions remain:
    older chats (made with a plan) stay hidden as today."""
    got = _peek(user)
    if not got or got[2] >= limit():
        return False
    try:
        first = min(int(r["created_at"]) for r in xano.user_usage(int(user["id"]))
                    if r.get("kind") in (KIND, AUTO_KIND) and r.get("created_at"))
        return int(chat.get("created_at") or 0) >= first - 60000
    except Exception:
        return False


@contextlib.contextmanager
def question(user, text=""):
    """Wraps one typed question / Show 3 more. Not covered: yields None, nothing changes. Covered with a question left:
    holds a slot and yields the ticket. Used up: raises 402 (REASON). The last slot already in flight: 409 busy."""
    got = eligible(user)
    if not got:
        yield None
        return
    code, plan = got
    uid = int(user["id"])
    try:
        used, auto = _tally(uid)
    except Exception as e:
        print("free_trial: count unreadable, no free question:", repr(e)[:160])
        yield None
        return
    text = (text or "").strip()
    is_auto = text.startswith(_AUTO_HEAD) and text.endswith(_AUTO_TAIL)
    with _LOCK:
        used, auto = max(used, _TOTAL.get(uid, 0)), max(auto, _AUTO.get(uid, 0))
        busy = _INFLIGHT.get(uid, 0)
        state = "used" if used >= limit() else "busy" if used + busy >= limit() else "ok"
        if state == "ok":
            _INFLIGHT[uid] = busy + 1
    if state == "busy":
        raise HTTPException(409, {"status": "busy", "text": "Still answering your last question."})
    if state == "used":
        _event(uid, "rec_free_trial_paywall", {"reason": "after_%d_questions" % limit(), "where": "fourth_ask",
                                               "plan": plan})
        try:
            xano.log_usage({"user_id": uid, "kind": "refine", "chat_id": 0, "model": config.MODEL, "tier": "free",
                            "status": REASON})
        except Exception as e:
            print("free_trial: refusal log failed:", repr(e)[:160])
        raise HTTPException(402, dict(assistant_access.refusal(user, code), status=REASON, reason=REASON,
                                      free_trial={"left": 0, "limit": limit()}))
    ticket = Ticket(uid, used, auto, code, plan)
    if is_auto:
        _take_uncounted(ticket)
    token = _TICKET.set(ticket)
    try:
        yield ticket
    finally:
        _TICKET.reset(token)
        with _LOCK:
            _INFLIGHT[uid] = max(0, _INFLIGHT.get(uid, 0) - 1)
            if ticket.auto and not ticket.done:
                _HELD[uid] = max(0, _HELD.get(uid, 0) - 1)


def _take_uncounted(t):
    """One of the AUTO_FREE_MAX uncounted places, held until the answer is recorded so questions sent together
    cannot all take the last one. None left: the question is counted."""
    with _LOCK:
        held = _HELD.get(t.uid, 0)
        if max(t.auto_used, _AUTO.get(t.uid, 0)) + held < AUTO_FREE_MAX:
            _HELD[t.uid] = held + 1
            t.auto = True


def row_kind(waived=False):
    t = _TICKET.get()
    if waived and not t.auto:
        _take_uncounted(t)
    return AUTO_KIND if t.auto else KIND


def record(row):
    """Every usage row passes here before it is written: a successful trial answer is counted once per request.
    True = this row is that count, so it must be saved before the answer is returned (a restart must not lose it)."""
    t = _TICKET.get()
    if not t or t.done or row.get("status") != "ok" or row.get("kind") not in (KIND, AUTO_KIND):
        return
    if str(row.get("tools") or "") in guards.FREE_CLARIFY_TOOLS_DYM:
        return
    t.done = True
    with _LOCK:
        if row["kind"] == AUTO_KIND:
            _AUTO[t.uid] = max(_AUTO.get(t.uid, 0), t.auto_used) + 1
            _HELD[t.uid] = max(0, _HELD.get(t.uid, 0) - 1)
            return True
        t.counted = True
        # one more than the higher of memory and the stored count, so answers finishing together each add one
        _TOTAL[t.uid] = max(_TOTAL.get(t.uid, 0), t.used) + 1
        number = _TOTAL[t.uid]
    _event(t.uid, "rec_free_trial_question", {"plan": t.plan, "question_number": number,
                                              "prices": "plan" if t.plan == "short_plan" else "locked"})
    return True


# A trial question never says how a venue sits against a budget: asking again with another number would narrow the price.
_BUDGET_WORD = re.compile(r"\bbudget(?:ed)?\b|\bprice range\b|\bto spend\b|\b(?:your|that) number\b|\bspending\b", re.I)
_AGAINST = re.compile(r"\b(?:over|under|above|below|beyond|within|inside|outside|exceed(?:s|ed|ing)?|fit(?:s|ting)?|"
                      r"stretch|afford\w*|too|out of|left out|because|more than|less than|rul(?:e|ed|es) out)\b", re.I)
_PRICED_OUT = re.compile(r"\b(?:too high|too expensive|too pricey|priced out)\b", re.I)


def drop_budget_claims(text):
    """The answer without any sentence that places a venue against their budget. Questions stay."""
    out = []
    for line in str(text or "").split("\n"):
        parts = re.split(r"(?<=[.!?])\s+", line)
        kept = [p for p in parts if p.rstrip().endswith("?")
                or not (_PRICED_OUT.search(p) or (_BUDGET_WORD.search(p) and _AGAINST.search(p)))]
        if kept or not line.strip():
            out.append(" ".join(kept))
    return "\n".join(out).strip()


def page_fields(left):
    """The page-state keys for a trial account (over app._tier_fields): a count, and no lock or paywall."""
    return {"tier": "free", "questions_left": left, "free_refines_left": left, "feedback_required": False,
            "feedback_suggested": False, "free_feedback_required": False, "paywall": False, "free_daily_mode": False,
            "free_daily_limit": None, "free_phase": None, "free_initial_limit": None,
            "free_trial": {"left": left, "limit": limit()}}


def status_override(user):
    """Extra /rec/status keys. {} when not covered. Questions left: not locked. Used up: today's keys plus the count."""
    got = _peek(user)
    half = arm_of(user.get("id"))          # both halves: the page can put it on its own plans-page events
    tag = {ARM_PROP: half} if half else {}
    if not got:
        if not half:
            _enrolled(user)
            half = arm_of(user.get("id"))
            tag = {ARM_PROP: half} if half else {}
        return tag
    tag = {ARM_PROP: ARM_TEST}
    left = max(0, limit() - got[2])
    if not left:
        return dict(tag, free_trial={"left": 0, "limit": limit()})
    return dict(page_fields(left), assistant_access=True, assistant_locked=False, assistant_refusal=None, **tag)


def _event(uid, name, props):
    try:
        threading.Thread(target=xano.mp_track, args=(uid, name, dict(props, source="rec_service")), daemon=True).start()
    except Exception:
        pass


def reset():
    _ARMS.clear()
    with _LOCK:
        _TOTAL.clear(), _AUTO.clear(), _INFLIGHT.clear(), _HELD.clear()
