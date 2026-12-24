"""Automatic table-10 fingerprints (fingerprint_fill.py) and the stored-md5 upload check (UPLOAD_COMPARE_STORED_MD5).
Every value is made up. No network: Drive, the downloader and Xano are fakes."""
import json

import pytest

import config
import fingerprint_fill as ff
import upload_compare as uc

M1, M2, M3 = "a" * 32, "b" * 32, "c" * 32
FID = "F" * 28
NOW = 1_796_700_000.0


def dlink(fid=FID):
    return f"https://drive.google.com/file/d/{fid}/view"


def r10(i, link="", md5=None, **kw):
    return dict({"id": i, "PDF_ID": f"P{i}", "Vendor_ID": "V1", "PDF_Link": link, "Show_PDF": True, "drive_md5": md5,
                 "drive_size": None, "drive_file_id": None, "Year_of_Pricing": "2026", "Current_Assignment": "Primary"}, **kw)


class Xano:
    enabled = True
    token = "t"
    root = "https://x.example/api:meta/workspace/1"

    def __init__(self, rows, truncated=False):
        self._rows, self._t, self._cache, self.http = rows, truncated, {}, self
        self.posts = []

    def rows(self, tid):
        assert tid == 10
        return list(self._rows), self._t

    def post(self, url, json=None, timeout=None, headers=None):    # the write route
        self.posts.append((url, json))

        class R:
            status_code = 200

            def json(s):
                return {"success": [int(i["row_id"]) for i in json["items"]], "error": []}
        return R()


class Drive:
    def __init__(self, metas=None, fail=()):
        self.metas, self.fail, self.calls = metas or {}, set(fail), []

    def meta(self, fid):
        self.calls.append(fid)
        if fid in self.fail or fid not in self.metas:
            raise RuntimeError("Drive meta HTTP 404")
        md5, size = self.metas[fid]
        return {"id": fid, "md5Checksum": md5, "size": str(size), "trashed": False}


class Writer:
    def __init__(self, ok=True):
        self.calls, self.ok = [], ok

    def patch(self, items):
        self.calls.append(items)
        if not self.ok:
            raise RuntimeError("down")
        return [int(i["row_id"]) for i in items], []


def job(rows, tmp_path, drive=None, writer=None, dl=None, clock=lambda: NOW):
    x = Xano(rows)
    st = ff.State(tmp_path / "fp_state.json")
    return ff.FingerprintFill(x, drive=drive if drive is not None else Drive({FID: (M1, 1234)}), writer=writer or Writer(),
                              state=st, clock=clock, downloader=dl or (lambda url: ("ok", {"md5": M2, "size": 99}))), x, st


def on(monkeypatch, live=False, **env):
    monkeypatch.setenv("PDF_FINGERPRINT_FILL", "1")
    if live:
        monkeypatch.setenv("PDF_FINGERPRINT_DRY_RUN", "0")
    for k, v in env.items():
        monkeypatch.setenv(k, str(v))


# --- flags ------------------------------------------------------------------------------------------------------------
def test_defaults_off_and_dry_run_fails_closed(monkeypatch):
    for k in ("PDF_FINGERPRINT_FILL", "PDF_FINGERPRINT_DRY_RUN", "PDF_FINGERPRINT_INTERVAL_H", "PDF_FINGERPRINT_MAX_PER_RUN", "UPLOAD_COMPARE_STORED_MD5"):
        monkeypatch.delenv(k, raising=False)
    assert config.pdf_fingerprint_fill() is False and config.upload_compare_stored_md5() is False
    assert config.pdf_fingerprint_dry_run() is True
    assert config.pdf_fingerprint_interval_h() == 6.0 and config.pdf_fingerprint_max_per_run() == 25
    monkeypatch.setenv("PDF_FINGERPRINT_DRY_RUN", "O")           # a typo stays dry
    assert config.pdf_fingerprint_dry_run() is True
    monkeypatch.setenv("PDF_FINGERPRINT_DRY_RUN", "0")
    assert config.pdf_fingerprint_dry_run() is False


def test_flag_off_does_nothing_at_all(monkeypatch, tmp_path):
    monkeypatch.delenv("PDF_FINGERPRINT_FILL", raising=False)
    j, x, _ = job([r10(1, dlink())], tmp_path)
    assert j.poll() is None and j.writer.calls == [] and j.xano.posts == [] and j.drive.calls == []


# --- dry run / live ---------------------------------------------------------------------------------------------------
def test_dry_run_reads_but_writes_nothing(monkeypatch, tmp_path):
    on(monkeypatch)                                     # live NOT set: dry run by default
    j, x, st = job([r10(1, dlink())], tmp_path)
    line = j.poll()
    assert "DRY RUN" in line and "would write 1" in line
    assert j.writer.calls == [] and x.posts == []
    assert j.drive.calls == [FID]                      # it did read


def test_dry_run_never_hits_the_network_writer_even_with_real_writer(monkeypatch, tmp_path):
    on(monkeypatch)
    x = Xano([r10(1, dlink())])
    j = ff.FingerprintFill(x, drive=Drive({FID: (M1, 5)}), state=ff.State(tmp_path / "s.json"), clock=lambda: NOW)   # real FingerprintWriter
    j.poll()
    assert x.posts == []


def test_live_writes_only_fingerprint_columns(monkeypatch, tmp_path):
    on(monkeypatch, live=True)
    rows = [r10(1, dlink()), r10(2, "https://example.invalid/a.pdf")]
    x = Xano(rows)
    j = ff.FingerprintFill(x, drive=Drive({FID: (M1, 1234)}), state=ff.State(tmp_path / "s.json"), clock=lambda: NOW,
                           downloader=lambda url: ("ok", {"md5": M2, "size": 99}))        # REAL FingerprintWriter, fake HTTP
    line = j.poll()
    assert "live" in line and "written 2" in line
    (url, body), = x.posts
    assert url.endswith("/table/10/content/bulk/patch")
    sent = {i["row_id"]: i["updates"] for i in body["items"]}
    assert sent["1"] == {"drive_md5": M1, "drive_size": 1234, "drive_file_id": FID}
    assert sent["2"] == {"drive_md5": M2, "drive_size": 99}               # not a Drive file: no drive_file_id
    for it in body["items"]:
        assert set(it) == {"row_id", "updates"} and set(it["updates"]) <= set(ff.FP_COLS)


def test_writer_refuses_any_other_column(tmp_path):
    w = ff.FingerprintWriter(Xano([]))
    for bad in ({"drive_md5": M1, "drive_size": 1, "Show_PDF": False}, {"drive_md5": M1, "drive_size": 1, "PDF_Link": "x"},
                {"Current_Assignment": "Primary"}, {}, {"drive_md5": "nothex", "drive_size": 1},
                {"drive_md5": ff.EMPTY_MD5, "drive_size": 1}, {"drive_md5": M1, "drive_size": 0},
                {"drive_md5": M1, "drive_size": True}, {"drive_md5": M1, "drive_size": 5, "drive_file_id": "short"}):
        with pytest.raises(ValueError):
            w.patch([{"row_id": "1", "updates": bad}])
    with pytest.raises(ValueError):
        w.patch([{"row_id": "abc", "updates": {"drive_md5": M1, "drive_size": 1}}])
    with pytest.raises(ValueError):
        w.patch([{"row_id": "1", "updates": {"drive_md5": M1, "drive_size": 1}, "extra": 1}])
    assert w.xano.posts == []                                  # nothing was sent for any of them


def test_only_rows_without_a_fingerprint_are_touched(monkeypatch, tmp_path):
    on(monkeypatch, live=True)
    j, x, _ = job([r10(1, dlink(), md5=M3), r10(2, dlink())], tmp_path)
    j.poll()
    assert [i["row_id"] for i in j.writer.calls[0]] == ["2"]


def test_per_run_cap_newest_first(monkeypatch, tmp_path):
    on(monkeypatch, live=True, PDF_FINGERPRINT_MAX_PER_RUN=3)
    rows = [r10(i, f"https://example.invalid/{i}.pdf") for i in range(1, 11)]
    j, x, _ = job(rows, tmp_path)
    line = j.poll()
    assert [i["row_id"] for i in j.writer.calls[0]] == ["10", "9", "8"]
    assert "tried 3" in line and "10 rows without" in line


def test_interval_once_per_n_hours(monkeypatch, tmp_path):
    on(monkeypatch, live=True)
    t = [NOW]
    j, x, _ = job([r10(1, dlink()), r10(2, dlink())], tmp_path, clock=lambda: t[0])
    assert j.poll() is not None
    j.xano._rows = [r10(3, dlink())]
    t[0] = NOW + 5 * 3600
    assert j.poll() is None and len(j.writer.calls) == 1
    t[0] = NOW + 6 * 3600 + 1
    assert j.poll() is not None and len(j.writer.calls) == 2


def test_failed_read_is_skipped_then_backed_off_then_retried(monkeypatch, tmp_path):
    on(monkeypatch, live=True)
    t = [NOW]
    calls = []

    def dl(url):
        calls.append(url)
        return "fail", "http 404"
    j, x, st = job([r10(1, "https://example.invalid/dead.pdf"), r10(2, dlink())], tmp_path, dl=dl, clock=lambda: t[0])
    line = j.poll()
    assert "unreadable 1" in line and [i["row_id"] for i in j.writer.calls[0]] == ["2"]       # the good row still written
    assert len(calls) == 1
    t[0] = NOW + 7 * 3600                                       # next run: inside the 12 h backoff
    j.xano._rows = [r10(1, "https://example.invalid/dead.pdf")]
    line = j.poll()
    assert len(calls) == 1 and "1 waiting in backoff" in line
    t[0] = NOW + 13 * 3600                                      # past the backoff: tried again, backoff doubles
    j.poll()
    assert len(calls) == 2
    b = st.load()["rows"]["1"]
    assert b["fails"] == 2 and b["next"] > t[0] + 23 * 3600
    # a changed link is retried at once
    t[0] = NOW + 20 * 3600
    j.xano._rows = [r10(1, "https://example.invalid/new.pdf")]
    j.poll()
    assert len(calls) == 3


def test_refusals_never_get_a_fingerprint(monkeypatch, tmp_path):
    """canaries: HTML page, empty file, folder link, empty link, empty Drive file, trashed, no md5 -> nothing written"""
    on(monkeypatch, live=True)
    metas = {"E" * 28: (ff.EMPTY_MD5, 0), "N" * 28: (None, 5)}
    rows = [r10(1, "https://example.invalid/page"), r10(2, "https://example.invalid/empty.pdf"),
            r10(3, "https://drive.google.com/drive/folders/" + "Q" * 28), r10(4, ""),
            r10(5, dlink("E" * 28)), r10(6, dlink("N" * 28)), r10(7, dlink("Z" * 28))]
    seen = {"https://example.invalid/page": "not a PDF", "https://example.invalid/empty.pdf": "empty file"}
    j, x, _ = job(rows, tmp_path, drive=Drive(metas), dl=lambda u: ("fail", seen[u]))
    line = j.poll()
    assert j.writer.calls == [] and x.posts == []
    assert "unreadable 7" in line


def test_failed_write_is_recorded_and_not_hammered(monkeypatch, tmp_path):
    on(monkeypatch, live=True)
    j, x, st = job([r10(1, dlink())], tmp_path, writer=Writer(ok=False))
    line = j.poll()
    assert "write failures 1" in line and st.load()["rows"]["1"]["fails"] == 1


def test_no_drive_key_skips_drive_rows_without_backoff(monkeypatch, tmp_path):
    on(monkeypatch, live=True)
    x = Xano([r10(1, dlink())])
    j = ff.FingerprintFill(x, drive=None, writer=Writer(), state=ff.State(tmp_path / "s.json"), clock=lambda: NOW)
    line = j.poll()
    assert "skipped (no Drive key) 1" in line and j.state.load().get("rows") == {}


def test_table_unreadable_does_nothing(monkeypatch, tmp_path):
    on(monkeypatch, live=True)
    j, x, _ = job([r10(1, dlink())], tmp_path)
    x.rows = lambda tid: (_ for _ in ()).throw(RuntimeError("503"))
    assert "unreadable" in j.poll() and j.writer.calls == []


def test_one_line_per_run_and_no_links_in_state(monkeypatch, tmp_path, caplog):
    on(monkeypatch, live=True)
    caplog.set_level("INFO")
    j, x, st = job([r10(1, "https://example.invalid/secret-looking.pdf?token=abc")], tmp_path, dl=lambda u: ("fail", "http 403"))
    j.poll()
    assert sum("fingerprint fill" in m for m in caplog.messages) == 1
    blob = (tmp_path / "fp_state.json").read_text()
    assert "example.invalid" not in blob and "token" not in blob


def test_dry_run_does_not_reread_the_same_rows_forever(monkeypatch, tmp_path):
    on(monkeypatch, PDF_FINGERPRINT_MAX_PER_RUN=1)
    t = [NOW]
    j, x, _ = job([r10(1, dlink()), r10(2, dlink())], tmp_path, clock=lambda: t[0])
    j.poll()
    t[0] += 7 * 3600
    j.poll()
    assert j.drive.calls == [FID, FID] and j.last_summary["tried"] == 1 and j.last_summary["candidates"] == 2


# --- the downloader ---------------------------------------------------------------------------------------------------
class Resp:
    def __init__(self, body=b"", status=200, headers=None):
        self.body, self.status_code, self.headers = body, status, headers or {}

    def iter_content(self, n):
        for i in range(0, len(self.body), n):
            yield self.body[i:i + n]

    def close(self):
        pass


class Http:
    def __init__(self, resp):
        self.resp, self.urls = resp, []

    def get(self, url, **kw):
        self.urls.append(url)
        return self.resp(url) if callable(self.resp) else self.resp


def test_download_accepts_a_pdf_and_hashes_it():
    import hashlib
    body = b"%PDF-1.4\n" + b"x" * 1000
    st, v = ff.download_fingerprint("https://example.com/a.pdf", allow_private=True, http=Http(Resp(body)))
    assert st == "ok" and v == {"md5": hashlib.md5(body).hexdigest(), "size": len(body)}


@pytest.mark.parametrize("resp,why", [(Resp(b"<!doctype html><html></html>"), "not a PDF"), (Resp(b""), "empty file"),
                                       (Resp(b"%PDF", 404), "http 404"), (Resp(b"%PDF", 200, {"Content-Length": str(70 * 1024 * 1024)}), "over the 60 MB cap")])
def test_download_refuses_html_empty_404_and_oversize(resp, why):
    st, v = ff.download_fingerprint("https://example.com/a", allow_private=True, http=Http(resp))
    assert st == "fail" and v == why


def test_download_refuses_private_addresses_and_bad_schemes():
    assert ff.download_fingerprint("http://127.0.0.1/a.pdf", http=Http(Resp(b"%PDF")))[1] == "refused: non-public address"
    assert ff.download_fingerprint("file:///etc/passwd", http=Http(Resp(b"%PDF")))[0] == "fail"


def test_download_timeout_and_redirect_cap():
    t = iter([0, 0, 1000, 1000, 1000])
    body = b"%PDF" + b"x" * 200000
    st, v = ff.download_fingerprint("https://example.com/a", allow_private=True, clock=lambda: next(t, 1000), http=Http(Resp(body)))
    assert (st, v) == ("fail", "timed out")
    loop = Http(lambda u: Resp(b"", 302, {"Location": "https://example.com/next"}))
    assert ff.download_fingerprint("https://example.com/a", allow_private=True, http=loop)[1] == "too many redirects"


# --- the upload check: stored md5 -------------------------------------------------------------------------------------
from test_upload_compare import FakeIndex, FakeDrive as UDrive, FakePdfs, row as urow, FID_NEW, FID_A, drive_link   # noqa: E402


class Stored:
    def __init__(self, rows=None, boom=False):
        self.rows, self.boom, self.calls = rows or [], boom, []

    def find(self, md5):
        self.calls.append(md5)
        if self.boom:
            raise RuntimeError("503")
        return [dict(r, drive_md5=md5) for r in self.rows]


def comp(stored, link=None, drive=None, flag=True, monkeypatch=None, name="Maple Hall"):
    if flag:
        monkeypatch.setenv("UPLOAD_COMPARE_STORED_MD5", "1")
    up = uc.from_row(urow(name=name, link=drive_link(FID_NEW) if link is None else link))
    d = drive if drive is not None else UDrive({FID_NEW: (M1, 500), FID_A: (M3, 600)})
    c = uc.compare(up, FakeIndex(), FakePdfs({"V1": [{"Vendor_ID": "V1", "PDF_Link": drive_link(FID_A), "Current_Assignment": "Primary", "Year_of_Pricing": "2026"}]}),
                   d, [up], stored)
    return c, uc.render(c)


def srow(vid, i=1, **kw):
    return dict({"id": i, "Vendor_ID": vid, "PDF_ID": f"P{i}", "PDF_Link": drive_link("S" * 28), "Show_PDF": True, "Year_of_Pricing": "2026", "Current_Assignment": "Primary"}, **kw)


def test_stored_flag_off_is_identical_and_never_looks_up(monkeypatch):
    monkeypatch.delenv("UPLOAD_COMPARE_STORED_MD5", raising=False)
    s = Stored([srow("V1")])
    c_off, (t_off, b_off) = comp(s, flag=False)
    up = uc.from_row(urow(link=drive_link(FID_NEW)))
    base = uc.compare(up, FakeIndex(), FakePdfs({"V1": [{"Vendor_ID": "V1", "PDF_Link": drive_link(FID_A), "Current_Assignment": "Primary", "Year_of_Pricing": "2026"}]}),
                      UDrive({FID_NEW: (M1, 500), FID_A: (M3, 600)}), [up])           # the old 5-argument call
    assert s.calls == [] and c_off.stored is None and base.stored is None
    assert (t_off, b_off) == uc.render(base)
    assert uc.check_fields(c_off, NOW) == uc.check_fields(base, NOW)
    assert "Stored fingerprints" not in uc.to_plain(b_off)


def test_stored_exact_copy_same_venue(monkeypatch):
    c, (text, blocks) = comp(Stored([srow("V1")]), monkeypatch=monkeypatch)
    assert c.stored.status == "same_venue" and c.stored.md5 == M1
    assert "Exact copy on the same venue" in uc.to_plain(blocks)


def test_stored_exact_copy_on_another_venue_names_it(monkeypatch):
    c, (text, blocks) = comp(Stored([srow("V9", 5)]), monkeypatch=monkeypatch)
    assert c.stored.status == "other_venue"
    plain = uc.to_plain(blocks)
    assert "Exact copy on another venue" in plain and "V9" in plain


def test_stored_other_venue_even_when_no_listing_matched(monkeypatch):
    c, (text, blocks) = comp(Stored([srow("V9", 5)]), monkeypatch=monkeypatch, name="Nowhere At All Hall")
    assert c.candidates == [] and c.stored.status == "other_venue"


def test_stored_no_match(monkeypatch):
    c, (text, blocks) = comp(Stored([]), monkeypatch=monkeypatch)
    assert c.stored.status == "none" and "no match" in uc.to_plain(blocks)


def test_stored_lookup_failure_and_unknown_md5_are_could_not(monkeypatch):
    c, _ = comp(Stored(boom=True), monkeypatch=monkeypatch)
    assert c.stored.status == "could_not"
    s = Stored([srow("V1")])
    c, _ = comp(s, link="", monkeypatch=monkeypatch)                 # not in Drive: md5 unknown, no lookup
    assert c.stored.status == "could_not" and s.calls == []
    c, _ = comp(s, drive=UDrive({FID_NEW: (ff.EMPTY_MD5, 0), FID_A: (M3, 5)}), monkeypatch=monkeypatch)
    assert c.stored.status == "could_not" and s.calls == []


def test_stored_never_changes_the_exact_result_or_saved_fields(monkeypatch):
    s = Stored([srow("V9", 5)])
    c_on, _ = comp(s, monkeypatch=monkeypatch)
    monkeypatch.delenv("UPLOAD_COMPARE_STORED_MD5")
    c_off, _ = comp(s, flag=False)
    assert c_on.exact == c_off.exact and uc.check_fields(c_on, NOW) == uc.check_fields(c_off, NOW)


def test_xano_search_allows_drive_md5_on_table_10_only():
    import xano_search
    with pytest.raises(PermissionError):
        xano_search.search(Xano([]), 36, "drive_md5", [M1])
    with pytest.raises(PermissionError):
        xano_search.search(Xano([]), 10, "Show_PDF", ["true"])
