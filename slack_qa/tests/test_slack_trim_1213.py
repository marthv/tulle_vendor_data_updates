"""Fewer automatic messages (owner 2026-12-13): routing of ops cards to one chat, the trends digest, and the two weekly
funnel messages. Every routing setting defaults to today's behaviour. These tests use fakes: they prove the code paths,
not how Slack draws the messages."""
import json
import types
from datetime import datetime, timezone

import pytest

import cards
import config
import funnels
import interactions
import scheduler
import trends
from fakes import FakeSlack
from proposals import Store
from test_dedupe_sweep_1213 import S, go, review  # noqa: F401
from test_merge_auto_1129 import A, CH, CLEAN_PDF  # noqa: F401
from test_merge_lists import L  # noqa: F401
from test_pdf_dupes import live  # noqa: F401
from test_trends import HISTORY, NOW, RecSlack as TrendSlack
from test_v2 import OWNER, OTHER, RecSlack, merge_proposal, posted

DM = "D098L487ZNZ"
TEAM = "C06UB2V74GG"


def click_in(chan, action, pid, user=OWNER, ts=None):
    return {"type": "block_actions", "team": {"id": "T05U8AWH14Z"}, "user": {"id": user}, "channel": {"id": chan},
            "message": {"ts": ts}, "actions": [{"action_id": action, "value": pid}]}


# ---- 1. routing settings: defaults keep today's behaviour ---------------------------------------------------------------
def test_defaults_change_nothing(monkeypatch):
    for k in ("OPS_CARDS_CHANNEL", "FEEDBACK_TRENDS_CHANNEL", "DEDUPE_CHANNEL", "DUP_PDF_PROPOSALS_CHANNEL", "TREND_DIGEST_CHANNEL"):
        monkeypatch.delenv(k, raising=False)
    assert config.ops_cards_channel() == ""
    monkeypatch.setenv("DEDUPE_CHANNEL", TEAM)
    monkeypatch.setenv("DUP_PDF_PROPOSALS_CHANNEL", TEAM)
    monkeypatch.setenv("TREND_DIGEST_CHANNEL", TEAM)
    assert (config.dedupe_channel(), config.dup_pdf_channel(), config.trend_digest_channel()) == (TEAM, TEAM, TEAM)


def test_ops_cards_channel_moves_a_feature_that_is_on_and_never_turns_one_on(monkeypatch):
    monkeypatch.setenv("OPS_CARDS_CHANNEL", DM)
    monkeypatch.setenv("FEEDBACK_TRENDS_CHANNEL", DM)
    for k in ("DEDUPE_CHANNEL", "DUP_PDF_PROPOSALS_CHANNEL", "TREND_DIGEST_CHANNEL"):
        monkeypatch.delenv(k, raising=False)
    assert (config.dedupe_channel(), config.dup_pdf_channel(), config.trend_digest_channel()) == ("", "", "")   # off stays off
    monkeypatch.setenv("DEDUPE_CHANNEL", TEAM)
    monkeypatch.setenv("DUP_PDF_PROPOSALS_CHANNEL", TEAM)
    monkeypatch.setenv("TREND_DIGEST_CHANNEL", TEAM)
    assert (config.dedupe_channel(), config.dup_pdf_channel(), config.trend_digest_channel()) == (DM, DM, DM)


def test_place_text_says_private_chat_for_a_dm_and_links_a_channel():
    assert config.place_text(TEAM) == f"<#{TEAM}>"
    assert "private chat" in config.place_text(DM) and "<#" not in config.place_text(DM)


def test_the_approvers_do_not_depend_on_the_channel(monkeypatch):
    monkeypatch.setenv("QA_APPROVERS", f"{OWNER},UKATE")
    monkeypatch.setenv("OPS_CARDS_CHANNEL", DM)
    assert config.approvers() == [OWNER, "UKATE"]


# ---- 2. the weekly "Duplicate vendors" notice, its cards and the auto-merge pass go to the new place -----------------------
def test_scheduled_scan_posts_head_and_cards_to_the_dm_and_auto_merge_uses_it(monkeypatch):
    import dedupe
    monkeypatch.setenv("DEDUPE_CHANNEL", TEAM)
    monkeypatch.setenv("OPS_CARDS_CHANNEL", DM)
    monkeypatch.setenv("MERGE_AUTO", "1")
    heads, cards_to, auto = [], [], []
    slack = types.SimpleNamespace(post_message=lambda ch, t, **k: heads.append((ch, t)) or {"ok": True, "ts": "1.0"})
    bot = types.SimpleNamespace(xano=types.SimpleNamespace(enabled=True), store=object(), slack=slack, auto_merge=lambda *a: auto.append(a))
    monkeypatch.setattr(dedupe, "scan", lambda *a, **k: {"proposals": [{"id": "p1"}], "groups": 1, "note": ""})
    monkeypatch.setattr(interactions, "post_proposal", lambda sl, st, ch, p, **k: cards_to.append(ch) or {"ok": True})
    assert scheduler.run_dedupe(bot, mode="weekly", max_cards=5, auto=True) == "dedupe:weekly:1/1"
    assert heads[0][0] == DM and "Duplicate vendors: 1 suggestion" in heads[0][1]
    assert cards_to == [DM] and auto[0][1] == DM


def test_the_duplicate_pdf_runner_posts_to_the_dm(monkeypatch):
    monkeypatch.setenv("DUP_PDF_PROPOSALS_CHANNEL", TEAM)
    monkeypatch.setenv("OPS_CARDS_CHANNEL", DM)
    assert config.dup_pdf_channel() == DM


# ---- 3. buttons keep working from the DM, and cards already in the team channel keep working ------------------------------
def test_approve_and_undo_work_from_the_dm_for_the_same_approvers(monkeypatch):
    slack, store = RecSlack(), Store()
    p = posted(slack, store, merge_proposal(store), channel=DM)
    assert store.get(p["id"])["channel"] == DM
    calls = []

    def fake_merge(payload, user, pid, mode="apply", dry_run=True):
        calls.append(mode)
        return {"ok": True, "dry_run": False, "text": "Repointed 5 rows.", "result": {}}
    it = interactions.Interactions(slack=slack, store=store, apply_fns={"merge": fake_merge})
    assert it.handle(click_in(DM, cards.ACTION_APPROVE, p["id"], user=OTHER, ts=p["ts"])) == "denied:not-approver"
    assert it.handle(click_in(DM, cards.ACTION_APPROVE, p["id"], ts=p["ts"])) == "approved:applied"
    assert slack.of("chat.update")[-1]["channel"] == DM               # the card is redrawn where it lives
    assert it.handle(click_in(DM, cards.ACTION_UNDO, p["id"], ts=p["ts"])).startswith("undo")
    assert calls[0] == "apply" and "undo" in calls[1:]


def test_a_card_posted_in_the_team_channel_before_the_switch_still_works_after_it(monkeypatch):
    slack, store = RecSlack(), Store()
    p = posted(slack, store, merge_proposal(store), channel=TEAM)          # posted before the switch
    monkeypatch.setenv("OPS_CARDS_CHANNEL", DM)                              # then the switch
    it = interactions.Interactions(slack=slack, store=store, apply_fns={"merge": lambda *a, **k: {"ok": True, "dry_run": False, "text": "ok", "result": {}}})
    assert it.handle(click_in(TEAM, cards.ACTION_APPROVE, p["id"], ts=p["ts"])) == "approved:applied"
    assert slack.of("chat.update")[-1]["channel"] == TEAM                 # redrawn in the team channel, not the DM
    it2 = interactions.Interactions(slack=slack, store=store)               # a restart: a new object over the same saved store
    assert it2.handle(click_in(TEAM, cards.ACTION_UNDO, p["id"], ts=p["ts"])).startswith("undo")
    assert store.get(p["id"])["channel"] == TEAM


def test_a_restart_redraws_a_dm_card_in_the_dm(monkeypatch):
    slack, store = RecSlack(), Store()
    p = posted(slack, store, merge_proposal(store), channel=DM)
    interactions.Interactions(slack=slack, store=store)._refresh(store.get(p["id"]))
    assert slack.of("chat.update")[-1]["channel"] == DM and slack.of("chat.update")[-1]["ts"] == p["ts"]


def test_the_sweep_summary_and_review_list_land_in_the_dm_and_approve_all_works_there(S, monkeypatch):  # noqa: F811
    import dedupe_sweep as ds
    go(monkeypatch)
    S.add(1, name="St. Mary's", name2="St. Mark's")
    S.add(2)
    S.add(3, pdf=dict(CLEAN_PDF, cant=1))
    S.add(4, pdf=dict(CLEAN_PDF, cant=1))
    ds.run(S.bot, S.it, DM, None, OWNER)
    assert {m["channel"] for m in S.slack.of("chat.postMessage")} == {DM}      # summary, lists, everything: the DM only
    sid, rv = list(S.store.meta(ds.REVIEWS_KEY).items())[0]
    assert S.it.handle(click_in(DM, cards.ACTION_SWEEP_ALL, f"{sid}|pdf", ts="1.1")).startswith("sweep:all:2")
    assert S.it.handle(click_in(DM, cards.ACTION_SWEEP_ALL, f"{sid}|pdf", user=OTHER, ts="1.1")).startswith("denied")
    assert {m["channel"] for m in S.slack.of("chat.postMessage")} == {DM}      # the "done" note is in the DM too


def test_the_sweep_command_names_the_private_chat_not_a_channel_link(monkeypatch):
    import dedupe_sweep as ds
    monkeypatch.setenv("DEDUPE_SWEEP", "1")
    monkeypatch.setenv("DEDUPE_CHANNEL", TEAM)
    monkeypatch.setenv("OPS_CARDS_CHANNEL", DM)
    said, started = [], []
    bot = types.SimpleNamespace(post=lambda ch, t, ts, footer=True: said.append(t), sweep_start=lambda *a: started.append(a))
    assert ds.command(bot, "sweep duplicates", {"channel": TEAM, "user": OWNER, "ts": "1"}) == "sweep:started"
    assert started[0][0] == DM and "private chat" in said[0] and "<#D" not in said[0]


# ---- 4. the #feedback trends digest ----------------------------------------------------------------------------------------
def test_trends_digest_goes_to_the_dm_when_feedback_trends_channel_is_set(monkeypatch):
    monkeypatch.setenv("FEEDBACK_CHANNEL", "CFEED")
    monkeypatch.setenv("TREND_DIGEST_CHANNEL", TEAM)
    monkeypatch.setenv("FEEDBACK_TRENDS_CHANNEL", DM)

    class B:
        slack = TrendSlack(history={"CFEED": HISTORY})
        xano = type("X", (), {"enabled": False})()
    assert trends.run_digest(B(), now=NOW).endswith(":ok")
    assert B.slack.of("chat.postMessage")[-1]["channel"] == DM


# ---- 5. weekly funnels -----------------------------------------------------------------------------------------------------------
NOW_MS = int(datetime(2026, 12, 14, 14, tzinfo=timezone.utc).timestamp() * 1000)
DAY = funnels.DAY


def user(i, days_ago, **kw):
    return dict({"id": i, "email": f"u{i}@example.com", "created_at": NOW_MS - int(days_ago * DAY)}, **kw)


def pay(uid, days_ago, amt=75.0):
    return {"Client_Reference_ID": str(uid), "Time_of_Payment": NOW_MS - int(days_ago * DAY), "Amount": amt, "Type": "forever"}


AD = {"utm_source": "meta", "utm_medium": "paid_social", "fbclid": "abc"}
USERS = [user(1, 2, **AD), user(2, 3, **AD), user(3, 1, landing_page="https://x/lp/new-york/"),      # 3 = no tag but an ad page
         user(4, 2), user(5, 9, **AD), user(6, 20, **AD),
         user(14998, 1, **AD), user(7, 1, email="someone@tulletogether.com", **AD), user(8, 1, email="vivek.marthi@x.com", **AD)]
PAYS = [pay(1, 1), pay(3, 2, 30.0), pay(4, 1, 30.0), pay(6, 1, 30.0),      # 6 signed up long ago but is ad-tagged and paid this week
        pay(5, 8), pay(2, 9, 30.0),                                         # week before
        pay(14998, 1), pay(7, 1), pay(8, 1)]                                # team accounts: never counted


def test_ad_numbers_give_a_range_and_leave_out_team_accounts():
    this, prev = funnels.windows(NOW_MS)
    a = funnels.ad_numbers(USERS, PAYS, this)
    assert a["signups"] == (2, 3)                          # users 1,2 tagged; 3 maybe; 14998/7/8 are team accounts
    assert a["payers"] == (2, 3) and a["rev"] == (105.0, 135.0)   # tagged payers 1 and 6; plus 3 in the high end; user 4 (no tag, no ad page) never
    b = funnels.ad_numbers(USERS, PAYS, prev)
    assert b["payers"] == (2, 2) and b["signups"] == (1, 1)


def test_ads_message_without_meta_says_what_is_missing_and_fits_about_eight_lines():
    t = funnels.build_ads(USERS, PAYS, NOW_MS, meta=None)
    lines = t.split("\n")
    assert len(lines) <= 9 and "not connected yet (the Meta ads token is missing)" in t
    assert "Sign-ups from ads: 2 to 3" in t and "People who paid: 2 to 3" in t and "needs the spend figure" in t
    assert "no Stripe session id" in t and "Team accounts are left out" in t
    assert "good" not in t.lower() and "bad" not in t.lower()


def test_ads_message_with_meta_has_cost_and_return_ranges_and_the_change():
    cur, old = {"spend": 300.0, "link_clicks": 900}, {"spend": 250.0, "link_clicks": 800}
    t = funnels.build_ads(USERS, PAYS, NOW_MS, meta=(cur, old))
    assert "Spent: $300 (week before: $250, up 20%)" in t
    assert "Cost per sign-up: $100.00 to $150.00" in t
    assert "Money back for each $1 spent: $0.35 to $0.45" in t
    assert len(t.split("\n")) <= 9


def test_fetch_meta_sends_the_token_in_a_header_not_the_url_and_survives_errors():
    seen = {}

    class H:
        def get(self, url, **k):
            seen.update(url=url, **k)
            return types.SimpleNamespace(status_code=200, json=lambda: {"data": [{"spend": "12.5", "inline_link_clicks": "40"}]})
    this, _ = funnels.windows(NOW_MS)
    assert funnels.fetch_meta("TOKEN", "act_123", this, http=H()) == {"spend": 12.5, "link_clicks": 40}
    assert "TOKEN" not in seen["url"] and seen["headers"]["Authorization"] == "Bearer TOKEN" and "act_123" in seen["url"]
    assert funnels.fetch_meta("", "123", this, http=H()) is None and funnels.fetch_meta("T", "not-digits", this, http=H()) is None

    class Bad:
        def get(self, *a, **k):
            raise RuntimeError("boom")
    assert funnels.fetch_meta("T", "123", this, http=Bad()) is None


def test_email_message_connected_and_not_connected():
    t = funnels.build_email(USERS, PAYS, NOW_MS, brevo=None)
    assert "not connected yet (the Brevo key is missing)" in t and "cannot be matched" in t and len(t.split("\n")) <= 9
    assert "People who paid this week, from any source: 4 ($165)" in t       # accounts 1, 3, 4, 6; the team accounts are left out
    cur, old = {"sent": 1000, "delivered": 980, "opened": 400, "clicked": 50}, {"sent": 800, "delivered": 790, "opened": 300, "clicked": 60}
    t2 = funnels.build_email(USERS, PAYS, NOW_MS, brevo=(cur, old))
    assert "Sent: 1,000 (week before: 800, up 25%)" in t2 and "Opened: 400 (41% of delivered)" in t2 and "Clicked: 50 (5% of delivered)" in t2
    assert len(t2.split("\n")) <= 9


def test_fetch_brevo_reads_unique_opens_and_clicks():
    class H:
        def get(self, url, **k):
            assert k["headers"]["api-key"] == "KEY"
            return types.SimpleNamespace(status_code=200, json=lambda: {"requests": 10, "delivered": 9, "uniqueOpens": 4, "uniqueClicks": 2, "opens": 99})
    this, _ = funnels.windows(NOW_MS)
    assert funnels.fetch_brevo("KEY", this, http=H()) == {"sent": 10, "delivered": 9, "opened": 4, "clicked": 2}
    assert funnels.fetch_brevo("", this, http=H()) is None


class FunnelBot:
    def __init__(self, truncated=False):
        self.posts = []
        self.slack = types.SimpleNamespace(post_message=lambda ch, t, **k: self.posts.append((ch, t)) or {"ok": True})
        self.xano = types.SimpleNamespace(enabled=True, rows=lambda t: ((USERS if t == 1 else PAYS), truncated))
        self.store = Store()


def test_funnels_are_off_by_default_and_need_a_channel(monkeypatch):
    bot = FunnelBot()
    assert funnels.run_ads(bot, NOW_MS) == "ads:off" and funnels.run_email(bot, NOW_MS) == "email:off"
    monkeypatch.setenv("WEEKLY_AD_FUNNEL", "1")
    assert funnels.run_ads(bot, NOW_MS) == "ads:off"                         # no channel yet
    monkeypatch.setenv("WEEKLY_FUNNEL_CHANNEL", TEAM)
    assert funnels.run_ads(bot, NOW_MS) == "ads:ok" and bot.posts[0][0] == TEAM
    assert funnels.run_email(bot, NOW_MS) == "email:off"                     # its own switch


def test_a_partly_read_table_posts_nothing(monkeypatch):
    monkeypatch.setenv("WEEKLY_AD_FUNNEL", "1")
    monkeypatch.setenv("WEEKLY_FUNNEL_CHANNEL", TEAM)
    bot = FunnelBot(truncated=True)
    assert funnels.run_ads(bot, NOW_MS) == "ads:truncated" and bot.posts == []


def test_meta_switch_off_means_no_network_even_with_a_token(monkeypatch):
    monkeypatch.setenv("WEEKLY_AD_FUNNEL", "1")
    monkeypatch.setenv("WEEKLY_FUNNEL_CHANNEL", TEAM)
    monkeypatch.setenv("META_ADS_TOKEN", "T")
    monkeypatch.setenv("META_AD_ACCOUNT_ID", "123")
    monkeypatch.setattr(funnels, "fetch_meta", lambda *a, **k: pytest.fail("called Meta with the switch off"))
    bot = FunnelBot()
    assert funnels.run_ads(bot, NOW_MS) == "ads:ok" and "not connected yet" in bot.posts[0][1]


def test_scheduler_posts_each_funnel_once_on_its_day(monkeypatch):
    monkeypatch.setenv("WEEKLY_AD_FUNNEL", "1")
    monkeypatch.setenv("WEEKLY_EMAIL_FUNNEL", "1")
    monkeypatch.setenv("WEEKLY_FUNNEL_CHANNEL", TEAM)
    bot = FunnelBot()
    mon = scheduler.Scheduler(bot, clock=lambda: datetime(2026, 12, 14, 15, tzinfo=timezone.utc))        # a Monday
    assert sorted(mon.tick()) == ["ads:ok", "email:ok"]
    assert len(bot.posts) == 2 and mon.tick() == []                                                         # once
    tue = scheduler.Scheduler(FunnelBot(), clock=lambda: datetime(2026, 12, 15, 15, tzinfo=timezone.utc))
    assert tue.tick() == []
    early = scheduler.Scheduler(FunnelBot(), clock=lambda: datetime(2026, 12, 14, 9, tzinfo=timezone.utc))
    assert early.tick() == []


def test_a_sweep_started_by_another_approver_goes_to_the_ops_chat_and_they_get_one_line(monkeypatch):
    import dedupe_sweep as ds
    monkeypatch.setenv("DEDUPE_SWEEP", "1")
    monkeypatch.setenv("QA_APPROVERS", f"{OWNER},UKATE")
    monkeypatch.delenv("DEDUPE_CHANNEL", raising=False)           # even with no DEDUPE_CHANNEL, the ops chat is used
    monkeypatch.setenv("OPS_CARDS_CHANNEL", DM)
    said, started = [], []
    bot = types.SimpleNamespace(post=lambda ch, t, ts, footer=True: said.append((ch, t)), sweep_start=lambda *a: started.append(a))
    assert ds.command(bot, "sweep duplicates", {"channel": TEAM, "user": "UKATE", "ts": "1"}) == "sweep:started"
    assert started[0][0] == DM and said[0][0] == TEAM and len(said) == 1 and "private chat" in said[0][1]
    said.clear()
    ds.command(bot, "sweep duplicates", {"channel": DM, "user": OWNER, "ts": "1"})
    assert "this chat" in said[0][1]


# ---- review fixes: whole-day windows, Meta version, honest failure messages, cost range -------------------------------------
def test_windows_are_seven_whole_utc_days_that_never_share_a_day():
    this, prev = funnels.windows(NOW_MS)                    # Monday 14:00 UTC
    assert this[1] - this[0] == 7 * DAY and prev[1] - prev[0] == 7 * DAY and prev[1] == this[0]
    assert this[1] % DAY == 0 and this[1] <= NOW_MS         # ends at midnight: today is not in it
    assert funnels._day(this[0]) == "2026-12-07" and funnels._day(this[1] - 1) == "2026-12-13"
    assert funnels._day(prev[0]) == "2026-11-30" and funnels._day(prev[1] - 1) == "2026-12-06"


def test_meta_and_brevo_are_asked_for_exactly_seven_inclusive_days_and_the_two_calls_do_not_overlap():
    seen = []

    class H:
        def get(self, url, **k):
            seen.append((url, k["params"]))
            return types.SimpleNamespace(status_code=200, json=lambda: {"data": []})
    this, prev = funnels.windows(NOW_MS)
    funnels.fetch_meta("T", "123", this, http=H())
    funnels.fetch_meta("T", "123", prev, http=H())
    import json as _j
    r = [_j.loads(p["time_range"]) for _, p in seen]
    assert r == [{"since": "2026-12-07", "until": "2026-12-13"}, {"since": "2026-11-30", "until": "2026-12-06"}]
    funnels.fetch_brevo("K", this, http=type("B", (), {"get": lambda s, u, **k: seen.append((u, k["params"])) or types.SimpleNamespace(status_code=200, json=lambda: {})})())
    assert seen[-1][1] == {"startDate": "2026-12-07", "endDate": "2026-12-13"}


def test_meta_version_is_a_setting_with_a_documented_default(monkeypatch):
    monkeypatch.delenv("META_API_VERSION", raising=False)
    assert config.meta_api_version() == "v25.0"
    seen = {}

    class H:
        def get(self, url, **k):
            seen["url"] = url
            return types.SimpleNamespace(status_code=200, json=lambda: {"data": []})
    this, _ = funnels.windows(NOW_MS)
    funnels.fetch_meta("T", "123", this, http=H())
    assert "/v25.0/act_123/insights" in seen["url"]
    monkeypatch.setenv("META_API_VERSION", "v26.0")
    funnels.fetch_meta("T", "123", this, http=H())
    assert "/v26.0/" in seen["url"]


def test_cost_per_sign_up_is_never_one_firm_number_when_the_low_end_is_zero():
    users = [user(1, 2, landing_page="https://x/lp/ny/"), user(2, 2, landing_page="https://x/lp/ny/")]     # no tag at all: low 0, high 2
    t = funnels.build_ads(users, [], NOW_MS, meta=({"spend": 300.0, "link_clicks": 9}, {"spend": 0.0, "link_clicks": 0}))
    assert "Sign-ups from ads: 0 to 2" in t and "Cost per sign-up: at least $150.00" in t and "$150.00 to" not in t
    t0 = funnels.build_ads([], [], NOW_MS, meta=({"spend": 300.0, "link_clicks": 9}, None))
    assert "no sign-ups matched to ads" in t0


def test_a_failed_call_says_could_not_reach_not_key_missing(monkeypatch):
    monkeypatch.setenv("WEEKLY_AD_FUNNEL", "1")
    monkeypatch.setenv("WEEKLY_EMAIL_FUNNEL", "1")
    monkeypatch.setenv("WEEKLY_FUNNEL_CHANNEL", TEAM)
    for k, v in (("AD_FUNNEL_META", "1"), ("META_ADS_TOKEN", "T"), ("META_AD_ACCOUNT_ID", "123"), ("EMAIL_FUNNEL_BREVO", "1"), ("BREVO_API_KEY", "K")):
        monkeypatch.setenv(k, v)

    class Down:
        def get(self, *a, **k):
            raise RuntimeError("down")
    bot = FunnelBot()
    assert funnels.run_ads(bot, NOW_MS, http=Down()) == "ads:ok" and funnels.run_email(bot, NOW_MS, http=Down()) == "email:ok"
    assert "could not reach Meta" in bot.posts[0][1] and "missing" not in bot.posts[0][1].split("_How")[0]
    assert "could not reach Brevo" in bot.posts[1][1] and "key is missing" not in bot.posts[1][1]
    assert "UTC" in bot.posts[0][1] and "UTC" in bot.posts[1][1]


# ---- OPS_NOTIFY_USER: one mention so the owner's phone buzzes (a bot DM does not notify) ---------------------------------------
def _mentions(slack, who=OWNER):
    return [m for m in slack.of("chat.postMessage") if f"<@{who}>" in str(m)]


def test_notify_setting_unset_or_wrong_channel_adds_nothing(monkeypatch):
    monkeypatch.delenv("OPS_NOTIFY_USER", raising=False)
    monkeypatch.setenv("OPS_CARDS_CHANNEL", DM)
    assert config.notify_mention(DM) == ""
    monkeypatch.setenv("OPS_NOTIFY_USER", OWNER)
    assert config.notify_mention(DM) == f"<@{OWNER}>"
    assert config.notify_mention(TEAM) == ""                      # never in a team channel
    monkeypatch.delenv("OPS_CARDS_CHANNEL")
    assert config.notify_mention(DM) == ""                        # no ops chat set: nothing
    monkeypatch.setenv("OPS_CARDS_CHANNEL", DM)
    monkeypatch.setenv("OPS_NOTIFY_USER", "not an id")
    assert config.notify_mention(DM) == ""


def _sweep_payloads(S, monkeypatch, n, notify):
    import dedupe_sweep as ds                                                    # noqa: F401
    go(monkeypatch)
    monkeypatch.setenv("OPS_CARDS_CHANNEL", DM)
    if notify:
        monkeypatch.setenv("OPS_NOTIFY_USER", OWNER)
    else:
        monkeypatch.delenv("OPS_NOTIFY_USER", raising=False)
    for i in range(1, n + 1):
        S.add(i, name=f"St. Mary's {i}", name2=f"St. Mark's {i}")                # identity group: needs a person
    import dedupe_sweep as ds2
    ds2.run(S.bot, S.it, DM, None, OWNER)
    return S.slack.of("chat.postMessage")


def _strip(posts):
    return json.dumps([{k: v for k, v in m.items() if k != "ts"} for m in posts], sort_keys=True).replace(f"<@{OWNER}> ", "")


def test_sweep_unset_has_no_mention_at_all(S, monkeypatch):  # noqa: F811
    off = _sweep_payloads(S, monkeypatch, 3, False)
    assert off and not _mentions(S.slack)
    assert not any("<@" in json.dumps(m) for m in off)                           # no mention anywhere, no other change in the call shape


def test_a_48_pair_sweep_mentions_once_per_batch_plus_the_summary(S, monkeypatch):  # noqa: F811
    import math
    import dedupe_sweep as ds
    posts = _sweep_payloads(S, monkeypatch, 48, True)
    ms = _mentions(S.slack)
    assert len(ms) == 2 and len(ms) <= math.ceil(48 / ds.PER_MESSAGE) + 1                      # the summary + the first message that needs a decision
    summary = [m for m in posts if "sweep" in m["text"].lower() and not m.get("blocks")][0]
    assert summary["text"].startswith(f"<@{OWNER}> ")
    first_review = [m for m in ms if m.get("blocks")][0]
    assert first_review["text"].startswith(f"<@{OWNER}> ") and f"<@{OWNER}>" in first_review["blocks"][0]["text"]["text"]
    assert not S.slack.of("chat.update") and not S.slack.of("chat.postEphemeral") or not [
        u for u in S.slack.of("chat.update") + S.slack.of("chat.postEphemeral") if f"<@{OWNER}>" in str(u)]


def test_a_quiet_sweep_with_nothing_found_does_not_mention(S, monkeypatch):  # noqa: F811
    posts = _sweep_payloads(S, monkeypatch, 0, True)
    assert not _mentions(S.slack) and posts


def test_the_weekly_dedupe_head_gets_the_mention_and_the_cards_and_unset_do_not(monkeypatch, tmp_path):
    def run(notify):
        monkeypatch.setenv("DEDUPE_CHANNEL", DM)
        monkeypatch.setenv("OPS_CARDS_CHANNEL", DM)
        if notify:
            monkeypatch.setenv("OPS_NOTIFY_USER", OWNER)
        else:
            monkeypatch.delenv("OPS_NOTIFY_USER", raising=False)
        slack, store = RecSlack(), Store(tmp_path / f"w{notify}.json")
        props = [merge_proposal(store), store.create("merge", "T2", "w", "y", "n", {"survivor": "V7", "losers": ["V8"], "counts": {}}, key="k2")]
        monkeypatch.setattr("dedupe.scan", lambda *a, **k: {"proposals": props, "groups": 2, "note": ""})
        bot = types.SimpleNamespace(slack=slack, store=store, xano=types.SimpleNamespace(enabled=True))
        scheduler.run_dedupe(bot, mode="weekly", max_cards=5)
        return slack.of("chat.postMessage")
    on, off = run(True), run(False)
    assert len([m for m in on if f"<@{OWNER}>" in str(m)]) == 1 and f"<@{OWNER}>" in on[0]["text"]
    assert not [m for m in off if f"<@{OWNER}>" in str(m)]
    assert len(on) == len(off)


def test_auto_merge_summary_mentions_on_first_post_only_and_a_team_channel_never(A, monkeypatch):  # noqa: F811
    from test_merge_auto_1129 import on as auto_on, make_cards
    auto_on(monkeypatch)
    monkeypatch.setenv("OPS_CARDS_CHANNEL", DM)
    monkeypatch.setenv("OPS_NOTIFY_USER", OWNER)
    ids = make_cards(A, 2)
    A.auto().run(ids, DM)
    summ = [m for m in A.slack.of("chat.postMessage") if "Automatic merges" in m["text"]]
    assert len(summ) == 1 and summ[0]["text"].startswith(f"<@{OWNER}> ") and f"<@{OWNER}>" in summ[0]["blocks"][0]["text"]["text"]
    A.auto().summary(None, None)                                                 # a redraw is an edit: no new mention anywhere
    assert all(f"<@{OWNER}>" not in str(u) or "Automatic merges" not in str(u) or False for u in A.slack.of("chat.update")) or \
        not [u for u in A.slack.of("chat.update") if f"<@{OWNER}>" in str(u)]


def test_auto_merge_summary_in_a_team_channel_has_no_mention(A, monkeypatch):  # noqa: F811
    from test_merge_auto_1129 import on as auto_on, make_cards
    auto_on(monkeypatch)
    monkeypatch.setenv("OPS_CARDS_CHANNEL", DM)                                  # the ops chat is somewhere else
    monkeypatch.setenv("OPS_NOTIFY_USER", OWNER)
    A.auto().run(make_cards(A, 1), CH)
    assert not _mentions(A.slack)


def test_standalone_dup_pdf_card_mentions_and_auto_hide_edit_does_not(tmp_path, monkeypatch):
    import dup_pdf_proposals as dp
    from test_dup_pdf_proposals import FakeDrive, FakeXano, RecSlack as PdfSlack, pc, row
    import drive_ro
    monkeypatch.setattr(drive_ro, "get", lambda: FakeDrive())
    monkeypatch.setenv("DUP_PDF_PROPOSALS_SLACK", "1")
    monkeypatch.setenv("DUP_PDF_PROPOSALS_CHANNEL", DM)
    monkeypatch.setenv("OPS_CARDS_CHANNEL", DM)
    monkeypatch.setattr(dp, "live_rows", lambda vid: [row(1), row(2, assign="Supplemental 1")])
    def run(notify):
        if notify:
            monkeypatch.setenv("OPS_NOTIFY_USER", OWNER)
        else:
            monkeypatch.delenv("OPS_NOTIFY_USER", raising=False)
        slack = PdfSlack()
        b = dp.DupPdfProposals(slack, FakeXano([row(1), row(2, assign="Supplemental 1")]), store=Store(tmp_path / f"{notify}.json"), price_counts=pc({}))
        b.poll()
        return slack.of("chat.postMessage")
    on, off = run(True), run(False)
    assert on and len(on) == len(off)
    assert len(_mentions(type("X", (), {"of": lambda self, k: on})())) == 1
    assert not _mentions(type("X", (), {"of": lambda self, k: off})())


@pytest.fixture(autouse=True)
def _reset_gate():
    config._GATE["t"] = 0.0
    yield


def test_a_275_group_sweep_mentions_at_most_twice(S, monkeypatch):  # noqa: F811
    import dedupe_sweep as ds
    go(monkeypatch)
    monkeypatch.setenv("OPS_CARDS_CHANNEL", DM)
    monkeypatch.setenv("OPS_NOTIFY_USER", OWNER)
    groups = {f"k{i}": {"label": f"g{i}", "all": False, "pids": ["p"], "more": 0, "msgs": [{"pids": ["p"]}],
                        "pairs": {"p": {"row": "r", "shown": True}}} for i in range(275)}
    ds.post_review(S.it, DM, None, "sid", groups)
    posts = S.slack.of("chat.postMessage")
    assert len(posts) == 275 and len(_mentions(S.slack)) == 1                    # plus the summary = 2 for the whole sweep


def test_a_channel_destination_never_gets_a_mention_even_when_it_is_the_ops_channel(monkeypatch):
    monkeypatch.setenv("OPS_NOTIFY_USER", OWNER)
    for ch in (TEAM, "G012345678"):
        monkeypatch.setenv("OPS_CARDS_CHANNEL", ch)
        assert config.notify_mention(ch) == "" and config.notify_gate(ch) is False
    monkeypatch.setenv("OPS_CARDS_CHANNEL", DM)
    assert config.notify_mention(DM) != ""


def test_standalone_cards_and_auto_hides_share_one_mention_per_30_minutes(monkeypatch):
    import time
    monkeypatch.setenv("OPS_NOTIFY_USER", OWNER)
    monkeypatch.setenv("OPS_CARDS_CHANNEL", DM)
    t = [1_000_000.0]
    monkeypatch.setattr(time, "time", lambda: t[0])
    assert config.notify_gate(DM) is True
    assert [config.notify_gate(DM) for _ in range(20)] == [False] * 20           # a burst: only the first carries it
    t[0] += 29 * 60
    assert config.notify_gate(DM) is False
    t[0] += 2 * 60
    assert config.notify_gate(DM) is True
