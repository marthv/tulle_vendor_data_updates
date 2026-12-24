"""Owner 2026-11-28: 'look up user tchuolam@gmail.com' failed. Emails copied out of Slack can carry invisible
characters, a no-break space or a trailing full stop. Offline."""
import pytest

import customer_lookup as cl


@pytest.mark.parametrize("t", [
    "look up user tchuolam@gmail.com",
    "look up user tchuolam@gmail.com\u200b",
    "look up user\xa0tchuolam@gmail.com",
    "look up user tchuolam@gmail.com.",
    "look up user <mailto:tchuolam@gmail.com|tchuolam@gmail.com>",
    "look up user <mailto:tchuolam@gmail.com|tchuolam@gmail.com>\ufeff",
    "look up \u2060tchuolam@gmail.com",
])
def test_email_variants_parse(t):
    assert cl.parse(t) == {"email": "tchuolam@gmail.com"}


def test_user_id_still_parses():
    assert cl.parse("look up user 21821") == {"user_id": 21821}
    assert cl.parse("what does user 21821 see?") == {"user_id": 21821}


def test_not_a_lookup_unchanged():
    assert cl.parse("what changed in pricing last week") is None
