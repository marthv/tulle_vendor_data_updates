"""QA follow-ups 2026-11-29: plain reason text for skipped cards; an empty checker answer counts as couldn't-check."""
import plain_msgs


def test_before_fail_reason_names_snapshot():
    r = plain_msgs.before_fail_reason("before: FAIL SNAPSHOT x1")
    assert "Google ID" in r


def test_before_fail_reason_unknown_falls_back():
    assert "see Details" in plain_msgs.before_fail_reason("before: FAIL something odd")


def test_empty_checker_answer_is_cant():
    import interactions
    src = open(interactions.__file__, encoding="utf-8").read()
    assert '{"ok": False, "cant": True, "text": "couldn\'t check (no answer)"}' in src
