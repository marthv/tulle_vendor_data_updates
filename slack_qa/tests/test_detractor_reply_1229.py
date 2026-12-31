"""Replies to low ratings (spec 2026-12-29): each step alone with a fake Slack and a fake mail sender; the whole path
once at the end. No network. Addresses and words here are made up."""
import json
import threading

import pytest
from fakes import FakeClaude, FakeKnowledge, FakeSlack, mention, msg

import config
import detractor
from bot import Bot
from interactions import Interactions
from state import RateLimiter, State

FEEDBACK, ROOT_TS = "C0FEEDBACK", "1798560000.000100"
COUPLE, TEST_TO = "couple.person@example.com", "our.test@example.com"
ASK = ("can you draft an email response that we should send to this user and let me approve the draft so you can send "
       "to them from our gmail account? Include subject line and body")
CLOSING = "What were you looking for, and where did we fall short?"
GOOD = {"subject": "What were you looking for?", "kind": "no_words", "message": "Thank you for the rating. " + CLOSING}
GOOD_BODY = "Hi,\n\n" + GOOD["message"] + "\n\nDes\nTulle Together"
SECOND = {"subject": "About your venue search",
          "body": "Hi there,\n\nThanks for rating us. Which venue were you looking for?\n\nJust reply here.\n\nDes\nTulle Together"}


def alert(score=2, kind="detractor", comment="> nnnnnnnnnnnn"):
    return (f":rotating_light: Rating {score}/5 - {kind} | paid | <mailto:{COUPLE}|{COUPLE}> | Discovery\n{comment}")


class Slack(FakeSlack):
    def __init__(self, root=None):
        root = root or {"ts": ROOT_TS, "bot_id": "BHOOK", "subtype": "bot_message", "text": alert()}
        super().__init__(replies={ROOT_TS: [root]})
        self.updates, self.whispers = [], []

    def _call(self, method, http="GET", **params):
        if method == "chat.update":
            self.updates.append(params)
            return {"ok": True}
        if method == "chat.postEphemeral":
            self.whispers.append(params)
            return {"ok": True}
        return super()._call(method, http, **params)

    def cards(self):
        return [p for p in self.posts if "blocks" in p]

    def everything(self):
        return json.dumps([self.posts, self.updates, self.whispers])


class Claude(FakeClaude):
    def __init__(self, *drafts):
        super().__init__()
        self.drafts, self.asked = list(drafts) or [GOOD], []

    def draft_reply(self, system, user, schema):
        self.asked.append(user)
        return dict(self.drafts.pop(0) if len(self.drafts) > 1 else self.drafts[0]), 0.001


class Xano:
    enabled = True

    def __init__(self, score=2, comment="nnnnnnnnnnnn", uid=4242, first=""):
        self.first = first
        self.row = {"id": 7, "user_id": uid, "user_email": COUPLE, "score": score, "comment": comment, "page": "Discovery",
                    "cohort": "paid", "slack_posted_at": int(float(ROOT_TS) * 1000) + 900, "created_at": 0}

    def get(self, path, params=None):
        if path == "/table/77/content":
            return {"items": [self.row], "nextPage": None}
        if path == "/table/1/content":                               # pages in id order; only the name may come out
            return {"items": [{"id": self.row["user_id"], "name": self.first and self.first + " lee", "email": COUPLE}],
                    "pageTotal": 1}
        raise AssertionError(path)


class Sender:
    def lookup(self, rating_id):
        return {"outcome": "checked", "contact_status": 404}

    def __init__(self, outcome="sent", boom=None, gate=None):
        self.sent, self.outcome, self.boom, self.gate = [], outcome, boom, gate

    def configured(self):
        return True

    def send(self, rating_id, subject, body, mode, test_to):
        self.sent.append({"rating_id": rating_id, "subject": subject, "body": body, "mode": mode, "test_to": test_to})
        if self.gate:
            self.gate.wait(2)
        if self.boom:
            raise self.boom
        return self.outcome, "fake"


@pytest.fixture(autouse=True)
def switches(monkeypatch):
    for k, v in {"DETRACTOR_REPLY": "1", "DETRACTOR_REPLY_SEND": "live", "DETRACTOR_REPLY_TEST_TO": TEST_TO,
                 "REPLY_APPROVERS": "UDES,UKATE", "FEEDBACK_CHANNEL": FEEDBACK}.items():
        monkeypatch.setenv(k, v)


def replies(slack, claude=None, xano=None, sender=None):
    return detractor.Replies(slack, claude=claude or Claude(), xano=xano or Xano(), sender=sender or Sender())


def drafted(sender=None, claude=None, xano=None):
    """A rating with a draft already on the card, so a button can be tested alone."""
    s = Slack()
    r = replies(s, claude, xano, sender)
    assert r.request(FEEDBACK, ROOT_TS) == "detractor:drafted"
    return s, r


def tap(r, action, user="UDES", version=1):
    return r.click(action, f"7|{version}", user, FEEDBACK, "1798560001.1", ROOT_TS)


def thread_msg(r, text, user="UDES", **extra):
    ev = msg(text, user=user, channel=FEEDBACK, thread_ts=ROOT_TS, **extra)["event"]
    return r.on_message(ev, "UBOT")


# --- the draft ----------------------------------------------------------------------------------------------------
def test_draft_has_subject_body_four_buttons_and_no_address():
    s, r = drafted()
    card = s.cards()[0]
    text = card["blocks"][1]["text"]
    assert text["type"] == "plain_text" and text["text"] == f"Subject: {GOOD['subject']}\n\n{GOOD_BODY}"
    assert [e["action_id"] for e in card["blocks"][-1]["elements"]] == ["tb_dr_couple", "tb_dr_test", "tb_dr_change", "tb_dr_reject"]
    assert card["thread_ts"] == ROOT_TS
    assert COUPLE not in s.everything()
    assert "@" not in s.everything().replace("hello@", "")            # our own hello@ is named; nobody else's address
    assert r.sender.sent == [] and "(they left no words)" in r.claude.asked[0] and "nnnn" not in r.claude.asked[0]


@pytest.mark.parametrize("comment,words", [("", False), ("nnnnnnnnnnnn", False), ("asdf", False), ("!!!", False),
                                           ("no venues near me", True), ("Too few prices", True)])
def test_nonsense_counts_as_no_words(comment, words):
    assert detractor.has_words(comment) is words


@pytest.mark.parametrize("root", [
    {"ts": ROOT_TS, "bot_id": "BHOOK", "text": alert(5, "promoter", "_(did not share)_")},   # 5 stars
    {"ts": ROOT_TS, "bot_id": "BHOOK", "text": ":door: *Paywall walk-away:* too dear"},        # not a rating
    {"ts": ROOT_TS, "user": "UKATE", "text": alert()},                                         # a person typed it
])
def test_no_draft_outside_a_detractor_alert(root):
    s = Slack(root)
    r = replies(s)
    assert r.request(FEEDBACK, ROOT_TS) is None and s.posts == [] and r.claude.asked == []


def test_team_account_gets_no_draft_except_in_test_mode(monkeypatch):
    s = Slack()
    r = replies(s, xano=Xano(uid=118))
    assert r.request(FEEDBACK, ROOT_TS) == "detractor:internal" and not s.cards()
    monkeypatch.setenv("DETRACTOR_REPLY_SEND", "test")
    assert r.request(FEEDBACK, ROOT_TS) == "detractor:drafted"


@pytest.mark.parametrize("bad", ["Hi there,\n\nAt Tulle that's a great price.\n\nDes, Tulle Together",
                                 "Hi there,\n\nSorry! Here's 20% off.\n\nDes, Tulle Together",
                                 "Hi there,\n\nWrite to a.b@example.com.\n\nDes, Tulle Together"])
def test_a_bad_draft_is_refused_and_redrafted(bad):
    claude = Claude({"subject": "Hello", "kind": "no_words", "message": bad.split("\n\n")[1] + " " + CLOSING}, GOOD)
    s, r = drafted(claude=claude)
    assert len(claude.asked) == 2 and "refused because" in claude.asked[1]
    assert len(s.cards()) == 1 and GOOD_BODY in s.cards()[0]["blocks"][1]["text"]["text"]
    assert "great price" not in s.everything() and "20%" not in s.everything() and "a.b@" not in s.everything()


def test_three_bad_drafts_post_nothing_to_approve():
    claude = Claude({"subject": "Hello", "kind": "no_words", "message": "Here's 20% off. " + CLOSING})
    s = Slack()
    r = replies(s, claude)
    assert r.request(FEEDBACK, ROOT_TS) == "detractor:no-draft"
    assert len(claude.asked) == 3 and not s.cards()


def test_ordinary_prose_with_at_is_shown_exactly():
    said = "Tell us what you were looking at yesterday. Thanks. " + CLOSING
    words = {"subject": "Your search", "body": "Hi,\n\n" + said + "\n\nDes, Tulle Together"}
    s, r = drafted(claude=Claude({"subject": "Your search", "kind": "no_words", "message": said}))
    shown = detractor.layout(words["body"])
    assert shown.split() == words["body"].replace("Des,", "Des").split()
    assert shown in s.cards()[0]["blocks"][1]["text"]["text"]
    assert tap(r, detractor.ACT_APPROVE) == "detractor:sent" and r.sender.sent[0]["body"] == shown


# --- Approve ------------------------------------------------------------------------------------------------------
def test_approve_sends_once_the_words_on_the_card_and_says_who():
    s, r = drafted()
    assert tap(r, detractor.ACT_APPROVE) == "detractor:sent"
    assert r.sender.sent == [{"rating_id": 7, "subject": GOOD["subject"], "body": GOOD_BODY, "mode": "live", "test_to": ""}]
    assert "Approved by Kate" in s.posts[-1]["text"] and "UTC" in s.posts[-1]["text"] and s.updates
    rec = r.store.get("7")
    assert rec["status"] == "sent" and rec["outcome"] == "approved" and rec["by"] == "UDES" and rec["final"]["body"] == GOOD_BODY
    assert COUPLE not in s.everything() and COUPLE not in r.store.path.read_text()


def test_double_tap_retry_and_new_process_send_one():
    gate = threading.Event()
    sender = Sender(gate=gate)
    s, r = drafted(sender=sender)
    threads = [threading.Thread(target=tap, args=(r, detractor.ACT_APPROVE, u)) for u in ("UDES", "UKATE")]
    [t.start() for t in threads]
    gate.set()
    [t.join(5) for t in threads]
    tap(r, detractor.ACT_APPROVE)                                             # a retry
    again = replies(s, sender=sender)                                         # a restart
    assert tap(again, detractor.ACT_APPROVE) == "detractor:already-done"
    assert len(sender.sent) == 1
    assert again.request(FEEDBACK, ROOT_TS) == "detractor:already-done" and len(sender.sent) == 1


def test_restart_in_the_middle_of_a_send_sends_one():
    s, r = drafted(sender=Sender(boom=SystemExit()))
    with pytest.raises(SystemExit):
        tap(r, detractor.ACT_APPROVE)
    assert r.store.get("7")["status"] == "sending"
    sender = Sender()
    after = replies(s, sender=sender)
    assert tap(after, detractor.ACT_APPROVE) == "detractor:already-done" and sender.sent == []
    assert "don't know whether" in s.whispers[-1]["text"]


def test_the_claim_alone_stops_a_second_send():
    s, r = drafted()
    assert r.store.claim("7", "live")
    assert tap(r, detractor.ACT_APPROVE) == "detractor:already-claimed" and r.sender.sent == []


def test_refused_can_be_tried_again_and_unknown_cannot():
    s, r = drafted(sender=Sender("refused"))
    assert tap(r, detractor.ACT_APPROVE) == "detractor:refused"
    r.sender.outcome = "unknown"
    assert tap(r, detractor.ACT_APPROVE) == "detractor:unknown"
    assert tap(r, detractor.ACT_APPROVE) == "detractor:already-done" and len(r.sender.sent) == 2


def test_non_approver_and_empty_list_cannot_approve_or_change(monkeypatch):
    s, r = drafted()
    assert tap(r, detractor.ACT_APPROVE, "UOTHER") == "detractor:not-approver"
    assert tap(r, detractor.ACT_CHANGE, "UOTHER") == "detractor:not-approver"
    monkeypatch.setenv("REPLY_APPROVERS", "")
    assert tap(r, detractor.ACT_APPROVE) == "detractor:not-approver" and r.sender.sent == []


def test_test_mode_goes_to_the_test_address_only_and_does_not_block_live(monkeypatch):
    monkeypatch.setenv("DETRACTOR_REPLY_SEND", "test")
    s, r = drafted()
    assert tap(r, detractor.ACT_APPROVE) == "detractor:sent" and tap(r, detractor.ACT_APPROVE) == "detractor:already-done"
    assert [(m["mode"], m["test_to"]) for m in r.sender.sent] == [("test", TEST_TO)] and "test address only" in s.posts[-1]["text"]
    monkeypatch.setenv("DETRACTOR_REPLY_SEND", "live")
    assert tap(r, detractor.ACT_APPROVE) == "detractor:wrong-mode" and len(r.sender.sent) == 1
    assert detractor.OLD_TEST_DRAFT in s.whispers[-1]["text"]
    assert r.request(FEEDBACK, ROOT_TS) == "detractor:drafted"                # "draft it again" really drafts again
    assert tap(r, detractor.ACT_APPROVE) == "detractor:old-version"
    assert tap(r, detractor.ACT_APPROVE, version=2) == "detractor:sent" and r.sender.sent[-1]["mode"] == "live"


def test_a_live_card_tapped_in_test_mode_goes_to_the_test_address_and_says_so(monkeypatch):
    s, r = drafted()
    monkeypatch.setenv("DETRACTOR_REPLY_SEND", "test")
    assert tap(r, detractor.ACT_APPROVE) == "detractor:sent" and r.sender.sent[-1]["test_to"] == TEST_TO
    assert "test address only" in s.posts[-1]["text"]


def test_an_unsent_test_card_is_refused_live_and_the_words_draft_it_again(monkeypatch):
    monkeypatch.setenv("DETRACTOR_REPLY_SEND", "test")
    s, r = drafted()
    monkeypatch.setenv("DETRACTOR_REPLY_SEND", "live")
    assert tap(r, detractor.ACT_APPROVE) == "detractor:wrong-mode" and r.sender.sent == []
    assert r.store.get("7")["made_in"] == "test" and detractor.REQUEST.search("draft it again")


@pytest.mark.parametrize("value", [None, "", "yes", "1"])
def test_send_switch_off_sends_nothing(monkeypatch, value):
    monkeypatch.delenv("DETRACTOR_REPLY_SEND") if value is None else monkeypatch.setenv("DETRACTOR_REPLY_SEND", value)
    s, r = drafted()
    assert tap(r, detractor.ACT_APPROVE) == "detractor:send-off" and r.sender.sent == []


def test_live_send_on_railway_needs_a_volume(monkeypatch, tmp_path):
    monkeypatch.setenv("RAILWAY_ENVIRONMENT_NAME", "production")
    monkeypatch.delenv("RAILWAY_VOLUME_MOUNT_PATH", raising=False)
    s, r = drafted()
    assert tap(r, detractor.ACT_APPROVE) == "detractor:no-volume" and r.sender.sent == []
    monkeypatch.setenv("RAILWAY_VOLUME_MOUNT_PATH", str(r.store.root))
    assert tap(r, detractor.ACT_APPROVE) == "detractor:sent"


# --- Change -------------------------------------------------------------------------------------------------------
def test_change_by_instruction_then_approve_sends_the_changed_words():
    s, r = drafted(claude=Claude(GOOD, SECOND))
    assert tap(r, detractor.ACT_CHANGE) == "detractor:change-asked" and r.sender.sent == []
    assert thread_msg(r, "shorter, and mention the venue") == "detractor:changed"
    assert "mention the venue" in r.claude.asked[1] and len(s.cards()) == 2
    assert tap(r, detractor.ACT_APPROVE) == "detractor:old-version" and r.sender.sent == []
    assert tap(r, detractor.ACT_APPROVE, version=2) == "detractor:sent"
    assert r.sender.sent[0]["body"] == SECOND["body"] and r.store.get("7")["outcome"] == "changed"


def test_change_by_full_text_is_used_word_for_word():
    s, r = drafted()
    tap(r, detractor.ACT_CHANGE)
    body = "Hi there,\n\nThanks so much for telling us. What venue were you after? Reply & I&#39;ll look.\n\nKate"
    assert thread_msg(r, "Subject: Your venue\n\n" + body) == "detractor:changed"
    assert tap(r, detractor.ACT_APPROVE, version=2) == "detractor:sent"
    assert r.sender.sent[0]["subject"] == "Your venue" and r.sender.sent[0]["body"] == body.replace("&#39;", "'")


def test_change_text_with_a_discount_is_refused_and_the_draft_stands():
    s, r = drafted()
    tap(r, detractor.ACT_CHANGE)
    assert thread_msg(r, "Hi there, so sorry about that, here's 20% off your next month with us. Reply any time. Des") \
        == "detractor:change-refused"
    assert r.store.get("7")["version"] == 1 and r.sender.sent == []


def test_only_the_person_who_tapped_change_supplies_the_words():
    s, r = drafted()
    tap(r, detractor.ACT_CHANGE)
    assert thread_msg(r, "this one is harsh", user="UKATE") is None
    assert thread_msg(r, "<@UDES> what do you think?") is None
    assert thread_msg(r, "cancel") == "detractor:change-cancelled" and r.store.get("7")["status"] == "drafted"


# --- Reject -------------------------------------------------------------------------------------------------------
def test_reject_sends_nothing_and_says_who():
    s, r = drafted()
    assert tap(r, detractor.ACT_REJECT) == "detractor:rejected"
    assert "Rejected by Kate" in s.posts[-1]["text"] and r.sender.sent == []
    assert tap(r, detractor.ACT_APPROVE) == "detractor:rejected-already" and r.sender.sent == []
    assert r.store.get("7")["outcome"] == "rejected"


# --- the switch and the wiring ------------------------------------------------------------------------------------
def _bot(slack, claude, tmp_path):
    return Bot(slack=slack, claude=claude, state=State(tmp_path / "s.json"), limiter=RateLimiter(), know=FakeKnowledge,
               xano=Xano(), github=object(), store=object(), engine=object())


def test_feature_off_is_todays_behaviour(monkeypatch, tmp_path):
    monkeypatch.delenv("DETRACTOR_REPLY")
    refusal = {"in_scope": False, "answerable": False, "confidence": 0.9, "answer": "", "sources": []}
    s, claude = Slack(), Claude()
    claude.answer_result = refusal
    b = _bot(s, claude, tmp_path)
    out = b.handle(mention(ASK, channel=FEEDBACK, thread_ts=ROOT_TS))
    assert out.startswith("mention:") and b._detractor is None and claude.asked == [] and not s.cards()
    assert b.handle(msg("shorter", user="UDES", channel=FEEDBACK, thread_ts=ROOT_TS)) == "ignored:feedback-channel"
    s2 = Slack()
    r = replies(s2)
    assert tap(r, detractor.ACT_APPROVE) == "detractor:off" and r.sender.sent == []


def test_click_goes_to_the_reply_list_not_the_merge_approvers(monkeypatch):
    monkeypatch.setenv("QA_APPROVERS", "UOWNER")
    s, r = drafted()
    it = Interactions(slack=s, store=object(), sweep=False)
    it._detractor = r
    payload = {"type": "block_actions", "team": {"id": config.team_id()}, "user": {"id": "UDES"},
               "channel": {"id": FEEDBACK}, "message": {"ts": "1798560001.1", "thread_ts": ROOT_TS},
               "actions": [{"action_id": "tb_dr_approve", "value": "7|1"}]}
    assert it.handle(payload) == "detractor:sent" and len(r.sender.sent) == 1


# --- the Xano sender's reading of answers --------------------------------------------------------------------------
@pytest.mark.parametrize("status,data,want", [(200, {"outcome": "sent", "status": 201}, "sent"),
                                              (200, {"outcome": "refused", "message": "no"}, "refused"),
                                              (403, {"message": "bad secret"}, "refused"),
                                              (500, {}, "unknown"), (200, {"odd": 1}, "unknown")])
def test_xano_sender_outcomes(monkeypatch, status, data, want):
    monkeypatch.setenv("DETRACTOR_MAIL_URL", "https://example.invalid/x")
    monkeypatch.setenv("DETRACTOR_MAIL_SECRET", "s")

    class R:
        status_code = status

        def json(self):
            return data
    sent = []
    assert detractor.XanoSender(post=lambda *a, **k: sent.append(k["json"]) or R()).send(7, "b", "c", "live", "")[0] == want
    assert sorted(sent[0]) == ["body", "mode", "rating_id", "secret", "subject", "test_to"]


# --- the layout -----------------------------------------------------------------------------------------------------
ONE_LINE = ("Hi Sam, Thank you for taking the time to give feedback. We noticed you were not happy, and that matters to us. "
            "What were you looking for, and where can we do better? Des, Tulle Together")
LAID_OUT = ("Hi Sam,\n\nThank you for taking the time to give feedback. We noticed you were not happy, and that matters to us."
            "\n\nWhat were you looking for, and where can we do better?\n\nDes\nTulle Together")


def test_a_model_rewrite_with_no_newlines_is_laid_out():
    s, r = drafted(claude=Claude(GOOD, {"subject": "Your search", "body": ONE_LINE}))
    tap(r, detractor.ACT_CHANGE)
    assert thread_msg(r, "warmer please") == "detractor:changed" and r.store.get("7")["body"] == LAID_OUT


def test_typed_one_line_is_laid_out_and_the_mail_client_gets_the_card_text(monkeypatch):
    monkeypatch.setenv("DETRACTOR_MAIL_URL", "https://example.invalid/x")
    monkeypatch.setenv("DETRACTOR_MAIL_SECRET", "s")
    posted = []

    class R:
        status_code = 200

        def json(self):
            return ({"outcome": "checked", "contact_status": 404} if posted[-1]["mode"] == "check"
                    else {"outcome": "sent"})
    s, r = drafted()
    r.sender = detractor.XanoSender(post=lambda *a, **k: posted.append(k["json"]) or R())
    tap(r, detractor.ACT_CHANGE)
    assert thread_msg(r, "Subject: Your search\n" + ONE_LINE) == "detractor:changed"
    card = s.cards()[-1]["blocks"][1]["text"]["text"]
    assert tap(r, detractor.ACT_APPROVE, version=2) == "detractor:sent"
    assert [p["mode"] for p in posted] == ["check", "live"]
    assert posted[-1]["body"] == LAID_OUT and card == f"Subject: Your search\n\n{posted[-1]['body']}"


def test_typed_lines_are_kept_as_typed():
    s, r = drafted()
    tap(r, detractor.ACT_CHANGE)
    typed = "Hi Sam,\nThank you for telling us about it.\n\nWhich venue were you after?\n\nThanks,\nKate"
    assert thread_msg(r, typed) == "detractor:changed" and r.store.get("7")["body"] == typed


def test_layout_keeps_the_words():
    assert detractor.layout(ONE_LINE).split() == ONE_LINE.replace("Des,", "Des").split()
    assert detractor.layout(LAID_OUT) == LAID_OUT
    assert detractor.layout("Was it St. Regis or Mt. Hood you meant?") == "Was it St. Regis or Mt. Hood you meant?"


# --- the whole path, once -----------------------------------------------------------------------------------------
def test_whole_path_ask_change_approve(tmp_path):
    s, claude, sender = Slack(), Claude(GOOD, SECOND), Sender()
    b = _bot(s, claude, tmp_path)
    b.detractor.sender = sender
    it = Interactions(slack=s, store=object(), sweep=False)
    it._detractor = detractor.Replies(s, claude=claude, xano=Xano(), sender=sender)

    def press(action, version):
        return it.handle({"type": "block_actions", "user": {"id": "UDES"}, "channel": {"id": FEEDBACK},
                          "message": {"ts": "1798560001.1", "thread_ts": ROOT_TS},
                          "actions": [{"action_id": action, "value": f"7|{version}"}]})
    assert b.handle(mention(ASK, user="UDES", channel=FEEDBACK, thread_ts=ROOT_TS)) == "detractor:drafted"
    assert press("tb_dr_change", 1) == "detractor:change-asked"
    assert b.handle(msg("shorter, and mention the venue", user="UDES", channel=FEEDBACK, thread_ts=ROOT_TS)) \
        == "detractor:changed"
    assert press("tb_dr_approve", 2) == "detractor:sent"
    assert press("tb_dr_approve", 2) == "detractor:already-done"
    assert [(m["rating_id"], m["mode"], m["body"]) for m in sender.sent] == [(7, "live", SECOND["body"])] and COUPLE not in s.everything()
