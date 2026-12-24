"""Vendor-submission review buttons for #tulle-vendors (owner 2026-12-01).

The Xano webhook posts one plain notice per submission ("New Tulle for Vendors submission #56 ..."). A webhook post
can't carry buttons and returns no message id, so the bot adds its own REVIEW CARD: it polls Xano ep249 (read) for new
pending submissions, and posts one card per submission, in the thread under the Xano notice when it can find it
(needs the history scope + channel membership), otherwise as a message in the channel.

  [Approve]  -> one ep252 call (status approved, actor = the clicker)
  [Reject]   -> a small form asks for a reason (the vendor sees it), then one ep252 call (status rejected)
  [Undo]     -> status back to pending, same endpoint
  'applied' is never offered. Nothing changes without a reviewer's click; every click is logged (who, when, from, to).

Every data-changing call goes through vendor_review_core.send_update (the single write, dry run ON by default).
This module never touches Xano directly. Off by default: VENDOR_REVIEW_SLACK=1 turns the polling/cards on.
"""
from __future__ import annotations

import json
import re
import logging
import sys
import threading
import time
from pathlib import Path

import cards
import config

REPO = Path(__file__).resolve().parent.parent
if str(REPO) not in sys.path:                      # the service runs as `cd slack_qa`; the shared core lives at the repo root
    sys.path.append(str(REPO))
import vendor_review_core as core  # noqa: E402

log = logging.getLogger("slack_qa.vendor_review")

ACTION_APPROVE, ACTION_REJECT, ACTION_UNDO = "vr_approve", "vr_reject", "vr_undo"
BP_APPROVE_SENTENCE = "Approve this one from the admin dash, where you choose its Tulle page."
ACTIONS = (ACTION_APPROVE, ACTION_REJECT, ACTION_UNDO)
MODAL_ID = "vr_reject_modal"
NOTE_BLOCK, NOTE_ACTION = "note", "v"


def is_vendor_review(payload: dict) -> bool:
    """True if this interaction belongs here (so interactions.handle can hand it over)."""
    t = payload.get("type")
    if t == "view_submission":
        return (payload.get("view") or {}).get("callback_id") == MODAL_ID
    if t == "block_actions":
        acts = payload.get("actions") or []
        return bool(acts) and acts[0].get("action_id") in ACTIONS
    return False


# --- card state: which submission already has a card, and where ---------------------------------------------------------
class CardStore:
    def __init__(self, path: Path | None = None):
        self.path = path or (config.state_dir() / "vendor_review_cards.json")
        self._lock = threading.Lock()

    def _load(self) -> dict:
        try:
            return json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {}

    def get(self, sid) -> dict | None:
        with self._lock:
            return self._load().get(str(sid))

    def put(self, sid, channel: str, ts: str) -> None:
        with self._lock:
            d = self._load()
            d[str(sid)] = {"channel": channel, "ts": ts}
            tmp = self.path.with_suffix(".tmp")
            tmp.write_text(json.dumps(d, indent=1, sort_keys=True), encoding="utf-8")
            tmp.replace(self.path)


# --- rendering ------------------------------------------------------------------------------------------------------
def _safe_link(url: str, label: str) -> str:
    u = str(url or "").strip()
    if not u.lower().startswith(("http://", "https://")) or any(c in u for c in "<>| \n"):
        return cards.esc(f"{label}: {u}") if u else ""
    return f"<{u}|{cards.esc(label)}>"


def render(sub: dict, account: dict | None = None) -> tuple[str, list[dict]]:
    """(fallback text, blocks). Pending rows get Approve/Reject; decided rows show who/when and an Undo.
    The text never contains the secret (the core never returns it) or an account email."""
    d = core.describe(sub, account)
    sid, status = sub.get("id"), sub.get("status")
    head = f"Review: submission #{sid} - {core.KIND_LABEL.get(sub.get('kind'), sub.get('kind'))}"
    body = cards.esc(core.short_summary(sub, account))
    links = " | ".join(x for x in (_safe_link(u, lab) for lab, u in d["links"]) if x)
    text = f"*{cards.esc(d['title'])}*\n{body}" + (f"\n{links}" if links else "")
    blocks: list[dict] = [
        {"type": "header", "text": {"type": "plain_text", "text": cards.clip(head, cards.MAX_HEADER)}},
        {"type": "section", "text": {"type": "mrkdwn", "text": cards.clip(text, cards.MAX_SECTION)}},
    ]
    if status == "pending":
        buttons = [{"type": "button", "action_id": ACTION_REJECT, "value": str(sid), "style": "danger",
                    "text": {"type": "plain_text", "text": "Reject"}}]
        if sub.get("kind") != "business_profile":          # business profiles are approved on the dash, where the page is chosen
            buttons.insert(0, {"type": "button", "action_id": ACTION_APPROVE, "value": str(sid), "style": "primary",
                               "text": {"type": "plain_text", "text": "Approve"},
                               "confirm": {"title": {"type": "plain_text", "text": "Approve?"},
                                           "text": {"type": "plain_text", "text": f"Mark submission #{sid} approved. This does not publish anything."},
                                           "confirm": {"type": "plain_text", "text": "Approve"}, "deny": {"type": "plain_text", "text": "Cancel"}}})
        blocks.append({"type": "actions", "block_id": f"vr_{sid}", "elements": buttons})
        state = "Waiting for a reviewer. Full answers and history are on the admin dash (Vendor review tab)."
        if sub.get("kind") == "business_profile":
            state += "\n" + BP_APPROVE_SENTENCE
    else:
        by = sub.get("reviewed_by") or "someone"
        when = core.fmt_dt(sub.get("reviewed_at"))
        icon = {"approved": "Approved", "rejected": "Rejected", "applied": "Applied", "withdrawn": "Withdrawn by the vendor"}.get(status, status)
        note = f" Reason: {cards.esc(sub.get('review_note'))}" if sub.get("review_note") and status == "rejected" else ""
        state = f"*{icon}* by {cards.esc(by)} at {when}.{note}"
        if status in core.UNDO_FROM:
            blocks.append({"type": "actions", "block_id": f"vr_{sid}", "elements": [
                {"type": "button", "action_id": ACTION_UNDO, "value": str(sid),
                 "text": {"type": "plain_text", "text": "Undo (back to pending)"}}]})
    blocks.append({"type": "context", "elements": [{"type": "mrkdwn", "text": cards.clip(state, 1500)}]})
    return f"{head}: {cards.esc(d['title'])}", blocks


def reject_modal(sid, channel: str, ts: str) -> dict:
    return {"type": "modal", "callback_id": MODAL_ID,
            "private_metadata": json.dumps({"id": int(sid), "channel": channel, "ts": ts}),
            "title": {"type": "plain_text", "text": f"Reject #{sid}"[:24]},
            "submit": {"type": "plain_text", "text": "Reject"}, "close": {"type": "plain_text", "text": "Cancel"},
            "blocks": [{"type": "input", "block_id": NOTE_BLOCK,
                        "label": {"type": "plain_text", "text": "Reason (the vendor will see this)"},
                        "element": {"type": "plain_text_input", "action_id": NOTE_ACTION, "multiline": True,
                                    "max_length": core.NOTE_MAX}}]}


def _modal_note(payload: dict) -> str:
    v = (((payload.get("view") or {}).get("state") or {}).get("values") or {}).get(NOTE_BLOCK, {}).get(NOTE_ACTION, {})
    return (v.get("value") or "").strip()


def modal_errors(payload: dict) -> dict | None:
    """Synchronous check for app.py: Slack shows these under the field and keeps the form open. None = fine."""
    if payload.get("type") == "view_submission" and (payload.get("view") or {}).get("callback_id") == MODAL_ID:
        if not _modal_note(payload):
            return {NOTE_BLOCK: "Add a short reason. The vendor sees it."}
    return None


# --- the handler ----------------------------------------------------------------------------------------------------------
class VendorReview:
    def __init__(self, slack, store: CardStore | None = None, get=None, post=None, clock=None):
        self.slack = slack
        self.cards = store or CardStore()
        self._get, self._post = get, post             # tests inject the HTTP layer; None = requests
        self.clock = clock or time.time

    # reviewers: who clicked ------------------------------------------------------------------------------------
    def _actor(self, payload: dict) -> str:
        uid = (payload.get("user") or {}).get("id") or ""
        name = ""
        try:
            name = self.slack.user_name(uid)
        except Exception:  # noqa: BLE001
            name = ""
        name = name if name and name != uid else ((payload.get("user") or {}).get("username") or (payload.get("user") or {}).get("name") or "")
        return f"slack:{name or 'unknown'} ({uid})"

    def _tell(self, chan, user, text, thread=None):
        if chan and user:
            self.slack.post_ephemeral(chan, user, text, thread_ts=thread)

    def _redraw(self, channel, ts, row, accounts=None):
        if not (channel and ts and row):
            return
        text, blocks = render(row, (accounts or {}).get(row.get("vendor_account_id")))
        self.slack.update_message(channel, ts, text, blocks)

    # entry point -----------------------------------------------------------------------------------------------------
    def handle(self, payload: dict) -> str:
        if not config.vendor_review_slack():
            return "ignored:vendor-review-off"
        team = (payload.get("team") or {}).get("id") or (payload.get("user") or {}).get("team_id")
        if team and config.team_id() and team != config.team_id():
            return "ignored:external-team"
        user = (payload.get("user") or {}).get("id") or ""
        if payload.get("type") == "view_submission":
            return self._reject_submitted(payload, user)
        act = (payload.get("actions") or [{}])[0]
        aid, sid = act.get("action_id"), act.get("value") or ""
        chan = (payload.get("channel") or {}).get("id") or (payload.get("container") or {}).get("channel_id")
        ts = (payload.get("message") or {}).get("ts") or (payload.get("container") or {}).get("message_ts")
        thread = (payload.get("message") or {}).get("thread_ts")
        if user not in config.vendor_reviewers():
            self._tell(chan, user, "Only vendor reviewers can approve or reject submissions, so nothing happened.", thread)
            return "denied:not-reviewer"
        rec = self.cards.get(sid)
        if rec and rec.get("ts") and ts and rec["ts"] != ts:       # a button value can't be replayed from another message
            return "ignored:message-mismatch"
        if aid == ACTION_REJECT:
            return self._open_reject(payload, sid, chan, ts, thread, user)
        action = "approve" if aid == ACTION_APPROVE else "undo"
        return self._decide(sid, action, "", payload, chan, ts, thread, user)

    def _open_reject(self, payload, sid, chan, ts, thread, user) -> str:
        # Open the form FIRST: Slack's trigger_id dies after ~3 s, and a slow Xano read used to eat that. The row is
        # re-read when the form is submitted (core.decide), so an already-decided row is still refused there.
        res = self.slack.open_view(payload.get("trigger_id") or "", reject_modal(sid, chan, ts))
        if not res.get("ok"):
            self._tell(chan, user, "I couldn't open the reject form. Try again, or use the admin dash.", thread)
            return "error:open-view"
        return "modal:opened"

    def _reject_submitted(self, payload, user) -> str:
        if user not in config.vendor_reviewers():
            return "denied:not-reviewer"
        try:
            meta = json.loads((payload.get("view") or {}).get("private_metadata") or "{}")
        except ValueError:
            return "ignored:bad-metadata"
        note = _modal_note(payload)
        return self._decide(meta.get("id"), "reject", note, payload, meta.get("channel"), meta.get("ts"), None, user)

    def _decide(self, sid, action, note, payload, chan, ts, thread, user) -> str:
        actor = self._actor(payload)
        res = core.decide(sid, action, actor, note, get=self._get, post=self._post, source="slack")
        row = res.get("row")
        if not res["ok"]:
            msg = res["message"]
            if action == "approve" and row and row.get("kind") == "business_profile" and row.get("status") == "pending":
                msg = BP_APPROVE_SENTENCE                        # an old card's Approve button: refused, nothing sent
            self._tell(chan, user, msg, thread)
            if row:
                self._redraw(chan, ts, row)                      # show the real, current state
            return "noop:" + ("already" if row else "missing")
        if res.get("dry_run"):
            self._tell(chan, user, res["message"], thread)       # the card stays actionable; nothing changed
            return f"dry-run:{action}"
        if res.get("changed"):
            fresh, _ = core.fresh_submission(sid, get=self._get)
            if fresh is None:                                    # the write worked; the re-read didn't: draw what we know
                fresh = dict(row or {}, status=core.ACTION_STATUS[action], reviewed_by=actor, review_note=note)
            self._redraw(chan, ts, fresh)
            return f"done:{action}"
        self._tell(chan, user, res["message"], thread)
        return "error:not-saved"

    # polling: one card per new pending submission ----------------------------------------------------------------------
    def _posted_ids(self) -> set:
        """Submission ids this object has already posted a card for (in memory; backs up the card store on disk)."""
        if not hasattr(self, "_posted_mem"):
            self._posted_mem = set()
        return self._posted_mem

    def find_notice_ts(self, channel: str, sid) -> str | None:
        """ts of Xano's own notice for this submission, so the card can sit in its thread. Fail-soft: [] without the history scope."""
        needle = re.compile(rf"vendor_submission #{re.escape(str(sid))}(?!\d)")
        try:
            for m in self.slack.history(channel, limit=100, days=3):
                if needle.search(m.get("text") or "") and m.get("thread_ts", m.get("ts")) == m.get("ts"):
                    return m.get("ts")
        except Exception:  # noqa: BLE001
            return None
        return None

    def poll(self) -> list[str]:
        """Post a card for each new pending submission (kinds business_profile / venue_intel, newer than MAX_AGE_H),
        at most VENDOR_REVIEW_MAX_CARDS per call. Returns the ids posted."""
        if not config.vendor_review_slack():
            return []
        q = core.fetch_queue("pending", get=self._get)
        if q is None:
            return []
        channel, posted = config.vendor_review_channel(), []
        horizon = (self.clock() - config.vendor_review_max_age_h() * 3600) * 1000
        for sub in sorted(q["submissions"], key=lambda s: s.get("created_at") or 0):
            if len(posted) >= config.vendor_review_max_cards():
                break
            if sub.get("status") != "pending" or sub.get("kind") not in core.REVIEW_KINDS:
                continue
            if (sub.get("created_at") or 0) < horizon or self.cards.get(sub["id"]) or sub["id"] in self._posted_ids():
                continue
            try:
                text, blocks = render(sub, q["accounts"].get(sub.get("vendor_account_id")))
            except Exception as e:  # noqa: BLE001 - one malformed submission must not block cards for the others
                log.error("vendor review card %s could not be built: %s", sub.get("id"), type(e).__name__)
                continue
            if cards.validate(blocks):
                log.error("vendor review card %s invalid: %s", sub["id"], cards.validate(blocks))
                continue
            res = self.slack.post_blocks(channel, text, blocks, thread_ts=self.find_notice_ts(channel, sub["id"]))
            if res.get("ok"):
                self._posted_ids().add(sub["id"])          # remembered in memory first, so a failed save cannot re-post
                posted.append(str(sub["id"]))
                try:
                    self.cards.put(sub["id"], res.get("channel") or channel, res.get("ts"))
                except Exception as e:  # noqa: BLE001
                    log.error("vendor review: card %s posted but not saved (%s); stopping this poll", sub["id"], type(e).__name__)
                    break
            else:
                log.warning("vendor review card %s not posted: %s", sub["id"], res.get("error"))
        return posted
