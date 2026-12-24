"""Plain-English wording for everything the merge queue says to the owner in Slack (owner 2026-11-29: "these errors are difficult to
read"). Order of every message: what happened (with the venue name), whether anything was changed, whether it is safe, which button to
press. Technical detail (check codes, V-ids, fn/table names) goes in a separate context line, never in the first sentence."""
from __future__ import annotations

import re

TIE_WARN = "capitalisation tie (fn54 reads rows unsorted)"        # merge_checker.py: two room names differ only in capital letters
# merge_checker.py: an old saved Assistant answer listed both listings, so after the merge it lists the kept one twice.
# Owner 2026-12-07: he always pressed Resume on this one, so it is a note on the card, never a pause.
TWICE_WARN = re.compile(r"^\s*t43 message \d+: the survivor is now on 2\+ cards\s*$")


def twice_note(n: int) -> str:
    return (f"{n} saved Assistant answer{'s' if n != 1 else ''} listed both listings, so {'they now show' if n != 1 else 'it now shows'} "
            "the kept one twice. (Checked after the merge; the queue carried on.)")


TIE_NOTE = ("Two room names differ only in capital letters; the page may show either spelling. (Checked after the merge; "
            "this alone does not stop the queue.)")

CODES = {
    "SNAPSHOT": "a detail of the listings (for example the Google ID) is not what this card was built on",
    "DERIVED_STALE": "a room or package summary on the page is out of date",
    "COUPLE_DATA": "something a couple saved (a favourite, plan or budget line) changed",
    "PRIMARY": "which listing is kept as the main one",
    "LEFT_BEHIND": "something still points at the listing that was merged away",
    "COUNTER": "a row count is not what the merge predicted",
    "PDF_VISIBLE": "which pricing PDFs are visible",
    "LOSER_ROW": "the merged-away listing's row",
    "LOCATION": "the venue's location",
    "ARRAY_DUP": "a duplicated entry in a list",
    "DUP_ROW": "a duplicated row",
    "UNPLANNED_CHANGE": "a row changed that the merge was not meant to touch",
    "OUTSIDE_ROW": "a row outside the two listings changed",
    "OWNER_ONLY": "a field that only the owner should change",
    "HISTORY": "the merge history record",
    "FILL_IF_BLANK": "a blank field that should have been filled from the merged-away listing",
}


def venue_name(p, fallback: str = "this venue") -> str:
    """The venue's name for a message: the card title is '<Name> listed N times'; else the survivor's V-id; else a generic word."""
    t = str((p or {}).get("title") or "").strip()
    t = re.sub(r"\s+listed\s+\d+\s+times?\s*$", "", t).strip(" *_`")
    if t:
        return t
    sv = str(((p or {}).get("payload") or {}).get("survivor") or "").strip()
    return sv or fallback


def card_link(p, name: str = "") -> str:
    """A clickable Slack link to the card, built from the card's stored channel + message ts (no API call, no extra scope; same
    shape as feedback_watch/vendor_actions). Unknown channel/ts -> 'card not found' (never a link that goes nowhere)
    (owner 2026-11-29: 'i need a link from tullebot when it wants me to refer to something')."""
    p = p or {}
    chan, ts = str(p.get("channel") or "").strip(), str(p.get("ts") or "").strip()
    if not (re.fullmatch(r"[CGD][A-Z0-9]+", chan) and re.fullmatch(r"\d+\.\d+", ts)):
        return "(card not found)"
    import config
    url = f"https://{config.slack_domain()}.slack.com/archives/{chan}/p{ts.replace('.', '')}"
    tt = str(p.get("thread_ts") or "").strip()
    if tt and tt != ts and re.fullmatch(r"\d+\.\d+", tt):               # a card that is itself a thread reply
        url += f"?thread_ts={tt}&cid={chan}"
    label = f"Open the {name} card" if name else "Open the card"
    return f"<{url}|{re.sub(r'[<>|]', '', label)}>"


_TAIL_LINK = re.compile(r"\s*(<https?://[^<>]*>)\s*$")


def cut(text: str, limit: int) -> str:
    """Shorten `text` to `limit` characters WITHOUT ever cutting a trailing Slack link: the wording gives way, the link stays whole
    (QA 2026-11-29: reason[:600] chopped the link mid-way)."""
    text = str(text or "")
    if len(text) <= limit:
        return text
    m = _TAIL_LINK.search(text)
    if not m or len(m.group(1)) + 2 >= limit:
        return text[:limit]
    link, head = m.group(1), text[:m.start()].rstrip()
    room = limit - len(link) - 1
    if len(head) > room:
        head = head[:max(room - 1, 0)].rstrip()
        sp = head.rfind(" ")
        if sp > room * 0.6:
            head = head[:sp].rstrip(" ,;:-")
        head += "…"
    return f"{head} {link}"


def _with(text: str, link: str) -> str:
    return f"{text} {link}" if link else text


def code_words(text: str) -> str:
    """Plain words for one failed/warned check line ('SNAPSHOT x1 ...' -> 'a detail of the listings ...')."""
    m = re.match(r"\s*([A-Z][A-Z_]+)", str(text or ""))
    return CODES.get(m.group(1) if m else "", "a result the check did not expect")


def cant_cause(text: str) -> str:
    """Why the check could not run, in plain words (from batch_checker.cant / interactions._check texts)."""
    t = str(text or "").lower()
    if "preview" in t or "no answer" in t or "nobody was watching" in t or "xano" in t:
        return "the database did not answer"
    if "too long" in t:
        return "the check took too long"
    if "didn't start" in t or "stopped" in t or "makes no sense" in t:
        return "the checker did not run properly"
    if "is gone" in t or "are gone" in t:
        return "the saved state it compares against is missing"
    return "the check could not run"


def before_fail_reason(text: str, fails=None) -> str:
    known = [CODES[c] for f in [*(fails or []), text] for c in re.findall(r"\b([A-Z][A-Z_]{3,})\b", str(f)) if c in CODES]
    return "; ".join(dict.fromkeys(known[:2])) or "a result the check did not expect, see Details"


def skipped_before(name: str, reason: str, link: str = "") -> str:
    return _with(f"Skipped {name}: nothing was changed. Its two listings don't pass the pre-merge check ({reason}). It needs a person; "
                 f"its card stays open. The list carries on.", link)


def paused_cant_check(name: str, text: str, link: str = "") -> str:
    return (f"Paused before {name}: I couldn't read the listings ({cant_cause(text)}), so nothing was sent. Nothing was changed. "
            f"Press Resume to try again." + (f" {link}" if link else ""))


def paused_drift(name: str, functions) -> str:
    import pins
    return (f"Merging is off until the bot is updated: {pins.describe(functions)} in Xano {'are' if len(functions) > 1 else 'is'} "
            f"not the cop{'ies' if len(functions) > 1 else 'y'} the price check was written against. Nothing was sent for {name}; "
            f"your approval and the queue are kept. Pressing Resume would not help, so there is no Resume button.")


def drift_cleared(n: int) -> str:
    return (f"The bot is up to date with the Xano functions again. {n} approved merge{'s are' if n != 1 else ' is'} still "
            f"waiting. Nothing runs until you press Resume.")


def skipped_cant_pair(name: str) -> str:
    return (f"Skipped {name}: nothing was changed. The check can't run for this pair, so it needs a person. Its card stays "
            f"open and the queue carries on.")


def cardless_head(n: int, drift: bool = False) -> str:
    if not n:
        return "No merges without a card are left to take out from this list. Nothing from it has been merged."
    return (f"{n} approved merge{'s are' if n != 1 else ' is'} waiting in the queue with no card of {'their' if n != 1 else 'its'} "
            f"own. Nothing has been merged. " + ("Take out any you don't want." if drift else "Take out any you don't want before pressing Resume."))


def queue_total(total: int, cardless: int) -> str:
    return (f"{total} merge{'s remain' if total != 1 else ' remains'} queued in total "
            f"({total - cardless} with a card, {cardless} without).")


def resume_plan(n: int, lists_on: bool, auto_on: bool) -> str:
    run = (f"{n} queued merge{'s' if n != 1 else ''} will run, one at a time, after the usual checks." if n
           else "No merges are waiting in the queue.")
    return (f"{run} Merge lists are {'ON (an unfinished list carries on)' if lists_on else 'off'}. "
            f"Automatic merges are {'ON' if auto_on else 'off'}.")


def cardless_line(p: dict, pos) -> str:
    pl = p.get("payload") or {}
    snaps = pl.get("snapshots") or {}
    out = [f"*{pos}. {venue_name(p)}*"]
    for v in [pl.get("survivor")] + list(pl.get("losers") or []):
        r = snaps.get(v) or {}
        bits = [str(r.get(k) or "").strip() for k in ("Name", "Address", "State")]
        out.append(f"• `{v}` " + (", ".join(b for b in bits if b) or "details not stored") + (" (kept)" if v == pl.get("survivor") else ""))
    return "\n".join(out)


def paused_after(name: str, r: dict, warns: list, link: str = "") -> str:
    bits = [code_words(x) for x in (r.get("fails") or [])[:2]]
    if warns:
        bits += [code_words(x) if re.match(r"\s*[A-Z][A-Z_]+", str(x)) else "a note from the check (see Details)" for x in warns[:2]]
    if not bits:
        bits = [cant_cause(r.get("text")) if r.get("cant") else "the check did not pass"]
    what = "I could not confirm the result" if r.get("cant") else "one result differs from what I predicted"
    return (f"Paused after merging {name}. The merge went through, but {what}: {'; '.join(dict.fromkeys(bits))}. "
            f"Look at the card: press Undo merge if it looks wrong, otherwise Resume." + (f" {link}" if link else ""))


def paused_ended(name: str, to: str, link: str = "") -> str:
    what = {"partial": "stopped half-done", "unknown": "ended in an unknown state"}.get(to, "failed")
    return (f"Paused: the merge of {name} {what}. Some of it may have been changed. Look at the card: press Undo merge if it looks "
            f"wrong, otherwise Resume." + (f" {link}" if link else ""))


def paused_restart_before(name: str, link: str = "") -> str:
    return (f"Paused before {name}: the bot restarted while it was checking the listings. Nothing was changed, and your approval is "
            f"kept (it is first in line). Press Resume to run it." + (f" {link}" if link else ""))


def paused_restart_after(name: str, link: str = "") -> str:
    return (f"Paused after merging {name}: the bot restarted before the after-merge check finished, so I don't know whether it came "
            f"out right. Look at the card (Details); press Undo merge if it looks wrong, otherwise Resume." + (f" {link}" if link else ""))


def paused_list_item(list_name: str, i, name: str, why: str = "", link: str = "") -> str:
    return " ".join(x for x in (f"Paused in merge list {list_name} at item {i} ({name}): this merge did not go through as expected.",
                                why.strip(), "It may or may not have been changed: look at the card. Press Undo merge if it was "
                                "applied and looks wrong, otherwise Resume.", link) if x)
