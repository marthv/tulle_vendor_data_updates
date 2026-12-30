"""Ask the REAL model to fill the form (ask.py) for a list of questions and print each form and the cross-check.

COSTS MONEY (hard cap $2) and needs the owner's yes: it does nothing without --spend-approved. It reads no data, posts
nothing and writes nothing. ANTHROPIC_API_KEY must be set. The Mixpanel event names below are made up for the run."""
from __future__ import annotations

import json
import sys

import ask
import config
import llm

CAP_USD = 2.00
EVENTS = ["viewed_vendor_page", "viewed_pdf", "started_checkout", "signed_up"]
QUESTIONS = [
    "how many of our users have given us their phone numbers and agreed to marketing texts based on the xano users table",
    "how many couples opted in to texts between october 1 and november 15",
    "how many people registered last month, and how many of them paid?",
    "what percentage of november sign-ups have paid?",
    "how many couples bought the 1 week plan or the 4 week plan in november",
    "how many US couples have paid",
    "how many couples in Texas gave a phone number",
    "how many users have no phone number and no wedding location?",
    "how many signups last week, i don't need the file",
    "how many unique users viewed a vendor page last week, from mixpanel",
    "how many viewed_pdf events did each user have last week",
    "how many brides older than 30 have a phone number",
    "how many users are currently paying",
    "how many signups did we get last week?",
    "how many users do we have now",
    "what did payments come to last month",
]


def worst_call_usd(system: str, question: str, model: str) -> float:
    """An upper bound: one token per character in, the full 1500 tokens out."""
    p_in, p_out, p_cw, _ = llm.PRICES.get(model, llm.FALLBACK_PRICE)
    return ((len(system) + len(question) + len(json.dumps(ask.SCHEMA)) + 2000) * max(p_in, p_cw) + 1500 * p_out) / 1e6


def run(questions, claude, cap: float = CAP_USD, out=print) -> float:
    today = ask.utc_today()
    system = ask.system_prompt(today, EVENTS)
    spent = dearest = 0.0
    for q in questions:
        worst = max(worst_call_usd(system, q, config.triage_model()), dearest)
        if spent + worst > cap:
            out(f"STOPPED at ${spent:.4f}: the next question could pass the ${cap:.2f} cap.")
            break
        form, usd = claude.read_form(system, q, ask.SCHEMA)
        spent += usd
        dearest = max(dearest, usd)
        asks = form.get("asks") or []
        out(f"\nQ: {q}\nFORM: {json.dumps(form)}")
        for a in asks:
            out(f"  allowed: {ask.invalid(a) or 'yes'}")
        good = [a for a in asks if not ask.invalid(a)]
        if good:
            out(f"  cross-check: {ask.cross_check(q, good, [], today) or 'passes'}")
    out(f"\nSpent ${spent:.4f} of ${cap:.2f}.")
    return spent


if __name__ == "__main__":
    if "--spend-approved" not in sys.argv:
        sys.exit("This calls the paid model. Run it with --spend-approved only after the owner's yes.")
    import anthropic
    run(QUESTIONS, llm.Claude(anthropic.Anthropic(max_retries=0, timeout=60)))
