"""Owner 2026-11-29: every message that sends the owner to a card carries a clickable link to it (built from the card's stored
channel + ts; 'card not found' when unknown)."""
import re

import merge_lists as ml
import plain_msgs as pm
from test_merge_lists import L, lst  # noqa: F401 - reuse the list fixtures
from test_pdf_dupes import live  # noqa: F401

CARD = {"id": "c1", "channel": "C0AM123ABC", "ts": "1764400000.123456", "title": "Calamigos Ranch listed 2 times"}
URL = "https://tulletogether.slack.com/archives/C0AM123ABC/p1764400000123456"
LINK = f"<{URL}|Open the Calamigos Ranch card>"
WELL = re.compile(r"<https://tulletogether\.slack\.com/archives/[CGD][A-Z0-9]+/p\d{16}(\?thread_ts=\d+\.\d+&cid=[A-Z0-9]+)?\|Open the [^<>|]+ card>")


def test_card_link_is_well_formed_from_stored_channel_and_ts():
    assert pm.card_link(CARD, "Calamigos Ranch") == LINK
    assert WELL.fullmatch(pm.card_link(CARD, "Calamigos Ranch"))


def test_card_link_thread_reply_adds_thread_ts():
    l = pm.card_link(dict(CARD, thread_ts="1764399999.000100"), "X")
    assert f"{URL}?thread_ts=1764399999.000100&cid=C0AM123ABC|Open the X card>" in l and WELL.fullmatch(l)


def test_card_link_unknown_ts_says_card_not_found_never_a_dead_link():
    for p in (None, {}, {"channel": "C0AM123ABC"}, {"ts": "1.2"}, {"channel": "C0AM123ABC", "ts": "garbage"}, {"channel": "x y", "ts": "1.2"}):
        assert pm.card_link(p, "X") == "(card not found)"


def test_every_message_keeps_its_plain_wording_and_adds_the_link():
    fixed = [
        (pm.paused_after("Calamigos Ranch", {"fails": ["COUNTER x1"]}, []), lambda l: pm.paused_after("Calamigos Ranch", {"fails": ["COUNTER x1"]}, [], l)),
        (pm.paused_cant_check("A", "xano down"), lambda l: pm.paused_cant_check("A", "xano down", l)),
        (pm.paused_ended("A", "partial"), lambda l: pm.paused_ended("A", "partial", l)),
        (pm.paused_restart_before("A"), lambda l: pm.paused_restart_before("A", l)),
        (pm.paused_restart_after("A"), lambda l: pm.paused_restart_after("A", l)),
        (pm.paused_list_item("L", 3, "A"), lambda l: pm.paused_list_item("L", 3, "A", "", l)),
        (pm.skipped_before("A", "why"), lambda l: pm.skipped_before("A", "why", l)),
    ]
    for old, new in fixed:
        with_link = new(LINK)
        assert old in with_link and LINK in with_link, with_link               # nothing removed, link added
        assert WELL.search(with_link)
        assert new("(card not found)").endswith("(card not found)")           # fallback text instead of a dead link
        assert old == new("")                                                  # no link given: wording unchanged


def test_skip_note_and_result_line_links():
    assert LINK in ml.before_fail_card_note("A", {"text": "FAIL", "fails": []}, LINK)
    run = {"name": "N", "items": [{"status": "skipped", "reason": "needs a person: price changed", "survivor": "V9", "card": "c1"},
                                  {"status": "skipped", "reason": "needs a person: price changed", "survivor": "V8", "card": "gone"}]}
    ml.PRICE_REASONS = set(ml.PRICE_REASONS) | {"needs a person: price changed"}
    t = ml.result_text(run, lambda i: LINK if i["card"] == "c1" else "(card not found)")
    assert LINK in t and "V9 (price changed)" in t and "(card not found)" in t
    assert ml.result_text(run).count("slack.com") == 0                       # callers without a resolver are unchanged


def test_after_fail_pause_in_slack_has_a_link_to_the_card(L):
    l = lst(n=2)
    L.all_rows(l)
    L.chk.after = lambda bid, n, payload: {"ok": False, "text": "after the merge: FAIL", "fails": ["COUNTER x1"], "warns": [], "n_warns": 0}
    ts = L.post_card(l)
    L.approve(ts, "t-list")
    msgs = str([m for m in L.slack.of("chat.postMessage") + L.slack.of("chat.postBlocks") if "Merge queue paused" in str(m)])
    assert "Look at the card" in msgs and "https://tulletogether.slack.com/archives/" in msgs and "|Open the " in msgs
    assert "a row count is not what the merge predicted" in msgs
