"""2026-12-22: the after-merge check crashed on the Toast and Jam DJs merge (V14615 into V9117). Xano's request history now sends
created_at as epoch milliseconds (an int) and refuses to page past 1000 rows."""
import json
import logging
from types import SimpleNamespace

import batch_checker
import merge_checker as mc

T0 = 1797924130.0          # the "before" read; the merge was applied at 1797924170


def rows(n, newest, step=120):
    return [{"created_at": int((newest - i * step) * 1000), "status": 200, "input": {"vendor_id": "V9117" if i % 2 else "V14615", "id": i % 7}}
            for i in range(n)]


def fake_history(all_rows):
    def api(method, path, body=None, t404=False):
        page = int(path.split("page=")[1].split("&")[0])
        if page > 10:
            raise RuntimeError("400 history can page through at most 1000 rows; narrow the search.")
        part = all_rows[(page - 1) * 100:page * 100]
        return {"items": part, "nextPage": page + 1 if page * 100 < len(all_rows) else None}
    return api


def clicks(monkeypatch, all_rows):
    monkeypatch.setattr(mc, "api", fake_history(all_rows))
    return mc.get_clicks({"S": "V9117", "L": ["V14615"], "t11_at": T0}, {"t11_at": T0 + 60})


def test_epoch_millisecond_history_is_read(monkeypatch):
    c = clicks(monkeypatch, rows(30, T0 + 60))
    assert c["covers"] and len(c["events"]) == 30
    assert max(e["ts"] for e in c["events"]) == T0 + 60


def test_more_than_1000_views_does_not_ask_for_page_11(monkeypatch):
    c = clicks(monkeypatch, rows(1500, T0 + 60))
    assert c["covers"] and len(c["events"]) == 1000


def test_a_capped_log_that_does_not_reach_back_says_so(monkeypatch):
    c = clicks(monkeypatch, rows(1500, T0 + 2000, step=1))
    assert c["covers"] is False


def test_old_text_form_still_read():
    assert mc.history_ts("2026-11-29 10:00:00+0000") == mc.history_ts(mc.history_ts("2026-11-29 10:00:00+0000") * 1000)


def test_a_crash_in_the_checker_leaves_its_traceback_in_the_bot_log(monkeypatch, tmp_path, caplog):
    def boom():
        return {}["no_such_key"]
    monkeypatch.setattr(mc, "known_code", boom)
    assert mc.main(["pins", "-o", "r.json", "--dir", str(tmp_path)]) == 3
    ans = json.loads((tmp_path / "r.json").read_text(encoding="utf-8"))
    assert "boom" in ans.get("trace", "")

    def run(cmd, **kw):
        (tmp_path / "out.json").write_text(json.dumps(ans), encoding="utf-8")
        return SimpleNamespace(returncode=3)
    with caplog.at_level(logging.ERROR, logger="slack_qa.batch_checker"):
        batch_checker.Checker(root=tmp_path, run=run)._call(["after"], tmp_path, "out.json", 5)
    assert "boom" in caplog.text
