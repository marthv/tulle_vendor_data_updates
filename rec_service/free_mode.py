"""FREE MODE (owner decisions 2026-10-14): signed-in users with no active plan can use the assistant, but
they get NOTHING about price - no dollar figures, ranges, per-head costs, percentages, fees, budget math, and
no relative price claims ("affordable", "budget-friendly", "below typical"). They get picks and non-price
reasons (capacity, style, location, rating, what's included) and every answer sends them to the vendor's
pricing PDF.

Enforced in CODE at three layers, not only in the prompt:
  1. Tools: price-bearing tools (venue_pricing, market_benchmarks, pe_market_rates) are not offered at all,
     and the search / saved / details tools offered are wrappers that drop price params (max_venue_fee,
     max_food_per_person, max_price) and strip every price field from what the model reads (see tools()).
  2. Output text: sanitize_text() drops every sentence that quotes a figure or makes a price claim, then
     makes sure the reply points at the pricing PDF.
  3. Payload: cards are rebuilt from a WHITELIST of non-price keys (card()) with price_locked=True, and
     chips about cost/budget are replaced (chips()).
Pure module (only json/re + the anthropic tool decorator) so it is unit-testable offline.
"""
import json
import re

import chips as _chips   # pure too (no app/config imports)

try:   # tests stub the SDK out; tools() is the only part that needs it
    from anthropic import beta_tool
except Exception:  # pragma: no cover
    beta_tool = None

# ---------------------------------------------------------------- what counts as price talk

# Figures: $ / currency amounts, "38K", "5,000 dollars", percentages.
_FIGURE = re.compile(
    r"[$€£]\s?\d"                                   # $38,000  EUR/GBP too
    r"|\b\d[\d,.]*\s?[kK]\b"                                  # 38K, 5k
    r"|\b\d[\d,.]*\s?(?:dollars?|bucks|usd|grand)\b"           # 5,000 dollars
    r"|\b\d[\d,.]*\s?(?:%|percent\b|per ?cent\b)",             # 22%, 8 percent
    re.I)
# Price language without a figure: relative price claims, budget math, price lines.
_PRICE_WORDS = re.compile(
    r"\b(?:affordab\w*|afford|inexpensive|expensive|pricey|pricier|priciest|cheap|cheaper|cheapest|"
    r"budget[- ]?friendly|bargain|splurge|low[- ]cost|lower[- ]cost|higher[- ]cost|cost[- ]effective|"
    r"economical|overpriced|reasonably priced|well[- ]priced|competitively priced|"
    r"(?:lower|higher|mid|premium|high)[- ]?(?:priced|range price|end price)|"
    r"(?:good|great|best|better|solid) value|value for (?:the )?money|"
    r"costs? (?:less|more)|charges? (?:less|more)|"
    r"(?:within|under|over|above|below|inside|fits?|fitting|stretch(?:es)?|exceeds?|blows?|on) "
    r"(?:your |the |their |a |this )?budget|budget (?:range|math|split|share|breakdown)|of (?:your|the|their) budget|"
    r"(?:below|above|under|over) (?:the )?(?:average|typical|market|state average)|"
    r"typical (?:price|cost|rate)s?|market rates?|price range|price point|"
    r"service charge|gratuit\w*|admin(?:istrative)? fees?|rental fees?|venue fees?|ceremony fees?|"
    r"minimum spend|(?:food|f&b) (?:and|&) (?:drink|beverage) minimum|f&b minimum|food minimum|"
    r"per[- ](?:head|person|guest|plate|hour)|a head|all[- ]in (?:cost|price|total)|"
    r"peak[- ]season (?:saturday )?(?:price|rate)s?|off[- ]peak (?:price|rate)s?|discount\w*|"
    r"tax(?:es)?|sales tax|dollars?)\b",
    re.I)

PDF_STEER = "Open the pricing PDF on each card to see exactly what they charge."
FALLBACK_TEXT = ("Here are picks that fit what you've told me so far. Exact pricing lives in each vendor's PDF "
                 "(and on Tulle plans), so open the pricing PDF on a card to see exactly what they charge.")


def has_price_talk(text):
    """True if text quotes a figure or makes any price / budget claim."""
    t = text or ""
    return bool(_FIGURE.search(t) or _PRICE_WORDS.search(t))


def _sentences(text):
    """Split into sentences, keeping line breaks as their own boundaries."""
    out = []
    for line in (text or "").split("\n"):
        out.extend(p for p in re.split(r"(?<=[.!?])\s+", line) if p.strip())
        out.append("\n")
    return out[:-1] if out else []


# ---------------------------------------------------------------- budget fit (config.FREE_BUDGET_FIT, 2026-11-18)
# Free couples asking "Anything under $10,000?" were told "I can't say here what fits under a set number" (one wrote
# "This has been useless"). With the flag on, each venue gets a VERDICT worked out in code from its real pricing against
# the couple's number - in_budget / about_at_budget / over_budget - and the answer may say those words. Never a figure:
# not the venue's, not the couple's. The verdict phrases below are the ONLY budget words sanitize_text lets through,
# and only in a sentence with no figure at all.
VERDICTS = {"in_budget": "in your budget", "about_at_budget": "about at your budget", "over_budget": "over your budget"}
_VERDICT_PHRASE = re.compile(r"\b(?:in|about at|over) (?:your|their|the couple's) budget\b", re.I)
_MONEY = re.compile(r"\$\s?(\d[\d,]*(?:\.\d+)?)\s*(k|thousand|grand)?\b"
                    r"|\b(\d[\d,]*(?:\.\d+)?)\s*(k|thousand|grand)\b"
                    r"|\b(\d{1,3}(?:,\d{3})+)\b"
                    r"|\b(?:under|below|than|within|to|max|budget|is|of|around|about)\s+(\d{4,7})\b"
                    r"(?!\s*(?:guests?|people|ppl|miles?))",
                    re.I)
_BUDGET_CTX = re.compile(r"\b(?:under|below|less than|within|budget|max(?:imum)?|up to|no more than|at most|fits?|"
                         r"fitting|afford\w*|spend|cap|cheaper than|around|about|price range)\b", re.I)
_OWN_BUDGET = re.compile(r"\b(?:my|our|the) budget\b|\b(?:in|within|under|over|fits?|fit in|on) budget\b|\bafford\w*", re.I)
_RENTAL = re.compile(r"\b(?:venue|rental|site|space|location)\s+(?:fee|fees|cost|costs|price|rental)\b|\brental\b", re.I)


_REFRESH_MSG = re.compile(r"^I updated my wedding details \(", re.I)
_REFRESH_BUDGET = re.compile(r"^I updated my wedding details \([^)]*\bbudget:[^;)]*?(?:→|->)\s*([^;)]+)", re.I)


def budget_target(text, profile_budget=0):
    """The couple's number in dollars from a budget-fit question, else 0. "Anything under $10,000?" -> 10000;
    "fits my $30k budget" -> 30000; "which of these fit our budget?" -> profile_budget. A number needs a budget word
    next to it somewhere in the message, and is ignored under $500 (guest counts, hours)."""
    t = " ".join(str(text or "").split())
    if not t:
        return 0
    # The profile sheet's own message "I updated my wedding details (budget: $10K → $2K). ..." (2026-11-22, real
    # question 6302): the FIRST number is the OLD budget. Judge against the new one (after the arrow), else none.
    rm = _REFRESH_BUDGET.search(t)
    if rm:
        return budget_target("under " + rm.group(1), 0)
    if _REFRESH_MSG.search(t):
        return 0
    if _BUDGET_CTX.search(t):
        for m in _MONEY.finditer(t):
            num = next((g for g in (m.group(1), m.group(3), m.group(5), m.group(6)) if g), None)
            unit = (m.group(2) or m.group(4) or "").lower()
            try:
                n = float(num.replace(",", ""))
            except (TypeError, ValueError, AttributeError):
                continue
            if unit in ("k", "thousand", "grand"):
                n *= 1000
            if n >= 500:
                return int(n)
    if _OWN_BUDGET.search(t):
        try:
            return max(0, int(profile_budget or 0))
        except (TypeError, ValueError):
            return 0
    return 0


def budget_basis(text):
    """'rental' when they asked about the venue / rental fee, else 'all_in' (the estimate for their guest count)."""
    return "rental" if _RENTAL.search(str(text or "")) else "all_in"


def budget_verdict(amount, target):
    """in_budget (under 90% of their number) / about_at_budget (90-110%) / over_budget, or None without both."""
    try:
        a, t = float(amount or 0), float(target or 0)
    except (TypeError, ValueError):
        return None
    if a <= 0 or t <= 0:
        return None
    r = a / t
    return "in_budget" if r < 0.9 else "about_at_budget" if r <= 1.1 else "over_budget"


def _verdict_ok(s):
    """A sentence that only says a verdict: no figure anywhere, and no other price talk once the phrase is out."""
    return (bool(_VERDICT_PHRASE.search(s)) and not _FIGURE.search(s)
            and not re.search(r"\d|\b(?:hundred|thousand|million)s?\b|\b(?:one|two|three|four|five|six|seven|eight|nine|ten|eleven|twelve|fifteen|twenty|thirty|forty|fifty|sixty|seventy|eighty|ninety|few|couple)\s+(?:grand|k)\b", s, re.I)
            and not has_price_talk(_VERDICT_PHRASE.sub(" ", s)))


# ---------------------------------------------------------------- fit verdicts (owner 2026-11-28)
# "Bowery Hotel looks like a workable fit for 100 guests" told a free couple (who can't see cost) the venue suits them,
# though nothing was checked against their budget. The prompt forbids it (RULES); this is the backstop: a bare fit /
# choice verdict becomes "worth a look", so the sentence keeps its facts (guest count, spaces) without the verdict.
_FIT_ADJ = (r"(?:workable|good|great|strong|solid|perfect|ideal|realistic|natural|excellent|wonderful|lovely|fantastic|"
            r"smart|safe|reasonable|terrific|nice|promising|sensible|practical|viable|comfortable)")
_INTENS = r"(?:(?:really|very|genuinely|pretty|truly) )?"
# A verdict about a venue: a verb straight before "a/an/the [adj] fit|match" or "a/an <adj> choice". Never "the ... choice"
# ("the best choice is to book early", "the real choice is yours"), never after not / n't (the sentence keeps its reason).
_FIT_VERB = re.compile(
    r"(?P<verb>(?<![\w'’])(?:is|would be|could be|should be|will be|might be|may be)|['’]s|"
    r"(?<![\w'’])(?P<like>looks|seems|sounds|feels) like) "
    r"(?:(?:a|an|the) %s(?:%s )?(?:fit|match)|(?:a|an) %s%s choice)\b" % (_INTENS, _FIT_ADJ, _INTENS, _FIT_ADJ), re.I)
# The same verdict opening a sentence or a card reason: "Great fit for 100 guests", "A good fit for a city wedding".
_FIT_LEAD = re.compile(r"(?:^|(?<=[.!?:]\s)|(?<=\n))(?P<sp>[ \t]*)"
                       r"(?P<intj>(?:honestly|frankly|overall|really|truly|definitely|clearly|so|yes|all in all|"
                       r"in short|on paper)\s*[,:-]?\s+)?(?:(?:a|an) )?%s%s (?:fit|match)\b"
                       % (_INTENS, _FIT_ADJ), re.I)
_NEGATED = re.compile(r"(?:\b(?:not|never|no)|n['’]t)\s*$", re.I)


def soften_fit(text):
    """(text, n): bare fit verdicts about a venue ("looks like a workable fit", "it's a great fit", "is a great choice",
    "Great fit for 100 guests") reworded to "worth a look", keeping the verb, capitalisation and apostrophes. Left alone:
    facts ("fits 100 guests", "seats up to 115"), negatives ("isn't a good fit because it seats 80"), and generic
    "choice" talk ("the best choice is to book early")."""
    t = text or ""
    n = 0

    def verb(m):
        nonlocal n
        if _NEGATED.search(t[max(0, m.start() - 12):m.start()]):
            return m.group(0)
        n += 1
        v = m.group("verb")
        if m.group("like"):
            v = "Is" if v[:1].isupper() else "is"
        return v + " worth a look"

    def lead(m):
        nonlocal n
        n += 1
        if m.group("intj"):                  # "Honestly, a great fit" -> "Honestly, worth a look"
            return m.group("sp") + m.group("intj") + "worth a look"
        return m.group("sp") + "Worth a look"

    t = _FIT_VERB.sub(verb, t)
    t = _FIT_LEAD.sub(lead, t)
    return t, n


def _sanitize_core(text, allow_verdicts=False):
    """The sentence filter of sanitize_text, without the length check or the PDF pointer: (clean_text, sentences_removed)."""
    kept, removed = [], 0
    for s in _sentences(text):
        # Fit verdicts are softened sentence by sentence; the one exemption is a sentence carrying the code's own budget
        # verdict for its venue (REC_FREE_BUDGET_FIT: "in / about at / over your budget") - that fit has its budget reason.
        if s != "\n" and not (allow_verdicts and _VERDICT_PHRASE.search(s)):
            s = soften_fit(s)[0]
        if s == "\n":
            kept.append(s)
        elif allow_verdicts and _verdict_ok(s):
            kept.append(s)
        elif has_price_talk(s):
            removed += 1
        else:
            kept.append(s)
    clean = re.sub(r"[ \t]*\n[ \t]*", "\n", " ".join(kept)).strip()
    clean = re.sub(r"\n{3,}", "\n\n", re.sub(r" +", " ", clean))
    return clean, removed


def sanitize_text(text, allow_verdicts=False):
    """(clean_text, sentences_removed). Drops each sentence that talks price, then guarantees a pointer to the
    pricing PDF. If too little is left to stand on its own, the whole reply becomes FALLBACK_TEXT.
    allow_verdicts (REC_FREE_BUDGET_FIT): a sentence whose only price talk is one of VERDICTS' phrases is kept."""
    clean, removed = _sanitize_core(text, allow_verdicts)
    if len(clean) < 40:
        return FALLBACK_TEXT, removed + (1 if clean else 0)
    if "pdf" not in clean.lower():
        clean = clean.rstrip() + " " + PDF_STEER
    return clean, removed


def sanitize_text_v2(text, allow_verdicts=False):
    """REC_CORE_V2 (round 3, B3): the same price guard as sanitize_text, but it keeps what V2 built. (clean_text, sentences_removed).
    - The closing question stays the LAST sentence: the pricing-PDF pointer goes before it, never after it. A closing question that itself
      talks price is removed by the guard (hard rule), and the reply then ends without a question.
    - The Forever upsell never opens the reply (core_v2f.upsell_after_answer).
    - Paragraphs are kept."""
    import core_v2c
    import core_v2f
    clean, removed = _sanitize_core(text, allow_verdicts)
    if len(clean) < 40:
        return FALLBACK_TEXT, removed + (1 if clean else 0)
    if "pdf" not in clean.lower():
        q = core_v2c.closing_question(clean)
        i = clean.rfind(q) if q else -1
        if i > 0:
            clean = clean[:i].rstrip() + " " + PDF_STEER + "\n\n" + clean[i:]
        else:
            clean = clean.rstrip() + " " + PDF_STEER
    return core_v2f.upsell_after_answer(clean), removed


# ---------------------------------------------------------------- free-question trial: every form an amount takes
# Used only for a trial account with no price access (free_trial.no_prices), on top of the guard above. Any sentence,
# card reason or chip holding an amount goes. Guest counts, capacities, years, dates, distances, times and
# percentages are not amounts (the guard above has its own, older percent rule).

_ONES = (r"(?:one|two|three|four|five|six|seven|eight|nine|ten|eleven|twelve|thirteen|fourteen|fifteen|sixteen|seventeen|"
         r"eighteen|nineteen)")
_TENS = r"(?:twenty|thirty|forty|fifty|sixty|seventy|eighty|ninety)"
_BIG = r"(?:thirteen|fourteen|fifteen|sixteen|seventeen|eighteen|nineteen|%s(?:[- ]%s)?)" % (_TENS, _ONES)
_NUMW = r"(?:%s|%s|a few|few|a couple(?: of)?|couple of|several|half a|a)" % (_TENS, _ONES)
_NUM = r"(?:\d[\d,.]*|%s)" % _NUMW
_UNIT = (r"(?:guests?|people|persons?|ppl|seats?|seated|standing|attendees|couples?|reviews?|ratings?|photos?|images?|"
         r"miles?|mi|km|kilomet\w*|met(?:er|re)s?|minutes?|mins?|hours?|hrs?|feet|foot|ft|sq|sqft|square|acres?|"
         r"years?|yrs?|days?|weeks?|months?|rooms?|suites?|vehicles?|cars?|spaces?|chairs?|tables?|venues?|weddings?|"
         r"pdfs?|photographers?|vendors?|steps|floors?|capacity)\b")
# what may stand between a number and the unit that makes it ordinary: "1,500 to 2,000 seated guests"
_TO_UNIT = re.compile(r"\+?(?:\s*(?:-|–|—|to|and|or)\s*%s(?:[- ]%s)?(?:\s*(?:thousand|hundred))?)?\+?[\s-]*(?:of\s+)?"
                      r"(?:(?:seated|standing|total|wedding)\s+)?%s" % (_NUM, _NUMW, _UNIT), re.I)
_COUNTED = re.compile(r"(?:\bguests?(?: count| minimum| maximum| capacity| list)?|\bcapacity|\bseats?|\bholds?|"
                      r"\baccommodates?|\bzip(?: code)?|\broute|\bhighway|\bsuite|\bestablished|\bsince)"
                      r"(?:\s+(?:is|of|at|up to|about|around))*\s*:?\s*$", re.I)
_MONTH = (r"(?:January|February|March|April|May|June|July|August|September|October|November|December|"
          r"Jan|Feb|Mar|Apr|Jun|Jul|Aug|Sept?|Oct|Nov|Dec)")
_DATES = re.compile(r"\b%s\.? \d{1,2}(?:st|nd|rd|th)?,? (?:19|20)\d\d\b|\b\d{1,2}/\d{1,2}/\d{2,4}\b|"
                    r"\b(?:19|20)\d\d-\d\d-\d\d\b" % _MONTH)
_PRICE_NEAR = re.compile(r"\b(?:fees?|costs?|costing|prices?|priced|pricing|rates?|rents?|renting|rentals?|charges?|"
                         r"charged|deposit|minimum|packages?|starts?|starting|totals?|quotes?|quoted|runs?|pay|pays|"
                         r"paying|spend|budget|per (?:guest|person|head|plate|hour)|a head|goes for)\b", re.I)
_PRICE_LEAD = re.compile(r"(?:\b(?:fees?|costs?|price|rate|rent|rental|charges?|deposit|minimum|total)\s*"
                         r"(?:(?:is|are|of|at|from|starts at|starting at|runs|:)\s*)|\b(?:starts at|starting at|goes for|"
                         r"costs|you pay|you'd pay)\s+)(?:(?:about|around|just|only|roughly|from|approx\.?)\s+)?$", re.I)
_RANGE_LEAD = re.compile(r"\b(?:up to|between|from|around|about|roughly|closer to|nearly|over|under|approx\.?|is|are|just|only|for|"
                         r"comes? (?:to|in at))\s+$", re.I)
_YEAR_AFTER = re.compile(r"\s*(?:season|wedding|pricing|prices?|rates?|dates?|calendar)\b", re.I)
_PER_AFTER = re.compile(r"\s*(?:\+\+\s*)?(?:(?:per|each|a|an)[- ](?:guest|person|head|plate|hour|chair set)\b|"
                        r"/\s?(?:guest|person|head|pp|hr|hour)\b|pp\b|for each\b)", re.I)
_DIGITS_ANY = re.compile(r"(?<![\w.,/#])(?<!\d:)\d{1,3}(?:,\d{3})+(?![\d,])|(?<![\w.,/#])(?<!\d:)\d+(?:\.\d+)?(?![\d:])")
_PLAIN_AMOUNT = re.compile(
    r"[$€£¥₹]\s?\d|\d\s?[$€£]"                                          # $9  9,800$
    r"|\b(?:usd|eur|gbp|cad|aud|nzd|chf)\s?\d"                          # USD 9,800
    r"|\b\d[\d,.]*[- ]?(?:k|grand|dollars?|euros?|pounds? sterling|bucks|usd|eur|gbp|cad|aud|nzd|chf)\b"
    r"|\b%s[- ](?:dollars?|euros?|bucks)\b"
    r"|\b(?:three|four|five|six)[- ]figures?\b" % _NUMW, re.I)
_SPELLED = re.compile(r"\b(?:%s[- ](?:and[- ])?){0,3}(?:%s|\d[\d.]*)[- ](thousand|grand|hundred)s?\b" % (_NUMW, _NUMW), re.I)
_SPELLED_SMALL = re.compile(r"\b%s\b" % _BIG, re.I)


def _probe(text):
    """The text as a reader sees it: no markdown marks or tags, no line break between a sign and its number."""
    t = re.sub(r"</?[A-Za-z][^>]*>", "", str(text or ""))
    t = re.sub(r"[*_~`]+", "", t).replace("\xa0", " ")
    return re.sub(r"\s+", " ", t).strip()


def join_signs(text):
    """"$\n9,800" / "$**9,800" -> "$9,800", so the sentence split cannot part a sign from its number."""
    return re.sub(r"([$€£]|\b(?:USD|EUR|GBP)\b)[\s*_~`]*(?=\d)", r"\1", str(text or ""))


def own_amounts(texts):
    """The numbers the couple typed themselves ("30,000", "30k")."""
    out = set()
    for text in texts or ():
        for m in re.finditer(r"(\d[\d,]*(?:\.\d+)?)\s?(k\b|thousand|grand)?", str(text or ""), re.I):
            try:
                n = float(m.group(1).replace(",", ""))
            except ValueError:
                continue
            out.add(n * 1000 if m.group(2) else n)
    return out


def _without_own(text, own):
    """Their own number, said as their budget, is not a venue's price."""
    def mask(m):
        n = float(m.group("n").replace(",", "")) * (1000 if m.group("k") else 1)
        return "your budget" if n in own else m.group(0)
    num = r"\$?(?P<n>\d[\d,]*(?:\.\d+)?)\s?(?P<k>k\b|thousand\b|grand\b)?"
    for pat in (r"\b(?:your|our) (?:\w+ )?budget (?:of |is |at |around |about |: ?)?%s(?![\d,])" % num,
                r"\b(?:your|the|a|our) %s (?:\w+ )?budget\b" % num):
        text = re.sub(pat, mask, text, flags=re.I)
    return text


def has_amount(text, own=()):
    """True when the text states an amount of money in any form."""
    t = _probe(text)
    if not t:
        return False
    if own:
        t = _without_own(t, own)
    t = _DATES.sub(" a date ", t)
    if _PLAIN_AMOUNT.search(t):
        return True
    priced = bool(_PRICE_NEAR.search(t))
    for m in _SPELLED.finditer(t):
        if m.group(1).lower() == "grand" and not re.match(r"\s*(?:$|[.,;:!?)-]|for\b|to\b|per\b|a head\b|and\b|or\b|on\b|in\b)",
                                                          t[m.end():], re.I):
            continue                                                    # "one grand ballroom"
        if m.group(1).lower() == "hundred" and not priced:
            continue
        if not _TO_UNIT.match(t, m.end()):
            return True
    for m in _SPELLED_SMALL.finditer(t):
        if not _TO_UNIT.match(t, m.end()) and (_PER_AFTER.match(t, m.end()) or _PRICE_LEAD.search(t[:m.start()])):
            return True
    for m in _DIGITS_ANY.finditer(t):
        raw, before, after = m.group(0), t[:m.start()], t[m.end():]
        if re.match(r"\s?(?:%|percent\b|per ?cent\b|(?:am|pm)\b|a\.m\b|p\.m\b|o'clock|(?:st|nd|rd|th)\b)", after, re.I):
            continue
        if _TO_UNIT.match(t, m.end()) or _COUNTED.search(before):
            continue
        if "," in raw:
            return True
        digits = len(raw.split(".")[0])
        if _PER_AFTER.match(t, m.end()) and digits >= 2:
            return True
        lead = bool(_PRICE_LEAD.search(before))
        if digits >= 4:
            if re.fullmatch(r"(?:19|20)\d\d", raw) and (not lead or _YEAR_AFTER.match(after)):
                continue                                                # a year
            if priced or _RANGE_LEAD.search(before) or not re.search(r"[A-Za-z]", before + after):
                return True
        elif digits >= 2 and lead:
            return True
    return False


def drop_amounts(text, own=()):
    """(text, removed): the text without any sentence that states an amount. Line breaks are kept."""
    lines, removed = [], 0
    for line in join_signs(text).split("\n"):
        parts = [p for p in re.split(r"(?<=[.!?])(?<!approx\.)(?<!est\.)(?<!avg\.)(?<!min\.)\s+", line) if p.strip()]
        kept = [p for p in parts if not has_amount(p, own)]
        removed += len(parts) - len(kept)
        if kept or not parts:
            lines.append(" ".join(kept) if len(kept) < len(parts) else line)
    out = "\n".join(lines)
    return (re.sub(r"\n{3,}", "\n\n", out).strip() if removed else out), removed


# ---------------------------------------------------------------- cards

# Everything a free card may carry. Anything else (venue_fee_range, food_minimum, at_a_glance, price_from,
# price_to, price_label, price_range, estimate_label, ...) is dropped - a whitelist, so a price field added to
# the card shape later stays hidden from free users by default.
CARD_KEYS = ("vendor_id", "vendor_idx", "name", "state", "address", "category", "venue_type",
             "max_capacity_seated", "image", "package_count", "packages_label", "hours_label", "more", "via_more",
             "budget_fit", "setting_tags")   # setting_tags: vibe words (REC_PHOTO_FIRST only); budget_fit: a VERDICTS key, never a figure (REC_FREE_BUDGET_FIT; absent when off)


def card(c):
    """A card safe for a free user: whitelisted keys, description and reason without price sentences."""
    out = {k: c[k] for k in CARD_KEYS if k in c and c[k] not in (None, "")}
    if out.get("budget_fit") not in VERDICTS:
        out.pop("budget_fit", None)
    desc =" ".join(s for s in _sentences(c.get("description") or "") if s != "\n" and not has_price_talk(s))
    if desc.strip():
        out["description"] = desc.strip()[:300]
    reason = soften_fit(c.get("reason") or "")[0]
    out["reason"] = "" if has_price_talk(reason) else reason
    out["price_locked"] = True
    return out


# ---------------------------------------------------------------- chips

_PRICE_CHIP = re.compile(r"cost|price|pricing|cheap|budget|afford|expens|fee|\$|\d\s?k\b|value|deal|minimum|"
                         r"charge|tax|per guest|per head|realistic|spend|money|off[- ]?peak", re.I)
STARTER_CHIPS = ["Try a different style", "Is a venue I like a good fit?", "Outdoor ceremony space",
                 "Change my guest count"]
# REC_COST_TOOLS_IN_CHAT on (2026-10-25): the whole-wedding estimate is open to free users (market averages, not
# vendor prices), so it takes the venue-fit slot the same way it does in chips.STARTER_CHIPS_COST_TOOLS.
STARTER_CHIPS_COST_TOOLS = ["Try a different style", "What will our wedding cost?", "Outdoor ceremony space",
                            "Change my guest count"]
TOPUPS = ["All-inclusive venues", "Bring-your-own-caterer venues", "Outdoor ceremony space", "Waterfront venues",
          "Historic Architecture venues", "Find a photographer"]


def _key(c):
    return re.sub(r"[^a-z0-9 ]", "", (c or "").lower()).strip()


def chips(chip_list, history=(), planning=False):
    """Drop chips about money (cost, cheaper, budget, fees, value, dates = off-peak pricing); top up to 2 from
    TOPUPS, skipping any chip already offered earlier in the chat. planning=True (REC_COST_TOOLS_IN_CHAT on,
    2026-10-25): next-planning-step and action chips pass even though they say "cost" / "budget" - the estimate,
    split and budget status are market averages or the couple's own numbers, and free compare shows only their
    own quotes. Price-FILTERED searches ("Find venues within my venue budget") still drop (chips.free_ok)."""
    offered = {_key(c) for t in history or () if t.get("role") == "assistant" for c in (t.get("chips") or [])}
    out, keys = [], set()
    for c in chip_list or []:
        k = _key(c)
        if k and k not in keys and ((planning and _chips.free_ok(c)) or not _PRICE_CHIP.search(c)):
            out.append(c)
            keys.add(k)
    for c in TOPUPS:
        if len(out) >= 2:
            break
        if _key(c) not in keys and _key(c) not in offered:
            out.append(c)
            keys.add(_key(c))
    for c in TOPUPS:   # everything offered already: repeat rather than show fewer than 2
        if len(out) >= 2:
            break
        if _key(c) not in keys:
            out.append(c)
            keys.add(_key(c))
    return out[:4]


# ---------------------------------------------------------------- cost-tool widgets (2026-10-25)

# Widget types with no vendor price in them: market averages and the couple's own numbers (2026-11-22: an allow-list -
# before, any NEW widget type passed through to free couples unchecked).
_FREE_WIDGETS = frozenset(("cost_estimate", "budget_split", "budget_status", "ww_context"))


def widget(w):
    """A cost-tool widget safe for a free user. Estimate / split / budget status are market averages and the
    couple's own numbers (owner 2026-10-25: allowed). venue_compare must not show vendor PDF pricing: only the
    couple's manual quotes stay, locked=True with reason unlock_pdf_pricing (also for a widget stored while
    they had a plan)."""
    if isinstance(w, dict) and w.get("type") == "wedding_proposal":
        return proposal(w)
    if isinstance(w, dict) and w.get("type") == "venue_side_by_side":   # 2026-11-22: words only, rebuilt from a whitelist
        import compare
        return compare.lock(w)
    if isinstance(w, dict) and w.get("type") == "compare_picker":   # REC_COMPARE_ASK: names + photos only, rebuilt from a whitelist
        import compare
        return compare.lock_picker(w)
    if isinstance(w, dict) and w.get("type") == "cost_lines":   # REC_PHOTO_FIRST: where each part is, no digits
        import photo_first
        return photo_first.lock_cost(w)
    if not isinstance(w, dict) or w.get("type") in _FREE_WIDGETS:
        return w
    if w.get("type") != "venue_compare":   # a type nobody has checked for prices: nothing of it reaches a free couple
        return {"type": w.get("type"), "locked": True}
    return dict(w, rows=[r for r in w.get("rows") or [] if r.get("source") == "manual"], unpriced=[],
                locked=True, reason="unlock_pdf_pricing")


# Whole-wedding estimate rows that name a vendor (owner 2026-11-16: "a vendor is only listed on Tulle because Tulle holds
# their pricing PDF" - what is missing is a number read out of it, not the pricing). Said ONLY when the vendor's PDF
# list was read and has at least one PDF; otherwise the plain line, which claims nothing.
# WHO IS READING decides how a pricing PDF is opened, and every row of one card says it the same way (2026-11-16 r4):
#   "member"      can open any pricing PDF on their plan (app._pdf_entitled - the rule POST /rec/pdf applies)
#   "free_views"  no plan, free PDF views left: they can open it now
#   "free_none"   no plan, no free views left: opening one comes with a plan
#   "free"        no plan, views left unknown: a line that is true either way
WW_PDF_HEAD = "Tulle has their pricing PDF and their real prices are in it."
WW_OPEN = {
    "member": "Open their pricing PDF to see them.",
    "free_views": "You can open their pricing PDF now with a free PDF view, and a plan opens every PDF.",
    "free_none": "Opening their pricing PDF comes with a plan.",
    "free": "A plan opens every pricing PDF.",
}
WW_EST = dict({s: "%s %s The amount here is an estimate from your budget." % (WW_PDF_HEAD, o) for s, o in WW_OPEN.items()},
              member=WW_PDF_HEAD + " The amount here is an estimate from your budget until you open it.")
WW_PDF_MEMBER, WW_PDF_PLAN = WW_EST["member"], WW_EST["free"]
WW_EST_PLAIN = "The amount is an estimate from your budget."
WW_NOT_SHOWN = "This figure is not shown without a plan."


def ww_reader(reader):
    return reader if reader in WW_OPEN else "free"


def _reword(text, reader):
    for s in WW_OPEN:
        if s != reader:
            text = text.replace(WW_EST[s], WW_EST[reader])
    for s in WW_OPEN:
        if s != reader and WW_OPEN[reader] not in text:
            text = text.replace(WW_OPEN[s], WW_OPEN[reader])
    return text


def proposal_wording(w, reader):
    """Every "how you open their PDF" sentence on the card, for who is reading NOW (WW_OPEN): a card written for a
    member, or for a couple who still had free views, never keeps that line once it stops being true."""
    reader = ww_reader(reader)
    if not isinstance(w, dict):
        return w
    rows, moved = [], False
    for r in w.get("rows") or []:
        if isinstance(r, dict):
            new = {k: _reword(r[k], reader) for k in ("why", "based_on") if isinstance(r.get(k), str)}
            if any(new[k] != r[k] for k in new):
                r, moved = dict(r, **new), True
        rows.append(r)
    return dict(w, rows=rows) if moved else w


def proposal(w, reader="free"):
    """A whole-wedding proposal (whole_wedding.py, 2026-11-15) safe for a couple with no plan: the plan's SHAPE - the
    picks, and the estimates that are only a share of their own budget (allowed, like the budget split) - with every
    figure that came from a vendor's pricing removed: real rows lose their amount and band and read "locked", the
    venue's food line loses its figure, the total is gone. A row the couple booked themselves keeps their own number.
    whole_wedding.build never puts those figures in for them; this is the second lock, and the one a stored proposal
    goes through when a lapsed member reopens the chat."""
    # Allow-list, not block-list (fix 2026-11-16): an amount stays ONLY when it is the couple's own number or a share of
    # their own budget (amount_from "split"). Everything else - a real price, AND an estimate Tulle worked out from a
    # vendor's data (a venue all-in that is part or all estimated, a florist's typical total) - is removed, whatever
    # its badge says. A row with no amount_from (an older shape) is treated as vendor-derived.
    reader = ww_reader(reader)
    rows = []
    for r in proposal_wording(w, reader).get("rows") or []:
        r = dict(r)
        own = bool(r.get("booked")) or r.get("basis") == "yours"
        open_share = r.get("basis") == "estimate" and r.get("amount_from") == "split"
        if r.get("locked") and r.get("amount") is None and not own:
            r["band"] = ""       # built locked: it never held a figure, and its sentences are the server's own
        elif not own and not open_share and r.get("basis") != "none":
            r.update(amount=None, band="")
            for k in ("why", "based_on", "breaks"):
                if has_price_talk(r.get(k)):
                    r[k] = ""
            if r.get("basis") == "included":
                r["why"] = r.get("why") or "Counted with the venue."
            else:
                r.update(locked=True, badge={"real": "Real price from Tulle data · locked", "estimate": "Estimate · locked"}
                         .get(r.get("basis"), "Priced in Tulle data · locked"))
                if r.get("basis") == "real":
                    # "real" is only ever set for a figure read from that vendor's own pricing PDF (venue_basis: every
                    # priced line's source is the PDF; a package price), so the PDF is a checked fact for this row.
                    said = r.get("based_on") or "From their pricing PDF."
                    r["based_on"] = said if any(o in said for o in WW_OPEN.values()) else said + " " + WW_OPEN[reader]
                else:            # an estimate worked out from their data: no claim about a PDF nobody checked
                    r["based_on"] = r.get("based_on") or WW_NOT_SHOWN
        rows.append(r)
    return dict(w, rows=rows, detail="free", total=None, over_under=None, verdict="", total_locked=True,
                total_note="Your total unlocks with the real prices.",
                changes=[c for c in w.get("changes") or [] if not has_price_talk(c)])


def widgets(ws):
    return [widget(w) for w in ws or []]


# ---------------------------------------------------------------- whole responses

def chips_v2(chip_list, history=(), planning=False):
    """REC_CORE_V2: the money guard on chips WITHOUT the generic top-up. A chip the guard removes leaves fewer chips, never a different menu."""
    offered = {_key(c) for t in history or () if t.get("role") == "assistant" for c in (t.get("chips") or [])}
    out, keys = [], set()
    for c in chip_list or []:
        k = _key(c)
        if k and k not in keys and k not in offered and ((planning and _chips.free_ok(c)) or not _PRICE_CHIP.search(c)):
            out.append(c)
            keys.add(k)
    return out[:4]


def sanitize_result(result, allow_verdicts=False, v2=False, planning=False):
    """Apply the free rules to an agent.run result. Adds price_locked=True and price_redactions (sentences
    or reasons removed - logged, so leaks the prompt didn't prevent are measurable). allow_verdicts: see sanitize_text."""
    text, removed = (sanitize_text_v2 if v2 else sanitize_text)(result.get("text") or "", allow_verdicts=allow_verdicts)
    cards = [card(c) for c in result.get("cards") or []]
    removed += sum(1 for c, o in zip(result.get("cards") or [], cards) if (c.get("reason") or "") and not o["reason"])
    return dict(result, text=text, cards=cards, more_cards=[card(c) for c in result.get("more_cards") or []],
                chips=(chips_v2(result.get("chips"), planning=planning) if v2 else chips(result.get("chips"))),
                widgets=widgets(result.get("widgets")), price_locked=True,
                price_redactions=removed)


def sanitize_turns(turns):
    """Stored conversation turns re-shown to a free user (e.g. a lapsed member's old chats): same rules."""
    out = []
    for t in turns:
        t = dict(t)
        if t.get("role") == "assistant":
            t["text"] = sanitize_text(t.get("text") or "")[0] if t.get("text") else t.get("text")
            t["cards"] = [card(c) for c in t.get("cards") or []]
            if "more_cards" in t:
                t["more_cards"] = [card(c) for c in t.get("more_cards") or []]
            t["chips"] = chips(t.get("chips")) if t.get("chips") else t.get("chips")
            if "widgets" in t:
                t["widgets"] = widgets(t.get("widgets"))
            t["price_locked"] = True
        out.append(t)
    return out


# ---------------------------------------------------------------- what the model reads

PROFILE_HIDDEN = ("Wedding_Budget",)


def profile_for_model(profile):
    """The couple's profile minus the budget: with no prices there is nothing to do with it except budget
    math, which free mode forbids. (search_venues still uses it server-side to leave out venues whose food
    minimum is over half the budget - a fit filter the model never sees.)"""
    return {k: v for k, v in (profile or {}).items() if k not in PROFILE_HIDDEN}


def _venue_row(row):
    r = {k: row[k] for k in ("vendor_id", "name", "state", "address", "venue_type", "max_capacity_seated",
                             "category", "distance_miles") if k in row}
    desc = " ".join(s for s in _sentences(row.get("description") or "") if s != "\n" and not has_price_talk(s))
    if desc.strip():
        r["description"] = desc.strip()[:300]
    p = row.get("pricing") or {}
    if "guest_minimum_fits" in p:
        r["guest_minimum_fits"] = p["guest_minimum_fits"]
    if row.get("budget_fit") in VERDICTS:      # a verdict word only (REC_FREE_BUDGET_FIT)
        r["budget_fit"] = row["budget_fit"]
    return r


def venue_result(raw):
    """search_venues / saved_venues JSON -> the same without any price: no venue_fee_range, no pricing lines,
    no vs-market labels, no verdict; only whether the guest minimum fits."""
    d = json.loads(raw)
    if isinstance(d.get("venues"), list):
        d["venues"] = [_venue_row(v) for v in d["venues"]]
    if isinstance(d.get("saved"), list):
        d["saved"] = [_venue_row(v) for v in d["saved"]]
    lo = d.get("left_out_for_minimums")
    if lo:   # the food-minimum filter is budget math - only say venues were left out for minimums
        d["left_out_for_minimums"] = sum(int(x or 0) for x in lo.values())
    return json.dumps(d)


_PE_ROW_KEYS = ("vendor_id", "name", "state", "category", "tags", "package_types", "package_count", "hours_range",
                "offers", "keyword_match")


def pe_result(raw):
    """search_photographers_entertainment JSON -> no prices, no price_range / card_price, no market rows, no
    vs-state price labels; package names with a $ and blurb sentences with figures removed."""
    d = json.loads(raw)
    d.pop("market", None)
    rows = []
    for v in d.get("vendors") or []:
        r = {k: v[k] for k in _PE_ROW_KEYS if k in v}
        blurb = " ".join(s for s in _sentences(v.get("blurb") or "") if s != "\n" and not has_price_talk(s))
        if blurb.strip():
            r["blurb"] = blurb.strip()[:300]
        pk = []
        for p in v.get("top_packages") or []:
            q = {k: p[k] for k in ("hours", "type", "team", "included", "addons") if k in p}
            name = p.get("name") or ""
            q["name"] = "Package" if has_price_talk(name) else name or "Package"
            q["included"] = [x for x in q.get("included") or [] if not has_price_talk(x)]
            q["addons"] = [x for x in q.get("addons") or [] if not has_price_talk(x)]
            pk.append({k: val for k, val in q.items() if val not in (None, "", [])})
        if pk:
            r["top_packages"] = pk
        rows.append(r)
    d["vendors"] = rows
    return json.dumps(d)


_DETAIL_KEYS = ("space", "Outside_Ceremony_Space", "Preferred_Vendors", "Guest_Min_Highest_Sat",
                "Guest_Min_Lowest_Sat", "Max_Capacity_Seated", "Venue_Offering")


def details_result(raw):
    """venue_details JSON -> spaces with capacity / guest minimums / ceremony space / preferred vendors only
    (no peak or cheapest months, no minimum-spend type, no fees); Google rating + reviews without price talk."""
    d = json.loads(raw)
    if d.get("error"):
        return raw
    out = {"vendor_id": d.get("vendor_id"),
           "spaces": [{k: s[k] for k in _DETAIL_KEYS if k in s} for s in d.get("spaces") or []]}
    if d.get("about"):     # type, vibes, description (2026-11-07) - words only, never a price
        out["about"] = {k: v for k, v in d["about"].items() if not has_price_talk(str(v))}
    if d.get("sources"):
        out["sources"] = d["sources"]
    g = d.get("google")
    if g:
        out["google"] = {"rating": g.get("rating"), "review_count": g.get("review_count"), "note": g.get("note"),
                         "reviews": [r for r in g.get("reviews") or [] if not has_price_talk(r.get("text"))]}
    return json.dumps(out)


# Owner 2026-11-28 ("looks like a workable fit for 100 guests" to a couple who cannot see cost). Its own constant so
# test_next_step_chips can splice it into origin/main's RULES by name.
FIT_RULE = '- Never call a vendor a fit, good fit, workable fit, great choice, perfect or right for them unless the context says BUDGET FIT and that venue has a budget_fit - then give its verdict phrase as the reason. Otherwise say exactly what you checked instead, e.g. "Fits 100 guests: the Terrace seats up to 115 and the 2nd Floor Event Space up to 200 (125-guest minimum)." When they ask whether a venue fits their wedding, add one short line that how its cost compares with their budget is in its pricing PDF.\n'


RULES = """FREE MODE - this couple has no Tulle plan. These rules OVERRIDE every rule above about money: explaining costs, the peak-Saturday caveat, "concrete numbers beat adjectives", labelling figures, benchmarks, budget rules of thumb, COST BREAKDOWN and DETAIL LEVEL.
- You have no price data and must give none: no dollar amounts, ranges, per-guest, per-hour or package prices, percentages, fees, service charge, tax or gratuity, food and drink minimums, budget shares, industry-norm figures or estimates of any kind.
- No relative price claims either: never call a vendor affordable, cheap, cheaper, inexpensive, budget-friendly, good value, expensive, pricey or premium, never say it is below or above typical, never say it fits or is over their budget, and never order or rank picks by price.
- Recommend on fit only: capacity and guest count, whether the guest minimum works, venue type, style and setting, location, outdoor ceremony space, all-inclusive or bring-your-own-caterer, Google rating and review count, and for photographers and entertainers what the packages include (hours, team size, second shooter, photo booth, ceremony sound).
""" + FIT_RULE + """- Every reply sends the couple to the pricing PDF of a vendor you picked, e.g. "Open <name>'s pricing PDF to see exactly what they charge." The page shows the button.
- If they ask about cost, price, budget, cheaper options or whether something is affordable: answer warmly that Tulle's exact pricing lives in each vendor's PDF (and on Tulle plans), offer to shortlist vendors that fit so they can open those PDFs, and give no numbers or price comparisons. Never ask for their budget. Never repeat a figure the couple typed (their budget, a per-head price, a price cap such as "under $2,000") - acknowledge the question without the number.
- If the context says how many free PDF views they have left, mention it once ("you have 2 free PDF views - use one on <name>'s PDF").
- reasons: one short fit reason per vendor; the only numbers allowed anywhere are guest counts, capacity, hours of coverage, team size, ratings and review counts.
- Chips: never about price, cost, budget, cheaper options, fees, value or cheaper dates. Use style, setting, venue type, guest count, location, outdoor ceremony, all-inclusive, reviews, or another vendor type."""


# Appended to RULES only when config.COST_TOOLS_IN_CHAT is on (agent.run).
COST_TOOLS_RULE = """- Cost tools (estimate_wedding_cost, split_budget, budget_status, compare_venues): you may call them when the couple asks what a wedding costs, how to split their budget, where their budget stands or to compare their venues. Their numbers appear to the couple in a chart under your message - your own text stays figure-free ("Here's a typical-cost estimate for your state and guest count"). compare_venues shows only the couple's own quotes on this plan.
- Next-step chips (NEXT PLANNING STEP above) are allowed on this plan even though they mention cost or budget: "What will our wedding cost?", "Split our budget by category", "Compare my saved venues", "What's left for photography?", "Open Cost tools", "Open my wedding" and "Add a quote from a PDF". Not the price-filtered searches ("Find venues within my venue budget", "Find a photographer in my budget") - offer "Find a photographer" instead."""


def _tool(name):
    """beta_tool(name=...) - or, under the tests' SDK stub, a plain function renamed to the tool name."""
    try:
        return beta_tool(name=name)
    except TypeError:
        def deco(f):
            f.__name__ = name
            return f
        return deco


def _fn(tool):
    """The plain Python function behind a beta_tool (the tests' stub hands plain functions already)."""
    return getattr(tool, "func", tool)


def tools(search_venues, search_pe, saved_venues, venue_details, save_note, present_recommendations):
    """The tool set a free user's model gets: no venue_pricing / market_benchmarks / pe_market_rates, and
    search/saved/details wrappers with no price inputs and no price outputs. Same tool NAMES as the full set,
    so the shared SYSTEM prompt still reads naturally."""

    @_tool("search_venues")
    def free_search_venues(states: list[str], guests: int = 0, venue_types: list[str] = None,
                           vibes: list[str] = None, pricing_models: list[str] = None, keyword: str = "",
                           sort_by: str = "popular_desc", outdoor_ceremony: bool = False, city: str = "",
                           radius_miles: int = 0, relax: list[str] = None) -> str:
        """Search Tulle's venues (only ones with real pricing PDFs). Results carry capacity, venue type,
        description and whether the guest minimum fits - no prices (this couple has no plan). Venues already
        shown in this chat are left out automatically; the chat's ACTIVE FILTERS (guests, city) apply to any you
        leave empty.

        Args:
            states: US states or 'International', e.g. ["New York"]. Use the couple's location if unsure.
            guests: the party size. Venues must seat at least this many, and venues whose guest minimum is
                above it are left out (0 = any) - so for a small wedding or elopement pass the real count.
            venue_types: optional, EXACT values only (any of = OR): "Dedicated Event Venue", "Hotel / Resort",
                "Estate / Mansion", "Barn / Ranch", "Restaurant / Bar", "Country Club / Private Club",
                "Winery / Brewery / Distillery", "Museum / Gallery", "Civic / Public", "Garden / Botanical Garden",
                "Performing Arts Venue", "Religious", "University / College", "Zoo / Aquarium". Map the couple's words: rustic/barn/farm -> "Barn / Ranch";
                mansion/estate -> "Estate / Mansion"; vineyard -> "Winery / Brewery / Distillery".
            vibes: optional style attributes, EXACT values only (any of = OR): "Scenic / Nature Views",
                "Natural Light / Large Windows", "Historic Architecture", "Ballroom", "Tall / Vaulted Ceilings",
                "Waterfront", "Tented", "Rooftop / Skyline Views", "Industrial / Warehouse", "Greenhouse".
                beach/lake/river -> "Waterfront"; city views -> "Rooftop / Skyline Views"; loft -> "Industrial / Warehouse".
                glasshouse/conservatory/atrium -> "Greenhouse"; light-filled -> "Natural Light / Large Windows";
                historic/grand building -> "Historic Architecture"; elegant/black-tie -> "Ballroom" plus "Historic Architecture".
            pricing_models: optional: "All-Inclusive" (outside catering NOT allowed), "Semi-Inclusive" (some
                rentals included, outside catering allowed), "Raw Space" (empty space only, no tables or chairs; rare).
                Bring their own caterer / outside catering -> ["Raw Space", "Semi-Inclusive"], never "Raw Space" alone.
            keyword: optional free text - a city or a venue name. Prefer the tag filters above for styles.
            sort_by: popular_desc (default), recent_desc, capacity_asc or capacity_desc.
            outdoor_ceremony: true = only venues whose PDF lists an outdoor ceremony space.
            city: optional town or city the couple named or wants to stay near ("Flower Mound", "San Diego",
                "Manhattan"): venues within radius_miles of it, nearest first, each with distance_miles. For a
                region, pass its main town with a bigger radius_miles. keyword does not filter by location.
            radius_miles: how far from the city (default 25, max 100). "Within an hour" ~ 50.
            relax: active filters to drop because the couple changed them: "guests", "city" or "radius_miles".
        """
        return venue_result(_fn(search_venues)(states=states, guests=guests, venue_types=venue_types, vibes=vibes,
                                               pricing_models=pricing_models, keyword=keyword, sort_by=sort_by,
                                               outdoor_ceremony=outdoor_ceremony, city=city,
                                               radius_miles=radius_miles,
                                               relax=[r for r in (relax or [])
                                                      if r in ("guests", "city", "radius_miles")]))

    @_tool("search_photographers_entertainment")
    def free_search_pe(category: str, states: list[str], types: list[str] = None, offers: list[str] = None,
                       hour_bands: list[str] = None, keyword: str = "", sort_by: str = "popular_desc") -> str:
        """Search Tulle's photographers or entertainers (only ones with real pricing PDFs). Results carry what
        their packages include (hours, type, team, inclusions) - no prices (this couple has no plan).

        Args:
            category: "Photography" or "Entertainment".
            states: US states or 'International', e.g. ["New York"]. Use the couple's location if unsure.
            types: optional, EXACT values (any of = OR). Photography package types: "Wedding Day", "Engagement",
                "Elopement", "Other". Entertainment service types: "DJ", "Live Band", "Ensemble", "Solo Performer",
                "Other Entertainment". Pianist/harpist/violinist/singer -> "Solo Performer"; quartet/trio -> "Ensemble".
            offers: optional, EXACT values (any of = OR). Photography: "Second Shooter", "Engagement Session",
                "Album", "Prints", "Full Gallery Rights", "Videography", "Drone", "Rehearsal Dinner",
                "Content Creation". Entertainment: "Photo Booth", "Ceremony Sound", "Sound & Lighting Provided",
                "Monogram / Projection", "Special Effects".
            hour_bands: Photography only, coverage hours: "6 Hours or Less", "7-10 Hours", "11+ Hours".
            keyword: optional instrument or style, e.g. "piano", "harp", "string quartet", "jazz".
            sort_by: popular_desc (default) or recent_desc.
        """
        return pe_result(_fn(search_pe)(category=category, states=states, types=types, offers=offers,
                                        hour_bands=hour_bands, keyword=keyword, sort_by=sort_by))

    @_tool("saved_venues")
    def free_saved_venues() -> str:
        """The vendors this couple saved (their Saved list) with capacity, type and whether the guest minimum
        fits. Use it for "compare my saved venues" or to anchor recommendations to what they already like."""
        return venue_result(_fn(saved_venues)())

    @_tool("venue_details")
    def free_venue_details(vendor_id: str) -> str:
        """Extra facts about one venue: its spaces (capacity, guest minimums, outdoor ceremony space,
        preferred or required vendors) and its Google rating with up to 5 review texts. No prices.

        Args:
            vendor_id: a vendor_id returned by search_venues or saved_venues in this conversation.
        """
        return details_result(_fn(venue_details)(vendor_id=vendor_id))

    return [free_search_venues, free_search_pe, free_saved_venues, free_venue_details, save_note,
            present_recommendations]
