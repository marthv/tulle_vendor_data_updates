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
import free_mode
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
        self.price_limit = False     # no Price Report, and this chat carries a price limit (nobody checks it for them)
        self.event = None            # sent only once the counted row is saved
        self.done = self.counted = False
        self.cut = False             # an amount was taken out of this answer
        self.own = set()             # numbers the couple typed: theirs to hear back, never a venue's price

    def left(self):
        return max(0, limit(self.uid) - self.used - (1 if self.counted else 0))


    @property
    def report(self):
        """Their plan shows the Price Report elsewhere: exact figures and the all-in total."""
        return self.plan == assistant_access.FOUR_WEEK

    @property
    def summaries(self):
        """A 1-week buyer: the answer adds what our reading of each shown venue's pricing PDF holds (trial_prices)."""
        return self.plan == assistant_access.ONE_WEEK

    @property
    def pdf_only(self):
        """A current plan without the Price Report: they can open the pricing PDFs, and the answer carries no figure."""
        return self.plan in PDF_PLANS


PDF_PLANS = (assistant_access.ONE_WEEK, assistant_access.NO_PURCHASE, assistant_access.PLAN_UNREAD)
SHORT_PLANS = (assistant_access.FOUR_WEEK,) + PDF_PLANS


def _preview(uid):
    """A listed test account (REC_ASSISTANT_FREE_PREVIEW_IDS): covered while the switch is off, and only that account."""
    try:
        return int(uid) in config.ASSISTANT_FREE_PREVIEW_IDS or int(uid) in config.FREE_VALUE_PREVIEW_IDS
    except (TypeError, ValueError):
        return False


def limit(uid):
    """Free questions for this account. No account given = 0, so a call that forgets the account opens nothing."""
    if uid is None:
        return 0
    on = max(0, config.ASSISTANT_FREE_QUESTIONS)
    return on or (PREVIEW_QUESTIONS if _preview(uid) else 0)


# The experiment's two halves (owner 2026-12-27: half, logged, trackable). The half comes from the account id alone
# (split), so it survives a restart and a purchase. While the switch is on every server event carries it: who was
# actually in the test is decided by the exposure events, never by having the property. _ARMS is for the page's tag.
ARM_TEST, ARM_HOLDOUT, ARM_PROP = "free3", "holdout", "free_q_arm"
ARM_PREVIEW = "preview"       # a listed test account: behaves as the test half, and reports leave it out
PREVIEW_QUESTIONS = 3
_ARMS = {}


def split(uid):
    if _preview(uid):
        return ARM_TEST
    n = int(hashlib.sha256(("assistant-free-3:%d" % int(uid)).encode()).hexdigest(), 16) % 100
    return ARM_TEST if n < config.ASSISTANT_FREE_QUESTIONS_PCT else ARM_HOLDOUT


def _label(uid):
    """The half as written on events: a listed test account is its own label, so it is never counted as the test."""
    return ARM_PREVIEW if _preview(uid) else split(uid)


def arm_of(uid):
    """'free3' | 'holdout' | 'preview' for an account seen as part of the test since the switch went on, else ''."""
    try:
        return _ARMS.get(int(uid), "") if limit(uid) else ""
    except (TypeError, ValueError):
        return ""


def event_arm(uid):
    """The half stamped on an event: from the account id alone, so a buyer keeps it after a restart. '' = switch off."""
    try:
        return _label(uid) if limit(uid) else ""
    except (TypeError, ValueError):
        return ""


def _enrolled(user):
    """(refusal code, plan label, arm) for an account in the experiment (either half), else None."""
    if not limit(user.get("id")) or xano.has_forever(user) or user.get(assistant_access.VENDOR_FLAG_FIELD) is True:
        return None
    try:
        uid = int(user.get("id"))
    except (TypeError, ValueError):
        return None
    ok, code = assistant_access.verdict(user)
    if ok or code not in (assistant_access.MEMBERS_ONLY, assistant_access.REASON):
        return None
    half = split(uid)
    _ARMS[uid] = _label(uid)
    if xano.has_paid_access(user):
        return code, assistant_access.current_plan(user), half
    return code, ("lapsed_plan" if user.get("date_until_access") else "free"), half


def eligible(user):
    """(refusal code, plan label) for an account that gets the free questions, else None."""
    got = _enrolled(user)
    return got[:2] if got and got[2] == ARM_TEST else None


def _tally(uid, usage=None):
    """(counted questions, auto messages) from the usage rows and this process. Raises when the rows cannot be read.
    usage: this request's rows, already read."""
    rows = [r for r in (xano.user_usage(uid) if usage is None else usage) if r.get("status") == "ok"]
    asked = sum(1 for r in rows if r.get("kind") == KIND
                and str(r.get("tools") or "") not in guards.FREE_CLARIFY_TOOLS_DYM)
    auto = sum(1 for r in rows if r.get("kind") == AUTO_KIND)
    return max(asked, _TOTAL.get(uid, 0)), max(auto, _AUTO.get(uid, 0))


def _peek(user, usage=None):
    """(code, plan, used) or None (not covered, or the count is unreadable = no free question)."""
    got = eligible(user)
    if not got:
        return None
    try:
        used = _tally(int(user["id"]), usage)[0]
    except Exception as e:
        print("free_trial: count unreadable:", repr(e)[:160])
        return None
    return got[0], got[1], used


def current(user=None):
    t = _TICKET.get()
    return t if t and (user is None or t.uid == int(user.get("id") or 0)) else None


def summaries(user):
    """Outside a question (a reopened chat): a trial account on a 1-week plan."""
    got = eligible(user)
    return bool(got and got[1] == assistant_access.ONE_WEEK)


def pdf_only(user):
    """Outside a question (a reopened chat): a trial account with a current plan that has no Price Report."""
    got = eligible(user)
    return bool(got and got[1] in PDF_PLANS)


def carry_limit(history):
    """A price limit said earlier in this chat still stands, so later answers in it admit it too."""
    t = _TICKET.get()
    if t:
        t.own |= own_amounts(history)
    if not t or t.report or t.auto:
        return
    for turn in history or ():
        said = str(turn.get("text") or turn.get("content") or "").strip()
        if turn.get("role") == "user" and not said.startswith(_AUTO_HEAD) and has_price_limit(said):
            t.price_limit = True


def own_amounts(history):
    return free_mode.own_amounts(str(t.get("text") or t.get("content") or "")
                                 for t in history or () if t.get("role") == "user")


def no_prices(user):
    """A trial account with no price access: every plan here but the one that shows the Price Report."""
    got = eligible(user)
    return bool(got and got[1] != assistant_access.FOUR_WEEK)


def is_open(user):
    """Questions remain (read routes stay usable and the page must not be told it is locked)."""
    got = _peek(user)
    return bool(got and got[2] < limit(user.get("id")))


def covered(user):
    """An account the trial covers, used up or not: its card's pricing PDF button keeps working."""
    return bool(eligible(user))


def may_read_chat(user, chat):
    """A trial account may reopen only a conversation begun at or after its first trial question, while questions remain:
    older chats (made with a plan) stay hidden as today."""
    got = _peek(user)
    if not got or got[2] >= limit(user.get("id")):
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
        state = "used" if used >= limit(uid) else "busy" if used + busy >= limit(uid) else "ok"
        if state == "ok":
            _INFLIGHT[uid] = busy + 1
    if state == "busy":
        raise HTTPException(409, {"status": "busy", "text": "Still answering your last question."})
    if state == "used":
        _event(uid, "rec_free_trial_paywall", {"reason": "after_%d_questions" % limit(uid), "where": "fourth_ask",
                                               "plan": plan})
        try:
            xano.log_usage({"user_id": uid, "kind": "refine", "chat_id": 0, "model": config.MODEL, "tier": "free",
                            "status": REASON})
        except Exception as e:
            print("free_trial: refusal log failed:", repr(e)[:160])
        raise HTTPException(402, dict(assistant_access.refusal(user, code), status=REASON, reason=REASON,
                                      free_trial={"left": 0, "limit": limit(uid)}))
    ticket = Ticket(uid, used, auto, code, plan)
    ticket.price_limit = not ticket.report and not is_auto and has_price_limit(text)
    ticket.own = free_mode.own_amounts([text])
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
    True = this row is that count, so it must be saved before the answer is returned (a restart must not lose it):
    then saved() when the write lands, or unsave() when it does not."""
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
    t.event = {"plan": t.plan, "question_number": number,
               "prices": "report" if t.report else "pdf_only" if t.pdf_only else "locked"}
    return True


def saved():
    t = _TICKET.get()
    if t and t.event:
        props, t.event = t.event, None
        _event(t.uid, "rec_free_trial_question", props)


def unsave(row):
    """The counted row was not written and no answer goes out: give the question (or uncounted place) back."""
    t = _TICKET.get()
    if not t:
        return
    with _LOCK:
        store = _AUTO if row.get("kind") == AUTO_KIND else _TOTAL
        store[t.uid] = max(0, store.get(t.uid, 0) - 1)
    t.counted, t.event = False, None


# A price limit in the couple's own words. A plan-less trial answer never checks it, so code says so.
_AMOUNT = (r"(?:\$\s?\d[\d,.]*\s?[kK]?|\b\d[\d,.]*\s?(?:k|K|grand|thousand|dollars?)\b|"
           r"\b\d{1,3}(?:,\d{3})+\b|\b(?!20[2-3]\d\b)\d{4,6}\b)")
_LIMIT_WORD = (r"\b(?:under|below|less than|no more than|not more than|up to|within|max(?:imum)?|cheaper than|budget\w*|"
               r"(?:nothing|not) more than|spend(?:ing)?|afford\w*|fits?|price (?:range|limit|cap)|cap(?:ped)?)\b")
_HAS_LIMIT = re.compile(r"%s|%s.{0,25}?%s|%s.{0,25}?(?:%s|\bor (?:less|under|below)\b|\bmax\b)|"
                        r"\b(?:in|within|under|for|fits?) (?:my|our|the) (?:budget|price range)\b|"
                        r"\b(?:around|about|roughly) (?:\$\s?\d|\d[\d,.]*\s?(?:k|grand|thousand|dollars?)\b)"
                        % (r"\$\s?\d", _LIMIT_WORD, _AMOUNT, _AMOUNT, _LIMIT_WORD), re.I)
LIMIT_LINE = ("I haven't checked these against your price limit. "
              "Each venue's pricing PDF shows what it charges.")


def has_price_limit(text):
    return bool(_HAS_LIMIT.search(str(text or "")))


def add_limit_line(text):
    """Called after every price filter (they delete the model's own honest sentence)."""
    t = _TICKET.get()
    if not t or not t.price_limit or LIMIT_LINE in str(text or ""):
        return text
    return (LIMIT_LINE + "\n\n" + str(text or "")).strip()


# An older chat's figures, stripped before a trial model without the Price Report reads it: $ % k (agent._no_figures)
# plus bare amounts ("21,450", "32 thousand").
_BARE = re.compile(r"\b\d{1,3}(?:,\d{3})+\b|\b\d+(?:\.\d+)?\s?(?:thousand|grand)\b", re.I)


def strip_bare_figures(text):
    return " ".join(p for p in re.split(r"(?<=[.!?])\s+", text or "") if p and not _BARE.search(p)).strip()


# A current plan is never told that exact prices need Forever: it can open the PDFs now.
_PRICE_WORD = re.compile(r"\b(?:pric\w*|exact\w*|figures?|costs?|estimates?|breakdown|totals?|numbers?)\b", re.I)


def drop_forever_price_claims(text):
    out = []
    for line in str(text or "").split("\n"):
        parts = re.split(r"(?<=[.!?])\s+", line)
        kept = [p for p in parts if not (re.search(r"\bforever\b", p, re.I) and _PRICE_WORD.search(p))]
        if kept or not line.strip():
            out.append(" ".join(kept))
    return "\n".join(out).strip()


PDF_HINT = "Open the pricing PDF to see this venue's prices."


def strip_amounts(result, own=(), skip=None):
    """The answer (or stored turn) without any amount of money in its text, card lines and chips. skip(paragraph):
    a paragraph the code wrote itself, left as it is. Unchanged input comes back unchanged."""
    out, removed, paras = dict(result), 0, []
    for p in str(result.get("text") or "").split("\n\n"):
        if skip and skip(p):
            paras.append(p)
            continue
        kept, n = free_mode.drop_amounts(p, own)
        removed += n
        if kept or not n:
            paras.append(kept)
    if removed:
        text = "\n\n".join(paras).strip()
        out["text"] = text or ("Here's what I found." if result.get("cards") else PDF_HINT)
    for key in ("cards", "more_cards"):
        if result.get(key):
            out[key] = [dict(c, **{f: ("" if f == "reason" else free_mode.drop_amounts(c[f], own)[0])
                                   for f in ("reason", "description") if c.get(f) and free_mode.has_amount(c[f], own)})
                        for c in result[key]]
    if result.get("chips"):
        out["chips"] = [c for c in result["chips"] if not free_mode.has_amount(c, own)]
    return out


def price_guard(result):
    """A trial answer for an account with no price access: no amount in any form. Everyone else: as it is."""
    t = _TICKET.get()
    if not t or t.report:
        return result
    out = strip_amounts(result, t.own)
    t.cut = t.cut or out.get("text") != result.get("text")   # trial_prices still owes this answer its PDF pointer
    return out


def answer_filters(result):
    """The trial's last pass over a finished answer (text and card lines), after the price-free guard."""
    t = _TICKET.get()
    if not t:
        return result
    result = price_guard(result)
    def clean(s):
        if not t.report:                  # no Price Report: no computed verdict against their budget
            s = drop_budget_claims(s)
        if t.plan in SHORT_PLANS:
            s = drop_forever_price_claims(s)
        return s
    out = dict(result, text=clean(result.get("text")),
               cards=[dict(c, reason=clean(c["reason"])) if c.get("reason") else c for c in result.get("cards") or []])
    out["text"] = add_limit_line(out["text"])
    return out


# A trial question never says how a venue sits against a budget: asking again with another number would narrow the price.
_BUDGET_WORD = re.compile(r"\bbudget(?:ed)?\b|\bprice range\b|\bto spend\b|\b(?:your|that) number\b|\bspending\b", re.I)
_AGAINST = re.compile(r"\b(?:over|under|above|below|beyond|within|inside|outside|exceed(?:s|ed|ing)?|fit(?:s|ting)?|"
                      r"stretch|afford\w*|too|out of|left out|because|more than|less than|rul(?:e|ed|es) out)\b", re.I)
_PRICED_OUT = re.compile(r"\b(?:too high|too expensive|too pricey|priced out)\b|"
                         r"\b(?:in|within) (?:your|the|that) (?:budget|price range)\b", re.I)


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


def page_fields(left, uid):
    """The page-state keys for a trial account (over app._tier_fields): a count, and no lock or paywall."""
    return {"tier": "free", "questions_left": left, "free_refines_left": left, "feedback_required": False,
            "feedback_suggested": False, "free_feedback_required": False, "paywall": False, "free_daily_mode": False,
            "free_daily_limit": None, "free_phase": None, "free_initial_limit": None,
            "free_trial": {"left": left, "limit": limit(uid)}}


def screen(uid):
    """What the page may draw before anything is read from Xano: is the free-question screen on for this account id, and
    which half is it in. Reads nothing. The server still decides every question from the signed-in account."""
    off = {"on": False, "half": ""}
    try:
        uid = int(uid)
    except (TypeError, ValueError):
        return off
    if uid <= 0 or config.KILL_SWITCH or not limit(uid):
        return off
    # no word on the preview list: a listed id reads like any other in the test half
    return {"on": True, "half": "test" if split(uid) == ARM_TEST else "holdout"}


def status_override(user, usage=None):
    """Extra /rec/status keys. {} when not covered. Questions left: not locked. Used up: today's keys plus the count.
    usage: this request's usage rows, already read (status reads them once)."""
    got = _peek(user, usage)
    half = arm_of(user.get("id"))          # both halves: the page can put it on its own plans-page events
    tag = {ARM_PROP: half} if half else {}
    if not got:
        if not half:
            _enrolled(user)
            half = arm_of(user.get("id"))
            tag = {ARM_PROP: half} if half else {}
        return tag
    uid = user.get("id")
    tag = {ARM_PROP: ARM_PREVIEW if _preview(uid) else ARM_TEST}
    left = max(0, limit(uid) - got[2])
    if not left:
        return dict(tag, free_trial={"left": 0, "limit": limit(uid)})
    return dict(page_fields(left, uid), assistant_access=True, assistant_locked=False, assistant_refusal=None, **tag)


def _event(uid, name, props):
    try:
        threading.Thread(target=xano.mp_track, args=(uid, name, dict(props, source="rec_service")), daemon=True).start()
    except Exception:
        pass


def reset():
    _ARMS.clear()
    with _LOCK:
        _TOTAL.clear(), _AUTO.clear(), _INFLIGHT.clear(), _HELD.clear()
