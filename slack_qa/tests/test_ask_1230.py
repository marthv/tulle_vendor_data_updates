"""Count and Mixpanel questions read into a form (ask.py, BOT_ASK=1). The model is stubbed with recorded forms,
right and deliberately wrong. Made-up accounts only; no network."""
from datetime import date, datetime, timezone

import pytest

import ask as A
import mixpanel_ro as M
import reports
from bot import Bot
from fakes import FakeClaude, FakeKnowledge, FakeSlack, mention
from state import RateLimiter, State

TODAY = date(2026, 12, 30)
OWNER = "U05UJMCHUV6"


def ms(day):
    return int(datetime.fromisoformat(day + "T12:00:00+00:00").timestamp() * 1000)


def u(uid, created="2026-12-01", phone=None, sms=None, mail=False, email=None, note=""):
    return {"id": uid, "created_at": ms(created), "email": email or f"c{uid}@example.org", "phone": phone,
            "sms_opt_in": sms, "sms_opt_in_at": ms(created) if sms else None, "marketing_opt_in": mail,
            "marketing_opt_in_at": ms(created) if mail else None, "Wedding_Date": None, "Wedding_Budget": 0,
            "Wedding_Guest_Count": 0, "Wedding_Location": "", "note": note}


USERS = [u(1001, phone="5125550101", sms=True, mail=True), u(1002, "2026-11-10", phone="5125550102", sms=True),
         u(1003, "2026-11-11", phone="5125550103", sms=False, note="call me on 512_555_0134 ext 2"),
         u(1004, "2026-10-05", mail=True), u(1005, "2026-12-22", note="jo at gmail dot com or 07911 123456"),
         u(40345, phone="5125550109", sms=True),                                   # test account listed 12-26
         u(1007, phone="5125550108", sms=True, email="x@tulletogether.com")]
PAYS = [{"Client_Reference_ID": "1001", "Time_of_Payment": ms("2026-12-02"), "Type": "Forever", "Amount": 135},
        {"Client_Reference_ID": "1002", "Time_of_Payment": ms("2026-11-12"), "Type": "1 week", "Amount": 35},
        {"Client_Reference_ID": "1004", "Time_of_Payment": ms("2026-11-20"), "Type": "4 weeks", "Amount": 60}]


class Xano:
    enabled = True

    def __init__(self):
        self.read = []

    def rows(self, t):
        self.read.append(int(t))
        return ({1: USERS, 16: PAYS}.get(int(t), []), False)

    def find_table(self, name):
        return None


class Model(FakeClaude):
    def __init__(self, *forms, **k):
        super().__init__(**k)
        self.forms, self.asked = list(forms), []

    def read_form(self, system, user, schema):
        self.asked.append(user)
        form = self.forms.pop(0) if len(self.forms) > 1 else self.forms[0]
        if isinstance(form, Exception):
            raise form
        return {"asks": form}, 0.001


class Slack(FakeSlack):
    files: list

    def upload_file(self, channel, thread_ts, filename, content, title="", comment=""):
        self.files = getattr(self, "files", []) + [(channel, content.decode(), comment)]
        return {"ok": True}


def flt(field, *values, op="is"):
    return {"field": field, "op": op, "values": list(values) or ["yes"]}


def A_(source="xano", **k):
    a = {"source": source, "asked": "", "measure": "count", "filters": [], "share_of": [], "date_field": "",
         "start": "", "end": "", "include_internal": False, "event": "", "unique": False, "by_day": False,
         "unplaced": []}
    a.update(k)
    return a


PHONE, TEXTS, PAID = flt("has_phone"), flt("texts_ok"), flt("paid")
NOV = {"start": "2026-11-01", "end": "2026-11-30"}
LAST_WEEK = {"date_field": "signed_up", "start": "2026-12-21", "end": "2026-12-27"}


@pytest.fixture(autouse=True)
def _on(monkeypatch):
    monkeypatch.setenv("BOT_ASK", "1")
    monkeypatch.setattr(A, "utc_today", lambda: TODAY)
    monkeypatch.setattr(A, "eastern_today", lambda: TODAY)
    for k in (M.USER_VAR, M.SECRET_VAR, "BOT_OPEN", "QA_INTERNAL_IDS"):
        monkeypatch.delenv(k, raising=False)


def make(tmp_path, model):
    return Bot(slack=Slack(), claude=model, state=State(tmp_path / "s.json"), limiter=RateLimiter(), github=None,
               know=FakeKnowledge, xano=Xano())


def send(bot, text, **extra):
    n = len(bot.slack.posts)
    out = bot.handle(mention(text, **extra))
    return out, "\n".join(p["text"] for p in bot.slack.posts[n:])


def files(bot):
    return getattr(bot.slack, "files", [])


OWNER_Q = "how many of our users have given us their phone numbers and agreed to marketing texts, from the xano users table"


def test_message_10_is_one_number_and_the_summary_follow_up_posts_no_file(tmp_path):
    bot = make(tmp_path, Model([A_(filters=[PHONE, TEXTS])]))
    out, text = send(bot, OWNER_Q, ts="100.1")
    assert out == "ask:answered" and "*2* accounts." in text and not files(bot)
    assert "phone number on file and said yes to marketing texts; any date" in text
    assert "left out (2 matched)" in text and "read 2026-12-30" in text
    out, text = send(bot, "can you summarize it for me? i don't need the data, i need a summary", thread_ts="100.1",
                     ts="100.2")
    assert out == "ask:answered" and "*2* accounts." in text and not files(bot)
    assert len(bot.claude.asked) == 1            # the stored form was rerun


def test_message_12_merge_count_and_message_15_resume_do_not_reach_the_model(tmp_path, monkeypatch):
    bot = make(tmp_path, Model(RuntimeError("must not be asked")))
    monkeypatch.setattr(bot, "merge_stats", lambda q, ev: "mergestats:answered")
    assert send(bot, "how many merges has the bot done")[0] == "mergestats:answered"
    resumed = []
    bot.interactions_fn = lambda: type("I", (), {"resume_command": lambda *a: resumed.append(a) or "queue:resumed"})()
    assert send(bot, "resume queue")[0] == "queue:resumed" and resumed
    send(bot, "sweep duplicates")                # message 16
    assert bot.claude.asked == []


@pytest.mark.parametrize("q,form,why", [
    # dropped filter
    ("how many users gave a phone number and agreed to texts", [A_(filters=[PHONE])], "texts"),
    ("how many brides older than 30 have a phone number", [A_(filters=[PHONE])], "30"),
    ("how many users have not paid", [A_(filters=[PAID])], "not"),
    # two plans, one kept
    ("how many couples bought the 1 week plan and the 4 week plan", [A_(filters=[flt("plan", "1 week")])], "plan"),
    # wrong date, invented date, dropped date
    ("how many couples paid in november", [A_(filters=[PAID], date_field="paid", start="2026-12-01",
                                              end="2026-12-30")], "dates"),
    ("how many couples have paid", [A_(filters=[PAID], date_field="paid", **NOV)], "dates"),
    ("how many couples paid in november", [A_(filters=[PAID])], "dates"),
    ("how many couples paid since monday", [A_(filters=[PAID])], "since"),
    # places
    ("how many US couples have paid", [A_(filters=[PAID])], "US"),
    ("how many couples in Texas have paid", [A_(filters=[PAID])], "Texas"),
    # per user, share, test accounts, or
    ("how many users have a budget per plan", [A_(filters=[flt("has_budget")])], "per plan"),
    ("what share of users paid", [A_(filters=[PAID])], "share"),
    ("how many users paid", [A_(filters=[PAID], include_internal=True)], "test accounts"),
    ("how many users have a phone number or have paid", [A_(filters=[PHONE, PAID])], "or"),
    ("how many users have a wedding date in 2027", [A_(filters=[flt("has_wedding_date")])], "value"),
    ("how many users paid in 2027", [A_(filters=[PAID], date_field="paid", start="2027-01-01", end="2027-12-31")], "future"),
])
def test_wrong_forms_are_caught(tmp_path, q, form, why):
    bot = make(tmp_path, Model(form))
    out, text = send(bot, q)
    assert out == "ask:cross-check" and why in text and "*" not in text, text
    assert bot.xano.read == [] and not files(bot)


@pytest.mark.parametrize("bad", [
    A_(filters=[flt("zodiac_sign")]), A_(filters=[flt("has_phone", "maybe")]), A_(filters=[flt("plan", "lifetime")]),
    A_(filters=[PHONE], state="TX"), A_(measure="average"), A_(start="2026-13-01", end="2026-13-02",
                                                               date_field="paid"),
    A_(filters=[PHONE], by_day=True), A_("mixpanel", filters=[PAID], event="viewed_pdf"),
])
def test_invented_fields_and_values_get_no_number(tmp_path, bad):
    bot = make(tmp_path, Model([bad]))
    out, text = send(bot, "how many users have a phone number")
    assert out == "ask:no-number" and "no number" in text and bot.xano.read == []


def test_unplaced_is_named_with_the_nearest_question(tmp_path):
    bot = make(tmp_path, Model([A_(filters=[PHONE], unplaced=["older than thirty"])]))
    out, text = send(bot, "how many brides older than thirty have a phone number")
    assert out == "ask:no-number" and "older than thirty" in text and "*" not in text
    assert "how many accounts have a phone number on file" in text


def test_two_asks_answer_one_and_name_the_other(tmp_path):
    form = [A_(asked="how many users paid", filters=[PAID]),
            A_("not_answerable", asked="their average age", unplaced=["average age"])]
    out, text = send(make(tmp_path, Model(form)), "how many users paid, and their average age")
    assert out == "ask:answered" and "*3* accounts." in text and "average age" in text and "no number" in text


def test_follow_up_carries_the_filters_and_states_them(tmp_path):
    first = [A_(filters=[PHONE])]
    good = [A_(filters=[PHONE, PAID])]
    bot = make(tmp_path, Model(first, [A_(filters=[PAID])], good))
    send(bot, "how many users have a phone number", ts="200.1")
    out, text = send(bot, "how many of them paid?", thread_ts="200.1", ts="200.2")
    assert out == "ask:cross-check" and "lost a filter" in text          # the wrong form dropped the base
    out, text = send(bot, "how many of them paid?", thread_ts="200.1", ts="200.3")
    assert "have a phone number on file and have paid at least once" in text and "*2* accounts." in text
    assert "PREVIOUS FORM" in bot.claude.asked[-1]


def test_a_follow_up_may_swap_the_date_but_not_move_it_to_another_column(tmp_path):
    paid = dict(filters=[PAID], date_field="paid", **NOV)
    bot = make(tmp_path, Model([A_(**paid)],
                               [A_(filters=[PAID], date_field="paid", start="2026-12-01", end="2026-12-30")],
                               [A_(filters=[PAID, TEXTS], **LAST_WEEK | {"date_field": "texts_consent"})]))
    send(bot, "how many couples paid in november", ts="210.1")
    assert "*1* account." in send(bot, "how about this month?", thread_ts="210.1", ts="210.2")[1]
    out, text = send(bot, "how many of those agreed to texts last week?", thread_ts="210.1", ts="210.3")
    assert out == "ask:cross-check" and "earlier date" in text


@pytest.mark.parametrize("q", ["send me the csv", "as a spreadsheet please", "export them", "export this", "send the csv of those users"])
def test_a_file_asked_under_a_count_is_never_the_whole_table(tmp_path, q):
    bot = make(tmp_path, Model([A_(filters=[PHONE])]))
    bot.claude.route_result = {"report": "export", "table": "users"}
    send(bot, "how many users have a phone number", ts="300.1")
    out, text = send(bot, q, thread_ts="300.1", ts="300.2")
    assert out == "ask:no-file" and not files(bot) and "posted nothing" in text


def test_i_dont_need_the_file(tmp_path):
    bot = make(tmp_path, Model([A_(**LAST_WEEK)]))
    out, text = send(bot, "how many signups last week, i don't need the file")
    assert out == "ask:answered" and "*1* account." in text and not files(bot)
    assert "signed up 2026-12-21 to 2026-12-27" in text


def test_a_report_asked_as_a_summary_posts_no_file(tmp_path):
    bot = make(tmp_path, Model([]))
    bot.claude.route_result = {"report": "payments", "group_by": "plan"}
    out, text = send(bot, "payments report, just the number")
    assert out == "report:payments" and not files(bot) and "3 payments" in text


@pytest.mark.parametrize("q,form,head", [
    ("how many couples paid in november", [A_(filters=[PAID], date_field="paid", **NOV)], "*2* accounts."),
    ("how many couples bought the 1 week plan or the 4 week plan in november",
     [A_(filters=[flt("plan", "1 week", "4 weeks")], date_field="paid", **NOV)], "*2* accounts."),
    ("what share of users with a phone number paid", [A_(measure="share", share_of=[PHONE], filters=[PAID])],
     "*66.7%* (2 of 3)."),
    ("how many users have no phone number", [A_(filters=[flt("has_phone", "no")])], "*2* accounts."),
    ("how many users paid, including test accounts", [A_(filters=[PAID], include_internal=True)], "*3* accounts."),
])
def test_right_forms_give_the_number(tmp_path, q, form, head):
    out, text = send(make(tmp_path, Model(form)), q)
    assert out == "ask:answered" and head in text, text


def test_model_failure_gives_no_number_and_no_file(tmp_path):
    bot = make(tmp_path, Model(RuntimeError("boom")))
    out, text = send(bot, "how many users have a phone number")
    assert out == "ask:model-error" and not files(bot) and "*" not in text


# --- Mixpanel ---------------------------------------------------------------------------------------------------
class Http:
    def __init__(self, status=200, buckets=1):
        self.status, self.buckets, self.calls = status, buckets, []

    def get(self, url, params=None, auth=None, **k):
        self.calls.append((url, params))
        if url.endswith("events/names"):
            data = ["viewed_vendor_page", "viewed_pdf"]
        elif "interval" in params:
            data = {"data": {"values": {params["event"]: {f"2026-12-{21 + i}": 41 for i in range(self.buckets)}}}}
        else:
            data = {"data": {"values": {params["event"]: {"2026-12-24": 10, "2026-12-25": 1200}}}}

        class Reply:
            status_code = self.status

            def json(self_):
                return data
        return Reply()


def mixbot(tmp_path, monkeypatch, form, **k):
    monkeypatch.setenv(M.USER_VAR, "stub-user-QZX")
    monkeypatch.setenv(M.SECRET_VAR, "stub-secret-QZX9041")
    bot = make(tmp_path, Model(form))
    bot.mixpanel = M.Client(session=Http(**k))
    return bot


def test_mixpanel_not_connected_says_so(tmp_path):
    out, text = send(make(tmp_path, Model([A_("mixpanel", event="viewed_pdf")])), "how many viewed_pdf events")
    assert "Mixpanel is not connected" in text and "MIXPANEL_SA_SECRET" in text and "*" not in text


def test_mixpanel_total_unique_and_unknown_event(tmp_path, monkeypatch):
    bot = mixbot(tmp_path, monkeypatch, [A_("mixpanel", event="viewed_pdf", start="2026-12-24", end="2026-12-30")])
    out, text = send(bot, "how many viewed_pdf events in the last 7 days")
    assert out == "ask:answered" and "*1,210* events." in text
    bot = mixbot(tmp_path, monkeypatch, [A_("mixpanel", event="viewed_pdf", unique=True, **LAST_WEEK)])
    text = send(bot, "how many unique users viewed_pdf last week")[1]
    assert "*41* unique users." in text and "NOT removed" in text
    assert bot.mixpanel.http.calls[-1][1]["interval"] == 7            # one bucket, nothing summed
    bot = mixbot(tmp_path, monkeypatch, [A_("mixpanel", event="viewed_nothing")])
    assert "no event called `viewed_nothing`" in send(bot, "how many viewed_nothing events")[1]


@pytest.mark.parametrize("q", ["how many viewed_pdf events did each user have last week",
                               "how many viewed_pdf events in the US last week",
                               "how many viewed_pdf events by paid users last week"])
def test_mixpanel_dropped_conditions_are_caught(tmp_path, monkeypatch, q):
    bot = mixbot(tmp_path, monkeypatch, [A_("mixpanel", event="viewed_pdf", **LAST_WEEK)])
    out, text = send(bot, q)
    assert out == "ask:cross-check" and "*" not in text
    assert all(url.endswith("events/names") for url, _ in bot.mixpanel.http.calls)


def test_mixpanel_secret_never_appears(tmp_path, monkeypatch, caplog):
    bot = mixbot(tmp_path, monkeypatch, [A_("mixpanel", event="viewed_pdf")], status=401)
    out, text = send(bot, "how many viewed_pdf events")
    assert "stub-secret" not in text + caplog.text and "stub-user" not in text + caplog.text


# --- everyday requests: unchanged -------------------------------------------------------------------------------
EVERYDAY = [
    "payments since monday", "payments dec 1-15", "payments from 12/1 to 12/15", "signups over the past week",
    "payments in the last two weeks", "signups over the weekend", "payments last week with dollars",
    "revenue this month vs last month", "average payment last month", "payments by month",
    "how many forever plans did we sell in november", "export november payments",
    "how many signups did we get last week?", "how many signups were there yesterday", "signups by day",
    "daily signups", "signups this week compared to last week", "what percent of signups pay within 7 days",
    "how many users do we have now", "how many couples are on the forever plan", "how many unpaid users",
    "what's the total number of signups", "opted in to emails but not to texts",
    "how many questions did couples ask the assistant", "how many 5 star ratings", "low ratings",
    "planner usage per couple", "venue lookups we couldn't find", "export the users table with id and created_at"]
# read by the form when BOT_ASK=1; the last three are account counts and get a number if the model reads them as one
READ_BY_FORM = {"how many signups did we get last week?", "how many signups were there yesterday",
                "what's the total number of signups", "how many users do we have now",
                "how many couples are on the forever plan", "how many unpaid users"}


def run_everyday(tmp_path, monkeypatch, q, on, form):
    monkeypatch.setenv("BOT_ASK", "1" if on else "0")
    tmp_path.mkdir(exist_ok=True)
    bot = make(tmp_path, Model(form))
    bot.claude.route_result = {"report": "payments", "group_by": "plan"}
    out, text = send(bot, q, ts="400.1")
    return out, text, [(c, d, n) for c, d, n in files(bot)], bot.claude.asked


@pytest.mark.parametrize("q", EVERYDAY)
def test_everyday_requests_are_unchanged(tmp_path, monkeypatch, q):
    off = run_everyday(tmp_path / "off", monkeypatch, q, False, [])
    on = run_everyday(tmp_path / "on", monkeypatch, q, True, [])
    assert on[:3] == off[:3] and off[3] == []
    assert bool(on[3]) == (q in READ_BY_FORM)


@pytest.mark.parametrize("q", ["how many signups did we get last week?", "how many signups were there yesterday"])
def test_a_plain_signup_count_keeps_its_report(tmp_path, monkeypatch, q):
    day = {"date_field": "signed_up", "start": "2026-12-29", "end": "2026-12-29"} if "yesterday" in q else LAST_WEEK
    off = run_everyday(tmp_path / "off", monkeypatch, q, False, [])
    assert run_everyday(tmp_path / "on", monkeypatch, q, True, [A_(**day)])[:3] == off[:3]


# --- contact details (always on) --------------------------------------------------------------------------------
CONTACTS = ["5125550134", "512-555-0134", "(512) 555 - 0134", "512.555.0134", "1 512 555 0134", "+1 (512) 555-0134",
            "512_555_0134", "512,555,0134", "512/555/0134", "tel.5125550134", "512-555-0134 ext 204",
            "512-555-0134 x9", "020 7946 0958", "07911 123456", "+44 20 7946 0958", "0044 20 7946 0958",
            "01 23 45 67 89", "0412 345 678", "98765 43210", "5 1 2 5 5 5 0 1 3 4", "jo@example.org",
            "jo @ example.com", "jo at gmail dot com", "jo%40example.org"]


@pytest.mark.parametrize("value", CONTACTS)
def test_contact_forms_are_removed(value):
    left = reports.without_contacts(f"reach me: {value} thanks")
    assert "[removed]" in left, left
    assert not any(ch.isdigit() for ch in left) and "@" not in left


@pytest.mark.parametrize("value", ["2026-12-01", "2026-12-01T10:00:00+00:00", "1,234,567", "$135.00", "1764590400000",
                                   "V12345", "2026-12-01 to 2026-12-15", "150 guests", "0.123456789"])
def test_ordinary_values_stay(value):
    assert reports.without_contacts(value) == value


@pytest.mark.parametrize("switch", ["0", "1"])
def test_export_has_no_contacts_outside_the_owner_dm(tmp_path, monkeypatch, switch):
    monkeypatch.setenv("BOT_ASK", switch)
    for n, (channel, user, private) in enumerate([("C065B5YEG1G", "UKATE", False), ("C065B5YEG1G", OWNER, False),
                                                  ("D0KATE", "UKATE", False), ("G0GROUP", OWNER, False),
                                                  ("D0OWNER", OWNER, True)]):
        bot = make(tmp_path, Model([]))
        bot.claude.route_result = {"report": "export", "table": "users"}
        bot.handle(mention("export the users table", channel=channel, user=user, ts=f"5.{n}"))
        (_, data, comment), = files(bot)
        header = data.splitlines()[0].split(",")
        assert ("email" in header) is private and ("phone" in header) is private
        assert ("@example.org" in data) is private and ("07911" in data) is private
        assert ("jo at gmail dot com" in data) is private


def test_listings_file_is_scrubbed(tmp_path):
    bot = make(tmp_path, Model([]))
    bot.post_file({"channel": "C1", "user": "UKATE", "ts": "1.0"}, "x.csv",
                  b"name,state\r\nBarn call 512-555-0134,TX\r\n", "c")
    assert files(bot)[0][1] == "name,state\r\nBarn call [removed],TX\r\n"


def test_only_contact_columns_means_no_file(tmp_path):
    bot = make(tmp_path, Model([]))
    bot.post_file({"channel": "C1", "user": "UKATE", "ts": "1.0"}, "x.csv", b"email,phone\r\na@b.co,1\r\n", "c")
    assert not files(bot) and "no file" in bot.slack.posts[-1]["text"]


def test_the_real_model_script_stops_at_the_cap(tmp_path):
    import ask_real_model as R
    calls = []

    class Dear:
        def read_form(self, system, user, schema):
            calls.append(user)
            return {"asks": []}, 0.1
    cases = [R.Case(f"how many users {i}", "alone") for i in range(4)]
    assert R.run(cases, Dear(), out=lambda s: None)[0] <= R.CAP_USD and len(calls) == 2


def test_the_form_call_uses_medium_effort(monkeypatch):
    import llm
    seen = {}

    class Messages:
        def create(self, **k):
            seen.update(k)
            return type("R", (), {"usage": {}, "stop_reason": "end_turn", "content": []})()
    llm.Claude(type("C", (), {"messages": Messages()})()).read_form("s", "u", A.SCHEMA)
    assert seen["output_config"]["effort"] == "medium" and seen["model"] == "claude-haiku-5-5"
    monkeypatch.setenv("QA_ASK_EFFORT", "high")
    llm.Claude(type("C", (), {"messages": Messages()})()).read_form("s", "u", A.SCHEMA)
    assert seen["output_config"]["effort"] == "high"


# --- the fix round (check of 0cb7f32) --------------------------------------------------------------------------------
def _form(**k):
    base = {"source": "xano", "asked": "", "measure": "count", "filters": [], "share_of": [], "date_field": "",
            "start": "", "end": "", "include_internal": False, "event": "", "unique": False, "by_day": False,
            "unplaced": []}
    return dict(base, **k)


def _f(field, value="yes", op="is"):
    return {"field": field, "op": op, "values": [value]}


PAID_NOV = {"date_field": "paid", "start": "2026-11-01", "end": "2026-11-30"}
MS = 1794000000000                                                                    # 2026-11-06


def _people():
    users = [{"id": 100 + i, "created_at": 0, "email": "a@example.org", "phone": "5125550100" if i < 3 else ""}
             for i in range(1, 11)]
    pays = [{"Client_Reference_ID": str(100 + i), "Time_of_Payment": MS, "Type": t}
            for i, t in ((1, "1 week"), (2, "Forever"), (3, "1 week"), (4, "1 week"), (4, "Forever"))]
    return users, pays


def test_a_share_of_payers_divides_by_payers_in_those_dates():
    from datetime import date
    users, pays = _people()
    got = A.count(_form(measure="share", share_of=[_f("paid")], filters=[_f("has_phone")], **PAID_NOV), users, pays, date(2026, 12, 30))
    assert "(2 of 4)" in got
    got = A.count(_form(measure="share", share_of=[_f("paid")], filters=[_f("plan", "forever")], **PAID_NOV), users, pays, date(2026, 12, 30))
    assert "(2 of 4)" in got
    got = A.count(_form(measure="share", share_of=[_f("has_phone")], filters=[_f("paid")], **PAID_NOV), users, pays, date(2026, 12, 30))
    assert "(2 of 2)" in got
    got = A.count(_form(measure="share", filters=[_f("paid")], **PAID_NOV), users, pays, date(2026, 12, 30))
    assert "(4 of 10)" in got
    got = A.count(_form(filters=[_f("plan", "1 week", "only")]), users, pays, date(2026, 12, 30))
    assert got.startswith("*2* accounts")


@pytest.mark.parametrize("question,form", [
    ("how many people have just the 1 week plan", _form(filters=[_f("plan", "1 week")])),
    ("how many couples have only bought the 1 week plan", _form(filters=[_f("plan", "1 week")])),
    ("how many first time buyers in november", _form(**PAID_NOV)),
    ("how many users in dallas have a phone number", _form(filters=[_f("has_phone")])),
    ("how many users with a dog have a phone number", _form(filters=[_f("has_phone")])),
    ("how many users have both a phone number and", _form(filters=[_f("has_phone")])),
    ("how many couples paid in november", _form(date_field="signed_up", start="2026-11-01", end="2026-11-30")),
    ("how many users have a phone number", _form(filters=[_f("has_phone"), _f("has_budget")])),
    ("how many users have a phone number", _form(filters=[_f("has_phone", "no")])),
    ("how many users have phones and how many have budgets", _form(filters=[_f("has_phone"), _f("has_budget")])),
    ("how many people viewed the pricing page today", _form(source="mixpanel", event="pricing_page_viewed",
                                                            start="2026-12-30", end="2026-12-30")),
    ("how many pricing page views ever", _form(source="mixpanel", event="pricing_page_viewed")),
    ("how many clicked to pay this week", _form(source="mixpanel", event="clicked_to_pay_for_1_week", unique=True,
                                                start="2026-12-28", end="2026-12-30")),
])
def test_dropped_or_changed_words_get_no_number(question, form):
    assert A.cross_check(question, [form], [], TODAY)


@pytest.mark.parametrize("question,form", [
    ("how many people have just the 1 week plan", _form(filters=[_f("plan", "1 week", "only")])),
    ("how many paid 2026-12-01 to 2026-12-15", _form(date_field="paid", start="2026-12-01", end="2026-12-15")),
    ("how many first time buyers in november", _form(**dict(PAID_NOV, date_field="first_paid"))),
    ("how many clicked to pay for forever this week", _form(source="mixpanel", event="clicked_to_pay_for_lifetime_access",
                                                            unique=True, start="2026-12-28", end="2026-12-30")),
    ("how many people clicked the 4 week pay button yesterday",
     _form(source="mixpanel", event="clicked_to_pay_for_6_weeks", unique=True, start="2026-12-29", end="2026-12-29")),
    ("how many clicked to pay for 1 week this week",
     _form(source="mixpanel", event="clicked_to_pay_for_1_week", unique=True, start="2026-12-28", end="2026-12-30")),
    ("how many people viewed the pricing page today",
     _form(source="mixpanel", event="pricing_page_viewed", unique=True, start="2026-12-30", end="2026-12-30")),
    ("how many users have a phone number, in total", _form(filters=[_f("has_phone")])),
])
def test_right_forms_still_get_a_number(question, form):
    assert A.cross_check(question, [form], [], TODAY) == ""


def test_never_paid_cannot_be_dated_by_payment():
    assert "no payment date" in A.invalid(_form(filters=[_f("paid", "no")], **PAID_NOV))


def test_a_plain_mixpanel_question_end_to_end(monkeypatch):
    """Recorded form, fake HTTP session: routing, checks, the request sent and the reply."""
    from datetime import date
    monkeypatch.setattr(A, "utc_today", lambda: date(2026, 12, 31))       # the Eastern day is what counts
    monkeypatch.setattr(A, "eastern_today", lambda: TODAY)
    monkeypatch.setenv(M.USER_VAR, "u")
    monkeypatch.setenv(M.SECRET_VAR, "s")
    asked = []

    class Http:
        def get(self, url, params, **k):
            asked.append(params)
            data = (["pricing_page_viewed"] if url.endswith("events/names")
                    else {"data": {"values": {"pricing_page_viewed": {"2026-12-30": 41}}}})
            return type("R", (), {"status_code": 200, "json": lambda self: data})()

    class Stub:
        def read_form(self, *a):
            return {"asks": [_form(source="mixpanel", event="pricing_page_viewed", unique=True,
                                   start="2026-12-30", end="2026-12-30")]}, 0.0
    import ask_real_model as R
    bot = R.Bot(Stub(), [])
    bot.mixpanel = M.Client(Http())
    status = A.handle(bot, "how many people viewed the pricing page today", {"channel": "C1", "ts": "1.0"})
    assert status == "ask:answered" and "*41* unique users" in bot.said and "Eastern" in bot.said
    assert asked[-1]["from_date"] == "2026-12-30" and asked[-1]["type"] == "unique"


def test_contacts_codes_and_counts():
    text = ("user_id,Client_Reference_ID,email_count,note\n"
            "5125550100,5125550100,3,jo at gmail.com\n"
            "7,8,4,jo(at)gmail.com and 5125550100\n")
    out, dropped = reports.csv_without_contacts(text.encode())
    out = out.decode()
    assert not dropped and out.count("5125550100") == 2 and "gmail" not in out and "email_count" in out


def test_a_share_of_named_payers_gets_payers_as_its_base():
    a = _form(measure="share", filters=[_f("plan", "forever")], **PAID_NOV)
    q = "what percent of people who paid in november bought forever"
    A.name_the_payers(q, a)
    assert a["share_of"] == [_f("paid")] and A.cross_check(q, [a], [], TODAY) == ""
    b = _form(measure="share", share_of=[_f("has_phone")], filters=[_f("paid")], **PAID_NOV)
    A.name_the_payers("what proportion of people with a phone number paid in november", b)
    assert b["share_of"] == [_f("has_phone")]
    q = "total number of couples who opted in to sms between october 1 and november 15"
    c = _form(date_field="texts_consent", start="2026-10-01", end="2026-11-15", filters=[_f("texts_ok")])
    assert A.cross_check(q, [c], [], TODAY) == ""
