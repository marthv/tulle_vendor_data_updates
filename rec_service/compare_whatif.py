"""Compare what-ifs (REC_COMPARE_WHATIF, 2026-12-10; from Des's screen-share of Compare on 2026-12-09).

Pure helpers for compare.py. Nothing here reads Xano and nothing calls a model. Every number comes from compare.py's own
cost inputs (estimate.compute), so the page, the Assistant and this block can never disagree. What Tulle holds per venue
is ONE peak-Saturday price and ONE lowest-Saturday price plus the months each applies to (table 36). It holds no Friday,
Sunday or weekday price on this path, so a day of the week can never change a total here, and the honest answer is a
sentence saying so. Nothing is ranked and no sentence calls a difference good or bad: "$X less" / "$X more" only.
"""
import datetime as dt
import re

MONTHS = ("January", "February", "March", "April", "May", "June", "July", "August", "September", "October",
          "November", "December")
DAYS = {"friday": "Friday", "saturday": "Saturday", "sunday": "Sunday", "weekday": "a weekday"}
_RANGE = re.compile(r"\b([a-z]{3,9})\.?\s*(?:to|through|thru|until|-|–|—)\s*([a-z]{3,9})\b", re.I)


def _mon(word):
    """1..12 for a month name or its 3+ letter prefix ('Jan', 'Sept', 'October'); None for anything else. A bare lowercase
    'may' is the verb, not the month."""
    w = str(word or "").strip().rstrip(".")
    if len(w) < 3 or (w == "may"):
        return None
    lw = w.lower()
    if lw == "sept":
        return 9
    return next((i + 1 for i, m in enumerate(MONTHS) if m.lower().startswith(lw)), None)


def month_set(raw):
    """{1..12} named by a PDF's month text: 'Jan, Feb', 'May through October', 'November - March' (a range wraps the year).
    Text with no month names -> empty set (never a guess)."""
    t = " ".join(str(raw or "").split())
    out = set()
    for a, b in _RANGE.findall(t):
        i, j = _mon(a), _mon(b)
        if i and j:
            k = i
            while True:
                out.add(k)
                if k == j:
                    break
                k = k % 12 + 1
            t = t.replace(a, " ", 1).replace(b, " ", 1)
    for m in re.findall(r"[A-Za-z]{3,9}", t):
        k = _mon(m)
        if k:
            out.add(k)
    return out


def fmt_months(s):
    """{6,7,8,9,10} -> 'Jun to Oct'; {1,2,12} -> 'Dec to Feb'; {1,3} -> 'Jan, Mar'."""
    s = sorted(s or ())
    if not s:
        return ""
    runs, cur = [], [s[0]]
    for m in s[1:]:
        if m == cur[-1] + 1:
            cur.append(m)
        else:
            runs.append(cur)
            cur = [m]
    runs.append(cur)
    if len(runs) > 1 and runs[0][0] == 1 and runs[-1][-1] == 12:     # December into January is one run
        runs = [runs[-1] + runs[0]] + runs[1:-1]
    out = []
    for r in runs:
        n = [MONTHS[k - 1][:3] for k in r]
        out.append(n[0] if len(n) == 1 else ", ".join(n) if len(n) == 2 else "%s to %s" % (n[0], n[-1]))
    return ", ".join(out)


# ---------------------------------------------------------------- the couple's inputs

def parse_when(raw):
    """{"month": 1..12 | None, "day": 'friday'|'saturday'|'sunday'|'weekday' | None} from args.when, or None.
    Accepts {"month": 3 | "March", "day": "Friday"} or {"date": "2027-03-12"} (month and weekday read from the date)."""
    if not isinstance(raw, dict):
        return None
    month, day = None, None
    d = raw.get("date")
    if d:
        try:
            x = dt.date.fromisoformat(str(d)[:10])
            month = x.month
            day = ("weekday", "weekday", "weekday", "weekday", "friday", "saturday", "sunday")[x.weekday()]
        except ValueError:
            pass
    m = raw.get("month")
    if m not in (None, "") and not isinstance(m, bool):
        try:
            k = int(m)
        except (TypeError, ValueError):
            k = _mon(m)
        month = k if k and 1 <= k <= 12 else month
    dd = str(raw.get("day") or "").strip().lower()
    day = dd if dd in DAYS else day
    if day == "saturday":
        day = None          # Saturday is the basis of every price we hold
    return {"month": month, "day": day} if (month or day) else None


def profile_month(v):
    """Month 1..12 of the profile's Wedding_Date (ISO string or ms timestamp), or None."""
    if v in (None, "", 0):
        return None
    try:
        d = (dt.datetime.fromtimestamp(v / 1000 if v > 1e11 else v, dt.timezone.utc) if isinstance(v, (int, float))
             else dt.datetime.fromisoformat(str(v)[:10]))
    except (ValueError, OverflowError, OSError):
        return None
    return d.month


def when_label(when):
    if not when:
        return ""
    bits = []
    if when.get("month"):
        bits.append(MONTHS[when["month"] - 1])
    if when.get("day"):
        bits.append(DAYS[when["day"]])
    return ", ".join(bits)


# ---------------------------------------------------------------- what each venue's data says about dates

def dates_of(sp):
    """The months a venue's PDF ties to its peak and lowest Saturday prices (table 36), from the matched space row."""
    sp = sp or {}
    peak, low = month_set(sp.get("Months__Highest_Pricing")), month_set(sp.get("Months__Lowest_Pricing"))
    both = peak & low
    return {"peak": sorted(peak - both), "low": sorted(low - both),
            "peak_text": fmt_months(peak - both), "low_text": fmt_months(low - both)}


def season_for(dates, month, has_low):
    """'low' | 'peak' | None for a month: None = the PDF lists this month under neither price."""
    if not month or not dates:
        return None
    if has_low and month in dates.get("low", ()):
        return "low"
    if month in dates.get("peak", ()):
        return "peak"
    return None


def scenario(dates, has_low, when):
    """What a (month, day) means for one venue. season: 'low'|'peak'|None (Tulle holds no separate price for that month: the
    total shown is the peak Saturday price); note: one plain sentence when the data does not vary by what was asked, else None.
    Nothing here says what the venue's own document contains: only what Tulle's data holds."""
    when = when or {}
    month, day = when.get("month"), when.get("day")
    season = season_for(dates, month, has_low)
    notes = []
    if month and season is None:
        notes.append("Tulle's data has no separate price for %s at this venue, so the total shown is its peak Saturday price, "
                     "unchanged. Check the pricing PDF for %s." % (MONTHS[month - 1], MONTHS[month - 1]))
    if day:
        notes.append("Comparing %s date is not available here yet, so this total stays at the Saturday price." % _DAY_PHRASE[day])
    return {"season": season if month else None, "month": month, "day": day, "note": " ".join(notes) or None}


_DAY_PHRASE = {"friday": "a Friday", "saturday": "a Saturday", "sunday": "a Sunday", "weekday": "a weekday"}


# ---------------------------------------------------------------- other costs a venue names (never added to the total)

_EXTRA_SKIP = re.compile(r"admin|service charge|gratuity|\btax\b|wedding day|ceremony|not listed", re.I)
_EXTRA_NAME = re.compile(r"(?:[A-Z][A-Za-z&/'-]*\s+){0,4}(?i:fee|deposit|charge)\b")
_AMOUNT = re.compile(r"\$\s*([\d,]+(?:\.\d+)?)")


def extras_of(sp):
    """Other costs this venue's data names that are NOT in the total: [{name, amount | None}]. An amount only when the fee
    text gives a flat dollar figure in the same sentence as that name; otherwise the name alone (the PDF has the figure).
    Admin / service, tax and the ceremony / wedding-day fee are left out: the total already has them or the card shows them."""
    sp = sp or {}
    out = []
    for d in (x.strip() for x in str(sp.get("Additional_Fees_Description") or "").split(";")):
        m, nm = _AMOUNT.search(d), _EXTRA_NAME.search(d)
        if m and nm and not _EXTRA_SKIP.search(nm.group(0)) and not _EXTRA_SKIP.search(d.split("$")[0]):
            if not any(o["name"].lower() == nm.group(0).strip().lower() for o in out):
                out.append({"name": nm.group(0).strip(), "amount": int(float(m.group(1).replace(",", "")))})
    for n in (x.strip() for x in str(sp.get("Additional_Fees") or "").split(";")):
        if n and not _EXTRA_SKIP.search(n) and not any(n.lower() in o["name"].lower() or o["name"].lower() in n.lower() for o in out):
            out.append({"name": n, "amount": None})
    return out


# ---------------------------------------------------------------- the "what changed" block

def _money(n):
    return "$" + format(int(round(n)), ",")


def _lines(c):
    return {l["key"]: l for l in (c or {}).get("lines") or []}


def moved(before, after):
    """Line items whose amount differs: [{key, label, before, after}] in the table's order."""
    b, a = _lines(before), _lines(after)
    out = []
    for k in ("rental", "ceremony", "food", "service"):
        x, y = b.get(k), a.get(k)
        if x and y and int(x.get("amount") or 0) != int(y.get("amount") or 0):
            out.append({"key": k, "label": y.get("label") or x.get("label"), "before": int(x.get("amount") or 0),
                        "after": int(y.get("amount") or 0)})
    return out


def _food_minimum(c):
    return any(l.get("key") == "food" and l.get("minimum_applies") for l in (c or {}).get("lines") or [])


def venue_change(name, vid, b, a, changed, scen, same_basis):
    """One venue's row. b / a: cost dicts (before / after) or None. changed: set of 'guests', 'month', 'day'."""
    row = {"vendor_id": vid, "name": name, "before": None, "after": None, "diff": None, "moved": [], "note": None}
    if not (b and a):
        row["note"] = "No total yet for this venue, so there is nothing to compare."
        return row
    row.update(before=int(b["total"]), after=int(a["total"]), diff=int(a["total"]) - int(b["total"]), moved=moved(b, a))
    notes = []
    if scen.get("note"):
        notes.append(scen["note"])
    if "guests" in changed and b.get("at_minimum") and a.get("at_minimum") and b.get("guests") == a.get("guests"):
        notes.append("Priced at its %s-guest minimum both times, so the guest count does not move this total." % a.get("guests"))
    if "guests" in changed and row["diff"] == 0 and not notes and _food_minimum(b) and _food_minimum(a):
        notes.append("Its food and drink minimum applies at both counts, so the guest count does not move this total.")
    if "month" in changed and not scen.get("note") and row["diff"] == 0 and same_basis:
        notes.append("Tulle's data has the same price for both months, so the date does not change this total.")
    if row["diff"] == 0 and not notes:
        notes.append("No change for this venue.")
    row["note"] = " ".join(notes) or None
    return row


def summary_text(wc):
    """The block as one plain paragraph (stored with the widget, read back by later turns)."""
    if not wc:
        return ""
    bits = []
    for r in wc.get("venues") or []:
        if r.get("diff") is None:
            bits.append("%s: %s" % (r["name"], r.get("note") or "no total"))
            continue
        d = abs(r["diff"])
        way = "no change" if not d else "%s %s" % (_money(d), "less" if r["diff"] < 0 else "more")
        mv = "; ".join("%s %s to %s" % (m["label"], _money(m["before"]), _money(m["after"])) for m in r["moved"])
        bits.append("%s %s to %s (%s%s)%s" % (r["name"], _money(r["before"]), _money(r["after"]), way, ": " + mv if mv else "",
                                                " " + r["note"] if r.get("note") else ""))
    body = "; ".join(bits)
    return "Changed %s. %s" % (wc.get("what") or "inputs", body if body.endswith(".") else body + ".")


def describe_change(prev_guests, guests, prev_when, when):
    out = []
    if prev_guests and guests and prev_guests != guests:
        out.append("guests %d to %d" % (prev_guests, guests))
    pm, cm = (prev_when or {}).get("month"), (when or {}).get("month")
    if pm != cm:
        out.append("month from %s to %s" % (MONTHS[pm - 1] if pm else "the peak Saturday price", MONTHS[cm - 1] if cm else "the peak Saturday price"))
    pd, cd = (prev_when or {}).get("day"), (when or {}).get("day")
    if pd != cd:
        out.append("day %s to %s" % (DAYS[pd] if pd else "Saturday", DAYS[cd] if cd else "Saturday"))
    return ", ".join(out)


# ---------------------------------------------------------------- continuation prompts (only what the data can answer)

def followups(venues, guests, when, profile_month_=None, ask_ok=False):
    """Up to 4 follow-up prompts for a full-level compare. Each is offered ONLY when its answer exists in the two venues'
    own data: a guest count only when it changes at least one total; a month only when a venue lists it as peak or lowest.
    kind 'whatif' = the card re-runs in place with `args` (no model); kind 'ask' = typed to the Assistant.
    No label carries a price. Nothing here says one option is better."""
    full = [v for v in venues if v.get("cost")]
    if len(full) < 1:
        return []
    out = []
    probes = [v.get("_probe") or {} for v in full]
    for g in sorted({int(x) for p in probes for x in (p.get("guests") or {})}, reverse=True):
        cur = {v["vendor_id"]: (v.get("_after_cost") or v["cost"])["total"] for v in full}
        moves = any((p.get("guests") or {}).get(g) not in (None, cur.get(v["vendor_id"])) for v, p in zip(full, probes))
        if moves and g != guests and len(out) < 2:
            out.append({"id": "guests-%d" % g, "kind": "whatif", "label": "What if we had %d guests?" % g, "args": {"guests": g}})
    cur_month = (when or {}).get("month")
    months = []      # the months this couple could try, taken from what the venues themselves list
    if profile_month_ and profile_month_ != cur_month:
        for v, p in zip(full, probes):
            if (p.get("season_by_month") or {}).get(profile_month_):
                months.append((profile_month_, "What if our date is in %s?" % MONTHS[profile_month_ - 1]))
                break
    for v, p in zip(full, probes):
        low = (v.get("dates") or {}).get("low") or []
        if v.get("off_peak") and low and low[0] != cur_month and not any(m == low[0] for m, _ in months):
            months.append((low[0], "What about a %s Saturday?" % MONTHS[low[0] - 1]))
            break
    for m, label in months[:2]:
        out.append({"id": "month-%d" % m, "kind": "whatif", "label": label, "args": {"when": {"month": m}}})
    if ask_ok and len(full) >= 2:
        out.append({"id": "ask-makeup", "kind": "ask", "label": "What makes up the difference?",
                    "text": "What makes up the difference between these totals?"})
    return out[:4]
