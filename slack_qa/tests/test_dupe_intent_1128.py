"""Owner 2026-11-28: 'can you give me a duplicate pair that you think i can merge' was refused by the Q&A.
Asking FOR duplicate suggestions now reaches the scan and posts cards. Offline."""
import pytest

from test_v2_qa import OWNER, RecSlack


def _bot(monkeypatch, seen):
    from bot import Bot
    from fakes import FakeClaude
    from state import RateLimiter, State
    import scheduler
    monkeypatch.setenv("DEDUPE_CHANNEL", "CDEDUPE")
    monkeypatch.setenv("DEDUPE_ONDEMAND_COOLDOWN_MIN", "0")

    def fake(bot, mode=None, max_cards=None):
        seen.append(max_cards)
        return "dedupe:ran"
    monkeypatch.setattr(scheduler, "run_dedupe", fake)
    return Bot(slack=RecSlack(), claude=FakeClaude(), state=State(), limiter=RateLimiter(), github=object(), xano=object())


@pytest.mark.parametrize("q,n", [
    ("can you give me a duplicate pair that you think i can merge", 1),
    ("show me some duplicates", 5),
    ("any duplicates I should merge?", 5),
    ("what can I merge?", 1),
    ("suggest a dupe", 1),
    ("give me 3 duplicates", 3),
    ("scan duplicates 10", 10),          # unchanged
])
def test_asks_for_duplicates_reach_the_scan(monkeypatch, q, n):
    seen = []
    b = _bot(monkeypatch, seen)
    assert b.capabilities(q, {"channel": "C1", "ts": "1.1", "user": OWNER}) == "dedupe:ran"
    assert seen == [n]


def test_plain_scan_still_only_counts(monkeypatch):
    seen = []
    b = _bot(monkeypatch, seen)
    b.capabilities("scan duplicates", {"channel": "C1", "ts": "1.1", "user": OWNER})
    assert seen == [0]


@pytest.mark.parametrize("q", ["any duplicate charges on stripe?", "show me duplicate accounts",
                               "why did the pricing change last week", "give me a summary of experiments"])
def test_not_a_vendor_duplicate_request(monkeypatch, q):
    seen = []
    b = _bot(monkeypatch, seen)
    out = b.capabilities(q, {"channel": "C1", "ts": "1.1", "user": OWNER})
    assert not seen and not str(out or "").startswith("dedupe")


def test_cap_words_keeps_bullets():
    from bot import cap_words
    t = "Five tests are open.\n• *Planner context-first* - review Dec 1\n• *Welcome subject* - review Dec 26"
    assert cap_words(t) == t
    long = "Answer.\n" + "\n".join("• *Item %d* word word word word word" % i for i in range(60))
    out = cap_words(long, 40)
    assert out.count("\n") >= 3 and out.endswith("...") and len(out.split()) <= 41


def test_answer_instructions_ask_for_human_format():
    from llm import ANSWER_INSTRUCTIONS
    assert "bullet" in ANSWER_INSTRUCTIONS and "never a raw id" in ANSWER_INSTRUCTIONS and "Dec 1" in ANSWER_INSTRUCTIONS
