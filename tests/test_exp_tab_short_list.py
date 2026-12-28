"""The short Experiments list (owner 2026-12-28): A/B tests and Feature usage, one row each, behind
EXP_TAB_SIMPLE (default on). Off = the tab as it was."""
import datetime as dt
import json
import os
import re
import sys

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from experiments_ui import short_list as sl  # noqa: E402

TODAY = dt.date(2026, 12, 28)
BOARD = "https://mixpanel.com/project/3963130/app/boards#id=11722685"


def _registry():
    with open(os.path.join(ROOT, "experiments", "experiment_log.json"), encoding="utf-8") as f:
        return json.load(f)


def _all_rows(groups):
    return groups["ab"] + groups["usage"] + groups["ended"]


# ── the real files ──────────────────────────────────────────────────────────────────────────
def test_current_registry_renders_and_every_live_entry_shows_once():
    reg = _registry()
    groups = sl.build_groups(reg, sl.load_usage_rows(), today=TODAY)
    page = sl.render_html(groups)
    assert "A/B tests" in page and "Feature usage" in page
    ids = [r["id"] for r in _all_rows(groups)]
    assert len(ids) == len(set(ids))
    live = [e["id"] for e in reg["experiments"] if e.get("status") == "live"]
    assert live and all(ids.count(i) == 1 for i in live)
    shown_live = {r["id"] for r in groups["ab"] + groups["usage"]}
    assert set(live) <= shown_live
    for r in _all_rows(groups):
        assert page.count(">" + sl.html.escape(r["name"]) + "<") == 1, r["id"]


def test_filled_lines_are_short_and_dated():
    rows = [e for e in _registry()["experiments"] if "one_line_test" in e or "one_line_result" in e]
    rows += sl.load_usage_rows()
    assert rows
    for e in rows:
        assert e.get("kind") in ("ab", "usage"), e.get("id")
        assert 0 < len(e["one_line_test"]) < 140, e.get("id")
        assert 0 < len(e["one_line_result"]) < 160, e.get("id")
        assert re.fullmatch(r"\d{4}-\d\d-\d\d", e["result_as_of"]), e.get("id")
        url = e.get("mixpanel_url")
        assert url is None or sl.safe_mixpanel_url(url) == url, e.get("id")
        for k in ("one_line_test", "one_line_result", "plain_name", "report_source"):
            assert "@" not in str(e.get(k) or ""), e.get("id")      # public repository: no addresses


def test_every_live_registry_entry_has_its_two_lines():
    for e in _registry()["experiments"]:
        if e.get("status") == "live":
            assert e.get("one_line_test") and e.get("one_line_result") and e.get("result_as_of"), e["id"]


def test_usage_file_rows_have_an_id_and_a_name():
    rows = sl.load_usage_rows()
    assert rows and all(r.get("id") and r.get("plain_name") for r in rows)
    assert len({r["id"] for r in rows}) == len(rows)


def test_switched_off_test_sits_on_the_paused_line_with_its_board():
    groups = sl.build_groups(_registry(), [], today=TODAY)
    row = next(r for r in groups["ended"] if r["id"] == "EXP-2026-12-assistant-free-3")
    assert "Switched off 12-28" in row["result"] and row["url"].endswith("#id=11723947")
    assert all(r["id"] != row["id"] for r in groups["ab"] + groups["usage"])


# ── missing or bad data never crashes ───────────────────────────────────────────────────────
def test_entry_without_the_new_fields_shows_name_and_no_summary_yet():
    reg = {"experiments": [{"id": "EXP-X", "status": "live", "plain_name": "Plain X", "name": "Long X: detail"},
                           {"id": "EXP-Y", "status": "live", "name": "Name Y (with a bracket)",
                            "assignment": {"type": "split"}}]}
    groups = sl.build_groups(reg, [], today=TODAY)
    assert [r["name"] for r in groups["usage"]] == ["Plain X"]
    assert [r["name"] for r in groups["ab"]] == ["Name Y"]          # a split with no `kind` is an A/B test
    page = sl.render_html(groups)
    assert page.count(sl.NO_SUMMARY) == 2 and page.count(sl.NO_REPORT) == 2 and "<a " not in page


def test_one_line_missing_says_no_summary_yet_for_that_line_only():
    reg = {"experiments": [{"id": "A", "status": "live", "name": "A", "one_line_test": "Does it work?"}]}
    page = sl.render_html(sl.build_groups(reg, [], today=TODAY))
    assert "Does it work?" in page and page.count(sl.NO_SUMMARY) == 1


@pytest.mark.parametrize("reg", [None, {}, [], "x", {"experiments": None}, {"experiments": "x"},
                                 {"experiments": [None, 3, "s", [], {}]},
                                 {"experiments": [{"status": "live"}]},
                                 {"experiments": [{"id": 5, "status": "live", "name": None, "kind": 7,
                                                   "one_line_test": ["x"], "one_line_result": {"a": 1},
                                                   "result_as_of": "soon", "mixpanel_url": 12,
                                                   "assignment": "split", "report_source": None}]}])
def test_bad_shapes_never_raise(reg):
    for usage in (None, [], [None, 4, {}], "x" if False else [{"kind": "ab"}]):
        sl.render_html(sl.build_groups(reg, usage, today=TODAY))


def test_missing_or_broken_usage_file_gives_no_rows(tmp_path):
    assert sl.load_usage_rows(str(tmp_path / "nope.json")) == []
    bad = tmp_path / "bad.json"
    bad.write_text("{not json", encoding="utf-8")
    assert sl.load_usage_rows(str(bad)) == []
    odd = tmp_path / "odd.json"
    odd.write_text('{"rows": "x"}', encoding="utf-8")
    assert sl.load_usage_rows(str(odd)) == []


# ── links ───────────────────────────────────────────────────────────────────────────────────
@pytest.mark.parametrize("url", [
    "https://mixpanel.com/project/3963130/app/boards#id=11722685",
    "https://mixpanel.com/project/3963130/view/4458885/app/experiments/4030820c-2c43-42e6-851a-2c61596a03a1",
    "https://mixpanel.com/project/3963130/view/4458885/app/insights#abc",
])
def test_good_links_pass(url):
    assert sl.safe_mixpanel_url(url) == url


@pytest.mark.parametrize("url", [
    None, "", 5, ["https://mixpanel.com/project/3963130/app/boards"],
    "http://mixpanel.com/project/3963130/app/boards#id=1",                # not https
    "https://mixpanel.com/project/1234567/app/boards#id=1",               # another project
    "https://mixpanel.com/project/39631300/app/boards#id=1",              # another project, same prefix
    "https://mixpanel.com/project/3963130",                               # no page inside the project
    "https://evil.example/project/3963130/app/boards#id=1",
    "https://mixpanel.com.evil.example/project/3963130/app/boards",
    "https://evil.example/?https://mixpanel.com/project/3963130/app/boards",
    "https://mixpanel.com@evil.example/project/3963130/app/boards",
    "https://eu.mixpanel.com/project/3963130/app/boards",
    "https://mixpanel.com:8443/project/3963130/app/boards",
    "https://mixpanel.com\\@evil.example/project/3963130/app/boards",
    "javascript:alert(1)//mixpanel.com/project/3963130/",
    "//mixpanel.com/project/3963130/app/boards",
    "https://mixpanel.com/project/3963130/app/boards id=1",
    "https://docs.google.com/spreadsheets/d/abc",
    "https://mixpanel.com/project/3963130/../999/app/boards#id=1",          # resolves to another project
    "https://mixpanel.com/project/3963130/%2e%2e/999/app/boards#id=1",
    "https://mixpanel.com/project/3963130/%2E%2E/999/app/boards#id=1",
])
def test_bad_links_are_not_links(url):
    assert sl.safe_mixpanel_url(url) is None
    reg = {"experiments": [{"id": "A", "status": "live", "name": "A", "one_line_test": "t", "one_line_result": "r",
                            "mixpanel_url": url}]}
    page = sl.render_html(sl.build_groups(reg, [], today=TODAY))
    assert "<a " not in page and "href" not in page and sl.NO_REPORT in page


def test_link_opens_in_a_new_tab_and_a_source_without_a_link_is_named():
    reg = {"experiments": [
        {"id": "A", "status": "live", "name": "A", "kind": "ab", "one_line_test": "t", "one_line_result": "r",
         "result_as_of": "2026-12-27", "mixpanel_url": BOARD},
        {"id": "B", "status": "live", "name": "B", "kind": "usage", "one_line_test": "t", "one_line_result": "r",
         "report_source": "Brevo"}]}
    page = sl.render_html(sl.build_groups(reg, [], today=TODAY))
    assert page.count("<a ") == 1
    assert f'href="{sl.html.escape(BOARD, quote=True)}" target="_blank" rel="noopener noreferrer"' in page
    assert "Read in Brevo (no link)" in page and "(as of 2026-12-27)" in page


def test_text_is_escaped():
    reg = {"experiments": [{"id": "A", "status": "live", "name": "<b>N</b>", "kind": "ab",
                            "one_line_test": "<script>x()</script>", "one_line_result": 'a "q" & <i>',
                            "report_source": "<img src=x>"}]}
    page = sl.render_html(sl.build_groups(reg, [], today=TODAY))
    assert "<script>x" not in page and "<b>N" not in page and "<img" not in page and "<i>" not in page
    assert "&lt;script&gt;" in page


# ── grouping ────────────────────────────────────────────────────────────────────────────────
def test_not_live_entries_stay_out_unless_marked_and_recent():
    reg = {"experiments": [
        {"id": "OLD", "status": "shipped", "name": "Old"},                                     # no kind: out
        {"id": "REC", "status": "reverted", "name": "Recent", "kind": "ab", "result_as_of": "2026-12-20",
         "one_line_result": "Switched off."},
        {"id": "STALE", "status": "reverted", "name": "Stale", "kind": "ab", "result_as_of": "2026-11-01"},
        {"id": "NODATE", "status": "shelved", "name": "No date", "kind": "usage"},
        {"id": "PLAN", "status": "planned", "name": "Planned"}]}
    groups = sl.build_groups(reg, [], today=TODAY)
    assert [r["id"] for r in groups["ended"]] == ["REC"] and not groups["ab"] and not groups["usage"]


def test_usage_file_row_never_doubles_a_registry_row():
    reg = {"experiments": [{"id": "A", "status": "live", "name": "From the registry", "kind": "usage"}]}
    groups = sl.build_groups(reg, [{"id": "A", "plain_name": "From the file", "kind": "usage"},
                                   {"id": "B", "plain_name": "Only in the file", "kind": "usage"}], today=TODAY)
    assert [r["name"] for r in groups["usage"]] == ["From the registry", "Only in the file"]


# ── the switch ──────────────────────────────────────────────────────────────────────────────
@pytest.mark.parametrize("value,on", [(None, True), ("1", True), ("on", True), ("", True), ("0", False),
                                       ("off", False), ("OFF", False), ("false", False), (" no ", False)])
def test_switch_values(value, on):
    assert sl.simple_on({} if value is None else {sl.ENV_FLAG: value}) is on


class _FakeSt:
    """Records every Streamlit call the short-list wiring makes."""

    def __init__(self, toggle=False):
        self.calls, self._toggle = [], toggle

    def markdown(self, body, **kw):
        self.calls.append(("markdown", body, kw))

    def caption(self, body, **kw):
        self.calls.append(("caption", body, kw))

    def toggle(self, label, **kw):
        self.calls.append(("toggle", label, kw))
        return self._toggle


@pytest.fixture()
def tab(monkeypatch):
    pytest.importorskip("streamlit")
    pytest.importorskip("altair")
    import experiments_tab
    return experiments_tab


def test_switch_off_draws_nothing_and_falls_through(tab, monkeypatch):
    fake = _FakeSt()
    monkeypatch.setattr(tab, "st", fake)
    monkeypatch.setenv(sl.ENV_FLAG, "0")
    assert tab._short_list_first(None) is False and fake.calls == []


def test_switch_on_draws_the_list_and_stops_until_details_is_open(tab, monkeypatch):
    monkeypatch.delenv(sl.ENV_FLAG, raising=False)
    fake = _FakeSt(toggle=False)
    monkeypatch.setattr(tab, "st", fake)
    assert tab._short_list_first(None) is True
    assert [c[0] for c in fake.calls] == ["markdown", "toggle"]
    assert "A/B tests" in fake.calls[0][1] and fake.calls[0][2] == {"unsafe_allow_html": True}
    fake = _FakeSt(toggle=True)
    monkeypatch.setattr(tab, "st", fake)
    assert tab._short_list_first(None) is False                 # Details open: the full tab follows


def test_deep_link_skips_the_short_list(tab, monkeypatch):
    monkeypatch.delenv(sl.ENV_FLAG, raising=False)
    fake = _FakeSt()
    monkeypatch.setattr(tab, "st", fake)
    assert tab._short_list_first("EXP-2026-12-price-anchors") is False and fake.calls == []


def test_a_broken_short_list_falls_back_to_the_full_tab(tab, monkeypatch):
    monkeypatch.delenv(sl.ENV_FLAG, raising=False)
    fake = _FakeSt()
    monkeypatch.setattr(tab, "st", fake)
    monkeypatch.setattr(sl, "render_html", lambda groups: 1 / 0)
    assert tab._short_list_first(None) is False
    assert [c[0] for c in fake.calls] == ["caption"]
