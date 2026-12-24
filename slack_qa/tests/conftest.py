"""slack_qa tests: put slack_qa/ on sys.path (the service runs as `cd slack_qa && uvicorn app:app`)
and give every test a fresh STATE_DIR plus a known Slack signing secret."""
import pathlib
import sys

import pytest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent))


@pytest.fixture(autouse=True)
def _env(tmp_path, monkeypatch):
    monkeypatch.setenv("STATE_DIR", str(tmp_path))
    monkeypatch.setenv("SLACK_SIGNING_SECRET", "test-signing-secret")
    monkeypatch.setenv("SLACK_BOT_TOKEN", "test-bot-token")
    monkeypatch.delenv("GITHUB_TOKEN", raising=False)
    for k in ("QA_ENABLED", "QA_DEFAULT_MUTED", "QA_DAILY_USD", "QA_SCAN_THRESHOLD", "QA_CHANNEL_HOURLY"):
        monkeypatch.delenv(k, raising=False)


@pytest.fixture(autouse=True)
def _merge_checks_inline(monkeypatch):
    """The background price queue runs inline, and Re-check doesn't wait out the endpoint's planning time."""
    import merge_checks
    monkeypatch.setenv("XANO_MERGE_RECHECK_GRACE", "0")
    monkeypatch.setattr(merge_checks, "submit", lambda fn: fn())


@pytest.fixture(autouse=True)
def _merge_queue_env(monkeypatch):
    """Merges may start at any wall-clock time in tests (test_merge_queue.py sets the quiet windows and the clock itself).
    Its own name: several test modules override a fixture called _env."""
    monkeypatch.setenv("MERGE_QUIET_WINDOWS", "off")
    monkeypatch.delenv("MERGE_HOLD", raising=False)
    monkeypatch.setenv("MERGE_QUEUE", "1")           # the queue is off by default now; its tests switch it on
    monkeypatch.setenv("MERGE_QUEUE_VERIFY", "0")    # no real checker subprocess; test_merge_queue_verify.py turns it on with a fake


@pytest.fixture(autouse=True)
def _undo_readback_stub(request, monkeypatch):
    """The undo read-back (owner QA 2026-12-13, D1) reads live Xano rows; the older suites have no rows to read, so it confirms here.
    Tests of the read-back itself carry @pytest.mark.real_readback and run the real one."""
    if request.node.get_closest_marker("real_readback"):
        return
    import interactions
    monkeypatch.setattr(interactions.Interactions, "_undo_confirmed", lambda self, p: (True, ""))


@pytest.fixture(autouse=True)
def _live_identity_stub(request, monkeypatch):
    """The merge-time identity check (owner QA 2026-12-13, N3) reads live Xano rows; older suites have none, so it passes here.
    Tests of it carry @pytest.mark.real_identity."""
    if request.node.get_closest_marker("real_identity"):
        return
    import interactions
    monkeypatch.setattr(interactions.Interactions, "_live_identity", lambda self, pl: "")


def pytest_configure(config):
    config.addinivalue_line("markers", "real_readback: run the real undo read-back instead of the default stub")
    config.addinivalue_line("markers", "real_identity: run the real merge-time identity check instead of the default stub")
