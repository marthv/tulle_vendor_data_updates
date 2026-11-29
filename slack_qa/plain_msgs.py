"""Plain-English wording for everything the merge queue says to the owner in Slack (owner 2026-11-29: "these errors are difficult to
read"). Order of every message: what happened (with the venue name), whether anything was changed, whether it is safe, which button to
press. Technical detail (check codes, V-ids, fn/table names) goes in a separate context line, never in the first sentence."""
from __future__ import annotations

import re

TIE_WARN = "capitalisation tie (fn54 reads rows unsorted)"        # merge_checker.py: two room names differ only in capital letters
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
    known = [CODES[m.group(1)] for f in [*(fails or []), text] for m in [re.search(r"([A-Z][A-Z_]{3,})", str(f))]
             if m and m.group(1) in CODES]
    return "; ".join(dict.fromkeys(known[:2])) or "a result the check did not expect, see Details"


def skipped_before(name: str, reason: str) -> str:
    return (f"Skipped {name}: nothing was changed. Its two listings don't pass the pre-merge check ({reason}). It needs a person; "
            f"its card stays open. The list carries on.")


def paused_cant_check(name: str, text: str) -> str:
    return (f"Paused before {name}: I couldn't read the listings ({cant_cause(text)}), so nothing was sent. Nothing was changed. "
            f"Press Resume to try again.")


def paused_after(name: str, r: dict, warns: list) -> str:
    bits = [code_words(x) for x in (r.get("fails") or [])[:2]]
    if warns:
        bits += [code_words(x) if re.match(r"\s*[A-Z][A-Z_]+", str(x)) else "a note from the check (see Details)" for x in warns[:2]]
    if not bits:
        bits = [cant_cause(r.get("text")) if r.get("cant") else "the check did not pass"]
    what = "I could not confirm the result" if r.get("cant") else "one result differs from what I predicted"
    return (f"Paused after merging {name}. The merge went through, but {what}: {'; '.join(dict.fromkeys(bits))}. "
            f"Look at the card: press Undo merge if it looks wrong, otherwise Resume.")


def paused_ended(name: str, to: str) -> str:
    what = {"partial": "stopped half-done", "unknown": "ended in an unknown state"}.get(to, "failed")
    return (f"Paused: the merge of {name} {what}. Some of it may have been changed. Look at the card: press Undo merge if it looks "
            f"wrong, otherwise Resume.")


def paused_restart_before(name: str) -> str:
    return (f"Paused before {name}: the bot restarted while it was checking the listings. Nothing was changed, and your approval is "
            f"kept (it is first in line). Press Resume to run it.")


def paused_restart_after(name: str) -> str:
    return (f"Paused after merging {name}: the bot restarted before the after-merge check finished, so I don't know whether it came "
            f"out right. Look at the card (Details); press Undo merge if it looks wrong, otherwise Resume.")


def paused_list_item(list_name: str, i, name: str, why: str = "") -> str:
    return " ".join(x for x in (f"Paused in merge list {list_name} at item {i} ({name}): this merge did not go through as expected.",
                                why.strip(), "It may or may not have been changed: look at the card. Press Undo merge if it was "
                                "applied and looks wrong, otherwise Resume.") if x)
