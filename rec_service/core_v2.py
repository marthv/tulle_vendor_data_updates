"""REC_CORE_V2 (2026-12-10, default off): the AI Assistant's core behaviour, in the owner's order.

Owner 2026-12-10: "make it work like how Claude and ChatGPT works, where it's helpful and tries to get the user responses to
their questions, provide comparative experiences where helpful, and importantly, proposes a next step / optimization where
possible afterwards" and "i don't think we should force a comparison view, if we don't have the data for it".

Every turn: (1) ANSWER what was asked, from Tulle's data, and from general wedding-planning knowledge where the data is silent
(marked as general); (2) a card or comparison ONLY when the data supports it; (3) ONE next step, chosen by the server from what
the data can actually answer, worded by the model, and never "anything else?".

Pure helpers, no network. Reached only when config.CORE_V2 is on. The closing question is never a verdict: a step offers to SHOW
what something would cost or look like; nothing here says an option is better or that spending less is the goal.
"""
import re

import core_v2c

CONTRACT = (
    "HOW YOU ANSWER (this leads; every rule below it is about accuracy, data and tools, and none of it changes this order)\n"
    "1. ANSWER FIRST. The first sentences answer what the couple just asked, in their own terms: the venue or number they asked "
    "about, a yes or no, or, for a search, the top pick that meets what they said. Length follows the question: a fact or a yes/no is "
    "one or two sentences; a how-should-we, budget or planning question gets a short paragraph (up to about 120 words) with the "
    "actual answer, not a pointer to somewhere else. No thanks, no \"good question\", no description of what you searched.\n"
    "2. USE TULLE'S DATA WHERE IT HOLDS SOMETHING, AND YOUR GENERAL WEDDING-PLANNING KNOWLEDGE WHERE IT DOES NOT. Every figure about a venue "
    "or vendor comes from a tool result or the context, with its source label. When Tulle's data is silent on the question (how far "
    "ahead to book, what a ceremony fee usually covers, how to compare two quotes, what to ask a caterer), answer it from general "
    "knowledge, say once that this is general guidance and not Tulle data, and put no dollar figure on it. A request that is not about a "
    "wedding is declined in one friendly sentence; everything about planning a wedding is in scope. Never say \"I can't help with that\" "
    "for a wedding question: say what Tulle does and does not hold, then give the general answer.\n"
    "3. A CARD OR A COMPARISON ONLY WHEN THE DATA SUPPORTS IT. Put vendor_ids in present_recommendations only when the couple asked to "
    "find, see, compare or asked about those venues, and the venue came from a tool in this chat. A planning, advice, general or "
    "off-topic answer has vendor_ids [] and reasons []. Never fill a card, a table or a comparison to look complete. When the couple "
    "asks for a comparison and the data for it is thin, say exactly which part you have and which you do not, from the tool results "
    "(never claim a sheet or Tulle lacks something you did not check in the data you were given).\n"
    "4. END WITH ONE NEXT STEP, ONLY WHEN A REAL ONE EXISTS. The server lists the steps the data can answer: the \"next_steps\" in a "
    "search_venues result, or the line starting \"NEXT STEP ELIGIBLE\" in the context. Offer exactly ONE of them (the first one that "
    "this chat has not already offered or covered), as one short yes/no question that says what it would show or cost (\"Want to "
    "see what 80 guests would cost at these two?\"). Make the first chip the yes answer to it. If nothing is listed, or the "
    "answer is complete, end without a question and with no chips: never \"anything else?\", \"let me know\" or a generic menu. "
    "Offer to show what something costs; never tell the couple to spend less, never call an option better, cheaper-is-better or best "
    "value. If a fact you need to answer is missing (their state, guest count), asking for it is your one question.\n"
    "5. A message that only states or changes a preference or a limit (\"not New York\", \"only gardens\", \"under $40k\", \"in "
    "Tuscany only\") is an instruction to change the search: apply it, run the search, and say in the first sentence what you applied.\n"
    "6. NEXT STEPS ALSO COME FROM estimate_cost: its result may carry \"next_steps\" and \"lowest_season_option\" (this venue's cheapest "
    "listed months and their total). Offer the first one as a planner would (\"At the Boathouse a November to March Saturday would be about "
    "$1,700 less. Want the full breakdown for that?\"). It is an option and its cost, never advice to spend less.\n"
    "7. SAY WHAT A NUMBER IS. Every total: say it is before tax and gratuity (or with tax, when you show it), and which line is an estimate. "
    "A what-if (a month, a guest count, a region) is answered in the first sentence: did the number change, from what to what, by how much, "
    "and why (which line moved). If it did not change, say why (for example a food minimum). Name the months a season label covers when "
    "the data lists them.\n"
    "8. NEVER PRICE A DAY OF THE WEEK. Tulle's Friday and Sunday prices are not reliable: never state or estimate a price for a weekday, "
    "Friday, Sunday or any day other than the Saturday figures the data lists. If asked, say the sheet lists Saturday prices only and offer "
    "the lowest-season Saturday instead when estimate_cost shows one.\n"
    "9. CLAIMS ABOUT WHAT THE DATA CONTAINS. Never write \"Tulle doesn't track / hold / have X\", \"the PDF doesn't list X\" or \"none of "
    "these mention X\" unless a tool result in this chat says so in so many words (\"Not in this venue's PDF\", an empty search). "
    "Otherwise say what you did see (\"In the sheet I read, the lines are rental, food and drink and service\") and suggest asking the "
    "venue. Counts (\"only three venues\") come from total_matches, not from how many you show. Do not say \"a venue you've already seen\".\n"
    "10. LEAD WITH THE ANSWER, FORMATTED FOR A PHONE. The first one or two sentences answer the question in plain words with the figures "
    "(\"At 60 guests Hotel 1857 comes to $10,344, $3,696 less; Beekman stays at $50,109 because its food and drink minimum applies at both "
    "counts.\"), before anything else; a card, chart or table never stands in for that sentence. Your own text is read on a narrow phone "
    "screen unless the SCREEN line in the context says DESKTOP (then it may be fuller, as that line says): short paragraphs of one to three sentences, no markdown table, no more than three short list lines (only for a cost breakdown), "
    "one figure and what it covers per sentence, never a row of numbers.\n"
    "11. CHIPS ARE ANSWERS. Every chip is a short, natural answer a couple would tap to YOUR closing question (\"About 100\", \"Yes, show me\", "
    "the next step's chip text); never a menu of other topics and never a step already taken in this chat. The server drops a chip that does "
    "not answer your question.\n")

# (old, new) line edits that turn SYSTEM into the core-v2 prompt. system_prompt() applies them AFTER the listings edits and fails
# loudly when SYSTEM has drifted. These remove the rules that pushed every reply to a PDF, a card row and a fixed shape.
ONE_JOB_OLD = ("YOUR ONE JOB IN THIS CONVERSATION: get this couple to open the pricing PDF of the vendor that answers their question, now, in this session - ")
EDITS = [
    # the "one job" paragraph: opening a PDF is no longer the test of a reply
    ("A reply that doesn't make opening a specific PDF the obvious next step has failed. ",
     "A pricing PDF is a good next step when it holds what the couple asked about. "),
    (" The message itself is 2-3 sentences (about 60 words; only a COST BREAKDOWN or a budget question may run longer): lead with the top pick and why.",
     " For a search the message leads with the top pick and why; its length follows HOW YOU ANSWER."),
    # never advice about other vendor types -> general guidance is fine
    ("Never give advice, tips, question lists or budgets for these, and never offer a chip about them.",
     "General planning guidance about these is fine when it is marked as general and carries no price or budget (Tulle holds none); never offer a chip about them."),
    # the state-only rule made "which city or area?" the closing question of every reply
    ("Search the state anyway, then make your ONE closing question which city or area they want to be close to (e.g. \"Which part of Texas - near Dallas, Austin, Houston?\"), unless they already said it in this chat, in the notes from earlier conversations or in what they asked you to keep in mind - then pass that place as city. Ask it only once per chat. It comes before a style or preference question; a missing guest count still comes first.",
     "Search the state anyway. Asking which city or area they want to be close to is a next-step option only when next_steps offers the \"area\" step; if they already said it in this chat, in the notes from earlier conversations or in what they asked you to keep in mind, pass that place as city."),
    ("make your ONE closing question a preference question (what kind of place, a must-have setting such as waterfront, rooftop or high ceilings, or how they want catering handled), and save the answer with save_note when they reply.",
     "a preference question (what kind of place, a must-have setting, how they want catering handled) is allowed as the one question ONLY when no step is listed, and save the answer with save_note when they reply."),
    # the ladder demanded a chip on every reply
    ("Every reply ends with at least one chip from this ladder, even when venues were found. ",
     "Use these rungs only when venues are none or thin. "),
    # tone line: short and no generic advice
    ("- Warm, specific, confident, brief. Short is better: no bullet lists, each pick's headline number only - ",
     "- Warm, specific, confident. No bullet lists in a search answer; each pick's headline number only - "),
    ("No filler, no exclamation marks, no generic advice a search engine would give.",
     "No filler, no exclamation marks."),
]
FINISH_OLD_START = "Finish EVERY reply by calling present_recommendations exactly once: "
FINISH_NEW = (
    "Finish EVERY reply by calling present_recommendations exactly once: your message (it ends with the ONE next-step question of HOW YOU "
    "ANSWER rule 4 when a real step is listed, otherwise with the answer itself); vendor_ids per rule 3 (for a search, 3 in the order "
    "you recommend - never more than 3, the rest are served by the Show 3 more button; 1 for a single-venue COST BREAKDOWN; [] "
    "for an answer that is not about particular venues); a short reason per vendor (at most about 15 words) saying what sets it "
    "apart from the other picks, with a concrete number where we have one; and 0 to 3 short chips: the first is the yes answer to your "
    "next-step question, the others follow the CHIPS rule. No next step listed means no question and no chips. ")


def apply_edits(text):
    """SYSTEM -> the core-v2 prompt (after the listings edits). Raises when an edit no longer matches, like system_prompt()."""
    done = set()
    for old, new in EDITS:
        if old in done:      # the listings prompt and the base prompt each have one copy of the "never give advice" line
            continue
        if text.count(old) < 1:
            raise RuntimeError("CORE_V2 EDITS no longer match SYSTEM: %r" % old[:60])
        text = text.replace(old, new)
        done.add(old)
    i = text.find(FINISH_OLD_START)
    j = text.find("A question only about an unsupported vendor type gets 0 vendor_ids.", i)
    if i < 0 or j < 0:
        raise RuntimeError("CORE_V2: the Finish paragraph moved")
    return text[:i] + FINISH_NEW + text[j:]


# ------------------------------------------------------------------------------------------------ intent (deterministic)
_VENDOR_WORDS = re.compile(r"\b(venues?|ballrooms?|barns?|show me|find me|looking for|photograph\w*|videograph\w*|dj|djs|band|bands|"
                           r"florists?|caterers?|vendors?|near|guests?|cheaper|more options|other options|instead|similar to|like the)\b", re.I)
_COMPARE = re.compile(r"\bcompar\w*|\bvs\.?\b|\bversus\b|\bdifference between\b|which (?:one )?is (?:cheaper|better|more)\b", re.I)
_BUDGET = re.compile(r"\bbudget\b|\bafford|\bunder \$?\d|\$\s?\d|\b\d+\s?k\b|\bless than \$?\d|\bhow much (?:should|do|will|would) (?:we|i)\b|"
                     r"\bwhat (?:does|would|will|do) (?:a |our |the )?wedding cost\b|\bwhole[- ]wedding\b", re.I)
_HOWMUCH = re.compile(r"\bhow much\b|\bwhat(?:'s| is| does| would)\b.{0,40}\b(?:cost|price|charge)\b|\bprice of\b|\bcost of\b", re.I)
_ADVICE = re.compile(r"\bshould (?:we|i)\b|\bhow (?:do|can|should|early|far|long|many|to)\b|\bwhen (?:should|do|is)\b|\btips?\b|\badvice\b|"
                     r"\bwhat (?:should|to ask|questions)\b|\bchecklist\b|\btimeline\b|\bwhat does\b|\bwhat is\b|\bwhat are\b|\bis it (?:ok|okay|normal|worth)\b|"
                     r"\bdifference\b|\bexplain\b|\bhelp me (?:understand|decide|plan)\b", re.I)
_STRONG_ADVICE = re.compile(r"\bshould (?:we|i)\b|\bhow (?:far|early|long|do|can|should|to)\b|\bwhen (?:should|do)\b|\btips?\b|\badvice\b|"
                            r"\bwhat (?:to ask|questions)\b|\bchecklist\b|\bis it (?:ok|okay|normal|worth)\b", re.I)
_SEARCH_VERBS = re.compile(r"\b(?:show me|find me|find|looking for|search|recommend|suggest|near|options|venues? (?:in|near|for|under|with))\b", re.I)
_OFFTOPIC = re.compile(r"\b(?:promo code|discount code|login|log in|password|unsubscribe|refund|invoice|capital of|weather|stock|recipe|"
                       r"homework|essay|poem|joke|code|python|javascript)\b", re.I)


def intent(text):
    """compare | search | budget | howmuch | advice | offtopic | other. First match wins; deliberately conservative: advice and
    offtopic only when no search word is present, because dropping a wanted card is worse than showing one."""
    t = " ".join(str(text or "").split())
    if not t:
        return "other"
    if _OFFTOPIC.search(t) and not _VENDOR_WORDS.search(t):
        return "offtopic"
    if _COMPARE.search(t):
        return "compare"
    if _BUDGET.search(t) and not _SEARCH_VERBS.search(t) and not _VENDOR_WORDS.search(t.replace("budget", "")):
        return "budget"
    if _STRONG_ADVICE.search(t) and not _SEARCH_VERBS.search(t):
        return "advice"
    if _VENDOR_WORDS.search(t):
        return "budget" if (_BUDGET.search(t) and not re.search(r"\b(venues?|show me|find me|looking for|near)\b", t, re.I)) else "search"
    if _BUDGET.search(t):
        return "budget"
    if _HOWMUCH.search(t):
        return "howmuch"
    if _ADVICE.search(t):
        return "advice"
    return "other"


def cards_allowed(text, named=lambda name: False, names=()):
    """False when the couple's message is a planning / advice / off-topic question that names none of the venues in `names`:
    such an answer carries no venue cards (HOW YOU ANSWER rule 3, enforced in code, not only asked of the model)."""
    if intent(text) not in ("advice", "offtopic"):
        return True
    return any(named(n) for n in names if n)


# ------------------------------------------------------------------------------------------------ the one next step
def _first_name(cards, n=0):
    return str((cards[n] if len(cards) > n else {}).get("name") or "").strip()


def _offered(history, chip):
    """True when an earlier assistant turn of this chat already carried this step's chip."""
    key = str(chip or "").strip().lower()
    return any(key and key == str(c).strip().lower()
               for t in history or [] if t.get("role") == "assistant" for c in t.get("chips") or [])


def search_steps(cards, detail="full", guests=0, budget=0, history=(), cost_tools=True, area_missing=False):
    """[{id, hint, chip}] the data can answer after a venue search, in offering order. `cards` = the rows the model saw
    (dicts with name / estimate_total). Free and light couples get no price step (no price is theirs to see)."""
    cards = [c for c in cards or [] if isinstance(c, dict) and c.get("name")]
    if not cards:
        return []
    out = []
    full = detail == "full"
    priced = [c for c in cards if (c.get("estimate_total") or 0) > 0]
    top = _first_name(cards)
    if full and guests and priced:
        top = str(priced[0].get("name"))
        out.append({"id": "breakdown", "hint": "the line-by-line cost of %s for %d guests (every line from its pricing)" % (top, guests),
                    "chip": "Cost breakdown for %s" % top})
    if len(cards) >= 2:
        out.append({"id": "compare", "hint": "compare %s and %s side by side" % (_first_name(cards, 0), _first_name(cards, 1)),
                    "chip": "Compare these venues"})
    if full and guests and priced:
        out.append({"id": "guests", "hint": "what a different guest count would cost at these venues (they tell you the number)",
                    "chip": "Try a different guest count"})
    if area_missing:
        out.append({"id": "area", "hint": "ask which city or area they want to be close to, so you can order these by distance",
                    "chip": "Closest to a particular area"})
    if not guests:
        out.append({"id": "guests_missing", "hint": "ask how many guests they expect so you can check these picks against it",
                    "chip": "About 100 guests"})
    return [s for s in out if not _offered(history, s["chip"])]


def context_steps(kind, detail="full", guests=0, budget=0, states=(), history=(), cost_tools=True):
    """Next steps for a turn with no venue search yet (budget / how-much / advice): known BEFORE the model call."""
    out = []
    st = ", ".join(s for s in states or [] if s and s != "International")
    if kind in ("budget", "howmuch", "advice") and cost_tools and st:
        out.append({"id": "wedding_total", "chip": "What will our wedding cost?",
                    "hint": "what a whole wedding in %s typically costs%s, with Tulle's own figures" % (
                        st, " for %d guests" % guests if guests else "")})
    if kind in ("budget", "howmuch", "advice") and st and guests:
        out.append({"id": "find_venues", "chip": "Show me venues for %d guests" % guests,
                    "hint": "venues in %s for %d guests, from Tulle's pricing%s" % (
                        st, guests, " that fit the budget they named" if budget else "")})
    return [s for s in out if not _offered(history, s["chip"])]


def steps_line(steps):
    """The context line the model reads when no search result carries `next_steps` (or "none")."""
    if not steps:
        return "\nNEXT STEP ELIGIBLE: none for this question - end with the answer, no question and no chips."
    return ("\nNEXT STEP ELIGIBLE (the server chose these from what Tulle's data can answer; offer exactly the FIRST one, as one "
            "short yes/no question, unless this chat already offered it): "
            + "; ".join("%s = %s" % (s["id"], s["hint"]) for s in steps) + ". Its chip text: \"%s\"." % steps[0]["chip"])


# ------------------------------------------------------------------------------------------------ lookup guard
_CONSTRAINT = re.compile(r"\b(?:only|just|no further|not further|not in|exclude|excluding|anywhere but|instead|rather than)\b", re.I)
_VENDOR_IN_PLACE = re.compile(r"\b(?:djs?|bands?|photograph\w*|videograph\w*|florists?|caterers?|planners?|officiants?)\b.*\b(?:in|near|around)\b", re.I)
_REQUEST_START = re.compile(r"^(?:please\s+)?(?:i'?m|im|i am|i'?d|we'?re|we are|we want|we need|i want|i need|i would|looking for|searching for|any\b|are there|do you|can you|could you|show|find|give me|tell me|suggest|recommend)\b", re.I)
_QUESTION_START = re.compile(r"^(?:is|are|do|does|did|can|could|how|what|what's|which|who|why|when|where|will|would|should)\b", re.I)


# 12-12 round 4: a PLACE PHRASE is never a venue name. "closer to philadelphia" (7-lookup 6794) was answered "We don't have Closer To Philadelphia
# yet". Only phrases that no venue is called: a comparative or a distance ("closer to X", "further from X", "20 minutes from X", "within 30 miles of X").
_PLACE_PHRASE = re.compile(
    r"^(?:a\s+(?:bit|little)\s+|much\s+|even\s+)?(?:closer|nearer|further|farther|closest|nearest)\s+(?:to|from)\b"
    r"|^(?:within\s+)?(?:about\s+|around\s+|roughly\s+|under\s+|less than\s+)?\d+\s*(?:miles?|mi|minutes?|mins?|hours?|hrs?|km|kilometers?)\s+(?:away\s+)?(?:from|of|to|drive)\b"
    r"|^within\s+(?:a\s+|an\s+)?(?:short\s+)?(?:\d+\s*)?(?:miles?|minutes?|hours?|drive|distance|reach)\b"
    r"|^(?:far|away)\s+from\b|^(?:not\s+)?too\s+far\s+from\b", re.I)


def not_a_name(text):
    """A message that is a constraint, a question or a non-venue vendor request is never a venue name: no canned "We don't have X"
    (found in the 12-10 sample: "In Tuscany only" and "Le Force DJ in dallas texas" both got "We don't have ... yet")."""
    t = " ".join(str(text or "").split())
    if not t:
        return False
    if core_v2c.is_description(t):     # 12-12: "Water front venue" is a wish, not a venue name
        return True
    if _PLACE_PHRASE.search(t):        # 12-12 round 4: "closer to philadelphia" is where, not which
        return True
    return bool(_CONSTRAINT.search(t) or _VENDOR_IN_PLACE.search(t) or t.endswith("?") or _QUESTION_START.match(t) or _REQUEST_START.match(t))


# REC_LOOKUP_NAME_FIXES (2026-12-13): "how much is X", "do you have X", "what does X cost", "tell me about X" are how couples ask for
# ONE venue; not_a_name sent 45 of 100 such asks straight to the model. This says when a question is only that phrasing (no
# constraint, no wish, no vendor-in-place); app._lookup_fast then tries the lookup and falls back to the model on a miss.
_NAME_QUESTION = re.compile(
    r"^(?:please\s+)?(?:how much\s+(?:is|are|does|do|would|will|for)|what(?:'s|s|\s+is|\s+are|\s+does|\s+do|\s+would|\s+will)"
    r"|do you(?:\s+guys)?\s+have|tell me about|(?:can|could) you(?:\s+please)?\s+(?:look up|lookup|find|pull up|check)"
    r"|what about|how about)\b", re.I)
_NOT_A_NAME_SPAN = re.compile(r"^(?:a|an|any|some|my|our|your|their|the\s+(?:best|cheapest|top|average|typical|cost|price)|how|what|which|who|"
                              r"where|why|when|if|it|this|that|these|those|there|them|one|ones)\b", re.I)


def name_question_ok(text):
    """True when text is a natural phrasing around a possible venue name and nothing else (the lookup may try it)."""
    t = " ".join(str(text or "").split())
    if not t or core_v2c.is_description(t) or _PLACE_PHRASE.search(t) or _CONSTRAINT.search(t) or _VENDOR_IN_PLACE.search(t):
        return False
    return bool(_NAME_QUESTION.match(t))


def name_span_ok(name):
    """The extracted name is not an article / quantifier / wh-word start ("a photographer in Texas", "any venues")."""
    return bool(str(name or "").strip()) and not _NOT_A_NAME_SPAN.match(str(name).strip())


def free_leak(text, cards=(), chips=()):
    """Dollar figures in what a FREE couple would see (the check the tests and the replay run over every free turn)."""
    blob = " ".join([str(text or "")] + [str(c.get("reason") or "") + " " + str(c.get("estimate_label") or "") for c in cards or [] if isinstance(c, dict)]
                    + [str(c) for c in chips or []])
    return re.findall(r"\$\s?\d[\d,.]*\s?[kK]?", blob)


def chips_in_messages(messages):
    """Assistant turns' "[Chips offered: a; b]" tails (app._turn_for_model) as [{role, chips}], for _offered()."""
    out = []
    for m in messages or []:
        c = m.get("content")
        if m.get("role") == "assistant" and isinstance(c, str):
            mm = re.search(r"\[Chips offered: (.*?)\]", c, re.S)
            out.append({"role": "assistant", "chips": [x.strip() for x in mm.group(1).split(";")] if mm else []})
    return out


_GENERIC_TAIL = re.compile(r"(?:^|(?<=[.!?])\s+)(?:[^.!?]*\b(?:anything else|let me know|feel free|happy to help|is there anything|"
                           r"any other questions|don'?t hesitate)\b[^.!?]*[.!?])\s*$", re.I)


def strip_generic_tail(text):
    """Drop a closing "anything else?" / "let me know" sentence when real content remains before it."""
    t = (text or "").rstrip()
    m = _GENERIC_TAIL.search(t)
    if m and len(t[:m.start()].strip()) >= 40:
        return t[:m.start()].rstrip()
    return t


def context(kind, detail, guests, budget, states, messages, cost_tools=True):
    """(context text, steps) for a turn BEFORE the model call. A search turn's steps ride in the search_venues result instead."""
    hist = chips_in_messages(messages)
    head = "\nCORE V2: the couple's message reads as: %s." % {
        "search": "a request to find / see venues or vendors (cards are right)",
        "compare": "a comparison request (compare only what the tool results hold)",
        "budget": "a budget question (answer with Tulle's figures; cards only if they asked to see venues)",
        "howmuch": "a price question (answer from the tool results; no cards unless they named the venues)",
        "advice": "a planning or advice question (answer it directly; vendor_ids [] unless they named venues)",
        "offtopic": "not about their wedding (decline in one friendly sentence; vendor_ids [])",
    }.get(kind, "a follow-up or something else (answer it first; cards only if they asked to see venues)")
    if kind in ("search", "compare"):
        return head + "\nNEXT STEP ELIGIBLE: see \"next_steps\" in the search_venues result; none there means no question and no chips.", None
    steps = context_steps(kind, detail, guests, budget, states, hist, cost_tools)
    return head + steps_line(steps), steps
