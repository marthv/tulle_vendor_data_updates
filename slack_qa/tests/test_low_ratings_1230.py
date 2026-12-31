"""Every low rating gets an alert and a draft (low_ratings.py): each step alone, then the whole path once.
Fake Slack, fake Xano, fake mail sender. Every rating, address and number here is made up."""
import os
import threading
from datetime import datetime, timedelta, timezone

import pytest
from fakes import FakeClaude, mention

import config
import detractor
import low_ratings
import rollup
from state import State

from test_detractor_reply_1229 import Sender, Slack as _Base

CH = "C0FEEDBACK"
NOW = datetime(2027, 1, 5, 15, 0, tzinfo=timezone.utc)              # a Tuesday
COUPLE = "made.up.couple@example.com"
NAMED = {"subject": "About the venue list", "kind": "venue_missing",
         "message": "Thank you for saying the barn venues were missing. Which venue or area did you have in mind?"}


def ms(minutes_ago):
    return int((NOW - timedelta(minutes=minutes_ago)).timestamp() * 1000)


def row(rid=7, score=2, minutes=30, comment="", uid=4242, done=None, posted=None, email=COUPLE, cohort="paid"):
    return {"id": rid, "user_id": uid, "user_email": email, "score": score, "comment": comment, "page": "Discovery",
            "cohort": cohort, "created_at": ms(minutes), "completed_at": done, "slack_posted_at": posted}


def xano_alert(minutes_ago, score=2, who=COUPLE, comment="_(no comment given)_"):
    ts = f"{(NOW - timedelta(minutes=minutes_ago)).timestamp():.6f}"
    w = f"<mailto:{who}|{who}>" if who else "anonymous"
    return {"ts": ts, "bot_id": "BHOOK", "subtype": "bot_message",
            "text": f":rotating_light: Rating {score}/5 - detractor | paid | {w} | Discovery\n{comment}"}


class Slack(_Base):
    """A channel that remembers what was posted, so a read-back sees it."""

    def __init__(self, *alerts):
        super().__init__()
        self._replies, self.channel, self.n = {}, [], 0
        self.fail = []                     # one entry per post to spoil: "lost" (not posted) or "landed" (no answer)
        self.history_down = self.replies_down = False
        for a in alerts:
            self.add(a)

    def add(self, m):
        self.channel.append(m)
        self._replies[m["ts"]] = [m]

    def _call(self, method, http="GET", **params):
        if method == "chat.postMessage":
            how = self.fail.pop(0) if self.fail else None
            if how == "lost":
                return {"ok": False, "error": "request_failed"}
            self.n += 1
            ts = f"{NOW.timestamp() + self.n:.6f}"
            m = dict(params, ts=ts, bot_id="BSELF", user="UBOT")
            self.posts.append(params)
            if params.get("thread_ts"):
                self._replies.setdefault(params["thread_ts"], []).append(m)
            else:
                self.add(m)
            return {"ok": False, "error": "request_failed"} if how == "landed" else {"ok": True, "ts": ts}
        if method == "conversations.history":
            if self.history_down:
                return {"ok": False, "error": "ratelimited"}
            return {"ok": True, "messages": list(reversed(self.channel))}
        if method == "conversations.replies" and self.replies_down:
            return {"ok": False, "error": "ratelimited"}
        return super()._call(method, http, **params)

    def alerts(self):
        return [p for p in self.posts if not p.get("thread_ts") and "Low rating " in p["text"]]


class Claude(FakeClaude):
    def __init__(self, draft=None, boom=False):
        super().__init__()
        self.draft, self.boom, self.asked = draft or NAMED, boom, []

    def draft_reply(self, system, user, schema):
        self.asked.append((system, user))
        if self.boom:
            raise RuntimeError("model down")
        return dict(self.draft), 0.001


class Xano:
    enabled = True

    def __init__(self, *rows):
        self.rows, self.down = list(rows), False

    def get(self, path, params=None):
        if self.down:
            raise RuntimeError("HTTP 500")
        if path == "/table/77/content":
            return {"items": self.rows, "nextPage": None}
        if path == "/table/1/content":
            ids = sorted({r["user_id"] for r in self.rows if r["user_id"]})
            return {"items": [{"id": i, "name": "pat lee"} for i in ids], "pageTotal": 1}
        raise AssertionError(path)


class Bot:
    def __init__(self, slack, xano, claude=None):
        self.slack, self.xano, self.claude, self.state = slack, xano, claude or Claude(), State()


@pytest.fixture(autouse=True)
def switches(monkeypatch, tmp_path):
    # config.state_dir() probes the folder with one shared file: two threads can lose the race and fall back to /data
    monkeypatch.setattr(config, "state_dir", lambda: tmp_path)
    for k, v in {"DETRACTOR_REPLY": "1", "DETRACTOR_AUTO": "1", "DETRACTOR_AUTO_SINCE": "2027-01-01",
                 "DETRACTOR_REPLY_SEND": "live", "DETRACTOR_REPLY_TEST_TO": "our.test@tulletogether.com",
                 "REPLY_APPROVERS": "UDES,UKATE", "FEEDBACK_CHANNEL": CH}.items():
        monkeypatch.setenv(k, v)
    for k in ("DETRACTOR_AUTO_GRACE_MIN", "DETRACTOR_AUTO_DAILY_CAP", "RAILWAY_ENVIRONMENT_NAME", "RAILWAY_ENVIRONMENT"):
        monkeypatch.delenv(k, raising=False)


def setup(rows, *alerts, claude=None):
    s = Slack(*alerts)
    return Bot(s, Xano(*rows), claude)


def run(bot, at=NOW):
    return low_ratings.run(bot, at)


def cards(bot):
    return bot.slack.cards()


def tap(bot, action, rid=7, version=1, sender=None, card=0, user="UDES"):
    c = cards(bot)[card]
    r = detractor.Replies(bot.slack, claude=bot.claude, xano=bot.xano, sender=sender)
    return r.click(action, f"{rid}|{version}", user, CH, "1.1", c["thread_ts"])


# --- alerts -------------------------------------------------------------------------------------------------------
def test_page_closed_waits_the_grace_then_one_alert_and_one_draft():
    bot = setup([row(minutes=10)])
    run(bot)
    assert bot.slack.posts == []
    run(bot, NOW + timedelta(minutes=6))
    run(bot, NOW + timedelta(minutes=11))
    (a,), (c,) = bot.slack.alerts(), cards(bot)
    assert a["text"] == ":rotating_light: Low rating 2/5 | rating #7 | paid | Discovery\n_(no comment left)_"
    assert c["thread_ts"] == bot.slack.channel[0]["ts"] and len(bot.slack.posts) == 2
    assert COUPLE not in bot.slack.everything() and not bot.claude.asked            # no words: no model call
    assert "What were you looking for, and where did we fall short?" in c["blocks"][1]["text"]["text"]
    assert not detractor.ALERT.match(a["text"])


def test_completed_low_star_is_drafted_under_xanos_alert_without_a_second_alert():
    al = xano_alert(29, comment="> the barn venues were missing")
    bot = setup([row(comment="the barn venues were missing", done=ms(29), posted=ms(29))], al)
    run(bot)
    run(bot)
    assert bot.slack.alerts() == [] and len(cards(bot)) == 1 and cards(bot)[0]["thread_ts"] == al["ts"]
    assert "Which venue or area did you have in mind?" in cards(bot)[0]["blocks"][1]["text"]["text"]
    assert "ask our team" not in bot.slack.everything() and "ask our team" not in bot.claude.asked[0][0]


def test_completed_late_points_at_the_one_draft():
    bot = setup([row()])
    run(bot)
    assert len(cards(bot)) == 1
    late = xano_alert(-5, comment="> found nothing near me")
    bot.slack.add(late)
    bot.xano.rows[0].update(comment="found nothing near me", completed_at=ms(-5), slack_posted_at=ms(-5))
    run(bot, NOW + timedelta(minutes=10))
    run(bot, NOW + timedelta(minutes=15))
    notes = [p for p in bot.slack.posts if p.get("thread_ts") == late["ts"]]
    assert len(notes) == 1 and "one draft" in notes[0]["text"] and "comment since" in notes[0]["text"]
    assert len(cards(bot)) == 1 and len(bot.slack.alerts()) == 1
    r = detractor.Replies(bot.slack, claude=bot.claude, xano=bot.xano)          # asked for in the later thread
    assert r.request(CH, late["ts"]) == "detractor:elsewhere" and len(cards(bot)) == 1


def test_asking_under_the_bots_own_alert_gives_the_same_draft():
    bot = setup([row()])
    run(bot)
    thread = cards(bot)[0]["thread_ts"]
    r = detractor.Replies(bot.slack, claude=bot.claude, xano=bot.xano)
    assert r.request(CH, thread) == "detractor:reposted"
    assert tap(bot, "tb_dr_reject") == "detractor:rejected"
    assert r.request(CH, thread) == "detractor:drafted"                          # after a reject, a new one on request


@pytest.mark.parametrize("bad", [row(score=5), row(score=4), row(minutes=60 * 24 * 9)])
def test_high_stars_and_old_ratings_get_nothing(bad):
    bot = setup([bad])
    run(bot)
    assert bot.slack.posts == []


@pytest.mark.parametrize("since", ["", "soon", "2027-01-05T14:45:00Z"])
def test_start_date(monkeypatch, since):
    monkeypatch.setenv("DETRACTOR_AUTO_SINCE", since)
    bot = setup([row(minutes=30)])
    run(bot)
    assert bot.slack.posts == []


def test_team_account_gets_nothing_live():
    bot = setup([row(email="someone@tulletogether.com")])
    run(bot)
    assert bot.slack.posts == []


def test_anonymous_gets_an_alert_and_no_draft():
    bot = setup([row(uid=0, email="")])
    run(bot)
    run(bot)
    assert len(bot.slack.alerts()) == 1 and cards(bot) == [] and "nobody to send" in bot.slack.alerts()[0]["text"]


def test_alert_and_draft_hold_no_contact_details():
    words = "call me on 555-867-5309 or mail jo.made.up@example.org <!channel>"
    bot = setup([row(comment=words, done=ms(30))], claude=Claude(dict(NAMED, kind="other", message="Thank you, call noted. What did you mean?")))
    run(bot)
    seen, prompt = bot.slack.everything(), bot.claude.asked[0][1]
    for private in ("5309", "jo.made.up"):
        assert private not in seen and private not in prompt
    assert "<!channel>" not in seen and "&lt;!channel&gt;" in bot.slack.alerts()[0]["text"]


def test_a_draft_with_a_phone_number_is_refused():
    bot = setup([row(comment="barn venues missing", done=ms(30))],
                claude=Claude(dict(NAMED, message="Thank you about the barn venues. Call 555-867-5309. Which venue or area did you have in mind?")))
    run(bot)
    assert cards(bot) == [] and "5309" not in bot.slack.everything()


@pytest.mark.parametrize("junk", ["", "nnnnnnnnnnnn", "aaa aaa", "!!!", "asdf"])
def test_meaningless_words_ask_what_they_were_looking_for(junk):
    bot = setup([row(comment=junk, done=ms(30))])
    run(bot)
    assert not bot.claude.asked and "What were you looking for" in cards(bot)[0]["blocks"][1]["text"]["text"]


def test_a_promise_in_typed_wording_is_shown_on_the_card():
    bot = setup([row()])
    run(bot)
    thread = cards(bot)[0]["thread_ts"]
    assert tap(bot, "tb_dr_change") == "detractor:change-asked"
    r = detractor.Replies(bot.slack, claude=bot.claude, xano=bot.xano)
    r.change_text(r.store.get("7"), "Hi,\n\nThank you for the rating and for your time today. I will look into the venue list this week.\n\nDes\nTulle Together")
    assert r.store.get("7")["thread"] == thread
    lines = [b["elements"][0]["text"] for b in cards(bot)[1]["blocks"] if b["type"] == "context"]
    assert "Promised: I will look into the venue list this week." in lines


# --- once only ----------------------------------------------------------------------------------------------------
def test_two_pollers_at_once():
    bot = setup([row()])
    threads = [threading.Thread(target=run, args=(bot,)) for _ in range(2)]
    [t.start() for t in threads]
    [t.join() for t in threads]
    assert len(bot.slack.alerts()) == 1 and len(cards(bot)) == 1


def test_a_lock_left_by_another_process_blocks_and_then_expires(tmp_path):
    bot = setup([row()])
    p = tmp_path / "low_ratings.lock"
    p.write_text("")
    assert run(bot) == "low_ratings:busy" and bot.slack.posts == []
    os.utime(p, (1, 1))
    run(bot)
    assert len(cards(bot)) == 1


def test_person_asks_before_the_bot_gets_there():
    al = xano_alert(29)
    bot = setup([row(done=ms(29), posted=ms(29))], al)
    detractor.Replies(bot.slack, claude=bot.claude, xano=bot.xano).request(CH, al["ts"])
    run(bot)
    assert len(cards(bot)) == 1


def test_one_email_across_restart_change_and_double_tap():
    bot = setup([row()])
    run(bot)
    sender = Sender()
    bot2 = Bot(bot.slack, bot.xano)                                # restart between draft and send
    run(bot2)
    assert len(cards(bot)) == 1
    tap(bot, "tb_dr_change")
    r = detractor.Replies(bot.slack, claude=bot.claude, xano=bot.xano)
    r.change_text(r.store.get("7"), "Hi,\n\nThank you for the rating. Which venue were you hoping to find when you looked?\n\nDes\nTulle Together")
    assert tap(bot, "tb_dr_approve", sender=sender) == "detractor:old-version" and sender.sent == []
    assert tap(bot, "tb_dr_approve", version=2, sender=sender, card=1) == "detractor:sent"
    tap(bot, "tb_dr_approve", version=2, sender=sender, card=1)
    tap(bot, "tb_dr_approve", version=2, sender=Sender(), card=1)
    run(bot)
    assert len(sender.sent) == 1 and "hoping to find" in sender.sent[0]["body"] and len(cards(bot)) == 2
    assert r.request(CH, cards(bot)[0]["thread_ts"]) == "detractor:already-done"


def test_reject_is_final_for_the_bot():
    bot = setup([row()])
    run(bot)
    tap(bot, "tb_dr_reject")
    run(bot)
    sender = Sender()
    assert tap(bot, "tb_dr_approve", sender=sender) == "detractor:rejected-already" and sender.sent == []
    assert len(cards(bot)) == 1


def test_a_test_draft_never_reaches_a_couple_after_the_switch(monkeypatch):
    monkeypatch.setenv("DETRACTOR_REPLY_SEND", "test")
    bot = setup([row()])
    run(bot)
    monkeypatch.setenv("DETRACTOR_REPLY_SEND", "live")
    run(bot)
    sender = Sender()
    assert tap(bot, "tb_dr_approve", sender=sender) == "detractor:wrong-mode" and sender.sent == []
    assert len(cards(bot)) == 1


def test_sending_off_alerts_now_and_drafts_once_a_mode_is_set(monkeypatch):
    monkeypatch.setenv("DETRACTOR_REPLY_SEND", "")
    bot = setup([row()])
    run(bot)
    assert len(bot.slack.alerts()) == 1 and cards(bot) == []
    monkeypatch.setenv("DETRACTOR_REPLY_SEND", "test")
    run(bot)
    assert len(bot.slack.alerts()) == 1 and len(cards(bot)) == 1


# --- failures -----------------------------------------------------------------------------------------------------
def test_xano_or_channel_read_failing_posts_nothing():
    bot = setup([row()])
    bot.xano.down = True
    assert run(bot) == "low_ratings:read-failed"
    bot.xano.down, bot.slack.history_down = False, True
    assert run(bot) == "low_ratings:history-failed" and bot.slack.posts == []


@pytest.mark.parametrize("fails", [["lost"], ["landed"], [None, "lost"], [None, "landed"]])
def test_slack_post_failing_halfway_never_duplicates(fails):
    bot = setup([row()])
    bot.slack.fail = list(fails)
    run(bot)
    run(bot, NOW + timedelta(minutes=5))
    run(bot, NOW + timedelta(minutes=10))
    assert len(bot.slack.alerts()) == 1 and len(cards(bot)) == 1


def test_thread_read_failing_posts_no_card():
    bot = setup([row()])
    bot.slack.replies_down = True
    run(bot)
    assert cards(bot) == []
    bot.slack.replies_down = False
    run(bot)
    assert len(cards(bot)) == 1 and len(bot.slack.alerts()) == 1


def test_model_failing_says_so_once_after_three_tries():
    bot = setup([row(comment="barn venues missing", done=ms(30))], claude=Claude(boom=True))
    for i in range(5):
        run(bot, NOW + timedelta(minutes=5 * i))
    said = [p["text"] for p in bot.slack.posts if p.get("thread_ts")]
    assert len(said) == 1 and "couldn't write a draft" in said[0] and len(bot.claude.asked) == 3


def test_daily_cap_says_how_many_are_waiting_once(monkeypatch):
    monkeypatch.setenv("DETRACTOR_AUTO_DAILY_CAP", "2")
    bot = setup([row(rid=i, uid=100 + i, email=f"c{i}@example.com", minutes=60 - i) for i in range(1, 6)])
    run(bot)
    run(bot, NOW + timedelta(minutes=5))
    lines = [p["text"] for p in bot.slack.posts if "limit of 2" in p["text"]]
    assert len(cards(bot)) == 2 and len(lines) == 1 and "3 more waiting" in lines[0]
    run(bot, NOW + timedelta(days=1))
    assert len(cards(bot)) == 4 and len(bot.slack.alerts()) == 4


def test_no_volume_on_railway_does_nothing(monkeypatch):
    monkeypatch.setenv("RAILWAY_ENVIRONMENT", "production")
    monkeypatch.delenv("RAILWAY_VOLUME_MOUNT_PATH", raising=False)
    bot = setup([row()])
    assert run(bot) == "low_ratings:no-volume" and bot.slack.posts == []


# --- switch and daily line ----------------------------------------------------------------------------------------
@pytest.mark.parametrize("name", ["DETRACTOR_AUTO", "DETRACTOR_REPLY"])
def test_switch_off_is_today(monkeypatch, name):
    monkeypatch.delenv(name, raising=False)
    bot = setup([row()])
    assert run(bot) == "low_ratings:off" and bot.slack.posts == []


def test_waiting_line_after_one_working_day():
    bot = setup([row()])
    run(bot)
    drafted = datetime.fromisoformat(detractor.ReplyStore().get("7")["history"][0]["at"])
    friday = drafted + timedelta(days=(4 - drafted.weekday()) % 7)
    store = detractor.ReplyStore()
    store.update("7", lambda r: (dict(r, history=[{"action": "drafted", "at": friday.isoformat()}]), None))
    assert low_ratings.waiting_line(friday + timedelta(days=2, hours=23)) == ""        # over the weekend
    line = low_ratings.waiting_line(friday + timedelta(days=3, hours=1))
    assert "waiting more than one working day: 1" in line and "#7>" in line
    tap(bot, "tb_dr_reject")
    assert low_ratings.waiting_line(friday + timedelta(days=3, hours=1)) == ""


def test_rollup_carries_the_line(monkeypatch):
    monkeypatch.setenv("ROLLUP_ENABLED", "1")
    monkeypatch.setattr(rollup, "build", lambda *a, **k: ("", 0))
    monkeypatch.setattr(low_ratings, "waiting_line", lambda *a, **k: "2 waiting")
    s = Slack()
    assert rollup.run(s, None, State()) == "rollup:0:ok" and "2 waiting" in s.posts[0]["text"]
    monkeypatch.delenv("DETRACTOR_AUTO")
    s = Slack()
    assert rollup.run(s, None, State()) == "rollup:0:quiet" and s.posts == []


# --- the whole path, once -----------------------------------------------------------------------------------------
def test_whole_path_through_the_scheduler_and_the_bot(monkeypatch):
    from fakes import FakeKnowledge
    from bot import Bot as RealBot
    from interactions import Interactions
    from scheduler import Scheduler
    from state import RateLimiter
    monkeypatch.setenv("DEDUPE_SCHEDULED_SCAN", "0")
    s, xano, claude = Slack(), Xano(row(minutes=30), row(rid=8, score=5, uid=9)), Claude()
    bot = RealBot(slack=s, claude=claude, state=State(), limiter=RateLimiter(), know=FakeKnowledge(), xano=xano)
    assert any(o.startswith("low_ratings:alerts=1,drafts=1") for o in Scheduler(bot, clock=lambda: NOW).tick())
    thread = s.cards()[0]["thread_ts"]
    ask = mention("draft a reply", channel=CH, thread_ts=thread)
    assert bot.handle(ask) == "detractor:reposted"
    assert len(s.cards()) == 2                                        # the same draft, asked for again
    sender = Sender()
    press = Interactions(s, store=bot.store)
    press.detractor._claude, press.detractor._xano, press.detractor.sender = claude, xano, sender
    assert press.detractor.click("tb_dr_approve", "7|1", "UKATE", CH, "1.1", thread) == "detractor:sent"
    assert [x["mode"] for x in sender.sent] == ["live"] and sender.sent[0]["rating_id"] == 7
    Scheduler(bot, clock=lambda: NOW + timedelta(minutes=5)).tick()
    assert len(s.alerts()) == 1 and len(s.cards()) == 2


# --- the fix round after CHECK_low_ratings_1230.md ---------------------------------------------------------------
def body(card):
    return next(b["text"]["text"] for b in card["blocks"] if b["type"] == "section")


@pytest.mark.parametrize("words,about", [("Too expensive", "the price"), ("Overpriced!", "the price"),
                                         ("Very pricey", "the price"), ("I want a refund", "your payment")])
def test_fix1_a_short_price_complaint_gets_a_draft(words, about):
    bot = setup([row(comment=words, done=ms(30))])
    run(bot)
    (c,) = cards(bot)
    assert about in body(c) and not detractor.VERDICT.search(body(c)) and not detractor.DISCOUNT.search(body(c))


def test_fix1_keyboard_mashing_is_no_words():
    bot = setup([row(comment="asdkjfhaskdjfh", done=ms(30))])
    run(bot)
    assert not bot.claude.asked and "What were you looking for" in body(cards(bot)[0])
    for real in ("strengths", "salads", "Alaska venues", "no venues"):
        assert not detractor.no_meaning(real), real


def late_comment(bot, words="the barn venues were missing"):
    bot.xano.rows[0].update(comment=words, completed_at=ms(-5))


def test_fix2_the_tick_rewrites_the_same_card_and_shows_the_comment():
    bot = setup([row()])
    run(bot)
    late_comment(bot)
    run(bot, NOW + timedelta(minutes=10))
    run(bot, NOW + timedelta(minutes=15))
    assert len(cards(bot)) == 1 and len(bot.slack.updates) == 1
    shown = str(bot.slack.updates[0]["blocks"])
    assert "after the first draft: the barn venues were missing" in shown and "Which venue or area" in shown


def test_fix2_approve_never_sends_a_draft_older_than_the_comment():
    bot = setup([row()])
    run(bot)
    late_comment(bot)
    sender = Sender()
    assert tap(bot, "tb_dr_approve", sender=sender) == "detractor:redrafted" and sender.sent == []
    assert tap(bot, "tb_dr_approve", sender=sender) == "detractor:old-version" and sender.sent == []
    assert tap(bot, "tb_dr_approve", version=2, sender=sender) == "detractor:sent"
    assert len(sender.sent) == 1 and "Which venue or area" in sender.sent[0]["body"] and len(cards(bot)) == 1


def test_fix2_approve_is_held_when_the_redraft_fails():
    bot = setup([row()], claude=Claude(boom=True))
    run(bot)
    late_comment(bot)
    sender = Sender()
    assert tap(bot, "tb_dr_approve", sender=sender) == "detractor:held" and sender.sent == []
    assert "Send to couple is held" in bot.slack.whispers[-1]["text"]
    assert "the barn venues were missing" in str(bot.slack.updates[-1]["blocks"])
    bot.xano.down = True
    assert tap(bot, "tb_dr_approve", sender=sender) == "detractor:comment-unchecked" and sender.sent == []


@pytest.mark.parametrize("who", ["anonymous", "sending off"])
def test_fix3_the_pointer_claims_no_draft_when_there_is_none(monkeypatch, who):
    if who == "sending off":
        monkeypatch.setenv("DETRACTOR_REPLY_SEND", "")
    extra = {"uid": 0, "email": ""} if who == "anonymous" else {}
    bot = setup([row(**extra)])
    run(bot)
    late = xano_alert(-5, who="" if extra else COUPLE)
    bot.slack.add(late)
    bot.xano.rows[0].update(completed_at=ms(-5), slack_posted_at=ms(-5))
    run(bot, NOW + timedelta(minutes=10))
    (note,) = [p for p in bot.slack.posts if p.get("thread_ts") == late["ts"]]
    assert "draft" not in note["text"] and "alert I posted earlier" in note["text"]


def test_fix4_a_model_outage_does_not_drop_the_draft_for_good():
    claude = Claude(boom=True)
    bot = setup([row(comment="barn venues missing", done=ms(30))], claude=claude)
    for m in range(0, 120, 5):
        run(bot, NOW + timedelta(minutes=m))
    said = [p["text"] for p in bot.slack.posts if p.get("thread_ts")]
    assert len(said) == 1 and "keep trying" in said[0] and len(claude.asked) <= 6
    claude.boom = False
    for m in range(120, 600, 5):
        run(bot, NOW + timedelta(minutes=m))
    assert len(cards(bot)) == 1


@pytest.mark.parametrize("number", ["212 - 555 - 0142", "212/555/0142", "212_555_0142", "212\u2013555\u20130142", "5550142",
                                    "555 1234", "tel2125550142"])
def test_fix5_phone_formats(number):
    hidden = detractor.hide_contacts(f"call {number} please")
    assert "0142" not in hidden and "1234" not in hidden, hidden
    for plain in ("2026 2027 pricing", "a budget of $1500000", "150 guests on 12/30/2026"):
        assert not detractor.PHONE.search(plain), plain


def test_fix5_no_phone_in_the_card_title():
    bot = setup([dict(row(), page="Venue 212 - 555 - 0142")])
    run(bot)
    assert "0142" not in bot.slack.everything()


def test_fix6_anonymous_ratings_do_not_use_up_the_limit(monkeypatch):
    monkeypatch.setenv("DETRACTOR_AUTO_DAILY_CAP", "2")
    bot = setup([row(rid=i, uid=0, email="", minutes=90 - i) for i in range(1, 6)] + [row(rid=9, minutes=30)])
    run(bot)
    assert len(cards(bot)) == 1


def test_fix7_no_count_of_free_views_in_a_draft():
    bot = setup([row(comment="did not expect paying", done=ms(30), cohort="free_engaged")],
                claude=Claude({"subject": "About paying", "kind": "cost", "message": "Thank you, you did not expect paying. "
                               "What were you hoping to see before paying?"}))
    run(bot)
    assert "three pricing PDFs" not in bot.claude.asked[0][0] and len(cards(bot)) == 1


def test_fault7_the_closed_one_of_two_anonymous_ratings_still_gets_an_alert():
    al = xano_alert(1, who="")
    bot = setup([row(rid=7, uid=0, email="", minutes=40), row(rid=8, uid=0, email="", minutes=30, done=ms(1))], al)
    run(bot)                                                  # posted, not yet stamped: 7 takes it for now
    bot.xano.rows[1]["slack_posted_at"] = ms(1)
    run(bot, NOW + timedelta(minutes=5))
    (a,) = bot.slack.alerts()
    assert "rating #7" in a["text"]
