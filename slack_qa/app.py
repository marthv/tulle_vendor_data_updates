"""Tulle Bot Slack Q&A service (FastAPI).

POST /slack/events        Slack Events API: signature check -> url_verification / ack in <3 s -> work in background.
POST /slack/interactions  Slack interactivity (Approve / Reject / Undo on proposal cards): same signature check,
                          ack in <3 s, then interactions.Interactions runs in the background.
GET  /health        liveness (no secrets, no Slack/Claude calls).

Run: cd slack_qa && uvicorn app:app --host 0.0.0.0 --port $PORT
"""
from __future__ import annotations

import json
import logging
import os
import threading
from contextlib import asynccontextmanager

from fastapi import BackgroundTasks, FastAPI, Request
from fastapi.responses import JSONResponse, Response

import config
from slack_api import verify_signature
from state import Dedupe

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
log = logging.getLogger("slack_qa")

dedupe = Dedupe()
_bot = None
_interactions = None
_scheduler = None


@asynccontextmanager
async def lifespan(_app):
    global _scheduler
    warm_thread = None
    if os.environ.get("QA_WARM_ON_START", "1").strip().lower() not in ("0", "false", "no", "off"):
        # owner 2026-11-22: after a restart the first request waited ~3 min while the 20k-vendor list loaded.
        # Load it in the background so nobody waits. The bot is built HERE, on the main thread, before the warm
        # thread or the scheduler can race to build a second one (QA 11-22 blocker: two Bots = two proposal stores).
        bot = get_bot()
        warm_thread = threading.Thread(target=bot.warm, name="warm", daemon=True)
        warm_thread.start()
    stop_sweep = threading.Event()

    def sweeper():
        """Cards stuck on "Applying…" by a restart, then the merge approval queue: at start-up and every minute, off the
        request threads."""
        while not stop_sweep.is_set():
            try:
                get_interactions().sweep()
            except Exception:  # noqa: BLE001
                log.exception("stuck-card sweep failed")
            try:
                get_interactions().pump()          # the merge approval queue: resumes after a restart / a quiet window
            except Exception:  # noqa: BLE001
                log.exception("merge queue failed")
            try:
                get_interactions().lists.kick()    # a merge list (MERGE_LISTS=1): carries on after a restart / a Resume / a quiet window
            except Exception:  # noqa: BLE001
                log.exception("merge list failed")
            try:
                if config.vendor_review_slack():        # VENDOR_REVIEW_SLACK=1: a review card per new pending vendor submission
                    import vendor_review
                    vendor_review.VendorReview(get_bot().slack).poll()
            except Exception:  # noqa: BLE001
                log.exception("vendor review poll failed")
            try:
                if config.upload_compare_slack() or config.upload_compare_write():   # UPLOAD_COMPARE_SLACK=1 (+ UPLOAD_COMPARE_CHANNEL): one info-only message per new PDF upload
                    import upload_compare
                    if getattr(sweeper, "_uc", None) is None:
                        sweeper._uc = upload_compare.UploadCompare(get_bot().slack, get_bot().xano)
                    sweeper._uc.poll()
            except Exception:  # noqa: BLE001
                log.exception("upload compare poll failed")
            try:
                if config.dup_pdf_slack() or config.dup_pdf_auto_hide():   # DUP_PDF_AUTO_HIDE=1 (identical copies, no click) and/or DUP_PDF_PROPOSALS_SLACK=1 (+ _CHANNEL): one card per venue showing the same PDF file twice
                    import dup_pdf_proposals
                    if getattr(sweeper, "_dp", None) is None:
                        sweeper._dp = dup_pdf_proposals.DupPdfProposals(get_bot().slack, get_bot().xano, store=get_interactions().store)
                    sweeper._dp.poll()
            except Exception:  # noqa: BLE001
                log.exception("dup pdf proposals failed")
            try:
                if config.pdf_fingerprint_fill():       # PDF_FINGERPRINT_FILL=1 (default off; PDF_FINGERPRINT_DRY_RUN fails closed): fill the fingerprint columns of table-10 rows that lack them
                    import fingerprint_fill
                    if getattr(sweeper, "_fp", None) is None:
                        sweeper._fp = fingerprint_fill.FingerprintFill(get_bot().xano)
                    sweeper._fp.poll()
            except Exception:  # noqa: BLE001
                log.exception("fingerprint fill failed")
            try:
                import merge_auto
                merge_auto.AutoMerger(get_interactions()).refresh()      # today's automatic-merge message follows queued items to done
            except Exception:  # noqa: BLE001
                log.exception("auto-merge refresh failed")
            stop_sweep.wait(60)
    if os.environ.get("QA_SWEEP_ON_START", "1").strip().lower() not in ("0", "false", "no", "off"):
        get_bot()                                  # one store per process: built here, not in a race
        try:                                       # whatever DEDUPE_SWEEP says: a cut-off, errored or expired sweep's unposted cards are put away; switch off = all of them
            import dedupe_sweep
            dedupe_sweep.startup(get_bot().store)
        except Exception:  # noqa: BLE001
            log.exception("sweep start-up clean-up failed")
        try:                                       # a rating reply cut off mid-send is said in its thread (no record file = nothing)
            import detractor
            detractor.Replies(get_bot().slack).on_start()
        except Exception:  # noqa: BLE001
            log.exception("rating reply start-up notice failed")
        if config.bot_open():                      # the same for an email draft cut off mid-send
            try:
                import couple_email
                couple_email.Emails(get_bot().slack).on_start()
            except Exception:  # noqa: BLE001
                log.exception("email start-up notice failed")
        if config.dedupe_sweep():                  # DEDUPE_SWEEP=1: "@Tulle Bot sweep duplicates" starts the sweep in its own thread (it takes minutes)
            def _sweep_start(chan, thread, user):
                import dedupe_sweep
                b = get_bot()
                threading.Thread(target=lambda: dedupe_sweep.run(b, get_interactions(), chan, thread, user), name="dedupe-sweep", daemon=True).start()
            get_bot().sweep_start = _sweep_start
        threading.Thread(target=sweeper, name="sweep", daemon=True).start()
        if config.merge_lists():
            get_interactions().lists.booted = False       # the sweeper's kick waits for the start-up resume below

            def _resume_lists():
                """A merge list that was running when the bot restarted carries on by itself once the warm-up is done (a paused one stays paused)."""
                try:
                    if warm_thread is not None:
                        warm_thread.join(timeout=600)
                    log.info("merge list start-up resume: %s", get_interactions().lists.resume_after_restart())
                except Exception:  # noqa: BLE001
                    log.exception("merge list start-up resume failed")
                    get_interactions().lists.booted = True
            threading.Thread(target=_resume_lists, name="list-resume", daemon=True).start()
    if config.scheduler_enabled():
        from scheduler import Scheduler
        bot0 = get_bot()

        def _auto(pids, chan, thread):                 # MERGE_AUTO=1 (default off): runs in its own thread, a pass can take many minutes
            import merge_auto
            threading.Thread(target=lambda: merge_auto.AutoMerger(get_interactions()).run(pids, chan, thread), name="merge-auto", daemon=True).start()
        bot0.auto_merge = _auto
        _scheduler = Scheduler(bot0)
        _scheduler.start()
        log.info("scheduler started")
    yield
    stop_sweep.set()
    import merge_checks
    merge_checks.stop()                            # queued price checks are dropped, so a restart isn't held up
    if _scheduler is not None:
        _scheduler.stop()


app = FastAPI(title="Tulle Bot Q&A", docs_url=None, redoc_url=None, openapi_url=None, lifespan=lifespan)


_bot_lock = threading.Lock()


def get_bot():
    """One Bot per process (it owns the proposal store). Double-checked lock: request threads, the scheduler and the
    warm thread may all ask at once."""
    global _bot
    if _bot is None:
        with _bot_lock:
            if _bot is None:
                from bot import Bot
                _bot = Bot()
    return _bot


def set_bot(bot) -> None:          # tests
    global _bot, _interactions
    _bot = bot
    _interactions = None


def get_interactions():
    """Shares the bot's Slack client and proposal store (one in-memory store per process)."""
    global _interactions
    if _interactions is None:
        from interactions import Interactions
        b = get_bot()
        _interactions = Interactions(slack=b.slack, store=b.store, sweep=False, list_proposer=getattr(b, "_propose_merge", None))     # the lifespan thread sweeps
    return _interactions


@app.get("/health")
def health():
    return {"ok": True, "enabled": config.enabled()}


@app.get("/style-rules")
def style_rules(request: Request, target: str = "deploy_notes"):
    """Standing writing rules learned from Slack feedback, for the #deployment notifier (separate Railway service).
    Bearer QA_RULES_TOKEN; 404 when the token isn't configured, so the route doesn't exist by default."""
    import hmac

    from state import State
    token = config.rules_token()
    if not token:
        return JSONResponse({"ok": False}, status_code=404)
    got = (request.headers.get("Authorization") or "").removeprefix("Bearer ").strip()
    if not hmac.compare_digest(got, token):
        return JSONResponse({"ok": False, "error": "unauthorized"}, status_code=401)
    if target not in ("deploy_notes", "bot_answers"):
        return JSONResponse({"ok": False, "error": "bad_target"}, status_code=400)
    return {"ok": True, "rules": [{"id": r["id"], "text": r["text"]} for r in State().rules(target)]}


@app.post("/slack/events")
async def slack_events(request: Request, background: BackgroundTasks):
    body = await request.body()
    if not verify_signature(config.signing_secret(), request.headers.get("X-Slack-Request-Timestamp"),
                            request.headers.get("X-Slack-Signature"), body):
        return JSONResponse({"ok": False, "error": "bad_signature"}, status_code=401)
    try:
        payload = json.loads(body)
    except ValueError:
        return JSONResponse({"ok": False, "error": "bad_json"}, status_code=400)

    if payload.get("type") == "url_verification":
        return {"challenge": payload.get("challenge", "")}
    if payload.get("type") != "event_callback":
        return {"ok": True}

    retry = request.headers.get("X-Slack-Retry-Num")
    if dedupe.seen(payload.get("event_id")):
        log.info("duplicate event %s (retry %s) skipped", payload.get("event_id"), retry)
        return {"ok": True, "duplicate": True}
    if not config.enabled():
        return {"ok": True, "disabled": True}
    background.add_task(get_bot().handle_safe, payload)
    return {"ok": True}


@app.post("/slack/interactions")
async def slack_interactions(request: Request, background: BackgroundTasks):
    body = await request.body()
    if not verify_signature(config.signing_secret(), request.headers.get("X-Slack-Request-Timestamp"),
                            request.headers.get("X-Slack-Signature"), body):
        return JSONResponse({"ok": False, "error": "bad_signature"}, status_code=401)
    from interactions import parse_body
    payload = parse_body(body)
    if payload is None:
        return JSONResponse({"ok": False, "error": "bad_payload"}, status_code=400)
    if not config.enabled():
        return Response(status_code=200)
    import vendor_review
    errs = vendor_review.modal_errors(payload)        # the reject form needs a reason: Slack must be answered synchronously
    if errs:
        return JSONResponse({"response_action": "errors", "errors": errs})
    background.add_task(get_interactions().handle_safe, payload)
    return Response(status_code=200)          # empty 200 = ack; the card is updated via chat.update
