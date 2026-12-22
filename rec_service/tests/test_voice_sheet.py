"""Independent check of spec 2026-12-22 voice input, bar line 5 (server + Apps Script). Fake sheet writer only: the
queue is captured, the worker never starts and requests.post raises. planner_sheet.gs runs in node against a fake
SpreadsheetApp. "Today" = git HEAD of this worktree (the change is uncommitted)."""
import json
import os
import pathlib
import queue
import shutil
import subprocess
import types

import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient

import app as appmod
import sheet_log
import xano
from test_whole_wedding import w, ask  # noqa: F401  (the whole-wedding world fixture)

SVC = pathlib.Path(__file__).resolve().parent.parent
REPO = pathlib.Path(os.environ.get("VOICE_BASE_REPO") or SVC.parent)
USER = {"id": 7, "email": "c@d.com"}
_REAL_EVENT = sheet_log.event
VOICE = {"input_mode": "voice", "voice_edited": True, "voice_heard": "barns near Boston"}
VOICE_TAIL = ["voice", "yes", "barns near Boston"]


def _git(path):
    return subprocess.run(["git", "-C", str(REPO), "show", "HEAD:" + path], capture_output=True, check=True).stdout.decode("utf8")


@pytest.fixture
def q(monkeypatch):
    box = queue.Queue()
    monkeypatch.setattr(sheet_log, "_Q", box)
    monkeypatch.setattr(sheet_log, "_ensure_worker", lambda: None)
    monkeypatch.setattr(sheet_log, "URL", "https://fake.invalid/exec")
    monkeypatch.setattr(sheet_log, "_PLAN_CACHE", {})
    monkeypatch.setattr(sheet_log.requests, "post", lambda *a, **k: pytest.fail("a real POST was attempted"))
    monkeypatch.setattr(xano, "plan_label", lambda u: "Forever")
    return box


@pytest.fixture
def server(monkeypatch, q):
    """POST /rec/refine with Xano and the model faked. state steers which path runs."""
    state = {"chats": [], "out": {}, "raise": None, "history": []}
    monkeypatch.setattr(appmod, "_auth", lambda a: ("tok", dict(USER)))
    monkeypatch.setattr(appmod, "_assistant_guard", lambda *a, **k: None)
    monkeypatch.setattr(appmod, "_compare_ask", lambda *a, **k: None)
    monkeypatch.setattr(appmod, "_lookup_fast", lambda *a, **k: None)

    def run(*a, **k):
        if state["raise"]:
            raise HTTPException(state["raise"], {"status": "x"})
        return dict({"text": "answer", "cards": [], "chips": [], "widgets": []}, **state["out"])
    monkeypatch.setattr(appmod, "_run_guarded", run)
    monkeypatch.setattr(xano, "get_chat", lambda uid, cid: {"id": cid, "user_id": uid, "title": "t"})
    monkeypatch.setattr(xano, "get_messages", lambda cid: list(state["history"]))
    monkeypatch.setattr(xano, "add_message", lambda *a, **k: None)
    monkeypatch.setattr(xano, "touch_chat", lambda c: None)
    monkeypatch.setattr(xano, "create_chat", lambda uid, title: {"id": 900, "user_id": uid, "title": title})
    monkeypatch.setattr(xano, "list_chats", lambda uid: list(state["chats"]))
    monkeypatch.setattr(xano, "mp_track", lambda *a, **k: None)
    c = TestClient(appmod.app)

    def post(body):
        r = c.post("/rec/refine", json=body, headers={"Authorization": "Bearer x"})
        rows = []
        while not q.empty():
            rows.append(sheet_log._row(q.get_nowait()))
        return r, rows
    state["post"] = post
    return state


def _paths(state):
    """name -> (body, setup) for every /rec/refine path that writes one row."""
    import time
    now = int(time.time() * 1000)
    return {
        "in chat": ({"message": "barns near Austin", "chat_id": 5}, {}),
        "in chat, stopped": ({"message": "barns near Austin", "chat_id": 5}, {"out": {"stopped": True}}),
        "new chat": ({"message": "barns near Austin"}, {}),
        "recent chat (legacy history)": ({"message": "barns near Austin", "messages": [
            {"role": "user", "content": "a"}, {"role": "assistant", "content": "b"},
            {"role": "user", "content": "barns near Austin"}]}, {"chats": [{"id": 6, "updated_at": now}]}),
        "blocked 402": ({"message": "barns near Austin", "chat_id": 5}, {"raise": 402}),
        "blocked 429": ({"message": "barns near Austin"}, {"raise": 429}),
    }


@pytest.mark.parametrize("name", ["in chat", "in chat, stopped", "new chat", "recent chat (legacy history)",
                                  "blocked 402", "blocked 429"])
@pytest.mark.parametrize("mode", ["none", "voice", "typed", "bad"])
def test_every_refine_path(server, name, mode):
    body, setup = _paths(server)[name]
    server.update({"out": {}, "raise": None, "chats": []})
    server.update(setup)
    extra = {"none": {}, "voice": VOICE, "typed": {"input_mode": "typed"},
             "bad": {"input_mode": "shout", "voice_edited": "yes", "voice_heard": 12}}[mode]
    r, rows = server["post"](dict(body, **extra))
    assert r.status_code == (server["raise"] or 200), r.text
    assert len(rows) == 1, rows
    row = rows[0]
    if mode in ("none", "bad"):
        assert len(row) == 13, row
    else:
        assert len(row) == 16, row
        assert row[13:] == (VOICE_TAIL if mode == "voice" else ["typed", "", ""])
    assert row[6] == "barns near Austin"


@pytest.mark.parametrize("extra,want", [
    ({"input_mode": "voice"}, ["voice", "no", ""]),
    ({"input_mode": "voice", "voice_edited": None, "voice_heard": None}, ["voice", "no", ""]),
    ({"input_mode": "voice", "voice_edited": 1, "voice_heard": ["a"]}, ["voice", "no", ""]),
    ({"input_mode": "voice", "voice_edited": "true", "voice_heard": {"a": 1}}, ["voice", "no", ""]),
    ({"input_mode": "typed", "voice_edited": True, "voice_heard": "leftover"}, ["typed", "", ""]),
    ({"input_mode": "voice", "voice_heard": "x" * 5000}, ["voice", "no", "x" * 2000]),
    ({"input_mode": ["voice"]}, None), ({"input_mode": {"a": 1}}, None), ({"input_mode": 5}, None),
    ({"input_mode": None}, None), ({"input_mode": "VOICE"}, None),
    ({"voice_edited": True, "voice_heard": "no mode"}, None),
])
def test_bad_values_never_422(server, extra, want):
    r, rows = server["post"](dict({"message": "hi there", "chat_id": 5}, **extra))
    assert r.status_code == 200, r.text
    assert rows[0][13:] == (want or [])


def test_heard_text_goes_only_to_the_sheet_row(server, monkeypatch):
    saved = []
    monkeypatch.setattr(xano, "add_message", lambda *a, **k: saved.append((a, k)))
    r, rows = server["post"](dict({"message": "hi there", "chat_id": 5}, **VOICE))
    assert "Boston" not in r.text and "Boston" not in repr(saved)
    assert rows[0][6] == "hi there" and rows[0][15] == "barns near Boston"


@pytest.mark.parametrize("extra", [{}, VOICE])
def test_whole_wedding_path(w, q, monkeypatch, extra):  # noqa: F811
    monkeypatch.setattr(sheet_log, "event", _REAL_EVENT)     # the world fixture mutes it
    monkeypatch.setattr(xano, "plan_label", lambda u: "Forever")
    monkeypatch.setattr(appmod, "_assistant_guard", lambda *a, **k: None)
    user = {"id": 7003, "forever_access_purchased": False, "Wedding_Location_Updated": ["Texas"]}
    w.users["tok7003"] = dict(user)
    monkeypatch.setattr(appmod, "_auth", lambda a: ("tok7003", dict(user)))
    r = TestClient(appmod.app).post("/rec/refine", json=dict({"message": "Plan my wedding", "ww": {"v": 1, "action": "start"}},
                                    **extra), headers={"Authorization": "Bearer x"})
    assert r.status_code == 200, r.text
    rows = []
    while not q.empty():
        rows.append(sheet_log._row(q.get_nowait()))
    assert len(rows) == 1 and rows[0][5].startswith("Whole wedding"), rows
    assert rows[0][13:] == (VOICE_TAIL if extra else [])


def test_rows_without_voice_are_exactly_as_before(q):
    old = types.ModuleType("sheet_log_base")
    exec(compile(_git("rec_service/sheet_log.py"), "sheet_log_base", "exec"), old.__dict__)
    old._PLAN_CACHE[7] = ("Forever", 10 ** 12)
    args = (dict(USER), "Typed a question", "hi", "answer", 3, [{"name": "A"}], {"states": ["TX"]}, "", 25000)
    sheet_log.event(*args)
    new_e = q.get_nowait()
    new_row = sheet_log._row(new_e)
    assert new_row == old._row(dict(new_e)) and len(new_row) == 13


def test_non_refine_events_never_get_the_columns(q):
    for action in ("Planner's first message", "Tapped Show more", "Used a quick action", "Feedback: thumbs up"):
        sheet_log.event(dict(USER), action, "x")
        assert len(sheet_log._row(q.get_nowait())) == 13


# ---------------------------------------------------------------- planner_sheet.gs in node with a fake spreadsheet
FAKE = r"""
const fs = require('fs');
const spec = JSON.parse(fs.readFileSync(0, 'utf8'));
let cells = spec.cells.map(r => r.slice()), maxCols = spec.maxCols;
const writes = [];
const lastRow = () => { for (let i = cells.length; i > 0; i--) if ((cells[i - 1] || []).some(v => v !== '' && v != null)) return i; return 0; };
const lastCol = () => cells.reduce((m, r) => { for (let j = (r || []).length; j > 0; j--) if (r[j - 1] !== '' && r[j - 1] != null) return Math.max(m, j); return m; }, 0);
const set = (r, c, v) => { if (c > maxCols) throw new Error('column ' + c + ' beyond the sheet (' + maxCols + ')'); while (cells.length < r) cells.push([]); const row = cells[r - 1]; while (row.length < c) row.push(''); row[c - 1] = v; writes.push([r, c]); };
const range = (r, c, nr, nc) => {
  if (typeof r === 'string') return range(1, 1, 1, 1);
  nr = nr || 1; nc = nc || 1;
  if (nr < 1 || nc < 1 || r < 1 || c < 1) throw new Error('bad range ' + [r, c, nr, nc]);
  const api = {
    getValues: () => Array.from({ length: nr }, (_, i) => Array.from({ length: nc }, (_, j) => { const x = (cells[r - 1 + i] || [])[c - 1 + j]; return x === undefined ? '' : x; })),
    setValues: v => { if (v.length !== nr || v.some(x => x.length !== nc)) throw new Error('setValues shape ' + [v.length, v[0] && v[0].length] + ' vs ' + [nr, nc]); v.forEach((row, i) => row.forEach((x, j) => set(r + i, c + j, x))); return api; },
    setValue: x => { set(r, c, x); return api; },
    setFontWeight: () => api, setBackground: () => api, setWrap: () => api, setDataValidation: () => api, createFilter: () => api,
  };
  return api;
};
const sheet = { getRange: range, getLastRow: lastRow, getLastColumn: lastCol, getMaxColumns: () => maxCols, getMaxRows: () => 1000,
  insertColumnAfter: c => { if (c !== maxCols) throw new Error('inserted inside the sheet'); maxCols++; }, appendRow: row => { const at = lastRow() + 1; row.forEach((x, j) => set(at, j + 1, x)); },
  setFrozenRows() {}, setColumnWidth() {}, getFilter: () => true };
global.SpreadsheetApp = { getActiveSpreadsheet: () => ({ getSheetByName: () => sheet, insertSheet: () => sheet }), newDataValidation: () => { const b = { requireValueInList: () => b, setAllowInvalid: () => b, build: () => ({}) }; return b; } };
global.PropertiesService = { getScriptProperties: () => ({ getProperty: () => 's3' }) };
global.LockService = { getScriptLock: () => ({ waitLock() {}, releaseLock() {} }) };
global.ContentService = { MimeType: { JSON: 'j' }, createTextOutput: t => ({ setMimeType: () => t }) };
const doPost = new Function(fs.readFileSync(spec.script, 'utf8') + '\nreturn doPost;')();
const replies = spec.posts.map(rows => JSON.parse(doPost({ postData: { contents: JSON.stringify({ secret: 's3', rows }) } })));
console.log(JSON.stringify({ cells, replies, maxCols, writes }));
"""

HEAD15 = ['Time (ET)', 'User', 'User id', 'Plan at the time', 'Chat #', 'Action', 'What they did or said', "Tulle's answer",
          'Vendors shown', 'Filters used', 'Flag', 'Category', 'Notes', 'Device', 'Browser']
NAMES = ['Input', 'Edited before sending', 'Heard (before edits)']
OLD_ROW = ["t0", "u0", 1, "free", 2, "Typed", "did", "ans", "v", "f", "", "Venue search", "team note", "iPhone", "Safari 18"]


def _srv(tag, voice=None):
    row = ["t-" + tag, "u", 7, "Forever", 5, "Typed a question", tag, "a", "", "", "", "iPhone", "Safari 18"]
    return row + voice if voice else row


def _placed(r):
    """13 server values -> the 15 cells A:O (L:M are the team's, blank)."""
    return r[:11] + ["", ""] + r[11:13]


def _gs(tmp_path, cells, posts, max_cols=26, script=None):
    assert shutil.which("node"), "node needed"
    fake = tmp_path / "fake.js"
    fake.write_text(FAKE, encoding="utf8")
    spec = {"cells": cells, "posts": posts, "maxCols": max_cols, "script": str(script or SVC / "planner_sheet.gs")}
    p = subprocess.run(["node", str(fake)], input=json.dumps(spec).encode(), capture_output=True)
    assert p.returncode == 0, p.stderr.decode()[-1500:]
    out = json.loads(p.stdout)
    assert all(r["ok"] for r in out["replies"]), out["replies"]
    return out


def _at(cells, i, n):
    row = cells[i] + [""] * n
    return row[:n]


@pytest.mark.parametrize("max_cols", [15, 26])
def test_gs_old_columns_untouched_and_voice_at_the_end(tmp_path, max_cols):
    out = _gs(tmp_path, [HEAD15, OLD_ROW], [[_srv("plain"), _srv("spoken", VOICE_TAIL), _srv("typed", ["typed", "", ""])]], max_cols)
    c = out["cells"]
    assert c[0] == HEAD15 + NAMES
    assert c[1] == OLD_ROW
    assert _at(c, 2, 18) == _placed(_srv("plain")) + ["", "", ""]
    assert _at(c, 3, 18) == _placed(_srv("spoken")) + VOICE_TAIL
    assert _at(c, 4, 18) == _placed(_srv("typed")) + ["typed", "", ""]
    assert not [w_ for w_ in out["writes"] if w_[0] == 2]


def test_gs_no_voice_rows_no_new_columns_same_as_today(tmp_path):
    base = tmp_path / "base.gs"
    base.write_text(_git("rec_service/planner_sheet.gs"), encoding="utf8")
    posts = [[_srv("a"), _srv("b")[:11]]]
    new = _gs(tmp_path, [HEAD15, OLD_ROW], posts, 15)
    old = _gs(tmp_path, [HEAD15, OLD_ROW], posts, 15, script=base)
    assert new["cells"] == old["cells"] and new["writes"] == old["writes"] and new["maxCols"] == 15


def test_gs_not_yet_repasted_script_ignores_the_new_values(tmp_path):
    base = tmp_path / "base.gs"
    base.write_text(_git("rec_service/planner_sheet.gs"), encoding="utf8")
    old = _gs(tmp_path, [HEAD15], [[_srv("spoken", VOICE_TAIL)]], 26, script=base)
    assert old["cells"][0] == HEAD15 and old["cells"][1] == _placed(_srv("spoken"))


def test_gs_team_column_kept_columns_reused_and_found_by_name(tmp_path):
    team = [HEAD15 + ["Follow up?"], OLD_ROW + ["yes"]]
    out = _gs(tmp_path, team, [[_srv("s1", VOICE_TAIL)], [_srv("s2", ["typed", "", ""])]], 16)
    c = out["cells"]
    assert c[0] == HEAD15 + ["Follow up?"] + NAMES
    assert c[1] == OLD_ROW + ["yes"]
    assert _at(c, 2, 19) == _placed(_srv("s1")) + [""] + VOICE_TAIL
    assert _at(c, 3, 19) == _placed(_srv("s2")) + [""] + ["typed", "", ""]
    moved = [HEAD15 + [NAMES[2], "Mine", NAMES[0], NAMES[1]]]
    out = _gs(tmp_path, moved, [[_srv("s3", VOICE_TAIL)]])
    assert out["cells"][0] == moved[0]
    assert _at(out["cells"], 1, 19) == _placed(_srv("s3")) + [VOICE_TAIL[2], "", VOICE_TAIL[0], VOICE_TAIL[1]]


def test_gs_empty_sheet_and_formula_guard(tmp_path):
    out = _gs(tmp_path, [], [[_srv("s", ["voice", "no", '=HYPERLINK("x")'])]])
    assert out["cells"][0] == HEAD15 + NAMES
    assert out["cells"][1][17] == "'=HYPERLINK(\"x\")"
