"""Tulle recommendation service (Railway). WeWeb calls it with the user's Xano auth token.

POST /rec/opening          -> new conversation with opening picks; returns chat_id
                              (beta: Forever only - everyone else gets 402 forever_only)
POST /rec/refine           -> {chat_id, message}: one refinement in that conversation (FREE_REFINES free - 1 since 2026-10-14 - then 402)
                              no chat_id ({messages:[...]} or {message}): continues the user's chat from the
                              last 30 min, else starts one; turns saved, chat_id returned (2026-10-12)
                              A venue asked for by NAME ("oheka castle", "is X listed?") is answered from table 11
                              without the model (lookup.py, 2026-10-26): lookup {status, query} + venue_request
                              {name, location} when we don't have it (both null otherwise). REC_NAME_LOOKUP=0 = off.
GET  /rec/chats            -> the user's conversations, newest first
GET  /rec/chats/{chat_id}  -> one conversation's turns (text, cards, chips) to re-render it
POST /rec/more {chat_id}   -> "Show 3 more": next 3 venues from the latest answer's searches. Spends ONE
                              question exactly like a typed one (user 2026-10-07), same limits and errors.
GET  /rec/status           -> free refinements left, paid flag, whether the service is on, and the page-state
                              keys tier / price_locked / questions_left / feedback_required / feedback_done /
                              paywall (also on every answer and every blocked response)
POST /rec/tool             -> {tool, args, chat_id?}: one cost tool (estimate_cost | split_budget | compare_venues |
                              budget_status) for the chat's quick actions. No model call, never counts toward free
                              questions or the daily caps (owner 2026-10-25); its widget is saved in the chat if given.
                              Every answer (opening / refine / more) carries `widgets` ([] unless a cost tool ran).
POST /rec/opening|refine|more also take an optional `request_id` (client UUID, max 64 chars, 2026-10-25):
GET  /rec/progress/{id}    -> {state: running|done|stopped|unknown, label, step} for the page's "working on it" line
                              (owner only, else 404; unknown/expired -> state "unknown"; kept 10 min after finishing)
POST /rec/cancel/{id}      -> {ok: true}: Stop. The request ends at its next checkpoint (no further model or tool call)
                              and answers 200 {status: "stopped", stopped: true, text: "", cards: [], ...}: not counted
                              as a question, logged to rec_usage as status "stopped" with its real cost, nothing saved
                              to the chat (same as an error). See progress.py (in memory: one replica only).
POST /rec/feedback         -> beta check-in {rating, would_use, text}. Paid members: unlocks questions.
                              Free users (2026-10-14): required once after their free question(s); earns nothing more.

FREE MODE (owner decisions 2026-10-14, on when REC_FOREVER_ONLY=0): every signed-in user may use the assistant.
No active plan -> tier "free": opening + FREE_REFINES questions for life (1 since 2026-10-14), then one required feedback, then the paywall,
and NO price of any kind in text, cards or chips (free_mode.py; price_locked=true).
POST /rec/profile          -> {guests?, budget?, states?, date?}: the Planner chat's quick profile edit (2026-10-31).
                              Written through ep21 user/update_record with the couple's own token; returns the fresh
                              profile. Counts nothing.
GET  /rec/pickup           -> REC_PICKUP only (default off = 404): the member's own place / guests / budget / saved venues / last chat,
                              no model call (pickup.py, 2026-12-08)
GET  /health

Conversations live in Xano rec_chats (42) / rec_messages (43); durable notes the model saves
about the couple live in rec_memory (80) and are fed into every later conversation.
"""
from typing import Optional
import contextvars
import datetime as dt
import copy
import json
import time
import re
import threading

from concurrent.futures import ThreadPoolExecutor

from fastapi import BackgroundTasks, FastAPI, Header, HTTPException, Response
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel, Field, field_validator

import agent
import budget_share
import core_v2
import core_v2c
import core_v2f
import core_v2g
import full_answers
import value
import core_v2b
import anthropic
from chips import (STARTER_CHIPS, STARTER_CHIPS_COST_TOOLS, CHIP_TOPUPS, dedupe_chips, ensure_chips,
                   guarantee_next_step, more_chips, place_action_chip, tool_chips)
import assistant_access
import free_trial
import trial_prices
import compare
import config
import cost_tools
import dead_ends
import gap_fixes
import free_mode
import guards
import lookup
import named_venue
import plan
import wedding
import notify
import opening_reuse
import pickup
import photo_first
import re as _re

import prefs
import pricing_warm
import service_prices
import profile_questions
import progress
import progress_auth
import railway_search
import sheet_log
import upsell
import venue_log
import whole_wedding
import xano

app = FastAPI(title="Tulle recommendations")


@app.on_event("startup")
def _start_pricing_warm():
    """Fill the free-tier pricing cache for the top venues per state in the background (pricing_warm.py, 2026-11-02)."""
    pricing_warm.start()


@app.on_event("startup")
def _log_assistant_access():
    """One clear line with the state of both Assistant switches and the parsed cutoff (or why it was rejected)."""
    print(assistant_access.startup_line())


@app.on_event("startup")
def _start_service_prices_warm():
    """Load catering / hair & makeup / planner prices once in the background (service_prices.py; no-op when off)."""
    service_prices.warm()
# The live app, plus WeWeb's editor/preview hosts so the page can be tested before publishing.
# Every request still needs a valid user token; CORS only decides which pages may call us.
app.add_middleware(CORSMiddleware, allow_origins=config.ALLOWED_ORIGINS,
                   allow_origin_regex=r"https://([a-z0-9-]+\.)*weweb(-preview)?\.(io|app)",
                   allow_methods=["GET", "POST"], allow_headers=["Authorization", "Content-Type"],
                   max_age=7200)   # the browser's "may I call you?" round trip is kept 2 h (Chrome's cap), not 10 min



class _UserAgentToSheetLog:
    """Puts each request's User-Agent in sheet_log.UA, so Planner sheet rows get Device + Browser (owner 2026-11-03).
    Plain ASGI (not BaseHTTPMiddleware) so the value is seen by the endpoint and its background tasks."""

    def __init__(self, asgi):
        self.asgi = asgi

    async def __call__(self, scope, receive, send):
        if scope.get("type") != "http":
            return await self.asgi(scope, receive, send)
        ua = ""
        for k, v in scope.get("headers") or []:
            if k == b"user-agent":
                ua = v.decode("latin-1")[:500]
                break
        surface = ""
        try:
            from urllib.parse import parse_qs
            q = parse_qs((scope.get("query_string") or b"").decode("latin-1"))
            surface = str((q.get("surface") or [""])[0])[:80]
            pf = str((q.get("photo_first") or [""])[0]) == "1"    # the page asked for photo-first (REC_PHOTO_FIRST)
            ca = str((q.get("compare_ask") or [""])[0]) == "1"   # the page can draw the compare picker (REC_COMPARE_ASK)
        except Exception:
            surface, pf, ca = "", False, False
        try:
            vw = core_v2c.width_class((q.get("vw") or [""])[0])  # 12-12: "phone" | "desktop" | "" (REC_CORE_V2 shapes the reply by it)
        except Exception:
            vw = ""          # round 3: a junk ?vw= value is ignored on its own; it never resets surface / photo_first / compare_ask
        tok = sheet_log.UA.set(ua)
        stok = xano.SURFACE.set(surface)
        ptok = photo_first.REQ.set(pf)
        wtok = photo_first.WHO.set({})   # filled by _auth: the account for the photo-first 50/50
        ctok = compare.REQ.set(ca)
        vtok = core_v2c.WIDTH.set(vw)
        try:
            await self.asgi(scope, receive, send)
        finally:
            sheet_log.UA.reset(tok)
            xano.SURFACE.reset(stok)
            photo_first.REQ.reset(ptok)
            photo_first.WHO.reset(wtok)
            compare.REQ.reset(ctok)
            core_v2c.WIDTH.reset(vtok)


app.add_middleware(_UserAgentToSheetLog)

OPENING_ASK = ("Recommend 3 venues for us based on our profile, and tell us the single most useful next step "
               "for where we are in planning.")
HISTORY_TURNS = 8
_POOL = ThreadPoolExecutor(max_workers=8)
_STATUS_POOL = ThreadPoolExecutor(max_workers=24)   # page-load and pre-answer reads: never queued behind answers in _POOL
_REQUEST_T0 = contextvars.ContextVar("rec_request_t0", default=None)


def _read(fn, *args, timings=None, name=""):
    """Start one Xano read on _STATUS_POOL, with the request's context (surface, photo-first and the like)."""
    ctx = contextvars.copy_context()

    def run():
        t = time.time()
        try:
            return ctx.run(fn, *args)
        finally:
            if timings is not None:
                timings[name] = int((time.time() - t) * 1000)
    return _STATUS_POOL.submit(run)


def _save_counted(row):
    """A free-trial answer's row, written before the answer goes out: a restart cannot give the question back.
    Two tries, then no answer (never one that was not counted)."""
    for last in (False, True):
        try:
            xano.log_usage(row)
        except Exception as e:
            print("free_trial: usage save failed:", repr(e)[:160])
            if last:
                free_trial.unsave(row)      # no answer, so no question used
                raise HTTPException(502, {"status": "error"})
        else:
            return free_trial.saved()


def _submit_usage(row):
    """Queue a usage-row write on the pool. The request's surface (?surface=, 2026-11-11) is read HERE, on the request
    side: pool threads don't inherit contextvars, so reading it inside log_usage gave '' (verified live 11-11)."""
    row = dict(row, surface=row.get("surface") or xano.SURFACE.get())
    if free_trial.record(row):
        return _save_counted(row)
    return _POOL.submit(xano.log_usage, row)



def _turn_for_model(t, compare_full=False):
    """What the model reads back for a stored turn. Assistant turns carry the venues that were shown
    (name + vendor_id), so 'which of those is cheapest?' works across turns and across visits."""
    text = t["text"] or ""
    if t["role"] == "assistant" and t["cards"]:
        shown = "; ".join("%s (%s)" % (c.get("name"), c.get("vendor_id")) for c in t["cards"])
        text = (text + "\n[Vendors shown: " + shown + "]").strip()
    if config.COMPARE_MEMORY and t["role"] == "assistant":
        # REC_COMPARE_MEMORY: a stored side by side is read back as its venues + the figures it showed (words only unless
        # this couple has exact prices NOW), so a follow-up stays on them. No widget: nothing is added.
        for w in t.get("widgets") or []:
            blk = compare.model_block(w, full_ok=compare_full)
            if blk:
                text = (text + "\n" + blk).strip()
    if t["role"] == "assistant" and t.get("chips"):
        # The prompt says "don't repeat a chip from earlier in the chat" - the model can only follow it
        # if it sees them (2026-10-04: user 31797 got "Is this a good price for California?" 5 times).
        text = (text + "\n[Chips offered: " + "; ".join(t["chips"]) + "]").strip()
    return {"role": t["role"], "content": text or "(recommendations shown)"}


def _more_remaining(turns):
    """Unrevealed "Show 3 more" venues of the LATEST answer (an opening or typed question - a turn written by
    /rec/more is not a new answer). Anything shown after that answer is excluded."""
    src = max((i for i, t in enumerate(turns) if t["role"] == "assistant" and not t.get("is_more")), default=None)
    if src is None:
        return []
    shown = {c.get("vendor_id") for t in turns[src + 1:] for c in (t.get("cards") or [])}
    return [c for c in (turns[src].get("more_cards") or []) if c.get("vendor_id") not in shown]


def _more_left(turns):
    n = len(_more_remaining(turns))
    return n if n >= agent.MORE_STEP else 0


_Q_TAIL = re.compile(r"(?:^|(?<=[.!?])\s+)([^.!?]*\?)\s*$")


def strip_trailing_question(text):
    """Drop the closing question(s) of a reply when real content remains before them (open-ended mode)."""
    t = (text or "").rstrip()
    for _ in range(2):
        m = _Q_TAIL.search(t)
        if not m or len(t[:m.start(1)].strip()) < 40:
            break
        t = t[:m.start(1)].rstrip()
    return t


def _open_ended(out):
    """OPEN_ENDED (owner 2026-11-07): no chips, no questions, no closing question. A lookup that found several venues
    keeps its name chips - those are the answer, not a nudge."""
    if not config.OPEN_ENDED or not isinstance(out, dict):
        return out
    if config.CORE_V2:      # REC_CORE_V2: the next step is chosen by the server (core_v2.py); a question and chips are wanted when one exists
        out["questions"] = []
        return out
    if ((out.get("lookup") or {}).get("status")) != "best":    # "best" offers the other names; nothing else keeps chips
        out["chips"] = []
        out["text"] = strip_trailing_question(out.get("text") or "")
    out["questions"] = []
    return out


def _public(out, **extra):
    """What the page gets: the hidden extras become a count (they cost a question to reveal); the search
    filters stay server-side (stored with the answer for "Show 3 more" and the next question)."""
    resp = {k: v for k, v in out.items() if k not in ("more_cards", "search_filters", "v2_diag")}
    # Venue name lookup (2026-10-26): lookup = {status, query} on a fast-path answer, venue_request = {name, location}
    # when we don't have the venue (the page can offer "Request this venue"). Both null on every other answer.
    resp.setdefault("lookup", None)
    resp.setdefault("venue_request", None)
    resp.setdefault("sources", [])
    resp.setdefault("plan_enabled", False)   # "My wedding" A/B arm (2026-11-07); the page also reads /rec/status
    resp.setdefault("plan_next", None)   # 2026-11-07: where the answer's facts came from ([] when none)
    n = len(out.get("more_cards") or [])
    if config.GUESTS_TO_TOOLS:   # REC_GUESTS_TO_TOOLS: the one extra field, only when a count was stated in this chat
        g = agent._clean_guests(out.get("stated_guests") or (out.get("search_filters") or {}).get("stated_guests"))
        if g:
            resp["stated_guests"] = g
    # widgets (cost tools, 2026-10-25): always present, [] by default, so the current page is unaffected.
    # questions / upsell_prompt (2026-10-26): always present ([] / null by default), so the page can bind them.
    return dict(resp, more_available=n if n >= agent.MORE_STEP else 0, widgets=list(out.get("widgets") or []),
                questions=list(out.get("questions") or []), upsell_prompt=out.get("upsell_prompt"), **extra)


def _answer_shape(kind, user, messages, paid, access):
    """REC_FULL_ANSWERS: "short" | "full" | "" (today). Full members' typed questions only."""
    if not (full_answers.on_for(user) and kind == "refine" and paid and access) or free_trial.current(user):
        return ""
    last = (messages[-1] if messages else {}).get("content")
    entry = full_answers.ENTRY.get()
    if entry in ("starter", "chip") and value.page_on(user):     # a tapped prompt carries a question: answered as if typed
        entry = "typed"
    return full_answers.shape_for(last if isinstance(last, str) else "", entry)


def _prepare_full(token, user, question, history, prior_ids):
    """REC_PAGE_SURFACE / REC_FAST_START, full members: what the page points at, and the named venue, priced before the
    model's first turn. Changes prior_ids in place (those venues may be shown as cards). Never fails the answer."""
    if not (value.page() or value.fast_on(user)):
        return
    try:
        named = []
        if value.fast_on(user) or value.page().get("surface") == "venue":
            named = value.find_named(token, question, value.history_cards(history), value.states_of(user),
                                     on_page=value.page().get("surface") == "venue" and bool(value.page().get("vendor_id")))
        cards, kind = value.page_cards(named)
        value.NOTE.set(value.page_note(cards, kind))
        look = cards or named
        value.PRELOOK.set(tuple(c["vendor_id"] for c in look if (c.get("category") or "Venue") == "Venue")[:3])
        prior_ids += [v for v in value.PRELOOK.get() if v not in prior_ids]
    except Exception as e:
        print("prepare_full failed:", repr(e)[:160])


def _fact_lines(result):
    """"Dobbin St: About $31,800 for 120 guests before tax and tip, an estimate." from the answer's own venue cards."""
    out = []
    for c in (result.get("cards") or [])[:2]:
        line = photo_first.price_line(c, "full") if isinstance(c, dict) else None
        if line and line.get("text") and c.get("name"):
            out.append("%s: %s." % (c["name"], line["text"].rstrip(".")))
    return out


def _pf(out, user, asked=None):
    """REC_PHOTO_FIRST (photo_first.py): one short line, card facts and a sourced price line for members. Off = `out` as is.
    A new dict: the full answer (out["text"]) is still what is stored and what the model reads back."""
    if not config.PHOTO_FIRST or not isinstance(out, dict):
        return out
    if out.get("free_value"):     # REC_FREE_VALUE: the answer is the words, never the one line
        return dict(photo_first.strip(out), full_answer=True)
    if not photo_first.on(user) or _is_ww(out):   # not asked for (the bubble...), the 50/50's control arm, or a whole-wedding answer: today's response
        return photo_first.strip(out)
    try:
        profile = xano.profile_of(user or {})
    except Exception:
        profile = {}
    level = "free" if (out.get("price_locked") or not out.get("has_access")) else _detail(out.get("paid"), True)
    res = photo_first.apply(out, level, profile, card_totals=out.get("is_more") and _card_totals(user, level), asked=asked)
    if out.get("answer_shape") and level == "full":     # REC_FULL_ANSWERS: the answer itself, not the one line
        res = dict(res, text=out.get("text"), full_answer=True)
    if free_trial.current() and free_trial.current().pdf_only:     # the one short line must not swallow the PDF pointer
        res = dict(res, text=trial_prices.keep(res.get("text"), out.get("text")))
    return res


def _card_totals(user, level):
    """Today's per-card total on (the /rec/status card_totals rule): a full member, REC_CARD_TOTALS for them, entitled."""
    return bool(level == "full" and config.on_for(config.CARD_TOTALS, (user or {}).get("id"))
                and (xano.pi_entitled(user) or _trial_report(user)))


def _trial_report(user=None):
    """A free-trial question from a plan that includes the Price Report (answers exactly like a full member)."""
    t = free_trial.current(user)
    return bool(t and t.report)


def _is_ww(out):
    return bool(out.get("ww")) or any(isinstance(w, dict) and w.get("type") in (whole_wedding.PROPOSAL, "ww_context")
                                      for w in out.get("widgets") or [])


def _stored_cards(out):
    """Picks + "Show 3 more" cards in one cards column; xano.get_messages splits them on read. The answer's
    search filters ride along as one hidden {"meta": "search"} entry (no schema change; parse_message_row
    takes it out again, so no reader of get_messages ever sees it as a card)."""
    stored = list(out.get("cards") or []) + [dict(c, more=True) for c in (out.get("more_cards") or [])]
    if out.get("search_filters"):
        stored.append({"meta": "search", "filters": out["search_filters"]})
    # Cost-tool widgets ride along the same way (2026-10-25), so a reopened chat redraws them.
    stored += [{"meta": "widget", "widget": w} for w in out.get("widgets") or []]
    if out.get("answer_shape"):     # REC_FULL_ANSWERS: a reopened chat shows this answer in full too
        stored.append({"meta": "full", "shape": out["answer_shape"]})
    # Thin-profile questions (so the next turn can save the couple's answer) and the upgrade prompt (once per
    # chat), 2026-10-26 - hidden entries the same way.
    if out.get("questions"):
        stored.append({"meta": "questions", "questions": out["questions"]})
    if out.get("upsell_prompt"):
        stored.append({"meta": "upsell", "reason": out["upsell_prompt"].get("reason")})
    if out.get("sources"):     # 2026-11-07: a reopened chat shows the same sources under the answer
        stored.append({"meta": "sources", "sources": out["sources"]})
    if config.CORE_V2 and isinstance(out.get("v2_diag"), dict) and out["v2_diag"]:
        stored.append({"meta": "v2diag", "diag": out["v2_diag"]})    # round 3: ids and counts only (core_v2f.diag); parse_message_row drops every meta entry
    if config.PHOTO_FIRST:   # a reopened photo-first chat keeps its structural marks ("Outside X", "We don't have X")
        lk = out.get("lookup") if isinstance(out.get("lookup"), dict) else None
        stored.append({"meta": "pf", "lookup": {k: lk.get(k) for k in ("status", "query")} if lk else None,
                       "venue_request": out.get("venue_request"), "unmatched_name": out.get("unmatched_name")})
    return stored


def _active_filters(history):
    """The filters of the chat's latest search: the newest assistant turn that stored some."""
    for t in reversed(history or []):
        if t.get("role") == "assistant" and t.get("filters"):
            return dict(t["filters"])
    return {}


def _carry_stated_guests(out, text, history):
    """REC_GUESTS_TO_TOOLS: an answer with no search of its own (a venue lookup, a compare) still tells the page the count
    the couple stated in this message, else the one the chat already carries. Off: nothing is touched."""
    if not (config.GUESTS_TO_TOOLS and config.STATED_GUESTS) or not isinstance(out, dict):
        return
    if (out.get("search_filters") or {}).get("stated_guests") or out.get("stated_guests"):
        return
    if free_mode._REFRESH_MSG.search(text or ""):
        return
    g = agent.stated_guest_count(text) or agent._clean_guests(_active_filters(history).get("stated_guests"))
    if g:
        out["stated_guests"] = g


def _model_inputs(history, text, user=None):
    """(messages, agent.run kwargs) for a typed question in a stored conversation. `user` is read only with
    REC_COMPARE_MEMORY, and only when the chat holds a side by side (exact prices need a plan + ep230 entitlement NOW)."""
    cfull = False
    if config.COMPARE_MEMORY and user is not None and any(
            isinstance(w, dict) and w.get("type") == compare.TYPE for t in history for w in t.get("widgets") or []):
        try:
            cfull = bool(xano.has_paid_access(user) and xano.pi_entitled(user))
        except Exception:
            cfull = False     # unknown = words only
    # The stored conversation starts with the opening picks (an assistant turn), so restate the
    # opening ask in front of it: the model needs a user turn first.
    # (A chat started from a typed question already begins with a user turn.)
    msgs = [{"role": "user", "content": OPENING_ASK}] if history and history[0]["role"] == "assistant" else []
    msgs += [_turn_for_model(t, cfull) if cfull else _turn_for_model(t) for t in history]
    msgs = msgs[-(HISTORY_TURNS - 1):] if len(msgs) >= HISTORY_TURNS else msgs
    if msgs and msgs[0]["role"] != "user":
        msgs = msgs[1:]
    msgs.append({"role": "user", "content": text})
    # Venues this chat already showed (our own stored cards, not model output) may be shown again as
    # cards - e.g. "break down <venue from the opening>" (2026-10-05: chat 24's breakdown had no card) - and
    # are left out of new searches unless asked for (2026-10-14).
    prior = [c.get("vendor_id") for t in history if t["role"] == "assistant"
             for c in (t.get("cards") or []) + (t.get("more_cards") or [])]
    if config.COMPARE_MEMORY:      # compared venues may be looked up and shown again, like venues this chat showed as cards
        prior += [v for t in history if t["role"] == "assistant" for w in t.get("widgets") or [] for v in compare.vendor_ids_of(w)]
    return msgs, {"prior_vendor_ids": [v for v in prior if v], "active_filters": _active_filters(history)}


class Turn(BaseModel):
    role: str
    content: str


class RefineBody(BaseModel):
    chat_id: int = 0
    message: str = ""
    messages: list[Turn] = []     # legacy shape: prior turns + the new user message last
    request_id: str = Field("", max_length=progress.MAX_ID_LEN)   # optional: progress + Stop (2026-10-25)
    quote: Optional[dict] = None  # 11-08: a vendor quote the couple uploaded, parsed by ep157 (Forever only)
    ctx_arm: str = Field("", max_length=16)   # 11-14 context-first test: "context" | "control" | "" (test off)
    ww: Optional[dict] = None     # 11-15 whole-wedding flow (whole_wedding.py): sent only by a page that can draw its
                                  # cards. {v, action?, category?, answers?, skip?, active?}. None = flow never runs.
    surface: str = ""             # 12-29 (REC_PAGE_SURFACE): "discovery" | "venue" | "assistant"; absent = today
    vendor_id: str = ""           # the venue page's venue (Vendor_ID, or the row id WeWeb links carry)
    compare_ids: list = []        # the venues open in compare
    onboarding: bool = False      # 11-23: the sign-up flow's one question (REC_ONBOARDING): not counted as a free question
    entry: str = ""       # 12-12: how the question was entered: "chip" | "typed" | other source ids (page's `via`); ids only
    chip_idx: int = -1    # 12-12: which chip (0-based position among the chips shown) when entry == "chip"
    chip_id: str = ""     # 12-12: that chip's source id from the last answer's chip_ids ("step:breakdown", "answer:guests", "model")

    # 12-12 round 2: these three are telemetry only. A value that does not fit is IGNORED (becomes the default), never a 422 that would fail the
    # couple's question - with REC_CORE_V2 off the old server never looked at them at all.
    @field_validator("surface", "vendor_id", mode="before")
    @classmethod
    def _page_word(cls, v):     # a value that does not fit is ignored, never a 422
        return str(v)[:24] if isinstance(v, (str, int)) and not isinstance(v, bool) else ""

    @field_validator("compare_ids", mode="before")
    @classmethod
    def _page_ids(cls, v):
        return [str(x)[:24] for x in v if isinstance(x, (str, int))][:3] if isinstance(v, list) else []

    @field_validator("entry", "chip_id", mode="before")
    @classmethod
    def _id_or_blank(cls, v):
        return v if isinstance(v, str) and len(v) <= 24 else ""

    @field_validator("chip_idx", mode="before")
    @classmethod
    def _idx_or_default(cls, v):
        return v if isinstance(v, int) and not isinstance(v, bool) else -1

    # 2026-12-22 voice input (component prop voiceInput): TEXT ONLY, for the team's activity sheet. No audio ever comes here.
    # Sent only when the switch is on; a value that does not fit is ignored, never a 422.
    input_mode: str = ""                  # "voice" | "typed" | "" (not sent: the sheet row is written as before)
    voice_edited: bool = False            # the couple changed the heard text before sending
    voice_heard: str = ""                 # what was heard, only when it differs from the message

    @field_validator("input_mode", mode="before")
    @classmethod
    def _mode_or_blank(cls, v):
        return v if v in ("voice", "typed") else ""

    @field_validator("voice_edited", mode="before")
    @classmethod
    def _flag_or_false(cls, v):
        return v is True

    @field_validator("voice_heard", mode="before")
    @classmethod
    def _heard_or_blank(cls, v):
        return v[:2000] if isinstance(v, str) else ""


def _voice_of(body):
    """The voice columns for this message's sheet row, or None (the client did not send them)."""
    if not body.input_mode:
        return None
    spoken = body.input_mode == "voice"
    return {"mode": body.input_mode, "edited": ("yes" if body.voice_edited else "no") if spoken else "",
            "heard": body.voice_heard if spoken else ""}


QUOTE_KEYS = ("document_type", "summary", "vendor_name", "category", "total_cost", "package_name", "deposit_or_paid",
              "included_sum", "notes", "contact_information")


def quote_block(q, file_name=""):
    """The model-only context for 'is this a good deal?' (owner 2026-11-08). Parsed figures are the couple's own
    quote, not Tulle data; the stored chat keeps only the short question."""
    if not isinstance(q, dict):
        return ""
    d = {k: q.get(k) for k in QUOTE_KEYS if q.get(k) not in (None, "", [], {})}
    lines = []
    for li in (q.get("line_items") or [])[:30]:
        if isinstance(li, dict):
            lines.append({k: li.get(k) for k in ("description", "item", "name", "amount", "price", "quantity", "included", "optional")
                          if li.get(k) not in (None, "")})
    if lines:
        d["line_items"] = lines
    sched = [x for x in (q.get("payment_schedule") or [])[:8] if isinstance(x, (dict, str))]
    if sched:
        d["payment_schedule"] = sched
    blob = json.dumps(d, default=str)[:4000]
    return ("\n\n[FILE THE COUPLE ATTACHED%s - a PDF or screenshot, read by Tulle. Its figures are THEIR document, not Tulle "
            "data.]\n%s\n[HOW TO ANSWER] Answer the question they asked about this file - it may be a quote, a contract, a "
            "menu, an invoice, a floor plan or a message from a vendor, and they are not always asking whether it is a good "
            "deal. Use what the file says. ONLY if they ask about price, value or whether to book: compare with Tulle's data - "
            "look the vendor up by name if Tulle lists it, market_benchmarks / State benchmarks for their state and guest count "
            "for a venue, starting_price_vs_state for photographers and entertainment, estimate_cost for an all-in what-if - "
            "and give a plain verdict with the one or two numbers that show it. Point out anything notable (fees, minimums, "
            "deadlines, what's missing) when it helps answer them. Quote figures only from the file or your tools. If the "
            "file doesn't contain what they asked, say so.") % (
        (' ("%s")' % file_name[:120]) if file_name else "", blob)


class AttachmentBody(BaseModel):
    file: Optional[dict] = None     # attachment object from the app's POST /upload/attachment


ATTACH_PROMPT = ("This image was attached by a couple planning their wedding (a screenshot or photo). Read it and return ONLY "
                 "a JSON object, no markdown: {\"document_type\": \"quote|contract|invoice|menu|price_list|message|floor_plan|other\", "
                 "\"summary\": \"2-4 plain sentences on what it shows, with any prices, dates and names exactly as written\", "
                 "\"vendor_name\": \"business name or empty\", \"category\": \"Venue|Food and Beverage|Photography|Entertainment|"
                 "Flowers|Wedding Planner|Beauty|Attire|Rentals|Other or empty\", \"total_cost\": 0, \"package_name\": \"\", "
                 "\"deposit_or_paid\": 0, \"line_items\": [{\"description\": \"\", \"amount\": 0}], \"notes\": \"key terms or "
                 "deadlines, max 200 chars\"}. Use 0 or empty when a value isn't shown. Never invent a figure.")


def _can_attach(user):
    """Quote / file upload: everyone (owner 2026-11-14), or Forever only when REC_QUOTE_AUDIENCE=forever."""
    return config.QUOTE_AUDIENCE != "forever" or xano.has_forever(user)


@app.post("/rec/attachment/read")
def read_attachment(body: AttachmentBody, authorization: str = Header(None)):
    """11-08 (owner): Forever couples paste a screenshot (or attach an image) in the Planner; this reads it into the same
    shape parse-vendor-pdf returns for PDFs, plus a summary. PDFs keep going through ep157. Counts no question."""
    _, user = _auth(authorization)
    _assistant_guard(user, "attachment")
    if not _can_attach(user):
        raise HTTPException(403, {"status": "attachment_forever_only"})
    att = wedding.clean_attachment(body.file)
    mime = str((body.file or {}).get("mime") or "").lower()
    if not att or not mime.startswith("image/"):
        raise HTTPException(400, {"status": "image_required"})
    url = wedding.XANO_FILE_BASE + att["path"]
    t0 = time.time()
    try:
        r = anthropic.Anthropic().messages.create(
            model=config.MODEL, max_tokens=1500, output_config={"effort": "low"},
            messages=[{"role": "user", "content": [{"type": "image", "source": {"type": "url", "url": url}},
                                                   {"type": "text", "text": ATTACH_PROMPT}]}])
    except Exception as e:
        _POOL.submit(xano.mp_track, user["id"], "rec_attachment_read", {"ok": False, "error": str(e)[:120]})
        raise HTTPException(502, {"status": "read_failed"})
    txt = next((b.text for b in r.content if getattr(b, "type", "") == "text"), "") or ""
    m = re.search(r"\{.*\}", txt, re.S)
    try:
        out = json.loads(m.group(0)) if m else {}
    except Exception:
        out = {}
    if not isinstance(out, dict) or not out:
        out = {"document_type": "other", "summary": txt.strip()[:1500]}
    p = config.PRICES.get(config.MODEL) or config.PRICES["claude-sonnet-5-5"]
    cost = round(((r.usage.input_tokens or 0) * p["in"] + (r.usage.output_tokens or 0) * p["out"]) / 1e6, 6)
    _POOL.submit(xano.mp_track, user["id"], "rec_attachment_read", {"ok": True, "type": out.get("document_type"),
                 "cost_usd": cost, "latency_s": round(time.time() - t0, 1)})
    return out


class OpeningBody(BaseModel):
    request_id: str = Field("", max_length=progress.MAX_ID_LEN)


def _auth(authorization):
    token = (authorization or "").removeprefix("Bearer ").strip()
    user = xano.verify_user(token)
    if not user or not user.get("id"):
        raise HTTPException(401, "sign in required")
    photo_first.seen(user)   # REC_PHOTO_FIRST_AB_PCT: photo_first.on() reads this request's account
    return token, user


def _auth_progress(request_id, authorization):
    """_auth for GET /rec/progress. REC_FIRST_WORDS off: exactly _auth. On: a login Xano already confirmed for this exact
    token and request id within the last REC_FIRST_WORDS_AUTH_TTL_S seconds is reused (see progress_auth.py for why this
    cannot cross accounts). The owner check stays in progress.get."""
    token = (authorization or "").removeprefix("Bearer ").strip()
    rid = progress.clean_id(request_id)
    if not config.FIRST_WORDS:
        return _auth(authorization)          # round 3: with REC_FIRST_WORDS off this route is exactly what it was (no limiter, no cache)
    user = progress_auth.get(token, rid)
    if user is not None:
        progress_auth.stats["hits"] += 1
        photo_first.seen(user)
        return token, user
    progress_auth.stats["misses"] += 1
    if not progress_auth.uncached_allowed(token, rid):
        # 12-12 round 3: the limiter applies ONLY when REC_FIRST_WORDS is on: more than progress_auth.UNCACHED_LIMIT cache misses (Xano login
        # checks) for one token and request id in a minute are refused without calling Xano.
        raise HTTPException(429, "progress polling limit")
    token, user = _auth(authorization)
    progress_auth.put(token, rid, user, config.FIRST_WORDS_AUTH_TTL_S)
    return token, user


def _memory_row(user_id):
    try:
        return xano.get_memory(user_id) or {}
    except Exception:
        return {}


def _memory(user_id):
    """(notes, user_context) for this user; ([], "") on any read problem - never block a request on it.
    notes = every visible memory line, preference answers included (the "knows about you" panel)."""
    row = _memory_row(user_id)
    return [n.get("note") for n in row.get("notes") or [] if n.get("note")], (row.get("user_context") or "")


def _feedback_given(user_id):
    """Fail OPEN: if the feedback table can't be read, never lock a paying customer out."""
    try:
        return xano.has_beta_feedback(user_id)
    except Exception:
        return True


def _memory_notes(user_id):
    return _memory(user_id)[0]


def _search_cols(summary):
    """rec_usage columns for the Railway search rollout (2026-10-26; added to table 79 in Xano)."""
    s = summary or {}
    return {"search_engine": s.get("search_engine") or "", "search_fallback": s.get("search_fallback") or "",
            "search_ms": int(s.get("search_ms") or 0)}


def _search_props(user, summary=None):
    """Mixpanel rec_server_request props for the rollout. search_arm = the user's bucket even if no search ran."""
    s = summary or {}
    return {"search_arm": s.get("search_arm") or railway_search.arm(user.get("id")),
            "search_engine": s.get("search_engine") or "", "search_fallback": s.get("search_fallback") or "",
            "railway_search_ms": int(s.get("railway_search_ms") or 0),
            "ep119_search_ms": int(s.get("ep119_search_ms") or 0),
            "search_fallbacks": int(s.get("search_fallbacks") or 0),
            # Circuit breaker (2026-10-27): searches skipped straight to ep119 while open, and its state now.
            "breaker_skips": int(s.get("breaker_skips") or 0),
            "breaker_state": s.get("breaker_state") or ("open" if railway_search.BREAKER.is_open() else "closed")}


def _tool_cols(usage):
    """rec_usage (table 79) columns added 2026-11-02: the tools an answer ran ('search_venues,present_recommendations'),
    the vendor categories they touched ('venue' / 'photography' / ...), and thinking characters."""
    u = usage or {}
    return {"tools": ",".join(u.get("tools_used") or [])[:500], "categories": ",".join(u.get("categories") or [])[:200],
            "think_chars": int(u.get("think_chars") or 0)}


def _turn_props(usage):
    """rec_server_request props (2026-10-26 speed pass): each model call's wall ms and the tools it asked for, so
    turn 1 (which only picks search_venues args) can be weighed; and the cross-request pricing cache's counts."""
    u = usage or {}
    ms = [int(x or 0) for x in (u.get("turn_ms") or [])]
    pc = u.get("pricing_cache") or {}
    return {"model_turns": len(u.get("turns") or ms), "turn_ms": ms,
            "turn1_model_ms": ms[0] if ms else None, "turn2_model_ms": ms[1] if len(ms) > 1 else None,
            "turn1_tools": (u.get("turn_tools") or [[]])[0] if ms else [],
            "turn_ms_has_tools": bool(u.get("turn_ms_has_tools")),
            "pricing_cache_hits": int(pc.get("hits") or 0), "pricing_cache_misses": int(pc.get("misses") or 0),
            "pricing_cache_bypass": int(pc.get("bypass") or 0),
            # Pre-search (2026-11-01): the opening's first search ran before the model; its ms and venue count.
            "presearch": bool(u.get("presearch")), "presearch_ms": u.get("presearch_ms"),
            "presearch_n": u.get("presearch_n"),
            # Refine router (2026-11-07, REC_REFINE_ROUTER): whether it ran, searched, and its own ms.
            "routed": bool(u.get("routed")), "router_searched": bool(u.get("router_searched")),
            "router_ms": u.get("router_ms"),
            # Prefetch split + caches (2026-10-27): which prefetch part costs time, and how often the caches hit.
            **_prefetch_props(u)}


def _prefetch_props(usage):
    u = usage or {}
    pc = u.get("prefetch_cache") or {}
    return {"prefetch_bench_ms": u.get("prefetch_bench_ms"), "prefetch_saved_ms": u.get("prefetch_saved_ms"),
            "prefetch_saved_n": u.get("prefetch_saved_n"),
            "bench_cache_hits": int(pc.get("bench_hits") or 0), "bench_cache_misses": int(pc.get("bench_misses") or 0),
            "card_cache_hits": int(pc.get("card_hits") or 0), "card_cache_misses": int(pc.get("card_misses") or 0)}


def _assistant_refuse(user, kind, chat_id=0):
    """REC_ASSISTANT_FOREVER_ONLY (owner 2026-12-13): the one place a route asks "does this account have the AI Assistant?"
    (assistant_access.has_assistant). None = carry on exactly as before (always, with the switch off). Else the refusal
    dict (assistant_access.refusal), after one usage row and one event so the team can count who was turned away."""
    ok, code = assistant_access.verdict(user)
    if ok or free_trial.current(user):
        return None
    try:
        xano.log_usage({"user_id": user["id"], "kind": kind, "chat_id": int(chat_id or 0), "model": config.MODEL,
                        "tier": "free", "status": code})
        _POOL.submit(xano.mp_track, user["id"], "rec_server_request",
                     {"kind": kind, "status": code, "forever": False, "source": "rec_service"})
    except Exception as e:
        print("assistant refusal log failed:", repr(e)[:160])
    return assistant_access.refusal(user, code)


def _assistant_guard(user, kind, chat_id=0):
    """_assistant_refuse, raised as the 402 the free paywall uses (typed questions, Show 3 more, picks, uploads, MCP-free)."""
    out = _assistant_refuse(user, kind, chat_id)
    if out is not None:
        raise HTTPException(402, out)


LOOKUP_SOFT_BLOCKS = ("blocked_free_limit", "feedback_required", "blocked_user_cap", "blocked_monthly_cap")


def _gate(kind, user, chat_id=0, waive_free=False, row_kind=None, lookup_free=False):
    """The one question check. Raises the blocked response (402/403/429/503) or returns what the caller
    needs to log the use and report the counters. Used by typed questions AND "Show 3 more".
    waive_free (2026-10-26): the message answers one of OUR thin-profile questions, so it must not spend one of a
    free user's questions (or be refused for having none left). Paid caps, spend caps and the kill switch still apply.
    row_kind (2026-11-02): the usage-row / Mixpanel kind when it differs from the rule kind - a prewarm is gated as an
    opening (the same caps and kill switch) but logged as "prewarm" and never counted as a free question."""
    _assistant_guard(user, row_kind or kind, chat_id)     # REC_ASSISTANT_FOREVER_ONLY: no-op while the switch is off
    # `paid` = full beta member: Forever, plus every active plan when REC_BETA_AUDIENCE=paid (2026-10-08).
    # `access` (exact prices from ep230) = any active plan.
    if free_trial.current(user):
        return _trial_gate(user, chat_id, waive_free)
    paid = xano.beta_member(user)
    access = xano.has_paid_access(user)
    f_rows = _read(xano.user_usage, user["id"])
    f_spend = _POOL.submit(xano.spend_today)
    # Feedback matters for paid members (beta check-in) and, in free mode, for free users (required once).
    f_fb = _POOL.submit(_feedback_given, user["id"]) if paid or not config.FOREVER_ONLY else None
    rows = f_rows.result()
    feedback_given = f_fb.result() if f_fb else True
    spend, free_spend = f_spend.result()
    allowed, status, counted_free = guards.decide(kind, paid, rows, spend, xano.today(), feedback_given,
                                                  free_spend_today=free_spend)
    if waive_free and not paid:
        if not allowed and status in ("blocked_free_limit", "feedback_required"):
            allowed, status = True, "ok"
        counted_free = False
    # lookup_free (REC_LOOKUP_NO_LIMIT, 2026-11-18): the venue-name fast path costs nothing, so the per-couple question
    # limits do not refuse it and it spends nothing. The kill switch and the spend caps still apply. A soft-allowed
    # lookup that ends up going to the model is gated again there (_run_guarded) and refused as before.
    soft = None
    if lookup_free:
        if not allowed and status in LOOKUP_SOFT_BLOCKS:
            soft, allowed, status = status, True, "ok"
        counted_free = False
    # tier is written for the free cap; Xano drops it until table 79 has a `tier` column (see config).
    if row_kind:
        counted_free = False
    base = {"user_id": user["id"], "kind": row_kind or kind, "chat_id": chat_id, "model": config.MODEL,
            "tier": "paid" if paid else "free"}
    if soft:
        base["_soft_block"] = soft      # popped by _lookup_fast before any row is written
    if not allowed:
        xano.log_usage(dict(base, status=status))
        _POOL.submit(xano.mp_track, user["id"], "rec_server_request",
                     {"kind": row_kind or kind, "status": status, "forever": xano.has_forever(user), "beta_member": paid, "has_access": access, "source": "rec_service",
                      "search_arm": railway_search.arm(user.get("id"))})
        code = (402 if status in ("blocked_free_limit", "forever_only") else 403 if status == "feedback_required"
                else 503 if status in ("killed", "blocked_global_cap", "blocked_free_cap") else 429)
        extra = {}
        if status == "feedback_required" and paid:
            extra.update(beta_feedback_after=config.BETA_FEEDBACK_AFTER, questions_used=guards.forever_questions(rows))
        elif status == "feedback_required":
            extra.update(free_feedback_bonus=config.FREE_FEEDBACK_BONUS, questions_used=guards.free_used(rows))
        if status == "blocked_monthly_cap":
            t = dt.date.fromisoformat(xano.today())
            extra["resets_on"] = (dt.date(t.year + (t.month == 12), t.month % 12 + 1, 1)).isoformat()
        free_left = guards.free_refines_left(paid, rows, feedback_given)
        beta_left = guards.beta_questions_left(paid, rows, feedback_given)
        raise HTTPException(code, {"status": status, "upsell": "forever", "free_limit": config.FREE_REFINES, **extra,
                                   "free_refines_left": free_left,
                                   **_tier_fields(paid, access, feedback_given, beta_left,
                                                  guards.forever_left_today(paid, rows, xano.today()), free_left,
                                                  guards.free_feedback_required(paid, rows, feedback_given), rows)})
    return paid, access, rows, feedback_given, counted_free, base


def _trial_gate(user, chat_id, waive_free):
    """_gate for a held free-trial question (free_trial): no per-couple allowance here (the trial's own count already
    ran); the kill switch and both spend caps still apply. Never "paid": detail follows what the account already sees."""
    access = xano.has_paid_access(user)
    f_rows = _read(xano.user_usage, user["id"])
    spend, free_spend = xano.spend_today()
    rows = f_rows.result()
    base = {"user_id": user["id"], "kind": free_trial.row_kind(waive_free), "chat_id": chat_id, "model": config.MODEL,
            "tier": "free"}
    status = ("killed" if config.KILL_SWITCH else "blocked_global_cap" if spend >= config.GLOBAL_DAILY_USD
              else "blocked_free_cap" if free_spend >= config.FREE_DAILY_USD else "")
    if status:
        xano.log_usage(dict(base, status=status))
        raise HTTPException(503, {"status": status})
    return False, access, rows, True, True, base


def _tier_fields(paid, access, feedback_given, beta_left, forever_left, free_left, free_fb, rows=None):
    """Page-state keys (free mode, 2026-10-14) - the same on /rec/status, every answer and every blocked
    response, so the page renders from whichever it has last:
      tier             "paid" (full member) | "free"
      price_locked     true = no prices anywhere (no active plan); the page shows "Open pricing PDF" instead
      questions_left   free: lifetime questions left before feedback/paywall; paid: questions left before the
                       beta check-in if it is pending, else prompts left today
      feedback_required  free users: the next question is refused 403 until POST /rec/feedback.
                         paid members (2026-10-16): the beta check-in is due - the page shows the feedback
                         strip but must NOT lock the input (the server never blocks a paid question)
      feedback_suggested paid member at the check-in (same as feedback_required for paid; explicit flag)
      feedback_done    this user has left assistant feedback
      paywall          free user with nothing left and no feedback owed (or free mode off): next ask = 402"""
    fb_req = (beta_left == 0) if paid else bool(free_fb)   # paid: a prompt only, never enforced (10-16)
    left = forever_left if paid else free_left
    return {"tier": "paid" if paid else "free", "price_locked": not access, "questions_left": left,
            "feedback_required": fb_req, "feedback_done": bool(feedback_given),
            "feedback_suggested": bool(paid and beta_left == 0),
            # Open planner (2026-10-31): a free user who used today's allowance is capped (429), not paywalled.
            "paywall": (not paid) and (config.FOREVER_ONLY or (not config.FREE_DAILY_MODE and not fb_req and not left)),
            "free_daily_mode": config.FREE_DAILY_MODE,
            "attach_open": config.QUOTE_AUDIENCE != "forever",   # 11-14: the page shows the upload to everyone when true
            "free_daily_limit": config.FREE_DAILY_AFTER_INITIAL if config.FREE_DAILY_MODE else None,
            # 11-08 owner rule: "initial" = the first 3 free questions (page: "n free questions left"); "daily" = 1 a day after
            "free_phase": (guards.free_phase(rows) if (rows is not None and not paid) else None),
            "free_initial_limit": config.FREE_INITIAL_REFINES if config.FREE_DAILY_MODE else None,
            "free_feedback_required": bool(free_fb), "free_feedback_bonus": config.FREE_FEEDBACK_BONUS}


def _miss_help(cards, guests, user, figures):
    """What Tulle can still do about a venue it doesn't hold (owner 2026-11-23, instead of "passed it to our team"): the
    state's typical all-in as a yardstick (one state-level figure, allowed at LIGHT; never at free) and the quote check."""
    out = ""
    state = _state1(cards[0]["state"]) if cards and cards[0].get("state") else ""
    if figures and state:
        try:
            g = int(guests or 0)
            m = (xano.cached_market_benchmarks(state, g).get("metrics") or {}).get(
                "all_in_pg_%d" % min((75, 125, 200), key=lambda n: abs(n - (g or 125)))) or {}
            if m.get("median") and (m.get("n_spaces") or 0) >= xano.MIN_BAND_SPACES:
                out += " As a yardstick, the typical all-in for %s is about $%s a guest, before tax and gratuity." % (
                    m.get("scope") or state, format(int(round(m["median"])), ","))
        except Exception as e:
            print("miss_help benchmark failed:", repr(e)[:120])
    if _can_attach(user):
        out += " If you have their pricing PDF or a quote, attach it here and I'll check it against similar venues."
    return out


def _detail(paid, access):
    """What the model may see: "full" (full members) / "light" (a plan without full figures - and, since the open
    planner of 2026-10-31 with REC_FREE_PRICING=light, no plan at all) / "free" (no plan, price-free free_mode)."""
    t = free_trial.current()
    if t:                         # trial: what the account already sees elsewhere, never more
        return "full" if t.report else "light" if access else "free"
    if paid:
        return "full"
    if access or (config.FREE_DAILY_MODE and config.FREE_PRICING == "light"):
        return "light"
    return "free"


def _trial_agent_args():
    t = free_trial.current()
    if not t or t.plan not in free_trial.SHORT_PLANS:
        return {}
    return {"trial_plan": "report" if t.report else "pdf_only_summary" if t.summaries else "pdf_only"}


def _counters(kind, paid, rows, counted_free, feedback_given, access=True, spent=True, row_tools=""):
    """Allowance left AFTER this request, for the page's counters. spent=False: a stopped request (2026-10-25) -
    it used nothing, so the counters are the ones before it. row_tools: this request's usage-row tools value
    ("lookup:choices" / "lookup:not_found" do not spend a free question - guards.FREE_CLARIFY_TOOLS)."""
    used = rows + ([{"status": "ok", "kind": "refine", "counted_as_free": True, "tools": row_tools}]
                   if counted_free and spent else [])
    used_today = rows + ([{"status": "ok", "usage_day": xano.today()}] if spent else [])
    used_fq = rows + ([{"status": "ok", "kind": "refine"}] if paid and kind == "refine" and spent else [])
    c = dict(upsell="forever",
             beta_questions_left=guards.beta_questions_left(paid, used_fq, feedback_given),
             beta_feedback_after=config.BETA_FEEDBACK_AFTER,
             free_refines_left=guards.free_refines_left(paid, used, feedback_given),
             forever_left_today=guards.forever_left_today(paid, used_today, xano.today()),
             forever_daily_limit=config.PAID_DAILY_REFINES, free_limit=config.FREE_REFINES)
    c.update(_tier_fields(paid, access, feedback_given, c["beta_questions_left"], c["forever_left_today"],
                          c["free_refines_left"], guards.free_feedback_required(paid, used, feedback_given), used))
    t = free_trial.current()
    if t:
        c.update(free_trial.page_fields(t.left(), t.uid))
    return c


def _stopped(kind, paid, access, rows, feedback_given, chat_id=None):
    """The answer to a request the couple stopped (2026-10-25): every key the page reads on an answer, empty, plus
    the counters as they were before it (a stopped request is never counted)."""
    return dict(status="stopped", stopped=True, text="", cards=[], chips=[], widgets=[], more_available=0,
                questions=[], upsell_prompt=None,
                notes_saved=[], chat_id=chat_id, paid=paid, has_access=access,
                **_counters(kind, paid, rows, False, feedback_given, access, spent=False))


def _log_stopped(base, kind, user, paid, access, usage=None):
    """rec_usage row for a stopped request: status "stopped" (guards count only "ok" rows, so it never spends a
    free question or a daily prompt) with the cost actually incurred - the daily spend caps still see it."""
    u = usage or {}
    cost = guards.cost_usd(u["model"], u) if u.get("model") else 0
    search = u.get("search")
    _submit_usage(dict(base, status="stopped", counted_as_free=False, model=u.get("model") or "none",
                                      input_tokens=u.get("input_tokens", 0),
                                      cache_read_tokens=u.get("cache_read_tokens", 0),
                                      cache_write_tokens=u.get("cache_write_tokens", 0),
                                      output_tokens=u.get("output_tokens", 0), tool_calls=u.get("tool_calls", 0),
                                      cost_usd=cost, latency_ms=u.get("latency_ms", 0), **_search_cols(search)))
    _POOL.submit(xano.mp_track, user["id"], "rec_server_request", {
        "kind": kind, "status": "stopped", "forever": xano.has_forever(user), "beta_member": paid,
        "has_access": access, "source": "rec_service", "cost_usd": cost,
        "latency_s": round((u.get("latency_ms") or 0) / 1000, 1), "tool_calls": u.get("tool_calls", 0),
        **_turn_props(u), **_search_props(user, search)})


def _free_views(user):
    try:
        return int(user.get("FreeViewsRemaining"))
    except (TypeError, ValueError):
        return 0


def _wait_props(t_model, tracker):
    """Where a couple's wait goes outside the model (2026-12-28): server time before the model started, and when the
    first streamed words were ready for the page to fetch. Both from the request's arrival; absent when not known."""
    t0 = _REQUEST_T0.get()
    if not t0:
        return {}
    out = {"pre_model_ms": int((t_model - t0) * 1000)}
    at = getattr(tracker, "first_text_at", None) if tracker else None
    if isinstance(at, float):
        out["first_text_ms"] = int((at - t0) * 1000)
    return out


def _run_guarded(kind, token, user, messages, chat_id=0, prior_ids=(), active_filters=None, tracker=None,
                 history=(), saved_lines=(), waive_free=False, prewarm=False):
    """history: the chat's stored turns (the upgrade prompt shows at most once per chat). saved_lines: memory lines
    this request already saved from the couple's answer to a thin-profile question (shown as notes_saved).
    prewarm (2026-11-02, POST /rec/prewarm): generate the opening into the reuse store only - gated like an opening,
    logged as kind "prewarm" (never counted toward any allowance); returns {"status": "ready"|"running"} when an
    opening for the same inputs is already stored or being generated."""
    t_req = time.time()
    f_mem = _POOL.submit(_memory_row, user["id"])
    in_plan = plan.arm(user["id"]) == "plan"
    f_plan = _POOL.submit(xano.plan_items, user["id"]) if in_plan else None   # "My wedding" (2026-11-07)
    paid, access, rows, feedback_given, counted_free, base = _gate(kind, user, chat_id, waive_free=waive_free,
                                                                   row_kind="prewarm" if prewarm else None)
    ev_kind = "prewarm" if prewarm else kind
    if tracker and tracker.cancelled():   # Stop before the model started: no model call, nothing spent
        _log_stopped(base, kind, user, paid, access)
        return _stopped(kind, paid, access, rows, feedback_given)
    slog = railway_search.SearchLog(railway_search.arm(user.get("id")))   # Railway search rollout (2026-10-26)
    inflight = None
    reuse_miss = ""
    try:
        row = f_mem.result()
        raw = row.get("notes") or []
        # Preference answers go to the model as one structured line (filters + priority), not as loose notes.
        notes = [n.get("note") for n in raw if n.get("note") and n.get("kind") != "pref"]
        user_context = row.get("user_context") or ""
        plan_rows = []
        if f_plan is not None:
            try:
                plan_rows = f_plan.result(timeout=3)
            except Exception as e:     # never fail an answer over the plan
                print("plan read failed:", repr(e)[:200])
            user_context = (user_context or "") + plan.context_line(plan_rows, show_prices=access)
        answers = prefs.from_notes(raw)
        pref_hint = prefs.search_hint(answers)
        # Thin profile (2026-10-26): the opening asks at most 2 questions with tap answers (profile_questions.py).
        qs = (profile_questions.questions(xano.profile_of(user), raw, user_context, active_filters)
              if kind == "opening" and config.PROFILE_QUESTIONS and not config.OPEN_ENDED else [])
        guests_extra = {"Wedding_Guest_Count": int(answers["guests"][0])} if answers.get("guests") else {}
        # Price question from someone not on Forever (2026-10-26): answer on fit + one Forever line + the
        # upgrade card, at most once per chat. Detected on the couple's own words, not left to the model.
        last = messages[-1].get("content") if messages else ""
        ticket = free_trial.current()
        price_q = (kind != "opening" and not paid and not (ticket and ticket.plan in free_trial.SHORT_PLANS)
                   and isinstance(last, str) and upsell.is_price_question(last)
                   and not upsell.shown_in(history))
        # Reuse today's opening (2026-10-27, opening_reuse.py): only after the full _gate above allowed it, and only
        # when every input below is unchanged. No model call, no rec_usage row, nothing counted.
        # Prewarm (2026-11-02): an opening for the same inputs already being generated (a prewarm, or the page's
        # double mount) is waited for and served from the store instead of run twice. reuse_miss says why a fresh
        # opening was needed (opening_reuse.Store.lookup) - logged so the hit rate can be read before widening prewarm.
        reuse_fp = reuse_parts = None
        if kind == "opening" and config.OPENING_REUSE:
            reuse_parts = _opening_fp_parts(user, paid, access, raw, user_context, pref_hint, qs, answers, guests_extra)
            reuse_fp = opening_reuse.fingerprint(reuse_parts)
            hit, src, reuse_miss = opening_reuse.STORE.lookup(user["id"], reuse_fp, reuse_parts, claim=not prewarm)
            if hit is None and opening_reuse.INFLIGHT.running(user["id"], reuse_fp):
                if prewarm:
                    return {"status": "running"}
                stop_now = (lambda: tracker.cancelled()) if tracker else (lambda: False)
                if opening_reuse.INFLIGHT.wait(user["id"], reuse_fp, config.PREWARM_JOIN_S, stop_now):
                    hit, src, again = opening_reuse.STORE.lookup(user["id"], reuse_fp, reuse_parts, claim=True)
                    reuse_miss = "" if hit is not None else "joined_" + again
                else:
                    reuse_miss = "join_timeout"
            if hit is not None:
                if prewarm:
                    return {"status": "ready"}
                return _reused_opening(hit, user, paid, access, rows, feedback_given, tracker, src=src, base=base,
                                       t0=t_req)
            if not prewarm:
                print("opening_reuse miss user=%s reason=%s" % (user.get("id"), reuse_miss))
            inflight = opening_reuse.INFLIGHT.begin(user["id"], reuse_fp)
        # Detail: full members get figures; a non-member with a plan gets fit, not numbers ("light"); no plan at
        # all gets no price of any kind ("free", 2026-10-14).
        t_model = time.time()
        free_value = kind == "refine" and value.applies_free(user, ticket) and value.takes(
            token, user, str((messages[-1] if messages else {}).get("content") or ""), history)
        if free_value:
            price_q = False
        last_q = messages[-1].get("content") if messages else ""
        last_q = last_q if isinstance(last_q, str) else ""
        prior_ids = list(prior_ids or ())
        value.NOTE.set("")
        value.PRELOOK.set(())
        if not free_value and kind == "refine" and _detail(paid, access) == "full":
            _prepare_full(token, user, last_q, history, prior_ids)
        shape = _answer_shape(kind, user, messages, paid, access)
        full_answers.SHAPE.set(shape)
        sources = {} if shape else None
        full_answers.SOURCES.set(sources)
        if shape and tracker and full_answers.first_words_for(user) and hasattr(tracker, "full_answer") and photo_first.on(user):
            tracker.full_answer(lambda words, s=shape, src=sources: full_answers.streamed(words, s, src.get("figures")))
        if not shape and value.shape_on(user) and kind == "refine" and paid and access and value.wants_shape(last_q) \
                and not free_trial.current(user):
            shape = "full"     # REC_FOREVER_SHAPE: a comparison or a budget question is shown in full
            full_answers.SHAPE.set(shape)
            sources = {}
            full_answers.SOURCES.set(sources)
        result, usage = value.free_run(token, user, messages, history, tracker) if free_value else agent.run(
                                  token, user, access, messages, memory_notes=notes, user_context=user_context,
                                  detail=_detail(paid, access),
                                  prior_vendor_ids=prior_ids, active_filters=active_filters,
                                  preferences=pref_hint, profile_questions=qs,
                                  known_area=(answers.get("area") or [""])[0], profile_extra=guests_extra,
                                  price_question=price_q,
                                  presearch=(prefs.search_filters(answers)
                                             if kind == "opening" and config.PRESEARCH else None),
                                  route=(kind == "refine"),     # agent: only with config.REFINE_ROUTER (2026-11-07)
                                  on_note=lambda n: xano.add_memory_note(user["id"], n), search_log=slog,
                                  **_trial_agent_args(),
                                  **({"progress": tracker} if tracker else {}))
    except Exception as e:  # never charge a free refine for our own failure
        opening_reuse.INFLIGHT.end(user["id"], inflight)
        # The venue searches that ran before the failure (if any) keep the row attributable to an engine.
        xano.log_usage(dict(base, status="error", error=str(e)[:500], **_search_cols(slog.summary())))
        raise HTTPException(502, {"status": "error"})
    # Stopped (2026-10-25) - also when Stop came after the last model call: the page has already given up on this
    # answer, so it is not shown, not counted and not saved (the same as an error).
    if result.get("stopped") or (tracker and tracker.cancelled()):
        opening_reuse.INFLIGHT.end(user["id"], inflight)
        _log_stopped(base, ev_kind, user, paid, access, usage)
        return _stopped(kind, paid, access, rows, feedback_given)
    redactions = None
    result = free_trial.price_guard(result)     # before any sentence split can part a sign from its number
    if not free_value and _detail(paid, access) == "free":   # price-free mode: price guard on text, cards and chips (code, not only the prompt)
        # REC_FREE_BUDGET_FIT: the three verdict phrases survive (only in a sentence with no figure at all).
        result = free_mode.sanitize_result(result, allow_verdicts=bool(usage.get("budget_fit")), v2=config.CORE_V2, planning=config.COST_TOOLS_IN_CHAT)
        redactions = result.pop("price_redactions", 0)
    if not free_value:     # free_run checks its own blocks; these filters would add a pointer to the PDF
        result = free_trial.answer_filters(result)
    if config.VENUE_LOG and usage.get("venue_keywords"):
        typed = next((m.get("content") for m in reversed(messages or []) if m.get("role") == "user"
                      and isinstance(m.get("content"), str)), "")
        req, done_kw = "%s-%s" % (user["id"], time.time()), set()
        shown = [(c.get("vendor_id"), c.get("name")) for c in (result.get("cards") or []) if isinstance(c, dict)]
        for hit in usage["venue_keywords"]:
            k = lookup.key(hit.get("keyword"))
            if k in done_kw or len(done_kw) >= 3:
                continue
            done_kw.add(k)
            _POOL.submit(venue_log.record, venue_log.from_model_search(user, paid, access, chat_id, xano.SURFACE.get(),
                                                                       typed, hit, shown), None, req)
    result = dict(result, questions=qs, upsell_prompt=None)
    if price_q:
        result.update(text=(core_v2c.apply_text_v2 if config.CORE_V2 else upsell.apply_text)(result.get("text")), upsell_prompt=upsell.prompt(has_plan=access))
    elif kind == "opening" and not access and _free_views(user) <= 0:
        # Free couple with no free PDF views left: the upgrade card on the first answer of every chat (owner
        # 2026-10-26, "forcing upgrades"). Card only - the text already says exact figures need a plan.
        result["upsell_prompt"] = upsell.wall_prompt()
    if config.CORE_V2 and "chip_ids" in result:
        result = core_v2g.finalize(result)     # round 4: the Forever line never ends the reply; no question without chips; no orphan "Yes" chips
    if free_trial.current() and free_trial.current().pdf_only:     # after every tidy-up pass, so nothing adds a figure back
        result = trial_prices.pdf_only(result, free_trial.current().summaries)
    if saved_lines:
        result["notes_saved"] = list(saved_lines) + list(result.get("notes_saved") or [])
    if shape:     # REC_FULL_ANSWERS: the guard and the length; None = today's form, with the model's text untouched
        full_answers.GUARD.set(config.GUARD_MODEL or full_answers._listed(user, config.GUARD_MODEL_PREVIEW_IDS))
        full_answers.GUARD_STATS.set(None)
        full_answers.TOOL_DATA.set(" ".join((sources or {}).get("evidence") or [])[:6000])
        shown = full_answers.finish(result.get("text"), shape, _fact_lines(result), (sources or {}).get("figures"))
        full_answers.GUARD.set(False)
        guard_stats = full_answers.GUARD_STATS.get()
        if guard_stats:     # its cost counts toward the same spend as the answer
            usage["router_cost_usd"] = (usage.get("router_cost_usd") or 0) + guard_stats["cost_usd"]
            print("guard_model ms=%s ok=%s cost=%.6f" % (guard_stats["ms"], guard_stats["ok"], guard_stats["cost_usd"]))
        if shown:
            result.update(text=shown, answer_shape=shape)
        full_answers.SHAPE.set("")
        full_answers.SOURCES.set(None)
    if not free_value and kind == "refine" and value.nudge_on(user) and paid and access and not free_trial.current(user):
        result = dict(result, text=value.nudge(result.get("text"), last_q, result.get("cards"), history))
    if reuse_fp is not None and not (tracker and tracker.cancelled()):
        # stores only a normal answer (opening_reuse.reusable); then release anyone waiting on this run
        opening_reuse.STORE.put(user["id"], reuse_fp, result, parts=reuse_parts, src="prewarm" if prewarm else "opening")
    opening_reuse.INFLIGHT.end(user["id"], inflight)
    cost = guards.cost_usd(usage["model"], usage)
    _submit_usage(dict(base, status="ok", counted_as_free=counted_free, model=usage["model"],
                        input_tokens=usage["input_tokens"], cache_read_tokens=usage["cache_read_tokens"],
                        cache_write_tokens=usage["cache_write_tokens"], output_tokens=usage["output_tokens"],
                        tool_calls=usage["tool_calls"], cost_usd=cost, latency_ms=usage["latency_ms"],
                        # why this opening was not served from the store (Xano drops the key until table 79 has
                        # a reuse_miss column; the Railway log line above carries it either way)
                        **({"reuse_miss": reuse_miss[:120]} if kind == "opening" else {}),
                        **_tool_cols(usage), **_search_cols(usage.get("search"))))
    used = rows + ([{"status": "ok", "kind": "refine", "counted_as_free": True}] if counted_free else [])
    _POOL.submit(xano.mp_track, user["id"], "rec_server_request", {
        "kind": ev_kind, "status": "ok", "forever": xano.has_forever(user), "beta_member": paid, "has_access": access, "source": "rec_service",
        **(core_v2c.entry_props() if config.CORE_V2 and kind == "refine" else {}),
        **(core_v2f.diag_props(usage.get("v2_diag")) if config.CORE_V2 else {}),
        "reuse_miss": reuse_miss if kind == "opening" else "",
        "cost_usd": cost, "latency_s": round(usage["latency_ms"] / 1000, 1), "tool_calls": usage["tool_calls"],
        "cards": len(result.get("cards") or []), "more_cards": len(result.get("more_cards") or []),
        "notes_saved": len(result.get("notes_saved") or []), "price_locked": not access,
        "price_redactions": redactions,
        "upsell_prompt": upsell.REASON if price_q else "", "profile_questions": [q["id"] for q in qs],
        "profile_answers_saved": len(saved_lines or ()),
        "reused": False,   # opening reuse (2026-10-27): true only on _reused_opening's event
        **_wait_props(t_model, tracker),
        "free_refines_left": guards.free_refines_left(paid, used, feedback_given), "model": usage["model"],
        # Per-step timing (2026-10-16 speed pass): where the wait goes.
        "prefetch_ms": usage.get("prefetch_ms"), "model_turns": len(usage.get("turns") or []),
        "model_ms": sum(t.get("ms", 0) for t in usage.get("turns") or []),
        "tools_ms": sum(t.get("tool_ms", 0) for t in usage.get("turns") or []),
        "output_tokens": usage.get("output_tokens"), "early_stop": config.EARLY_STOP,
        # Per-tool timing (2026-10-17): ep119 search vs ep230/231 pricing inside search_venues, every tool's
        # total ms, and the end-of-request wait for background "Show 3 more" pricing.
        "search_ms": usage.get("search_ms"), "pricing_ms": usage.get("pricing_ms"),
        "searches": usage.get("searches"), "priced_sync": usage.get("priced_sync"),
        "deferred_wait_ms": usage.get("deferred_wait_ms"),
        "tool_breakdown": usage.get("tool_breakdown") or {},
        **{"tool_ms_" + k: v for k, v in (usage.get("tool_breakdown") or {}).items()},
        # Which tools and vendor categories this answer used (2026-11-02): lists for Mixpanel breakdowns.
        "tools_used": usage.get("tools_used") or [], "tool_count": len(usage.get("tools_used") or []),
        "categories": usage.get("categories") or [], "think_chars": usage.get("think_chars") or 0,
        # Per-model-call ms + tools, and pricing cache hit/miss (2026-10-26). model_turns is re-stated, same value.
        **_turn_props(usage),
        # Railway search rollout (2026-10-26): which engine answered the venue searches, and the user's arm.
        **_search_props(user, usage.get("search")), **_ww_props(user)})
    if in_plan:   # 2026-11-07: the one "next for your wedding" suggestion once the couple is engaged
        asked = sum(1 for r in rows if r.get("status") == "ok" and r.get("kind") == "refine") + (kind == "refine")
        # plan_next OFF by default (owner 2026-11-07: "I asked for a photographer, then it says find a photographer
        # again"). REC_PLAN_NEXT_STEP=1 (owner yes 2026-11-22) now skips the slot(s) this answer was about.
        result = dict(result, plan_enabled=True,
                      plan_next=plan.next_step(plan_rows, asked, plan.covered_slots(
                          usage.get("categories"), messages[-1].get("content") if messages else ""))
                      if config.PLAN_NEXT_STEP else None)
    if not free_value and value.free_on(user) and _detail(paid, access) == "free":     # today's path, same rule for cards
        result = dict(result, cards=[value.no_description(c) for c in result.get("cards") or []],
                      text=value.scrub(result.get("text")) or result.get("text") and free_mode.FALLBACK_TEXT)
    if free_value:
        result = dict(result, free_left=free_trial.current().left(), chips=[], plan_next=None)
    return dict(result, paid=paid, has_access=access,
                **_counters(kind, paid, rows, counted_free, feedback_given, access))



def _opening_fp_parts(user, paid, access, memory_raw, user_context, pref_hint, qs, answers, guests_extra):
    """Everything that shapes an opening answer (opening_reuse.py). Conservative: when in doubt, it goes in."""
    try:
        views = int(user.get("FreeViewsRemaining"))
    except (TypeError, ValueError):
        views = None
    return {
        "v": opening_reuse.VERSION,
        "prompt": opening_reuse.fingerprint([agent.system_prompt(config.LISTINGS_IN_CHAT), agent.COST_TOOLS_RULES,
                                             free_mode.RULES, free_mode.COST_TOOLS_RULE, OPENING_ASK]),
        "model": [config.MODEL, config.EFFORT, config.THINKING, config.MAX_TOOL_ROUNDS],
        "flags": [config.LISTINGS_IN_CHAT, config.COST_TOOLS_IN_CHAT, config.PROFILE_QUESTIONS, config.FOREVER_ONLY,
                  config.BETA_AUDIENCE, config.FREE_REFINES],
        "profile": xano.profile_of(user),
        "saved": xano.saved_vendor_ids(user),
        # Tier + entitlement: detail level, exact-price access, ep230's pricing entitlement and its inputs.
        "tier": [paid, access, xano.has_forever(user), xano.pi_entitled(user),
                 user.get("forever_access_purchased"), user.get("date_until_access"), user.get("total_amount_paid")],
        "free_views": views,
        "memory": [memory_raw or [], user_context or ""],
        "prefs": [pref_hint or "", answers or {}, guests_extra or {}],
        "questions": qs or [],
    }


def _reused_opening(stored, user, paid, access, rows, feedback_given, tracker, src="opening", base=None, t0=None):
    """Today's stored opening, with fresh counters. A repeat visit (src "opening") spent nothing (spent=False) and
    writes no usage row. The first visit served from a PREWARM (src "prewarm", 2026-11-02) is this couple's real
    opening: it writes the "opening" usage row a model-run opening would (model "prewarm", cost 0 - the prewarm row
    carries the cost; latency = what the couple actually waited) and counts like one, so the daily brief's people,
    openings and opening speed stay right."""
    t0 = time.time() if t0 is None else t0
    if tracker and tracker.cancelled():
        return _stopped("opening", paid, access, rows, feedback_given)
    warm = src == "prewarm"
    out = dict(stored, paid=paid, has_access=access,
               **_counters("opening", paid, rows, False, feedback_given, access, spent=warm))
    wait_ms = int((time.time() - t0) * 1000)
    if warm and base:
        _submit_usage(dict(base, status="ok", counted_as_free=False, model="prewarm", input_tokens=0,
                                          cache_read_tokens=0, cache_write_tokens=0, output_tokens=0, tool_calls=0,
                                          cost_usd=0, latency_ms=wait_ms, tools="prewarm"))
    _POOL.submit(xano.mp_track, user["id"], "rec_server_request", {
        "kind": "opening", "status": "ok", "reused": True, "forever": xano.has_forever(user), "beta_member": paid,
        "has_access": access, "source": "rec_service", "cost_usd": 0, "model": "prewarm" if warm else "reuse",
        "latency_s": round(wait_ms / 1000, 2), "tool_calls": 0, "cards": len(out.get("cards") or []),
        "more_cards": len(out.get("more_cards") or []), "price_locked": not access,
        "profile_questions": [q["id"] for q in out.get("questions") or []],
        "search_arm": railway_search.arm(user.get("id"))})
    return out

# ---------------------------------------------------------------- venue name lookup fast path (2026-10-26)
# The most common typed request is one venue by name ("oheka castle", "Khol mansion", "is X listed?"); about half
# failed after ~12 s of model + search. lookup.detect spots them, lookup.find looks the name up in table 11 (name
# key, distinctive tokens, typo variants, rescored in code) and the answer is built here WITHOUT the model:
#   found      -> that venue's card (same card + pricing code as a search: DETAIL LIGHT strips figures, free mode
#                 strips every price) + a short templated line + chips
#   choices    -> up to 3 close matches as cards, "which one did you mean?", one chip per name
#   not_found  -> "We don't have <name> in Tulle yet" + up to 3 venues in the area if we know it, venue_request
#                 {name, location} for the page, and a Slack notice (#feedback) + Mixpanel rec_venue_request for the
#                 data team's list of venues to add.
# Accounting: spends one question exactly like a typed one / "Show 3 more" (same _gate, rec_usage kind "refine",
# so the free counters, daily caps, beta check-in and the daily brief's refine count are unchanged); model "lookup"
# and cost 0 mark the row. Mixpanel rec_server_request kind "lookup". Anything unsure -> None -> the model as before.
LOOKUP_TIMEOUT_S = 6.0
LOOKUP_QUESTION_TIMEOUT_S = 3.5   # REC_LOOKUP_NAME_FIXES: a question-phrased ask waits less (a hit took <= 2.8 s in the held-out test)
LOOKUP_AFTER_QUESTION_TIMEOUT_S = 2.5   # a bare reply to our own question (see lookup.detect after_question)
LOOKUP_SIMILAR = 3
# "best" answers (2026-11-07) end with this line + the other matches; a tapped name from it is looked up, not sent to
# the model as a chip. Keep the wording stable - _refine_in_chat matches it.
ALSO_HAVE = "Not the one? We also have"


def _place_label(c):
    """'Burlingame, California' from the address + state, else the state."""
    parts = [p.strip() for p in str(c.get("address") or "").split(",") if p.strip()]
    state = c.get("state") or ""
    state = state[0] if isinstance(state, list) and state else state
    if state == "International":
        return ", ".join(parts[-2:]) if len(parts) >= 2 else "outside the US"
    # Drop a trailing country and "GA 30518"-style state+ZIP parts (2026-11-07 live: "GA 30518, Georgia").
    while parts and re.fullmatch(r"(?i)usa|united states(?: of america)?|[A-Z]{2}\s*\d{5}(?:-\d{4})?|\d{5}", parts[-1]):
        parts = parts[:-1]
    city = parts[-1] if len(parts) >= 2 else ""
    return ", ".join(x for x in (city, state) if x) or "Tulle"


def _price_or_none(token, vid, full):
    try:
        return xano.venue_pricing(token, vid, full)
    except Exception:
        return None


OTHER_VENDOR_CATS = ("Photography", "Entertainment", "Flowers", "Food and Beverage", "Beauty", "Wedding Planner")
VENDOR_KIND = {"Photography": "photographer", "Entertainment": "entertainer", "Flowers": "florist",
               "Food and Beverage": "caterer", "Beauty": "hair and makeup artist", "Wedding Planner": "wedding planner"}


def _any_vendor_search(token, cats):
    """search(term) over several vendor types at once (2026-11-07): each category's name search in parallel."""
    def search(term):
        with ThreadPoolExecutor(max_workers=len(cats)) as ex:
            got = list(ex.map(lambda c: xano.name_search(term, token, category=c), cats))
        return [r for rows in got for r in rows]
    return search


def _nf_vendor(q, cap=True):
    """REC_LOOKUP_NAME_FIXES: the searches of the vendor types (x6 each) get no split / typo rounds and 3 spelling searches
    (not 8): the venue lookup does the name work once. Flag off: q itself."""
    return (dict(q, nf_no_rounds=True, **({"typo_cap": 3} if cap else {}))) if q.get("namefix") else q


def _find_and_price(q, token, full, prefer=()):
    """lookup.find, then the pricing panel of the match in parallel - all while the question is being gated.
    Only a FOUND venue is priced: a "which one did you mean?" list shows names and places, and its pricing was
    the whole cost of that answer (measured 2026-11-02: 7.0 s with two matches vs 0.2 s for a miss). The tap on a
    name comes back as a found lookup and is priced then."""
    hint = q.get("category") or ""
    res = None
    if q.get("namefix"):
        q = dict(q, nf_t0=time.time())     # REC_LOOKUP_NAME_FIXES: one time budget for every search of this lookup
    if hint and hint != "Venue":      # "Bloom florist", "Jane Doe Photography": that type only
        res = lookup.resolve(q, lookup.find(_nf_vendor(q, False), _any_vendor_search(token, (hint,)), spell=False), prefer)
        if q.get("v3") and res["status"] == "not_found":
            # "Music Hall", "Edgemont Caterers" may be a venue, or another type: only a name that holds every word they typed
            other = lookup.certain(q, lookup.resolve(q, lookup.find(q, lambda term: xano.name_search(term, token)), prefer))
            if other["status"] in ("found", "best") and lookup.holds_all(q, other["matches"][0]):
                res = other
        if q.get("namefix") and res["status"] == "not_found":
            # REC_LOOKUP_NAME_FIXES: "Le Force DJ", "flower fields st James": the vendor word may be part of a venue's name
            retry = dict(q, category="", dym=False)
            raw = lookup.find(retry, lambda term: xano.name_search(term, token), spell=False)
            vres = lookup.name_fix(q, dict(raw, status="not_found", matches=[]), vendor_retry=True)
            if vres["status"] in ("found", "dym"):
                res = lookup.resolve(q, vres, prefer) if vres["status"] == "found" else vres
        res.pop("pool", None)
    else:
        res = lookup.certain(q, lookup.resolve(q, lookup.find(q, lambda term: xano.name_search(term, token)), prefer))
        if q.get("namefix"):
            res = lookup.name_fix(q, res)
        venue_res = res
        asked = lookup.did_you_mean(q, venue_res, prefer) if q.get("v3") and res["status"] == "not_found" else None
        if asked and asked["status"] == "dym" and not lookup.destination_in(q["name"]):
            # v3: there is a venue to ask about. A vendor of another type only beats it when the name as typed finds it (one
            # search per type, not up to 100).
            other = lookup.resolve(q, lookup.find(_nf_vendor(q), _any_vendor_search(token, OTHER_VENDOR_CATS), quick=True), prefer)
            if other["status"] == "found" and lookup.holds_all(q, other["matches"][0]):
                res = other
        elif res["status"] == "not_found" and not lookup.destination_in(q["name"]) and not q.get("nf_question"):
            # (a question-phrased ask the venue search missed goes straight to the model: no 6 x 13 vendor searches first)
            # Not a venue we have: maybe a photographer, florist, caterer ... by name (one more parallel round).
            other = lookup.resolve(q, lookup.find(_nf_vendor(q), _any_vendor_search(token, OTHER_VENDOR_CATS), spell=False), prefer)
            if other["status"] != "not_found" and not (       # REC_GAP_KIND_GUARD: "sapphire estate" is not "Sapphire Orchestra"
                    config.GAP_KIND_GUARD and other.get("matches") and gap_fixes.venue_word_mismatch(q, other["matches"][0])):
                res = other
        if q.get("dym"):
            # REC_DID_YOU_MEAN (2026-11-18): still not found -> a close venue that holds their words ("Did you mean");
            # found / best but outside the place they named or their wedding state -> the one inside it, or say where.
            if res["status"] == "not_found" and not lookup.destination_in(q["name"]):
                res = lookup.did_you_mean(q, venue_res, prefer)
            elif res is venue_res:
                res = lookup.place_fix(q, res, prefer)
            res.pop("pool", None)
    res["vendor_kind"] = (res.get("matches") or [{}])[0].get("category") or "Venue"
    if res["vendor_kind"] != "Venue":
        return res                    # listings: no venue pricing panel to fetch
    ids = ([m["vendor_id"] for m in res["matches"][:1]] if res["status"] in ("found", "best", "elsewhere") else
           [m["vendor_id"] for m in res["matches"][:3]] if res["status"] == "choices" and full else [])
    if ids:
        with ThreadPoolExecutor(max_workers=len(ids)) as ex:
            res["pricing"] = dict(zip(ids, ex.map(lambda v: _price_or_none(token, v, full), ids)))
    return res


import contextvars as _contextvars
# REC_STATED_GUESTS: the guest count the chat already carries (its latest search), for a named-venue lookup in that chat.
_CHAT_GUESTS = _contextvars.ContextVar("chat_guests", default=0)


def _lookup_card(c, p, full, guests, budget, reason=""):
    """The same card a search builds: the PI panel's rental + (FULL) all-in estimate; LIGHT/FREE: no figures."""
    c = {k: v for k, v in c.items() if k not in ("google_name", "lat", "lng")}
    c = agent._with_rental(c, p, guests, budget)
    if not full:
        c = agent._light_card(c)
    return dict(c, reason=reason), p


def _similar_near(token, q, user, slog, exclude=(), use_profile=True, guests=0):
    """Up to LOOKUP_SIMILAR real venues in the area the couple named (or their profile state): one fast search.
    ([], '') when the area is unknown or the search fails - the honest "we don't have it" still stands.
    guests (2026-11-07): only venues that seat the couple's guest count - the planner log showed the same three
    most-clicked names for every miss in a state ("Allied Arts Guild, Alila Marea, Aliso Viejo"), whatever the size."""
    loc = q.get("location") or q.get("alt_location") or ""
    state = lookup.state_of(loc) if loc else ""
    venues, where = [], ""
    try:
        if loc and not state:
            near = xano.geocode_city(loc)
            if near:
                venues = xano.venues_near(near[0], near[1], 25)["venues"]
                where = "near " + near[2]
        if not venues:
            # use_profile=False (a venue we don't have, no area named): their profile state is a guess - live test
            # 2026-10-26, "Il Sereno on Lake Como" got "3 venues we do have in Alabama".
            states = [state] if state else (agent._states_of(xano.profile_of(user))[:1] if use_profile else [])
            if states:
                kw = {"guests": int(guests)} if guests else {}
                venues = xano.search_venues(token, states=states, page_size=LOOKUP_SIMILAR + 3,
                                            search_log=slog, **kw)["venues"]
                where = "in " + ("international destinations" if states == ["International"] else states[0])
    except Exception:
        return [], ""
    out = [v for v in venues if v.get("vendor_id") and v["vendor_id"] not in set(exclude)][:LOOKUP_SIMILAR]
    return out, (where if out else "")


def _vendor_lookup_card(m):
    """A non-venue vendor found by name (2026-11-07): the listing card, no venue fields, no price."""
    keep = ("vendor_id", "vendor_idx", "name", "state", "address", "image", "description", "category", "at_a_glance")
    return dict({k: m.get(k) for k in keep if m.get(k) not in (None, "")}, reason="The vendor you asked about")


def _display_name(name):
    return name if any(ch.isupper() for ch in name) else " ".join(w.capitalize() for w in name.split())


def _state1(st):
    return st[0] if isinstance(st, list) and st else st


def _compare_ask(user, text, history=(), chat_id=0):
    """REC_COMPARE_ASK (owner 2026-11-27): "compare venues", "Compare my saved venues"... typed or tapped as a chip ->
    ask which venues, with a picker of their saved venues and this chat's venues; its Compare button runs compare_picked
    (the side by side). No model, no question used (like /rec/tool). None = not that request (or the switch is off)."""
    if len(value.page().get("compare_ids") or []) >= 2:     # compare is open: the venues are known
        return None
    if config.KILL_SWITCH or free_trial.current(user) or not compare.ask_on(user) or not compare.is_ask(text):
        return None
    t0 = time.time()
    access, paid = xano.has_paid_access(user), xano.beta_member(user)
    w = compare.picker(xano, user, compare.chat_cards(history))
    if not access:
        w = free_mode.widget(w)
    text_out = compare.picker_text(w)
    base = {"user_id": user["id"], "kind": "tool_compare_ask", "chat_id": int(chat_id or 0), "model": "none",
            "tier": "paid" if paid else "free", "counted_as_free": False, "input_tokens": 0, "cache_read_tokens": 0,
            "cache_write_tokens": 0, "output_tokens": 0, "tool_calls": 0, "cost_usd": 0}
    _submit_usage(dict(base, status="ok", latency_ms=int((time.time() - t0) * 1000)))
    _POOL.submit(xano.mp_track, user["id"], "rec_compare_ask", {"options": len(w["venues"]), "enough": w["enough"],
                                                                "has_access": access, "chat_id": int(chat_id or 0)})
    return {"text": text_out, "cards": [], "chips": compare.picker_chips(w), "more_cards": [], "search_filters": {},
            "notes_saved": [], "widgets": [w], "dropped_unverified_ids": [], "paid": paid, "has_access": access,
            "price_locked": not access, "compare_ask": True}


def _lookup_fast(token, user, text, last_assistant="", chat_id=0, tracker=None, repeat=False, fit_chip=False,
                 chat_states=(), history=()):
    """The fast answer for "look up <venue>", or None (not a lookup, or unsure -> the model answers as before).
    chat_states (REC_DID_YOU_MEAN): the states of the chat's latest search - "Central park" during a New York chat."""
    if value.applies_free(user, free_trial.current(user)) and value.takes(token, user, text, history):
        return None          # REC_FREE_VALUE: a free question is written by value.free_run, never a bare name card
    if value.page().get("surface") == "venue" and value.page().get("vendor_id") and not free_trial.current(user) \
            and not value.find_named(token, text, states=value.states_of(user), on_page=True):
        return None          # REC_PAGE_SURFACE: on a venue page, only another venue named in full is looked up
    if config.DEAD_END_FIXES:
        out = _source_fast(token, user, text, chat_id, tracker, history)    # "show me the actual pdf" (no model)
        if out is not None:
            return out
        if dead_ends.classify(text) or dead_ends.is_source_request(text):
            return None      # "nevermind", "start over", "exclude New York City": never a venue name; the model reads it
    if not config.NAME_LOOKUP:
        return None
    nf_question = False
    if config.CORE_V2 and (core_v2.not_a_name(text) or core_v2b.format_request(text) or dead_ends.classify(text)):
        if not (config.LOOKUP_NAME_FIXES and core_v2.name_question_ok(text) and not core_v2b.format_request(text)):
            return None      # REC_CORE_V2: a constraint, a question or "<vendor> in <place>" is never a venue name
        nf_question = True   # REC_LOOKUP_NAME_FIXES: "how much is X": the lookup tries it first, the model answers a miss
    q = lookup.detect(text, last_assistant, v2=config.NAME_MATCH_V2, guard=config.LOOKUP_GUARD,
                      dym=config.DID_YOU_MEAN, v3=config.LOOKUP_V3, edits=config.LOOKUP_EDITS, strict=config.DYM_STRICT,
                      namefix=config.LOOKUP_NAME_FIXES)
    if not q:
        return None
    if nf_question:
        if q.get("category") or not core_v2.name_span_ok(q.get("name")) or lookup.area_request(text):
            return None      # "how much is a photographer in Texas", "do you have venues in Austin": a question, not a name
        q["nf_question"] = True
        if q.get("soft") not in ("edit", "exact"):
            q["soft"] = "place"      # a miss (not_found) is never answered here: the model reads it
    if config.GAP_KIND_GUARD and gap_fixes.category_only(q):
        return None          # REC_GAP_KIND_GUARD: "videographer in philadelphia" is a search, not a vendor named "videographer"
    if config.LOOKUP_OWN_NAME_PLACE:
        q["own_name"] = True     # place_fix: a place word that is part of the venue's own name is not a place
    if config.LOOKUP_NAME_FIXES:
        lookup.apply_name_fixes(q)   # REC_LOOKUP_NAME_FIXES: lookup.py rules 1-5 (see the block at the end of lookup.py)
    if config.ANSWER_NAMED:
        q["keep_exact"] = True
    t0 = time.time()
    # FULL detail, exactly as agent.run's detail="full". A trial question follows the plan only: with
    # REC_BETA_AUDIENCE=paid, beta_member is true for a 1-week plan too, which has no Price Report.
    full = _trial_report(user) if free_trial.current(user) else xano.beta_member(user)
    try:
        prefer = agent._states_of(xano.profile_of(user))     # their wedding state breaks a "which one?" tie
    except Exception:
        prefer = []
    if config.DID_YOU_MEAN and chat_states:
        prefer = list(dict.fromkeys([s for s in chat_states if s] + list(prefer)))
    f_find = _POOL.submit(_find_and_price, q, token, full, prefer)  # runs while the question is gated
    paid, access, rows, feedback_given, counted_free, base = _gate(   # raises when blocked
        "refine", user, chat_id, lookup_free=config.LOOKUP_NO_LIMIT)
    base.pop("_soft_block", None)   # REC_LOOKUP_NO_LIMIT: a limit we let this lookup past (None = no limit hit)
    if tracker and tracker.cancelled():
        _log_stopped(base, "lookup", user, paid, access)
        return _stopped("refine", paid, access, rows, feedback_given)
    after_q = bool(q.get("after_question"))
    try:
        # A reply to our own question gets a short wait: when it is not a venue name the model must not be delayed.
        res = f_find.result(timeout=LOOKUP_AFTER_QUESTION_TIMEOUT_S if after_q else (
            LOOKUP_QUESTION_TIMEOUT_S if q.get("nf_question") else LOOKUP_TIMEOUT_S))
    except Exception as e:   # Xano down / slow: never say "we don't have it" because of our own failure
        print("lookup fell back to the model:", repr(e)[:200])
        return None
    if config.ANSWER_NAMED:
        res = named_venue.apply(q, text, res, xano.geocode_city, home=prefer)
        if res is None:
            return None      # a wish, a town or a request, not a venue's name: the model reads it
        if res.get("said_state") and not (q.get("location") or q.get("alt_location")):
            q["location"] = res["said_state"]      # similar venues and the request note use the state they typed
        if res.get("matches") and (res.get("vendor_kind") or "Venue") == "Venue" and res["status"] in (
                "found", "best", "elsewhere"):
            vid = res["matches"][0]["vendor_id"]
            if vid not in (res.get("pricing") or {}):     # the check moved another venue to the front
                res["pricing"] = dict(res.get("pricing") or {}, **{vid: _price_or_none(token, vid, full)})
    status = res["status"]
    if config.budget_share_on() and status not in ("found", "best", "elsewhere") and (
            budget_share.type_models(text) or budget_share.type_models(q.get("name"))):
        return None          # "semi-inclusive ithaca": a venue TYPE in the phrase and no confident venue match - the model filters on
        #                      the type (pricing_models); never "We don't have X yet", never a missing-venue log
    if status == "unsure":
        return None          # "aspen", "North": several equal venues for one bare word - the model reads it
    if status in ("found", "best") and full and full_answers.on_for(user) and not free_trial.current(user) and full_answers.DETAIL.search(text):
        return None          # REC_FULL_ANSWERS: "tell me about <venue we hold>" gets the written answer, not the name card
    if q.get("nf_question") and status not in ("found", "best", "elsewhere", "choices", "dym"):
        return None          # REC_LOOKUP_NAME_FIXES: a question the lookup could not place goes to the model, as before
    if status == "not_found" and not q["cue"] and q["words"] == 1:
        return None          # one bare word we can't place: let the model read it
    if config.DEAD_END_FIXES and status == "not_found" and dead_ends.not_a_name(text, q):
        return None          # REC_DEAD_END_FIXES: a miss that is not a venue name: no canned reply, no add request
    if not lookup.soft_ok(q, res):
        return None          # REC_LOOKUP_V3: an edit or a sentence - never "We don't have Remove dj yet"
    if after_q and status not in ("found", "best", "choices", "elsewhere") and not lookup.destination_in(
            "%s %s" % (q["name"], q.get("location") or q.get("alt_location") or "")):
        return None          # a reply to our question that is not a venue we have: the model reads it as before
        # (a destination name - "Rosewood Bermuda" - keeps the honest coverage line even mid-chat, 2026-11-02)
    profile = xano.profile_of(user)
    try:
        guests = int(profile.get("Wedding_Guest_Count") or 0)
    except (TypeError, ValueError):
        guests = 0
    if config.STATED_GUESTS:    # the count in this message, else the chat's carried one, prices the card and its label
        guests = agent.stated_guest_count(text) or _CHAT_GUESTS.get() or guests
    try:
        budget = int(profile.get("Wedding_Budget") or 0)
    except (TypeError, ValueError):
        budget = 0
    slog = railway_search.SearchLog(railway_search.arm(user.get("id")))
    saved = xano.saved_vendor_ids(user)
    name = _display_name(q["name"])
    venue_request, filters = None, {}
    vkind = res.get("vendor_kind") or "Venue"
    if vkind != "Venue" and status in ("found", "best", "choices"):
        cards = [_vendor_lookup_card(m) for m in res["matches"][:3]]
        kind = VENDOR_KIND.get(vkind, "vendor")
        if status == "choices" and len(cards) > 1:
            text_out = ("We have %d %ss that match “%s”: %s. Each card opens its page on Tulle."
                        % (len(cards), kind, name, ", ".join("%s (%s)" % (c.get("name"), _place_label(c)) for c in cards)))
            chips = []
        else:
            c0 = cards[0]
            text_out = "Here's %s, a %s in %s. Open its page on the card for what they offer%s." % (
                c0.get("name"), kind, _place_label(c0),
                " and their packages" if vkind in ("Photography", "Entertainment") else "")
            chips = []
            if status == "best" and len(cards) > 1:
                text_out += " %s %s." % (ALSO_HAVE, " and ".join("%s (%s)" % (c.get("name"), _place_label(c))
                                                                 for c in cards[1:]))
                chips = [c.get("name") for c in cards[1:]]
            cards = cards[:1] if status == "found" else cards
        if cards and cards[0].get("state"):
            filters = {"states": [_state1(cards[0]["state"])]}
    elif status == "dym":
        # REC_DID_YOU_MEAN (2026-11-18): we have a venue that holds the couple's words, under another spelling or a
        # longer name ("Skylands manor" -> The Skylands Manor at the NJ State Botanical Garden). Asked, not assumed.
        cards = [_lookup_card(m, None, full, guests, budget, "Is this the one you meant?")[0] for m in res["matches"]]
        opts = ["%s (%s)" % (c.get("name"), _place_label(c)) for c in cards]
        text_out = ("We don't have “%s” under that name - did you mean %s? Tap it below for its card and pricing PDF."
                    % (name, opts[0] if len(opts) == 1 else ", ".join(opts[:-1]) + " or " + opts[-1]))
        if q.get("namefix") and res.get("near_miss"):      # a misspelling of a venue we have: lead with the question, not the "no"
            text_out = ("Did you mean %s? Tap it below for its card and pricing PDF."
                        % (opts[0] if len(opts) == 1 else ", ".join(opts[:-1]) + " or " + opts[-1]))
        chips = [c.get("name") for c in cards if c.get("name")]
        if cards and cards[0].get("state"):
            filters = {"states": [_state1(cards[0]["state"])]}
    elif status in ("found", "best", "elsewhere"):
        m = res["matches"][0]
        p = (res.get("pricing") or {}).get(m["vendor_id"])
        label = "The venue you asked about"
        if config.ANSWER_NAMED and res.get("wrong_place"):     # never "the one you asked about" under another state
            label = "In %s, not %s" % (named_venue._state(m), lookup.state_of(res.get("elsewhere_of") or "")
                                       or res.get("elsewhere_of"))
        card, p = _lookup_card(m, p, full, guests, budget, label)
        cards = [card]
        vn = card.get("name")
        text_out = "Here's %s in %s." % (vn, _place_label(card))
        if status == "elsewhere":
            # REC_DID_YOU_MEAN: the only match is outside the place they named / their wedding state - say so.
            where = res.get("elsewhere_of") or ""
            where = where if "," in where else (lookup.state_of(where) or where)
            if q.get("namefix") and (res.get("wrong_place") or res.get("typed_place")) and not lookup.real_place(where, vn):
                venue_request = None      # REC_LOOKUP_NAME_FIXES: the "place" is a spelling of the venue's own name: no "not <place>"
            elif res.get("wrong_place") or (q.get("namefix") and res.get("typed_place")):
                # REC_LOOKUP_NAME_FIXES: say plainly where the venue is, before anything else (a skim must not read it as theirs)
                text_out = "%s is in %s, not %s." % (vn, _place_label(card), where)
                others = [o for o in res["matches"][1:3] if o.get("name")]
                if others:
                    text_out += " We also have %s." % " and ".join("%s (%s)" % (o["name"], _place_label(o)) for o in others)
                if res.get("similar_here"):
                    text_out += " Similar names in %s: %s." % (where, ", ".join(
                        "%s (%s)" % (o["name"], _place_label(o)) for o in res["similar_here"] if o.get("name")))
                venue_request = {"name": name, "location": q.get("location") or q.get("alt_location") or ""}
                _POOL.submit(_venue_request_log, user, name, venue_request["location"], text, chat_id, [vn])
            elif res.get("typed_place"):
                text_out += " We don't have one in %s - this is the %s we have." % (where, vn)
                venue_request = {"name": name, "location": q.get("location") or q.get("alt_location") or ""}
                _POOL.submit(_venue_request_log, user, name, venue_request["location"], text, chat_id, [vn])
            else:
                text_out += " It's outside %s, where you're planning - tell me if you meant a different one." % where
        if full and card.get("estimate_label"):
            text_out += " %s." % card["estimate_label"]
            if config.budget_share_on() and card.get("food_minimum_note"):
                text_out += " %s" % card["food_minimum_note"]
        verdict = (p or {}).get("verdict") or ""
        if verdict and (full or (access and not agent._DIGITS.search(verdict))):
            text_out += " " + verdict.rstrip(".") + "."
        text_out += " Open its pricing PDF on the card for everything the venue sent couples."
        chips = ["Similar venues near %s" % vn,
                 ("Cost breakdown for %s" % vn) if full else ("Is %s a good fit for us?" % vn)]
        if fit_chip:
            # 11-14 context-first test, 'context' arm: lookup-only chats end after 1.1 messages and 15% open a PDF;
            # a lookup + a follow-up question opened one 66% of the time (planner log 11-03..11-14, correlation). So the
            # first chip is a concrete fit question in the couple's own terms. Never a dollar figure; free couples get
            # no "budget" either (free_mode.chips drops any money chip, and the free answer can't talk price).
            free = _detail(paid, access) == "free"
            if guests > 0:
                fit = ("Does %s fit our %d guests?" if free else "Does %s fit our %d guests and budget?") % (vn, guests)
            elif budget > 0 and not free:
                fit = "Does %s fit our budget?" % vn
            else:
                fit = "Is %s a good fit for us?" % vn
            chips = [fit] + [c for c in chips if c != fit and c != "Is %s a good fit for us?" % vn]
        if saved and card.get("vendor_id") not in saved:
            chips.append("Compare %s with my saved venues" % vn)
        if status == "best":
            # The other close matches, by name (a tap looks that one up - see ALSO_HAVE in _refine_in_chat).
            others = [o for o in res["matches"][1:3] if o.get("name")]
            if others:
                text_out += " %s %s." % (ALSO_HAVE, " and ".join(
                    "%s (%s)" % (o["name"], _place_label(o)) for o in others))
                labels = [o["name"] for o in others]
                chips = [o["name"] if labels.count(o["name"]) == 1 and o["name"] != vn
                         else "%s, %s" % (o["name"], _place_label(o)) for o in others]
        if config.CORE_V2:      # 12-12: the reply ends with the question its chips answer
            text_out, chips = core_v2c.lookup_close(text_out, chips, ALSO_HAVE in text_out)
            text_out = core_v2c.shape_paragraphs(text_out, core_v2c.WIDTH.get())      # same paragraph rule as a model answer
        if card.get("state"):
            filters = {"states": [_state1(card["state"])]}
    elif status == "choices":
        cards = [_lookup_card(m, (res.get("pricing") or {}).get(m["vendor_id"]), full, guests, budget)[0]
                 for m in res["matches"]]
        # 2026-11-07 (owner): an answer, not "which one did you mean?" - after that question 0 of 22 couples tapped a
        # name and 11 left (planner log 11-03..11-06). Every match is a card with its PDF button.
        where = [_place_label(c) for c in cards]
        text_out = ("We have %d venues that match “%s”: %s. Each card has its pricing PDF."
                    % (len(cards), name, ", ".join("%s (%s)" % (c.get("name"), w) for c, w in zip(cards, where))))
        chips = []
    elif config.ANSWER_NAMED and res.get("similar_named"):
        ms = res["similar_named"]
        cards = [_lookup_card(m, None, full, guests, budget, "Similar name")[0] for m in ms]
        opts = ["%s (%s)" % (c.get("name"), _place_label(c)) for c in cards]
        state = res.get("said_state") or ""
        text_out = "We don't have %s%s in Tulle. Similar names we do have: %s." % (
            name, " in %s" % state if state else "", ", ".join(opts))
        text_out += " Is it one of these?" if state else " Is it one of these, or which town is yours in?"
        chips = [c.get("name") for c in cards if c.get("name")]
        venue_request = {"name": name, "location": q.get("location") or q.get("alt_location") or ""}
        _POOL.submit(_venue_request_log, user, name, venue_request["location"], text, chat_id, res.get("near") or [])
    else:
        loc = q.get("location") or q.get("alt_location") or ""
        # 2026-11-02 (chat 929, "Rosewood Bermuda" x2 -> "tell me the city" x2 -> the couple left): a destination gets
        # the honest coverage line, no cards; any other miss shows venues from the area named or, failing that, the
        # couple's own profile state (use_profile) instead of a question; a repeat of the same name says so.
        dest = lookup.destination_in("%s %s" % (name, loc))
        # A place the couple NAMED that we can't locate ("Aspen Highlands") is never swapped for their profile state
        # (2026-11-07 live: Ritz-Carlton Club, Aspen Highlands -> "3 venues we do have in Texas").
        hint_other = (q.get("category") or "Venue") != "Venue"   # "Bloom florist" we don't have: no venue cards
        similar, where = ([], "") if (dest or hint_other) else _similar_near(
            token, q, user, slog, use_profile=not (q.get("location") or q.get("alt_location")), guests=guests)
        cards = []
        for v in similar:
            c = agent._with_rental(dict(v), None, guests, budget)
            cards.append(dict(c if full else agent._light_card(c), reason="Similar" if config.ANSWER_NAMED else ""))
        if dest:
            text_out = ("We don't have %s - Tulle covers US venues, so there's no real pricing for a %s wedding here. "
                        "If you're also weighing a US option, tell me the area and I'll show you venues we do have there."
                        % (name, dest.title()))
        elif q.get("v3") and not q.get("cue"):      # it may not be a venue at all ("rehearsal dinner", "cash bar")
            text_out = "I couldn't find a venue called “%s”. If it's something else you're after, tell me a bit more." % name
        elif repeat:
            text_out = "We still don't have %s." % name
        else:     # owner 2026-11-23: no promise to add it - nobody is working a request list
            text_out = "We don't have %s yet." % name
        if cards and config.ANSWER_NAMED:
            text_out += " Similar venues we do have %s, each with real pricing from couples:" % where
            text_out += " %s." % ", ".join(str(c.get("name")) for c in cards)
            if not loc:
                text_out += " Which town is yours in?"
        elif cards:
            text_out += " Here are %d venues we do have %s, each with real pricing from couples." % (len(cards), where)
        elif not dest:
            text_out += (" Tell me a city or area, or a style you're after, and I'll search what we do have."
                         if repeat else " Tell me the city or area and I'll show you venues we do have there.")
        if not dest and not hint_other and not repeat:
            text_out += _miss_help(cards, guests, user, figures=_detail(paid, access) != "free")
        venue_request = {"name": name, "location": loc}
        chips = (["More venues %s" % where] if where else []) + ["Find a photographer"]
        if cards and cards[0].get("state"):
            filters = {"states": [_state1(cards[0]["state"])]}
        _POOL.submit(_venue_request_log, user, name, loc, text, chat_id, res.get("near") or [])
    result = {"text": text_out, "cards": cards, "chips": chips, "more_cards": [], "search_filters": filters,
              "notes_saved": [], "widgets": [], "dropped_unverified_ids": [],
              "lookup": {"status": status, "query": name}, "venue_request": venue_request}
    # REC_NAMED_VENUE (2026-11-25): one venue by name is the most common question; offer two near it to compare with.
    near = []
    if config.NAMED_VENUE and status == "found" and vkind == "Venue" and cards and compare.arm(user.get("id")) == "compare":
        near = compare._safe(compare.near_venues, xano, railway_search, token, cards[0], guests) or []
    if _detail(paid, access) == "free":   # price-free mode: the same price guard as a model answer (text, cards, chips)
        result = free_mode.sanitize_result(result, v2=config.CORE_V2, planning=config.COST_TOOLS_IN_CHAT)
        result.pop("price_redactions", None)
    result = free_trial.answer_filters(result)
    if free_trial.current() and free_trial.current().pdf_only:
        result = trial_prices.pdf_only(result, free_trial.current().summaries)
    if near:
        result["compare_with"] = near
    ms = int((time.time() - t0) * 1000)
    search = slog.summary()
    _submit_usage(dict(base, status="ok", counted_as_free=counted_free, model="lookup",
                                      input_tokens=0, cache_read_tokens=0, cache_write_tokens=0, output_tokens=0,
                                      tool_calls=0, cost_usd=0, latency_ms=ms, tools="lookup:" + status,
                                      categories=(res.get("vendor_kind") or "Venue").lower(), **_search_cols(search)))
    used = rows + ([{"status": "ok", "kind": "refine", "counted_as_free": True, "tools": "lookup:" + status}]
                   if counted_free else [])
    _POOL.submit(xano.mp_track, user["id"], "rec_server_request", {
        "kind": "lookup", "status": "ok", "forever": xano.has_forever(user), "beta_member": paid, "has_access": access,
        "source": "rec_service", "cost_usd": 0, "latency_s": round(ms / 1000, 2), "cards": len(result["cards"]),
        **(core_v2c.entry_props() if config.CORE_V2 else {}),
        "lookup_status": status, "lookup_queries": len(res.get("queries") or []), "lookup_scores": res.get("scores"),
        "lookup_category": res.get("vendor_kind") or "Venue",
        "price_locked": not access, "free_refines_left": guards.free_refines_left(paid, used, feedback_given),
        **_search_props(user, search), **_ww_props(user)})
    if config.VENUE_LOG:
        _POOL.submit(venue_log.record, venue_log.from_lookup(user, paid, access, chat_id, xano.SURFACE.get(), text, q, res))
    return dict(result, paid=paid, has_access=access,
                **_counters("refine", paid, rows, counted_free, feedback_given, access, row_tools="lookup:" + status,
                            spent=not config.LOOKUP_NO_LIMIT))


NO_VENUE_FOR_SOURCE = ("I can't tell which venue's pricing document you mean. Tell me the venue's name, or find it in "
                       "Discover Vendors and open its pricing PDF from its page.")


def _source_venue(token, text, history, surface):
    """(card, how) for the venue a source-document request is about: the venue named in the message, else the vendor
    page the bubble is on, else the last venue discussed (the latest assistant turn with exactly one venue card).
    (None, "ambiguous") when the last answer showed several; (None, "") when nothing resolves."""
    name = dead_ends.name_after(text)
    if name:
        q = {"name": name, "location": "", "alt_name": "", "alt_location": "", "cue": True, "words": len(name.split()),
             "after_question": False, "category": ""}
        try:
            res = lookup.certain(q, lookup.resolve(q, lookup.find(q, lambda term: xano.name_search(term, token), spell=False)))
        except Exception as e:
            print("source request name lookup failed:", repr(e)[:200])
            res = {"status": "not_found", "matches": []}
        if res.get("status") in ("found", "best") and res.get("matches"):
            return res["matches"][0], "named"
        # a name was typed but not found: say so rather than silently use another venue
        return None, "named_missing"
    ref = dead_ends.page_vendor_ref(surface) if (surface or "").startswith("bubble:") else None
    if ref:
        try:
            card = xano.vendor_card_by_idx(ref[1]) if ref[0] == "idx" else xano.cached_vendor_card(ref[1])
        except Exception:
            card = None
        if card and card.get("vendor_id"):
            return card, "page"
    last = next((t for t in reversed(history or []) if t.get("role") == "assistant" and t.get("cards")), None)
    if last:
        c = dead_ends.single_card_vendor(last.get("cards"))
        if c:
            return c, "last"
        return None, "ambiguous"
    return None, ""


def _source_fast(token, user, text, chat_id=0, tracker=None, history=()):
    """REC_DEAD_END_FIXES, 1: the couple asks for the SOURCE document, not a summary ("the source pdf and not ai summary").
    The reply leads with the venue's card, which carries the existing "Open pricing PDF" control (POST /rec/pdf does the
    plan / free-view accounting, so a free couple spends a free view exactly as on the vendor page). No model, no figure
    in the text; a free couple's card goes through free_mode like every lookup card. None = not that request."""
    if config.KILL_SWITCH or not dead_ends.is_source_request(text):
        return None
    t0 = time.time()
    surface = xano.SURFACE.get() or ""
    card, how = _source_venue(token, text, history, surface)
    pdf_ok = None
    if card:
        try:
            pdf_ok = bool(xano.primary_pdf(xano.pdf_rows(token, card.get("vendor_id"))))
        except Exception as e:     # cannot tell: never say "no PDF" because of our own failure - the model answers as before
            print("source request pdf check failed:", repr(e)[:200])
            return None
    paid, access, rows, feedback_given, counted_free, base = _gate("refine", user, chat_id, lookup_free=config.LOOKUP_NO_LIMIT)
    base.pop("_soft_block", None)
    if tracker and tracker.cancelled():
        _log_stopped(base, "source", user, paid, access)
        return _stopped("refine", paid, access, rows, feedback_given)
    cards, chips = [], []
    if card and pdf_ok:
        full = _trial_report(user) if free_trial.current(user) else xano.beta_member(user)
        cards = [_lookup_card(card, None, full, 0, 0, "The pricing document the venue sent couples")[0]]
        text_out = ("Here is %s. Open its pricing PDF on the card to read the document itself, not a summary."
                    % (card.get("name") or "the venue"))
        status = "source"
    elif card:
        text_out = ("We don't have a pricing PDF on file for %s. Tell me what you want to check and I'll answer from what "
                    "we do hold, or find another venue in Discover Vendors." % (card.get("name") or "that venue"))
        status = "source_no_pdf"
    elif how == "named_missing":
        text_out = ("I couldn't find that venue, so I have no pricing document to show. Check the name, or find it in "
                    "Discover Vendors and open its pricing PDF from its page.")
        status = "source_no_venue"
    elif how == "ambiguous":
        text_out = ("I showed several venues, so I can't tell which pricing document you want. Tell me the venue's name "
                    "and I'll put its card, with the pricing PDF, first.")
        status = "source_no_venue"
    else:
        text_out = NO_VENUE_FOR_SOURCE
        status = "source_no_venue"
    result = {"text": text_out, "cards": cards, "chips": chips, "more_cards": [], "search_filters": {},
              "notes_saved": [], "widgets": [], "dropped_unverified_ids": [],
              "lookup": {"status": status, "query": (card or {}).get("name") or ""}, "venue_request": None}
    if _detail(paid, access) == "free":
        result = free_mode.sanitize_result(result)
        result.pop("price_redactions", None)
    if free_trial.current() and free_trial.current().pdf_only:
        result = trial_prices.pdf_only(result, free_trial.current().summaries)
    ms = int((time.time() - t0) * 1000)
    _submit_usage(dict(base, status="ok", counted_as_free=counted_free, model="lookup",
                       input_tokens=0, cache_read_tokens=0, cache_write_tokens=0, output_tokens=0,
                       tool_calls=0, cost_usd=0, latency_ms=ms, tools="lookup:" + status, categories="venue"))
    used = rows + ([{"status": "ok", "kind": "refine", "counted_as_free": True, "tools": "lookup:" + status}]
                   if counted_free else [])
    _POOL.submit(xano.mp_track, user["id"], "rec_server_request", {
        "kind": "lookup", "status": "ok", "forever": xano.has_forever(user), "beta_member": paid, "has_access": access,
        "source": "rec_service", "cost_usd": 0, "latency_s": round(ms / 1000, 2), "cards": len(result["cards"]),
        "lookup_status": status, "price_locked": not access,
        "free_refines_left": guards.free_refines_left(paid, used, feedback_given), **_ww_props(user)})
    return dict(result, paid=paid, has_access=access,
                **_counters("refine", paid, rows, counted_free, feedback_given, access, row_tools="lookup:" + status,
                            spent=not config.LOOKUP_NO_LIMIT))


def _venue_request_log(user, name, location, question, chat_id, near):
    """The missing-venue list for the data team: Mixpanel rec_venue_request (queryable) + a Slack notice."""
    if config.budget_share_on() and (lookup.venue_type_only(name) or lookup.venue_type_only(question)):
        return      # "semi-inclusive" is a kind of venue (Venue_Offering), never a missing venue
    try:
        xano.mp_track(user["id"], "rec_venue_request", {"venue_name": name, "location": location,
                                                        "question": (question or "")[:300], "chat_id": chat_id,
                                                        "closest": list(near)[:3], "source": "rec_service"})
        # REC_VENUE_LOG on (2026-11-18): 16 of 68 notices in 14 days were not venues ("is that inclusive?", "Pricing")
        # - only 2+ name-like words that are not a question / complaint reach the channel (lookup.slack_worthy).
        if config.VENUE_REQUEST_SLACK and (not config.VENUE_LOG or lookup.slack_worthy(name, question)):
            notify.venue_request(user, name, location, question, xano.plan_label(user), chat_id, near)
    except Exception as e:
        print("venue request log failed:", repr(e)[:200])


def _opening_title(user):
    """'Venue picks · Arizona, 80 guests' so a list of opening-only chats is tellable apart."""
    p = xano.profile_of(user)
    loc = p.get("Wedding_Location_Updated") or []
    loc = [loc] if isinstance(loc, str) else loc
    states = [x.strip() for l in loc if l for x in str(l).split(",") if x.strip()]   # some rows comma-pack states
    bits = [", ".join(states[:2]) + (" +%d" % (len(states) - 2) if len(states) > 2 else "")] if states else []
    if p.get("Wedding_Guest_Count"):
        bits.append("%s guests" % p["Wedding_Guest_Count"])
    return "Venue picks" + (" · " + ", ".join(b for b in bits if b) if any(bits) else "")


def _picks_title(out, user):
    """Owner 2026-11-01 ('make Your chats more descriptive'): an opening is named after what it found -
    'Scottsdale · Clayton House, The Willow, Gainey Ranch' - instead of the profile line every opening shared."""
    cards = [c for c in (out.get("cards") or []) if isinstance(c, dict) and c.get("name")]
    if not cards:
        return _opening_title(user)
    f = out.get("search_filters") or {}
    states = f.get("states") or []
    area = str(f.get("city") or (states[0] if states else "") or "").strip()
    names = []
    for c in cards[:3]:
        n = str(c["name"]).strip()
        names.append(n if len(n) <= 26 else n[:24].rstrip() + "\u2026")
    return (area + " \u00b7 " if area else "Venue picks \u00b7 ") + ", ".join(names)


_ASK_RE = re.compile(r"^\s*tell me about (.+?)(?:,? and whether it fits my wedding)?\s*[.?!]*\s*$", re.I)


def _question_title(text):
    """A typed question as a chat name: the vendor-page 'Ask Tulle' template collapses to 'About <vendor>'; anything
    else is the question itself, first letter capitalised, trailing punctuation dropped, 80 characters max."""
    t = " ".join(str(text or "").split())
    m = _ASK_RE.match(t)
    if m:
        return ("About " + m.group(1).strip())[:80]
    t = t.rstrip(" .!")
    if t:
        t = t[0].upper() + t[1:]
    return t[:80]


def _starter_chips(price_locked):
    """Fixed opening chips. REC_COST_TOOLS_IN_CHAT on (2026-10-25): "What will our wedding cost?" (the estimate cost
    tool - open to free users too) takes the venue-check slot. Off: exactly as before."""
    if config.COST_TOOLS_IN_CHAT:
        return free_mode.STARTER_CHIPS_COST_TOOLS if price_locked else STARTER_CHIPS_COST_TOOLS
    return free_mode.STARTER_CHIPS if price_locked else STARTER_CHIPS


_AREA_Q = _re.compile(r"\b(city|cities|area|areas|part of|where in|which town|near)\b", _re.I)


def _opening_chips(text, model_chips, user, price_locked):
    """Opening chips (owner 2026-10-31): the likely ANSWERS to the closing question come first, the fixed starter
    chips fill the rest. "Which city or area of Arizona?" -> "Near Phoenix", "Near Scottsdale", ... from
    profile_questions.area_options; any other closing question -> the model's own chips (the prompt makes them its
    answers). No closing question -> the starters exactly as before."""
    starters = list(_starter_chips(price_locked))
    m = _re.search(r"([^.!?\n]{6,240}\?)\s*$", text or "")
    q = m.group(1).strip() if m else ""
    answers = []
    if q and _AREA_Q.search(q):
        try:
            answers = [o["label"] for o in profile_questions.area_options(profile_questions.state_of(xano.profile_of(user)))][:4]
        except Exception:
            answers = []
    if q and not answers:
        answers = [c for c in model_chips if isinstance(c, str) and c.strip() and c not in starters][:3]
    out = answers + [c for c in starters if c not in answers]
    return out[:4] if answers else starters


def _chips_v2(out, history=()):
    """REC_CORE_V2: the model's own chips (the first answers its next-step question), de-duplicated against the chat, at most 3, never a
    generic top-up. A fast-path lookup keeps the chips it built. Free couples still go through the free-mode money guard."""
    raw = [c for c in (out.get("chips") or [])]
    ids = list(out.get("chip_ids") or []) + [("lookup" if out.get("lookup") else "model")] * len(raw)     # 12-12: the source id of each chip (telemetry)
    pairs = [(str(c).strip(), ids[i]) for i, c in enumerate(raw) if str(c or "").strip()]
    seen_ = {str(c).strip().lower() for t in history or [] if t.get("role") == "assistant" for c in t.get("chips") or []}
    if not out.get("lookup"):
        pairs = [p for p in pairs if p[0].lower() not in seen_]
    pairs = pairs[:3] if not out.get("lookup") else pairs
    if out.get("price_locked"):      # the free-mode money guard WITHOUT its generic top-up
        pairs = [p for p in pairs if (config.COST_TOOLS_IN_CHAT and free_mode._chips.free_ok(p[0])) or not free_mode._PRICE_CHIP.search(p[0])]
    out["chip_ids"] = [p[1] for p in pairs]
    return [p[0] for p in pairs]


def _next_step(out, history=()):
    """Chip post-processing after de-dupe and the free price guard (owner 2026-10-25: "make sure the chips still
    exist to push them to the next step"). Flag on: a reply with a cost widget always carries a planning or action
    chip (chips.guarantee_next_step). Always: at most one action chip, last, never the same one twice in a row
    (a no-op when the reply has no action chip, so the flag-off path is unchanged)."""
    locked = bool(out.get("price_locked"))
    chips = out.get("chips") or []
    if config.COST_TOOLS_IN_CHAT:
        chips = guarantee_next_step(chips, out.get("widgets"), history, free=locked)
    return place_action_chip(chips, history, topups=free_mode.TOPUPS if locked else CHIP_TOPUPS)


def _tracked(request_id, user, handler):
    """Run handler(tracker) with the request's progress entry (None without a request_id), and mark it done or
    stopped however the handler ends (a blocked 402/429 or a 502 reads "done": the page has its answer)."""
    tracker = progress.start(request_id, user["id"])
    state = "done"
    try:
        out = handler(tracker)
        if isinstance(out, dict) and out.get("stopped"):
            state = "stopped"
        return out
    finally:
        if tracker:
            tracker.finish(state)


@app.post("/rec/opening")
def opening(background: BackgroundTasks, body: Optional[OpeningBody] = None, authorization: str = Header(None)):
    token, user = _auth(authorization)
    _assistant_guard(user, "opening")
    return _tracked(body.request_id if body else "", user, lambda tr: _opening(token, user, background, tr))


# One chat per opening, not two (2026-11-07). The planner log 11-03..11-06 had 290 openings for 122 couples, 47 of them
# in the same minute as that couple's previous opening: the page mounts the chat element twice (the tab variable
# flips, the editor double-mounts), the second POST /rec/opening is served the SAME stored opening (opening_reuse),
# and every call created a new chat - two identical conversations in "Chats", two rows in the team's sheet. Now an
# identical opening for the same couple within RECENT_OPENING_S, in a chat nobody has written in yet, returns that
# chat. "New chat" after a real conversation still makes a new one (the old chat is marked used on its first message).
RECENT_OPENING_S = 120
_RECENT_OPENING = {}          # user_id -> (chat_id, opening text, time)
_USED_CHATS = set()           # chat ids that got a message after their opening (bounded below)
_RECENT_LOCK = threading.Lock()


def _chat_used(chat_id):
    if not chat_id:
        return
    with _RECENT_LOCK:
        _USED_CHATS.add(int(chat_id))
        if len(_USED_CHATS) > 20000:
            _USED_CHATS.clear()


def _recent_opening_chat(user_id, text, now=None):
    """The chat id to reuse for this opening, or None."""
    now = time.time() if now is None else now
    with _RECENT_LOCK:
        rec = _RECENT_OPENING.get(user_id)
        if rec and now - rec[2] <= RECENT_OPENING_S and rec[1] == text and rec[0] not in _USED_CHATS:
            return rec[0]
    return None


def _remember_opening(user_id, chat_id, text, now=None):
    with _RECENT_LOCK:
        _RECENT_OPENING[user_id] = (int(chat_id), text, time.time() if now is None else now)
        if len(_RECENT_OPENING) > 5000:
            cutoff = time.time() - RECENT_OPENING_S
            for k in [k for k, v in _RECENT_OPENING.items() if v[2] < cutoff]:
                _RECENT_OPENING.pop(k, None)


def _opening(token, user, background, tracker):
    # Create the chat only AFTER the guard allowed and the model answered - a blocked (402/429/503) or
    # failed opening must not leave an empty conversation behind. Costs ~0.3s.
    out = _run_guarded("opening", token, user, [{"role": "user", "content": OPENING_ASK}], tracker=tracker)
    if out.get("stopped"):
        return out           # no chat created, nothing saved
    if not out.get("paid") and config.OPENING_NO_FOREVER:
        # The first message never sells a plan the couple hasn't seen (2026-11-07; the prompt says so too - this is
        # the guarantee, and it also cleans openings already in the reuse store). The upgrade card is unaffected.
        out["text"] = upsell.strip_forever(out.get("text") or "")
    same = _recent_opening_chat(user["id"], out.get("text") or "")
    if same:
        out["chips"] = _opening_chips(out.get("text") or "", out.get("chips") or [], user,
                                      bool(out.get("price_locked")))
        if out.get("questions"):
            out["chips"] = [o["label"] for o in out["questions"][0]["options"]][:4]
        _open_ended(out)
        return _public(_pf(out, user), chat_id=same)   # the page's second mount: same chat, nothing stored or logged twice
    out["chips"] = _opening_chips(out.get("text") or "", out.get("chips") or [], user, bool(out.get("price_locked")))
    if out.get("questions"):
        # The first question's answers are the chips, so the current page already shows them as taps; a tap is
        # sent as the next message and _refine_in_chat saves it (the page may also render `questions` itself).
        out["chips"] = [o["label"] for o in out["questions"][0]["options"]][:4]
        background.add_task(_mark_asked, user["id"], [q["id"] for q in out["questions"]])
    _open_ended(out)
    chat = xano.create_chat(user["id"], _picks_title(out, user))
    _remember_opening(user["id"], chat["id"], out.get("text") or "")
    background.add_task(xano.add_message, chat["id"], "assistant", out["text"], _stored_cards(out), out["chips"])
    background.add_task(sheet_log.event, user, "Planner's first message", "(opened the Planner)", out.get("text"),
                        chat["id"], out.get("cards"), out.get("search_filters"), sheet_log.flag_of(out))
    return _public(_pf(out, user), chat_id=chat["id"])


# ---------------------------------------------------------------- prewarm (owner 2026-11-02, time-to-value)
# The opening is ~4.5 s of model writing (p50, 11-02), and nothing on the critical path can make that much faster. So
# generate it BEFORE the couple opens the Planner: the page calls POST /rec/prewarm at a moment when the inputs are
# final and the Planner is likely next (first: right after onboarding saves the profile). The answer goes into the
# opening reuse store; /rec/opening then serves it with no model run (or waits for it if it is still running -
# opening_reuse.INFLIGHT). The response is immediate; the work runs on its own small pool so it never delays
# logging. Cost: a normal opening's model run (~$0.03), logged as kind "prewarm" (never counted toward any
# allowance); the same gate as an opening (kill switch, spend caps), and at most PREWARM_MAX_PER_DAY runs per couple
# per ET day. A prewarm nobody opens is the cost of this; the reuse_miss logging says how often that happens.
_PREWARM_POOL = ThreadPoolExecutor(max_workers=4)
_PREWARM_RUNS = {}          # (user id, ET day) -> prewarm jobs started today
_PREWARM_LOCK = threading.Lock()


def _prewarm_claim(user_id):
    """Count one prewarm job for today; False when the couple is at the daily limit."""
    day = opening_reuse.et_day()
    key = (str(user_id), day)
    with _PREWARM_LOCK:
        for k in [k for k in _PREWARM_RUNS if k[1] != day]:
            del _PREWARM_RUNS[k]
        n = _PREWARM_RUNS.get(key, 0)
        if n >= config.PREWARM_MAX_PER_DAY:
            return False
        _PREWARM_RUNS[key] = n + 1
    return True


def _prewarm_release(user_id):
    """A job that ran no model (already stored / already running) gives its slot back."""
    key = (str(user_id), opening_reuse.et_day())
    with _PREWARM_LOCK:
        if _PREWARM_RUNS.get(key):
            _PREWARM_RUNS[key] -= 1


def _prewarm_job(token, user):
    uid = user.get("id")
    try:
        out = _run_guarded("opening", token, user, [{"role": "user", "content": OPENING_ASK}], prewarm=True)
        st = out.get("status") if isinstance(out, dict) else None
        if st in ("ready", "running"):
            _prewarm_release(uid)
        else:
            st = "stored" if opening_reuse.reusable(out) else "not_stored"
        print("prewarm user=%s -> %s" % (uid, st))
    except HTTPException as e:   # blocked by the gate (kill switch, spend cap, daily cap): nothing to do
        d = e.detail if isinstance(e.detail, dict) else {}
        print("prewarm user=%s -> blocked %s" % (uid, d.get("status") or e.status_code))
    except Exception as e:
        print("prewarm user=%s -> failed %s" % (uid, repr(e)[:200]))


@app.post("/rec/prewarm")
def prewarm(authorization: str = Header(None)):
    """Start generating this couple's opening in the background. Always answers at once:
    started | limit (PREWARM_MAX_PER_DAY reached) | off (REC_PREWARM=0 or opening reuse off). Fire and forget - the
    page never waits on it and never shows anything from it."""
    token, user = _auth(authorization)
    if not (config.PREWARM and config.OPENING_REUSE):
        return {"status": "off"}
    if not assistant_access.has_assistant(user):      # REC_ASSISTANT_FOREVER_ONLY: nothing is warmed for a refused account
        return {"status": "off"}
    if not _prewarm_claim(user["id"]):
        return {"status": "limit"}
    _PREWARM_POOL.submit(_prewarm_job, token, user)
    return {"status": "started"}


def _mark_asked(user_id, ids):
    try:
        xano.mark_questions_asked(user_id, ids)
    except Exception as e:   # a lost marker only means the question may be asked once more
        print("mark_questions_asked failed:", repr(e)[:200])


def _pending_questions(history):
    """The thin-profile questions the latest answer asked (only if it is the latest assistant turn)."""
    last = next((t for t in reversed(history or []) if t.get("role") == "assistant"), None)
    return list((last or {}).get("questions") or [])


def _save_profile_answers(user, pending, text):
    """The couple's tap or typed reply to a thin-profile question -> saved to their memory BEFORE the model runs
    (so this answer already uses it, and no later save_note write races it). Returns (answers, lines)."""
    answers = profile_questions.answers_from_reply(pending, text)
    if not answers:
        return {}, []
    try:
        added = xano.merge_preferences(user["id"], answers)
    except Exception as e:   # never fail the question over the save
        print("merge_preferences failed:", repr(e)[:200])
        return answers, []
    _POOL.submit(xano.mp_track, user["id"], "rec_profile_answer", {
        "answered": sorted(answers), "source": "rec_service"})
    return answers, [n["note"] for n in added if n.get("note")]


def _refine_in_chat(token, user, chat, text, background, tracker=None, quote=None, fit_chip=False, voice=None,
                    history=None):
    """One typed question inside a stored conversation: server-held history in, both turns saved after."""
    _chat_used(chat.get("id") if isinstance(chat, dict) else chat)
    t0 = time.time()
    if history is None:
        history = xano.get_messages(chat["id"])
    free_trial.carry_limit(history)
    value.settle(history)     # REC_PAGE_SURFACE: stale comparison ids never outrank the venue page
    pending = _pending_questions(history)
    answered, lines = _save_profile_answers(user, pending, text) if pending else ({}, [])
    last_t = next((t for t in reversed(history) if t.get("role") == "assistant"), {}) or {}
    last_a = last_t.get("text") or ""
    # A tapped chip ("Keep it all-inclusive") is never a venue name: no lookup round trip for it.
    is_chip = text.strip().lower() in {str(c).strip().lower() for c in (last_t.get("chips") or []) if c}
    if is_chip and (ALSO_HAVE in last_a or "which one did you mean" in last_a or "the one you meant" in last_a
                    or (config.DID_YOU_MEAN and "under that name - did you mean" in last_a)):
        is_chip = False      # a venue name we offered: look it up (0.5 s), not the model (8 s)
    last_u = next((t.get("text") or "" for t in reversed(history) if t.get("role") == "user"), "")
    repeat = bool(last_u) and last_u.strip().lower() == text.strip().lower()
    if config.STATED_GUESTS:    # REC_STATED_GUESTS: a lookup in a chat that already carries a guest count prices at it
        try:
            _CHAT_GUESTS.set(0 if free_mode._REFRESH_MSG.search(text) else int(_active_filters(history).get("guests") or 0))
        except (TypeError, ValueError):
            _CHAT_GUESTS.set(0)
    # "oheka castle": no model (2026-10-26). Never for an answer to our own profile question ("Near Dallas").
    out = None if (answered or quote) else _compare_ask(user, text, history, chat["id"])
    if out is None and not (answered or is_chip or quote):
        out = _lookup_fast(
        token, user, text, last_a, chat["id"], tracker, repeat=repeat, fit_chip=fit_chip,
        chat_states=(_active_filters(history).get("states") or ()) if config.DID_YOU_MEAN else (), history=history)
    if out is None:
        msgs, kw = _model_inputs(history, text, user)
        if free_trial.current(user) and not _trial_report(user):     # an older full-price chat: never re-read its figures
            msgs = [dict(m, content=free_trial.strip_bare_figures(agent._no_figures(m["content"]))) if m.get("role") == "assistant"
                    and isinstance(m.get("content"), str) else m for m in msgs]
        if quote and msgs and msgs[-1].get("role") == "user":   # model-only: the stored turn stays the short question
            msgs = msgs[:-1] + [dict(msgs[-1], content=msgs[-1]["content"] + quote_block(quote, str(quote.get("_file_name") or "")))]
        out = _run_guarded("refine", token, user, msgs, chat["id"], prior_ids=kw["prior_vendor_ids"],
                           active_filters=kw["active_filters"], tracker=tracker, history=history, saved_lines=lines,
                           waive_free=bool(answered))
    action = ("Answered a profile question" if answered else
              "Tapped a suggested reply" if is_chip else "Typed a question")
    if out.get("stopped"):
        sheet_log.event(user, action, text, "", chat["id"], flag="stopped by the couple", voice=voice)
        return dict(out, chat_id=chat["id"])   # nothing saved: not even the question (as on an error)
    if config.CORE_V2:      # no generic top-up chips: none when no real next step exists (core_v2.py)
        out["chips"] = _chips_v2(out, history)
    else:
        out["chips"] = ensure_chips(dedupe_chips(out.get("chips"), history))
        if out.get("price_locked"):
            out["chips"] = free_mode.chips(out["chips"], history, planning=config.COST_TOOLS_IN_CHAT)
        out["chips"] = _next_step(out, history)
    rest = [q for q in pending if q["id"] not in answered]
    if answered and rest:
        # They answered one of the opening's 2 questions: ask the other one now, its answers as the chips.
        out["questions"] = rest[:1]
        out["chips"] = [o["label"] for o in rest[0]["options"]][:4]
    if out.get("free_value"):
        out["chips"] = []
    _open_ended(out)
    _carry_stated_guests(out, text, history)
    if (chat.get("title") or "").startswith("Venue picks"):
        chat["title"] = _question_title(text)

    def persist():   # after the response: user turn, then assistant turn, then bump the chat
        xano.add_message(chat["id"], "user", text)
        xano.add_message(chat["id"], "assistant", out["text"], _stored_cards(out), out["chips"])
        xano.touch_chat(chat)
        sheet_log.event(user, action, text, out.get("text"), chat["id"], out.get("cards"), out.get("search_filters"),
                        sheet_log.flag_of(out), int((time.time() - t0) * 1000), voice=voice)
    background.add_task(persist)
    return _public(_pf(out, user, asked=text), chat_id=chat["id"])


RECENT_CHAT_MS = 30 * 60 * 1000


def _recent_chat(user_id):
    """The user's most recently active conversation if it was touched in the last 30 minutes, else None."""
    try:
        chats = xano.list_chats(user_id)
    except Exception:
        return None
    now_ms = int(dt.datetime.now(dt.timezone.utc).timestamp() * 1000)
    for c in chats[:1]:
        last = c.get("updated_at") or c.get("created_at") or 0
        if last and now_ms - int(last) <= RECENT_CHAT_MS:
            return xano.get_chat(user_id, c["id"])
    return None


@app.post("/rec/refine")
def refine(body: RefineBody, background: BackgroundTasks, authorization: str = Header(None)):
    _REQUEST_T0.set(time.time())
    token, user = _auth(authorization)
    try:
        with free_trial.question(user, body.message):
            return _refine_route(token, user, body, background)
    except HTTPException as e:
        if e.status_code == 402 and isinstance(e.detail, dict) and e.detail.get("status") == free_trial.REASON:
            sheet_log.event(user, "Typed a question", body.message or "", "", body.chat_id or 0,
                            flag="blocked: free questions used", voice=_voice_of(body))
        raise


def _refine_route(token, user, body, background):
    _assistant_guard(user, "refine", body.chat_id)
    full_answers.ENTRY.set(None if body.quote is not None else (body.entry or ""))   # REC_FULL_ANSWERS: typed questions only
    if config.CORE_V2:      # 12-12: chip vs typed rides on the existing rec_server_request event (core_v2c.entry_props)
        core_v2c.set_entry(body.entry, body.chip_idx, body.chip_id)
    value.set_page(user, body.surface, body.vendor_id, body.compare_ids)
    xano.USAGE_MEMO.set({} if value.fast_on(user) else None)     # REC_FAST_START: usage rows are read once per request
    if body.quote is not None and not _can_attach(user):
        raise HTTPException(403, {"status": "quote_forever_only"})   # only when REC_QUOTE_AUDIENCE=forever (11-08 rule)
    try:
        return _tracked(body.request_id, user, lambda tr: _refine(token, user, body, background, tr))
    except HTTPException as e:
        if e.status_code in (402, 429) and not free_trial.current(user):   # out of free questions / daily limit: the team sees the ask it blocked
            sheet_log.event(user, "Typed a question", body.message or "", "", body.chat_id or 0,
                            flag="blocked: %s" % ("out of free questions" if e.status_code == 402 else "daily limit"),
                            voice=_voice_of(body))
        raise


# ---------------------------------------------------------------- the vendor page's venue (REC_PAGE_VENUE, 2026-11-18)
# 6 bubble messages on vendor pages in 14 days ("Tell me about this venue and whether it fits my wedding") were answered
# "You didn't name a venue": the bubble (component 2958c5a) now sends surface=bubble:/vendors/undefined?v=<vendor_idx>.
_THIS_VENUE = re.compile(r"\bthis (?:wedding )?(?:venue|place|location|spot|property|vendor|page)\b|\bhere\b", re.I)
_THIS_ONE = re.compile(r"\b(?:this|that) one\b", re.I)    # only on a brand-new chat: mid-chat it means a card shown
_PAGE_V = re.compile(r"[?&]v=(\d+)")


def _page_venue(user, text, fresh):
    """(text naming the page's vendor, card) when the message points at "this venue / here" (or, on a fresh chat,
    "this one"), names no venue itself and the bubble's surface carries v=<vendor_idx>; else (text, None).
    Returns (text, False) when it pointed at the page but the vendor could not be read (for the venue log)."""
    if not config.PAGE_VENUE:
        return text, None
    surface = xano.SURFACE.get() or ""
    m = _PAGE_V.search(surface)
    if config.DEAD_END_FIXES and not dead_ends.page_vendor_idx(surface):
        m = None             # REC_DEAD_END_FIXES: "?v=undefined" / empty / 0 is no page venue
    pat = _THIS_VENUE if not (fresh and _THIS_ONE.search(text)) else _THIS_ONE
    if not (surface.startswith("bubble:") and m and pat.search(text)):
        return text, None
    if lookup.detect(text, v2=config.NAME_MATCH_V2):
        return text, None       # they named a venue: that one, not the page's
    try:
        card = xano.vendor_card_by_idx(m.group(1))
    except Exception:
        card = None
    if not card or not card.get("name"):
        return text, False
    # "The Beekman in New York" / "Kohl Mansion in Burlingame California": no comma, so the name lookup never splits
    # the couple's question at it (a fit question still goes to the model; "how much is it" can take the fast path).
    parts = [p.strip() for p in _place_label(card).split(",") if p.strip() and p.strip() != "Tulle"]
    place = " ".join(dict.fromkeys(parts))
    label = "%s in %s" % (card["name"], place) if place else card["name"]

    def sub(mt):
        return ("at " + label) if mt.group(0).lower() == "here" else label
    return pat.sub(sub, text, count=1), card


_ob_lock = threading.Lock()
_ob_claimed = set()   # user ids whose free question is running or answered (the usage row lands only after the answer)


def _onboarding_free(user, body):
    """The sign-up flow's question is free once: until this couple has had an answer, one at a time. A question that failed
    doesn't use it up (3 tries at most)."""
    if not (config.ONBOARDING and body.onboarding):
        return False
    uid = user["id"]
    with _ob_lock:
        if uid in _ob_claimed:
            return False
        _ob_claimed.add(uid)
    try:
        rows = [r for r in xano.user_usage(uid) if (r.get("kind") or "refine") == "refine"]
        free = len(rows) < 3 and all(r.get("status") == "error" for r in rows)
    except Exception:
        free = False
    if not free:
        _ob_release(uid)
    return free


def _ob_release(uid):
    with _ob_lock:
        _ob_claimed.discard(uid)


def _refine(token, user, body, background, tracker):
    if body.ww is not None and body.quote is None and not free_trial.current(user) and whole_wedding.assigned(user.get("id")):   # flag off -> never assigned
        out = _ww_refine(token, user, body, background, tracker)
        if out is not None:
            return out
    if config.PAGE_VENUE and body.message and body.quote is None:
        typed = (body.message or "").strip()[:2000]
        new, card = _page_venue(user, typed, fresh=not body.chat_id and len(body.messages or []) <= 1)
        if card is not None:
            if config.VENUE_LOG:
                paid_, access_ = xano.beta_member(user), xano.has_paid_access(user)
                _POOL.submit(venue_log.record, venue_log.from_vendor_page(
                    user, paid_, access_, body.chat_id or 0, xano.SURFACE.get(), typed, card or None))
            if card:
                msgs = list(body.messages or [])
                if msgs and msgs[-1].role == "user" and msgs[-1].content.strip() == typed:
                    msgs[-1] = Turn(role="user", content=new)
                body = body.model_copy(update={"message": new, "messages": msgs})
    if body.chat_id:
        # the history is read beside the ownership check, and used only if that check passes
        f_history = _read(xano.get_messages, body.chat_id)
        chat = xano.get_chat(user["id"], body.chat_id)
        if not chat:
            raise HTTPException(404, "conversation not found")
        text = (body.message or "").strip()[:2000]
        if not text:
            raise HTTPException(400, "message required")
        return _refine_in_chat(token, user, chat, text, background, tracker, quote=body.quote, fit_chip=body.ctx_arm == "context",
                               voice=_voice_of(body), history=f_history.result())
    # No chat_id (the page asks before any opening has created a conversation). Until 2026-10-12 this ran
    # statelessly and saved nothing: user 827's 3 rated questions were lost and each one started from scratch,
    # so a state named in one question was forgotten by the next. Now: continue the user's conversation from
    # the last 30 minutes if there is one, else start one - the turns are saved and the chat_id is returned.
    msgs = [{"role": t.role, "content": t.content[:2000]} for t in body.messages[-HISTORY_TURNS:]]
    text = (body.message or "").strip()[:2000]
    if text and (not msgs or msgs[-1]["role"] != "user" or msgs[-1]["content"] != text):
        msgs.append({"role": "user", "content": text})
    if not msgs or msgs[-1]["role"] != "user" or msgs[0]["role"] != "user":
        raise HTTPException(400, "messages must start and end with a user turn")
    text = msgs[-1]["content"].strip()
    # 2026-11-07 (owner screenshot): since the home screen (no automatic opening), a question typed on a fresh screen
    # arrives with no chat_id - and was attached to the chat used in the last 30 minutes, so the Planner answered
    # "the three venues above" with nothing above. The current page always sends its chat_id mid-conversation (also
    # after a reload, which resumes the chat), so no chat_id + no client-held history = a NEW conversation. Only the
    # legacy shape (prior turns in `messages`) still continues the recent chat.
    chat = _recent_chat(user["id"]) if len(body.messages or []) > 1 and not (config.ONBOARDING and body.onboarding) else None
    if chat:
        return _refine_in_chat(token, user, chat, text, background, tracker, quote=body.quote, fit_chip=body.ctx_arm == "context",
                               voice=_voice_of(body))
    # New conversation: the client's turns are the history this once. Create the chat only AFTER the guard
    # allowed and the model answered, so a blocked or failed question leaves no empty conversation behind.
    last_a = next((m["content"] for m in reversed(msgs[:-1]) if m["role"] == "assistant"), "")
    out = None if body.quote else _compare_ask(user, text)
    if out is None and not body.quote:
        out = _lookup_fast(token, user, text, last_a, 0, tracker, fit_chip=body.ctx_arm == "context")   # venue by name: no model (2026-10-26)
    if out is None:
        if body.quote:
            msgs = msgs[:-1] + [{"role": "user", "content": text + quote_block(body.quote, str(body.quote.get("_file_name") or ""))}]
        free = not free_trial.current(user) and _onboarding_free(user, body)   # a trial counts the sign-up question
        try:
            out = _run_guarded("refine", token, user, msgs, tracker=tracker, waive_free=free)
        except BaseException:
            if free:   # no answer: the free question is still theirs
                _ob_release(user["id"])
            raise
        if free and out.get("stopped"):
            _ob_release(user["id"])
    if out.get("stopped"):
        return out           # no chat created, nothing saved
    if config.CORE_V2:
        out["chips"] = _chips_v2(out, [])
    else:
        out["chips"] = ensure_chips(out.get("chips"))
        if out.get("price_locked"):
            out["chips"] = free_mode.chips(out["chips"], planning=config.COST_TOOLS_IN_CHAT)
        out["chips"] = _next_step(out)   # client-held turns carry no chips
    if out.get("free_value"):
        out["chips"] = []
    _open_ended(out)
    _carry_stated_guests(out, text, [])
    chat = xano.create_chat(user["id"], _question_title(text))
    earlier = msgs[:-1]

    def persist():   # earlier client-held turns (if any), then this question and its answer
        for t in earlier:
            xano.add_message(chat["id"], t["role"], t["content"])
        xano.add_message(chat["id"], "user", text)
        xano.add_message(chat["id"], "assistant", out["text"], _stored_cards(out), out["chips"])
        xano.touch_chat(chat)
        sheet_log.event(user, "Typed a question", text, out.get("text"), chat["id"], out.get("cards"),
                        out.get("search_filters"), sheet_log.flag_of(out), voice=_voice_of(body))
    background.add_task(persist)
    return _public(_pf(out, user, asked=text), chat_id=chat["id"])


@app.get("/rec/progress/{request_id}")
def get_progress(request_id: str, authorization: str = Header(None)):
    """Poll while an answer is being worked on (2026-10-25). Owner only: another user's id is a 404, so ids can't
    be probed. Unknown or expired (10 min after finishing) -> {"state": "unknown", "label": "", "step": 0}."""
    _, user = _auth_progress(request_id, authorization)
    p = progress.get(request_id, user["id"])
    if p is None:
        raise HTTPException(404, "not found")
    return p


@app.post("/rec/cancel/{request_id}")
def cancel_request(request_id: str, authorization: str = Header(None)):
    """Stop (2026-10-25). The request stops at its next checkpoint - see progress.py and agent.run."""
    _, user = _auth(authorization)
    if not progress.cancel(request_id, user["id"]):
        raise HTTPException(404, "not found")
    return {"ok": True}


@app.get("/rec/chats")
def chats(authorization: str = Header(None)):
    _, user = _auth(authorization)
    return {"chats": xano.list_chats(user["id"])[:30]}


@app.get("/rec/chats/{chat_id}")
def chat_detail(chat_id: int, authorization: str = Header(None)):
    _, user = _auth(authorization)
    chat = xano.get_chat(user["id"], chat_id) if free_trial.is_open(user) else None
    if not (chat and free_trial.may_read_chat(user, chat)):
        _assistant_guard(user, "chat_detail", chat_id)    # past answers carry the Assistant's prices: a refused account gets none
        chat = xano.get_chat(user["id"], chat_id)
    if not chat:
        raise HTTPException(404, "conversation not found")
    turns = xano.get_messages(chat["id"])
    if free_trial.no_prices(user):   # trial: a stored turn goes through today's price removal again
        own = free_trial.own_amounts(turns)
        turns = [free_trial.strip_amounts(t, own, skip=trial_prices._ours) if t.get("role") == "assistant" else t
                 for t in turns]
    if not xano.has_paid_access(user):   # e.g. a lapsed member's old chats: no prices once the plan ends
        turns = [dict(t, text=trial_prices.without_ours(t.get("text"))) if t.get("role") == "assistant"
                 and trial_prices.HEAD in str(t.get("text") or "") else t for t in turns]   # a 1-week summary goes whole
        turns = free_mode.sanitize_turns(turns)
        for t in turns:                  # a whole-wedding card: its PDF sentences for this reader (free views left or not)
            if any(isinstance(w, dict) and w.get("type") == whole_wedding.PROPOSAL for w in t.get("widgets") or []):
                t["widgets"] = [free_mode.proposal_wording(w, _ww_reader(user)) for w in t["widgets"]]
    elif not xano.pi_entitled(user):       # a plan without exact-price entitlement: a stored side by side is words only
        for t in turns:
            if any(isinstance(w, dict) and w.get("type") == compare.TYPE for w in t.get("widgets") or []):
                t["widgets"] = [compare.lock(dict(w, reason="member")) if isinstance(w, dict) and w.get("type") == compare.TYPE
                                else w for w in t["widgets"]]
            if any(isinstance(w, dict) and w.get("type") == photo_first.COST_TYPE for w in t.get("widgets") or []):
                t["widgets"] = [photo_first.lock_cost(w) if isinstance(w, dict) and w.get("type") == photo_first.COST_TYPE
                                else w for w in t["widgets"]]
    if xano.has_paid_access(user) and _detail(xano.beta_member(user), True) != "full":
        # A plan without full figures reopening a whole-wedding proposal made with them (2026-11-16): that card and
        # the sentences around it are re-locked. A chat with no such card is returned exactly as before.
        for t in turns:
            ws = t.get("widgets") or []
            locked = [_ww_entitled(w, "light", _ww_reader(user)) for w in ws]
            if any(a is not b for a, b in zip(ws, locked)):
                t["widgets"] = locked
                t["text"] = free_mode.sanitize_text(t.get("text") or "")[0]
    left = _more_left(turns)
    last = max((i for i, t in enumerate(turns) if t["role"] == "assistant"), default=None)
    reopened_guests = agent._clean_guests(_active_filters(turns).get("stated_guests")) if config.GUESTS_TO_TOOLS else 0
    if not photo_first.on(user):   # a row stored with the switch on, read with it off: its photo-first marks never go out
        for t in turns:
            t.pop("pf_meta", None)
    if config.PHOTO_FIRST and not photo_first.on(user):   # not asked for: today's turns
        for t in turns:
            if t.get("cards"):
                t["cards"] = photo_first.strip_cards(t["cards"])
    if photo_first.on(user):   # a reopened chat looks like a new answer: short line + card facts
        access = xano.has_paid_access(user)
        lvl = "free" if not access else _detail(xano.beta_member(user) and not free_trial.pdf_only(user), True)
        try:
            prof = xano.profile_of(user)
        except Exception:
            prof = {}
        last_f, asked = {}, None
        for t in turns:
            pm = t.pop("pf_meta", None)
            lk, vr = (pm or {}).get("lookup"), (pm or {}).get("venue_request")
            if t.get("role") == "user":
                asked = t.get("text") or ""   # an old turn's "We don't have X" only when the couple typed X (as live)
            if t.get("role") == "assistant" and t.get("filters"):
                last_f = t["filters"]      # a "Show 3 more" turn reads the latest search before it, as the live tap does
            if t.get("role") == "assistant" and (t.get("text") or t.get("cards")) and not any(
                    isinstance(w, dict) and w.get("type") in (whole_wedding.PROPOSAL, "ww_context") for w in t.get("widgets") or []):
                got = photo_first.apply({"text": t.get("text") or "", "cards": t.get("cards") or [], "lookup": lk,
                                         "venue_request": vr, "widgets": t.get("widgets") or [], "pf_stored": pm is not None,
                                         "unmatched_name": (pm or {}).get("unmatched_name"), "last_user": asked,
                                         "search_filters": t.get("filters") or last_f, "price_locked": not access,
                                         "is_more": bool(t.get("is_more"))}, lvl, prof,
                                        reopened=True, card_totals=bool(t.get("is_more")) and _card_totals(user, lvl))
                full = full_answers.on_for(user) and t.get("full_answer") and lvl == "full"     # REC_FULL_ANSWERS: as it was first shown
                said = t.get("text")
                t.update({k: got[k] for k in ("text", "cards", "photo_first", "understood", "widgets")})   # widgets: free hides "typical cost"
                if full:
                    t["text"] = said
                if got.get("upsell_prompt") and not access:   # T0-53: a reopened price answer keeps the upgrade card
                    t["upsell_prompt"] = got["upsell_prompt"]
                if got.get("not_found"):
                    t["not_found"] = got["not_found"]
    if free_trial.pdf_only(user):   # a chat begun on a bigger plan: its figures are not re-shown without the Price Report
        add = free_trial.summaries(user)
        turns = [trial_prices.pdf_only(t, add) if t.get("role") == "assistant" else t for t in turns]
    for i, t in enumerate(turns):
        t.pop("more_cards", None)         # unrevealed extras stay on the server until a question is spent
        t.pop("filters", None)            # server-side search state
        t.pop("upsell_shown", None)       # server-side: the upgrade prompt shows once per chat
        if i != last:
            t["questions"] = []           # only the latest answer's questions are still open
        t["more_available"] = left if i == last else 0
    detail = {"chat_id": chat["id"], "title": chat.get("title") or "", "turns": turns}
    if reopened_guests:    # REC_GUESTS_TO_TOOLS: a reopened chat's quick tools start at the count stated in it
        detail["stated_guests"] = reopened_guests
    return detail


class MoreBody(BaseModel):
    chat_id: int
    request_id: str = Field("", max_length=progress.MAX_ID_LEN)   # optional: progress + Stop (2026-10-25)


MORE_TEXT = "Here are 3 more from the same search."   # until 2026-10-14; now more_text() describes the batch


def _more_reply(history, access=True):
    """The next "Show 3 more" batch of the latest answer, or None when fewer than 3 are left: its cards with a
    code-written line each on how they differ, a reply that names the search and the stand-out card, and chips.
    access=False (no plan): price-free lines and cards (free_mode)."""
    remaining = _more_remaining(history)
    if len(remaining) < agent.MORE_STEP:
        return None
    picks = remaining[:agent.MORE_STEP]
    filters = _active_filters(history)
    free_trial.carry_limit(history)
    # a free-trial question with a plan (a short plan) is "light": stored full-price cards lose their figures
    ticket = free_trial.current()
    priced = access and not (ticket and not ticket.report)
    if access and not priced:
        picks = [agent._light_card(c) for c in picks]
    picks = [dict(c, reason=w) for c, w in zip(picks, agent.why_lines(picks, priced=priced))]
    text = agent.more_text(picks, filters, priced=priced)
    chips = more_chips(history)
    if not access:
        picks, chips = [free_mode.card(c) for c in picks], free_mode.chips(chips, planning=config.COST_TOOLS_IN_CHAT)
        text = free_mode.sanitize_text(text)[0]
    # more_chips carries the last answer's chips forward - an action chip there would show twice in a row.
    chips = place_action_chip(chips, history, topups=CHIP_TOPUPS if access else free_mode.TOPUPS)
    out = free_trial.answer_filters({"text": text, "cards": picks})
    if ticket and ticket.pdf_only:
        out = trial_prices.pdf_only(out, ticket.summaries)
    return {"text": out["text"], "cards": out["cards"], "chips": [] if config.OPEN_ENDED else chips,
            "left": len(remaining) - len(picks)}


@app.post("/rec/more")
def show_more(body: MoreBody, background: BackgroundTasks, authorization: str = Header(None)):
    """"Show 3 more" under the latest answer. Spends one question exactly like typing one (user decision
    2026-10-07): same gate, same usage row (kind refine), same counters. No model call - the venues were
    found by that answer's own searches and stored with it."""
    token, user = _auth(authorization)
    with free_trial.question(user):
        _assistant_guard(user, "refine", body.chat_id)
        return _tracked(body.request_id, user, lambda tr: _show_more(user, body, background, tr))


def _show_more(user, body, background, tracker):
    _chat_used(body.chat_id)
    chat = xano.get_chat(user["id"], body.chat_id)
    if not chat:
        raise HTTPException(404, "conversation not found")
    history = xano.get_messages(chat["id"])
    if len(_more_remaining(history)) < agent.MORE_STEP:   # checked BEFORE the gate: never charge for nothing
        raise HTTPException(409, {"status": "no_more"})
    paid, access, rows, feedback_given, counted_free, base = _gate("refine", user, chat["id"])
    if tracker and tracker.cancelled():   # no model call here: the one checkpoint is before the question is spent
        _log_stopped(base, "more", user, paid, access)
        return _stopped("refine", paid, access, rows, feedback_given, chat_id=chat["id"])
    reply = _more_reply(history, access)
    picks, chips, text = reply["cards"], reply["chips"], reply["text"]
    filters = _active_filters(history)
    row = dict(base, status="ok", counted_as_free=counted_free, model="none", input_tokens=0, cache_read_tokens=0,
               cache_write_tokens=0, output_tokens=0, tool_calls=0, cost_usd=0, latency_ms=0)
    if free_trial.record(row):
        _save_counted(row)
    else:
        xano.log_usage(row)
    _POOL.submit(xano.mp_track, user["id"], "rec_server_request", {
        "kind": "more", "status": "ok", "forever": xano.has_forever(user), "beta_member": paid, "has_access": access, "source": "rec_service",
        "cost_usd": 0, "cards": len(picks), "more_cards": reply["left"],
        "free_refines_left": guards.free_refines_left(
            paid, rows + ([{"status": "ok", "counted_as_free": True}] if counted_free else []), feedback_given),
        "search_arm": railway_search.arm(user.get("id"))})

    def persist():   # same order as a typed question: user turn, assistant turn, bump the chat
        xano.add_message(chat["id"], "user", "Show 3 more")
        # REC_PHOTO_FIRST: the batch keeps its search's filters, so a reopened chat names the same place and guests
        meta = [{"meta": "search", "filters": filters}] if config.PHOTO_FIRST and filters else []
        xano.add_message(chat["id"], "assistant", text, [dict(c, via_more=True) for c in picks] + meta, chips)
        xano.touch_chat(chat)
        sheet_log.event(user, "Tapped Show more", "Show 3 more", text, chat["id"], picks)
    background.add_task(persist)
    left = reply["left"]
    sg = agent._clean_guests(filters.get("stated_guests")) if config.GUESTS_TO_TOOLS else 0
    res = dict(text=text, cards=picks, chips=chips, chat_id=chat["id"], paid=paid, has_access=access,
               more_available=left if left >= agent.MORE_STEP else 0, widgets=[], questions=[], upsell_prompt=None,
               **_counters("refine", paid, rows, counted_free, feedback_given, access))
    if sg:
        res["stated_guests"] = sg
    if config.PHOTO_FIRST:   # the line names the search's own place and guests (server-side state, never sent)
        res = _pf(dict(res, search_filters=filters, is_more=True), user)   # is_more: T0-56, photo_first.today_shows_price
        res.pop("search_filters", None)
        res.pop("is_more", None)
    return res


class ToolBody(BaseModel):
    tool: str
    args: dict = {}
    chat_id: int = 0
    start_chat: bool = False     # REC_COMPARE_MEMORY: this quick action is the couple's own tap and may start a conversation
    replaces: list = []             # with replace_compare: the venues of the Compare on screen when the what-if CHANGED them
    replace_compare: bool = False   # REC_COMPARE_MEMORY: a what-if on a Compare already saved in chat_id: swap it in place, no new turn


# What the chat shows as the couple's side of a quick action (stored as the user turn, so the history alternates).
TOOL_LABELS = {"estimate_cost": "Estimate my cost", "split_budget": "Split my budget",
               "compare_venues": "Compare my venues", "budget_status": "Budget check",
               compare.TOOL: "Compare these venues", photo_first.COST_TOOL: "What it costs"}


@app.post("/rec/tool")
def run_tool(body: ToolBody, background: BackgroundTasks, authorization: str = Header(None)):
    """A quick action (owner decision 2026-10-25): one cost tool, computed in code - NO model call, NOT counted
    toward free questions or the daily/monthly caps (its rec_usage row is kind "tool_<name>", cost 0, which
    guards._prompts leaves out). Respects the kill switch. Free users (no plan) get the same tools, but
    compare_venues never shows vendor PDF pricing (free_mode.widget). Args left out come from the profile.
    With chat_id the quick action and its widget are saved in that chat, so it shows in the history and the
    next typed question can refer to it."""
    token, user = _auth(authorization)
    if config.KILL_SWITCH:
        raise HTTPException(503, {"status": "killed"})
    name = (body.tool or "").strip()
    if free_trial.is_open(user):    # plain words, no locked widget: the page locks the whole chat on any locked widget
        return {"tool": name, "text": free_trial.TOOL_TEXT, "widgets": [], "chips": [], "chat_id": None, "price_locked": True}
    refused = _assistant_refuse(user, "tool_" + name, body.chat_id)    # REC_ASSISTANT_FOREVER_ONLY: a locked card, not an error
    if refused is not None:
        return dict(refused, tool=name, text=assistant_access.message(refused["reason"]),
                    widgets=[assistant_access.locked_widget(refused["reason"])], chips=[], chat_id=None, price_locked=True)
    # The venue page's Compare (owner 11-28): compare_venues {pin, auto_pick} -> this venue side by side with the couple's latest
    # saved venue, else the nearest that seats them; with neither, the picker with this venue pinned.
    auto = None
    if name == "compare_venues" and (body.args or {}).get("auto_pick") and compare.ask_on(user):
        pin_ids = compare.clean_ids([(body.args or {}).get("pin")])
        pin_card = compare._safe(xano.cached_vendor_card, pin_ids[0]) if pin_ids else None
        if pin_card and pin_card.get("vendor_id") and (pin_card.get("category") or "Venue") == "Venue":
            kind, match = compare.auto_match(xano, railway_search, token, user, pin_card,
                                             cost_tools.profile_defaults(user)["guests"])
            auto = {"auto_pick": kind, "pin_id": str(pin_card["vendor_id"]), "match_id": match}
            if match:
                _ids = {"vendor_ids": [str(pin_card["vendor_id"]), match]}
                if config.GUESTS_TO_TOOLS and (body.args or {}).get("guests"):   # the chat's stated count rides into the side by side
                    _ids["guests"] = (body.args or {}).get("guests")
                name, body = compare.TOOL, body.model_copy(update={"args": _ids})
    picked = name == compare.TOOL and compare.arm(user.get("id")) == "compare"
    pf_cost = name == photo_first.COST_TOOL and photo_first.on(user)   # "What it costs" (REC_PHOTO_FIRST + a photo-first page)
    if name not in cost_tools.TOOLS and not picked and not pf_cost:
        raise HTTPException(400, {"status": "unknown_tool", "tools": list(cost_tools.TOOLS)})
    if picked:
        if (body.args or {}).get("saved"):
            ids = (compare.saved_ids(xano, user, (body.args or {}).get("category")) if config.COMPARE_ANY_CATEGORY
                   else compare.saved_venue_ids(xano, user))
        else:
            ids = compare.clean_ids((body.args or {}).get("vendor_ids"))
        if len(ids) < compare.MIN_VENUES:
            raise HTTPException(400, {"status": "need_two_venues"})
        if not compare.spend(user["id"], ids):
            raise HTTPException(429, {"status": "compare_daily_cap"})
    chat = None
    if body.chat_id:
        chat = xano.get_chat(user["id"], body.chat_id)
        if not chat:
            raise HTTPException(404, "conversation not found")
        if not (picked and config.COMPARE_MEMORY and body.replace_compare):
            _chat_used(body.chat_id)       # a what-if swap writes no turn, so it does not "use" the chat
    access = xano.has_paid_access(user)
    paid = xano.beta_member(user)
    new_chat_key = None     # REC_COMPARE_MEMORY: set when this tap started (or re-found) its own chat
    # Owner 2026-11-27 (reverses T0-53 for these taps): a couple with no plan gets the same free answer on a photo-first
    # page as anywhere else - market averages for their state and guests, their own budget - via free_mode.widget, which
    # never carries a venue's own PDF price. "What it costs" for a venue (cost_lines) and the side by side stay words-only.
    base = {"user_id": user["id"], "kind": "tool_" + name, "chat_id": int(body.chat_id or 0), "model": "none",
            "tier": "paid" if paid else "free", "counted_as_free": False, "input_tokens": 0, "cache_read_tokens": 0,
            "cache_write_tokens": 0, "output_tokens": 0, "tool_calls": 0, "cost_usd": 0}
    t0 = dt.datetime.now(dt.timezone.utc)
    try:
        if picked:
            d = cost_tools.profile_defaults(user)
            wi_kw = ({"when": (body.args or {}).get("when") or ({"date": (body.args or {}).get("date")} if (body.args or {}).get("date") else None),
                      "prev": (body.args or {}).get("prev")} if config.COMPARE_WHATIF else {})
            out = {"widget": compare.build(xano, token, user, ids, access=access, guests=(body.args or {}).get("guests"),
                                           default_guests=d["guests"], budget=d["budget"], **wi_kw)}
        elif pf_cost:
            d = cost_tools.profile_defaults(user)
            out = {"widget": photo_first.build_cost_lines(xano, token, user, (body.args or {}).get("vendor_id"), access=access,
                                                          guests=(body.args or {}).get("guests"), default_guests=d["guests"])}
        else:
            out = cost_tools.run_tool(name, body.args or {}, token, user, access=access, xano=xano)
    except Exception as e:
        _submit_usage(dict(base, status="error", error=str(e)[:500]))
        raise HTTPException(502, {"status": "error"})
    if pf_cost and not out["widget"]:
        _submit_usage(dict(base, status="error", error="cost_lines: not a venue we list"))
        raise HTTPException(404, {"status": "venue_not_found"})
    if picked and not out["widget"]:
        _submit_usage(dict(base, status="error", error="compare: fewer than two venues found"))
        raise HTTPException(404, {"status": "venues_not_found"})
    if auto and isinstance(out.get("widget"), dict):
        out["widget"] = dict(out["widget"], **{k: v for k, v in auto.items() if v})
    widget = out["widget"] if access else free_mode.widget(out["widget"])
    if name in photo_first.MARKET_TOOLS and isinstance(widget, dict):
        widget = dict(widget, market_only=True)   # a reopened photo-first chat shows it as tapped (photo_first.apply)
    text = (compare.summary_text(widget) if picked else photo_first.cost_summary(widget) if pf_cost
            else cost_tools.summary_text(widget))
    # Next-step chips (owner 2026-10-25), computed in code like the widget - flag-independent, as /rec/tool is.
    # No chat history is read here (one more Xano call per tap); the next typed reply's de-dupe sees these chips.
    chips = (compare.picker_chips(widget) if widget.get("type") == compare.PICKER
             else tool_chips(name, free=not access, widget=widget))
    reused = False
    if picked and not chat and config.COMPARE_MEMORY and body.start_chat:
        # REC_COMPARE_MEMORY: the Compare ran with no conversation (a bubble on a venue page, a fresh screen, the venue page's
        # own Compare pill), so nothing was saved and the typed follow-up started a NEW chat about other venues (prod
        # 2026-12-08). Start the conversation here, once, and hand its id back so the page sends it with the next question.
        # Only when the page says so (start_chat): its in-place what-ifs and the typed "X vs Y" extra also send chat_id 0 on
        # purpose and must not each leave a chat behind.
        chat, reused = _tool_chat(user, ids, "Compare these venues"
                                  if (widget.get("category") or "Venue") == "Venue" else "Compare these")
        if chat:
            base["chat_id"] = chat["id"]
            new_chat_key = chat["id"]
    swap = bool(picked and chat and config.COMPARE_MEMORY and (reused or (body.chat_id and body.replace_compare)))
    ms = int((dt.datetime.now(dt.timezone.utc) - t0).total_seconds() * 1000)
    _submit_usage(dict(base, status="ok", latency_ms=ms))
    _POOL.submit(xano.mp_track, user["id"], "rec_server_request", {
        "kind": "tool_" + name, "status": "ok", "forever": xano.has_forever(user), "beta_member": paid,
        "has_access": access, "source": "rec_service", "cost_usd": 0, "latency_s": round(ms / 1000.0, 1),
        "widget": widget.get("type"), "locked": bool(widget.get("locked")), "chat_id": new_chat_key or int(body.chat_id or 0),
        "search_arm": railway_search.arm(user.get("id"))})
    label = TOOL_LABELS[name]
    if picked and (widget.get("category") or "Venue") != "Venue":   # REC_COMPARE_ANY_CATEGORY: not "venues"
        label = "Compare these"
    sheet_log.event(user, "Used a quick action", label, text, new_chat_key or int(body.chat_id or 0))
    if swap:
        def replace():    # the chat keeps ONE side by side per venue set: the latest figures, so the model reads what the couple sees
            try:
                xano.replace_compare_widget(chat["id"], widget, text, compare.clean_ids(body.replaces) if body.replace_compare else None)
            except Exception as e:
                print("compare what-if not saved:", repr(e)[:160])
        background.add_task(replace)
    elif chat:
        def persist():   # same order as a typed question: the quick action, then the answer with its widget
            xano.add_message(chat["id"], "user", label)
            xano.add_message(chat["id"], "assistant", text, [{"meta": "widget", "widget": widget}], chips)
            xano.touch_chat(chat)
        background.add_task(persist)
    return {"tool": name, "text": text, "widgets": [widget], "chips": [] if config.OPEN_ENDED else chips, "chat_id": chat["id"] if chat else None,
            "price_locked": not access}


_RECENT_TOOL_CHAT = {}        # user_id -> (chat_id, venue key, time): a Compare tapped twice in a row is ONE chat
_TOOL_CHATS_DAY = {}          # user_id -> (UTC day, chats started from /rec/tool that day)
# Both maps live in this process only. Production runs one uvicorn process (railway.rec.toml), so they hold; with N workers or
# replicas a double tap can land on two of them (two chats) and the daily ceiling is N times higher. Both stay bounded.


def _tool_chat(user, ids, title):
    """REC_COMPARE_MEMORY: (chat row, already_saved) for a Compare with no chat_id. The same venues by the same couple within
    RECENT_OPENING_S (any guest count: a what-if is the same comparison), in a chat nobody has written in since, return that
    chat. Else a new chat, unless the couple already started COMPARE_CHATS_PER_DAY today. ANY failure (Xano error, timeout,
    an answer with no id) -> (None, False): the response is exactly today's (no chat_id) and the Compare still works."""
    key = tuple(sorted(str(i) for i in ids))
    now = time.time()
    day = time.strftime("%Y-%m-%d", time.gmtime(now))
    with _RECENT_LOCK:
        rec = _RECENT_TOOL_CHAT.get(user["id"])
        if rec and rec[1] == key and now - rec[2] <= RECENT_OPENING_S and rec[0] not in _USED_CHATS:
            return {"id": rec[0]}, True
        d, n = _TOOL_CHATS_DAY.get(user["id"], (day, 0))
        if d == day and n >= config.COMPARE_CHATS_PER_DAY:
            return None, False
    tok = xano.TIMEOUT_OVERRIDE.set(config.COMPARE_CHAT_TIMEOUT_S)     # the page gives up at 15-20 s: never wait that long
    try:
        chat = xano.create_chat(user["id"], title)
        if not isinstance(chat, dict) or not chat.get("id"):
            raise ValueError("create_chat returned no id: %r" % (chat,))
        chat = dict(chat, id=int(chat["id"]))
    except Exception as e:
        print("compare chat:", repr(e)[:160])
        return None, False
    finally:
        xano.TIMEOUT_OVERRIDE.reset(tok)
    with _RECENT_LOCK:
        _RECENT_TOOL_CHAT[user["id"]] = (chat["id"], key, now)
        d, n = _TOOL_CHATS_DAY.get(user["id"], (day, 0))
        _TOOL_CHATS_DAY[user["id"]] = (day, (n if d == day else 0) + 1)
        if len(_RECENT_TOOL_CHAT) > 5000:
            for k in [k for k, v in _RECENT_TOOL_CHAT.items() if now - v[2] > RECENT_OPENING_S]:
                _RECENT_TOOL_CHAT.pop(k, None)
        if len(_TOOL_CHATS_DAY) > 20000:
            for k in [k for k, v in _TOOL_CHATS_DAY.items() if v[0] != day]:
                _TOOL_CHATS_DAY.pop(k, None)
    return chat, False


class PickBody(BaseModel):
    vendor_id: Optional[str] = None        # "" clears the pick; a body without it (or only spaces) is refused
    expect: str = ""                       # a clear: the venue the page showed as the pick
    category: str = ""                     # REC_COMPARE_ANY_CATEGORY: a clear's category (default Venue); ignored when off
    chat_id: int = 0


def _pick_status(user):
    """/rec/status keys of the couple's pick (REC_COMPARE_DECIDE, compare arm only)."""
    if not (config.COMPARE_DECIDE and compare.arm(user.get("id")) == "compare"):
        return {"compare_decide": False, "compare_pick": None}
    try:
        if config.COMPARE_ANY_CATEGORY:   # one pick per category; compare_pick stays the venue one
            picks = compare.picks_of(xano, user["id"])
            return {"compare_decide": True, "compare_pick": picks.get(compare.PICK_SLOT), "compare_picks": picks}
        return {"compare_decide": True, "compare_pick": compare.pick_of(xano, user["id"])}
    except Exception as e:      # could not be read: say nothing about it (the page keeps what it has)
        print("compare_pick status:", repr(e)[:160])
        return {"compare_decide": True}


def _pick_stored(user):
    """{"pick": ...} as stored now, {} when that can't be read either."""
    try:
        return {"pick": compare.pick_of(xano, user["id"])}
    except Exception:
        return {}


@app.get("/rec/compare/pick")
def compare_pick_get(category: str = "", authorization: str = Header(None)):
    """What is stored: the page asks after a save it can't be sure of. ?category= (REC_COMPARE_ANY_CATEGORY only): that
    category's pick; ignored when the switch is off."""
    _, user = _auth(authorization)
    _assistant_guard(user, "compare_pick")
    if not (config.COMPARE_DECIDE and compare.arm(user.get("id")) == "compare"):
        raise HTTPException(404, {"status": "off"})
    if config.COMPARE_ANY_CATEGORY and category.strip():
        try:
            return {"pick": compare.pick_of(xano, user["id"], category.strip()[:40])}
        except Exception:
            raise HTTPException(502, {"status": "error"})
    got = _pick_stored(user)
    if not got:
        raise HTTPException(502, {"status": "error"})
    return got


@app.post("/rec/compare/pick")
def compare_pick(body: PickBody, authorization: str = Header(None)):
    """The couple's own pick among the venues they compared, kept in their wedding (table 90). No model, no question."""
    _, user = _auth(authorization)
    if config.KILL_SWITCH:
        raise HTTPException(503, {"status": "killed"})
    _assistant_guard(user, "compare_pick", body.chat_id)
    if not (config.COMPARE_DECIDE and compare.arm(user.get("id")) == "compare"):
        raise HTTPException(404, {"status": "off"})
    if body.vendor_id is None or (body.vendor_id and not body.vendor_id.strip()):
        raise HTTPException(400, {"status": "no_vendor"})
    try:
        ok, got = compare.set_pick(xano, user["id"], body.vendor_id.strip(), body.chat_id, body.expect.strip(),
                                   (body.category or "").strip())
    except LookupError:
        raise HTTPException(404, {"status": "venue_not_found", **_pick_stored(user)})
    except Exception as e:
        print("compare_pick:", repr(e)[:160])
        raise HTTPException(502, {"status": "error", **_pick_stored(user)})
    if not ok:
        raise HTTPException(502, {"status": "not_stored", "pick": got})
    _POOL.submit(xano.mp_track, user["id"], "rec_compare_picked", {"vendor_id": (got or {}).get("vendor_id") or "",
                                                                  "cleared": not got, "source": "rec_service"})
    return {"ok": True, "pick": got}


class ContextBody(BaseModel):
    context: str = ""


class NoteDelete(BaseModel):
    index: int


@app.get("/rec/context")
def get_context(authorization: str = Header(None)):
    """What the assistant knows about the couple: their own context + the notes it saved."""
    _, user = _auth(authorization)
    notes, user_context = _memory(user["id"])
    return {"context": user_context, "context_max": xano.CONTEXT_MAX, "notes": notes}


@app.post("/rec/context")
def set_context(body: ContextBody, authorization: str = Header(None)):
    _, user = _auth(authorization)
    saved = xano.set_user_context(user["id"], body.context)
    _POOL.submit(xano.mp_track, user["id"], "rec_context_saved", {"chars": len(saved), "source": "rec_service"})
    return {"context": saved, "context_max": xano.CONTEXT_MAX, "notes": _memory(user["id"])[0]}


class PrefsBody(BaseModel):
    answers: dict = {}       # {question_id: [option value, ...]} - unknown ids/values are dropped
    skipped: bool = False    # "Skip for now": remember not to push the questions again
    merge: bool = False      # 2026-10-26: add/replace only these answers (an opening question tapped on the page,
                             # e.g. {"answers": {"area": ["Dallas, Texas"]}, "merge": true}); no question is spent
    context: Optional[str] = None   # last step "Anything else Tulle should know?" = the couple's own context
                                    # (same field as /rec/context; None = leave it alone, "" = clear it)


@app.get("/rec/preferences")
def get_preferences(authorization: str = Header(None)):
    """The preference questions + this couple's current answers. asked=False -> show them before the picks."""
    _, user = _auth(authorization)
    row = _memory_row(user["id"])
    raw = row.get("notes") or []
    answers = prefs.from_notes(raw)
    return {"questions": prefs.QUESTIONS, "answers": {k: v for k, v in answers.items() if k in prefs.QUESTION_IDS},
            "profile_answers": {k: v for k, v in answers.items() if k in prefs.INLINE_IDS}, "asked": prefs.asked(raw),
            "context": row.get("user_context") or "", "context_max": xano.CONTEXT_MAX}


@app.post("/rec/preferences")
def save_preferences(body: PrefsBody, authorization: str = Header(None)):
    """Save answers into the couple's memory. `added` = the lines to show as 'Added to what Tulle Assistant
    knows about you' (user 2026-10-08: tell them we're adding to their context)."""
    _, user = _auth(authorization)
    answers = prefs.clean(body.answers)
    has_context = bool((body.context or "").strip())
    if body.merge:
        added = xano.merge_preferences(user["id"], answers)
    else:
        added = xano.set_preferences(user["id"], answers, skipped=body.skipped and not answers and not has_context)
    lines = [n["note"] for n in added if n.get("note")]
    if body.context is not None:
        saved = xano.set_user_context(user["id"], body.context)
        if saved:
            lines.append("Your notes: " + (saved if len(saved) <= 80 else saved[:77].rstrip() + "..."))
    _POOL.submit(xano.mp_track, user["id"], "rec_prefs_saved", {
        "answered": sorted(answers), "n_answered": len(answers), "context_chars": len((body.context or "").strip()),
        "skipped": bool(body.skipped and not answers and not has_context), "source": "rec_service"})
    notes, user_context = _memory(user["id"])
    return {"answers": answers, "added": lines, "notes": notes, "context": user_context}


@app.post("/rec/notes/delete")
def delete_note(body: NoteDelete, authorization: str = Header(None)):
    _, user = _auth(authorization)
    notes = xano.delete_memory_note(user["id"], body.index)
    return {"notes": [n.get("note") for n in notes if n.get("note")]}


class NoteAdd(BaseModel):
    note: str = ""           # the couple's own words, e.g. "a barn near Austin under $8k"
    source: str = ""         # dead_end:<code> | error:<code> - where in the chat it was typed
    chat_id: int = 0


@app.post("/rec/notes")
def add_note(body: NoteAdd, authorization: str = Header(None)):
    """Owner 2026-11-01: a dead-end answer asks 'what were you after?'. Couples read that as 'Tulle will keep this
    in mind', not as a thumbs-down, so keep that promise: the line goes into their memory notes (what the agent
    reads at the start of every chat) as 'Still looking for: ...'. The team gets a quiet Slack line
    (notify.still_looking), not the thumbs-down notice."""
    _, user = _auth(authorization)
    text = " ".join((body.note or "").split()).strip()
    if len(text) < 2:
        raise HTTPException(status_code=400, detail="note too short")
    note = "Still looking for: " + text[:170]
    xano.add_memory_note(user["id"], note)
    _POOL.submit(xano.mp_track, user["id"], "rec_note_added", {"chars": len(text), "source": body.source or "", "kind": "still_looking"})
    # Team copy: a quiet Slack line, not the thumbs-down notice (owner 2026-11-01).
    _POOL.submit(notify.still_looking, user, text, xano.plan_label(user), body.source or "", int(body.chat_id or 0))
    sheet_log.event(user, "Feedback: still looking for", text, "", int(body.chat_id or 0))
    notes, _ctx = _memory(user["id"])
    return {"note": note, "notes": notes}


class FeedbackBody(BaseModel):
    rating: int = 0          # 1-5, how useful so far
    would_use: str = ""      # yes / maybe / no
    text: str = ""           # what's working, what isn't
    chat_id: int = 0


@app.post("/rec/feedback")
def beta_feedback(body: FeedbackBody, authorization: str = Header(None)):
    """Beta check-in. One row per submission. Paid members: the first one unlocks questions for good.
    Free users (2026-10-14): required once after their free question(s); it earns FREE_FEEDBACK_BONUS more
    questions (Railway 1 since 2026-10-27), then the paywall.
    One tap (owner 2026-10-27): the rating alone is enough. 'Keep using it' and the comment are optional - the
    10-character minimum cut completion to ~2% (58 free users shown the card 10-10..10-27, 1 sent). A comment sent
    after the rating is just another row."""
    _, user = _auth(authorization)
    text = (body.text or "").strip()[:2000]
    would = (body.would_use or "").strip().lower()
    if not 1 <= body.rating <= 5:
        raise HTTPException(400, {"status": "rating_required"})
    if would not in ("yes", "maybe", "no"):
        would = ""
    paid = xano.beta_member(user)
    plan = xano.plan_label(user)
    rows = xano.user_usage(user["id"])
    used = guards.forever_questions(rows) if paid else guards.free_used(rows)
    xano.add_beta_feedback({"user_id": int(user["id"]), "rating": body.rating, "would_use": would, "text": text,
                            "questions_used": used, "chat_id": int(body.chat_id or 0)})
    _POOL.submit(xano.mp_track, user["id"], "rec_beta_feedback", {
        "rating": body.rating, "would_use": would, "chars": len(text), "forever": plan == "Forever",
        "plan": plan, "questions_used": used, "source": "rec_service"})
    _POOL.submit(notify.beta_feedback, user, body.rating, would, text, used, plan)
    sheet_log.event(user, "Feedback: rated %d/5" % body.rating, text, "", int(body.chat_id or 0))
    access = xano.has_paid_access(user)
    free_left = guards.free_refines_left(paid, rows, True)
    forever_left = guards.forever_left_today(paid, rows, xano.today())
    return {"ok": True, "beta_questions_left": None, "free_refines_left": free_left,
            "forever_left_today": forever_left,
            **_tier_fields(paid, access, True, None, forever_left, free_left, False, rows)}


class ProfileBody(BaseModel):
    """Quick profile update from the Planner chat (2026-10-31). Every field optional; only the ones given are written."""
    guests: Optional[int] = None        # Wedding_Guest_Count, 2..1500
    budget: Optional[int] = None        # Wedding_Budget in dollars, 1,000..5,000,000
    states: Optional[list[str]] = None  # Wedding_Location_Updated: full US state names / "International", max 5
    date: Optional[str] = None          # Wedding_Date, YYYY-MM-DD


PROFILE_STATES = set(profile_questions.CITIES_BY_STATE) | {"International"}
PROFILE_MAX_STATES = 5


def profile_fields(body):
    """(Xano columns to write, invalid field names). Pure, so tests can check the mapping alone."""
    fields, bad = {}, []
    if body.guests is not None:
        if 2 <= int(body.guests) <= 1500:
            fields["Wedding_Guest_Count"] = int(body.guests)
        else:
            bad.append("guests")
    if body.budget is not None:
        if 1000 <= int(body.budget) <= 5_000_000:
            fields["Wedding_Budget"] = int(body.budget)
        else:
            bad.append("budget")
    if body.states is not None:
        sts = []
        for s in body.states:
            s = str(s or "").strip()
            if s in PROFILE_STATES:
                if s not in sts:
                    sts.append(s)
            elif s:
                bad.append("states")
        if "states" not in bad:
            fields["Wedding_Location_Updated"] = sts[:PROFILE_MAX_STATES]
    if body.date is not None:
        d = str(body.date or "").strip()[:10]
        try:
            dt.date.fromisoformat(d)
            fields["Wedding_Date"] = d
        except ValueError:
            bad.append("date")
    return fields, sorted(set(bad))


@app.post("/rec/profile")
def update_profile(body: ProfileBody, authorization: str = Header(None)):
    """The Planner chat's quick profile edit (owner 2026-10-31, roadmap item 2: couples change guests / budget /
    location / date inside the assistant). Writes through ep21 user/update_record with the couple's own token
    (xano.update_profile), tracks rec_profile_updated, and returns the fresh profile. Counts nothing. The next
    opening regenerates on its own: the profile is part of the opening-reuse fingerprint."""
    token, user = _auth(authorization)
    fields, bad = profile_fields(body)
    if bad:
        raise HTTPException(400, {"status": "invalid", "fields": bad})
    if not fields:
        raise HTTPException(400, {"status": "nothing_to_update"})
    try:
        xano.update_profile(token, fields)
    except xano.XanoError as e:
        print("update_profile failed:", repr(e)[:200])
        raise HTTPException(502, {"status": "error"})
    fresh = xano.verify_user(token) or dict(user, **fields)
    _POOL.submit(xano.mp_track, user["id"], "rec_profile_updated", {
        "fields": sorted(fields), "source": "rec_service", "plan": xano.plan_label(user)})
    return {"ok": True, "updated": sorted(fields), "profile": xano.profile_of(fresh)}


class PdfBody(BaseModel):
    vendor_id: str = ""
    vendor_name: str = ""
    chat_id: int = 0


def _pdf_entitled(user):
    """Can this couple open any PDF without spending a free view: Forever, or an access date on or after today.
    Dates are compared as dates (the vendor page's string compare fails on the access day itself when the field
    carries a time - project_pdf_warning_view3)."""
    if xano.has_forever(user):
        return True
    raw = str(user.get("date_until_access") or "")[:10]
    return bool(raw) and raw >= dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%d")


def _pdf_accounting(token, user, vendor_id, vendor_name, fields):
    """After the answer went back: the same two writes the site makes - ep21 user/update_record (total_pdf_views
    + 1 and the free-view meter, exactly the body the vendor page's View PDF workflow sends) and the Discovery card's
    user/update_vendor_views. Failures are logged, never shown: the PDF is already open."""
    try:
        xano.update_profile(token, fields)
    except Exception as e:
        print("pdf view record failed:", repr(e)[:200])
    try:
        xano.record_vendor_view(token, user, vendor_id, vendor_name)
    except Exception as e:
        print("vendor view record failed:", repr(e)[:200])


# 2026-11-09 PDF GATE (owner: "I was able to open a LOT of pdfs right off the bat"). Table 79 showed one free account
# opening 6 PDFs, 5 of them inside 15 s, every one "free", while FreeViewsRemaining only went 2 -> 1: each request read
# the count from auth/me BEFORE the previous request's background write had landed, so they all spent "the same" view.
# Now, per couple: one PDF decision at a time (lock), the free-view write happens BEFORE the URL is returned, and the
# last count we wrote is remembered for 30 min so a stale auth/me can never hand out a view that is already spent.
_PDF_LOCKS = {}
_PDF_LOCKS_GUARD = threading.Lock()
_PDF_LEFT = {}            # user_id -> (free views left after our last write, unix time)
PDF_LEFT_TTL = 1800


def _pdf_lock(uid):
    with _PDF_LOCKS_GUARD:
        lk = _PDF_LOCKS.get(uid)
        if lk is None:
            lk = _PDF_LOCKS[uid] = threading.Lock()
        return lk


def _pdf_views_now(user):
    """FreeViewsRemaining from auth/me, never more than what our own last write left (auth/me can lag behind it)."""
    views = _free_views(user)
    seen = _PDF_LEFT.get(user["id"])
    if seen and time.time() - seen[1] < PDF_LEFT_TTL:
        views = min(views, seen[0])
    return views


def _pdf_vendor_view(token, user, vendor_id, vendor_name):
    try:
        xano.record_vendor_view(token, user, vendor_id, vendor_name)
    except Exception as e:
        print("vendor view record failed:", repr(e)[:200])


@app.post("/rec/pdf")
def open_pdf(body: PdfBody, authorization: str = Header(None)):
    """The Planner card's "Open pricing PDF" (owner 2026-11-01): open the vendor's PRIMARY pricing PDF directly, and
    account for it exactly as if the couple had opened the vendor page and tapped that PDF there - the vendor-view
    PATCH every Discovery card makes, then the vendor page's own View PDF rule: a plan or Forever opens it and counts
    total_pdf_views; a free couple spends one free view (0 views = no PDF, the upgrade path); Mixpanel gets
    viewed_vendor_page + viewed_vendor_pdf (or pdf_limit_popup_triggered) with source "planner". Returns {url, mode,
    views_left, last_free}; 404 no_pdf when the vendor has no PDF link (the card then opens the vendor page)."""
    token, user = _auth(authorization)
    # a free-trial account's answer cards keep their PDF button: it spends a free view exactly like the venue page
    refused = None if free_trial.covered(user) else _assistant_refuse(user, "pdf", body.chat_id)    # FOREVER_ONLY: nothing opened, nothing counted
    if refused is not None:
        return dict(refused, url=None, mode=refused["reason"], views_left=0, last_free=False)
    vid = (body.vendor_id or "").strip()
    if config.DEAD_END_FIXES:
        vid = dead_ends.real_id(vid) or ""      # the page can send the literal "undefined" when its variable is unset
    if not vid:
        raise HTTPException(400, "vendor_id required")
    try:
        rows = xano.pdf_rows(token, vid)
    except xano.XanoError as e:
        print("pdf_rows failed:", repr(e)[:200])
        raise HTTPException(502, {"status": "error"})
    row = xano.primary_pdf(rows)
    base = {"vendor_id": vid, "source": "planner", "chat_id": body.chat_id or 0, "plan": xano.plan_label(user)}
    if not row:
        _POOL.submit(xano.mp_track, user["id"], "rec_pdf_missing", base)
        raise HTTPException(404, {"status": "no_pdf"})
    entitled = _pdf_entitled(user)
    total = int(user.get("total_pdf_views") or 0)
    lock = _pdf_lock(user["id"])
    with lock:
        views = _free_views(user) if entitled else _pdf_views_now(user)
        if entitled:
            mode, left = "paid", views
        elif views > 0:
            mode, left = "free", views - 1
        else:
            mode, left = "blocked", 0
        if mode == "free":
            # Spend the view NOW (before the URL goes back), and remember it, so the next tap can't reuse it.
            _PDF_LEFT[user["id"]] = (left, time.time())
            try:
                xano.update_profile(token, {"id": user["id"], "total_pdf_views": total + 1, "free_views_remaining": left})
            except Exception as e:
                print("pdf free-view write failed:", repr(e)[:200])   # the in-memory count still holds the line
    # The usage log (table 79) gets a 'pdf' row per open attempt (2026-11-02: the daily brief's PDF funnel reads
    # Xano, not Mixpanel): status = paid | free | blocked, no cost, chat_id when the card came from a chat.
    _submit_usage({"user_id": user["id"], "kind": "pdf", "status": mode, "counted_as_free": mode == "free",
                                  "model": "", "chat_id": body.chat_id or 0, "tools": "pdf:" + vid, "categories": "venue"})
    sheet_log.event(user, "Opened a pricing PDF", body.vendor_name or vid, "", body.chat_id or 0,
                    [{"name": body.vendor_name or vid}],
                    flag="blocked: no free views left" if mode == "blocked" else ("free view" if mode == "free" else ""))
    if mode == "blocked":
        _POOL.submit(xano.mp_track, user["id"], "pdf_limit_popup_triggered", base)
        return {"url": None, "mode": mode, "views_left": 0, "last_free": False}
    if mode == "free":
        _POOL.submit(_pdf_vendor_view, token, user, vid, body.vendor_name or "")   # the view count was written above
    else:
        fields = {"id": user["id"], "total_pdf_views": total + 1, "free_views_remaining": left}
        _POOL.submit(_pdf_accounting, token, user, vid, body.vendor_name or "", fields)
    _POOL.submit(xano.mp_track, user["id"], "viewed_vendor_page", base)
    _POOL.submit(xano.mp_track, user["id"], "viewed_vendor_pdf", dict(base, mode=mode, views_left=left,
                                                                       pdf_id=row.get("PDF_ID") or row.get("id")))
    return {"url": row.get("PDF_Link"), "mode": mode, "views_left": left, "last_free": mode == "free" and views == 1,
            "year": row.get("Year_of_Pricing") or ""}


class PdfCountsBody(BaseModel):
    vendor_ids: list[str] = []


_PDF_COUNTS = {}            # vendor_id -> (summary, time) - PDF lists change a few times a week at most
_PDF_COUNTS_TTL_S = 6 * 3600
_PDF_COUNTS_POOL = ThreadPoolExecutor(max_workers=6)   # its own pool: never queues behind answers in _POOL


@app.post("/rec/pdf-counts")
def pdf_counts(body: PdfCountsBody, authorization: str = Header(None)):
    """How many pricing PDFs each card's vendor has, and their years (owner 2026-11-14: 'in some cases there might be
    multiple, and we might want to say that'). The page asks after the cards render, so answers are never slowed.
    Same list the vendor page shows (ep93): rows with a PDF link that are not hidden. {counts: {vid: {count, years}}};
    a vendor whose list could not be read is left out (the card then reads as before)."""
    token, _ = _auth(authorization)
    ids = []
    for v in body.vendor_ids or []:
        v = str(v or "").strip()[:20]
        if config.DEAD_END_FIXES:
            v = dead_ends.real_id(v) or ""
        if v and v not in ids:
            ids.append(v)
    ids = ids[:12]
    now, out, todo = time.time(), {}, []
    for v in ids:
        hit = _PDF_COUNTS.get(v)
        if hit and now - hit[1] < _PDF_COUNTS_TTL_S:
            out[v] = hit[0]
        else:
            todo.append(v)
    futs = {v: _PDF_COUNTS_POOL.submit(xano.pdf_rows, token, v) for v in todo}
    for v, f in futs.items():
        try:
            summary = xano.pdf_summary(f.result(timeout=6))
        except Exception as e:
            print("pdf_counts failed for", v, repr(e)[:120])
            continue
        _PDF_COUNTS[v] = (summary, now)
        out[v] = summary
    return {"counts": out}


class AnswerFeedbackBody(BaseModel):
    chat_id: int = 0
    answer_index: int = 0     # 0-based count of real answers in the chat (same key the page uses for thumbs)
    text: str = ""            # the couple's own words after a thumbs down (optional for a thumbs up)
    vote: str = "down"        # "down" (comment required) or "up" (2026-10-16: owner wants thumbs up in Slack too)


@app.post("/rec/answer-feedback")
def answer_feedback(body: AnswerFeedbackBody, authorization: str = Header(None)):
    """Thumbs-down comment (2026-10-16, owner: 'we need real raw feedback'). Posts to Slack #feedback with the
    question and answer it is about, and tracks rec_answer_feedback. Counts nothing, unlocks nothing. Never fails
    the page on a Slack or lookup problem."""
    _, user = _auth(authorization)
    text = (body.text or "").strip()[:2000]
    vote = "up" if str(body.vote or "").lower() == "up" else "down"
    if vote == "down" and len(text) < 2:
        raise HTTPException(400, {"status": "text_too_short"})
    question, answer = "", ""
    try:
        chat = xano.get_chat(user["id"], int(body.chat_id or 0)) if body.chat_id else None
        if chat:
            turns = xano.get_messages(chat["id"])
            answers = [i for i, t in enumerate(turns) if t["role"] == "assistant"]
            if 0 <= body.answer_index < len(answers):
                i = answers[body.answer_index]
                answer = turns[i].get("text") or ""
                question = next((turns[j].get("text") or "" for j in range(i - 1, -1, -1) if turns[j]["role"] == "user"), "")
    except Exception as e:   # context is nice to have; the comment itself is what matters
        print("answer feedback lookup failed:", repr(e)[:200])
    plan = xano.plan_label(user)
    _POOL.submit(xano.mp_track, user["id"], "rec_answer_feedback", {
        "chat_id": int(body.chat_id or 0), "answer_index": body.answer_index, "chars": len(text), "plan": plan, "vote": vote,
        "found_answer": bool(answer), "source": "rec_service"})
    _POOL.submit(notify.answer_feedback, user, text, question, answer, plan, int(body.chat_id or 0), vote)
    if vote == "down" and config.SOURCED_ANSWERS:
        # 2026-11-07 (owner: "take feedback into account"): the couple's correction becomes a durable note the
        # Planner reads on every later answer (rec_memory -> "What we learned in earlier conversations").
        note = "The couple said an answer was wrong or unhelpful: \"%s\"%s. Take it into account; re-check sources." % (
            text[:300], (" (they had asked: %s)" % question[:160]) if question else "")
        _POOL.submit(xano.add_memory_note, user["id"], note)
    sheet_log.event(user, "Feedback: thumbs %s" % vote, text or "(no comment)",
                    ("On: %s\n\n%s" % (question, answer)) if (question or answer) else "", int(body.chat_id or 0))
    return {"ok": True}


class PlanAddBody(BaseModel):
    vendor_id: str = ""
    vendor_name: str = ""
    category: str = ""        # the card's category (Venue, Photography, ...); "" = Venue
    est_cost: int = 0
    chat_id: int = 0
    source: str = "planner_card"
    note: str = ""


class PlanRemoveBody(BaseModel):
    item_id: int = 0


def _plan_view(user, rows=None):
    access = xano.has_paid_access(user)
    rows = xano.plan_items(user["id"]) if rows is None else rows
    budget = xano.profile_of(user).get("Wedding_Budget") or 0
    return dict(plan.summary(rows, budget, show_prices=access), enabled=plan.arm(user["id"]) == "plan",
                ab_plan=plan.arm(user["id"]))


@app.get("/rec/plan")
def plan_get(authorization: str = Header(None)):
    """The couple's "My wedding" plan (2026-11-07): every slot in booking order, filled or open."""
    _, user = _auth(authorization)
    return _plan_view(user)


@app.post("/rec/plan/add")
def plan_add(body: PlanAddBody, authorization: str = Header(None)):
    """Add a vendor to a slot of the couple's wedding. Free for everyone. Same vendor twice = no second row."""
    _, user = _auth(authorization)
    name = (body.vendor_name or "").strip()[:200]
    vid = (body.vendor_id or "").strip()[:40]
    if not (vid or name):
        raise HTTPException(400, {"status": "nothing_to_add"})
    rows = xano.plan_items(user["id"])
    if vid and any(r.get("vendor_id") == vid for r in rows):
        return dict(_plan_view(user, rows), added=False, already=True)
    slot = plan.slot_of(body.category)
    row = {"user_id": user["id"], "slot": slot, "vendor_id": vid, "vendor_name": name,
           "est_cost": max(0, min(int(body.est_cost or 0), 10_000_000)), "note": (body.note or "").strip()[:300],
           "source": "planner_card" if (body.source or "").strip() in ("", xano.PICK_SOURCE) else body.source[:40],
           "chat_id": int(body.chat_id or 0), "status": "active"}
    created = xano.plan_add(row) or row
    rows = rows + [created]
    _POOL.submit(xano.mp_track, user["id"], "rec_plan_add", {
        "slot": slot, "vendor_id": vid, "source": row["source"], "chat_id": row["chat_id"], "items_after": len(rows),
        "slots_filled_after": plan.summary(rows)["filled"], "has_cost": bool(row["est_cost"])})
    sheet_log.event(user, "Added to my wedding", "%s (%s)" % (name or vid, slot), "", row["chat_id"],
                    [{"name": name or vid}])
    return dict(_plan_view(user, rows), added=True, already=False)


@app.post("/rec/plan/remove")
def plan_remove(body: PlanRemoveBody, authorization: str = Header(None)):
    _, user = _auth(authorization)
    ok = xano.plan_remove(user["id"], body.item_id) if body.item_id else False
    if ok:
        _POOL.submit(xano.mp_track, user["id"], "rec_plan_remove", {"item_id": body.item_id})
    return dict(_plan_view(user), removed=bool(ok))


class WeddingBookBody(BaseModel):
    vendor_id: str = ""
    name: str = ""
    category: str = ""
    price: int = 0
    paid: int = 0
    notes: str = ""
    file: Optional[dict] = None     # attachment object from the app's POST /upload/attachment (11-08 v2)


class WeddingItemBody(BaseModel):
    item_id: int = 0


class WeddingEditBody(BaseModel):
    item_id: int = 0
    notes: Optional[str] = None
    file: Optional[dict] = None
    clear_file: bool = False
    price: Optional[int] = None
    paid: Optional[int] = None
    selected: Optional[bool] = None   # v3: Booked on an existing Budget-tab quote = the same row flips to Selected true


def _wedding_view(token, user, packages=None):
    if not wedding.ENABLED:
        return {"enabled": False}
    access = xano.has_paid_access(user)
    pk = xano.user_packages(token, user["id"]) if packages is None else packages
    ids = xano.saved_vendor_ids(user)
    with ThreadPoolExecutor(max_workers=8) as ex:
        cards = xano.unique_cards([c for c in ex.map(xano.cached_vendor_card, ids) if c])
    return wedding.view(user, pk, cards, show_prices=access)


@app.get("/rec/wedding")
def wedding_get(authorization: str = Header(None)):
    """'My wedding' (2026-11-08): budget left, the four covered categories with saved + booked vendors, other costs."""
    token, user = _auth(authorization)
    v = _wedding_view(token, user)
    _POOL.submit(xano.mp_track, user["id"], "rec_wedding_view", {"enabled": v.get("enabled"),
                 "booked": sum(1 for c in v.get("categories") or [] if c.get("booked")),
                 "saved": sum(len(c.get("saved") or []) for c in v.get("categories") or [])})
    return v


@app.post("/rec/wedding/book")
def wedding_book(body: WeddingBookBody, authorization: str = Header(None)):
    """Mark booked / + Add a cost: a new budget item (table 33, Selected true). Free for everyone."""
    token, user = _auth(authorization)
    if not wedding.ENABLED:
        raise HTTPException(503, {"status": "off"})
    name = (body.name or "").strip()[:200]
    price = max(0, min(int(body.price or 0), 10_000_000))
    if not name or not price:
        raise HTTPException(400, {"status": "name_and_price_required"})
    vid = (body.vendor_id or "").strip()[:40]
    row = {"user_id": user["id"], "vendor_name": name, "total_cost": price,
           "Balance_Paid": max(0, min(int(body.paid or 0), price)), "Balance_Left": price - max(0, min(int(body.paid or 0), price)),
           "Category": wedding.table_category(body.category), "Selected": True,
           "Notes": (body.notes or "").strip()[:2000],
           "Package_Name": "Booked in My wedding · tulle:" + (vid or "manual")}
    if vid:
        row["vendor_id"] = vid                        # 11-08 column: links the card to the vendor's Tulle page
    att = wedding.clean_attachment(body.file)
    if att:
        row["Files"] = att
    xano.package_add(row)
    _POOL.submit(xano.mp_track, user["id"], "rec_wedding_book", {"category": row["Category"], "has_vendor": bool(vid),
                 "price": price})
    sheet_log.event(user, "Marked booked", "%s (%s) $%s" % (name, row["Category"], price), "", 0, [{"name": name}])
    return _wedding_view(token, user)


@app.post("/rec/wedding/unbook")
def wedding_unbook(body: WeddingItemBody, authorization: str = Header(None)):
    """Undo: the item stops counting (Selected false). Never deleted."""
    token, user = _auth(authorization)
    if not wedding.ENABLED:
        raise HTTPException(503, {"status": "off"})
    ok = xano.package_set_selected(user["id"], body.item_id, False) if body.item_id else False
    if ok:
        _POOL.submit(xano.mp_track, user["id"], "rec_wedding_unbook", {"item_id": body.item_id})
    return dict(_wedding_view(token, user), undone=bool(ok))


@app.post("/rec/wedding/item")
def wedding_item(body: WeddingEditBody, authorization: str = Header(None)):
    """Edit one booked item in place (11-08 v2): the couple's notes, the file (contract / pricing PDF), price, paid."""
    token, user = _auth(authorization)
    if not wedding.ENABLED:
        raise HTTPException(503, {"status": "off"})
    changes = {}
    if body.notes is not None:
        changes["Notes"] = body.notes.strip()[:2000]
    if body.clear_file:
        changes["Files"] = None
    elif body.file is not None:
        att = wedding.clean_attachment(body.file)
        if not att:
            raise HTTPException(400, {"status": "bad_file"})
        changes["Files"] = att
    if body.selected is not None:
        changes["Selected"] = bool(body.selected)
    ok = xano.package_update(user["id"], body.item_id, changes, body.price, body.paid) if body.item_id else False
    if not ok:
        raise HTTPException(404, {"status": "not_found"})
    _POOL.submit(xano.mp_track, user["id"], "rec_wedding_item_edit", {"notes": body.notes is not None,
                 "file": bool(body.file) and not body.clear_file, "clear_file": body.clear_file,
                 "selected": body.selected})
    return _wedding_view(token, user)


# ---------------------------------------------------------------- whole-wedding proposal (whole_wedding.py, 2026-11-15)
# "Plan my wedding": one answer that proposes a venue and a pick or a labelled estimate for every category, a total
# against the budget, and writes what the couple adds to My wedding. OFF unless REC_WHOLE_WEDDING=1 AND the account is
# assigned (whole_wedding.arm) AND the page says it can draw the cards (RefineBody.ww) - otherwise nothing here runs.
# No model call: assembled in code from the chat tools' own lookups. Accounting (owner brief 2026-11-15):
#   a proposal (first or re-run) = ONE counted question, through _gate like any other, usage row kind "ww_proposal";
#   the context card, its answers, "Add to My wedding", "we already booked X" and a re-run that changed nothing are
#   not counted and write no usage row (a Mixpanel rec_server_request with kind "ww_*" instead).
_WW_LAST = {}            # user_id -> (chat_id, proposal widget as sent, unix time): newest proposal, incl. before its
_WW_LOCK = threading.Lock()   # chat turn is saved (the page can tap Add or "Make it cheaper" within that second)
WW_LAST_TTL_S = 1800
WW_TITLE = "Our wedding plan"
WW_SAY = {"start": "Plan my wedding", "context": "Here are my details", "cheaper": "Make it cheaper",
          "nicer": "Make it nicer", "swap": "Swap this one", "style": "Change the venue style",
          "budget": "Change the budget", "booked": "We already booked this"}


def _ww_remember(user_id, chat_id, widget):
    with _WW_LOCK:
        if len(_WW_LAST) > 2000:
            _WW_LAST.clear()
        _WW_LAST[int(user_id)] = (int(chat_id or 0), widget, time.time())


def _ww_recall(user_id, chat_id):
    with _WW_LOCK:
        hit = _WW_LAST.get(int(user_id))
    if hit and hit[0] == int(chat_id or 0) and hit[0] and time.time() - hit[2] <= WW_LAST_TTL_S:
        return hit[1]
    return None


_WW_RANK = {"free": 0, "light": 1, "full": 2}


def _ww_reader(user):
    """Who is reading, for every "how you open their pricing PDF" sentence (free_mode.WW_OPEN) - the same facts
    POST /rec/pdf acts on: a plan (_pdf_entitled) opens any PDF; without one, the free views left (FreeViewsRemaining,
    never more than our own last write left - _pdf_views_now). No readable count = "free": wording true either way."""
    if _pdf_entitled(user):
        return "member"
    try:
        int(user.get("FreeViewsRemaining"))
    except (TypeError, ValueError):
        return "free"
    return "free_views" if _pdf_views_now(user) > 0 else "free_none"


def _ww_entitled(widget, detail, reader="free"):
    """An earlier proposal as THIS account may see it NOW. A proposal built while the couple had full figures keeps
    them in the stored chat and in _WW_LAST; once the plan lapses nothing built from it - a swap, a new budget, "we
    booked X", an add - may carry those figures on. So every reuse of a previous proposal passes through here first:
    a card made at a higher detail than the account has today is re-locked (free_mode.proposal) before anything is
    built, returned, stored, tracked or written from it. An unknown stored detail counts as "full".
    reader (_ww_reader) = how this account opens a pricing PDF today; every such sentence on the card is rewritten
    for it, so a line written for a member, or for a couple who still had free views, never outlives being true."""
    if not isinstance(widget, dict) or widget.get("type") != whole_wedding.PROPOSAL:
        return widget
    if _WW_RANK.get(widget.get("detail"), 2) <= _WW_RANK.get(detail, 0):
        return free_mode.proposal_wording(widget, reader)
    return dict(free_mode.proposal(widget, reader), detail=detail)


# A plan just built, kept a few minutes per account: "Plan my wedding" again with the same details is answered from
# here instead of running every lookup again (the first live test re-ran all of them for an uncounted repeat).
_WW_PLANS = {}           # key (account + everything the plan was built from) -> (widget, categories, unix time)
WW_PLAN_TTL_S = 300


def _ww_plan_key(user, ctx, detail, view):
    booked = sorted((s, str((v["booked"] or {}).get("name") or ""), whole_wedding._int((v["booked"] or {}).get("price")))
                    for s, v in whole_wedding.slot_items(view).items() if v["booked"])
    return json.dumps([int(user["id"]), detail, ctx.get("reader"), ctx.get("states"), ctx.get("guests"),
                       ctx.get("budget"), ctx.get("area"), ctx.get("city"), ctx.get("date"), ctx.get("filters"), booked],
                      sort_keys=True, default=str)


def _ww_plan_get(key):
    with _WW_LOCK:
        hit = _WW_PLANS.get(key)
    if not hit or time.time() - hit[2] > WW_PLAN_TTL_S:
        return None
    meta = whole_wedding._Meta()
    meta.categories, meta.ms = list(hit[1]), {"total_ms": 0, "cached": 1}
    return copy.deepcopy(hit[0]), meta


def _ww_plan_put(key, widget, meta):
    with _WW_LOCK:
        if len(_WW_PLANS) > 500:
            _WW_PLANS.clear()
        _WW_PLANS[key] = (copy.deepcopy(widget), list(meta.categories), time.time())


_WW_USER_LOCKS = [threading.Lock() for _ in range(64)]


class _ww_writing:
    """One My wedding write at a time per account (in this process): "Add all" tapped twice, or sent twice by a
    retry, must read what the first one wrote instead of writing the same rows again."""

    def __init__(self, user_id, wait_s=30):
        self.lock, self.wait_s = _WW_USER_LOCKS[int(user_id or 0) % len(_WW_USER_LOCKS)], wait_s

    def __enter__(self):
        if not self.lock.acquire(timeout=self.wait_s):
            raise HTTPException(409, {"status": "busy"})

    def __exit__(self, *exc):
        self.lock.release()
        return False


def _ww_last(user_id, detail, reader="free"):
    """The newest proposal this account was shown, in any chat, while _WW_LAST still holds it - as it may see it now."""
    with _WW_LOCK:
        hit = _WW_LAST.get(int(user_id))
    return _ww_entitled(hit[1], detail, reader) if hit and time.time() - hit[2] <= WW_LAST_TTL_S else None


def _ww_view(token, user):
    """wedding.view (the My wedding screen's own function) over the couple's table-33 rows, for the strip. Saved-vendor
    cards are left out: they change no number the strip shows, and cost one table-11 read per saved vendor.
    None when My wedding is off (REC_WEDDING=0) or can't be read - the proposal still works without the strip."""
    if not wedding.ENABLED:
        return None
    try:
        return wedding.view(user, xano.user_packages(token, user["id"]), [], show_prices=xano.has_paid_access(user))
    except Exception as e:
        print("ww wedding view failed:", repr(e)[:200])
        return None


def _ww_track(user, kind, arm, paid, access, **props):
    _POOL.submit(xano.mp_track, user["id"], "rec_server_request", dict({
        "kind": kind, "status": "ok", "forever": xano.has_forever(user), "beta_member": paid, "has_access": access,
        "source": "rec_service", "cost_usd": 0, "ww_arm": arm, "price_locked": not access}, **props))


def _ww_props(user):
    """Mixpanel props every Planner answer carries while the test runs, so both arms can be read: {} with the flag off."""
    return {"ww_arm": whole_wedding.arm(user.get("id"))} if config.WHOLE_WEDDING else {}


def _ww_result(text, widgets=(), strip=None, **extra):
    return dict({"text": text, "cards": [], "chips": [], "more_cards": [], "search_filters": {}, "notes_saved": [],
                 "widgets": list(widgets), "dropped_unverified_ids": [], "upsell_prompt": None,
                 "wedding_status": strip}, **extra)


def _ww_save_answers(token, user, raw):
    """The context card's answers -> the profile, exactly as the Planner's own quick profile edit saves them
    (profile_fields + xano.update_profile through ep21 with the couple's token); the area -> a preference answer
    (xano.merge_preferences, as the thin-profile "area" question). Returns (fresh user, skip ids, lines saved,
    profile columns written)."""
    states_now = profile_questions.state_of(xano.profile_of(user))
    prof, area, skip, bad = whole_wedding.clean_answers(raw, states_now)
    fields = {}
    if prof and not bad:
        fields, bad = profile_fields(ProfileBody(**prof))
    if bad:
        raise HTTPException(400, {"status": "invalid", "fields": bad})
    if fields.get("Wedding_Location_Updated"):
        loc = user.get("Wedding_Location_Updated") or []
        loc = [loc] if isinstance(loc, str) else loc
        if any("International" in str(l) for l in loc):      # a US state is added to an International profile, never swapped in
            fields["Wedding_Location_Updated"] = fields["Wedding_Location_Updated"] + ["International"]
    lines = []
    if fields:
        try:
            xano.update_profile(token, fields)
        except xano.XanoError as e:
            print("ww update_profile failed:", repr(e)[:200])
            raise HTTPException(502, {"status": "error"})
        user = xano.verify_user(token) or dict(user, **fields)
        _POOL.submit(xano.mp_track, user["id"], "rec_profile_updated", {
            "fields": sorted(fields), "source": "rec_service", "via": "whole_wedding", "plan": xano.plan_label(user)})
    if area:
        try:
            lines = [n["note"] for n in xano.merge_preferences(user["id"], {"area": [area]}) if n.get("note")]
        except Exception as e:   # never fail the plan over the save
            print("ww merge_preferences failed:", repr(e)[:200])
    return user, skip, lines, sorted(fields)


def _ww_refine(token, user, body, background, tracker):
    """One step of the whole-wedding flow, or None when this message is not part of it (the normal answer runs)."""
    t0 = time.time()
    ww = body.ww if isinstance(body.ww, dict) else {}
    text = (body.message or "").strip()[:2000]
    action = str(ww.get("action") or "").strip().lower()
    action = action if action in whole_wedding.ACTIONS else ""
    explicit = bool(action)
    chat = None
    if body.chat_id:
        chat = xano.get_chat(user["id"], body.chat_id)
        if not chat:
            raise HTTPException(404, "conversation not found")
    cache = {}

    def hist():
        if "h" not in cache:
            cache["h"] = xano.get_messages(chat["id"]) if chat else []
        return cache["h"]
    react, over = {}, {}
    if not action:
        if whole_wedding.detect_start(text):
            action, over = "start", whole_wedding.typed_context(text)
        elif chat and ww.get("active"):       # the page shows one of our cards: the reply may be a reaction to it
            react = whole_wedding.reaction(text) or {}
            if react and (_ww_recall(user["id"], chat["id"]) or whole_wedding.flow_active(hist())):
                action = react["action"]
            elif not react and whole_wedding.pending_context(hist()):
                over = whole_wedding.typed_context(text)
                action = "context" if over else ""
        if not action:
            return None
    arm = whole_wedding.arm(user["id"])
    paid, access = xano.beta_member(user), xano.has_paid_access(user)
    detail = _detail(paid, access)
    chat_id = chat["id"] if chat else 0
    prev = (_ww_recall(user["id"], chat_id) or whole_wedding.latest_proposal(hist())) if chat else None
    reader = _ww_reader(user)
    prev = _ww_entitled(prev, detail, reader)   # the CURRENT entitlement, on every action (a lapsed member's old card)
    # A request we cannot carry out gets a short "couldn't do that" - never a fresh, counted plan in its place.
    cant = ""
    if action in ("cheaper", "nicer", "swap", "style", "budget", "booked") and not prev:
        if not explicit:
            return None
        cant = ("I couldn't find the plan that button belongs to, so nothing changed. Say \"Plan my wedding\" and I'll put a "
                "fresh one together.")
    elif action == "swap" and (react.get("category") or str(ww.get("category") or "")) not in whole_wedding.SLOT_KEYS:
        cant = ("I couldn't tell which line to swap, so nothing changed. Tap Swap on a line of the plan, or tell me "
                "which one - for example: swap the photographer.")
    elif action == "style" and (react.get("style") or str(ww.get("style") or "")) not in xano.VENUE_TYPES:
        cant = ("I couldn't tell which venue style you meant, so nothing changed. Tell me in a few words - for "
                "example: we want a barn.")
    say = text or WW_SAY.get(action, "Plan my wedding")
    counted_free, spent, meta, widgets, strip, saved_lines, upsell_prompt = False, False, None, [], None, [], None
    memory_notes = []         # written only once the answer exists and has a chat to live in
    step = "proposal"
    slog = railway_search.SearchLog(railway_search.arm(user.get("id")))
    new_budget = whole_wedding.budget_ok(react.get("budget") or ww.get("budget")) if action == "budget" else 0

    if cant:
        paid, access, rows, feedback_given, _, base = _gate("refine", user, chat_id, waive_free=True)
        step, out_text = "cant", cant
        strip = whole_wedding.strip(_ww_view(token, user))
    elif action == "booked":
        slot = react.get("category") or str(ww.get("category") or "")
        slot = slot if slot in whole_wedding.SLOT_KEYS else ""
        name = whole_wedding.clean_name(react.get("name") or str(ww.get("name") or ""))
        price = whole_wedding.price_ok(react.get("price") or ww.get("price"))    # 0 for junk, negative, inf, absurd
        paid, access, rows, feedback_given, _, base = _gate("refine", user, chat_id, waive_free=True)
        step = "booked"
        label = dict(whole_wedding.SLOTS).get(slot, "vendor").lower()
        if not (slot and name and price > 0) or not wedding.ENABLED:
            step = "booked_ask"
            out_text = ("Tell me who you booked and the price you agreed, and I'll put it in My wedding as booked - "
                        "for example: We booked our %s: Hackett House for $12,000." % (label if slot else "venue"))
            strip = whole_wedding.strip(_ww_view(token, user))
        else:
            other = None
            with _ww_writing(user["id"]):
                view = _ww_view(token, user)
                have = whole_wedding.booked_item(view, slot, name)
                other = None if have else next(iter(whole_wedding.booked_in(view, slot)), None)
                if have:
                    if whole_wedding._int(have.get("price")) != price and have.get("id"):
                        # the same vendor, a new number: it is their booking and their price, so the row follows it
                        xano.package_update(user["id"], have["id"], {}, price=price)
                        view = _ww_view(token, user)
                elif not other:
                    # The vendor the flow itself added as "still deciding" BECOMES the booking (their price), so the
                    # category never holds the same vendor twice. A row the couple made or edited is left as it is.
                    mine = whole_wedding.flow_row_named(xano.user_packages(token, user["id"]), slot, name)
                    if not (mine and xano.package_update(user["id"], mine["id"], whole_wedding.booked_changes(mine),
                                                         price=price, paid=0)):
                        xano.package_add(whole_wedding.booked_row(user["id"], slot, name, price))
                    view = _ww_view(token, user)
        if step == "booked" and other:
            # A DIFFERENT vendor is already booked in this category: writing a second booking would count both in
            # their budget without saying so. Their row is left untouched; nothing is written; they say which is right.
            step = "booked_conflict"
            was = "%s (%s)" % (other.get("name") or "another vendor", "$" + format(whole_wedding._int(other.get("price")), ","))
            out_text = ("My wedding already has %s booked as your %s, so I haven't added %s - that would count both. "
                        "If %s replaced it, open My wedding and undo %s, then tell me again. If you booked both, add "
                        "the second one there with + Add a cost." % (was, label, name, name, other.get("name") or "it"))
            strip = whole_wedding.strip(view)
        elif step == "booked":
            widget = whole_wedding.apply_booked(prev, slot, name, price)
            whole_wedding.mark_added(widget["rows"], view)
            widgets = [widget]
            strip = whole_wedding.strip(view, ["Booked: %s - %s" % (dict(whole_wedding.SLOTS)[slot], name)])
            out_text = whole_wedding.text_for(widget, "booked", reader)
            memory_notes.append(whole_wedding.booked_note(label, name))
            saved_lines = ["Already booked their %s: %s" % (label, name)]
    elif action == "budget" and not new_budget:
        # No number, or one outside $1,000-$5,000,000 (negative, 1e15, "inf"): ask, plan nothing, spend nothing.
        paid, access, rows, feedback_given, _, base = _gate("refine", user, chat_id, waive_free=True)
        step = "budget_ask"
        out_text = ("Tell me the total budget to plan to - a number between $%s and $%s, for example: our budget is "
                    "$45,000." % (format(whole_wedding.BUDGET_MIN, ","), format(whole_wedding.BUDGET_MAX, ",")))
        strip = whole_wedding.strip(_ww_view(token, user))
    elif action in ("cheaper", "nicer") and detail != "full":
        # Tier rules unchanged: ranking by price needs the real figures. The existing upgrade card, nothing spent.
        paid, access, rows, feedback_given, _, base = _gate("refine", user, chat_id, waive_free=True)
        step = "upsell"
        out_text = ("That one needs vendors' real figures, and those come with a plan. Your plan above stays as it "
                    "is: swap any line, or add what you like to My wedding.")
        upsell_prompt = upsell.prompt(has_plan=access)
        strip = whole_wedding.strip(_ww_view(token, user))
    else:
        skip = [s for s in (ww.get("skip") if isinstance(ww.get("skip"), list) else [])
                if isinstance(s, str) and s in whole_wedding.OPTIONAL]
        saved_fields = []
        # The gate FIRST, as for any question: a couple with none left (or the kill switch) gets the usual 402 / 429 /
        # 503 before any card, any lookup AND any write - the details they typed are not saved by a refused request.
        paid, access, rows, feedback_given, counted_free, base = _gate("refine", user, chat_id)
        if action == "context" and isinstance(ww.get("answers"), dict):
            user, skip2, saved_lines, saved_fields = _ww_save_answers(token, user, ww["answers"])
            skip = sorted(set(skip + skip2) | set(whole_wedding.OPTIONAL))     # the card was shown: never ask twice
            paid, access = xano.beta_member(user), xano.has_paid_access(user)
        answers = prefs.from_notes(_memory_row(user["id"]).get("notes") or [])
        if action in ("start", "context"):
            ctx = whole_wedding.context_of(user, answers, over)
            need = whole_wedding.missing(ctx, skip)
        else:   # a reaction re-plans the wedding the card was built for
            ctx = dict(whole_wedding.context_of(user, answers), states=list(prev.get("states") or []),
                       guests=whole_wedding.guests_ok(prev.get("guests")), budget=whole_wedding.budget_ok(prev.get("budget")),
                       area=str(prev.get("area") or ""), date=str(prev.get("when") or ""))
            ctx["city"] = _re.sub(r"^the ", "", ctx["area"].split(",")[0].strip()) if ctx["area"] else ""
            if action == "budget":
                ctx["budget"] = new_budget
            need = []
        show_card = bool(whole_wedding.blocked_by(need)) or (bool(need) and action == "start" and not over)
        if show_card or not (ctx["states"] and ctx["guests"] and ctx["budget"]):
            step, counted_free = "context", False
            widgets = [whole_wedding.context_card(ctx, need or whole_wedding.missing(ctx))]
            out_text = "A few quick details and I'll plan the whole wedding."
            strip = whole_wedding.strip(_ww_view(token, user))
            _ww_track(user, "ww_context", arm, paid, access, ww_action=action, asked=[f["id"] for f in widgets[0]["fields"]],
                      saved=saved_fields)
        else:
            if tracker and tracker.cancelled():
                _log_stopped(dict(base, kind=whole_wedding.KIND), whole_wedding.KIND, user, paid, access)
                return _stopped("refine", paid, access, rows, feedback_given, chat_id=chat_id or None)
            category = react.get("category") or str(ww.get("category") or "")
            style = react.get("style") or str(ww.get("style") or "")
            style = style if style in xano.VENUE_TYPES else ""
            if action == "style":           # a stated preference: saved the way every preference answer is
                try:
                    saved_lines += [n["note"] for n in xano.merge_preferences(user["id"], {"style": [style]}) if n.get("note")]
                except Exception as e:
                    print("ww merge_preferences failed:", repr(e)[:200])
            build_action = "base" if action in ("start", "context") else action
            ctx = dict(ctx, reader=reader)           # how this account opens a pricing PDF: decides the rows' wording
            try:
                view = _ww_view(token, user)
                plan_key = _ww_plan_key(user, ctx, detail, view) if build_action == "base" else None
                cached = _ww_plan_get(plan_key) if plan_key else None
                if cached:                           # the same plan, minutes ago: no lookup is run again
                    widget, meta = cached
                    whole_wedding.mark_added(widget["rows"], view)
                else:
                    widget, meta = whole_wedding.build(token, user, ctx, detail, prev=None if build_action == "base" else prev,
                                                       action=build_action, category=category, style=style, view=view,
                                                       tracker=tracker, slog=slog)
                    if plan_key:
                        _ww_plan_put(plan_key, widget, meta)
            except progress.Stopped:
                _log_stopped(dict(base, kind=whole_wedding.KIND), whole_wedding.KIND, user, paid, access)
                return _stopped("refine", paid, access, rows, feedback_given, chat_id=chat_id or None)
            except Exception as e:  # never charge a question for our own failure
                xano.log_usage(dict(base, kind=whole_wedding.KIND, status="error", model="whole_wedding",
                                    error=str(e)[:500]))
                raise HTTPException(502, {"status": "error"})
            if tracker and tracker.cancelled():
                _log_stopped(dict(base, kind=whole_wedding.KIND), whole_wedding.KIND, user, paid, access)
                return _stopped("refine", paid, access, rows, feedback_given, chat_id=chat_id or None)
            spent = bool(widget.get("changed"))          # a re-run that changed nothing is never charged
            if build_action == "base" and whole_wedding.same_plan(_ww_last(user["id"], detail, reader), widget):
                spent = False                            # "Plan my wedding" again, same inputs, same plan: re-shown
            counted_free = counted_free and spent
            widgets = [widget]
            strip = whole_wedding.strip(view)
            out_text = whole_wedding.text_for(widget, build_action, reader)
            if action in ("cheaper", "nicer"):
                note = "Asked for a %s version of their whole-wedding plan" % action
                memory_notes.append(note)
                saved_lines.append(note)
            elif action == "swap":
                old = next((r for r in prev.get("rows") or [] if r.get("slot") == category), {})
                if old.get("name") and spent:
                    note = "Passed on %s for their %s" % (whole_wedding.clean_name(old["name"], 120),
                                                          dict(whole_wedding.SLOTS)[category].lower())
                    memory_notes.append(note)
                    saved_lines.append(note)
            if not paid and upsell.is_price_question(text) and not upsell.shown_in(hist()):
                upsell_prompt = upsell.prompt(has_plan=access)       # the existing price-question card, once per chat
    ms = int((time.time() - t0) * 1000)
    result = _ww_result(out_text, widgets, strip, notes_saved=saved_lines, upsell_prompt=upsell_prompt)
    if detail == "free" and step in ("proposal", "upsell"):
        # price-free mode: the same guard as every other answer (text, cards, chips, widgets)
        result = free_mode.sanitize_result(result)
        result.pop("price_redactions", None)
        result["chips"] = []
    elif detail == "free":    # our own fixed wording (and the couple's own number when they booked): lock the card only
        result.update(widgets=free_mode.widgets(result["widgets"]), price_locked=True)
    # free_mode's own lock does not know this reader's free PDF views: the card's PDF sentences are set for them last
    result["widgets"] = [free_mode.proposal_wording(w, reader) for w in result["widgets"]]
    result["ww"] = {"arm": arm, "action": action, "step": step, "counted": spent, "model_calls": 0,
                    "tool_calls": meta.calls if meta else 0, "ms": ms}
    search = slog.summary()
    # The conversation BEFORE the charge: no usage row (so no question spent) unless the answer has a chat to be
    # delivered in. Still created only now, so a blocked or failed step leaves no empty conversation behind.
    if chat is None:
        try:
            chat = xano.create_chat(user["id"], WW_TITLE)
        except Exception as e:  # never charge a question for our own failure
            if step == "proposal":
                xano.log_usage(dict(base, kind=whole_wedding.KIND, status="error", model="whole_wedding",
                                    error=("create_chat: %s" % e)[:500]))
            raise HTTPException(502, {"status": "error"})
    else:
        _chat_used(chat["id"])
        if (chat.get("title") or "").startswith("Venue picks"):
            chat["title"] = WW_TITLE
    for note in memory_notes:
        _POOL.submit(xano.add_memory_note, user["id"], note)
    if step == "proposal" and spent:
        # No search_engine / search_ms on this row: the Railway-search comparison (rec_watch.search_rows) reads every
        # row that has them, and a whole plan's latency is not one venue search's. The Mixpanel event carries them.
        # ww_arm is dropped by Xano until table 79 has that column, so the arm also rides in `tools`.
        # chat_id: the gate ran before the conversation existed (0 for a new chat) - the row records the real one.
        _submit_usage(dict(base, chat_id=chat["id"], kind=whole_wedding.KIND, status="ok", counted_as_free=counted_free,
                           model="whole_wedding",
                           input_tokens=0, cache_read_tokens=0, cache_write_tokens=0, output_tokens=0,
                           tool_calls=meta.calls, cost_usd=0, latency_ms=ms,
                           tools=("ww:%s,arm:%s" % (action, arm))[:500], categories=",".join(meta.categories)[:200],
                           ww_arm=arm))
    if step != "context":
        _ww_track(user, whole_wedding.KIND if step == "proposal" else "ww_" + step, arm, paid, access, ww_action=action,
                  counted=spent, counted_as_free=bool(counted_free), detail=detail, model_calls=0,
                  tool_calls=meta.calls if meta else 0, latency_s=round(ms / 1000.0, 1),
                  categories=meta.categories if meta else [],
                  rows=len((widgets[0].get("rows") if widgets else None) or []),
                  **{"ww_" + k: v for k, v in ((meta.ms if meta else {}) or {}).items()},
                  **_search_props(user, search))
    if meta:   # per-step timing in the Railway log, like the opening's reuse line
        print("ww proposal user=%s action=%s detail=%s calls=%d counted=%s ms=%s" % (
            user.get("id"), action, detail, meta.calls, spent, meta.ms))
    proposal = next((w for w in result["widgets"] if isinstance(w, dict) and w.get("type") == whole_wedding.PROPOSAL), None)
    if proposal:
        _ww_remember(user["id"], chat["id"], proposal)
    out = dict(result, paid=paid, has_access=access,
               **_counters("refine", paid, rows, counted_free, feedback_given, access, spent=spent))

    def persist():
        xano.add_message(chat["id"], "user", say)
        xano.add_message(chat["id"], "assistant", out["text"], _stored_cards(out), [])
        xano.touch_chat(chat)
        sheet_log.event(user, "Whole wedding: %s" % (action if step == "proposal" else step), say, out.get("text"),
                        chat["id"], None, None, "" if out.get("widgets") else sheet_log.flag_of(out), ms, voice=_voice_of(body))
    background.add_task(persist)
    return _public(photo_first.strip(out) if config.PHOTO_FIRST else out, chat_id=chat["id"])   # whole wedding: not photo-first


class WwAddBody(BaseModel):
    chat_id: int = 0
    slots: list[str] = []        # the proposal rows to add, by slot ("Venue", "Photography", ...)
    all: bool = False            # "Add all to My wedding"


def _ww_assigned(user):
    if not whole_wedding.assigned(user.get("id")):
        raise HTTPException(404, {"status": "off"})


def _ww_chat_proposal(user, chat_id):
    """The proposal the SERVER holds for this chat, as this account may see it today (_ww_entitled)."""
    w = _ww_recall(user["id"], chat_id)
    if w is None and chat_id:
        chat = xano.get_chat(user["id"], chat_id)
        if not chat:
            raise HTTPException(404, "conversation not found")
        w = whole_wedding.latest_proposal(xano.get_messages(chat["id"]))
    return _ww_entitled(w, _detail(xano.beta_member(user), xano.has_paid_access(user)), _ww_reader(user))


def _ww_rows_added(widget, view):
    rows = whole_wedding.mark_added([dict(r) for r in (widget or {}).get("rows") or []], view)
    return {r["slot"]: bool(r.get("added")) for r in rows if r.get("slot")}


@app.post("/rec/ww/add")
def ww_add(body: WwAddBody, authorization: str = Header(None)):
    """"Add to My wedding" / "Add all" on a proposal: table-33 rows, Selected false ("still deciding") - the store the
    My wedding screen reads. The rows come from the proposal the SERVER holds for this chat, never from the page. No
    model call, never counted (like POST /rec/tool); respects the kill switch."""
    token, user = _auth(authorization)
    _assistant_guard(user, "ww_add", body.chat_id)
    _ww_assigned(user)
    if config.KILL_SWITCH:
        raise HTTPException(503, {"status": "killed"})
    if not wedding.ENABLED:
        raise HTTPException(503, {"status": "off"})
    widget = _ww_chat_proposal(user, body.chat_id)
    if not widget:
        raise HTTPException(409, {"status": "no_proposal"})
    paid, access = xano.beta_member(user), xano.has_paid_access(user)
    if _detail(paid, access) != "full":
        # A couple without full figures can never copy a vendor-derived number out, whatever card the chat holds:
        # every such row is locked here (again) and a locked row is stored with no amount (whole_wedding.package_ops).
        widget = free_mode.proposal(widget)
    slots = "all" if body.all else [s for s in body.slots if s in whole_wedding.SLOT_KEYS]
    labels = dict(whole_wedding.SLOTS)
    new, changed = [], []
    with _ww_writing(user["id"]):      # a second "Add all" waits, then finds the first one's rows and writes nothing
        ops = whole_wedding.package_ops(user["id"], widget, slots, xano.user_packages(token, user["id"]))
        for op, slot, row, item in ops:
            if op != "add":
                # replace / refresh: the flow's own untouched row is rewritten in place (never deleted, never a
                # row the couple made, booked or edited - whole_wedding.flow_owned). Gone meanwhile -> a plain add.
                ok = xano.package_update(user["id"], item["id"], {
                    "vendor_name": row["vendor_name"], "Package_Name": row["Package_Name"],
                    "vendor_id": row.get("vendor_id", "")}, price=row["total_cost"], paid=0)
                if not ok:
                    op = "add"
            if op == "add":
                xano.package_add(row)
            if op != "refresh":
                new.append((slot, row))
            changed.append(("Added: %s - %s" % (labels[slot], row["vendor_name"])) if op == "add" else
                           ("Replaced: %s - now %s (was %s)" % (labels[slot], row["vendor_name"], item.get("vendor_name") or ""))
                           if op == "replace" else ("Updated: %s - %s" % (labels[slot], row["vendor_name"])))
        view = _ww_view(token, user)
    summary = whole_wedding.add_summary(ops)       # mixed adds / replaces / updates: one honest line for the strip
    if summary:
        changed = [summary]
    arm = whole_wedding.arm(user["id"])
    _ww_track(user, "ww_add", arm, paid, access, slots=[s for s, _ in new], n_added=len(new), add_all=bool(body.all),
              chat_id=int(body.chat_id or 0), with_amount=sum(1 for _, r in new if r["total_cost"]),
              n_replaced=sum(1 for op, *_ in ops if op == "replace"), n_refreshed=sum(1 for op, *_ in ops if op == "refresh"))
    if new:
        sheet_log.event(user, "Added to My wedding (plan)", ", ".join("%s (%s)" % (r["vendor_name"], s) for s, r in new),
                        "", int(body.chat_id or 0), [{"name": r["vendor_name"]} for _, r in new])
    return {"ok": True, "added": [s for s, _ in new], "wedding_status": whole_wedding.strip(view, changed),
            "rows_added": _ww_rows_added(widget, view), "ww": {"arm": arm}}


@app.get("/rec/ww/status")
def ww_status(chat_id: int = 0, authorization: str = Header(None)):
    """The My wedding strip for a chat that shows a proposal (the page calls it when it reopens one): the screen's own
    numbers, and which of the proposal's rows are already in My wedding. Counts nothing."""
    token, user = _auth(authorization)
    if not whole_wedding.assigned(user.get("id")) or not assistant_access.has_assistant(user):
        return {"whole_wedding": False, "wedding_status": None, "rows_added": {}}
    view = _ww_view(token, user)
    widget = _ww_chat_proposal(user, chat_id) if chat_id else None
    return {"whole_wedding": True, "ww_arm": whole_wedding.arm(user["id"]), "wedding_status": whole_wedding.strip(view),
            "rows_added": _ww_rows_added(widget, view) if widget else {}}


class EventBody(BaseModel):
    kind: str = ""            # vendor_click | save | unsave
    vendor_id: str = ""
    vendor_name: str = ""
    chat_id: int = 0


EVENT_ACTIONS = {"vendor_click": "Clicked View vendor", "save": "Saved a vendor", "unsave": "Removed a saved vendor"}


@app.post("/rec/event")
def planner_event(body: EventBody, authorization: str = Header(None)):
    """Card actions only the page sees (owner 2026-11-03: the team's Planner sheet). Logs a sheet row; counts
    nothing, never fails the page (an unknown kind is ignored)."""
    _, user = _auth(authorization)
    action = EVENT_ACTIONS.get((body.kind or "").strip())
    if action:
        name = (body.vendor_name or body.vendor_id or "").strip()[:200]
        sheet_log.event(user, action, name, "", int(body.chat_id or 0), [{"name": name}] if name else None)
    return {"ok": True}


@app.get("/rec/screen")
def screen(response: Response, u: str = ""):
    """Before sign-in is checked: should the page draw the free-question screen for this account id, and which half
    (free_trial.screen). Reads nothing from Xano; never cached. It opens nothing: every question is still decided from the
    signed-in account."""
    response.headers["Cache-Control"] = "no-store"
    return free_trial.screen(u[:12])


@app.get("/rec/status")
def status(authorization: str = Header(None)):
    t0 = time.time()
    _, user = _auth(authorization)
    ms = {"auth": int((time.time() - t0) * 1000)}
    paid = xano.beta_member(user)
    access = xano.has_paid_access(user)
    # The reads run together, each once (they ran one after another: 4.4 to 6.8 s measured 2026-12-28).
    f_rows = _read(xano.user_usage, user["id"], timings=ms, name="usage")
    f_fb = _read(_feedback_given, user["id"], timings=ms, name="feedback") if paid or not config.FOREVER_ONLY else None
    f_mem = _read(_memory_row, user["id"], timings=ms, name="memory")
    f_pick = _read(_pick_status, user, timings=ms, name="pick")
    f_cat = (_read(_saved_by_category, user, timings=ms, name="saved")
             if config.COMPARE_ANY_CATEGORY and compare.arm(user.get("id")) == "compare" else None)
    # Only warms assistant_access's own cache (the payment log); what it answers is asked again below.
    f_access = _read(assistant_access.verdict, user, timings=ms, name="access")
    rows = f_rows.result()
    fb = f_fb.result() if f_fb else True
    memory = f_mem.result()
    pick = f_pick.result()
    by_category = f_cat.result() if f_cat else None
    try:
        f_access.result()
    except Exception as e:      # the real check below decides, exactly as without the warm-up
        print("status access warm-up:", repr(e)[:160])
    beta_left = guards.beta_questions_left(paid, rows, fb)
    free_left = guards.free_refines_left(paid, rows, fb)
    forever_left = guards.forever_left_today(paid, rows, xano.today())
    out = {"paid": paid, "has_access": access, "upsell": "forever", "forever": xano.has_forever(user),
            "beta_questions_left": beta_left, "beta_feedback_after": config.BETA_FEEDBACK_AFTER,
            "forever_only": config.FOREVER_ONLY, "free_mode": not config.FOREVER_ONLY,
            "forever_left_today": forever_left,
            "forever_daily_limit": config.PAID_DAILY_REFINES, "free_limit": config.FREE_REFINES, "free_refines_left": free_left,
            **_tier_fields(paid, access, fb, beta_left, forever_left, free_left,
                           guards.free_feedback_required(paid, rows, fb), rows),
            "enabled": not config.KILL_SWITCH,
            "memory_notes": [n.get("note") for n in memory.get("notes") or [] if n.get("note")],
            "cost_tools_in_chat": config.COST_TOOLS_IN_CHAT,
            # Railway search rollout (2026-10-26): this user's stable bucket, so the split can be checked live.
            "search_arm": railway_search.arm(user.get("id")), "railway_search_pct": config.RAILWAY_SEARCH_PCT,
            # "My wedding" A/B (2026-11-07): this couple's arm; the page shows Add + the plan only when enabled.
            "ab_plan": plan.arm(user.get("id")), "plan_enabled": plan.arm(user.get("id")) == "plan",
            # 2026-11-22 Planner batch: the three flags' live values, so a flip can be read back (plan_ab_pct: real
            # couples see 'Next for your wedding' only when it is > 0; internal accounts always get the plan).
            "flags": {"compare_whatif": config.COMPARE_WHATIF, "plan_next_step": config.PLAN_NEXT_STEP, "free_budget_fit": config.FREE_BUDGET_FIT,
                      "package_totals": config.PACKAGE_TOTALS, "plan_ab_pct": plan.PLAN_AB_PCT},
            # Whole-wedding proposal (2026-11-15): true = this account is assigned; the page shows "Plan my wedding".
            "whole_wedding": whole_wedding.assigned(user.get("id")), "ww_arm": whole_wedding.arm(user.get("id")),
            # Side-by-side compare (2026-11-22): "compare" shows the button; "control" = the test's other half; "off".
            "compare_arm": compare.arm(user.get("id")), **pick,
            # Venue card lines (2026-11-25). Totals only for couples entitled to the venue page's figures (ep230's own rule): a
            # 1-week card can carry a total when REC_BETA_AUDIENCE is "paid".
            "card_facts": config.on_for(config.CARD_FACTS, user.get("id")),
            "card_totals": bool(paid and xano.pi_entitled(user) and config.on_for(config.CARD_TOTALS, user.get("id"))),
            "prefs_asked": prefs.asked(memory.get("notes") or []),
            # Photo-first Assistant + compare in any category (2026-11-26): keys present only when the switch is on.
            **({"photo_first": True} if photo_first.on(user) else {}),
            # Photo-first 50/50 (2026-11-27): this account's arm, 'photo_first' | 'control' | 'off' (switch off or pct 0).
            "photo_first_arm": photo_first.arm(user.get("id")),
            **({"compare_any_category": True, "saved_by_category": by_category}
               if config.COMPARE_ANY_CATEGORY and compare.arm(user.get("id")) == "compare" else {}),
            # REC_ASSISTANT_FOREVER_ONLY (2026-12-13): keys present only while the switch is on; the page reads assistant_locked.
            **assistant_access.status_keys(user), **free_trial.status_override(user, usage=rows)}
    print("status_timing total=%d %s" % (int((time.time() - t0) * 1000), " ".join("%s=%d" % kv for kv in sorted(ms.items()))))
    return out


def _saved_by_category(user):
    try:
        return compare.saved_by_category(xano, user)
    except Exception as e:
        print("saved_by_category:", repr(e)[:160])
        return {}


@app.get("/rec/pickup")
def pickup_state(authorization: str = Header(None)):
    """What the Assistant is working from, for the home screen of a member with something to pick up (pickup.py).
    REC_PICKUP off, or no active plan: 404, as if the route were not there. No model call; nothing is counted."""
    if not config.PICKUP:
        raise HTTPException(404, "not found")
    _, user = _auth(authorization)
    if not xano.has_paid_access(user) or not assistant_access.has_assistant(user):
        raise HTTPException(404, "not found")
    try:
        return pickup.build(user, xano, _memory_row(user["id"]).get("notes") or [], xano.list_chats(user["id"]))
    except Exception as e:
        print("pickup:", repr(e)[:160])
        raise HTTPException(502, {"status": "error"})


@app.get("/health")
def health():
    return {"ok": True, "model": config.MODEL, "enabled": not config.KILL_SWITCH,
            "time": dt.datetime.now(dt.timezone.utc).isoformat(),
            # Pricing cache + warmer (2026-11-02): entries now held, and the last warm-up's counts.
            "pricing_cache": {"entries": len(xano.PRICING_CACHE), "ttl_s": config.PRICING_CACHE_S,
                              "warm": dict(pricing_warm.last)}}


# Read-only MCP prototype (mcp_server.py, 2026-11-15). OFF unless REC_MCP=1: with the flag off nothing here runs, the
# /mcp route does not exist and the `mcp` package is not imported (it need not even be installed).
if config.MCP_ENABLED:
    import mcp_server
    mcp_server.mount(app)
