"""The request kinds the open bot answers (BOT_OPEN=1; owner 2026-12-29). route() runs before the other commands;
None = not one of these, the bot carries on as before.

  look up a user            read-only; only people on LOOKUP_USER_IDS; no email address or name is posted
  how is a test doing       read-only; a split test is never read before its date
  record a call on a test   a card; Approve (REPLY_APPROVERS) files a Decision note on the experiments engine
  Mixpanel / Brevo results  read-only; says what is missing when it can't read them
  draft an email            a card; see couple_email.py
  change data               listing edits keep their own cards (what they touch is added); the rest says why not

Nothing here writes to Xano, and nothing is changed or sent without a press on a card."""
from __future__ import annotations

import json
import logging
import os
import re
import threading
import time
import uuid
from datetime import datetime, timezone

import config
import customer_lookup as cl
import engine as eng
import knowledge
import reports
import vendor_actions as va
from cards import esc

log = logging.getLogger("slack_qa.open")
ACT_CALL_OK, ACT_CALL_NO = "tb_call_ok", "tb_call_no"

CAN_DO = ("I can: look up a user by account number; report on a test; record your call on a test; draft an email to a "
          "couple for approval; count venues, sign-ups and payments; hide, unhide or edit a listing and merge "
          "duplicates with approval.")
CANT = "I can't do that one from Slack. " + CAN_DO
STYLE = ("You are Tulle Bot. Never say you are read-only or cannot take actions. If asked for something you cannot do "
         "here, say in one line what you can do instead: " + CAN_DO)
HELP = ("I'm Tulle Bot (automated). Ask me to:\n"
        "• `look up user 34819` (or `look up this user` under an alert)\n"
        "• `what tests are running` / `how is the price test doing`\n"
        "• `call the sign-up consent test: keep` (or stop, keep running)\n"
        "• `draft an email to user 34819 about their venue search`\n"
        "• `how did the last Brevo campaigns do`\n"
        "• `hide V123 venue asked` / `change V123 website to example.com` / `merge V1 and V2`\n"
        "Nothing changes or sends until someone on the list presses Approve.")

# --- what is being asked ---------------------------------------------------------------------------------------
# The gate claims a message only when it is clearly one of the six kinds; everything else goes on unchanged.
# An instruction, not a question about the past: the verb comes first (after "can you" / "please" / a comma).
DO = r"(?:^|[,:]\s*)(?:(?:can|could|would|will)\s+you\s+)?(?:please\s+|pls\s+)?"
ASKS_ABOUT = re.compile(r"^\s*(?:when|did|do|does|why|have|has|had|was|were|is|are|who|how|what|which|where)\b", re.I)
# data questions the report and listing paths already answer
DATA = re.compile(r"\b(?:sign-?ups?|payments?|revenue|how many|count of|number of|export|csv|spreadsheet|download|"
                  r"venue (?:requests?|lookups?)|planner usage|nps|table \d+)\b", re.I)
COUNTING = re.compile(r"\b(?:how many|count of|number of|export|csv|spreadsheet|download)\b", re.I)

AMT = (r"(?:\$\s?\d[\d,.]*k?\b|\b\d{1,3}(?:,\d{3})+\b|\b\d{2,6}k?\b)"
       r"(?!\s*(?:words?|characters?|guests?|people|seats?|days?|%))")
MONEY_WORD = r"\b(?:prices?|pricing|fees?|rates?|minimum|per[- ](?:person|guest))\b"
MOVE = r"(?:change|set|update|fix|correct|edit|make|put|raise|lower|bump|drop|increase|decrease|reduce)\b"
PRICE_CHANGE = re.compile(
    DO + MOVE + r".{0,80}?" + MONEY_WORD + r".{0,60}?(?:\b(?:to|at|by)\b|=)\s*" + AMT
    + "|" + DO + r"(?:raise|lower|bump|drop|increase|decrease|reduce)\b.{0,40}?\bV\d+\b.{0,60}?\b(?:to|by)\b\s*" + AMT
    + "|" + DO + r"(?:make|put)\s+(?:it|V\d+)\s+(?:(?:to|at)\s+)?(?:\$\s?\d|(?<=at )\d{3})"
    + "|" + DO + r"(?:make|put)\s+it\s+(?:to|at)\s+" + AMT
    + "|" + r"\bV\d+(?:'s|’s)?\b.{0,40}?" + MONEY_WORD + r".{0,30}?\b(?:should be|is now|needs to be)\b\s*" + AMT,
    re.I | re.S)
ABOUT_A_TEST = re.compile(r"\b(?:tests?|experiments?|review date)\b", re.I)
ACCOUNT_REF = (r"(?:\b(?:user|couple|customer|account)\s*(?:id\s*)?#?\d+\b|\b(?:this|that|my)\s+(?:user|couple|customer|account)\b"
               r"|\baccount\b\s*(?:for\s+)?\S*@\S+|\b(?:user|couple|customer)'s\s+(?:account|plan|budget|access)\b)")
USER_CHANGE = re.compile(
    DO + r"(?:change|set|update|fix|correct|give|reset|extend|upgrade|delete|remove)\b"
    r"(?:.{0,160}?" + ACCOUNT_REF + r"|.{0,100}?\bbudget\b.{0,40}?\$\s?\d)", re.I | re.S)
EMAIL_ASK = re.compile(
    DO + r"(?:(?:draft|write|compose|prepare|send|shoot)\b[^?!\n]{0,90}?\b(?:e-?mail|reply|response|message|note)\b"
    r"|e-?mail\s+(?:user\b|this (?:user|couple)|the couple|them\b))", re.I)
COUPLE_REF = re.compile(r"\b(?:user|couple|customer)\b|\bthem\b|\bher\b|\bhim\b|@", re.I)
NOT_A_COUPLE = re.compile(r"\bto\s+(?:the\s+|our\s+|a\s+)?(?:venues?|vendors?|team|des|kate)\b", re.I)
# a second thing asked for in the same message
SECOND = re.compile(r"\s*(?:,\s*)?\b(?:and then|and also|and|then)\b\s+(?=(?:please\s+)?(?:(?:draft|write|send|shoot)\s+"
                    r"(?:them|him|her|this|the|user|an?)\b|e-?mail\s+(?:them|him|her|user)\b|(?:hide|unhide)\s+V\d|merge\s+\S|"
                    r"change\s+V\d|call\s+(?:the|it)\b|look\s*up\b|how\s+(?:is|are)\b))", re.I)
UID = re.compile(r"\b(?:user|couple|customer|account)\s*(?:id\s*)?#?(\d{1,7})\b", re.I)
EMAIL = re.compile(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+")
USER_ASK = re.compile(r"\b(?:look\s*up|lookup|who is|pull up|tell me about|what (?:has|did|does|is)|show me|check)\b.{0,60}?"
                      r"(?:\b(?:this|that) (?:user|couple|customer|account)\b|\bthe (?:user|couple|customer|account)\b(?=\s*(?:[?.!,]|$|and\b))"
                      r"|\b(?:user|couple|customer|account)\s*(?:id\s*)?#?\d)"
                      r"|\b(?:look\s*up|lookup|pull up)\b.{0,40}?@|\bactivity (?:for|of)\b.{0,20}?\b(?:user|account)\b", re.I)
CALL = re.compile(r"^\s*(?:please\s+)?(?:record (?:the |my )?call(?: on)?|call)\s+(?:it on\s+)?(?P<name>.+?)\s*[:,\-–]\s*"
                  r"(?P<call>keep running|keep it running|let it run|keep|ship|stop|revert|shelve|inconclusive)\s*[.!]?\s*$", re.I)
MOVED = re.compile(r"^\s*(?:for\s+)?(?:the\s+)?(?P<name>.+?),?\s+we(?:'|’)?ve (?:moved away from|dropped|stopped)\b", re.I)
CALL_WORDS = {"keep": "ship", "ship": "ship", "stop": "revert", "revert": "revert", "shelve": "shelve",
              "inconclusive": "inconclusive", "keep running": "keep_running", "keep it running": "keep_running",
              "let it run": "keep_running"}
STATUS_OF = {"ship": "shipped", "revert": "reverted", "shelve": "shelved", "inconclusive": "inconclusive"}
TEST_LIST = re.compile(r"\b(?:what|which|list)\b.{0,30}\b(?:tests?|experiments?)\b.{0,30}\b(?:running|live|on|open)\b"
                       r"|\b(?:running|live|current) (?:tests|experiments)\b", re.I)
TEST_ONE = re.compile(r"\b(?:tests?|experiments?|a/b|EXP-\d{4})\b", re.I)
TEST_ASK = re.compile(r"\b(?:how|status|update (?:me )?on|results?|doing|report|where|when|due|read|verdict)\b", re.I)
PULL = re.compile(r"\b(?P<src>mix\s*panel|brevo)\b|\b(?:e-?mail (?:campaigns?|automations?)|automations?)\b"
                  r".{0,50}?\b(?:results?|doing|perform\w*|do)\b|\bhow (?:did|are|is)\b.{0,50}?\b(?:e-?mail campaigns?|automations?)\b",
                  re.I)
PULL_ASK = re.compile(r"\b(?:pull|show|get|give|sum|summari[sz]e|results?|how|numbers|stats|funnel|assess)\b", re.I)
VENUE_NEWS = re.compile(DO + r"(?:add|upload|create)\b.{0,60}?\b(?:venue|vendor|listing|pdf|pricing (?:guide|sheet))\b"
                        r"|\b(?:sent|sends|has|released|published)\b.{0,30}?\bnew\b.{0,20}?\b(?:pricing|price list|brochure)\b", re.I | re.S)


def route(bot, question: str, ev: dict) -> str | None:
    """One thing claimed = do it. Two things asked: both for a look up plus an email, else the first, and say so."""
    q = " ".join((question or "").split())
    parts = SECOND.split(q, maxsplit=1)
    if len(parts) == 1:
        return _claim(bot, q, q, ev)
    first, rest = parts[0].strip(" ,;."), parts[1].strip()
    out = _claim(bot, first, q, ev)
    if out is None:
        return None                              # the first thing belongs to an existing path: leave the whole message
    if out.startswith("lookup:ok") and EMAIL_ASK.search(rest):
        return out + "+" + (email_ask(bot, q, ev, _sayer(bot, ev)) or "open:email-not-done")
    bot.post(ev["channel"], f"Not done: the second part, \"{rest[:200]}\". Send it as its own message and I'll take it.",
             ev.get("thread_ts") or ev.get("ts"), footer=False)
    return out + "+second-not-done"


def _sayer(bot, ev: dict):
    def say(text):
        bot.post(ev["channel"], text, ev.get("thread_ts") or ev.get("ts"), footer=False, built=True)
    return say


def _claim(bot, q: str, whole: str, ev: dict) -> str | None:
    say = _sayer(bot, ev)
    asking = bool(ASKS_ABOUT.match(q))
    m = CALL.match(q) or MOVED.match(q)
    if m:
        return record_call(bot, m.group("name"), CALL_WORDS.get((m.groupdict().get("call") or "shelve").lower()), ev, say)
    edit = va.parse(q)
    if edit and edit.get("kind") == "vendor_edit" and edit.get("field"):
        return None                              # a listing edit the existing path makes a card for
    if not asking and PRICE_CHANGE.search(q) and not ABOUT_A_TEST.search(q):
        vid = re.search(r"\bV\d{1,6}\b", q, re.I)
        say("I won't change a price couples see: I have no price write, and no price changes without the source "
            "document named. " + (f"Ask `PDFs for {vid.group(0).upper()}` to see what we hold. " if vid else
                                  "Give me the listing's V-number and I'll list the documents we hold. ") + "Nothing was changed.")
        return "open:price-refused"
    one_account = bool(re.search(ACCOUNT_REF, q, re.I))
    src = PULL.search(q)
    about_test = bool(TEST_ONE.search(q) and TEST_ASK.search(q) and not COUNTING.search(q))
    if DATA.search(q) and not (one_account or about_test or (src and src.group("src")) or TEST_LIST.search(q)):
        return None                              # sign-ups, payments, counts: the report and listing paths
    if not asking and EMAIL_ASK.search(q) and (COUPLE_REF.search(q) or NOT_A_COUPLE.search(q) or target_of(bot, q, ev)[0]):
        return email_ask(bot, whole if whole == q else q, ev, say)
    if not asking and USER_CHANGE.search(q) and not re.search(r"\bV\d", q):
        return user_change(bot, q, ev, say)
    if USER_ASK.search(q) and not cl.WHAT_SEE.match(cl._clean(q)):
        return lookup(bot, q, ev)
    if TEST_LIST.search(q) and not COUNTING.search(q):
        say(test_list(bot))
        return "open:test-list"
    if src and src.group("src") and PULL_ASK.search(q) and not re.match(r"\s*(?:when|why|did)\b", q, re.I):
        return pull(src.group("src"), say)
    if about_test:
        hits = find_tests(bot, q)
        if hits:
            say("\n\n".join(test_report(bot, e) for e in hits[:2]))
            return "open:test-report"
    if src and not src.group("src"):
        return pull("brevo", say)
    if VENUE_NEWS.search(q):
        return venue_news(bot, q, say)
    return None


# --- tests (the registry and the engine) -----------------------------------------------------------------------
def registry(bot) -> list[dict]:
    load = getattr(bot.know, "load_registry", None) or knowledge.load_registry
    return [e for e in load().get("experiments") or [] if isinstance(e, dict)]


_FILLER = set("call record keep running stop ship revert shelve test tests experiment experiments how is the doing on "
              "status of a an we ve moved away from that for it our results result update what report where when due "
              "read verdict going".split())


def find_tests(bot, text: str) -> list[dict]:
    exps = registry(bot)
    by_id = [e for e in exps if str(e.get("id", "")).lower() in text.lower()]
    if by_id:
        return by_id
    def words(s):
        return {w.rstrip("s") for w in re.findall(r"[a-z0-9]+", str(s).lower().replace("-", " "))
                if len(w) > 1 and w not in _FILLER and w.rstrip("s") not in _FILLER}
    want = words(text)
    if not want:
        return []
    scored = []
    for e in exps:
        name = words(f"{e.get('id')} {e.get('name')}")
        score = len(want & name) / len(want) + 0.25 * len(want & words(e.get("one_line_test"))) / len(want)
        said = re.search(r"\b([a-z]{4,})\s+(?:test|experiment)\b", text.lower())         # "the price test"
        if said and re.search(rf"\b{said.group(1)}\s+(?:test|experiment)\b", str(e.get("name")).lower()):
            score += 0.5
        if score >= 0.5:
            scored.append((score + (0.1 if e.get("status") == "live" else 0), str(e.get("start_date") or ""), e))
    scored.sort(key=lambda t: (t[0], t[1]), reverse=True)
    if not scored:
        return []
    return [t[2] for t in scored if t[0] >= scored[0][0] - 0.05]


def _locked_until(entry) -> str:
    """'' = may be read; else the date it may not be read before."""
    try:
        rl = knowledge.readlock_module()
        if rl.hidden(entry):
            d = rl.read_date(entry)
            return d.isoformat() if d else "a read date is set"
        return ""
    except Exception:  # noqa: BLE001 - fail closed
        return str(entry.get("review_date") or "its read date")


def _snapshot_row(bot, exp_id) -> tuple[dict | None, str]:
    e = bot.engine
    if not getattr(e, "enabled", False):
        return None, ""
    try:
        snap = e.snapshot()
    except Exception as x:  # noqa: BLE001
        log.warning("engine snapshot failed: %s", type(x).__name__)
        return None, ""
    rows = (snap.get("experiments") or []) + (snap.get("decided") or [])
    return next((r for r in rows if r.get("id") == exp_id), None), str(snap.get("generated_at") or "")[:10]


def _short(s, n=220) -> str:
    s = " ".join(str(s or "").split())
    return esc(s if len(s) <= n else s[:n].rsplit(" ", 1)[0] + " ...")


def test_report(bot, e: dict) -> str:
    status = str(e.get("status") or "?")
    lines = [f"*{_short(e.get('name') or e.get('id'), 160)}* ({status}, started {e.get('start_date') or 'date not saved'})",
             f"Testing: {_short(e.get('one_line_test') or e.get('tests') or e.get('what_changed'))}"]
    bar = e.get("decision_rule") or e.get("guardrail") or ""
    if isinstance(bar, str) and bar:
        lines.append(f"Bar: {_short(bar)}")
    due = str(e.get("review_date") or "")
    if status not in ("live", "paused", "planned"):
        lines.append(f"Closed {e.get('decided_on') or e.get('end_date') or '(date not saved)'}: "
                     f"{_short(e.get('decision') or e.get('outcome') or 'no decision written', 260)}")
        return "\n".join(lines)
    locked = _locked_until(e)
    if locked:
        lines.append(f"Where it stands: not due until {locked}. I don't read a split test early.")
        return "\n".join(lines)
    row, stamp = _snapshot_row(bot, e.get("id"))
    tldr = (row or {}).get("verdict", {}).get("tldr") if row and not row.get("result_hidden") else None
    if tldr and stamp:
        lines.append(f"Where it stands ({stamp}, internal accounts out): {_short(tldr, 300)}")
    elif e.get("one_line_result") and e.get("result_as_of"):
        lines.append(f"Where it stands (registry note of {e['result_as_of']}): {_short(e['one_line_result'], 300)}")
    else:
        lines.append("Where it stands: no dated numbers are saved.")
    today = time.strftime("%Y-%m-%d", time.gmtime())
    lines.append(f"Call {'was due' if due and due < today else 'due'}: {due or 'no date saved'}")
    return "\n".join(lines)


def test_list(bot) -> str:
    live = sorted((e for e in registry(bot) if e.get("status") == "live"), key=lambda e: str(e.get("review_date") or "9"))
    if not live:
        return "The registry has no live tests."
    today = time.strftime("%Y-%m-%d", time.gmtime())
    lines = [f"*{len(live)} tests live* (registry, read {today}), soonest call first:"]
    for e in live:
        due, locked = str(e.get("review_date") or "date not saved"), _locked_until(e)
        if locked and locked > due:
            when = f"not before {locked} (split, not read early)"
        else:
            when = f"call {due}" + (" (overdue)" if due < today else "")
        lines.append(f"• {_short(e.get('name'), 90)}: {when}")
    return "\n".join(lines)


# --- record a call ----------------------------------------------------------------------------------------------
class Calls:
    """calls.json on the state volume: the card's record, so one card can be applied once."""
    _lock = threading.RLock()

    def __init__(self):
        self.path = config.state_dir() / "calls.json"

    def load(self) -> dict:
        return json.loads(self.path.read_text(encoding="utf-8")) if self.path.exists() else {}

    def put(self, rec: dict) -> None:
        with self._lock:
            data = self.load()
            data[rec["id"]] = rec
            tmp = self.path.with_suffix(".tmp")
            tmp.write_text(json.dumps(data, indent=1), encoding="utf-8")
            os.replace(tmp, self.path)

    def claim(self, cid: str) -> dict | None:
        with self._lock:
            rec = self.load().get(cid)
            if not rec or rec["status"] != "pending":
                return None
            self.put(dict(rec, status="applying"))
            return rec


def record_call(bot, name: str, call: str, ev: dict, say) -> str:
    hits = find_tests(bot, name)
    open_ = [e for e in hits if e.get("status") in ("live", "paused", "planned")]
    if not hits:
        say("I can't tell which test that is. Ask `what tests are running` and use a few words of the name.")
        return "open:call-unknown"
    if not open_:
        e = hits[0]
        say(f"Already closed in the registry: *{_short(e.get('name'), 120)}* is {e.get('status')} "
            f"({e.get('decided_on') or e.get('end_date') or 'no date saved'}). Nothing to record.")
        return "open:call-closed"
    if len(open_) > 1:
        say("More than one open test matches: " + "; ".join(f"`{e['id']}`" for e in open_[:5]) + ". Say which.")
        return "open:call-ambiguous"
    e = open_[0]
    cid, today = uuid.uuid4().hex[:12], time.strftime("%Y-%m-%d", time.gmtime())
    rec = {"id": cid, "exp_id": e["id"], "call": call, "status": "pending", "channel": ev["channel"],
           "thread": ev.get("thread_ts") or ev.get("ts"), "asked_by": ev.get("user", "")}
    Calls().put(rec)
    change = (f"status `live` -> `{STATUS_OF[call]}`, decided_on {today}, outcome and decision filled in"
              if call in STATUS_OF else "status stays `live`; a new review_date is set")
    locked = _locked_until(e)
    text = (f"*Record a call* on {_short(e.get('name'), 160)}\n`{e['id']}`: *{call.replace('_', ' ')}*\n"
            f"Approve files a Decision note on the experiments tab (engine). Registry change still to be copied in: {change}.\n"
            "It changes nothing couples see. Undo: record a different call; the newest note wins.")
    if locked:
        text += f"\n:warning: This split is not due to be read until {locked}: a call now is an early call, made blind."
    value = cid
    blocks = [{"type": "section", "text": {"type": "mrkdwn", "text": text}},
              {"type": "actions", "block_id": f"tb:call:{cid}", "elements": [
                  {"type": "button", "action_id": ACT_CALL_OK, "value": value, "style": "primary",
                   "text": {"type": "plain_text", "text": "Approve"}},
                  {"type": "button", "action_id": ACT_CALL_NO, "value": value,
                   "text": {"type": "plain_text", "text": "Reject"}}]}]
    bot.slack.post_blocks(ev["channel"], "Record a call on a test", blocks, thread_ts=rec["thread"])
    return "open:call-card"


def post_note(exp_id: str, body: dict, post=None) -> bool:
    import requests
    post = post or requests.post
    try:
        r = post(f"{config.engine_url().rstrip('/')}/experiments/{exp_id}/notes", json=body, timeout=15,
                 headers={"X-Exp-Key": config.engine_key()})
        return r.status_code in (200, 201)
    except Exception as e:  # noqa: BLE001
        log.warning("note not filed: %s", type(e).__name__)
        return False


def call_click(slack, aid: str, cid: str, user: str, channel: str, msg_ts: str, thread: str | None, post=None) -> str:
    def tell(text):
        slack.post_ephemeral(channel, user, text, thread_ts=thread)
    if not config.bot_open():
        tell("Recording calls is switched off. Nothing was recorded.")
        return "call:off"
    if user not in config.reply_approvers():
        tell("You're not on the list of people who can approve this. Nothing was recorded.")
        return "call:not-approver"
    calls = Calls()
    if aid == ACT_CALL_NO:
        rec = calls.claim(cid)
        if not rec:
            tell("That card was already answered.")
            return "call:done-already"
        calls.put(dict(rec, status="rejected"))
        slack.update_message(channel, msg_ts, "Rejected. Nothing was recorded.", [])
        return "call:rejected"
    if not (config.engine_url() and config.engine_key()):
        tell("The experiments engine isn't connected to me, so I can't file it. Nothing was recorded.")
        return "call:no-engine"
    rec = calls.claim(cid)
    if not rec:
        tell("That card was already answered.")
        return "call:done-already"
    who = slack.user_name(user)
    ok = post_note(rec["exp_id"], {"author": who, "kind": "decision", "call": rec["call"], "client_id": f"bot-{cid}",
                                   "text": f"Call recorded from Slack by {who}: {rec['call'].replace('_', ' ')}."}, post=post)
    if not ok:
        calls.put(dict(rec, status="pending"))
        tell("The engine didn't take it, so nothing was recorded. Press Approve again in a minute.")
        return "call:failed"
    calls.put(dict(rec, status="applied", by=user))
    slack.update_message(channel, msg_ts, f"Approved by {who}. Decision note filed on `{rec['exp_id']}`: "
                                          f"{rec['call'].replace('_', ' ')}. The registry entry is not changed yet.", [])
    return "call:applied"


# --- users ------------------------------------------------------------------------------------------------------
def thread_root(bot, ev: dict) -> str:
    if not ev.get("thread_ts") or ev.get("thread_ts") == ev.get("ts"):
        return ""
    first = next(iter(bot.slack.replies(ev["channel"], ev["thread_ts"], limit=1) or []), {})
    if first.get("ts") != ev.get("thread_ts"):
        return ""
    return first.get("text") or next((a.get("text") or a.get("fallback") or "" for a in first.get("attachments") or []), "")


def target_of(bot, question: str, ev: dict) -> tuple[dict, str]:
    """({"user_id": n} or {"email": e} or {}, the thread's first message)."""
    q = cl._clean(question)
    root = cl._clean(thread_root(bot, ev))
    m = UID.search(q)
    if m and int(m.group(1)) > 0:
        return {"user_id": int(m.group(1))}, root
    for text in (q, root):
        m = EMAIL.search(cl.MAILTO.sub(lambda x: x.group(1), text))
        if m and not m.group(0).lower().endswith("@tulletogether.com"):
            return {"email": m.group(0).lower()}, root
    return {}, root


def resolve_uid(target: dict, actor: str) -> tuple[int, dict, str]:
    """(account id or 0, Xano's snapshot or {}, why not)."""
    snap = {}
    if cl.secret():
        res = cl.fetch(target, actor)
        if res.get("ok"):
            snap = res
        elif "email" in target:
            return 0, {}, "I couldn't find an account for that address."
    if target.get("user_id"):
        return int(target["user_id"]), snap, ""
    uid = (snap.get("user") or {}).get("id")
    if uid:
        return int(uid), snap, ""
    return 0, {}, "I can't turn an email address into an account here. Give me the account number (`user 123`)."


def user_row(xano, uid: int) -> dict | None:
    """Table 1 has no single-row read for this client: halve the pages (they come in id order)."""
    lo, hi = 1, 0
    for _ in range(20):
        page = (lo + hi) // 2 if hi else lo
        d = xano.get("/table/1/content", {"page": page, "per_page": 500})
        hi = hi or int(d.get("pageTotal") or 1)
        items = d.get("items") or []
        if not items:
            return None
        if uid < int(items[0]["id"]):
            hi = page - 1
        elif uid > int(items[-1]["id"]):
            lo = page + 1
        else:
            return next((r for r in items if int(r["id"]) == uid), None)
        if lo > hi:
            return None
    return None


def _day(ms) -> str:
    try:
        return datetime.fromtimestamp(float(ms) / 1000, tz=timezone.utc).strftime("%Y-%m-%d") if ms else "not saved"
    except (TypeError, ValueError, OverflowError, OSError):
        return str(ms)[:10]


def user_report(xano, uid: int, snap: dict, money: bool = True) -> str:
    u = snap.get("user") or {}
    row, pays, asked, rated, missed = None, None, None, None, []

    def read(label, fn):
        try:
            return fn()
        except Exception as e:  # noqa: BLE001
            log.warning("user read %s failed: %s", label, type(e).__name__)
            missed.append(label)
            return None
    if getattr(xano, "enabled", False):
        row = read("sign-up date", lambda: user_row(xano, uid))
        pays = read("payments", lambda: [r for r in xano.rows(reports.PAYMENTS)[0]
                                         if reports._uid(r.get("Client_Reference_ID")) == uid])
        asked = read("Assistant questions", lambda: sum(
            1 for r in xano.rows(reports.USAGE)[0] if reports._uid(r.get("user_id")) == uid
            and r.get("kind") in ("opening", "refine") and r.get("status") == "ok"))
        rated = read("ratings", lambda: [r for r in xano.rows(reports.NPS)[0] if reports._uid(r.get("user_id")) == uid])
        if row is None and "sign-up date" not in missed and not snap:
            return f"I can't find account {uid}."
    internal = reports.is_internal(uid, (row or {}).get("email") or u.get("email"))
    lines = [f"*Account {uid}*" + (" · *team or test account*" if internal else "")]
    tier = u.get("tier")
    plan = {"forever": "Forever", "timed": f"Timed, {u.get('days_left', '?')} days left",
            "expired": f"Expired {u.get('access_until', '')}", "free": "Free, never paid"}.get(tier, "not read")
    bought = ""
    if pays:
        def paid(p):
            try:
                amount = f" ${float(p.get('Amount')):,.0f}"
            except (TypeError, ValueError):
                amount = " (amount not read)"
            return (f"{str(reports.plan_of(p.get('Type'))).capitalize()}{amount if money else ''} on "
                    f"{_day(p.get('Time_of_Payment'))}")
        bought = "; bought " + ", ".join(paid(p) for p in sorted(pays, key=lambda p: p.get("Time_of_Payment") or 0)[-3:])
    elif pays == []:
        bought = "; no payment on file"
    lines.append(f"Plan: {plan}{bought}")
    lines.append(f"Signed up: {_day((row or {}).get('created_at'))} · last active: {cl._ago(u.get('last_active_at')).replace('last active ', '') if snap else 'not read'}")
    pdfs = u.get("pdfs_viewed", "not read") if snap else "not read"
    lines.append(f"PDFs opened: {pdfs} · Assistant questions: {asked if asked is not None else 'not read'} · saved venues: "
                 f"{u.get('favourites', 'not read') if snap else 'not read'}")
    if rated is not None:
        lines.append("Ratings given: " + (", ".join(f"{r.get('score')}/5 ({_day(r.get('created_at'))})" for r in rated[-3:])
                                          or "none"))
    lines.append("Emails we sent them: not readable from here (they are in Brevo).")
    lines.append(f"_Read {time.strftime('%Y-%m-%d', time.gmtime())}, read-only." +
                 (f" Couldn't read: {', '.join(missed)}." if missed else "") + "_")
    return "\n".join(lines)


def lookup(bot, question: str, ev: dict) -> str:
    channel, user = ev["channel"], ev.get("user", "")
    thread = ev.get("thread_ts") if ev.get("thread_ts") and ev.get("thread_ts") != ev.get("ts") else None

    def tell(text):
        bot.slack.post_ephemeral(channel, user, text, thread_ts=thread)
    if not cl.allowed(user):
        tell("You're not on the customer-lookup list. Vivek can add you.")
        return "lookup:denied"
    if not bot.limiter.allow(channel):
        tell("Too many requests in this channel just now. Try again in a minute.")
        return "lookup:rate-limited"
    target, _ = target_of(bot, question, ev)
    if not target:
        tell("Which account? Give me the number (`look up user 123`), or ask under an alert that has their email.")
        return "lookup:usage"
    uid, snap, why = resolve_uid(target, user)
    if not uid:
        tell(why)
        return "lookup:failed"
    text = user_report(bot.xano, uid, snap, money=not cl.public())
    if cl.public():
        bot.slack.post_message(channel, text, thread_ts=ev.get("thread_ts") or ev.get("ts"), sanitize=True)
    else:
        tell(text)
    log.info("lookup by %s ok", user)
    return "lookup:ok"


def user_change(bot, question: str, ev: dict, say) -> str:
    """No safe write path for account fields: say so, say what it would touch, change nothing."""
    say("I can't change accounts from Slack: there is no write path with an undo for them. A budget they can change "
        "themselves in My Wedding; plan, access or payment changes need Claude on the Xano record with your yes, "
        "because they change what that couple can open. Nothing was changed. I can look the account up (`look up user 123`).")
    return "open:user-change-refused"


# --- email ------------------------------------------------------------------------------------------------------
def email_ask(bot, question: str, ev: dict, say) -> str | None:
    user = ev.get("user", "")
    target, root = target_of(bot, question, ev)
    if NOT_A_COUPLE.search(question) or not target:
        if NOT_A_COUPLE.search(question) or not re.search(r"\b(?:user|couple|customer|them|him|her|this)\b", question, re.I):
            say("I draft emails to couples with an account only. Say which one (`draft an email to user 123 about ...`); "
                "I don't write to venues or lists from here.")
            return "open:email-who"
        say("Which account? Say `draft an email to user 123 about ...`, or ask under an alert that has their email.")
        return "open:email-who"
    if user not in config.reply_approvers():
        say("Only people on the reply list can ask me to draft an email to a couple. Nothing was drafted.")
        return "open:email-denied"
    uid, _, why = resolve_uid(target, user)
    if not uid:
        say(why)
        return "open:email-no-account"
    return bot.emails.draft(ev["channel"], ev.get("thread_ts") or ev.get("ts"), uid, question, root,
                            email=target.get("email", ""))


# --- Mixpanel and Brevo -----------------------------------------------------------------------------------------
def pull(src: str, say, post=None) -> str:
    if "mix" in src.lower():
        say("I can't read Mixpanel yet: I hold no Mixpanel key. Needed: a service account (user name and secret) for "
            "project 3963130 set on the bot. Sign-ups and payments I can count from Xano now.")
        return "open:mixpanel-missing"
    if not (config.brevo_stats_url() and config.brevo_stats_secret()):
        say("I can't read Brevo yet: Brevo refuses my server, and the Xano read it needs is written but not applied "
            "(it needs your yes).")
        return "open:brevo-missing"
    import requests
    post = post or requests.post
    try:
        r = post(config.brevo_stats_url(), json={"secret": config.brevo_stats_secret(), "days": 30}, timeout=40)
        data = r.json() if r.status_code == 200 else None
    except Exception:  # noqa: BLE001
        data = None
    if not data:
        say("The Brevo read didn't answer. Try again in a few minutes.")
        return "open:brevo-failed"
    say(brevo_text(data))
    return "open:brevo"


def _fig(row: dict, key: str) -> int | None:
    try:
        return int(row[key])
    except (KeyError, TypeError, ValueError):
        return None


def brevo_text(data: dict) -> str:
    """At most six lines: the thing to look at first, then dated numbers. A missing figure is "not read"."""
    rows = []
    for c in data.get("campaigns") or []:
        d = _fig(c, "delivered")
        if d == 0:
            continue
        rows.append({"name": esc(str(c.get("name") or "?")[:60]), "sent": str(c.get("sent_on") or "")[:10], "d": d,
                     "opens": _fig(c, "opens"), "clicks": _fig(c, "clicks"), "left": _fig(c, "unsubscribed")})

    def share(n, d, places):
        return "not read" if n is None or not d else f"{100.0 * n / d:.{places}f}%"
    lines = []
    rated = [r for r in rows if r["d"] and r["clicks"] is not None]
    if rated:
        w = min(rated, key=lambda r: r["clicks"] / r["d"])
        lines.append(f"Look at first: \"{w['name']}\", the lowest clicks of the last {len(rated)} campaigns with figures "
                     f"({share(w['clicks'], w['d'], 1)} of {w['d']:,} delivered, sent {w['sent']}).")
    for r in sorted(rows, key=lambda r: r["sent"], reverse=True)[:3]:
        lines.append(f"• {r['sent']} {r['name']}: delivered {'not read' if r['d'] is None else format(r['d'], ',')}, "
                     f"opened {share(r['opens'], r['d'], 0)}, clicked {share(r['clicks'], r['d'], 1)}, "
                     f"left {share(r['left'], r['d'], 2)}")
    if not rows:
        lines.append("No campaigns with delivered mail in the window.")
    t = data.get("transactional") or {}
    if _fig(t, "delivered"):
        clicked = _fig(t, "uniqueClicks")
        lines.append(f"Automatic and one-off mail, {data.get('from')} to {data.get('to')}: {_fig(t, 'delivered'):,} delivered, "
                     f"clicked {'not read' if clicked is None else format(clicked, ',')}.")
    lines.append(f"_Brevo via Xano, read {str(data.get('to') or '')}. Team and test sends are inside these totals._")
    return "\n".join(lines[:6])


# --- venue news -------------------------------------------------------------------------------------------------
def venue_news(bot, q: str, say) -> str:
    say("I can't add a venue or upload a document from Slack. Send the file through the usual upload, and I can: show "
        "what we hold (`PDFs for V123`, or `PDFs for <venue name>`), edit the listing, or merge a duplicate. "
        "Nothing was changed.")
    return "open:venue-news"


# --- what a listing change touches ------------------------------------------------------------------------------
def touches(kind: str, payload: dict, listing: dict | None = None) -> str:
    """For the card. Only what the code shows, per listing type; anything else is "not known". No couple count."""
    vid = payload.get("vendor_id")
    cat = str((listing or {}).get("Category") or "").strip()
    venue = cat.lower() == "venue"
    undo = "• How many couples saved it: not counted.\n• Undo button on this card after it applies."
    if kind == "visibility":
        way = "leaves" if payload.get("action") == "hide" else "returns to"
        market = ("no change: the venue averaging functions do not check whether a listing is hidden." if venue
                  else f"not known for {cat or 'this listing type'}.")
        return (f"• Couples: {vid} {way} search and the map. The listing is not deleted.\n"
                f"• Market averages and percentiles: {market}\n"
                f"• Its own page by direct link, saved lists, comparisons, Assistant answers, emails: not known.\n{undo}")
    field = payload.get("field") or ""
    if field == "State":
        reach = ("which state lists it. Venue averages group on the State field, so the percentile couples see can move. "
                 "The map pin does not move." if venue else
                 f"which state lists it. Market comparison for {cat or 'this listing type'}: not known. The map pin does not move.")
    elif field == "Address":
        reach = "the address shown. The market comparison groups on State, not this text. The map pin does not move."
    elif field in ("Type", "Max_Capacity_Seated"):
        reach = "the value shown on the listing. Effect on search filters and on which prices show: not known."
    else:
        reach = "the text shown for the listing. Search and Assistant effects: not known."
    return (f"• Couples see: {reach}\n• The price fields are not changed (a price typed into a text field would still show).\n"
            f"{undo}")
