"""The one weekly list of venues couples asked for and we don't list (ASKED_FOR_LIST=1, off by default; owner
2026-12-17: "a short weekly list instead" of task cards). It is the last section of the Monday #feedback digest.

Two sources the bot can already read, both read-only:
  * Xano table venue_lookup_log: rows with a miss outcome (includes the misses the Assistant's model answered,
    which post no notice). Only `normalized`, the two place hints, user_id and created_at are used: `typed` is the
    couple's message and is never shown (it is only looked at to catch an email address read as a name).
  * the "*Venue not in Tulle*" notices in #feedback.

Read first (2026-12-27). Three tiers:
  * team list: a name the owner said yes to, or one that reads as a venue name (a venue word plus a word of its own) AND
    was asked for by two or more accounts or is the name of a listing we have;
  * held: every other name, sent only to the owner's own DM (QA_OWNER_USER_ID) with a yes / no; a yes puts it on the next
    team list;
  * count only, never text, to anyone: sentences, emails, phones, links, numbers, questions.

Not visible from here: searches the model answered without a venue keyword, rows the log lost on a restart, and a
miss the log calls "found" or "best" because a look-alike was shown.
"""
from __future__ import annotations

import hashlib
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

ACTION_YES, ACTION_NO = "tb_asked_yes", "tb_asked_no"
ACTIONS = (ACTION_YES, ACTION_NO)
HELD_META, REVIEW_META = "asked_for_held", "asked_for_review"   # {id: {key, name}}, {key: "yes" | "no"}
HELD_PER_MESSAGE, HELD_MESSAGES, TEAM_ACCOUNTS = 20, 5, 2
NUMBERS_SPOKEN = NUMBER_WORDS | {"ten", "eleven", "twelve", "thirteen", "fourteen", "fifteen", "sixteen", "seventeen",
                                 "eighteen", "nineteen", "twenty", "thirty", "forty", "fifty", "sixty", "seventy",
                                 "eighty", "ninety", "hundred", "thousand"}
NOT_A_START = {"a", "an", "any", "anyone", "anything", "some", "something", "somewhere", "there"}
VENUE_WORDS = {"acres", "ballroom", "barn", "barns", "brewery", "castle", "cellars", "center", "centre", "chapel",
               "chateau", "club", "conservatory", "cottage", "courtyard", "creek", "distillery", "estate", "estates",
               "farm", "farms", "gallery", "garden", "gardens", "grove", "hall", "hill", "hills", "hollow", "hotel",
               "house", "inn", "lake", "library", "lodge", "loft", "manor", "mansion", "meadow", "meadows", "mill",
               "museum", "orchard", "park", "pavilion", "ranch", "resort", "retreat", "ridge", "springs", "stables",
               "tavern", "terrace", "villa", "vineyard", "vineyards", "warehouse", "winery"}
# words of a wish or a plan, not of a name
WISH_WORDS = {"a", "an", "affordable", "any", "april", "around", "august", "best", "budget", "cheap", "close", "cost",
              "december", "dollars", "february", "for", "guests", "in", "indoor", "january", "july", "june", "large",
              "march", "may", "near", "nice", "november", "october", "outdoor", "over", "people", "pretty", "price",
              "rustic", "september", "small", "some", "under", "venue", "venues", "wedding", "weddings", "with",
              "within"}
JOINING_WORDS = {"the", "at", "of", "on", "by", "and"}


def _squash(t: str) -> str:
    return re.sub(r"[^a-z0-9]", "", str(t or "").lower())


def venue_name(raw: str) -> str:
    """"Is X listed?" -> "X". Anything that isn't that shape of question is returned as it came."""
    s = " ".join(str(raw or "").split())
    m = ASKING.match(s)
    return ASKING_END.sub("", s[m.end():]) if m else s


def private(name: str, typed: str = "") -> bool:
    """True = text nobody is shown, not even the owner: a sentence, a question, an email, a phone, a link, numbers."""
    s = " ".join(str(name or "").split())
    words = dedupe.norm(s).split()
    if not words or len(s) > NAME_MAX or len(words) > WORDS_MAX:
        return True
    if "@" in s or "$" in s or s.endswith("?") or re.search(r"https?:|www\.", s, re.I) or sum(c.isdigit() for c in s) >= 4:
        return True
    if len(words) > 1 and words[-1] in ("com", "net", "org"):
        return True
    sq = _squash(s)
    if any(sq in _squash(e) or _squash(e) in sq for e in trends.EMAIL.findall(str(typed or ""))):
        return True
    if set(words) & (SENTENCE_WORDS | MAIL_WORDS) or "name is" in " ".join(words):
        return True
    if len(words) >= 3 and words[0] in QUESTION_WORDS:
        return True
    if words[0] in NOT_A_START:          # also what is left of "is there ..." or "do you have a ..."
        return True
    return any(a in NUMBERS_SPOKEN and b in NUMBERS_SPOKEN for a, b in zip(words, words[1:]))


def venue_pattern(name: str) -> bool:
    """A positive test, for what the whole team may read without anyone reading it first: 2 to 6 plain words, one of them a
    venue word, one of them the venue's own, none of them a wish."""
    s = " ".join(str(name or "").split())
    if not re.fullmatch(r"(?:[^\W\d_]|[ '\u2019.\-&])+", s):
        return False
    words = dedupe.norm(s).split()
    if not 2 <= len(words) <= 6 or set(words) & WISH_WORDS or not set(words) & VENUE_WORDS:
        return False
    return bool(set(words) - VENUE_WORDS - JOINING_WORDS - STATES - trends.PLACE_WORDS) and not trends.not_a_venue(s)


def _plain(name: str) -> str:
    words = dedupe.norm(name).split()
    return "".join(words[1:] if words[:1] == ["the"] and len(words) > 1 else words)


def review_key(e: dict) -> str:
    return f"{_plain(e['name'])}|{str(e.get('state') or '').lower()}"


def split(entries: list[dict], held: list[dict], vendor_rows: list[dict] | None, review: dict) -> tuple[list, list, int]:
    """(for the team, held for the owner, answered no). `entries` read as venue names; `held` were refused as names but are
    not private, so they only reach the team on a yes. A listing's name is shown as we spell it, never as it was typed."""
    ours = {}
    for r in vendor_rows or []:
        ours.setdefault(_plain(r.get("Name") or ""), str(r.get("Name") or ""))
    team, keep, refused = [], [], 0
    for e, was_refused in [(e, False) for e in entries] + [(e, True) for e in held]:
        said = review.get(review_key(e))
        if said == "no":
            refused += 1
            continue
        known = ours.get(_plain(e["name"]))
        joined = bool(re.search(r"&|\+|\band\b", e["name"], re.I))
        ok = (not was_refused and venue_pattern(e["name"])
              and (bool(known) or (e.get("accounts", 0) >= TEAM_ACCOUNTS and not joined)))
        if said == "yes" or ok:
            team.append(dict(e, name=known) if known else e)
        else:
            keep.append(e)
    team.sort(key=lambda e: (-e["couples"], -e["newest"], e["name"].lower()))
    return team, keep, refused


def held_id(e: dict) -> str:
    return hashlib.sha1(review_key(e).encode()).hexdigest()[:12]


def held_messages(held: list[dict]) -> list[tuple[str, list]]:
    """The owner's-DM messages: one row per held name with a yes and a no. What doesn't fit comes back next week."""
    shown = held[:HELD_PER_MESSAGE * HELD_MESSAGES]
    out = []
    for i in range(0, len(shown), HELD_PER_MESSAGE):
        head = (f"*Asked-for names held back from the team list* ({len(held)}). Only you see this. "
                "*Show* puts a name on the next weekly list.")
        if len(held) > len(shown):
            head += f" {len(held) - len(shown)} more did not fit and come back next week."
        blocks = [{"type": "section", "text": {"type": "mrkdwn", "text": head}}]
        for e in shown[i:i + HELD_PER_MESSAGE]:
            hid = held_id(e)
            where = f" ({e['state']})" if e["state"] else ""
            text = (f"• {esc(e['name'])}{where}: {e['couples']} couple{'s' if e['couples'] != 1 else ''}"
                    + (" (we may already list it)" if e["possible"] else ""))
            blocks.append({"type": "section", "block_id": f"af:{hid}", "text": {"type": "mrkdwn", "text": text}})
            blocks.append({"type": "actions", "block_id": f"afa:{hid}", "elements": [
                {"type": "button", "action_id": ACTION_YES, "value": hid, "text": {"type": "plain_text", "text": "Show"}},
                {"type": "button", "action_id": ACTION_NO, "value": hid,
                 "text": {"type": "plain_text", "text": "Keep private"}}]})
        out.append((head, blocks))
    return out


def answer(store, aid: str, hid: str) -> str:
    """One yes / no press. Returns the line that replaces the buttons ("" = that row is not known any more)."""
    row = (store.meta(HELD_META) or {}).get(hid)
    if not row:
        return ""
    said = "yes" if aid == ACTION_YES else "no"
    store.set_meta(REVIEW_META, dict(store.meta(REVIEW_META) or {}, **{row["key"]: said}))
    return "Will be on the next weekly list." if said == "yes" else "Kept private."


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


def listable(name: str) -> bool:
    """True when the weekly list will carry this request by name (to the team, or held for the owner)."""
    s = venue_name(name)
    return not (private(s) or bad_name(s))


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
    """{"misses": [{name, loc, couple, ts, src}], "held": [the same, for the owner only], "unmatched": n}. Internal / test
    accounts are left out. "held" = refused as a venue name but not private ("Oak and Ivy Barn" reads like two people).
    `couple` is only used to count distinct couples and never leaves this process."""
    from feedback_watch import post_text

    since = now - WINDOW_DAYS * 86400
    misses, held, unmatched = [], [], set()

    def add(src, ts, uid, email, name, loc, typed=""):
        if reports.is_internal(uid, email):
            return
        couple = str(uid) if uid else (email or "").lower()
        raw, name = name, venue_name(name)
        hidden = private(name, typed)
        refused = hidden or bad_name(name, typed)
        if refused:
            unmatched.add((couple, _squash(raw)[:200], "" if couple else ts))
        if hidden:
            return
        if loc and (trends.EMAIL.search(loc) or "@" in loc or len(loc) > 80):
            loc = ""
        (held if refused else misses).append({"name": " ".join(name.split()), "loc": loc, "couple": couple, "ts": ts,
                                              "src": src})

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
    return {"misses": misses, "held": held, "unmatched": len(unmatched)}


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
                        "accounts": len({m["couple"] for m in g if m["couple"].isdigit()}),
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


def lines(entries: list[dict], info: dict, found: dict, log_read: str, listings_read: bool, held: int = 0) -> list[str]:
    """The list as Slack lines. log_read: "ok", "partial" or "no"."""
    def line(e):
        where = f" ({e['state']})" if e["state"] else ""
        return (f"• {esc(e['name'])}{where}: {e['couples']} couple{'s' if e['couples'] != 1 else ''}"
                + (" (we may already list it)" if e["possible"] else ""))

    order = f"(last {WINDOW_DAYS} days; most couples first, then newest)"
    title = "that we don't list" if listings_read else "(not checked against our listings)"
    out = [f"*Venues couples asked for {title} {order}*"]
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
                 f"{'are' if u != 1 else 'is'} not listed (the same couple repeating the same words counts once).")
    if held:
        notes.append(f"{held} asked-for name{'s are' if held != 1 else ' is'} waiting for the owner to read before "
                     "anyone else sees "f"{'them' if held != 1 else 'it'}.")
    if info["already"]:
        n = info["already"]
        notes.append(f"{n} asked-for name{'s are' if n != 1 else ' is'} already listed under another spelling.")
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
