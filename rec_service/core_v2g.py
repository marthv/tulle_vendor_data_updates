"""REC_CORE_V2 round four (2026-12-12): claims checked against the data of the SAME turn, and the last two reply-shape rules.

The rule is the one the three failed rounds taught: nothing here rewrites a sentence, and nothing here matches a phrase alone. A sentence is
removed only when the data of this turn (this turn's tool results, the cards of this turn, the couple's profile and own words) says it is
false. Everything is pure (no network) and reached only when config.CORE_V2 is on. The final guard in core_v2f.guard still has the last word.

  * superlatives: "X is the lowest / cheapest ..." against the totals (or rental fees, or bands) of the same turn
  * bands: "$5K-$6K" next to a venue against that venue's own band
  * budget: "your $200,000 budget" and a "40-50% ... $80,000 to $100,000" derivation against the couple's profile budget
  * the Forever line never ends a reply (reorder only)
  * a closing question without a single valid chip is not asked (drop only)
"""
import json
import re

import core_v2c as c2
import core_v2e as e2

# ------------------------------------------------------------------------------------------------ the turn's venue figures


def _num(x):
    return float(x) if isinstance(x, (int, float)) and not isinstance(x, bool) and x > 0 else None


def _key(name):
    return " ".join(c2._norm(name))


def _label_total(label):
    m = re.search(r"\$\s?(\d[\d,]*)", str(label or ""))
    return float(m.group(1).replace(",", "")) if m else None


class Rec:
    """What one turn's data says about one venue (by name): exact totals (with the guest count), rental fees, and bands."""

    def __init__(self, name):
        self.name = name
        self.key = _key(name)
        self.totals = []        # (value, guests or None)
        self.rentals = []       # exact rental fees
        self.bands = []         # (low, high, "total" | "rental")

    def add_total(self, v, g=None):
        v = _num(v)
        if v and (v, g) not in self.totals:
            self.totals.append((v, g))

    def add_rental(self, v):
        v = _num(v)
        if v and v not in self.rentals:
            self.rentals.append(v)

    def add_band(self, lo, hi, label=""):
        if isinstance(lo, (int, float)) and isinstance(hi, (int, float)) and hi > lo:
            kind = "rental" if str(label or "").strip().lower().startswith("rental") else "total"
            b = (float(lo), float(hi), kind)
            if b not in self.bands:
                self.bands.append(b)


def _absorb(rec, d):
    pr = d.get("pricing") if isinstance(d.get("pricing"), dict) else {}
    est = pr.get("estimate") if isinstance(pr.get("estimate"), dict) else {}
    if est:
        rec.add_total(est.get("total_before_tax_and_gratuity"), est.get("guests"))
    if isinstance(d.get("estimate"), dict):
        rec.add_total(d["estimate"].get("total_before_tax_and_gratuity"), d["estimate"].get("guests"))
    if d.get("estimate_total") is not None:
        rec.add_total(d.get("estimate_total"), d.get("estimate_guests"))
    elif d.get("estimate_label"):
        rec.add_total(_label_total(d.get("estimate_label")), d.get("estimate_guests"))
    vf = d.get("venue_fee_range")
    if isinstance(vf, list) and len(vf) == 2 and all(isinstance(x, (int, float)) for x in vf):
        if vf[0] == vf[1]:
            rec.add_rental(vf[0])
    for line in (pr.get("lines") or []) if isinstance(pr.get("lines"), list) else []:
        if isinstance(line, dict) and line.get("line") == "Rental fee":
            rec.add_rental(line.get("amount"))
    pb = d.get("price_band") or d.get("estimate_band")
    if isinstance(pb, dict):
        rec.add_band(pb.get("low"), pb.get("high"), pb.get("label"))


def records(evidence=(), cards=()):
    """{name key: Rec} from this turn's tool results (JSON strings or objects) and its cards."""
    out = {}

    def rec_for(name):
        k = _key(name)
        if not k:
            return None
        if k not in out:
            out[k] = Rec(str(name))
        return out[k]

    def walk(o):
        if isinstance(o, dict):
            nm = o.get("name")
            if isinstance(nm, str) and nm.strip() and (o.get("vendor_id") or "pricing" in o or "price_band" in o or "estimate_label" in o):
                r = rec_for(nm)
                if r:
                    _absorb(r, o)
            for v in o.values():
                walk(v)
        elif isinstance(o, list):
            for x in o:
                walk(x)
    for e in evidence or []:
        try:
            walk(json.loads(e) if isinstance(e, str) else e)
        except Exception:
            continue
    for c in cards or []:
        if isinstance(c, dict) and isinstance(c.get("name"), str):
            r = rec_for(c["name"])
            if r:
                _absorb(r, c)
    return out


def names_in(sentence, recs):
    """Recs whose name appears in the sentence (whole words, 4+ characters)."""
    t = " " + " ".join(c2._norm(sentence)) + " "
    out = []
    for r in recs.values():
        if len(r.key) < 4:
            continue
        k = r.key[4:] if r.key.startswith("the ") and len(r.key) > 8 else r.key       # "The Prospect Park Boathouse" is "Prospect Park Boathouse" in a sentence
        if (" " + r.key + " ") in t or (" " + k + " ") in t:
            out.append(r)
    return out


# ------------------------------------------------------------------------------------------------ dollar figures
_DOLLAR = re.compile(r"\$\s?(\d{1,3}(?:,\d{3})+|\d+)(\.\d+)?\s?([kK]\b)?")


def figures(text):
    out = []
    for m in _DOLLAR.finditer(text or ""):
        v = float(m.group(1).replace(",", "") + (m.group(2) or ""))
        out.append(v * 1000 if m.group(3) else v)
    return out


def _near(a, b, tol=0.02):
    return abs(a - b) <= max(tol * max(a, b), 1.0)


# ------------------------------------------------------------------------------------------------ "lowest / cheapest" claims
_SUPER = re.compile(r"\b(?:lowest|cheapest|least expensive|most affordable|least costly|lowest[- ]priced|lowest[- ]cost)\b", re.I)
_NEG = re.compile(r"\b(?:not|isn'?t|aren'?t|wasn'?t|weren'?t|never|neither|nor|hardly|nowhere near|far from|than)\b|n't\b", re.I)
_OTHER_MEASURE = re.compile(r"\b(?:food|per[- ]?(?:head|guest|person|plate)|a head|minimum|ceremony|service|tax|gratuity|tip|deposit|every line|each line|"
                            r"on every|per hour|per person|bar|beverage|drink|catering|fee for|lines)\b", re.I)
_RENTAL = re.compile(r"\brental\b|\bvenue fee\b|\bsite fee\b", re.I)
_CARDS_ONLY = re.compile(r"\b(?:of|among|out of|from|between)\s+(?:the\s+|these\s+|those\s+|all\s+)?(?:\w+\s+){0,2}(?:three|two|four|five|these|those|them|shown|listed|picks|options|ones|above|below)\b"
                         r"|\b(?:these|those|the\s+(?:three|two|four|five))\s+(?:venues?|options|picks|places|ones)\b|\bof (?:the|these) (?:\w+ ){0,2}(?:venues?|options)\b", re.I)


def _measure(sentence, m):
    """"total" | "rental" | None (a different line item: cannot be checked) for the superlative found at m."""
    # only the words right next to the superlative say WHAT is lowest ("lowest rental band", "cheapest food minimum"); further out sit the standard
    # "before tax and gratuity" and "including an estimated ceremony line", which describe the total, not another line item
    after = sentence[m.end():m.end() + 20]
    before = sentence[max(0, m.start() - 16):m.start()]
    if _RENTAL.search(after) or _RENTAL.search(before):
        return "rental"
    if _OTHER_MEASURE.search(before + " " + after):
        return None
    return "total"


def _x_value(r, measure, sent_figs):
    """(kind, value, guests) of venue r on the measure, preferring the figure the sentence itself quotes; None when r has nothing on it."""
    if measure == "total":
        c = [(v, g) for v, g in r.totals if any(_near(v, f) for f in sent_figs)] or r.totals
        if c:
            return ("total", c[0][0], c[0][1])
        c = [b for b in r.bands if b[2] == "total"]
        if c:
            return ("band_total", c[0][0], None)
    else:
        c = [v for v in r.rentals if any(_near(v, f) for f in sent_figs)] or r.rentals
        if c:
            return ("rental", c[0], None)
        c = [b for b in r.bands if b[2] == "rental"]
        if c:
            return ("band_rental", c[0][0], None)
    return None


def _lower_than(kind, x, g, other):
    """Names of venues in `other` (Recs) whose value on the same measure is strictly lower than x."""
    out = []
    for r in other:
        if kind == "total":
            vs = [v for v, gg in r.totals if (g is None or gg is None or gg == g)]
        elif kind == "rental":
            vs = list(r.rentals)
        elif kind == "band_total":
            vs = [b[0] for b in r.bands if b[2] == "total"]
        else:
            vs = [b[0] for b in r.bands if b[2] == "rental"]
        if not vs:
            continue
        lowest = min(vs)
        lower = (lowest < x) if kind.startswith("band") else (lowest < x * 0.98 - 1)
        if lower:
            out.append(r.name)
    return out


def false_superlative(sentence, universe_all, universe_cards, own=None):
    """DATA check. True when the sentence calls one venue the lowest / cheapest and another venue of the same turn has a lower figure on the same
    measure. `own` = the card the sentence belongs to (a card's reason), else the one venue the sentence names (or whose quoted figure it carries).
    A sentence we cannot tie to exactly one venue and one measure is never judged. A claim scoped to "these three" is judged on the cards only."""
    m = _SUPER.search(sentence or "")
    if not m or _NEG.search(sentence[:m.start()][-45:]):
        return False
    measure = _measure(sentence, m)
    if measure is None:
        return False
    sent_figs = figures(sentence)
    universe = universe_cards if _CARDS_ONLY.search(sentence) else universe_all
    if own is not None:
        x_rec = own
    else:
        named = names_in(sentence, universe_all)
        if len(named) == 1:
            x_rec = named[0]
        elif not named and sent_figs:
            hits = [r for r in universe_all.values() if any(_near(v, f) for v, _ in r.totals for f in sent_figs)]
            if len(hits) != 1:
                return False
            x_rec = hits[0]
        else:
            return False
    xv = _x_value(x_rec, measure, sent_figs)
    if not xv:
        return False
    kind, x, g = xv
    others = [r for r in universe.values() if r.key != x_rec.key]
    return bool(_lower_than(kind, x, g, others))


# "nothing under $28k" while a result is lower
_NONE_UNDER = re.compile(
    r"\b(?:nothing|none(?:\s+of\s+(?:these|those|them|the\s+\w+))?|no\s+(?:venues?|options?|results?|matches?|one)|not\s+(?:one|a\s+single(?:\s+one)?))\s+"
    r"(?:\w+\s+){0,2}?(?:(?:comes?|came|falls?|fell|is|are|was|were|sits?|lands?|fits?)\s+)?(?:in\s+)?(?:at\s+or\s+)?(?:under|below|less\s+than|beneath)\s+\$\s?(\d[\d,]*(?:\.\d+)?)\s?([kK]\b)?",
    re.I)


def false_nothing_under(sentence, universe_all, universe_cards):
    m = _NONE_UNDER.search(sentence or "")
    if not m:
        return False
    n = float(m.group(1).replace(",", "")) * (1000 if m.group(2) else 1)
    if n < 1000:
        return False
    universe = universe_cards if _CARDS_ONLY.search(m.group(0)) or re.search(r"\bnone\s+of\s+(?:these|those|them|the)\b", m.group(0), re.I) else universe_all
    return any(v < n * 0.98 for r in universe.values() for v, _ in r.totals)


def drop_false_superlatives(text, evidence, cards):
    """(text, dropped sentences). Drop-only; the card reasons are handled by `blank_false_reasons`."""
    allr, cardr = records(evidence, cards), records([], cards)
    if not allr:
        return text, []
    return e2.drop_sentences(text, lambda s: false_superlative(s, allr, cardr) or false_nothing_under(s, allr, cardr))


def blank_false_reasons(cards, evidence):
    """Names of cards whose reason ("Lowest total, about $14,927 ...") is a superlative or a band the turn's data contradicts. The caller sets the
    reason to "" (a whole reason is one sentence: nothing is rewritten)."""
    allr, cardr = records(evidence, cards), records([], cards)
    bad = []
    for c in cards or []:
        if not isinstance(c, dict) or not isinstance(c.get("reason"), str) or not c["reason"].strip():
            continue
        own = allr.get(_key(c.get("name")))
        if own is None:
            continue
        r = c["reason"]
        if false_superlative(r, allr, cardr, own=own) or false_band(r, [own]):
            bad.append(c.get("name"))
    return bad


# ------------------------------------------------------------------------------------------------ bands
_BAND = re.compile(r"\$\s?(\d+(?:\.\d+)?)\s?[kK]?\s*(?:-|–|—|to)\s*\$?\s?(\d+(?:\.\d+)?)\s?[kK]\b")


def bands_in(sentence):
    out = []
    for m in _BAND.finditer(sentence or ""):
        lo, hi = float(m.group(1)) * 1000, float(m.group(2)) * 1000
        if hi > lo:
            out.append((lo, hi))
    return out


def false_band(sentence, venues):
    """DATA check. `venues` = the Recs the sentence is about. Every "$aK-$bK" in it must equal a band that one of them carries; a venue with no
    band in the data is never judged."""
    bs = bands_in(sentence)
    if not bs or not venues or any(not v.bands for v in venues):
        return False
    have = [(b[0], b[1]) for v in venues for b in v.bands]
    return any(not any(_near(lo, h0, 0.001) and _near(hi, h1, 0.001) for h0, h1 in have) for lo, hi in bs)


def drop_false_bands(text, evidence, cards):
    allr = records(evidence, cards)
    if not allr:
        return text, []

    def pred(s):
        if not bands_in(s):
            return False
        named = names_in(s, allr)
        return bool(named) and false_band(s, named)
    return e2.drop_sentences(text, pred)


# ------------------------------------------------------------------------------------------------ the couple's budget
_BUDGET_FIG = re.compile(
    r"(?:\b(?:your|their|the|our|my|total|overall|wedding)\s+(?:(?:total|overall|wedding)\s+)?\$\s?(\d{1,3}(?:,\d{3})+|\d+)(\.\d+)?\s?([kK]\b)?\s+(?:total\s+|wedding\s+)?budget\b"
    r"|\bbudget\s+(?:of|is|at|was|:)\s+(?:about\s+|around\s+)?\$\s?(\d{1,3}(?:,\d{3})+|\d+)(\.\d+)?\s?([kK]\b)?)", re.I)
_HYPO = re.compile(r"\b(?:if|what if|would|were|suppose|say|imagine|assuming|could|might|raise|increase|lower|cut|bump)\b", re.I)
_PCT_PAIR = re.compile(r"(\d{1,2})\s*(?:-|–|to)\s*(\d{1,2})\s*(?:%|percent)", re.I)
_MONEY_PAIR = re.compile(r"\$\s?(\d{1,3}(?:,\d{3})+|\d+)(\.\d+)?\s?([kK]\b)?\s*(?:-|–|to)\s*\$?\s?(\d{1,3}(?:,\d{3})+|\d+)(\.\d+)?\s?([kK]\b)?", re.I)


def _money(a, dec, k):
    v = float((a or "0").replace(",", "") + (dec or ""))
    return v * 1000 if k else v


def false_budget(sentence, allowed):
    """DATA check against `allowed` (the profile budget, the stated maximum, and any figure the couple typed). Two shapes only:
    "your $200,000 budget" / "budget of $200,000" naming a total that is none of them, and "40-50% of the total, $80,000 to $100,000" whose
    dollars are not those percentages of an allowed budget. A what-if ("if your budget were...") is never judged."""
    allowed = [float(a) for a in allowed or [] if isinstance(a, (int, float)) and a > 0]
    if not allowed or not sentence or _HYPO.search(sentence):
        return False
    for m in _BUDGET_FIG.finditer(sentence):
        g = m.groups()
        a, dec, k = (g[0], g[1], g[2]) if g[0] else (g[3], g[4], g[5])
        v = _money(a, dec, k)
        if v >= 5000 and not any(_near(v, b, 0.015) for b in allowed):
            return True
    p, mp = _PCT_PAIR.search(sentence), _MONEY_PAIR.search(sentence)
    if p and mp:
        lo, hi = _money(mp.group(1), mp.group(2), mp.group(3)), _money(mp.group(4), mp.group(5), mp.group(6) or mp.group(3))
        if lo >= 1000 and hi > lo:
            p1, p2 = int(p.group(1)) / 100.0, int(p.group(2)) / 100.0
            return not any(_near(lo, p1 * b, 0.04) and _near(hi, p2 * b, 0.04) for b in allowed)
    return False


def drop_false_budget(text, allowed):
    return e2.drop_sentences(text, lambda s: false_budget(s, allowed))


def allowed_budgets(profile_budget, stated_budget, messages):
    """The budget figures the couple actually gave: their profile, a maximum stated this chat, and any dollar figure in THEIR OWN messages."""
    out = [b for b in (profile_budget, stated_budget) if isinstance(b, (int, float)) and b > 0]
    for m in messages or []:
        if isinstance(m, dict) and m.get("role") == "user" and isinstance(m.get("content"), str):
            out.extend(figures(m["content"]))
    return out


# ------------------------------------------------------------------------------------------------ the Forever line never ends a reply
_FOREVER = re.compile(r"\bforever\b", re.I)


def forever_not_last(text):
    """REORDER only. When the last sentence of the reply is the Forever line (a sentence that names Forever), it moves to just before the closing
    question, or before the last other sentence when there is no question. Nothing is removed or changed. A reply that is nothing but that line is
    left alone. (6414: "...close to? I can order these by distance." followed by "The exact prices ... come with Forever.")"""
    t = (text or "").strip()
    if not t:
        return text
    paras = [p for p in re.split(r"\n\s*\n", t) if p.strip()]
    sents = [[s for s in c2._sentences(p.replace("\n", " ")) if s.strip()] for p in paras]
    flat = [(i, j) for i, ss in enumerate(sents) for j in range(len(ss))]
    if len(flat) < 2:
        return text
    li, lj = flat[-1]
    last = sents[li][lj]
    if not _FOREVER.search(last) or last.rstrip().endswith("?"):
        return text
    # the closing block: from the last question sentence (and what follows it) when there is one, else the last non-Forever sentence
    qpos = None
    for pos in range(len(flat) - 1, -1, -1):
        i, j = flat[pos]
        if sents[i][j].rstrip().endswith("?"):
            qpos = pos
            break
    others = [pos for pos, (i, j) in enumerate(flat[:-1]) if not _FOREVER.search(sents[i][j])]
    if not others:
        return text
    start = qpos if (qpos is not None and qpos < len(flat) - 1) else others[-1]
    if start == 0:
        return text                                    # it would open the reply: the upsell never opens the reply either
    si, sj = flat[start]
    before = [list(ss) for ss in sents]
    before[li] = before[li][:lj]                       # the Forever line leaves the end
    # rebuild: paragraphs up to the block, the Forever line as its own paragraph, then the block
    out = []
    for i, ss in enumerate(before):
        if i < si:
            if ss:
                out.append(" ".join(ss))
        elif i == si:
            head, tail = ss[:sj], ss[sj:]
            if head:
                out.append(" ".join(head))
            out.append(last.strip())
            if tail:
                out.append(" ".join(tail))
        else:
            if ss:
                out.append(" ".join(ss))
    return "\n\n".join(out)


# ------------------------------------------------------------------------------------------------ a question without chips is not asked
def drop_question_without_chips(text, chips):
    """(text, dropped?). A closing question whose chips are all gone is not asked: the question (and the one short plain sentence that may follow
    it) leaves, the body stays. Never empties the reply."""
    import core_v2f
    if chips or not c2.closing_question(text):
        return text, False
    body, q = core_v2f.split_closing(text)
    if not q or not body.strip():
        return text, False
    return body.rstrip(), True


# ------------------------------------------------------------------------------------------------ the last shape rules, after every other step
def finalize(result):
    """The finished model reply, after free-mode sanitising and the upsell line (app._refine_in_chat), under REC_CORE_V2 only:
      1. the Forever line never ends the reply (reorder only; every value of REC_FREE_PRICING and every plan reaches this one place);
      2. a closing question with no chip left is not asked (drop only);
      3. a bare "Yes, ..." chip with no question to answer is not shown.
    Returns a new dict (the input is not changed) and logs 2 and 3 in result["v2_diag"]["closing_dropped"] (an id, no text)."""
    out = dict(result)
    text = out.get("text")
    if not isinstance(text, str) or not text.strip():
        return out
    out["text"] = forever_not_last(text)
    chips = list(out.get("chips") or [])
    ids = list(out.get("chip_ids") or [])
    text2, dropped = drop_question_without_chips(out["text"], chips)
    why = ""
    if dropped:
        out["text"], why = text2, "no_chips"
    elif chips and not c2.closing_question(out["text"]):
        keep = [i for i, c in enumerate(chips) if not c2._YES.match(str(c).strip())]
        if len(keep) != len(chips):
            out["chips"] = [chips[i] for i in keep]
            if len(ids) == len(chips):
                out["chip_ids"] = [ids[i] for i in keep]
            why = "orphan_chips"
    if why and isinstance(out.get("v2_diag"), dict):
        out["v2_diag"] = dict(out["v2_diag"], closing_dropped=out["v2_diag"].get("closing_dropped") or why)
    return out
