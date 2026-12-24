"""BOT_DM_COMMANDS (owner 2026-12-13): an approver's one-to-one DM with the bot is handled like a mention. Off = today's behaviour."""
import pytest

from bot import Bot, should_ignore
from fakes import FakeClaude, FakeKnowledge, FakeSlack, msg
from state import RateLimiter, State

OWNER = "U05UJMCHUV6"
DMCH = "D098L487ZNZ"


@pytest.fixture
def bot(tmp_path, monkeypatch):
    monkeypatch.setenv("QA_APPROVERS", OWNER)
    monkeypatch.setenv("DEDUPE_SWEEP", "1")
    monkeypatch.setenv("OPS_CARDS_CHANNEL", DMCH)
    b = Bot(slack=FakeSlack(), claude=FakeClaude(), state=State(tmp_path / "s.json"), limiter=RateLimiter(), github=None, know=FakeKnowledge)
    b.started = []
    b.sweep_start = lambda *a: b.started.append(a)
    return b


def dm(text="sweep duplicates", user=OWNER, ctype="im", ts="1700000000.000100", **extra):
    p = msg(text, user=user, channel=DMCH, channel_type=ctype, ts=ts, **extra)
    return p


def test_off_everything_in_a_dm_is_ignored_as_today(bot, monkeypatch):
    monkeypatch.delenv("BOT_DM_COMMANDS", raising=False)
    assert bot.handle(dm()) == "ignored:dm"
    assert bot.started == [] and should_ignore(dm()["event"], "UBOT") == "dm"


def test_on_an_approver_dm_starts_the_sweep_with_or_without_a_mention(bot, monkeypatch):
    monkeypatch.setenv("BOT_DM_COMMANDS", "1")
    assert bot.handle(dm("sweep duplicates", ts="1.1")) == "sweep:started"
    assert bot.handle(dm("<@UBOT> sweep duplicates", ts="1.2")) == "sweep:started"
    assert len(bot.started) == 2 and bot.started[0][0] == DMCH


def test_on_a_non_approver_dm_is_ignored(bot, monkeypatch):
    monkeypatch.setenv("BOT_DM_COMMANDS", "1")
    assert bot.handle(dm(user="UOTHER")) == "ignored:dm" and bot.started == []


def test_on_a_group_dm_is_ignored_even_for_the_owner(bot, monkeypatch):
    monkeypatch.setenv("BOT_DM_COMMANDS", "1")
    assert bot.handle(dm(ctype="mpim")) == "ignored:dm" and bot.started == []


@pytest.mark.parametrize("extra", [{"bot_id": "B1"}, {"bot_profile": {"id": "B1"}}])
def test_on_a_bot_message_is_ignored(bot, monkeypatch, extra):
    monkeypatch.setenv("BOT_DM_COMMANDS", "1")
    assert bot.handle(dm(**extra)) == "ignored:bot-message" and bot.started == []


def test_on_the_same_message_twice_is_handled_once(bot, monkeypatch):
    monkeypatch.setenv("BOT_DM_COMMANDS", "1")
    assert bot.handle(dm(ts="5.5")) == "sweep:started"
    assert bot.handle(dm(ts="5.5")) == "ignored:dm-duplicate"
    assert len(bot.started) == 1


def test_the_channel_path_is_unchanged_when_on(bot, monkeypatch):
    monkeypatch.setenv("BOT_DM_COMMANDS", "1")
    assert should_ignore({"user": "U1", "channel": "C1"}, "UBOT") is None
