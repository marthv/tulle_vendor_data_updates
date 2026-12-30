"""The one fix round after the 2026-12-29 check, one test per item. Fakes only; names and addresses are made up."""
import pytest
from test_detractor_reply_1229 import (FEEDBACK, ROOT_TS, Sender, Slack, Xano, drafted, replies, switches, tap,  # noqa: F401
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
    s, r = drafted(xano=Xano(comment="purple zebra orchard never listed"))
    saved = r.store.path.read_text()
    assert "purple zebra orchard never" not in saved and '"words"' not in saved and '"user_id"' not in saved


@pytest.mark.parametrize("action", [detractor.ACT_APPROVE, detractor.ACT_CHANGE, detractor.ACT_REJECT])
@pytest.mark.parametrize("channel,thread", [(FEEDBACK, "1798999999.000100"), (FEEDBACK, None), ("C0OTHER", ROOT_TS)])
def test_c_a_tap_from_another_thread_does_nothing(action, channel, thread):
    s, r = drafted()
    assert r.click(action, "7|1", "UDES", channel, "1798560001.1", thread) == "detractor:missing"
    assert r.sender.sent == [] and r.store.get("7")["status"] == "drafted"
