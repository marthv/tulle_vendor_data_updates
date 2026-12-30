"""The one fix round after the 2026-12-29 check, one test per item. Fakes only; names and addresses are made up."""
import pytest
from test_detractor_reply_1229 import (COUPLE, FEEDBACK, ROOT_TS, Claude, Sender, Slack, Xano, drafted, replies, switches, tap,  # noqa: F401
                                       thread_msg)

import detractor


@pytest.mark.parametrize("text", ["jane.doe at example.com", "jane.doe (at) example.com", "jane.doe\uff20example.com",
                                  "jane at example dot com"])
def test_b_disguised_addresses_are_refused(text):
    assert "it contains an email address" in detractor.check_draft("Hi", f"Write to {text} today.", written_by_model=False)


@pytest.mark.parametrize("text", ["We saw you looking at venues. Thanks for that.", "Look again at 5.30pm."])
def test_b_ordinary_prose_still_passes(text):
    assert detractor.check_draft("Hi", text, written_by_model=False) == []


def test_b_the_couples_words_are_not_stored():
    said = "Thanks for telling us about the zebra. Which one did you mean?"
    claude = Claude({"subject": "Your note", "kind": "other", "message": said, "body": "Hi,\n\n" + said + "\n\nDes, Tulle Together"})
    s, r = drafted(claude=claude, xano=Xano(comment="purple zebra orchard never listed"))
    saved = r.store.path.read_text()
    assert "purple zebra orchard never" not in saved and '"words"' not in saved and '"user_id"' not in saved


@pytest.mark.parametrize("action", [detractor.ACT_APPROVE, detractor.ACT_CHANGE, detractor.ACT_REJECT])
@pytest.mark.parametrize("channel,thread", [(FEEDBACK, "1798999999.000100"), (FEEDBACK, None), ("C0OTHER", ROOT_TS)])
def test_c_a_tap_from_another_thread_does_nothing(action, channel, thread):
    s, r = drafted()
    assert r.click(action, "7|1", "UDES", channel, "1798560001.1", thread) == "detractor:missing"
    assert r.sender.sent == [] and r.store.get("7")["status"] == "drafted"


@pytest.mark.parametrize("text", ["we'll knock a bit off for the trouble", "we can take something off", "money off",
                                  "this one is on us", "a free month", "we'll add credit"])
def test_d_give_aways_are_refused(text):
    assert "it offers a discount or something for free" in detractor.check_draft("Hi", text, written_by_model=False)


def test_d_every_card_says_read_it_first():
    s, r = drafted()
    line = "Read it before you approve: the filter is not a guarantee."
    assert line in str(s.cards()[0]["blocks"])
    tap(r, detractor.ACT_REJECT)
    assert line in str(s.updates[-1]["blocks"])


def test_e_a_restart_mid_send_is_said_in_the_thread_once():
    s, r = drafted(sender=Sender(boom=SystemExit()))
    with pytest.raises(SystemExit):
        tap(r, detractor.ACT_APPROVE)
    after = replies(s, sender=Sender())                          # the new process
    assert after.on_start() == 1 and after.on_start() == 0
    notice = s.posts[-1]
    assert notice["thread_ts"] == ROOT_TS and notice["text"].startswith(
        "I was restarted while sending this. I don't know if it went: check the hello@ inbox for the copy before "
        "approving again; if no copy is there, answer them from hello@ by hand.")
    assert "sent mail" not in s.everything().lower()
    assert tap(after, detractor.ACT_APPROVE) == "detractor:already-done" and after.sender.sent == []


def test_e_app_start_up_calls_it():
    import pathlib
    assert ".on_start()" in (pathlib.Path(detractor.__file__).parent / "app.py").read_text(encoding="utf-8")


@pytest.mark.parametrize("raw,want", [("sam lee", "Sam"), ("McKay", "McKay"), ("", ""), ("x@y.com", ""), ("test", ""), ("J", ""),
                                      ("Mr Lee", ""), ("Mrs. Lee", ""), ("Dr Lee", ""), ("The Lees", ""), ("null", ""),
                                      ("User 12", ""), ("Guest", ""), ("Couple", ""), ("Miss", ""), ("n/a", ""), ("Fuck", ""),
                                      ("shit-head", ""), ("A-", ""), ("O'Neil", "O'Neil"), ("Anne-Marie x", "Anne-Marie"),
                                      ("sam and alex", "Sam and Alex"), ("Sam & Alex Lee", "Sam and Alex"),
                                      ("Sam and Mr", ""), ("Null and Alex", ""), ("Sam and", "")])
def test_f_first_name(raw, want):
    assert detractor.first_name(raw) == want


CLOSE = getattr(detractor, "ACTIONS", {}).get("venue_missing", "")          # "" on the code before the fix
VENUE = {"subject": "Your venue", "kind": "venue_missing",
         "message": "Thanks for telling us the orchard barn is not there. " + CLOSE}


def test_f_greets_by_name_names_their_words_and_says_the_one_action():
    claude = Claude(VENUE)
    s, r = drafted(claude=claude, xano=Xano(comment="orchard barn not listed", first="robin"))
    body = r.store.get("7")["body"]
    assert body == "Hi Robin,\n\n" + VENUE["message"] + "\n\nDes, Tulle Together" and len(body.split()) < 110
    assert "Robin" not in claude.asked[0] and "someone has to do it" in str(s.cards()[0]["blocks"])
    assert COUPLE not in s.everything()


@pytest.mark.parametrize("message,why", [
    ("Thanks about the orchard barn. We will add it soon.", "exact sentence"),
    ("Thanks about the orchard barn. We'll fix that. " + CLOSE, "promise of its own"),
    ("Thank you for the rating. " + CLOSE, "their words")])
def test_f_a_draft_off_the_list_is_refused(message, why):
    _, _, problems = detractor.assemble(dict(VENUE, message=message), "", "orchard barn not listed", "free")
    assert any(why in p for p in problems), problems


def test_f_cost_sentence_follows_the_account_and_no_words_overrides_the_model():
    free = dict(VENUE, kind="cost", message="You mentioned the paywall. " + detractor.ACTIONS["cost_free"])
    assert detractor.assemble(free, "", "paywall", "free")[2] == []
    assert any("exact sentence" in p for p in detractor.assemble(free, "", "paywall", "paid")[2])
    assert any("exact sentence" in p for p in detractor.assemble(VENUE, "", "", "free")[2])


def _xs():
    import pathlib
    t = (pathlib.Path(detractor.__file__).parent / "ready" / "detractor_mail_endpoint.xs").read_text(encoding="utf-8")
    return "\n".join(l for l in t.splitlines() if not l.strip().startswith("//"))


def test_a_endpoint_file():
    """Text checks only: XanoScript cannot run here."""
    x = _xs()
    assert "$known" not in x and '($to|ends_with:"@tulletogether.com")' in x
    assert "int rating_id filters=min:1" in x and "rating_id > 0" not in x
    assert "$rating.score >= 1 && $rating.score <= 3" in x
    assert x.index("data = {reply_sent_at: \"now\"}") < x.index("api.request") < x.index("data = {reply_sent_at: null}")
    assert "DETRACTOR_MAIL_SECRET|to_text|strlen) >= 32" in x and "ANALYTICS_EXPORT_SECRET" not in x
    assert x.count("{") == x.count("}") and "history = false" in x


def test_a_a_server_claim_already_taken_is_said_and_not_retried():
    s, r = drafted(sender=Sender("already"))
    assert tap(r, detractor.ACT_APPROVE) == "detractor:already-on-server" and "already started" in s.posts[-1]["text"]
    assert tap(r, detractor.ACT_APPROVE) == "detractor:already-done" and len(r.sender.sent) == 1


def test_f_the_name_is_found_by_halving_pages_and_the_read_client_is_unchanged():
    asked = []

    class Pages:
        def get(self, path, params=None):
            assert path == "/table/1/content"
            p = params["page"]
            asked.append(p)
            return {"items": [{"id": i, "name": f"p{'x' * (i % 3)}at q"} for i in range(p * 10, p * 10 + 10)], "pageTotal": 76}
    r = replies(Slack(), xano=Pages())
    assert r.first_name_of(437) and len(asked) <= 8 and asked[-1] == 43
    assert r.first_name_of(5) == "" and r.first_name_of(10_000) == ""
