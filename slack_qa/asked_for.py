"""The one weekly list of venues couples asked for and we don't list (ASKED_FOR_LIST=1, off by default; owner
2026-12-17: "a short weekly list instead" of task cards). It is the last section of the Monday #feedback digest.

Two sources the bot can already read, both read-only:
  * Xano table venue_lookup_log: rows with a miss outcome (includes the misses the Assistant's model answered,
    which post no notice). Only `normalized`, the two place hints, user_id and created_at are used: `typed` is the
    couple's message and is never shown (it is only looked at to catch an email address read as a name).
  * the "*Venue not in Tulle*" notices in #feedback.

Not visible from here: searches the model answered without a venue keyword, rows the log lost on a restart, and a
miss the log calls "found" or "best" because a look-alike was shown.
"""
from __future__ import annotations

import re
import string

import dedupe
import reports
import trends
from cards import esc

MISS_OUTCOMES = ("not_found", "elsewhere")
WINDOW_DAYS = 28
NAME_MAX = 60
WORDS_MAX = 8
META = "asked_for_list"          # {"shown": {key: {name, loc, possible}}, "added": {key: ts}}
QUESTION_WORDS = {"is", "are", "do", "does", "did", "can", "could", "what", "whats", "how", "where", "when", "why",
                  "which", "who"}
# nothing a couple typed is shown except a venue name: a word from a sentence turns the whole row into a count
SENTENCE_WORDS = {"hi", "hello", "hey", "i", "im", "ive", "am", "we", "weve", "my", "our", "me", "us", "you", "your",
                  "it", "this", "that", "they", "is", "are", "want", "wants", "need", "looking", "please", "thanks",
                  "can", "could", "would", "have", "do", "does"}
MAIL_WORDS = {"dot", "gmail", "yahoo", "hotmail", "outlook", "icloud", "aol", "protonmail"}
NUMBER_WORDS = {"zero", "oh", "one", "two", "three", "four", "five", "six", "seven", "eight", "nine"}
ASKING = re.compile(r"^\s*(?:is|are|do you (?:have|list)|does tulle (?:have|list)|have you got|what about|how about)\s+", re.I)
ASKING_END = re.compile(r"(?:\s+(?:listed|available|on (?:tulle|here|your (?:site|list))))?(?:\s+yet)?\s*\?*\s*$", re.I)
STATES = trends.US_STATES | set(trends.ABBR_STATE.values())


def _squash(t: str) -> str:
    return re.sub(r"[^a-z0-9]", "", str(t or "").lower())


def venue_name(raw: str) -> str:
    """"Is X listed?" -> "X". Anything that isn't that shape of question is returned as it came."""
    s = " ".join(str(raw or "").split())
    m = ASKING.match(s)
    return ASKING_END.sub("", s[m.end():]) if m else s


def bad_name(name: str, typed: str = "") -> bool:
    """True unless this reads as a bare venue name; when unsure it is True (the row is only counted). A person's
    name on its own cannot be told from a venue by rule."""
    s = " ".join(str(name or "").split())
    words = dedupe.norm(s).split()
    if not words or len(s) > NAME_MAX or len(words) > WORDS_MAX:
        return True
    if "@" in s or re.search(r"https?:|www\.", s, re.I) or sum(c.isdigit() for c in s) >= 7:
        return True
    if len(words) > 1 and words[-1] in ("com", "net", "org"):          # the log strips "@" and dots
        return True
    sq = _squash(s)
    if any(sq in _squash(e) or _squash(e) in sq for e in trends.EMAIL.findall(str(typed or ""))):
        return True
    if set(words) & (SENTENCE_WORDS | MAIL_WORDS) or "name is" in " ".join(words):
        return True
    if any(a in NUMBER_WORDS and b in NUMBER_WORDS for a, b in zip(words, words[1:])):
        return True
    # "Pat and Sam": two capitalised words joined; the log is all lower case, so there any "and" is unsure
    if re.search(r"\b[A-Z][\w'\u2019-]*\s*(?:\s[Aa]nd\s|&|\+)\s*[A-Z]", s) or (s == s.lower() and {"and"} & set(words)):
        return True
    if re.fullmatch(r"\S+\s*(?:\s(?:and|And|AND)\s|&|\+)\s*\S+", s):
        return True
    if s.endswith("?") or (len(words) >= 3 and words[0] in QUESTION_WORDS):
        return True
    return trends.not_a_venue(s)


def state_of(name: str, loc: str = "") -> str:
    """The state a request gave (location field, else the end of the name), as a full name; "" when none."""
    for part in reversed([dedupe.norm(p) for p in str(loc or "").split(",")] + [""]):
        words = part.split()
        for tail in (" ".join(words[-3:]), " ".join(words[-2:]), words[-1] if words else ""):
            if tail in STATES:
                return tail
            if tail in trends.ABBR_STATE:
                return trends.ABBR_STATE[tail]
    words = dedupe.norm(name).split()
    for n in (2, 1):
        tail = " ".join(words[-n:])
        if len(words) > n and tail in STATES:
            return tail
    last = words[-1] if len(words) > 1 else ""
    return trends.ABBR_STATE[last] if last in ("nj", "ny", "nyc", "atl", "tx", "ca", "philly", "dc") else ""


def collect(messages: list[dict], log_rows: list[dict] | None, now: float) -> dict:
    """{"misses": [{name, loc, couple, ts, src}], "unmatched": n}. Internal / test accounts are left out.
    `couple` is only used to count distinct couples and never leaves this process."""
    from feedback_watch import post_text

    since = now - WINDOW_DAYS * 86400
    misses, unmatched = [], set()

    def add(src, ts, uid, email, name, loc, typed=""):
        if reports.is_internal(uid, email):
            return
        couple = str(uid) if uid else (email or "").lower()
        raw, name = name, venue_name(name)
        if bad_name(name, typed):
            unmatched.add((couple, _squash(raw)[:200], "" if couple else ts))
            return
        if loc and (trends.EMAIL.search(loc) or "@" in loc or len(loc) > 80):
            loc = ""
        misses.append({"name": " ".join(name.split()), "loc": loc, "couple": couple, "ts": ts, "src": src})

    for m in messages:
        text = post_text(m)
        if not trends.VENUE_REQ.search(text) or any(b.get("type") == "actions" for b in m.get("blocks") or []):
            continue
        try:
            ts = float(m.get("ts") or 0)
        except (TypeError, ValueError):
            continue
        if not since <= ts <= now:
            continue
        vr = trends.parse_venue_request(text)
        if vr:
            add("notice", ts, vr["user_id"], vr["email"], vr["name"], vr["loc"])
        elif not trends._internal(text):
            unmatched.add(("", "", ts))
    for r in log_rows or []:
        if r.get("outcome") not in MISS_OUTCOMES:
            continue
        ts = reports._uid(r.get("created_at")) / 1000
        if not since <= ts <= now:
            continue
        loc = ", ".join(str(x).strip() for x in (r.get("city_hint"), r.get("state_hint")) if x and str(x).strip())
        add("log", ts, reports._uid(r.get("user_id")), "", str(r.get("normalized") or ""), loc, r.get("typed"))
    return {"misses": misses, "unmatched": len(unmatched)}


def _listed(name: str, loc: str, rows: list[dict]) -> tuple[bool, bool]:
    """(listed, may be listed). A request that named no place is never "listed": a same-name venue somewhere only
    marks its line."""
    confirmed, possible, _closest = trends.listed_match(name, loc, rows)
    state = state_of(name, loc)
    if state:
        here = [r for r in confirmed if trends.place_matches({state}, r)]
        possible, confirmed = possible + [r for r in confirmed if r not in here], here
    if not (state or trends.request_places(name, loc)):
        possible, confirmed = confirmed + possible, []
    return bool(confirmed), bool(possible)


def _groups(misses: list[dict], added_at: dict) -> dict[str, list]:
    """key = normalised name, plus the state when one was given. A couple's request without a state is folded into
    their own request for that name with one."""
    stated: dict[tuple, str] = {}
    tagged = []
    for m in misses:
        base, state = trends.request_key(m["name"], m["loc"]), state_of(m["name"], m["loc"])
        if base == "vreq:":
            continue
        tagged.append((base, state, m))
        if state and m["couple"]:
            stated.setdefault((base, m["couple"]), state)
    groups: dict[str, list] = {}
    for base, state, m in tagged:
        state = state or stated.get((base, m["couple"]), "")
        key = f"{base}|{state}" if state else base
        if m["ts"] > added_at.get(key, 0):
            groups.setdefault(key, []).append(m)
    return groups


def build(found: dict, vendor_rows: list[dict] | None, state: dict, now: float) -> tuple[list[dict], dict]:
    """(entries, {"added", "already", "state"}). One entry per name and state, most couples first, then newest.
    vendor_rows=None = the listings could not be read: nothing drops off and the saved state is left as it was."""
    prev, added_at = dict(state.get("shown") or {}), dict(state.get("added") or {})
    visible = None if vendor_rows is None else [r for r in vendor_rows
                                                if "Validated_Data" not in r or not dedupe.is_hidden(r)]
    groups = _groups(found["misses"], added_at)
    entries, shown, added, already = [], {}, 0, 0
    for key, g in groups.items():
        possible = listed = False
        where = key.partition("|")[2]
        if visible is not None:
            checks = [(_listed(m["name"], m["loc"] or where, visible), bool(where or trends.request_places(
                m["name"], m["loc"]))) for m in g]
            possible = any(c or p for (c, p), _placed in checks)
            # listed: some request is confirmed and every request that named a place is in that listing's place
            listed = any(c for (c, _p), _ in checks) and all(c for (c, _p), placed in checks if placed)
        if listed:
            if key in prev:
                added, added_at[key] = added + 1, now
            else:
                already += 1
            continue
        newest = max(g, key=lambda m: m["ts"])
        spelled = next((m for m in sorted(g, key=lambda m: -m["ts"]) if m["src"] == "notice"), newest)
        name = re.sub(r"[*_~`]", "", trends.clean_request(spelled["name"]))
        name = string.capwords(name) if name == name.lower() else name
        entries.append({"name": name, "state": string.capwords(where), "couples": len({m["couple"] for m in g}),
                        "newest": newest["ts"], "possible": possible})
        shown[key] = {"name": spelled["name"], "loc": spelled["loc"] or where, "possible": possible}
    if visible is not None:
        for key, p in prev.items():                        # on the last list, no request left in the window
            if key not in groups and _listed(p.get("name") or "", p.get("loc") or "", visible)[0]:
                added, added_at[key] = added + 1, now
        keep = now - 2 * WINDOW_DAYS * 86400
        state = {"shown": shown, "added": {k: t for k, t in added_at.items() if t >= keep}}
    entries.sort(key=lambda e: (-e["couples"], -e["newest"], e["name"].lower()))
    return entries, {"added": added, "already": already, "state": state}


def lines(entries: list[dict], info: dict, found: dict, log_read: str, listings_read: bool) -> list[str]:
    """The list as Slack lines. log_read: "ok", "partial" or "no"."""
    def line(e):
        where = f" ({e['state']})" if e["state"] else ""
        return (f"• {esc(e['name'])}{where}: {e['couples']} couple{'s' if e['couples'] != 1 else ''}"
                + (" (we may already list it)" if e["possible"] else ""))

    order = f"(last {WINDOW_DAYS} days; most couples first, then newest)"
    out = [f"*Venues couples asked for that we don't list {order}*"]
    out += [line(e) for e in entries if not e["possible"]] or ["• None."]
    maybe = [line(e) for e in entries if e["possible"]]
    if maybe:
        out += [f"*Asked for, and worth checking against our listings {order}*"] + maybe
    if info["added"]:
        n = info["added"]
        out.append(f"{n} asked-for venue{'s were' if n != 1 else ' was'} added since the last list.")
    notes = []
    n_log = sum(1 for m in found["misses"] if m["src"] == "log")
    n_note = len(found["misses"]) - n_log
    notes.append(f"Read {n_log} misses from the lookup log and {n_note} from #feedback notices (one miss can be in "
                 "both; a couple counts once).")
    u = found["unmatched"]
    notes.append(f"{u} miss{'es were' if u != 1 else ' was'} not readable as a venue name and "
                 f"{'are' if u != 1 else 'is'} not listed.")
    if info["already"]:
        notes.append(f"{info['already']} asked-for names are already listed under another spelling.")
    if log_read == "no":
        notes.append("WARNING: the lookup log could not be read, so misses the Assistant answered itself are absent.")
    elif log_read == "partial":
        notes.append("WARNING: the lookup log hit the page cap, so this list may be incomplete.")
    if not listings_read:
        notes.append("WARNING: our listings could not be read, so added venues have not been taken off.")
    out.append("_" + " ".join(notes) + "_")
    return out


def read_log(xano) -> tuple[list[dict] | None, str]:
    if not getattr(xano, "enabled", False):
        return None, "no"
    try:
        tid = xano.find_table(reports.VENUE_LOG)
        if not tid:
            return None, "no"
        rows, truncated = xano.rows(tid)
    except Exception:  # noqa: BLE001 - the list still goes out from the notices, and says so
        trends.log.exception("asked-for list: lookup log read failed")
        return None, "no"
    return rows, "partial" if truncated else "ok"
