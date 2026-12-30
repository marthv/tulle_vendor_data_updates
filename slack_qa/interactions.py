"""Slack interactivity (button clicks on proposal cards).

app.py verifies the Slack signature and acks within 3 s; handle() runs in the background:
  1. only tb_approve / tb_reject / tb_undo / tb_recheck from this workspace are considered,
  2. the clicker must be in QA_APPROVERS (else an ephemeral "only approvers can apply this", nothing changes),
  3. a compare-and-set on the stored status makes double clicks and Slack retries no-ops,
  4. the card is updated to "Applying…", the applier runs (dry run if the proposal was created under dry run), the
     card shows the outcome + who approved. A timeout / 5xx is "unknown": the card says so and offers Re-check.
"""
from __future__ import annotations

import json
import logging
import threading
import time
from datetime import datetime, timezone
from urllib.parse import parse_qs

import appliers
import cards
import config
from proposals import Store

log = logging.getLogger("slack_qa.interactions")
ACTIONS = (cards.ACTION_APPROVE, cards.ACTION_REJECT, cards.ACTION_UNDO, cards.ACTION_RECHECK, cards.ACTION_REBUILD, cards.ACTION_DETAILS,
           cards.ACTION_PDF_HIDE, cards.ACTION_PDF_KEEP, cards.ACTION_PDF_RECHECK, cards.ACTION_PRICE_RECHECK,
           cards.ACTION_SWAP, cards.ACTION_ALLOW, cards.ACTION_QUEUE_CANCEL, cards.ACTION_QUEUE_RESUME, cards.ACTION_LIST_APPROVE,
           cards.ACTION_SWEEP_ALL, cards.ACTION_SWEEP_ONE, cards.ACTION_SWEEP_DISMISS, cards.ACTION_SWEEP_NO,
           "tb_wp_edit", "tb_wp_pick", "tb_loc_edit")


def _took(text, t0: float) -> str:
    return f"{str(text or '').rstrip()} Took {max(1, round(time.monotonic() - t0))} s."


def _age(iso) -> float:
    try:
        return (datetime.now(timezone.utc) - datetime.fromisoformat(str(iso))).total_seconds()
    except (TypeError, ValueError):
        return 0.0


QUEUE_RETRY_S = 60

CANT_RETRY_S = (120, 300, 900)       # MERGE_QUEUE_KEEP_GOING: waits before a pre-merge check that could not run is tried again; then a person is asked


def fingerprint_price(payload: dict) -> list:
    """The price part of proposals.fingerprint for this payload (what an approval is compared with)."""
    from proposals import fingerprint
    return fingerprint(payload)["price"]

def _sent_since(marker: dict, p: dict) -> bool:
    """True when this card was sent (moved to "applying") after the turn that left `marker` began. A marker without the stored
    time was written by older code: then the send time is compared with the turn's start, and a tie counts as sent."""
    at = str(p.get("decided_at") or "")
    if "decided_at" in marker:
        return at != str(marker.get("decided_at") or "")
    return bool(at) and at >= str(marker.get("at") or "~")


PIN_RECHECK_S = 600          # while merging is off for drift: how often the live functions are looked at again
NOT_APPROVER = "Only approvers can apply or reject Tulle Bot changes, so nothing happened."
FIXED_WARN = "no --full manifest on both sides: changes to rows that reference neither listing were NOT checked"   # owner 2026-11-28: the one warning that never pauses


def quiet_reason(now: datetime | None = None) -> str:
    """'' or why no merge may start right now (MERGE_QUIET_WINDOWS, UTC, end exclusive)."""
    now = now or datetime.now(timezone.utc)
    mins = now.hour * 60 + now.minute
    for a, b, label in config.merge_quiet_windows():
        try:
            ah, am = a.split(":")
            bh, bm = b.split(":")
            if ah == "*" or bh == "*":
                if int(am) <= now.minute < int(bm):
                    return f"no merges start during {label} (:{int(am):02d}-:{int(bm):02d} past the hour, UTC)"
            elif int(ah) * 60 + int(am) <= mins < int(bh) * 60 + int(bm):
                return f"no merges start during {label} ({a}-{b} UTC)"
        except ValueError:
            log.warning("bad MERGE_QUIET_WINDOWS entry %s-%s", a, b)
    return ""


def parse_body(body: bytes) -> dict | None:
    try:
        form = parse_qs(body.decode("utf-8"), strict_parsing=False)
        raw = (form.get("payload") or [""])[0]
        return json.loads(raw) if raw else None
    except (ValueError, UnicodeDecodeError):
        return None


def _pdf_report_status(p):
    import wrong_pdf
    return wrong_pdf.status(p["payload"])


def _location_status(p):
    import data_fix
    return data_fix.status(p["payload"])


def _status_fns():
    return {"merge": lambda p: appliers.merge_status(p["payload"], p["id"]),
            "vendor_edit": lambda p: appliers.vendor_edit_status(p["payload"]),
            "task": lambda p: appliers.task_status(p["payload"], p["id"]),
            "visibility": lambda p: appliers.visibility_status(p["payload"]),
            "pdf_hide": lambda p: appliers.pdf_hide_status(p["payload"], p["id"]),
            "pdf_report": _pdf_report_status,
            "location_fix": _location_status}


class Interactions:
    def __init__(self, slack=None, store: Store | None = None, apply_fns: dict | None = None,
                 status_fns: dict | None = None, sweep: bool = True, xano=None, checker=None, list_proposer=None,
                 list_lookup=None):
        if slack is None:
            from slack_api import Slack
            slack = Slack()
        self.slack = slack
        self._xano = xano
        self._checker = checker                        # the independent after-merge checker (batch_checker.Checker); lazy
        self.store = store or Store()
        self.apply_fns = apply_fns or appliers.APPLIERS
        self.status_fns = status_fns or _status_fns()
        self._pump_lock = threading.Lock()             # one queue runner at a time (sweeper thread or a click's thread)
        self._verifying_local: set = set()             # cards this process is checking right now (a stored note with no entry here = a restart mid-check)
        self._inflight: set = set()                    # cards the pump has taken off the queue and is working on (pre-check window)
        self._recover_lock = threading.Lock()
        self._timing: dict = {}                        # card id -> phase seconds of the merge in flight (merge_timing.py)
        self._capture = threading.local()              # a queued run collects what it would have told the approver
        self._mute = threading.local()                 # a merge list approves hundreds of cards: their ephemeral notes are kept, not sent
        self.list_proposer = list_proposer             # Bot._propose_merge: how a merge list makes a card (merge_lists.py)
        self._lists = None
        self._detractor = None
        self._list_lookup = list_lookup
        self.clock = lambda: datetime.now(timezone.utc)
        if sweep:
            self.sweep()

    @property
    def detractor(self):
        if self._detractor is None:
            from detractor import Replies
            self._detractor = Replies(self.slack)
        return self._detractor

    @property
    def lists(self):
        if self._lists is None:
            import merge_lists
            self._lists = merge_lists.ListRunner(self, lookup=self._list_lookup)
        return self._lists

    def sweep(self) -> list[str]:
        """Cards left applying / undoing by a restart become 'unknown' (Re-check). app.py runs this in the background at
        start-up and every minute, never on the request that has to answer Slack within 3 s."""
        hit = self.store.sweep_stale(config.stale_apply_min())
        for pid in hit:
            self._refresh(self.store.get(pid))
        self._recover_restart()            # a check cut off by a restart is announced even when nothing is queued (QA 11-28 round 3)
        return hit

    def handle_safe(self, payload: dict) -> str:
        try:
            import dedupe_sweep
            with dedupe_sweep.person_click():          # a running duplicate sweep waits for a person's click (F6)
                out = self.handle(payload)
        except Exception:  # noqa: BLE001 - background task
            log.exception("interaction failed")
            out = "error"
            try:
                self._ephemeral((payload.get("channel") or {}).get("id"), (payload.get("user") or {}).get("id") or "",
                                "Something went wrong handling that click. Look at the card before trying again.",
                                (payload.get("message") or {}).get("thread_ts"))
            except Exception:  # noqa: BLE001
                log.exception("could not tell the approver")
        log.info("interaction -> %s", out)
        return out

    def handle(self, payload: dict) -> str:
        import vendor_review                          # vendor submission review buttons (own flag, own reviewers, own log)
        if vendor_review.is_vendor_review(payload):
            return vendor_review.VendorReview(self.slack).handle(payload)
        if payload.get("type") != "block_actions":
            return f"ignored:type:{payload.get('type')}"
        team = (payload.get("team") or {}).get("id") or (payload.get("user") or {}).get("team_id")
        if team and config.team_id() and team != config.team_id():
            return "ignored:external-team"
        acts = payload.get("actions") or []
        if not acts:
            return "ignored:no-action"
        act = acts[0]
        aid, pid = act.get("action_id"), act.get("value") or ""
        if aid and aid.startswith(("tb_em_", "tb_call_")):    # BOT_OPEN cards: REPLY_APPROVERS
            who = (payload.get("user") or {}).get("id") or ""
            box = payload.get("container") or {}
            chan = (payload.get("channel") or {}).get("id") or box.get("channel_id")
            ts = (payload.get("message") or {}).get("ts") or box.get("message_ts")
            thread = (payload.get("message") or {}).get("thread_ts") or box.get("thread_ts")
            if aid.startswith("tb_call_"):
                import open_asks
                return open_asks.call_click(self.slack, aid, pid, who, chan, ts, thread)
            from couple_email import Emails
            return Emails(self.slack).click(aid, pid, who, chan, ts, thread)
        if aid and aid.startswith("tb_dr_"):                  # a reply to a low rating: its own approver list (REPLY_APPROVERS)
            return self.detractor.click(aid, pid, (payload.get("user") or {}).get("id") or "",
                                        (payload.get("channel") or {}).get("id") or (payload.get("container") or {}).get("channel_id"),
                                        (payload.get("message") or {}).get("ts") or (payload.get("container") or {}).get("message_ts"),
                                        (payload.get("message") or {}).get("thread_ts") or (payload.get("container") or {}).get("thread_ts"))
        if aid and aid.startswith(cards.ACTION_SWAP + ":"):   # "tb_swap:2": one id per button, same action
            aid = cards.ACTION_SWAP
        for base in (cards.ACTION_SWEEP_ONE, cards.ACTION_SWEEP_NO, "tb_wp_pick"):   # "tb_sweep_one:7": Slack needs a different id per button in a message
            if aid and aid.startswith(base + ":"):
                aid = base
        pid, _, flag_n = pid.partition("|")             # "<id>|<n>" only on the duplicate-PDF buttons
        import asked_for
        if aid in asked_for.ACTIONS:                    # the held names in the owner's own DM
            return self._asked_for(payload, aid, pid)
        if aid not in ACTIONS:
            return f"ignored:action:{aid}"
        user = (payload.get("user") or {}).get("id") or ""
        chan = (payload.get("channel") or {}).get("id") or (payload.get("container") or {}).get("channel_id")
        msg_ts = (payload.get("message") or {}).get("ts") or (payload.get("container") or {}).get("message_ts")
        thread = (payload.get("message") or {}).get("thread_ts")
        if aid == cards.ACTION_DETAILS:                 # read-only: anyone in the workspace may open it
            return self._details(pid, user, chan, msg_ts, thread)
        if user not in config.approvers():
            self._ephemeral(chan, user, NOT_APPROVER, thread)
            return "denied:not-approver"
        if aid == cards.ACTION_QUEUE_RESUME:
            return self._resume(user, chan, thread)
        if aid == cards.ACTION_LIST_APPROVE:
            return self._list_approve(pid, user, chan, msg_ts, thread)
        if aid in (cards.ACTION_SWEEP_ALL, cards.ACTION_SWEEP_ONE, cards.ACTION_SWEEP_DISMISS, cards.ACTION_SWEEP_NO):
            import dedupe_sweep
            return dedupe_sweep.handle(self, aid, pid, flag_n, user, chan, msg_ts, thread)
        p = self.store.get(pid)
        if not p:
            self._ephemeral(chan, user, "I can't find that proposal any more.", thread)
            return "missing"
        if aid == "tb_wp_pick":                                  # pressed on the file list under the card, not on the card
            if not config.feedback_wrong_pdf() or msg_ts != (p.get("payload") or {}).get("chooser_ts"):
                return "ignored:message-mismatch"
            import wrong_pdf
            return wrong_pdf.pick(self, p, flag_n, user, chan)
        if p.get("ts") and msg_ts and p.get("ts") != msg_ts:     # a card's id can't be replayed from another message
            return "ignored:message-mismatch"
        if p.get("status") in ("applying", "undoing") and _age(p.get("status_at")) > config.stale_apply_min() * 60:
            self.sweep()                                          # a click always recovers a stuck card
            p = self.store.get(pid)
        if aid in (cards.ACTION_PDF_HIDE, cards.ACTION_PDF_KEEP):
            return self._pdf_choice(p, flag_n, "hide" if aid == cards.ACTION_PDF_HIDE else "keep", user, chan, thread)
        if aid == cards.ACTION_PDF_RECHECK:
            return self._pdf_recheck(p, user, chan, thread)
        if aid == cards.ACTION_PRICE_RECHECK:
            return self._price(p["id"], user, chan, thread) if p.get("kind") == "merge" else "ignored:price"
        if aid == cards.ACTION_ALLOW:
            p2, why = self.store.set_allow(p["id"], flag_n, user)
            if why:
                self._ephemeral(chan, user, why, thread)
                return "noop:allow"
            self._refresh(p2)
            return "allow:" + ("on" if p2["payload"]["allow"].get(flag_n) else "off")
        if aid == cards.ACTION_SWAP:
            return self._swap(p, flag_n, user, chan, thread)
        if aid == "tb_wp_edit":
            if p.get("kind") != "pdf_report" or not config.feedback_wrong_pdf():
                return "ignored:edit"
            import wrong_pdf
            return wrong_pdf.chooser(self, p, chan, thread)
        if aid == "tb_loc_edit":
            if p.get("kind") != "location_fix" or not config.feedback_location_fix():
                return "ignored:edit"
            import data_fix
            return data_fix.edit_help(self, p, chan, thread)
        if p.get("kind") == "price_report" and aid != cards.ACTION_REJECT:
            return "ignored:price-is-propose-only"
        if p.get("kind") in ("pdf_report", "location_fix") and aid == cards.ACTION_APPROVE:
            return self._approve_report(p, user, chan, thread)
        if aid == cards.ACTION_REJECT:
            return self._reject(p, user, chan, thread)
        if aid == cards.ACTION_UNDO:
            return self._undo(p, user, chan, thread)
        if aid == cards.ACTION_RECHECK:
            return self._recheck(p, user, chan, thread)
        if aid == cards.ACTION_REBUILD:
            return self._rebuild(p, user, chan, thread)
        if aid == cards.ACTION_QUEUE_CANCEL:
            return self._cancel(p, user, chan, thread)
        return self._approve(p, user, chan, thread, act.get("block_id") or "")

    def _approve_report(self, p, user, chan, thread) -> str:
        import wrong_pdf
        if p.get("status") != "pending":
            self._ephemeral(chan, user, f"That one is already {p.get('status')}.", thread)
            return "noop:" + str(p.get("status"))
        if p.get("kind") == "location_fix":
            import data_fix
            why = data_fix.approve_gate(self, p)
        else:
            why = wrong_pdf.approve_gate(self, p)
        if why:
            self._ephemeral(chan, user, why, thread)
            return "refused:wrong-pdf" if p.get("kind") == "pdf_report" else "refused:location"
        out = self._approve(p, user, chan, thread)
        if out == "approved:applied":
            self.store.audit("apply", self.store.get(p["id"]), user)
        self._say_result(self.store.get(p["id"]), chan)
        return out

    def _say_result(self, p, chan) -> None:
        """One result line in the report's thread; the Undo button is on the card."""
        if p and p.get("status") in ("applied", "undone"):
            more = " Undo is on the card above." if p["status"] == "applied" else ""
            self.slack.post_message(chan, f"{p.get('result_text', '')}{more}", thread_ts=p.get("thread_ts") or p.get("ts"),
                                    sanitize=True)

    def _asked_for(self, payload: dict, aid: str, hid: str) -> str:
        """Show / Keep private on a held asked-for name. The owner only; it changes what the next weekly list says."""
        import asked_for
        user = (payload.get("user") or {}).get("id") or ""
        chan = (payload.get("channel") or {}).get("id") or (payload.get("container") or {}).get("channel_id")
        msg = payload.get("message") or {}
        if user != config.owner_user_id():
            self._ephemeral(chan, user, "Only the owner can answer these, so nothing happened.", msg.get("thread_ts"))
            return "denied:not-owner"
        said = asked_for.answer(self.store, aid, hid)
        if not said:
            self._ephemeral(chan, user, "I don't have that name any more. It comes back on the next list if it is still "
                                        "asked for.", msg.get("thread_ts"))
            return "asked:unknown"
        if chan and msg.get("ts") and msg.get("blocks"):
            blocks = [{"type": "context", "block_id": f"afa:{hid}", "elements": [{"type": "mrkdwn", "text": said}]}
                      if b.get("block_id") == f"afa:{hid}" else b for b in msg["blocks"]]
            self.slack.update_message(chan, msg["ts"], msg.get("text") or "Asked-for names", blocks)
        return "asked:" + ("yes" if aid == asked_for.ACTION_YES else "no")

    # --- duplicate PDFs --------------------------------------------------------------------------------------
    @property
    def xano(self):
        if self._xano is None:
            from xano_ro import ReadOnlyXano
            self._xano = ReadOnlyXano(cache_ttl=0)
        return self._xano

    def _pdf_choice(self, p, flag_n, choice, user, chan, thread) -> str:
        p2, why = self.store.set_pdf_choice(p["id"], int(flag_n) if flag_n.isdigit() else -1, choice, user)
        if why:
            self._ephemeral(chan, user, why, thread)
            return "noop:pdf"
        self._price(p["id"], user, chan, thread)        # hiding can change which PDF stays Primary, so the price too
        return f"pdf:{choice}"

    # --- price -------------------------------------------------------------------------------------------------
    def _price(self, pid, user, chan, thread) -> str:
        """Recompute the price and redraw. While it runs the card has no Approve button."""
        import merge_checks
        p = self.store.get(pid)
        p, why = self.store.set_price(pid, merge_checks.computing((p or {}).get("payload") or {}))
        if why:
            self._ephemeral(chan, user, why, thread)
            return "noop:price"
        self._refresh(p)
        pl = p["payload"]
        ans = merge_checks.price(self.xano, pl)
        ans["touching"] = merge_checks.touching(self.store, pid, pl)
        p, why = self.store.set_price(pid, ans, only_if=lambda now: merge_checks.current(dict(now, price=ans)))
        if why:                                 # another click changed the choices: its own recompute redraws the card
            return "price:superseded"
        self._refresh(p)
        return "price:" + ("alert" if ans.get("alert") else "ok")

    def _rules(self, pl) -> str:
        """The scan's rules again, on what the card shows AND on rows read live just now ("" = fine). A suggested pair (scan,
        'find duplicates', #feedback) must pass all of them; a pair someone named must pass the hard ones (state, place,
        hidden without an OK, gold)."""
        import dedupe
        import xano_search
        snaps = pl.get("snapshots") or {}
        vids = [str(v) for v in [pl.get("survivor")] + list(pl.get("losers") or []) if v]
        if not snaps:
            return ""                                  # appliers.merge refuses a card without its records
        try:
            rows = {str(r.get("Vendor_ID")): r for r in xano_search.search(self.xano, 11, "Vendor_ID", vids)}
        except Exception as e:  # noqa: BLE001
            log.warning("live listings not read: %s", type(e).__name__)
            return "I couldn't re-read the listings just now. Try again in a few minutes."
        if set(rows) != set(vids):
            return "one of these listings doesn't exist any more. Ask for a fresh card."
        refs = type("R", (), {"xano": self.xano, "pdf_names": {}})()
        for members in ([snaps[v] for v in vids if v in snaps], [rows[v] for v in vids]):
            why = dedupe.hard_conflict(members, vids[0], pl.get("allow") or {})
            if why:
                return why
            if pl.get("origin") != "named":
                try:
                    dedupe.check_suggestion(members, refs)
                except dedupe.Held as e:
                    return (f"this pair no longer passes the scan's checks ({e}). If they really are the same, ask for it by "
                            "name: that makes a card with the warnings on it.")
        return ""

    def _price_gate(self, p, user, chan, thread, block_id) -> str | None:
        """The approver must have seen the current price answer, and it must still be true right now."""
        import listing_compare
        import merge_checks
        pl = p.get("payload") or {}
        if not pl.get("snapshots"):
            return None
        if not merge_checks.current(pl):
            self._price(p["id"], user, chan, thread)
            self._ephemeral(chan, user, "I've worked out the price couples would see and added it to this card. Have a "
                                        "look, then press Approve again.", thread)
            return "price:shown-first"
        if not listing_compare.preview_state(pl):
            had = bool(((pl["price"].get("preview") or {}).get("current_state")))
            if not had:
                self._price(p["id"], user, chan, thread)          # try Xano's preview once more; the card is redrawn
            self._ephemeral(chan, user, "Nothing was merged: one of these listings changed while the card was being made. "
                                        "Ask for a fresh card." if had else
                            "Nothing was merged: I didn't have Xano's preview of this merge. I've asked for it again; have a "
                            "look at the card, then press Approve again.", thread)
            return "price:no-preview"
        wrong = listing_compare.primary_mismatch(pl)
        if wrong:
            self._ephemeral(chan, user, f"Nothing was merged: {wrong}", thread)
            return "primary:mismatch"
        hit = merge_checks.touching(self.store, p["id"], pl)
        if hit:
            self._ephemeral(chan, user, "Nothing was merged: " + "; ".join(hit) + ". Finish or undo that merge first.", thread)
            return "price:touching"
        old = pl["price"]
        shown = block_id.split(":")[3] if block_id.count(":") >= 3 else ""
        carried = False
        if block_id.startswith("tb:") and shown != str(old.get("stamp")):
            # K4 on a retry (QA 2026-12-26): the answer on the card is newer than the one the approver clicked, for example because it
            # was accepted at this card's earlier turn and the check then could not run. Same bar as K4, then the live re-read below.
            carried = bool(getattr(self._capture, "turn", False) and config.merge_queue_keep_going() and not self._moved_price_hold(p))
            if not carried:
                self._refresh(p)
                self._ephemeral(chan, user, "The price on this card was updated, so nothing happened. Check it and press "
                                            "Approve again.", thread)
                return "price:stale"
            self._capture.price_now = fingerprint_price(pl)
        from proposals import short_fingerprint
        if not carried and block_id.count(":") >= 4 and block_id.split(":")[4] != short_fingerprint(pl):
            self._refresh(p)
            self._ephemeral(chan, user, "This card was changed, so nothing happened. Check it and press Approve again.", thread)
            return "stale:changed"
        if (not block_id.startswith("tb:") and getattr(self._capture, "turn", False) and config.merge_queue_keep_going()
                and not self._moved_price_hold(p)):
            # an automatic approval has no button: the answer now on the card, if it passes the K4 bar, is the one compared when
            # it is sent (QA round 2: after a restart in the pre-check its retry ended "stale:changed")
            self._capture.price_now = fingerprint_price(pl)
        new = merge_checks.price(self.xano, pl, pv=old.get("preview"))
        new["touching"] = hit
        if not merge_checks.moved(old, new):
            return None
        p2, why = self.store.set_price(p["id"], new, only_if=lambda now: merge_checks.current(dict(now, price=new)))
        self._refresh(p2)
        if not why and p2 and getattr(self._capture, "turn", False) and config.merge_queue_keep_going() and not self._moved_price_hold(p2):
            # K4 (owner 2026-12-26): at its queued turn the answer changed, but couples see no price change (or the pair passes the
            # automatic-merge bar: strict same-venue rule and a headline move under the limit). The new answer is on the card; go on.
            self._capture.price_now = fingerprint_price(p2.get("payload") or {})
            log.info("price answer moved at the queued turn of %s and is still fine: carrying on", p["id"])
            return None
        self._ephemeral(chan, user, "Nothing was merged: the price couples would see changed since this card was shown. "
                                    "Check it and press Approve again.", thread)
        return "price:moved"

    @staticmethod
    def _moved_price_hold(p) -> str:
        """'' = a price answer that changed since the approval is still fine to merge on; else why a person must look.
        Fine = a finished answer with no refusals that either shows no change for couples, or is only a headline move under
        MERGE_AUTO_MAX_PRICE_PCT on a pair that passes the strict same-venue rule (the bar for automatic merges)."""
        import dedupe
        import merge_auto
        pl = p.get("payload") or {}
        pr = pl.get("price")
        if not isinstance(pr, dict) or pr.get("status") != "ok" or pr.get("cant") or pr.get("transient"):
            return "the price could not be worked out"
        if pr.get("refusals"):
            return "Xano would refuse the merge as it stands"
        if not pr.get("alert"):
            return ""
        why = dedupe.strict_identity(list((pl.get("snapshots") or {}).values()))
        if why:
            return "the price couples see changes, and " + why
        return merge_auto.price_ok("price:alert", p)

    # --- swap which listing is kept --------------------------------------------------------------------------------
    def _swap(self, p, n, user, chan, thread) -> str:
        import dedupe
        pl = p.get("payload") or {}
        losers = list(pl.get("losers") or [])
        if p.get("kind") != "merge" or p.get("status") != "pending" or not n.isdigit() or not 1 <= int(n) <= len(losers):
            self._ephemeral(chan, user, "That can't be swapped any more.", thread)
            return "noop:swap"
        keep, vids = losers[int(n) - 1], [pl.get("survivor")] + losers
        try:
            pr = dedupe.rebuild_for_swap(self.xano, vids, keep, pl, p.get("plain") or {})
        except dedupe.Held as e:                # the gold-chip listing can't be the one that's retired
            self._ephemeral(chan, user, f"I can't swap these: {e}", thread)
            return "swap:refused"
        except Exception as e:  # noqa: BLE001 - nothing has changed yet
            log.warning("swap failed: %s", type(e).__name__)
            self._ephemeral(chan, user, "I couldn't re-read the listings just now, so nothing changed. Try again in a "
                                        "few minutes.", thread)
            return "swap:failed"
        p2, why = self.store.replace_merge(p["id"], pr, user, pl.get("survivor"))
        if why:
            self._ephemeral(chan, user, why, thread)
            return "noop:swap"
        self._price(p["id"], user, chan, thread)
        return "swapped"

    def _pdf_recheck(self, p, user, chan, thread) -> str:
        import pdf_dupes
        pl = p.get("payload") or {}
        if p.get("kind") != "merge" or (pl.get("pdf_check") or {}).get("status") == "ok":
            return "noop:pdf-recheck"          # a finished check (and its choices) is never replaced by a click
        p2, why = self.store.set_pdf_check(p["id"], pdf_dupes.safe_check(self.xano, pl.get("survivor"),
                                                                         pl.get("losers") or []))
        if why:
            self._ephemeral(chan, user, why, thread)
            return "noop:pdf"
        if pl.get("snapshots"):
            self._price(p["id"], user, chan, thread)      # the new check may pre-select a PDF to hide
        else:
            self._refresh(p2)
        return "pdf:rechecked"

    def _pdf_gate(self, p, user, chan, thread, block_id) -> str | None:
        """Before a merge runs: the approver must have seen the PDF result and the current choices, and the PDFs to hide
        must still be as shown. None = go ahead."""
        if p.get("kind") != "merge" or p.get("status") not in ("pending", "dry_run"):
            return None                        # Resume: the choices were fixed when it was first approved
        import pdf_dupes
        from proposals import default_dry_run
        pl = p.get("payload") or {}
        live = not default_dry_run("merge") and (p.get("status") == "dry_run" or not p.get("dry_run", True))
        if not live:
            return None                        # a dry run hides nothing
        if pl.get("snapshots") and (pl.get("pdf_check") or {}).get("status") != "ok":
            # a card from before this check existed, or one whose check failed: the merge is never sent without the
            # PDF list the approver saw (the endpoint compares it, Amendment 2)
            self._pdf_recheck(p, user, chan, thread)
            now = ((self.store.get(p["id"]) or {}).get("payload") or {}).get("pdf_check") or {}
            self._ephemeral(chan, user, "I've run the duplicate-PDF check and added it to this card. Have a look, then "
                                        "press Approve again." if now.get("status") == "ok" else
                            "I still can't read the PDFs on these listings, so nothing was merged. Try again in a few "
                            "minutes.", thread)
            return "pdf:shown-first"
        shown = block_id.split(":")[2] if block_id.count(":") >= 2 else ""
        if block_id.startswith("tb:") and shown != pdf_dupes.version(pl):
            self._refresh(p)
            self._ephemeral(chan, user, "Someone changed an answer on this card, so nothing happened. Check it and "
                                        "press Approve again.", thread)
            return "pdf:stale"
        import listing_compare
        if listing_compare.gold_block(pl):
            self._ephemeral(chan, user, f"Nothing was merged: {listing_compare.gold_block(pl)}", thread)
            return "gold:refused"
        if listing_compare.allow_missing(pl):
            self._ephemeral(chan, user, "Nothing was merged: this card has a *Needs your OK* question that hasn't been "
                                        "answered.", thread)
            return "allow:missing"
        why = self._rules(pl)
        if why:
            self._ephemeral(chan, user, f"Nothing was merged: {why}", thread)
            return "rules:refused"
        why = pdf_dupes.recheck_live(self.xano, pl) if pdf_dupes._chosen(pl) else None
        if why:
            self._ephemeral(chan, user, f"Nothing was merged: {why}. Choose *Keep both* for those PDFs, or try again.",
                            thread)
            return "pdf:changed"
        return self._price_gate(p, user, chan, thread, block_id)

    # --- actions -------------------------------------------------------------------------------------------
    def _reject(self, p, user, chan, thread) -> str:
        p, why = self.store.transition(p["id"], {"pending"}, "rejected", user)
        if why:
            self._ephemeral(chan, user, why, thread)
            return "noop:" + (p or {}).get("status", "missing")
        self._refresh(p)
        return "rejected"

    def _run(self, fn, p, user, **kw) -> dict:
        try:
            return fn(p["payload"], user, p["id"], dry_run=p.get("dry_run", True), **kw)
        except Exception as e:  # noqa: BLE001 - an exception mid-call: we can't know whether it landed
            log.exception("applier %s failed", p["kind"])
            return {"ok": False, "dry_run": False, "unknown": True,
                    "text": f"Something broke mid-way ({type(e).__name__}), so I can't tell whether it applied."}

    def _approve(self, p, user, chan, thread, block_id: str = "", queued: dict | None = None) -> str:
        """Approve (or Resume / Apply for real). `queued`: the card's turn in the approval queue came; its approval's
        block_id and fingerprint are the ones the approver clicked, and the same checks as a click run again, on live data."""
        if queued is not None:
            self._capture.said = []
            # K4 applies only to an approval that carries what the approver clicked (direction, PDFs, OKs): those are compared again when it is sent
            self._capture.turn, self._capture.price_now = isinstance(queued.get("expect"), dict), None
            verifying = self._verify_on()
            self.store.set_meta("merge_queue_sent", "")     # set again only if this turn sends the merge
            if verifying:                      # stored BEFORE anything is sent: a restart mid-check pauses the queue (QA 11-28 #5)
                self._verifying_local.add(p["id"])
                self.store.set_meta("merge_queue_verifying", {"card": p["id"], "at": self.clock().isoformat(timespec="seconds")})
            try:
                out = self._approve_inner(p, user, chan, thread, block_id, queued)
            except BaseException:
                # QA 11-28 K1: an error after the merge was sent but before it was checked must NOT wipe the
                # "checking" note - leave it, so the next sweep pauses the queue ("not checked"). Then re-raise.
                self._capture.said = None
                self._verifying_local.discard(p["id"])
                raise
            finally:
                said, self._capture.said = self._capture.said, None
                self._capture.turn = False
                self.store.clear_checking(p["id"])
                if verifying and p["id"] in self._verifying_local:
                    self._verifying_local.discard(p["id"])
                    self.store.set_meta("merge_queue_verifying", "")
            if not out.startswith(("approved:", "queued", "skipped:")):
                why = " ".join(dict.fromkeys(str(x).strip() for x in said if str(x).strip())) or f"({out})"
                q = self.store.set_queue_note(p["id"], f"*Needs a re-check:* its turn in the queue came, but {why} It was "
                                                       "not merged. Check the card, then press Approve again.")
                self._refresh(q)
                out = "recheck-needed:" + out
            return out
        out = self._approve_inner(p, user, chan, thread, block_id, None)
        if p.get("kind") == "merge" and not out.startswith("queued"):
            self.pump()                    # a merge just finished (or never started): the next queued one may go
        return out

    def _approve_inner(self, p, user, chan, thread, block_id: str, queued: dict | None) -> str:
        was = p.get("status")
        from proposals import default_dry_run, fingerprint, is_void
        if is_void(p):
            p2, why = self.store.transition(p["id"], {"pending", "dry_run"}, "failed", user, result_text=(
                "This card was made before the current merge checks, so it can't be approved. Ask for a fresh card. Nothing "
                "was changed."))
            self._refresh(p2)
            self._ephemeral(chan, user, why or "That card is from before the current checks. Ask for a fresh one.", thread)
            return "void"
        if user == cards.AUTO_USER and p.get("kind") == "merge":
            off = self._auto_switched_off(p) if queued is not None else ""      # owner QA 2026-12-13 (M3): a queued automatic merge never outlives its switch
            if not off:
                off = self._live_identity(p.get("payload") or {})              # N3: the identity bar again, on the live rows, at merge time
            if off:
                if queued is not None:
                    self._release(p)
                q = self.store.set_queue_note(p["id"], f"Not finished: {off} The merge is still half done: Resume merge finishes it, Undo "
                                              "merge puts back what moved." if was == "partial" else
                                              f"Not merged: {off} It is back as an ordinary card for a person to approve.")
                self._refresh(q)
                return "skipped:auto-off" if queued is not None else "held:identity"
        live = p.get("kind") == "merge" and was in ("pending", "dry_run", "partial") and not default_dry_run("merge") \
            and not (was == "pending" and p.get("dry_run", True))
        if live and queued is None:
            # said at once (owner 2026-11-23: nothing showed for 30 s after a press); the card itself turns to "Applying…"
            # as soon as the checks pass
            self._ephemeral(chan, user, "Checking, then merging… (up to a few minutes; the card updates)", thread)
        expect = fingerprint(p.get("payload") or {}) if p.get("kind") == "merge" and was in ("pending", "dry_run") else None
        if queued is not None:
            expect = queued.get("expect")              # what the approver clicked, not what the card is now
        try:
            stop = self._pdf_gate(p, user, chan, thread, block_id)
        except Exception:  # noqa: BLE001 - a check that breaks must be visible, and nothing is sent
            log.exception("approve checks failed")
            self._ephemeral(chan, user, "Could not check this merge, so nothing was sent. Try again in a few minutes; if it "
                                        "keeps happening, tell the owner.", thread)
            return "gate:error"
        if stop:
            return stop
        if queued is not None and isinstance(expect, dict) and getattr(self._capture, "price_now", None):
            expect = dict(expect, price=self._capture.price_now)      # K4: every other choice is still what the approver clicked
            self._capture.price_now = None
        if was == "dry_run" and p.get("kind") == "merge":
            # owner 2026-11-22: a card approved while dry run was on can be applied for real once dry run is off
            # ("Apply for real" button). While dry run is still on there is nothing more to do.
            if default_dry_run(p.get("kind", "")):
                self._ephemeral(chan, user, "This was approved in a dry run, and dry run is still on. It can be applied for "
                                            "real once dry run is switched off.", thread)
                return "noop:dry_run"
            frm, extra = {"dry_run"}, {"dry_run": False}
        elif was == "dry_run":                 # only merges re-read live data at apply time (QA 11-22)
            self._ephemeral(chan, user, "This was approved during the dry run. Ask again to make a fresh card.", thread)
            return "noop:dry_run"
        else:
            frm, extra = {"pending", "partial"}, {}
        if live and queued is None and config.merge_queue():
            wait = self._wait_reason(include_queue=True, exclude=p.get("id"))
            if wait or self._verify_on():      # checks on: even the first merge of a burst goes through the queue, so it is checked
                return self._enqueue(p, user, chan, thread, block_id, expect, frm, wait)
            if not wait:
                self._ephemeral(chan, user, ":warning: MERGE_QUEUE_VERIFY is off: this merge is NOT checked afterwards and the "
                                            "queue will not stop if it goes wrong.", thread)
        checked = live and queued is not None and self._verify_on()
        if checked:                            # the state before the merge, read before anything is sent (owner plan 2026-11-28)
            b = self._check("before", p)
            keep = config.merge_queue_keep_going()
            if keep and not b.get("cant"):
                self.store.set_meta("merge_queue_cant", "")          # the check ran: the "could not run" count starts again
                if self.store.meta("merge_queue_restarts"):
                    self.store.set_meta("merge_queue_restarts", "")  # and so does the count of restarts in the pre-check
            if was == "partial" and not b.get("ok") and not b.get("drift") and (keep or (queued or {}).get("cut")):
                # a half-done merge is never skipped as "nothing was changed": it stays half done (Undo on its card) and the queue pauses
                import plain_msgs as pm
                self._release(p)
                self._pause(pm.paused_ended(pm.venue_name(p), "partial", pm.card_link(self.store.with_thread(p), pm.venue_name(p))), p, chan, thread,
                            detail=f"Details: the check before finishing it did not pass: {str(b.get('text', ''))[:300]}")
                return "approved:partial"
            if not b.get("ok") and not b.get("cant") and (keep or self._in_active_list(p["id"])):
                # owner 2026-11-29: one bad pair never freezes a list. A BEFORE-check failure (nothing was sent) skips this item as
                # "needs a person"; its card stays open and says why, and the list carries on. (An AFTER-check failure, below,
                # still pauses the queue: that merge was applied. A check that COULD NOT RUN (cant: Xano down, timeout, no preview)
                # is not a failure of the pair: it still pauses, below.) K1, owner 2026-12-26: with MERGE_QUEUE_KEEP_GOING the same
                # holds for every queued card, not only a list's.
                import merge_lists as ml
                import plain_msgs as pm
                why = ml.before_fail_card_note(pm.venue_name(p), b)
                self._release(p)
                q = self.store.set_queue_note(p["id"], why)
                self._refresh(q)
                return "skipped:before-failed"
            if not b.get("ok") and b.get("cant") and b.get("pair") and not b.get("drift"):
                # the checker can't check THESE listings (a florist, a listing that is gone): this merge is not sent and needs a
                # person; the others are not affected, so the queue carries on
                import merge_lists as ml
                import plain_msgs as pm
                why = ml.cant_pair_card_note(pm.venue_name(p), b)
                self._release(p)
                q = self.store.set_queue_note(p["id"], why)
                self._refresh(q)
                self._ephemeral(chan, user, why, thread)
                return "skipped:cant-pair"
            if not b.get("ok") and keep and not b.get("drift"):
                # K2 (owner 2026-12-26): the check could not run (Xano slow, a timeout). Nothing was sent. Try again by itself a
                # few times, further apart, before asking a person; the card keeps its place and its approval.
                c = self.store.meta("merge_queue_cant")
                n = (int(c.get("n") or 0) if isinstance(c, dict) and c.get("card") == p["id"] else 0) + 1
                if n <= len(CANT_RETRY_S):
                    from datetime import timedelta
                    self.store.set_meta("merge_queue_cant", {"card": p["id"], "n": n, "text": str(b.get("text", ""))[:200]})
                    self.store.set_meta("merge_queue_retry_at", (self.clock() + timedelta(seconds=CANT_RETRY_S[n - 1]))
                                        .isoformat(timespec="seconds"))
                    self.store.enqueue(p["id"], frm, user, dict(queued, block_id=block_id, expect=expect, was=was,
                                                                channel=chan, thread=thread), front=True)
                    self._refresh_queue()
                    log.info("before-check could not run for %s (try %s of %s): trying again in %s s", p["id"], n, len(CANT_RETRY_S), CANT_RETRY_S[n - 1])
                    return "queued:retry"
                self.store.set_meta("merge_queue_cant", "")          # tried enough: a person is asked, as before
            if not b.get("ok"):
                import plain_msgs as pm
                link = pm.card_link(self.store.with_thread(p), pm.venue_name(p))
                if b.get("drift"):
                    # a live function differs from the expected copy: no merge can be checked. Nothing is sent, the queue and
                    # the approval are kept, and there is no Resume until the bot is updated.
                    self._pause(pm.paused_drift(pm.venue_name(p), b["drift"]), p, chan, thread, kind="drift",
                                detail=f"Details: {str(b.get('text', ''))[:400]}", cancel=True)
                else:
                    self._pause(pm.paused_cant_check(pm.venue_name(p), b.get("text", ""), link), p, chan, thread,
                                detail=f"Details: {str(b.get('text', ''))[:300]}", cancel=not (p.get("ts")))
                q, _why, _pos = self.store.enqueue(p["id"], frm, user, dict(queued, block_id=block_id, expect=expect, was=was,
                                                                            channel=chan, thread=thread), front=True)
                self._refresh_queue()
                return "queued:paused"
        p, why = self.store.transition(p["id"], frm, "applying", user, expect=expect, **extra)
        if why and checked:
            self._release(p or {"id": ""})
        if why == self.store.CHANGED and queued is not None:
            self._ephemeral(chan, user, "the card was changed after it was approved.", thread)
            return "stale:changed"
        if why == self.store.CHANGED:
            self._refresh(p)
            self._ephemeral(chan, user, "Nothing was sent: someone changed this card while your click was being checked. Look "
                                        "at it again, then press Approve.", thread)
            return "stale:changed"
        if why:
            self._ephemeral(chan, user, why, thread)
            return "noop:" + (p or {}).get("status", "missing")
        self._refresh(p)
        fn = self.apply_fns.get(p["kind"])
        t0 = time.monotonic()
        if queued is not None:
            self.store.set_meta("merge_queue_sent", p["id"])         # stored before sending: restart recovery reads this
        res = self._run(fn, p, user) if fn else {"ok": False, "text": f"no applier for {p['kind']}"}
        if res.get("busy") and p["kind"] == "merge" and config.merge_queue():
            # ep578: "Another merge or undo is running right now (...). Nothing was written." -> wait in the queue
            entry = dict(queued or {}, block_id=block_id, expect=expect, was=was, channel=chan, thread=thread)
            q, why, pos = self.store.enqueue(p["id"], {"applying"}, user, entry, front=queued is not None)
            from datetime import timedelta
            self.store.set_meta("merge_queue_retry_at", (self.clock() + timedelta(seconds=QUEUE_RETRY_S))
                                .isoformat(timespec="seconds"))          # ask Xano again in a minute, not on every click
            if checked:
                self._release(p)
            if not why:
                self._refresh_queue()
                if queued is None:
                    self._ephemeral(chan, user, f"Xano is running another merge, so nothing was written. This one is "
                                                f"queued (position {pos}) and will run automatically.", thread)
                return f"queued:{pos}:busy"
        if p["kind"] == "merge" and res.get("ok") and not res.get("dry_run"):
            res = dict(res, text=_took(res.get("text"), t0))
            self._timing.setdefault(p["id"], {})["apply_s"] = round(time.monotonic() - t0, 1)
        if res.get("partial"):
            to = "partial"
        elif res.get("unknown"):
            to = "unknown"
        elif not res.get("ok"):
            to = "failed"
        else:
            to = "dry_run" if res.get("dry_run") else "applied"
        if was == "partial" and to in ("failed", "dry_run"):
            to = "partial"                 # a failed / dry-run Resume leaves the half-done merge resumable + undoable
        p, _ = self.store.transition(p["id"], {"applying"}, to, user, result_text=res.get("text", ""),
                                     result=res.get("result") or {}, unknown_from="applying" if to == "unknown" else None)
        self._refresh(p)
        if checked:
            if to == "applied" and not res.get("dry_run"):
                ok_after = self._verify_after(p, chan, thread)
                self._save_timing(p["id"])
                if not ok_after:
                    return "approved:applied:unverified"
            elif to in ("partial", "unknown", "failed"):      # anything but applied-and-passed stops the queue (QA 11-28 #1)
                self._release(p)
                import plain_msgs as pm
                self._pause(pm.paused_ended(pm.venue_name(p), to, pm.card_link(self.store.with_thread(p), pm.venue_name(p))), p, chan, thread,
                            detail=f"Details: merge result {to}: {str(res.get('text') or '')[:300]}")
            else:
                self._release(p)
        return f"approved:{to}"

    def _auto_switched_off(self, p) -> str:
        """'' = an automatic approval may still run; else why not (MERGE_AUTO re-read now; a sweep item also needs DEDUPE_SWEEP)."""
        if not config.merge_auto():
            return "automatic merging (MERGE_AUTO) was switched off after this was queued."
        if p.get("id") in (self.store.meta("dedupe_sweep_pids") or []) and not config.dedupe_sweep():
            return "the duplicate sweep (DEDUPE_SWEEP) was switched off after this was queued."
        return ""

    def _live_identity(self, pl: dict) -> str:
        """'' = the live rows of this pair still pass dedupe.strict_identity (the bar for automatic merges); else why not. A read that fails holds it."""
        import dedupe
        import xano_search
        vids = [str(v) for v in [pl.get("survivor")] + list(pl.get("losers") or []) if v]
        try:
            rows = xano_search.search(self.xano, 11, "Vendor_ID", vids)
        except Exception as e:  # noqa: BLE001
            return f"the live listings could not be read for the identity check ({type(e).__name__})."
        if {str(r.get("Vendor_ID")) for r in rows} != set(vids):
            return "one of the listings is not in the database any more."
        why = dedupe.strict_identity(rows)
        return (why[0].upper() + why[1:] + " (checked on the live listings).") if why else ""

    def _undo_confirmed(self, p) -> tuple[bool, str]:
        """Read the rows back after an undo (owner QA 2026-12-13, D1): (True, '') only when the live rows show it. A merge undo: every loser
        is back (present, merged_into blank). A PDF-hide undo: every hidden PDF row is visible again (Show_PDF not false)."""
        import xano_search
        try:
            if p.get("kind") == "location_fix":
                import data_fix
                moved = data_fix.not_as(self.xano, p.get("payload") or {}, "old_value")
                return (not moved), (f"not back: {', '.join(moved)}" if moved else "")
            if p.get("kind") == "pdf_report":
                pl = p.get("payload") or {}
                rows = xano_search.search(self.xano, 10, "Vendor_ID", [pl["vendor_id"]])
                back = any(r.get("id") == pl["pdf_row_id"] and r.get("Show_PDF") is not False for r in rows)
                return back, "" if back else "the PDF is still hidden"
            if p.get("kind") == "pdf_hide":
                ids = [str(i) for i in ((p.get("result") or {}).get("hide_pdf_ids") or
                                        [h.get("pdf_id") for h in ((p.get("payload") or {}).get("hide") or [])]) if i]
                vid = str((p.get("payload") or {}).get("vendor_id") or "").strip()
                if not ids or not vid:
                    return False, "no PDF ids or venue to read back"
                # a PDF_ID can sit on more than one table-10 row (7 do): only the row of THIS venue counts (N2)
                rows = {str(r.get("PDF_ID")): r for r in xano_search.search(self.xano, 10, "PDF_ID", ids) if str(r.get("Vendor_ID") or "").strip() == vid}
                bad = [i for i in ids if i not in rows or rows[i].get("Show_PDF") is False]
            else:
                ids = [str(v) for v in ((p.get("payload") or {}).get("losers") or []) if v]
                if not ids:
                    return False, "no listings to read back"
                rows = {str(r.get("Vendor_ID")): r for r in xano_search.search(self.xano, 11, "Vendor_ID", ids)}
                bad = [i for i in ids if i not in rows or str(rows[i].get("merged_into") or "").strip()]
        except Exception as e:  # noqa: BLE001 - a read that fails is "not confirmed", never "undone"
            return False, f"the read-back failed ({type(e).__name__})"
        return (not bad), (f"still not back: {', '.join(bad)}" if bad else "")

    def _undo(self, p, user, chan, thread) -> str:
        if p.get("kind") in ("vendor_edit", "visibility") and p.get("result"):
            return self._undo_listing(p, user, chan, thread)     # only a card that changed something has a result
        if p.get("kind") == "pdf_report" and p.get("status") == "applied":
            import wrong_pdf
            pl = p.get("payload") or {}
            try:
                row = next((r for r in wrong_pdf.pdf_rows(self.xano, pl["vendor_id"]) if r.get("id") == pl["pdf_row_id"]), None)
            except Exception:  # noqa: BLE001
                row = None
            if not row or row.get("Show_PDF") is not False:
                why = ("Undo not done: that PDF is already shown again, or has moved, since this card hid it. Nothing was "
                       "changed.")
                self._note_refused(p, why, chan, user, thread)
                return "undo:refused"
        if p.get("kind") == "location_fix" and p.get("status") == "applied":
            import data_fix
            try:
                moved = data_fix.not_as(self.xano, p.get("payload") or {}, "new_value")
            except Exception:  # noqa: BLE001
                moved = ["the listing (it could not be read)"]
            if moved:
                self._note_refused(p, f"Undo not done: {', '.join(moved)} changed since this card wrote it. Nothing was "
                                      "changed.", chan, user, thread)
                return "undo:refused"
        if p.get("kind") not in ("merge", "pdf_hide", "pdf_report", "location_fix"):
            return "ignored:undo-not-merge"
        was = p.get("status")
        again = was == "undone" and bool((p.get("result") or {}).get("warnings"))      # ep578 v3: undo may be run again
        p, why = self.store.transition(p["id"], {"undone"} if again else {"applied", "partial"}, "undoing", user)
        if why:
            st = (p or {}).get("status")
            self._ephemeral(chan, user, {"undoing": "It's already being undone; the card updates when it's done.",
                                         "undone": "It's already undone."}.get(st, why), thread)
            return "noop:" + (p or {}).get("status", "missing")
        # shown at once, before the slow call: a message to the person and the card without buttons
        self._ephemeral(chan, user, "Undoing… (up to a minute; the card updates)", thread)
        self._refresh(p)
        t0 = time.monotonic()
        res = self._run(self.apply_fns[p["kind"]], p, user, mode="undo")
        conf = self._undo_confirmed(p) if res.get("ok") and not res.get("dry_run") and not res.get("unknown") else (True, "")
        if res.get("unknown"):
            p, _ = self.store.transition(p["id"], {"undoing"}, "unknown", user, result_text=res["text"],
                                         unknown_from="undoing")
        elif res.get("ok") and not res.get("dry_run") and not conf[0]:
            why = conf[1]
            p, _ = self.store.transition(p["id"], {"undoing"}, was if was in ("applied", "partial", "undone") else "applied", user,
                                         result_text=(p.get("result_text") or "") + f" (Undo: Xano said it was undone, but I could not confirm it by "
                                         f"reading the rows back ({why}). Press Undo again or check the listings.)")
            res = dict(res, ok=False, unconfirmed=True)
        elif res.get("ok") and not res.get("dry_run"):
            p, _ = self.store.transition(p["id"], {"undoing"}, "undone", user, result_text=_took(res["text"], t0),
                                         result=res.get("result") or {})
        else:                              # refused / dry run: back to where it was (applied or partial)
            p, _ = self.store.transition(p["id"], {"undoing"}, was if was in ("applied", "partial", "undone") else "applied",
                                         user, result_text=(p.get("result_text") or "") + f" (Undo: {res['text']})")
        self._refresh(p)
        if p.get("kind") in ("pdf_report", "location_fix"):
            if p.get("status") == "undone":
                self.store.audit("undo", p, user)
            self._say_result(p, chan)
        self.pump()                        # the queue waits while an undo runs
        return "undo:" + ("unknown" if res.get("unknown") else "ok" if res.get("ok") else "failed")

    def _undo_listing(self, p, user, chan, thread) -> str:
        """Undo a change a founder's request made without a click: put the old value (or the old visibility) back through the
        same endpoint, with the same drift guard: a value someone has changed since is left alone."""
        if p.get("status") == "applied" and p.get("kind") == "visibility" and self._not_as_left(p):
            self._note_refused(p, "Undo not done: this listing was changed outside the bot since, or I "
                                  "could not read it. Nothing was changed.", chan, user, thread)
            return "undo:refused"
        if p.get("status") == "applied" and self._changed_later(p):
            self._note_refused(p, "Undo not done: a later card changed the same value on this listing. Undo that one "
                                  "first. Nothing was changed.", chan, user, thread)
            return "undo:refused"
        p, why = self.store.transition(p["id"], {"applied"}, "undoing", user)
        if why:
            self._ephemeral(chan, user, why, thread)
            return "noop:" + (p or {}).get("status", "missing")
        self._ephemeral(chan, user, "Undoing… (up to a minute; the card updates)", thread)
        self._refresh(p)
        pl = p.get("payload") or {}
        if p["kind"] == "visibility":
            back = dict(pl, action="unhide" if pl.get("action") == "hide" else "hide", reason="undo")
        else:
            prev = (p.get("result") or {}).get("previous_value", pl.get("old_value"))
            back = dict(pl, old_value=pl.get("new_value"), new_value="" if prev is None else prev, note="undo")
        res = self._run(self.apply_fns[p["kind"]], dict(p, payload=back, dry_run=False), user)
        seen = self._read_state(p) if res.get("ok") and not res.get("dry_run") else ""
        if res.get("unknown"):
            p, _ = self.store.transition(p["id"], {"undoing"}, "unknown", user, result_text=res.get("text", ""),
                                         unknown_from="undoing")
        elif seen is None:
            p, _ = self.store.transition(p["id"], {"undoing"}, "unknown", user, unknown_from="undoing", result_text=
                                         "The undo was sent, but I could not confirm it by reading the listing back.")
            res = dict(res, unknown=True)
        elif seen == "applied":
            p, _ = self.store.transition(p["id"], {"undoing"}, "applied", user, result_text=(p.get("result_text") or "") +
                                         " (Undo: the read-back still shows the changed value. Press Undo again or check.)")
            res = dict(res, ok=False)
        elif res.get("ok") and not res.get("dry_run"):
            p, _ = self.store.transition(p["id"], {"undoing"}, "undone", user, result_text=(
                "Undo sent and accepted; I can't read listings here to confirm it. " if seen == "blind" else "Undone. ") + res.get("text", ""))
            self.store.audit("undo", p, user)
        else:
            p, _ = self.store.transition(p["id"], {"undoing"}, "applied", user,
                                         result_text=(p.get("result_text") or "") + f" (Undo: {res.get('text', '')})")
        self._refresh(p)
        return "undo:" + ("unknown" if res.get("unknown") else "ok" if res.get("ok") and not res.get("dry_run") else "failed")

    def _changed_later(self, p) -> bool:
        key = lambda q: (q.get("kind"), (q.get("payload") or {}).get("vendor_id"), (q.get("payload") or {}).get("field"))
        return any(key(q) == key(p) and (q.get("seq") or 0) > (p.get("seq") or 0) and q.get("result") is not None
                   and q.get("status") in ("applied", "applying", "unknown", "undoing") for q in self.store.all())

    def _read_state(self, p):
        """"applied" (the card's value is live) / "none" (the old one) / "blind" (no Xano reads here) / None (the read
        failed or shows neither)."""
        try:
            st = self.status_fns[p["kind"]](p)
        except Exception:  # noqa: BLE001
            return None
        if st.get("blind"):
            return "blind"
        return st.get("state") if st.get("state") in ("applied", "none") else None

    def _not_as_left(self, p) -> bool:
        """True unless the listing can be read as this card left it (or there are no reads here at all)."""
        return self._read_state(p) in ("none", None)

    def _note_refused(self, p, why, chan, user, thread) -> None:
        with self.store._lock:
            self.store._data["proposals"][p["id"]]["result_text"] = why
            self.store._save()
        self._refresh(self.store.get(p["id"]))
        self._ephemeral(chan, user, why, thread)

    def _rebuild(self, p, user, chan, thread) -> str:
        """"Rebuild again" on a hide card whose price rebuild did not finish: one ep578 hide_rebuild call, then say what happened.
        Press Re-check afterwards to read the result."""
        import dup_pdf_proposals
        if p.get("kind") != "pdf_hide" or p.get("status") != "unknown":
            self._ephemeral(chan, user, "Nothing to rebuild on this card.", thread)
            return "noop:rebuild"
        res = dup_pdf_proposals.rebuild(p["payload"], p["id"])
        self._ephemeral(chan, user, res["text"] + (" Press Re-check." if res["ok"] else ""), thread)
        return "rebuild:" + ("ok" if res["ok"] else "failed")

    def _recheck(self, p, user, chan, thread) -> str:
        if p.get("status") != "unknown":
            self._ephemeral(chan, user, f"That one is {p.get('status')}, nothing to re-check.", thread)
            return "noop:" + str(p.get("status"))
        fn = self.status_fns.get(p["kind"])
        try:
            st = fn(p) if fn else {"state": "unknown", "text": "no status check for this kind"}
        except Exception as e:  # noqa: BLE001
            st = {"state": "unknown", "text": f"The check failed ({type(e).__name__})."}
        was_undo = p.get("unknown_from") == "undoing"
        state = st.get("state")
        if was_undo and p.get("kind") in ("vendor_edit", "visibility", "pdf_report", "location_fix") and state == "none":
            state = "undone"              # the old value is live again: the undo landed
        if state == "none" and p.get("kind") == "merge" and not was_undo and _age(p.get("decided_at")) < \
                config.merge_recheck_grace():
            # the endpoint plans for up to a minute before it records anything, so "none" this soon proves nothing
            st = {"text": "No merge is recorded yet, but the request may still be starting. Press Re-check in a few "
                          "minutes."}
            state = "unknown"
        if state == "applied":
            to = "applied"
        elif state == "partial":
            to = "partial"
        elif state == "undone":
            to = "undone"
        elif state == "none":
            to = "applied" if was_undo else "pending"     # a confirmed no-op undo leaves it applied; else re-approvable
        else:
            to = "unknown"
        extra = {"result": st["result"]} if "result" in st else {}
        p, _ = self.store.transition(p["id"], {"unknown"}, to, user, result_text=st.get("text", ""),
                                     rechecked_by=user, **extra)
        self._refresh(p)
        return f"recheck:{to}"

    # --- merge approval queue (owner 2026-11-28) ---------------------------------------------------------------------
    def _wait_reason(self, include_queue: bool = False, exclude: str | None = None) -> str:
        """'' = a merge may start now. Else why not: others queued first (include_queue), a merge or undo of this bot is
        running, a quiet window, or a hold (MERGE_HOLD / store meta merge_hold, e.g. a PDF batch job)."""
        self._recover_restart()
        paused = self.store.meta("merge_queue_paused")
        if paused:
            if isinstance(paused, dict) and paused.get("kind") == "drift":
                return "merging is off until the bot is updated (a Xano function it checks against has changed)"
            return "the queue is paused until an approver presses Resume (a merge failed its check)"
        v = self.store.meta("merge_queue_verifying")
        if v and (v.get("card") in self._verifying_local or v.get("card") in self._inflight):
            return "the queue is still checking the previous merge"
        if config.merge_queue() and any(q.get("kind") == "merge" and q.get("status") in ("partial", "unknown") and q.get("id") != exclude
                                        for q in self.store.all()):
            return "a merge is half-done or its result is unknown (undo or re-check it first)"
        if include_queue and self.store.queue_ids():
            return "earlier approvals are queued"
        if any(q.get("kind") == "merge" and q.get("status") in ("applying", "undoing") for q in self.store.all()):
            return "another merge or undo is running"
        retry = str(self.store.meta("merge_queue_retry_at") or "")
        if retry and isinstance(self.store.meta("merge_queue_cant"), dict) and not config.merge_queue_keep_going():
            self.store.set_meta("merge_queue_cant", "")              # the switch was turned off mid-retry: its timer goes with it
            self.store.set_meta("merge_queue_retry_at", "")
            retry = ""
        if retry and self.clock().isoformat(timespec="seconds") < retry:
            if isinstance(self.store.meta("merge_queue_cant"), dict):
                return "the check before a merge could not run just now; it is tried again by itself in a few minutes"
            return "Xano is still finishing another merge"
        hold = config.merge_hold() or str(self.store.meta("merge_hold") or "")
        if hold:
            return f"merges are on hold ({hold})"
        return quiet_reason(self.clock())

    def _recover_restart(self) -> None:
        """A restart can cut off a merge between its approval and its after-check. Runs at start-up, every minute and before
        any merge starts, so it does not need another Approve to be noticed (QA 11-28 round 3):
        - a card the pump had taken off the queue for its pre-check (marker `checking`) was never sent: it goes back to the
          front of the queue (approval kept, Cancel works again) and the queue pauses;
        - a stored "verifying" note with nobody checking = a merge that was NOT checked: the queue pauses, the card says
          "not checked" and the pause note is posted in that card's thread."""
        if not config.merge_queue():
            return
        with self._recover_lock:
            live = self._verifying_local | self._inflight
            v = self.store.meta("merge_queue_verifying")
            v_card = (v or {}).get("card") if isinstance(v, dict) else None
            lost = [p for p in self.store.all() if p.get("kind") == "merge" and p.get("checking") and p["id"] not in live
                    and p.get("status") in ("pending", "dry_run", "partial")]
            stale = bool(v) and v_card not in live
            if not lost and not stale:
                return
            keep = config.merge_queue_keep_going()
            # QA 2026-12-26: with keep-going the note is kept until the after-check has run again and passed, or the pause is
            # stored. Cleared first (as below, switch off), a SECOND restart during the re-check lost the note: no check, no pause.
            recheck = bool(stale and keep and v_card not in {p["id"] for p in lost}
                           and (self.store.get(v_card) or {}).get("status") == "applied")
            if stale and not recheck and not keep:
                self.store.set_meta("merge_queue_verifying", "")
            seen = set()
            for p in lost:
                seen.add(p["id"])
                marker = p.get("checking") or {}
                entry = dict(marker.get("entry") or {})
                # M1 (outside check 2026-12-26): a card that is half done now but was NOT half done when its turn began had its merge
                # sent before the bot died. That is not "nothing was sent": it takes the pause below, exactly as with the switch off.
                # With keep-going the quiet retry is only for a turn that never reached the send, so it does not rest on the mark
                # alone: the card's own send time counts too, and a card that turned half done during its turn was sent.
                mark = self.store.meta("merge_queue_sent") == p["id"]
                sent = mark or (keep and _sent_since(marker, p))
                half_sent = p.get("status") == "partial" and (sent or (keep and entry.get("was") != "partial"))
                if half_sent:                   # it goes back to the queue as half done: Resume or Cancel never make it an open card
                    entry.update(was="partial", cut=True)
                    # A fresh Resume of a half-done merge compares nothing with an old approval. Keeping the old one here made Resume
                    # do nothing when the price had moved (and been accepted) on the turn that was cut.
                    entry.update(expect=None)
                quiet = keep and not sent and not half_sent
                if not quiet:
                    import plain_msgs as pm
                    name, link = pm.venue_name(p), pm.card_link(self.store.with_thread(p), pm.venue_name(p))
                    reason, detail = pm.paused_restart_before(name, link), "Details: the bot restarted during the pre-merge check (merge_queue_checking)."
                    if half_sent:               # its card waits in the queue, so Undo merge is only there after Cancel
                        reason = (f"Paused: the merge of {name} stopped half-done. Some of it may have been changed. Look at the card: if it "
                                  f"looks wrong, press Cancel, then Undo merge; otherwise Resume. {link}")
                        detail = "Details: the bot restarted after the merge was sent (merge_queue_sent)."
                    elif sent and keep:
                        reason = (f"Paused before {name}: the bot restarted around the time it sent this merge. Look at the card, then "
                                  f"press Resume to run it. {link}")
                        detail = "Details: the bot restarted around the send (merge_queue_sent)."
                    # stored BEFORE the card goes back to the queue, with keep-going on or off: a second death in between must find
                    # either the marker or the pause, never a queued card with neither (sent again with nobody pressing anything)
                    self.store.set_meta("merge_queue_paused", {"reason": reason, "detail": detail, "card": p["id"],
                                                               "at": self.clock().isoformat(timespec="seconds")})
                q, why, _pos = self.store.enqueue(p["id"], {"pending", "dry_run", "partial"}, entry.get("user") or "", entry, front=True)
                self._refresh(q)
                if quiet:      # K3 (owner 2026-12-26): nothing was sent; it is first in the queue again and is checked from scratch
                    r = self.store.meta("merge_queue_restarts")
                    k = (int(r.get("n") or 0) if isinstance(r, dict) and r.get("card") == p["id"] else 0) + 1
                    self.store.set_meta("merge_queue_restarts", {"card": p["id"], "n": k})
                    if k <= len(CANT_RETRY_S):
                        log.info("restart during the pre-merge check of %s (%s of %s): back at the front of the queue, no pause", p["id"], k, len(CANT_RETRY_S))
                        continue
                    self.store.set_meta("merge_queue_restarts", "")      # QA round 2: a pair that keeps restarting the bot must reach a person
                    import plain_msgs as pm
                    name, link = pm.venue_name(q or p), pm.card_link(self.store.with_thread(q or p), pm.venue_name(q or p))
                    reason, detail = pm.paused_restart_before(name, link), "Details: the bot restarted during the pre-merge check (merge_queue_checking)."
                self._pause(reason, q or p, (q or p).get("channel"), None, detail=detail)
            if stale and v_card not in seen:
                c = self.store.get(v_card) or {"id": v_card}
                if recheck and self._after_passes(c):
                    # K3: the merge was sent and the restart cut its check off. The check (read-only) has now run and passed.
                    self.store.set_meta("merge_queue_verifying", "")
                    log.info("restart during the after-merge check of %s: checked again, passed, no pause", v_card)
                    return
                note = ("Not checked: the bot restarted before the check after this merge finished, so nobody knows whether "
                        "it came out right. Look at it (Details; undo if wrong) before pressing Resume.")
                self._refresh(self.store.set_check_note(v_card, note) or c)
                import plain_msgs as pm
                self._pause(pm.paused_restart_after(pm.venue_name(c), pm.card_link(self.store.with_thread(c), pm.venue_name(c))), c, c.get("channel"), None,
                            detail="Details: the bot restarted during the after-merge check (merge_queue_verifying).")
            if stale and keep:
                self.store.set_meta("merge_queue_verifying", "")           # only now: any pause is stored

    def _enqueue(self, p, user, chan, thread, block_id, expect, frm, wait) -> str:
        entry = {"block_id": block_id, "expect": expect, "channel": chan, "thread": thread}
        q, why, pos = self.store.enqueue(p["id"], frm, user, entry, expect=expect)
        if why == self.store.CHANGED:
            self._refresh(q)
            self._ephemeral(chan, user, "Nothing was queued: someone changed this card while your click was being checked. "
                                        "Look at it again, then press Approve.", thread)
            return "stale:changed"
        if why:
            self._ephemeral(chan, user, why, thread)
            return "noop:" + (q or {}).get("status", "missing")
        self._refresh(q)
        self._ephemeral(chan, user, (f"Queued (position {pos}): {wait}. " if wait else f"Starting (position {pos}): checked before "
                                     "and after. ") + "It will run automatically, one at a time, after the same checks against "
                                    "the live listings. Cancel on the card takes it out.", thread)
        self.pump()                        # nothing may actually be running (e.g. only the queue was): start it
        return f"queued:{pos}"

    def _refresh_queue(self) -> None:
        for pid in self.store.queue_ids():
            self._refresh(self.store.get(pid))

    # --- verify after each queued merge; pause the queue on FAIL / WARN / can't check (plan 2026-11-28, Phase 1) ---------
    def _verify_on(self) -> bool:
        return config.merge_queue() and config.merge_queue_verify()

    def _checker_obj(self):
        if self._checker is None:
            from batch_checker import Checker
            self._checker = Checker()
        return self._checker

    def _check(self, which: str, p) -> dict:
        """before / after of the independent checker for this card. Anything that goes wrong is "couldn't check", never a pass."""
        t0 = time.monotonic()
        try:
            res = getattr(self._checker_obj(), which)("queue", p["id"], p.get("payload") or {}) or {"ok": False, "cant": True, "text": "couldn't check (no answer)"}
            if isinstance(res, dict):
                self._timing.setdefault(p["id"], {})[f"{which}_s"] = round(time.monotonic() - t0, 1)      # wall time incl. process start
                if isinstance(res.get("timing"), dict) or isinstance(res.get("drain"), dict):
                    self._timing[p["id"]][f"{which}_detail"] = {"timing": res.get("timing"), "drain": res.get("drain")}
            return res
        except Exception as e:  # noqa: BLE001
            log.exception("queue %s-check failed", which)
            return {"ok": False, "cant": True, "text": f"couldn't check ({type(e).__name__})"}

    def _save_timing(self, pid: str) -> None:
        """Store this merge's phase seconds (before / apply / after) so the speed of fast mode is a measured number."""
        t = self._timing.pop(pid, None)
        if not t:
            return
        try:
            import merge_timing
            merge_timing.record(self.store, pid, fast=config.merge_check_fast(), **t)
        except Exception:  # noqa: BLE001 - a timing record must never stop a merge
            log.warning("merge timing not stored")

    def _in_active_list(self, pid: str) -> bool:
        """True when this card is the in-flight item of the merge list that is running now."""
        try:
            run = self.lists.active() if config.merge_lists() else None
        except Exception:  # noqa: BLE001
            return False
        return bool(run) and any(i.get("status") == "active" and i.get("card") == pid for i in run.get("items", []))

    def _release(self, p) -> None:
        try:
            self._checker_obj().release("queue", p["id"])
        except Exception as e:  # noqa: BLE001
            log.warning("queue checker release: %s", type(e).__name__)

    def _after_passes(self, p) -> bool:
        """The after-merge check, run again for a merge whose check a restart cut off. True only on a clean pass by the same
        measure as _verify_after; anything else (fail, a warning that counts, could not run, an error) is False and says nothing."""
        try:
            import plain_msgs as pm
            r = self._check("after", p)
            allw = [str(w) for w in (r.get("warns") or [])]
            skip = [w for w in allw if w.strip().endswith(pm.TIE_WARN) or pm.TWICE_WARN.search(w) or w.strip() == FIXED_WARN]
            ok = bool(r.get("ok")) and not r.get("cant") and len(skip) == len(allw) and (int(r.get("n_warns") or 0) - len(skip)) <= 0
            if ok:
                self._save_timing(p["id"])
            return ok
        except Exception:  # noqa: BLE001 - never a pass
            log.exception("re-run of the after-merge check failed")
            return False

    def _verify_after(self, p, chan, thread) -> bool:
        import plain_msgs as pm
        r = self._check("after", p)
        allw = [str(w) for w in (r.get("warns") or [])]
        ties = [w for w in allw if w.strip().endswith(pm.TIE_WARN)]             # owner 11-29: a capital-letter tie is cosmetic, not a pause
        twice = [w for w in allw if pm.TWICE_WARN.search(w)]                     # owner 12-07: "I always press continue" - note it, don't pause
        warns = [w for w in (r.get("warns") or []) if str(w).strip() != FIXED_WARN and str(w) not in ties and str(w) not in twice]   # owner 11-28: FIXED_WARN never pauses
        dropped = len(r.get("warns") or []) - len(warns)
        if r.get("ok") and not warns and (int(r.get("n_warns") or 0) - dropped) <= 0:
            notes = ([pm.TIE_NOTE] if ties else []) + ([pm.twice_note(len(twice))] if twice else [])
            if notes:                                                            # say it in plain words on the card
                self._refresh(self.store.set_check_note(p["id"], " ".join(notes)) or p)
            return True
        bits = [str(r.get("text") or "the check did not pass")]
        bits += [str(x)[:200] for x in (r.get("fails") or [])[:3]] + [f"warning: {str(x)[:200]}" for x in warns[:3]]
        self._pause(pm.paused_after(pm.venue_name(p), r, warns, pm.card_link(self.store.with_thread(p), pm.venue_name(p))), p, chan, thread, detail="Details: " + " | ".join(bits))
        return False

    def _pause(self, reason: str, p, chan, thread, detail: str = "", kind: str = "", cancel: bool = False) -> None:
        """No further queued merge runs until an approver presses Resume. A note goes in the card's thread."""
        chan = chan or p.get("channel")
        import plain_msgs as pm
        reason = pm.cut(reason, 600)                  # the wording gives way, a trailing card link stays whole
        self.store.set_meta("merge_queue_paused", dict({"reason": reason, "detail": detail[:600], "card": p.get("id"), "at": self.clock().isoformat(
            timespec="seconds")}, **({"kind": kind, "channel": chan, "thread": thread} if kind else {})))
        text = f":rotating_light: *Merge queue paused.* {reason}"
        buttons = [] if kind == "drift" else [cards._btn(cards.ACTION_QUEUE_RESUME, "queue", "Resume the queue")]
        if cancel and p.get("id") and not p.get("ts"):      # a queued merge with no card of its own has no other way out
            buttons.append(cards._btn(cards.ACTION_QUEUE_CANCEL, p["id"], "Take this merge out of the queue"))
        blocks = [cards._section(text)] + ([cards._context(detail[:600])] if detail else []) + (
            [{"type": "actions", "elements": buttons}] if buttons else [])
        try:
            if chan:
                self.slack.post_blocks(chan, text, blocks, thread_ts=thread or p.get("ts"))
        except Exception:  # noqa: BLE001 - the pause itself is stored; the note is only the message
            log.exception("could not post the queue-pause note")
        self._refresh_queue()

    def resume_command(self, user, chan, thread, reply_ts) -> str:
        """The typed "resume queue": the same approver check and the same _resume as the button."""
        if user not in config.approvers():
            self._ephemeral(chan, user, NOT_APPROVER, thread)
            return "denied:not-approver"
        return self._resume(user, chan, thread, typed_ts=reply_ts)

    def _resume_plan(self) -> str:
        import plain_msgs as pm
        return pm.resume_plan(len(self.store.queue_ids()), config.merge_lists(), config.merge_auto())

    def _resume(self, user, chan, thread, typed_ts=None) -> str:
        """typed_ts: set when the resume was typed; the visible answer goes under that message, not under the paused card."""
        if not self.store.meta("merge_queue_paused"):
            n = self.lists.release_paused_items(user) if config.merge_lists() and getattr(self, "lists", None) else 0
            if n:
                out = self.lists.resume()
                self._ephemeral(chan, user, f"Picked the merge list up again ({n} paused pair{'s' if n != 1 else ''} re-checked at its turn).", thread)
                return "list:released"
            self._ephemeral(chan, user, "The queue is not paused.", thread)
            return "noop:not-paused"
        was = self.store.meta("merge_queue_paused") or {}
        if was.get("kind") == "drift":
            now = self._pins()
            if now is not None and not now.get("ok"):       # still different, or it could not be read: never a pass
                self._ephemeral(chan, user, "Merging is still off, so nothing happened: " + (
                    "the live Xano functions still differ from the copies the bot checks against. It has to be updated first."
                    if now.get("drift") else "I could not read the live functions just now."), thread)
                return "noop:drift"
        try:                                   # said before anything runs, so an old list restarting is never a surprise
            if chan:
                to, th = config.queue_note_target(chan, typed_ts or thread)
                self.slack.post_message(to, f"<@{user}> is resuming the merge queue. {self._resume_plan()}", thread_ts=th)
        except Exception:  # noqa: BLE001
            log.exception("could not post what resuming will do")
        self.store.set_meta("merge_queue_paused", "")
        self.store.set_meta("merge_queue_run", [])   # the finish line counts only what runs from here; the pause already reported itself
        at = self.clock().isoformat(timespec="seconds")
        self.store.set_meta("merge_queue_resumed", {"by": user, "at": at, "card": was.get("card"), "reason": str(was.get("reason"))[:300]})
        log.info("merge queue resumed by %s", user)
        pc = self.store.get(was.get("card")) if was.get("card") else None
        if pc and pc.get("check_note"):
            self._refresh(self.store.set_check_note(pc["id"], ""))
        try:                                   # who cleared it, in the thread (plan: "until a named person clears it")
            if pc and pc.get("channel"):
                to, th = config.queue_note_target(pc["channel"], (None if typed_ts else thread) or pc.get("ts"))
                self.slack.post_message(to, f"Merge queue resumed by <@{user}> at {at}.", thread_ts=th)
        except Exception:  # noqa: BLE001
            log.exception("could not post the resume note")
        self._ephemeral(chan, user, "Queue resumed.", thread)
        self._refresh_queue()
        self.pump()
        self.lists.kick()                  # a merge list that stopped here carries on with its next item
        return "queue:resumed"

    def _cancel(self, p, user, chan, thread) -> str:
        if p.get("status") != "queued":
            self._ephemeral(chan, user, f"That one is {p.get('status')}, not queued.", thread)
            return "noop:" + str(p.get("status"))
        said = ("The merge is still half done: Undo merge puts back what moved."
                if (p.get("queued") or {}).get("was") == "partial" else "Nothing was merged.")
        q, _entry = self.store.dequeue(p["id"], note=f"Taken out of the merge queue by <@{user}>. {said}", user=user)
        if not q:
            self._ephemeral(chan, user, "Too late: its turn already came. Look at the card.", thread)
            return "noop:cancel"
        self._refresh(q)
        if not q.get("ts"):                # no card to redraw: say it
            import plain_msgs as pm
            self._ephemeral(chan, user, f"Taken out of the queue: {pm.venue_name(q)}. {said}", thread)
        self._refresh_queue()              # positions move up
        self._redraw_cardless(q["id"])
        self.pump()                        # posts the "queue finished" line if this was the last one
        return "queue:cancelled"

    def pump(self) -> list[str]:
        """Run queued merges one by one, oldest first, while nothing blocks them. Called when a merge or undo finishes,
        when a card is queued, and every minute by app.py's sweeper (after a restart, after a quiet window)."""
        if not config.merge_queue() or not self._pump_lock.acquire(blocking=False):
            return []
        out: list[str] = []
        try:
            self._after_restart_notes()
            while True:
                ids = self.store.queue_ids()
                if not ids:
                    break
                wait = self._wait_reason()
                if wait:
                    once = bool(self.store.meta("merge_queue_paused")) and not getattr(self, "_stall_shown", False)
                    if self.store.meta("merge_queue_wait") != wait or once:      # once per process: waiting cards drawn before a deploy get the stall note + Resume
                        self._stall_shown = True
                        self.store.set_meta("merge_queue_wait", wait)
                        self._refresh_queue()
                    break
                if self.store.meta("merge_queue_wait"):
                    self.store.set_meta("merge_queue_wait", "")
                pid = ids[0]
                self._inflight.add(pid)        # before it leaves the queue: a restart-recovery check on another thread must not claim it
                try:
                    p, entry = self.store.dequeue(pid, checking=self._verify_on())
                    if not p:
                        continue               # cancelled a moment ago
                    self._refresh(p)           # "Checking before merge" (no Cancel); it was still saying "Queued (position 1)"
                    self._refresh_queue()
                    chan = entry.get("channel") or p.get("channel")
                    res = self._approve(p, entry.get("user") or "", chan, entry.get("thread"), entry.get("block_id") or "",
                                        queued=entry)
                finally:
                    self._inflight.discard(pid)
                out.append(res)
                if res.startswith("queued"):   # Xano still busy (a merge from outside the bot): it is first again; retry later
                    break
                runs = list(self.store.meta("merge_queue_run") or [])
                runs.append({"id": pid, "out": res, "channel": p.get("channel") or chan})
                self.store.set_meta("merge_queue_run", runs)
            if not self.store.queue_ids():
                self._finished()
        finally:
            self._pump_lock.release()
        if out:
            log.info("merge queue: %s", out)
        return out

    # --- code drift and queued merges with no card ------------------------------------------------------------------
    def _pins(self) -> dict | None:
        """the checker's answer to "are the live functions the expected copies?"; None = this checker can't be asked"""
        fn = getattr(self._checker_obj(), "pins", None)
        if fn is None:
            return None
        try:
            return fn()
        except Exception as e:  # noqa: BLE001
            return {"ok": False, "cant": True, "text": f"couldn't check ({type(e).__name__})"}

    def _after_restart_notes(self) -> None:
        """Once per process, when the queue is paused (a deploy restarts the bot): (1) a drift pause whose functions match again
        turns into an ordinary pause with a Resume button (nothing runs without that press); (2) queued merges that have no card
        are listed once, each with a button that takes it out of the queue. Nothing here sends a merge."""
        try:
            paused = self.store.meta("merge_queue_paused")
            if not paused or not isinstance(paused, dict):
                return
            drift = paused.get("kind") == "drift"
            if drift:              # looked at again every PIN_RECHECK_S: the function can be put back without a restart
                if time.monotonic() < getattr(self, "_drift_next", 0.0):
                    return
            elif getattr(self, "_restart_noted", False):
                return
            self._restart_noted = True
            seen = (self._pins() or {}) if drift else {}
            if drift and not seen.get("cant"):         # could not be read: look again at the next pump (read-only)
                self._drift_next = time.monotonic() + PIN_RECHECK_S
            if seen.get("ok"):
                import plain_msgs as pm
                p = self.store.get(paused.get("card")) or {"id": paused.get("card")}
                self._pause(pm.drift_cleared(len(self.store.queue_ids())), p, paused.get("channel"), paused.get("thread"), cancel=True)
                paused = self.store.meta("merge_queue_paused")
            self._list_cardless(paused)
        except Exception:  # noqa: BLE001 - notes only; the queue stays exactly as it was
            log.exception("could not post the after-restart notes")

    def _list_cardless(self, paused: dict) -> None:
        offered = set(self.store.meta("merge_queue_cardless_offered") or [])
        rows = []
        for pid in self.store.queue_ids():
            p = self.store.get(pid)
            if p and not p.get("ts") and pid not in offered:
                rows.append(p)
        if not rows:
            return
        chan = next((c for c in [(r.get("queued") or {}).get("channel") for r in rows] + [paused.get("channel")] if c), None)
        if not chan:
            return
        text, blocks = self._cardless_blocks(rows)
        to, _ = config.queue_note_target(chan)
        res = self.slack.post_blocks(to, text, blocks)
        if to != chan:                     # chat.update needs the DM's own id, which the answer carries (not the user id)
            chan = (res.get("channel") if isinstance(res, dict) else None) or to
        self.store.set_meta("merge_queue_cardless_offered", sorted(offered | {p["id"] for p in rows[:20]}))
        ts = res.get("ts") if isinstance(res, dict) else None
        if ts:                             # remembered so taking an item out can redraw this message
            msgs = list(self.store.meta("merge_queue_cardless_msgs") or [])
            msgs.append({"channel": chan, "ts": ts, "ids": [p["id"] for p in rows[:20]]})
            self.store.set_meta("merge_queue_cardless_msgs", msgs[-5:])

    def _cardless_blocks(self, rows: list) -> tuple[str, list]:
        """The list of queued merges with no card, ending with the total and (unless drift) the Resume button."""
        import plain_msgs as pm
        paused = self.store.meta("merge_queue_paused")
        drift = isinstance(paused, dict) and paused.get("kind") == "drift"
        head = pm.cardless_head(len(rows), drift)
        blocks = [cards._section(head)]
        for p in rows[:20]:
            blocks.append(cards._section(pm.cardless_line(p, self.store.queue_position(p["id"]))))
            blocks.append({"type": "actions", "elements": [cards._btn(cards.ACTION_QUEUE_CANCEL, p["id"], "Take out of the queue")]})
        ids = self.store.queue_ids()
        total = pm.queue_total(len(ids), sum(1 for i in ids if not (self.store.get(i) or {}).get("ts")))
        if not paused:
            blocks.append(cards._section(f"{total} The queue is not paused."))
        elif drift:
            blocks.append(cards._section(f"{total} {paused.get('reason') or ''}".strip()))
        else:
            blocks.append(cards._section(f"{total}\nIf you press Resume: {self._resume_plan()}"))
            blocks.append({"type": "actions", "elements": [cards._btn(cards.ACTION_QUEUE_RESUME, "queue", "Resume the queue")]})
        return head, blocks

    def _redraw_cardless(self, pid: str) -> None:
        for m in self.store.meta("merge_queue_cardless_msgs") or []:
            if pid not in m.get("ids", []):
                continue
            queued = set(self.store.queue_ids())
            rows = [p for p in (self.store.get(i) for i in m["ids"] if i in queued) if p and not p.get("ts")]
            try:
                text, blocks = self._cardless_blocks(rows)
                self.slack.update_message(m["channel"], m["ts"], text, blocks)
            except Exception:  # noqa: BLE001 - the item is out either way
                log.exception("could not redraw the list of queued merges with no card")

    def _finished(self) -> None:
        """One short line when the queue empties after running at least one card."""
        runs = self.store.meta("merge_queue_run") or []
        if not runs or self.store.meta("merge_queue_paused"):
            return
        if config.merge_lists() and self.lists.active():            # a merge list runs one card at a time and says its own progress and result
            self.store.set_meta("merge_queue_run", [])
            return
        self.store.set_meta("merge_queue_run", [])
        merged = sum(1 for r in runs if r["out"] == "approved:applied")
        dry = sum(1 for r in runs if r["out"] == "approved:dry_run")
        recheck = sum(1 for r in runs if r["out"].startswith("recheck-needed"))
        other = len(runs) - merged - dry - recheck
        parts = [f"{merged} merged"] + ([f"{dry} dry run"] if dry else []) + \
                ([f"{recheck} need{'s' if recheck == 1 else ''} a re-check"] if recheck else []) + \
                ([f"{other} didn't finish cleanly (see the card{'s' if other != 1 else ''})"] if other else [])
        chan = runs[-1].get("channel")
        if chan:
            to, _ = config.queue_note_target(chan)
            self.slack.post_message(to, f"Merge queue finished: {', '.join(parts)}.", sanitize=True)

    # --- merge lists (owner 2026-11-29) ----------------------------------------------------------------------------
    def _list_approve(self, name, user, chan, msg_ts, thread) -> str:
        """'Approve list' (approvers only: handle() has checked). Starts the list; every merge then goes through _approve."""
        import merge_lists as ml
        if not config.merge_lists():
            self._ephemeral(chan, user, "Merge lists are switched off.", thread)
            return "list:off"
        why = list_unready()
        if why:
            self._ephemeral(chan, user, why, thread)
            return "list:not-ready"
        try:
            lst = ml.load_list(name)
        except ml.ListError as e:
            self._ephemeral(chan, user, str(e), thread)
            return "list:unknown"
        cur = self.lists.active()
        if cur and cur.get("name") == lst["name"] and self.lists.is_paused(cur) and not self.store.meta("merge_queue_paused"):
            n = self.lists.release_paused_items(user)    # a pair stuck 'paused' inside the list (owner 2026-11-29): re-check it and carry on
            self.lists.resume()
            self._ephemeral(chan, user, f"That list was stuck on {n} paused pair{'s' if n != 1 else ''}; I've picked it up again "
                                        "(the pair is re-checked against the live listings at its turn).", thread)
            return "list:released"
        if cur and cur.get("name") == lst["name"] and not self.lists.is_paused(cur):
            out = self.lists.resume()                  # a list stuck in "running" after a restart: carry on instead of "busy"
            self._ephemeral(chan, user, "That list is already running; I've picked it up again." if out == "resumed" else
                            "That list is already running.", thread)
            return "list:resumed" if out == "resumed" else "list:busy"
        run, why = self.lists.start(lst, user, chan, msg_ts or thread)
        if run is None:
            self._ephemeral(chan, user, why, thread)
            return "list:busy"
        try:
            t, b = ml.card_blocks(lst, None, "approved", user)
            if msg_ts:
                self.slack.update_message(chan, msg_ts, t, b)
        except Exception:  # noqa: BLE001
            log.exception("list card not updated")
        log.info("merge list %s approved by %s", lst["name"], user)
        self.lists.kick()
        return "list:approved"

    def _details(self, pid, user, chan, msg_ts, thread) -> str:
        p = self.store.get(pid)
        if not p or p.get("kind") != "merge":
            return "ignored:details"
        if p.get("ts") and msg_ts and p.get("ts") != msg_ts:
            return "ignored:message-mismatch"
        if not self.store.claim_details(pid):          # under the store lock: two quick clicks post once
            self._ephemeral(chan, user, "The details are in this card's thread.", thread)
            return "details:already"
        text, blocks = cards.render_details(p)
        res = self.slack.post_blocks(p.get("channel") or chan, text, blocks, thread_ts=thread or p.get("ts"))
        self.store.finish_details(pid, res.get("ts") if res.get("ok") else None)
        return "details:posted" if res.get("ok") else f"details:failed:{res.get('error')}"

    def _ephemeral(self, chan, user, text, thread):
        said = getattr(self._capture, "said", None)
        if said is not None:               # a queued run: the reason goes on the card (the approver may be gone)
            said.append(text)
        if getattr(self._mute, "on", False):
            return                         # a merge list click: the reason is kept on the list item and in the pause note
        if chan:
            self.slack.post_ephemeral(chan, user, text, thread_ts=thread)

    def _refresh(self, p: dict | None) -> None:
        if not p or not p.get("channel") or not p.get("ts"):
            return
        if p.get("status") == "queued":
            p = dict(p, queue_pos=self.store.queue_position(p["id"]), queue_wait=self.store.meta("merge_queue_wait") or "",
                     queue_stalled=self.store.meta("merge_queue_paused") or None)      # owner 2026-12-07: say where it stalled, on every queued card
        text, blocks = cards.render(p)
        self.slack.update_message(p["channel"], p["ts"], text, blocks)


def post_proposal(slack, store: Store, channel: str, p: dict, thread_ts: str | None = None, xano=None, notify: bool = False) -> dict:
    """Post a freshly created proposal's card and remember where it lives. A card that fails to post becomes
    post_failed: never shown, so it neither blocks a later re-proposal nor counts against a daily cap."""
    if p is None:
        return {"ok": False, "error": "duplicate"}
    pl = p.get("payload") or {}
    price_later = p.get("kind") == "merge" and bool(pl.get("snapshots")) and not pl.get("price")
    if price_later:                    # the card goes up without Approve; the price (and ep578's slow preview) follow
        import merge_checks
        p = store.set_price(p["id"], merge_checks.computing(pl))[0] or p
    text, blocks = cards.render(p)
    problems = cards.validate(blocks)
    res = {"ok": False, "error": "invalid_blocks"} if problems else \
        (slack.post_blocks(channel, text, blocks, thread_ts=thread_ts, notify=True) if notify else
         slack.post_blocks(channel, text, blocks, thread_ts=thread_ts))
    if problems:
        log.error("card %s invalid: %s", p["id"], problems)
    if res.get("ok"):
        store.set_message(p["id"], res.get("channel") or channel, res.get("ts"), thread_ts)
        if price_later:
            merge_checks.submit(lambda: merge_checks.finish(slack, store, p["id"], xano))
    else:
        store.transition(p["id"], {"pending"}, "post_failed", "bot", result_text=str(res.get("error")))
    return res


def list_unready() -> str:
    """'' or why a merge list may not run now: it only ever uses the checked queue path, never a weaker one."""
    if not config.merge_queue():
        return "Merge lists need the merge queue (MERGE_QUEUE=1)."
    if not config.merge_queue_verify():
        return "Merge lists need the after-merge check (MERGE_QUEUE_VERIFY) switched on, so a bad merge can stop the list."
    if config.merge_dry_run():
        return "Merges are still in dry run, so a list would not move anything. Nothing was queued."
    return ""
