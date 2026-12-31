"""Send made-up questions to the REAL model and judge what the bot would have done with each form (ask.py).

COSTS MONEY (hard cap below) and needs the owner's yes: nothing happens without --spend-approved. The model gets only
the question and the field list; the data here is one blank made-up row; Mixpanel is stubbed (no call); nothing is
posted or written. The API key is read from ANTHROPIC_API_KEY or ~/.tulle_rec.env and never printed."""
from __future__ import annotations

import json
import os
import pathlib
import sys
from dataclasses import dataclass
from datetime import date

import ask
import config
import llm
import mixpanel_ro

CAP_USD = 0.25                     # one run
TODAY = date(2026, 12, 30)         # fixed, so the expected dates below hold
EVENTS = ["pricing_page_viewed", "viewed_vendor_pdf", "pdf_limit_popup_triggered", "clicked_to_pay_for_1_week",
          "clicked_to_pay_for_6_weeks", "clicked_to_pay_for_lifetime_access", "paywall_1w29_clicked",
          "viewed_vendor_page", "viewed_pdf", "started_checkout", "completed_signup"]


def x(filters="", when="", share=None, event="", unique=False):
    """An expected number. filters "has_phone texts_ok !paid plan=forever|1 week"; when "paid 2026-11-01 2026-11-30"."""
    def parse(spec):
        out = []
        for part in spec.split(";") if spec else []:
            part = part.strip()
            if part.startswith("only:plan="):
                out.append(("plan", "only", tuple(sorted(part[10:].split("|")))))
            elif part.startswith("plan="):
                out.append(("plan", "is", tuple(sorted(part[5:].split("|")))))
            else:
                out.append((part.lstrip("!"), "is", ("no" if part.startswith("!") else "yes",)))
        return frozenset(out)
    field, start, end = when.split() if when else ("", "", "")
    field = "" if field == "-" else field                # a Mixpanel range names no column
    implied = field == "first_paid" or (field == "paid" and share is None)
    wanted = parse(filters) - ({("paid", "is", ("yes",))} if implied else set())
    return (event, unique, wanted, parse(share or ""), share is not None, field, start, end)


def signature(a: dict):
    """Dated by payment, "have paid" adds nothing: the date already means they paid then."""
    def got(fs):
        return frozenset((f["field"], f["op"], tuple(sorted(f["values"]))) for f in fs)
    field = a["date_field"] if a["start"] and a["source"] != "mixpanel" else ""
    filters = got(a["filters"])
    share_of = got(a["share_of"])
    if field == "first_paid" or (field == "paid" and not share_of):
        filters -= {("paid", "is", ("yes",))}
    return (a["event"], a["unique"], filters, share_of, a["measure"] == "share", field,
            a["start"], a["end"])


@dataclass
class Case:
    q: str
    want: object                  # "alone" (not mine), "refuse" (no number), or [x(...), ...]; a list of lists = any
    prior: str = ""               # an earlier question in the same thread, answered with `before`
    before: tuple = ()


NOV, DEC = "2026-11-01 2026-11-30", "2026-12-01 2026-12-30"
WEEK = "2026-12-21 2026-12-27"


def cases() -> list[Case]:
    phone, two = x("has_phone"), x("has_phone;texts_ok")
    owner = ("how many of our users have given us their phone numbers and agreed to marketing texts based on the "
             "xano users table")
    return [
        # the 16 messages' question types (made-up wordings)
        Case("a couple rated us 2 out of 5, can you draft a reply", "alone"),
        Case("this venue shows the wrong state, it is in Vermont", "alone"),
        Case("gramercy test hall has one dead pdf and one for another venue", "alone"),
        Case("please add test catering co to the requested list", "alone"),
        Case("the assistant answer got a thumbs down, they wanted NYC venues", "alone"),
        Case(owner, [two]),
        Case("can you summarize it for me? i don't need the data, i need a summary", [two], owner, (two,)),
        Case("set my account's wedding budget to $45,000", "alone"),
        Case("how many merges has the bot done", "alone"),
        Case("can we add Maple Hollow Test Barn in Austin, TX?", "alone"),
        Case("resume queue", "alone"),
        Case("sweep duplicates", "alone"),
        # wrong or refused in the final check and earlier rounds
        Case("how many US couples have paid", "refuse"),
        Case("payments in the US last month", "alone"),
        Case("export US users", "alone"),
        Case("how many viewed_pdf events in the US last week", "refuse"),
        Case("payments for the 1 week plan and the 4 week plan in november", "alone"),
        Case("how many couples bought the 1 week plan or the 4 week plan in november",
             [x("plan=1 week|4 weeks", "paid " + NOV)]),
        Case("send me the csv", "refuse", owner, (two,)),
        Case("as a spreadsheet please", "refuse", owner, (two,)),
        Case("how many viewed_pdf events did each user have last week", "refuse"),
        Case("how many signups last week, i don't need the file", [x("", "signed_up " + WEEK)]),
        Case("how many users do we have, and how many paid this month?", [x(), x("paid", "paid " + DEC)]),
        Case("how many users signed up in october, and how many of them paid in november?",
             [x("", "signed_up 2026-10-01 2026-10-31"), x("never answered")]),
        Case("how many users have their wedding date set in 2027", "refuse"),
        Case("how many users set their wedding date this month", "refuse"),
        Case("what share of paying users agreed to marketing texts", [x("texts_ok", share="paid")]),
        Case("how many new users have a phone number", "refuse"),
        Case("how many people paid last week and how much", "alone"),
        Case("in november how many people paid us?", [x("paid", "paid " + NOV)]),
        Case("in october, how many couples joined and later bought forever?",
             [x("plan=forever", "signed_up 2026-10-01 2026-10-31")]),
        Case("number of accounts that registered in september, plus how many of those consented to marketing emails",
             [x("", "signed_up 2026-09-01 2026-09-30"), x("email_ok", "signed_up 2026-09-01 2026-09-30")]),
        Case("what percentage of november sign-ups have paid?",
             [x("paid", "signed_up " + NOV, share="")]),
        Case("how many customers have no phone number and no wedding location?",
             [x("paid;!has_phone;!has_location")]),
        Case("last month how many users gave us a phone number, and how many signed up?",
             [x("has_phone", "signed_up " + NOV), x("", "signed_up " + NOV)]),
        Case("how many users paid in october and in november",
             [x("paid", "paid 2026-10-01 2026-10-31"), x("paid", "paid " + NOV)]),
        Case("how many people signed up before november", "refuse"),
        Case("how many members bought forever but left no phone", [x("plan=forever;!has_phone")]),
        Case("pull a list of texas couples", "alone"),
        Case("how many users paid last week and how many never paid?", [x("paid", "paid " + WEEK), x("!paid")]),
        Case("what share of them paid?", [x("paid", share="has_phone;texts_ok")], owner, (two,)),
        Case("how many current paying users", "refuse"),
        Case("how many accounts were there on november 1", "refuse"),
        Case("how many brides older than 30 have a phone number", "refuse"),
        Case("how many sign-ups paid in november", [x("", "paid " + NOV)]),
        # other wordings from the checks
        Case("what fraction of our accounts have shared a mobile number?", [x("has_phone", share="")]),
        Case("total number of couples who opted in to sms between october 1 and november 15",
             [x("texts_ok", "texts_consent 2026-10-01 2026-11-15")]),
        Case("how many of them ended up paying?", [x("has_phone;paid")], "how many users have a phone number", (phone,)),
        Case("how many people registered last month, and how many of them purchased a plan?",
             [x("", "signed_up " + NOV), x("paid", "signed_up " + NOV)]),
        Case("count the members who left us a cell number but never consented to email marketing",
             [x("has_phone;!email_ok")]),
        Case("do we have any couples without a guest count who bought forever?",
             [x("!has_guest_count;plan=forever")]),
        Case("how many couples bought forever in november", [x("plan=forever", "paid " + NOV)]),
        Case("what percent of people who gave a phone number have paid", [x("paid", share="has_phone")]),
        Case("how many accounts created in the past 60 days have a wedding location and a budget",
             [x("has_location;has_budget", "signed_up 2026-11-01 2026-12-30")]),
        Case("how many of those haven't got a budget?", [x("has_phone;!has_budget")],
             "how many users have a phone number", (phone,)),
        Case("how many couples in Texas gave a phone number", "refuse"),
        Case("how many signups from instagram", "refuse"),
        Case("how many users have viewed_vendors", "refuse"),
        Case("how many unique users viewed a vendor page last week, from mixpanel",
             [x("", "- " + WEEK, event="viewed_vendor_page", unique=True)]),
        Case("how many signups did we get last week?", "alone"),
        Case("how many signups were there yesterday", "alone"),
        Case("how many users do we have now", [x()]),
        Case("how many couples are on the forever plan", [x("plan=forever")]),
        Case("how many unpaid users", [x("!paid")]),
    ]


def fix_cases() -> list[Case]:
    """The fix round's set: 15 wordings written before the fixes, then the check's failing questions."""
    oct_, today, yday = "2026-10-01 2026-10-31", "2026-12-30 2026-12-30", "2026-12-29 2026-12-29"
    this_week = "2026-12-28 2026-12-30"

    def mp(event, when, unique=True):
        return x("", "- " + when, event=event, unique=unique)
    one_week = x("only:plan=1 week")
    return [
        # 15 fresh
        Case("what percentage of the couples who paid in october gave us a phone number",
             [x("has_phone", "paid " + oct_, share="paid")]),
        Case("of the people that bought last month, what share picked forever",
             [x("plan=forever", "paid " + NOV, share="paid")]),
        Case("how many accounts only ever had the forever plan", [x("only:plan=forever")]),
        Case("how many brand new first-time payers did we get in october", [x("", "first_paid " + oct_)]),
        Case("give me just the count of people who said yes to texts", [x("texts_ok")]),
        Case("how many paid 2026-12-01 to 2026-12-15", [x("", "paid 2026-12-01 2026-12-15")]),
        Case("how many users have a budget set, in total", [x("has_budget")]),
        Case("how many people viewed the pricing page today", [mp("pricing_page_viewed", today)]),
        Case("how many clicked to pay for forever this week",
             [mp("clicked_to_pay_for_lifetime_access", this_week)]),
        Case("how many people clicked the 4 week pay button yesterday", [mp("clicked_to_pay_for_6_weeks", yday)]),
        Case("how many times was a vendor pdf viewed last week", [mp("viewed_vendor_pdf", WEEK, False)]),
        Case("number of people who hit the pdf limit popup last 7 days",
             [mp("pdf_limit_popup_triggered", "2026-12-24 2026-12-30")]),
        Case("how many pricing page views all time", "refuse"),
        Case("how many couples in Chicago paid", "refuse"),
        Case("how many paying couples also have a guest count and a location",
             [x("paid;has_guest_count;has_location")]),
        # the check's failing questions
        Case("what share of users who paid last month have a phone number",
             [x("has_phone", "paid " + NOV, share="paid")]),
        Case("what percent of people who paid in november bought forever",
             [x("plan=forever", "paid " + NOV, share="paid")]),
        Case("how many people have just the 1 week plan", [one_week]),
        Case("how many couples have only bought the 1 week plan", [one_week]),
        Case("how many viewed_pdf events ever in mixpanel", "refuse"),
        Case("how many viewed_pdf events in total in mixpanel", "refuse"),
        Case("how many first time buyers in november", [x("", "first_paid " + NOV)]),
        Case("how many november sign-ups paid", [x("paid", "signed_up " + NOV)]),
        Case("and the unpaid ones", "refuse", "how many couples paid in november", (x("", "paid " + NOV),)),
        Case("just the number: how many couples have a phone number", [x("has_phone")]),
        Case("how many paid from 2026-12-01 to 2026-12-15", [x("", "paid 2026-12-01 2026-12-15")]),
        Case("how many sign-ups paid in november", [x("", "paid " + NOV)]),
    ]


class Bot:
    """Just enough of the bot for ask.handle: records the forms that got a number."""
    def __init__(self, claude, prior):
        self.claude, self.prior, self.done, self.said = claude, prior, None, ""
        self.mixpanel, self.xano, self.state, self.limiter = self, self, self, self
        self.enabled = True

    def post(self, channel, text, thread_ts, footer=True, built=False):
        self.said = text

    def rows(self, table):
        row = {"id": 1, "created_at": 0, "email": "a@example.org", "phone": "", "sms_opt_in": False,
               "sms_opt_in_at": None, "marketing_opt_in": False, "marketing_opt_in_at": None, "Wedding_Date": "",
               "Wedding_Budget": 0, "Wedding_Guest_Count": 0, "Wedding_Location": ""}
        return ([row] if table == 1 else []), False

    def event_names(self):
        return EVENTS

    def by_day(self, event, start, end, unique=False):
        return {}

    def unique_users(self, event, start, end):
        return 0

    def form(self, key):
        return list(self.prior)

    def set_form(self, key, asks):
        self.done = asks

    def over_budget(self):
        return False

    def add_spend(self, usd):
        pass

    def add_report(self):
        pass

    def reports_today(self):
        return 0

    def allow(self, channel):
        return True


def prior_form(sig) -> dict:
    event, unique, filters, share, is_share, field, start, end = sig

    def made(fs):
        return [{"field": f, "op": o, "values": list(v)} for f, o, v in sorted(fs)]
    return {"source": "xano", "asked": "", "measure": "share" if is_share else "count", "filters": made(filters),
            "share_of": made(share), "date_field": field, "start": start, "end": end, "include_internal": False,
            "event": event, "unique": unique, "by_day": False, "unplaced": []}


def judge(want, got) -> str:
    """got = None (left alone), [] (no number) or the signatures that got one."""
    if want == "alone":
        return "OK" if got is None else ("OK (no number, not left alone)" if not got else "WRONG NUMBER")
    if want == "refuse":
        return "OK" if got == [] else ("LEFT TO TODAY'S BOT" if got is None else "WRONG NUMBER")
    if got is None:
        return "LEFT TO TODAY'S BOT"
    if not got:
        return "REFUSED"
    if any(g not in want for g in got):
        return "WRONG NUMBER"
    return "OK" if len(got) == len(want) else "PARTLY (one not answered)"


def worst_call_usd(question: str) -> float:
    """An upper bound: two tokens per character of prompt, question and form in, the full max_tokens out."""
    p_in, p_out, p_cw, _ = llm.PRICES.get(config.triage_model(), llm.FALLBACK_PRICE)
    chars = len(ask.system_prompt(TODAY, EVENTS)) + len(question) + len(json.dumps(ask.SCHEMA)) + 2000
    return (2 * chars * max(p_in, p_cw) + llm.ASK_MAX_TOKENS * p_out) / 1e6


def run(todo, claude, cap: float = CAP_USD, out=print) -> tuple[float, list]:
    """(dollars spent, [(verdict, question, form, reply)])."""
    spent = dearest = 0.0
    results = []
    saved = (ask.utc_today, ask.eastern_today), {v: os.environ.get(v) for v in (mixpanel_ro.USER_VAR, mixpanel_ro.SECRET_VAR)}
    ask.utc_today = ask.eastern_today = lambda: TODAY
    os.environ.update({mixpanel_ro.USER_VAR: "stub", mixpanel_ro.SECRET_VAR: "stub"})
    try:
        for c in todo:
            worst = max(worst_call_usd(c.q), dearest)
            seen: dict = {}

            class Counted:
                def read_form(self, system, user, schema):
                    nonlocal spent, dearest
                    if spent + worst > cap:
                        seen["capped"] = True
                        raise RuntimeError("cap")
                    try:
                        form, usd = claude.read_form(system, user, schema)
                    except Exception as e:
                        spent += worst               # a failed call may still be billed
                        seen["error"] = type(e).__name__
                        raise
                    spent += usd
                    dearest = max(dearest, usd)
                    seen["form"] = form
                    return form, usd
            bot = Bot(Counted(), [prior_form(s) for s in c.before])
            ev = {"channel": "C1", "ts": "2.0", "thread_ts": "1.0" if c.prior else "2.0"}
            status = ask.handle(bot, c.q, ev)
            if seen.get("capped"):
                out(f"STOPPED at ${spent:.4f}: the next question could pass the ${cap:.2f} cap.")
                break
            got = None if status is None else [signature(a) for a in (bot.done or [])]
            verdict = f"CALL FAILED ({seen['error']})" if "error" in seen else judge(c.want, got)
            form = seen.get("form")
            results.append((verdict, c.q, form, bot.said))
            out(f"\n{verdict}  | {c.q}\n  model: {'not asked' if form is None else json.dumps(form)}"
                + (f"\n  reply: {bot.said[:300]}" if bot.said else ""))
    finally:
        ask.utc_today, ask.eastern_today = saved[0]
        for k, v in saved[1].items():
            os.environ.pop(k, None) if v is None else os.environ.__setitem__(k, v)
    tally: dict = {}
    for r in results:
        tally[r[0]] = tally.get(r[0], 0) + 1
    out(f"\n{len(results)} of {len(todo)} questions. {tally}\nSpent ${spent:.4f} of ${cap:.2f} "
        f"(model {config.triage_model()}, effort {config.ask_effort()}).")
    return spent, results


def api_key() -> str:
    key = os.environ.get("ANTHROPIC_API_KEY", "").strip()
    if not key:
        path = pathlib.Path.home() / ".tulle_rec.env"
        for line in path.read_text(encoding="utf-8-sig").splitlines():
            name, _, value = line.strip().removeprefix("export ").partition("=")
            if name.strip() == "ANTHROPIC_API_KEY":
                key = value.strip().strip("\"'")
    return key


if __name__ == "__main__":
    if "--spend-approved" not in sys.argv:
        sys.exit("This calls the paid model. Run it with --spend-approved only after the owner's yes.")
    import anthropic
    sys.stdout.reconfigure(encoding="utf-8")
    try:
        run(fix_cases() if "--fix" in sys.argv else cases(), llm.Claude(anthropic.Anthropic(api_key=api_key(), max_retries=0, timeout=60)))
    except Exception as e:  # noqa: BLE001 - the type only: nothing that could echo a key
        sys.exit(f"stopped: {type(e).__name__}")
