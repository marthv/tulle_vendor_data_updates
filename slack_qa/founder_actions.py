"""Founders' requests act without a second click (spec 2026-12-21-tulle-bot-acts). OFF unless FOUNDER_DIRECT_ACTIONS=1.

A founder = a Slack id in FOUNDER_SLACK_IDS that is ALSO in QA_APPROVERS. Their request makes the same card as anyone's;
this module then presses that card's own Approve button for them through Interactions.handle, so every gate a click runs
(approver check, duplicate-PDF, rules, price, the checked merge queue, drift guards) runs here too. Nothing is skipped.
Acts directly ONLY on:
  * a merge whose listings pass dedupe.strict_identity (the automatic-merge bar), whose price check shows no change at all,
    whose PDF check is clean, with the merge queue and its before/after checks on;
  * a change of State, Name or Address;
  * hiding or unhiding one listing.
Everything else, and anyone else's request, stays an ordinary card for a person."""
from __future__ import annotations

import logging
import re

import cards
import config

log = logging.getLogger("slack_qa.founder_actions")
DIRECT_FIELDS = ("State", "Name", "Address")
# words after "hide V123 ..." that mean part of a listing, or a condition: that is not "hide the whole listing now"
NOT_WHOLE = re.compile(r"\b(pdfs?|pric\w*|guides?|files?|docs?|documents?|photos?|images?|reviews?|spaces?|rooms?|packages?|map|"
                       r"if|once|when|until|after|unless|not)\b", re.I)


def is_founder(user: str) -> bool:
    return bool(user) and user in config.founder_ids() and user in config.approvers()


def wants(p: dict | None, user: str) -> bool:
    """Is this freshly made card one that may be applied for this person without a click?"""
    if not config.founder_direct_actions() or not p or not is_founder(user):
        return False
    kind, pl = p.get("kind"), p.get("payload") or {}
    if kind == "vendor_edit":
        field, new = pl.get("field"), str(pl.get("new_value") or "").strip()
        if field not in DIRECT_FIELDS or "?" in new:
            return False
        # "name to match their website" is an instruction, not a name: a value that does not start like one stays a card
        return field == "State" or bool(new) and (new[0].isupper() or new[0].isdigit())
    if kind == "visibility":
        # "show V123" may be asking to see it, so it never unhides without a click
        return not NOT_WHOLE.search(str(pl.get("reason") or ""))
    return kind == "merge"


def mark(p_fields: dict, user: str) -> None:
    """Remember on the card who it was applied for: that is what gives it an Undo button."""
    p_fields["payload"]["direct_by"] = user


def merge_hold(p: dict) -> str:
    """'' = this merge may run without a click; else why it stays a card."""
    import dedupe
    import merge_auto
    import merge_lists as ml
    pl = p.get("payload") or {}
    if not (config.merge_queue() and config.merge_queue_verify()):
        return "the checked merge queue is off"
    if not pl.get("snapshots"):
        return "the card has no records to check"
    if pl.get("allow"):
        return "the card has a question to answer first"
    why = dedupe.strict_identity(list(pl["snapshots"].values()))
    if why:
        return why
    pr = pl.get("price") or {}
    head = pr.get("headline")                    # the change for couples per listing, in percent: every one must be zero
    if ml.ListRunner.price_hold("price:ok", p) or pr.get("kinds") or not head \
            or not all(isinstance(h, (int, float)) and h == 0 for h in head):
        return "the price couples see would change, or could not be checked"
    return merge_auto.pdf_clean(pl)


def run(bot, pid: str, user: str) -> str:
    """Press the card's Approve for the founder who asked. Never raises; returns what happened."""
    try:
        return _run(bot, pid, user)
    except Exception:  # noqa: BLE001 - the card is still there for a person
        log.exception("founder direct action failed for %s", pid)
        return "direct:error"


def _run(bot, pid: str, user: str) -> str:
    from proposals import default_dry_run
    store = bot.store
    p = store.get(pid)
    if not p or p.get("status") != "pending" or not wants(p, user):
        return "direct:skipped"
    chan, thread = p.get("channel"), p.get("thread_ts")
    if not chan or not p.get("ts"):
        return "direct:no-card"

    def say(text):
        bot.post(chan, text, thread or p.get("ts"), footer=False)
    if default_dry_run(p["kind"]):
        say("Not done: this kind of change is still in dry run, so the card is waiting as usual.")
        return "direct:dry-run"
    if p["kind"] == "merge":
        why = merge_hold(p)
        if why:
            say(f"I did not merge this without a click: {why.rstrip('.')}. The card above is waiting for your Approve.")
            return "direct:held"
    _text, blocks = cards.render(p)
    block_id = next((b.get("block_id") or "" for b in blocks if b.get("type") == "actions"
                     and any(e.get("action_id") == cards.ACTION_APPROVE for e in b.get("elements") or [])), None)
    if block_id is None:
        say("I did not do this without a click: the card has no Approve button yet. It is waiting as usual.")
        return "direct:no-button"
    out = _interactions(bot).handle({
        "type": "block_actions", "user": {"id": user}, "channel": {"id": chan},
        "message": {"ts": p["ts"], "thread_ts": thread},
        "actions": [{"action_id": cards.ACTION_APPROVE, "value": pid, "block_id": block_id}]})
    now = (store.get(pid) or {}).get("status")
    if now == "applied":
        say("Done, no second click needed. The card above says what changed and has the Undo button.")
    elif now == "queued":
        say("Queued, no second click needed: it runs when its turn comes. The card above shows the result and Undo.")
    else:
        say("I could not do this without a click. The card above says why; nothing more will happen on its own.")
    log.info("founder direct %s by %s: %s (%s)", pid, user, out, now)
    return f"direct:{now}"


def _interactions(bot):
    make = getattr(bot, "interactions_fn", None)
    if make is None:
        import app
        make = app.get_interactions
    return make()
