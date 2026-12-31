"""The page on low-rating cards, and the two send buttons (owner 2026-12-31). Fakes only: no Slack, mail or network.
Addresses, names and ids here are made up."""
import json
import threading
from types import SimpleNamespace

import pytest
from test_detractor_reply_1229 import (COUPLE, FEEDBACK, ROOT_TS, TEST_TO, Claude, Sender, Slack, Xano, thread_msg)

import detractor

RATED = 1798737560                                            # the rating's time, UTC seconds
VENDOR = "https://www.tulletogether.app/vendors/undefined?Vendor_ID=V900001&vendor_idx=900001"


class Listings(Xano):
    """Xano with table 11 behind the filtered read."""
    token, root = "fake", "https://xano.invalid/workspace/1"

    def __init__(self, listings=(), page="Venue Vendor Page", account=None, **extra):
        super().__init__()
        self.row.update(page=page, created_at=RATED * 1000, **extra)
        self.listings = {r["Vendor_ID"]: r for r in listings}
        self.account = account or {}
        self.http = SimpleNamespace(post=self._post)

    def _post(self, url, json=None, **kw):
        want = json["search"]["Vendor_ID|in"]
        items = [self.listings[v] for v in want if v in self.listings]
        return SimpleNamespace(status_code=200, json=lambda: {"items": items, "nextPage": None})

    def get(self, path, params=None):
        d = super().get(path, params)
        if path == "/table/1/content":
            d["items"][0].update(self.account)
        return d


class Mixpanel:
    def __init__(self, *events):
        self.events, self.asked = list(events), []

    def page_views(self, uid, start, end):
        self.asked.append(uid)
        return self.events


def venue(vid="V900001", row=900001, **extra):
    return dict({"id": row, "Vendor_ID": vid, "Name": "Example Barn", "Category": "Venue", "Validated_Data": "1",
                 "merged_into": ""}, **extra)


@pytest.fixture(autouse=True)
def switches(monkeypatch):
    for k, v in {"DETRACTOR_REPLY": "1", "DETRACTOR_REPLY_SEND": "live", "DETRACTOR_REPLY_TEST_TO": TEST_TO,
                 "REPLY_APPROVERS": "UDES,UKATE", "FEEDBACK_CHANNEL": FEEDBACK}.items():
        monkeypatch.setenv(k, v)
    for k in ("MIXPANEL_SA_USER", "MIXPANEL_SA_SECRET"):
        monkeypatch.delenv(k, raising=False)


def drafted(xano=None, mixpanel=None, sender=None):
    s = Slack()
    r = detractor.Replies(s, claude=Claude(), xano=xano or Listings([venue()]), sender=sender or Sender(),
                          mixpanel=mixpanel)
    assert r.request(FEEDBACK, ROOT_TS) == "detractor:drafted"
    return s, r


def head(slack):
    return " ".join(e["text"] for e in slack.cards()[0]["blocks"][0]["elements"])


def press(r, action, user="UDES", version=1):
    return r.click(action, f"7|{version}", user, FEEDBACK, "1798560001.1", ROOT_TS)


def card_now(slack):
    return json.dumps(slack.updates[-1]["blocks"])


# --- the page line ------------------------------------------------------------------------------------------------
def test_venue_page_gets_the_venue_name_and_a_link():
    s, _ = drafted(mixpanel=Mixpanel((RATED - 30, VENDOR)))
    link = "https://www.tulletogether.app/vendors/V900001/?Vendor_ID=V900001&vendor_idx=900001"
    assert f"Page: Venue Vendor Page · <{link}|Example Barn> · likely page" in head(s)


def test_discovery_page_gets_its_link_and_skips_a_later_venue_view():
    mp = Mixpanel((RATED - 90, "https://www.tulletogether.app/discovery?token=abc123&e=a@b.co"), (RATED - 30, VENDOR))
    s, r = drafted(xano=Listings([venue()], page="Discovery"), mixpanel=mp)
    assert "<https://www.tulletogether.app/discovery|/discovery> · likely page" in head(s)
    assert "abc123" not in s.everything() + r.store.path.read_text() and "a@b.co" not in r.store.path.read_text()


@pytest.mark.parametrize("page,said", [("Venue Vendor Page", "Page: Venue Vendor Page (address not recorded)"),
                                       ("", "Page not recorded")])
def test_a_missing_page_says_so(page, said):
    late = Mixpanel((RATED + 600, VENDOR), (RATED - 90000, VENDOR), (RATED - 5, "https://evil.example/vendors/V900001/"))
    s, _ = drafted(xano=Listings([venue()], page=page), mixpanel=late)
    assert said in head(s) and "http" not in head(s)


def test_merged_venue_links_to_the_kept_listing():
    rows = [venue(merged_into="V900002", Validated_Data="0"), venue("V900002", 900002, Name="Kept Barn")]
    s, _ = drafted(xano=Listings(rows), mixpanel=Mixpanel((RATED - 30, VENDOR)))
    assert "/vendors/V900002/?Vendor_ID=V900002&vendor_idx=900002|Kept Barn>" in head(s) and "V900001" not in head(s)


def test_fields_saved_on_the_rating_win_over_mixpanel():
    mp = Mixpanel((RATED - 30, VENDOR))
    rows = [venue(), venue("V900003", 900003, Name="Saved Hall")]
    s, _ = drafted(xano=Listings(rows, vendor_id="V900003", page_url="https://www.tulletogether.app/vendors/V900003/"),
                   mixpanel=mp)
    assert "Saved Hall> · page saved with the rating" in head(s) and mp.asked == []


def test_mixpanel_export_keeps_only_that_account():
    import mixpanel_ro
    lines = [{"event": "v", "properties": {"$user_id": who, "$current_url": url, "mp_processing_time_ms": 1000}}
             for who, url in (("4242", "https://a/mine"), ("7", "https://a/theirs"))]
    http = SimpleNamespace(get=lambda *a, **k: SimpleNamespace(status_code=200, text="\n".join(map(json.dumps, lines))))
    day = __import__("datetime").date(2026, 12, 31)
    assert mixpanel_ro.Client(http).page_views(4242, day, day) == [(1.0, "https://a/mine")]


def test_the_bots_own_alert_carries_the_link_through_the_scrubber():
    import low_ratings
    import sanitize
    row = {"id": 7, "score": 2, "cohort": "paid", "page": "Venue Vendor Page", "comment": "", "user_id": 1}
    link = "https://www.tulletogether.app/vendors/V900001/?Vendor_ID=V900001&vendor_idx=900001"
    text = low_ratings.alert_text(row, {"source": "likely", "url": link, "name": "Example Barn"})
    assert f"<{link}|Example Barn>" in sanitize.scrub(text) and low_ratings._own_rid(text) == "7"


# --- the two buttons ----------------------------------------------------------------------------------------------
def test_card_has_the_two_send_buttons():
    s, _ = drafted()
    buttons = s.cards()[0]["blocks"][-1]["elements"]
    assert [b["text"]["text"] for b in buttons] == ["Send to couple", "Send test to us", "Change", "Reject"]
    assert detractor.CAUTION in json.dumps(s.cards()[0]["blocks"])


@pytest.mark.parametrize("mode", ["live", "test", ""])
def test_the_test_button_never_takes_the_couple_path(monkeypatch, mode):
    monkeypatch.setenv("DETRACTOR_REPLY_SEND", mode)
    s, r = drafted()
    assert press(r, detractor.ACT_TEST) == "detractor:test-sent"
    assert press(r, detractor.ACT_TEST) == "detractor:test-already"
    assert [(m["mode"], m["test_to"]) for m in r.sender.sent] == [("test", TEST_TO)]
    assert r.store.get("7")["status"] == "drafted"
    assert "Kate pressed Send test to us: test sent" in card_now(s) and "UTC" in card_now(s)
    assert "tb_dr_couple" in card_now(s)                                        # still open for the couple button


def test_test_first_then_couple_and_a_double_press_sends_once():
    gate = threading.Event()
    s, r = drafted(sender=Sender(gate=gate))
    gate.set()
    press(r, detractor.ACT_TEST)
    gate.clear()
    threads = [threading.Thread(target=press, args=(r, detractor.ACT_COUPLE, u)) for u in ("UDES", "UKATE")]
    for t in threads:
        t.start()
    gate.set()
    for t in threads:
        t.join(10)
    press(r, detractor.ACT_COUPLE)
    assert [m["mode"] for m in r.sender.sent] == ["test", "live"]
    assert r.store.get("7")["status"] == "sent"
    assert "pressed Send to couple: sent to the couple" in card_now(s)


@pytest.mark.parametrize("mode", ["test", ""])
def test_couple_button_sends_nothing_while_couple_sending_is_off(monkeypatch, mode):
    monkeypatch.setenv("DETRACTOR_REPLY_SEND", mode)
    s, r = drafted()
    assert press(r, detractor.ACT_COUPLE) in ("detractor:couple-off", "detractor:send-off")
    assert r.sender.sent == [] and "sending to couples is switched off" in card_now(s)


@pytest.mark.parametrize("source", ["unsubscribe", "profile_toggle"])
def test_an_unsubscribed_couple_is_refused_with_a_reason_on_the_card(source):
    xano = Listings([venue()], account={"marketing_opt_in": False, "marketing_opt_in_source": source})
    s, r = drafted(xano=xano)
    assert press(r, detractor.ACT_COUPLE) == "detractor:unsubscribed" and r.sender.sent == []
    assert "refused, this couple turned our email off" in card_now(s)


def test_a_couple_who_never_ticked_the_box_is_not_unsubscribed():
    xano = Listings([venue()], account={"marketing_opt_in": False, "marketing_opt_in_source": "signup_checkbox"})
    _, r = drafted(xano=xano)
    assert press(r, detractor.ACT_COUPLE) == "detractor:sent"


def test_nothing_goes_when_the_opt_out_cannot_be_read():
    s, r = drafted()
    r.account_row = lambda uid: None
    assert press(r, detractor.ACT_COUPLE) == "detractor:optout-unchecked" and r.sender.sent == []


@pytest.mark.parametrize("action", ["tb_dr_couple", "tb_dr_test"])
def test_only_an_approver_can_press_either_button(action):
    _, r = drafted()
    assert press(r, action, "UOTHER") == "detractor:not-approver" and r.sender.sent == []


def test_an_old_wording_cannot_be_sent():
    _, r = drafted()
    press(r, detractor.ACT_CHANGE)
    thread_msg(r, "Hi there,\n\nThanks for the rating. Which venue were you looking for?\n\nDes\nTulle Together")
    assert press(r, detractor.ACT_COUPLE) == "detractor:old-version" and r.sender.sent == []


def test_no_email_address_is_written_to_any_file(tmp_path):
    mp = Mixpanel((RATED - 30, VENDOR + "&email=" + COUPLE))
    xano = Listings([venue()], account={"marketing_opt_in": False, "marketing_opt_in_source": "unsubscribe"})
    s, r = drafted(xano=xano, mixpanel=mp)
    press(r, detractor.ACT_TEST)
    press(r, detractor.ACT_COUPLE)
    written = "".join(p.read_text(encoding="utf-8", errors="replace") for p in tmp_path.rglob("*") if p.is_file())
    assert "pressed" not in COUPLE and "presses" in written and "@" not in written
    assert COUPLE not in s.everything()


# --- Brevo ----------------------------------------------------------------------------------------------------------
class Brevo(Sender):
    def __init__(self, answer):
        super().__init__()
        self.answer, self.looked = answer, 0

    def lookup(self, rating_id):
        self.looked += 1
        if isinstance(self.answer, Exception):
            raise self.answer
        return self.answer


def held(status=200, blacklisted=False, unsubscriptions=0):
    return {"outcome": "checked", "contact_status": status, "blacklisted": blacklisted,
            "unsubscriptions": unsubscriptions}


@pytest.mark.parametrize("answer", [held(unsubscriptions=1), held(blacklisted=True)])
def test_unsubscribed_or_blocked_in_brevo_only_is_refused(answer):
    s, r = drafted(sender=Brevo(answer))
    assert press(r, detractor.ACT_COUPLE) == "detractor:unsubscribed" and r.sender.sent == []
    assert "unsubscribed in our mail service" in card_now(s)


@pytest.mark.parametrize("answer", [None, RuntimeError("x"), held(500), held(0), held(200, None), {}])
def test_an_unclear_lookup_sends_nothing_and_can_be_retried(answer):
    s, r = drafted(sender=Brevo(answer))
    assert press(r, detractor.ACT_COUPLE) == "detractor:lookup-failed" and r.sender.sent == []
    assert "gave no clear answer" in card_now(s) and "tb_dr_couple" in card_now(s)
    r.sender.answer = held()
    assert press(r, detractor.ACT_COUPLE) == "detractor:sent"


def test_no_contact_in_brevo_may_be_sent_to_once():
    s, r = drafted(sender=Brevo(held(404, None)))
    assert press(r, detractor.ACT_COUPLE) == "detractor:sent"
    assert press(r, detractor.ACT_COUPLE) == "detractor:already-done"
    assert [m["mode"] for m in r.sender.sent] == ["live"]


def test_the_test_button_skips_the_lookup():
    _, r = drafted(sender=Brevo(None))
    assert press(r, detractor.ACT_TEST) == "detractor:test-sent" and r.sender.looked == 0


def test_the_lookup_asks_the_endpoint_without_sending_and_an_old_endpoint_counts_as_failed():
    asked = []

    def post(url, **kw):
        asked.append(kw["json"]["mode"])
        return SimpleNamespace(status_code=400, json=lambda: {"message": "mode must be test or live."})
    assert detractor.XanoSender(post).lookup(7) is None and asked == ["check"]


# --- the last check's points ------------------------------------------------------------------------------------------
@pytest.mark.parametrize("path", ["/admin", "/vendor-profile", "/update-password", "/redeem", "/invite/abc", "/newpage"])
def test_only_couple_pages_are_linked(path):
    mp = Mixpanel((RATED - 30, "https://www.tulletogether.app" + path))
    s, _ = drafted(xano=Listings([venue()], page="Admin"), mixpanel=mp)
    assert "Page: Admin (no link)" in head(s) and "http" not in head(s) and path not in head(s)


def test_a_failed_listing_read_links_nothing():
    xano = Listings([venue(merged_into="V900002")])

    def down(*a, **k):
        raise RuntimeError("x")
    xano.http = SimpleNamespace(post=down)
    s, _ = drafted(xano=xano, mixpanel=Mixpanel((RATED - 30, VENDOR)))
    assert "could not be checked, so no link" in head(s) and "http" not in head(s)


def test_a_send_with_no_clear_answer_says_it_may_have_gone():
    s, r = drafted(sender=Sender(outcome="unknown"))
    assert press(r, detractor.ACT_COUPLE) == "detractor:unknown"
    shown = card_now(s)
    assert "It may have been sent" in shown and "hello@tulletogether.com" in shown and "Brevo" in shown
    assert press(r, detractor.ACT_COUPLE) == "detractor:already-done" and len(r.sender.sent) == 1
