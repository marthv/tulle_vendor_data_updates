"""The open bot (BOT_OPEN=1): each request kind alone with fakes, then the whole path once. No network. Made-up data."""
import json

import pytest
from fakes import FakeClaude, FakeKnowledge, FakeSlack, mention

import bot as botmod
import config
import couple_email
import open_asks
from bot import Bot
from interactions import Interactions
from state import RateLimiter, State

OWNER, OTHER, CH, ROOT = "U05UJMCHUV6", "U0NOBODY", "C0FEEDBACK", "1798560000.000100"
COUPLE, TEST_TO = "couple.person@example.com", "our.test@example.com"
BODY = "Hi,\n\nThanks for telling us about the venue state. We have noted it.\n\nDes, Tulle Together"
REG = [
    {"id": "EXP-2026-12-price-anchors", "name": "Price test 50/50: two price sets", "status": "live",
     "start_date": "2026-12-26", "review_date": "2027-01-23", "one_line_test": "Do higher prices bring in more money?",
     "assignment": {"type": "split", "salt": "x"}, "framework_version": 2, "planned_days": 28,
     "one_line_result": "B leads 9 to 3", "result_as_of": "2026-12-30"},
    {"id": "EXP-2026-12-consent-fixture", "name": "Sign-up form: optional mobile number with a texting checkbox",
     "status": "live", "start_date": "2026-12-24", "review_date": "2026-12-26", "one_line_test": "Do fewer people sign up?",
     "one_line_result": "Not read yet.", "result_as_of": "2026-12-25", "assignment": {"type": "rollout"}},
    {"id": "EXP-2026-11-planner-free-q", "name": "1 free Planner question a day", "status": "shelved",
     "decided_on": "2026-11-21", "start_date": "2026-11-09", "decision": "Shelved by the owner."},
]


class Know(FakeKnowledge):
    @staticmethod
    def load_registry():
        return {"experiments": REG, "changes": []}


class Slack(FakeSlack):
    def __init__(self, root=None):
        replies = {ROOT: [{"ts": ROOT, "bot_id": "BHOOK", "subtype": "bot_message", "text": root}]} if root else {}
        super().__init__(replies=replies)
        self.updates, self.whispers = [], []

    def _call(self, method, http="GET", **params):
        if method == "chat.update":
            self.updates.append(params)
            return {"ok": True}
        if method == "chat.postEphemeral":
            self.whispers.append(params)
            return {"ok": True}
        return super()._call(method, http, **params)

    def said(self):
        return "\n".join(p.get("text") or "" for p in self.posts + self.whispers)


class Claude(FakeClaude):
    def draft_reply(self, system, user, schema):
        self.drafted = user
        return {"subject": "About your report", "body": BODY}, 0.001


class Xano:
    enabled = True

    def get(self, path, params=None):
        assert path == "/table/1/content"
        return {"items": [{"id": 34819, "created_at": 1796000000000, "email": COUPLE, "name": "Pat Example"}],
                "pageTotal": 1}

    def rows(self, t):
        return ({16: [{"Client_Reference_ID": "34819", "Type": "Forever", "Amount": 135, "Time_of_Payment": 1797000000000}],
                 79: [{"user_id": 34819, "kind": "refine", "status": "ok"}] * 4,
                 77: [{"user_id": 34819, "score": 2, "created_at": 1797500000000}]}[t], False)


class NoEngine:
    enabled = False


def make(slack):
    return Bot(slack=slack, claude=Claude(), state=State(), limiter=RateLimiter(), know=Know(), xano=Xano(),
               engine=NoEngine())


@pytest.fixture(autouse=True)
def _open(monkeypatch):
    monkeypatch.setenv("BOT_OPEN", "1")
    monkeypatch.setenv("REPLY_APPROVERS", OWNER)
    monkeypatch.setenv("LOOKUP_USER_IDS", OWNER)
    monkeypatch.setenv("QA_APPROVERS", OWNER)
    for k in ("CUSTOMER_LOOKUP_SECRET", "COUPLE_EMAIL_SEND", "COUPLE_MAIL_URL", "EXP_ENGINE_URL", "EXP_API_KEY",
              "BREVO_STATS_URL", "FEEDBACK_CHANNEL", "DETRACTOR_REPLY"):
        monkeypatch.delenv(k, raising=False)


def ask(slack, text, user=OWNER, thread=None, bot=None):
    b = bot or make(slack)
    ev = {"type": "app_mention", "channel": CH, "user": user, "ts": "1798560100.000200", "text": "<@UBOT> " + text}
    if thread:
        ev["thread_ts"] = thread
    return b.on_mention(ev, "UBOT")


def click(slack, aid, value, user=OWNER):
    return Interactions(slack=slack).handle({"type": "block_actions", "user": {"id": user}, "channel": {"id": CH},
                                             "message": {"ts": "1.2", "thread_ts": "1798560100.000200"},
                                             "actions": [{"action_id": aid, "value": value}]})


def buttons(slack):
    return [e for p in slack.posts for bl in p.get("blocks") or [] if bl.get("type") == "actions" for e in bl["elements"]]


# --- the gate ---------------------------------------------------------------------------------------------------
def test_switch_off_is_the_old_bot(monkeypatch):
    monkeypatch.delenv("BOT_OPEN")
    s = Slack()
    assert ask(s, "what tests are running") != "open:test-list"
    s = Slack()
    b = make(s)
    b.cant(CH, None)
    assert botmod.OUT_OF_SCOPE in s.said()


def test_no_refusal_formula_when_open():
    s = Slack()
    make(s).cant(CH, None)
    assert "I only cover" not in s.said() and "I can: look up" in s.said()


# --- look up ----------------------------------------------------------------------------------------------------
def test_lookup_by_id():
    s = Slack()
    assert ask(s, "look up user 34819") == "lookup:ok"
    out = s.said()
    assert "Account 34819" in out and "Forever $135" in out and "Assistant questions: 4" in out and "2/5" in out
    assert COUPLE not in out and "Pat" not in out


def test_lookup_not_on_the_list_is_refused():
    s = Slack()
    assert ask(s, "look up user 34819", user=OTHER) == "lookup:denied"
    assert "34819" not in s.said()


def test_lookup_marks_internal():
    s = Slack()
    b = make(s)
    b.xano.get = lambda *a, **k: {"items": [{"id": 14998, "created_at": 1}], "pageTotal": 1}
    assert ask(s, "look up user 14998", bot=b) == "lookup:ok"
    assert "team or test account" in s.said()


# --- tests --------------------------------------------------------------------------------------------------------
def test_split_is_not_read_early():
    s = Slack()
    assert ask(s, "how is the price test doing?") == "open:test-report"
    assert "not due until" in s.said() and "9 to 3" not in s.said()


def test_rollout_report_and_list():
    s = Slack()
    assert ask(s, "how is the sign-up consent test doing") == "open:test-report"
    assert "registry note of 2026-12-25" in s.said()
    s = Slack()
    assert ask(s, "what tests are running?") == "open:test-list"
    assert "2 tests live" in s.said()


# --- record a call ------------------------------------------------------------------------------------------------
def test_call_card_then_approve_files_a_note(monkeypatch):
    s = Slack()
    assert ask(s, "call the sign-up consent test: keep running") == "open:call-card"
    ok = buttons(s)[0]
    assert ok["action_id"] == open_asks.ACT_CALL_OK
    assert click(s, ok["action_id"], ok["value"], user=OTHER) == "call:not-approver"
    assert click(s, ok["action_id"], ok["value"]) == "call:no-engine"
    monkeypatch.setenv("EXP_ENGINE_URL", "http://engine")
    monkeypatch.setenv("EXP_API_KEY", "k")
    sent = []

    def post(url, **kw):
        sent.append((url, kw["json"]))
        return type("R", (), {"status_code": 201})()
    args = (s, ok["action_id"], ok["value"], OWNER, CH, "1.2", None)
    assert open_asks.call_click(*args, post=post) == "call:applied"
    assert open_asks.call_click(*args, post=post) == "call:done-already"
    assert len(sent) == 1 and sent[0][1]["call"] == "keep_running"


def test_call_on_a_closed_test():
    s = Slack()
    assert ask(s, "for the 1 free planner question a day experiment, we've moved away from that") == "open:call-closed"
    assert "shelved" in s.said() and not buttons(s)


# --- pull ---------------------------------------------------------------------------------------------------------
def test_mixpanel_and_brevo_say_what_is_missing():
    s = Slack()
    assert ask(s, "pull the mixpanel funnel for this week") == "open:mixpanel-missing"
    s = Slack()
    assert ask(s, "how did the last brevo campaigns do") == "open:brevo-missing"


def test_brevo_summary_is_six_lines_at_most():
    data = {"from": "2026-11-30", "to": "2026-12-29", "transactional": {"delivered": 500, "uniqueClicks": 20},
            "campaigns": [{"name": f"c{i}", "sent_on": f"2026-12-{10 + i}", "delivered": 1000, "opens": 300,
                           "clicks": 10 * (i + 1), "unsubscribed": 2} for i in range(5)]}
    out = open_asks.brevo_text(data)
    assert len(out.splitlines()) <= 6 and out.startswith('Look at first: "c0"') and "2026-12-14" in out


# --- email --------------------------------------------------------------------------------------------------------
ROOT_TEXT = f"Sam (<mailto:{COUPLE}|{COUPLE}>) reported an issue with Some Venue (V1) . Details: wrong state"
ASK = "can you draft an email response that we should send to this user and let me approve the draft"


def lookup_resolves(monkeypatch):
    monkeypatch.setenv("CUSTOMER_LOOKUP_SECRET", "s")
    import customer_lookup
    monkeypatch.setattr(customer_lookup, "fetch", lambda t, a, post=None: {"ok": True, "user": {"id": 34819}})


class Sender:
    def __init__(self):
        self.sent = []

    def configured(self):
        return True

    def send(self, uid, subject, body, mode, test_to):
        self.sent.append((uid, mode, test_to))
        return "sent", ""


def test_email_card_and_one_send(monkeypatch):
    lookup_resolves(monkeypatch)
    s = Slack(root=ROOT_TEXT)
    b = make(s)
    assert ask(s, ASK, thread=ROOT, bot=b) == "email:drafted"
    assert COUPLE not in s.said() and COUPLE not in b.claude.drafted and "account 34819" in json.dumps(s.posts)
    ok = buttons(s)[0]
    assert ok["action_id"] == "tb_em_approve"
    sender = Sender()
    emails = couple_email.Emails(s, sender=sender)
    args = (ok["action_id"], ok["value"], OWNER, CH, "1.2", ROOT)
    assert emails.click(*args) == "detractor:send-off" and not sender.sent         # COUPLE_EMAIL_SEND unset
    assert emails.click(args[0], args[1], OTHER, *args[3:]) == "detractor:not-approver"
    monkeypatch.setenv("COUPLE_EMAIL_SEND", "test")
    monkeypatch.setenv("DETRACTOR_REPLY_TEST_TO", TEST_TO)
    assert emails.click(*args) == "detractor:sent"
    assert emails.click(*args) == "detractor:already-done"
    assert sender.sent == [(34819, "test", TEST_TO)]


def test_email_asked_by_someone_not_on_the_list(monkeypatch):
    lookup_resolves(monkeypatch)
    s = Slack(root=ROOT_TEXT)
    assert ask(s, ASK, user=OTHER, thread=ROOT) == "open:email-denied"
    assert not buttons(s)


def test_test_mode_draft_never_goes_live(monkeypatch):
    lookup_resolves(monkeypatch)
    monkeypatch.setenv("COUPLE_EMAIL_SEND", "test")
    s = Slack()
    assert ask(s, "draft an email to user 34819 about their state report") == "email:drafted"
    monkeypatch.setenv("COUPLE_EMAIL_SEND", "live")
    sender = Sender()
    ok = buttons(s)[0]
    out = couple_email.Emails(s, sender=sender).click(ok["action_id"], ok["value"], OWNER, CH, "1.2", "1798560100.000200")
    assert out == "detractor:wrong-mode" and not sender.sent


# --- data changes -------------------------------------------------------------------------------------------------
def test_price_change_is_refused_without_a_card():
    for text in ("change V123 price to $500", "set the venue fee on V123 to 9000", "update V5 per person rate = 80"):
        s = Slack()
        assert ask(s, text) == "open:price-refused", text
        assert "source document" in s.said() and not buttons(s)


def test_user_change_is_not_written():
    s = Slack()
    assert ask(s, f"can you set up my account {COUPLE} to have a budget of $45,000 on the user for wedding budget") \
        == "open:user-change-refused"
    assert COUPLE not in s.said() and not buttons(s)


def test_listing_change_says_what_it_touches():
    t = open_asks.touches("visibility", {"vendor_id": "V12", "action": "hide"})
    assert "search" in t and "Undo" in t
    assert "percentile" in open_asks.touches("vendor_edit", {"vendor_id": "V12", "field": "State"}, {"Category": "Venue"})


def test_listing_requests_still_reach_their_own_path():
    for text in ("hide V123 venue asked to be removed", "merge Rose Hall and Rose Hall Barn",
                 "change V123 website to example.com", "how many venues in Texas have a pricing PDF?",
                 "PDFs for V1234", "resume queue", "what's waiting for approval?", "scan duplicates 10",
                 "change state to Vermont"):
        s = Slack()
        assert open_asks.route(make(s), text, {"channel": CH, "ts": "1.1", "user": OWNER}) is None, text


def test_history_questions_are_not_taken_over():
    for text in ("what did we change for free user accounts last week?", "when did we add the venue listing page?",
                 "did we send the reply email to user 34819?", "what does user 34819 see?"):
        assert open_asks.route(make(Slack()), text, {"channel": CH, "ts": "1.1", "user": OWNER}) is None, text


def test_no_email_to_a_venue():
    s = Slack()
    assert ask(s, "draft an email to the venue about their new pricing") == "open:email-who" and not buttons(s)


def test_whole_path_once_through_the_app_events(monkeypatch):
    from fakes import mention as m
    s = Slack()
    b = make(s)
    for text, want in (("what tests are running", "open:test-list"), ("look up user 34819", "lookup:ok"),
                       ("call the sign-up consent test: stop", "open:call-card"),
                       ("how did the last brevo campaigns do", "open:brevo-missing"),
                       ("draft an email to user 34819 about their report", "email:drafted"),
                       ("change V123 price to $500", "open:price-refused")):
        p = m(text, user=OWNER, channel=CH)
        assert b.handle(p) == want, text
    assert "I only cover" not in s.said() and COUPLE not in s.said()


# --- fixes after the independent check (2026-12-30) -------------------------------------------------------------
def route(text, slack=None):
    return open_asks.route(make(slack or Slack()), text, {"channel": CH, "ts": "1.1", "user": OWNER})


# (request, what the gate must do; None = left to the existing paths). The check named these misses; the rest of its 18
# were not written in its file, so the others here are this builder's.
PROBES = [
    ("did we change the venue fee on V123 to 9000 last week?", None),
    ("when did we set the price to $60?", None),
    ("shoot user 34819 an email about their rating", "email:drafted"),
    ("look up user 34819 and draft them an email about their venue search", "lookup:ok+email:drafted"),
    ("how is the price test doing and hide V123", "open:test-report+second-not-done"),
    ("give me the user signups this week", None),
    ("can you update me on user signups", None),
    ("update the price test review date to 2027", None),
    ("write a note for the team on what changed today", None),
    ("look up user 34819", "lookup:ok"),
    ("how is the price test doing?", "open:test-report"),
    ("what tests are running?", "open:test-list"),
    ("call the sign-up consent test: keep running", "open:call-card"),
    ("how did the last Brevo campaigns do", "open:brevo-missing"),
    ("draft an email to user 34819 about their report", "email:drafted"),
    ("change V123 price to $500", "open:price-refused"),
    ("hide V123 venue asked to be removed", None),
    ("how many venues in Texas have a pricing PDF?", None),
]


@pytest.mark.parametrize("text,want", PROBES)
def test_probe(text, want):
    assert route(text) == want


def test_existing_reports_are_not_taken():
    for text in ("show me the user signups this week", "how many sign-ups since nov 1 and how many paid",
                 "how many payments since dec 1 and how much", "pull the planner usage for the last 7 days",
                 "give me the users export", "what's our revenue this week", "give me the nps ratings for december",
                 "how are the ad campaigns doing", "make it shorter", "set V123 seated capacity to 180",
                 "change V123 description to Saturday fee is $9,000", "can you update me on payments",
                 "what did we change for free user accounts last week?"):
        assert route(text) is None, text


def test_price_wordings_get_the_price_reply():
    for text in ("bump V123's Saturday fee to 9000, no document", "drop V123 fee by 500", "raise V123 to 9000",
                 "edit V123 pricing to 9000", "make V123 $9000", "V123's venue fee should be 9000", "make it $9,000",
                 "put it at 9000", "can you raise the venue fee to $12,000"):
        s = Slack()
        assert route(text, s) == "open:price-refused", text
        assert "source document" in s.said() and not buttons(s)


def test_second_part_is_never_dropped_silently():
    s = Slack()
    assert route("how is the price test doing and hide V123", s).endswith("second-not-done")
    assert "Not done" in s.said() and "hide V123" in s.said()
    s = Slack()
    assert route("look up user 34819 and draft them an email about their search", s) == "lookup:ok+email:drafted"
    assert "Account 34819" in s.said() and buttons(s)


def test_touches_says_only_what_is_true():
    venue = open_asks.touches("visibility", {"vendor_id": "V1", "action": "hide"}, {"Category": "Venue"})
    assert "no change: the venue averaging functions" in venue and "move at the next nightly" not in venue
    photo = open_asks.touches("visibility", {"vendor_id": "V2", "action": "hide"}, {"Category": "Photography"})
    assert "not known for Photography" in photo
    assert "groups on State, not this text" in open_asks.touches("vendor_edit", {"vendor_id": "V1", "field": "Address"}, {})


def test_change_on_a_couple_email_has_no_rating_context(monkeypatch):
    s = Slack()
    b = make(s)
    seen = []

    def draft(system, user, schema):
        seen.append(system + "\n" + user)
        return {"subject": "About your report", "body": BODY}, 0.001
    b.claude.draft_reply = draft
    assert ask(s, "draft an email to user 34819 about their report", bot=b) == "email:drafted"
    ok = buttons(s)[0]
    assert b.emails.click("tb_em_change", ok["value"], OWNER, CH, "1.2", "1798560100.000200") == "detractor:change-asked"
    assert couple_email.on_thread_message(b.emails, {"type": "message", "channel": CH, "ts": "9.9", "user": OWNER,
                                                     "thread_ts": "1798560100.000200", "text": "make it shorter"},
                                          "UBOT") == "detractor:changed"
    low = seen[-1].lower()
    import re
    assert "change_request" in low and not re.search(r"\brating\b|\bstars?\b|account: free", low), low


def test_brevo_missing_figures_are_not_read():
    out = open_asks.brevo_text({"from": "a", "to": "2026-12-29", "transactional": {"delivered": 5},
                                "campaigns": [{"name": "c", "sent_on": "2026-12-10", "delivered": 100}]})
    assert "opened not read" in out and "clicked not read" in out and "0%" not in out and "0.0%" not in out


def test_payment_amount_missing_and_channel_mode():
    class NoAmount(Xano):
        def rows(self, t):
            if t == 16:
                return ([{"Client_Reference_ID": "34819", "Type": "Forever", "Time_of_Payment": 1797000000000}], False)
            return super().rows(t)
    assert "(amount not read)" in open_asks.user_report(NoAmount(), 34819, {}) and "$0" not in open_asks.user_report(NoAmount(), 34819, {})
    public = open_asks.user_report(Xano(), 34819, {}, money=False)
    assert "Forever on" in public and "$" not in public


def test_channel_mode_posts_no_amount(monkeypatch):
    monkeypatch.setenv("LOOKUP_REPLY", "channel")
    s = Slack()
    assert route("look up user 34819", s) == "lookup:ok"
    assert "Forever on" in s.said() and "$" not in s.said()


def test_send_off_names_the_right_switch_and_rating_notice_is_as_before():
    s = Slack()
    b = make(s)
    assert ask(s, "draft an email to user 34819 about their report", bot=b) == "email:drafted"
    ok = buttons(s)[0]
    assert b.emails.click("tb_em_approve", ok["value"], OWNER, CH, "1.2", "1798560100.000200") == "detractor:send-off"
    assert "COUPLE_EMAIL_SEND" in s.whispers[-1]["text"] and "DETRACTOR" not in s.whispers[-1]["text"]
    import detractor
    assert detractor.Replies(s).notice({}) == "Draft reply to a low rating"


def test_hide_card_through_the_bot_carries_what_it_touches():
    s = Slack()
    b = make(s)
    rows = [{"Vendor_ID": "V123", "Name": "Some Venue", "Category": "Venue", "id": 1}]
    b._feedback = type("W", (), {"directory": type("D", (), {"resolve": lambda self, v: rows,
                                                            "rows": lambda self: rows,
                                                            "fresh": lambda self: True})()})()
    assert ask(s, "hide V123 venue asked to be removed", bot=b) == "vendor:visibility:proposed"
    shown = json.dumps(s.posts)
    assert "What it touches" in shown and "no change: the venue averaging functions" in shown
