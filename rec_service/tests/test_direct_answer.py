"""REC_DIRECT_ANSWER (2026-12-07): off = the prompt is byte-for-byte what it was; on = ANSWER FIRST appended last."""
import importlib
import agent
import config


def _prompt(monkeypatch, on):
    monkeypatch.setattr(config, "DIRECT_ANSWER", on)
    return agent.system_prompt()


def test_flag_default_off():
    assert config.DIRECT_ANSWER is False


def test_off_prompt_has_no_rules(monkeypatch):
    assert "ANSWER FIRST" not in _prompt(monkeypatch, False)


def test_on_appends_last_and_keeps_everything_else(monkeypatch):
    off, on = _prompt(monkeypatch, False), _prompt(monkeypatch, True)
    assert on.startswith(off)
    assert on.endswith(agent.DIRECT_ANSWER_RULES)
    assert "never estimate it yourself" in on


def test_rules_do_not_frame_price_or_invent():
    t = agent.DIRECT_ANSWER_RULES.lower()
    assert "good price" not in t and "bargain" not in t and "the planner" not in t
