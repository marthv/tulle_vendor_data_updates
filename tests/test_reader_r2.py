"""Tests for reader round 2 (TULLE_READER_EXTRAS_SEPARATE, _QUOTES, _IMAGE_WRAP, output ceiling).

No network, no model calls. Flags off: every prompt and batch request is byte-identical to
origin/main (both trees run in subprocesses and are compared). Run:
    python -m pytest tests/test_reader_r2.py -q
"""
import io
import json
import os
import subprocess
import sys
import tempfile

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
import reader_r2 as R2  # noqa: E402
import reader_fixes as RF  # noqa: E402

DUMP = r"""
import json, os, sys
sys.path.insert(0, os.getcwd())
os.environ.setdefault("XANO_MACHINE_SECRET", "x")
import extract_core as E
out = {"summary": E.SUMMARY_PROMPT, "pricing": E.PRICING_PROMPT, "direct": E.PRICING_PROMPT_DIRECT,
       "merged": E.MERGED_PROMPT, "class": E.CLASSIFICATION_PROMPT,
       "three": E._build_batch_requests("f1", "P1", "V1", "Venue"),
       "m": E._build_merged_batch_request("f1", "P1", "V1", "Venue"),
       "k": E._build_merged_batch_request("f1", "P1", "V1", "Venue", category=E.CAT_PHOTOGRAPHY)}
print(json.dumps(out, sort_keys=True))
"""
FLAGS = ("TULLE_READER_VERIFY", "TULLE_READER_ROOMS_PLUS", "TULLE_READER_EXTRAS", "TULLE_READER_EXTRAS_SEPARATE", "TULLE_READER_QUOTES",
         "TULLE_READER_IMAGE_WRAP", "TULLE_READER_FIXES_HOURLY", "TULLE_READER_FIXES_TOKENS",
         "TULLE_READER_FIXES_CURRENCY", "TULLE_READER_FIXES_INCLUDED_FEE")


def _dump(tree, env_extra=None):
    env = {k: v for k, v in os.environ.items() if k not in FLAGS}
    env.update(env_extra or {})
    r = subprocess.run([sys.executable, "-c", DUMP], cwd=tree, env=env, capture_output=True,
                       text=True, timeout=120)
    assert r.returncode == 0, r.stderr[-800:]
    return json.loads(r.stdout.strip().splitlines()[-1])


@pytest.fixture(scope="module")
def base_tree():
    tmp = tempfile.mkdtemp(prefix="tvdu_base_r2_")
    for f in ("extract_core.py", "reader_fixes.py"):
        src = subprocess.run(["git", "show", f"origin/main:{f}"], cwd=ROOT, capture_output=True)
        if src.returncode != 0:
            pytest.skip("origin/main not available")
        open(os.path.join(tmp, f), "wb").write(src.stdout)
    return tmp


# ── flags off / separate = byte-identical to origin/main ─────────────────────

def test_all_flags_off_identical_to_origin_main(base_tree):
    assert _dump(ROOT) == _dump(base_tree)


def test_extras_separate_leaves_summary_and_pricing_byte_identical(base_tree):
    base = _dump(base_tree)
    for env in ({"TULLE_READER_EXTRAS_SEPARATE": "1"},
                {"TULLE_READER_EXTRAS_SEPARATE": "1", "TULLE_READER_EXTRAS": "1"}):
        on = _dump(ROOT, env)
        assert on == base, "separate mode must not change any prompt or request"


def test_quotes_flag_is_retired_and_no_longer_touches_any_prompt(base_tree):
    """Round 3: quotes inside the pricing prompts changed prices. The flag must now do nothing."""
    assert _dump(ROOT, {"TULLE_READER_QUOTES": "1"}) == _dump(base_tree)


# ── (b) quote check, with canaries ───────────────────────────────────────────

def _row(**kw):
    r = {"Venue_Space_Name": "Ballroom", "Day_of_Week": "Saturday", "Month": "June",
         "Venue_Fee": "Not listed", "FB_Min": "Not listed", "Per_Person_FB": "Not listed",
         "Base_Menu_Per_Person": "Not listed", "Base_Bar_Per_Person": "Not listed",
         "Ceremony_Fee": "Not listed"}
    r.update(kw)
    return r


def test_numbers_normalised():
    assert R2.numbers_in("$1,800 starting") == [1800.0]
    assert R2.numbers_in("1.8k deposit") == [1800.0]
    assert R2.numbers_in("$300/HR, 6 hr minimum") == [300.0, 6.0]
    assert R2.numbers_in("Not listed") == []


def test_price_with_matching_quote_passes_and_formats_normalise():
    rows = [_row(Venue_Fee="1800", FB_Min="$12,000", Per_Person_FB=95,
                 Price_Quotes={"Venue_Fee": {"quote": "starting at $1,800", "page": 3},
                               "FB_Min": {"quote": "Food & beverage minimum 12k", "page": 3},
                               "Per_Person_FB": {"quote": "$95 per person", "page": 4}})]
    assert R2.check_price_quotes(rows) == []
    assert rows[0]["Venue_Fee"] == "1800" and "Flagged_Prices" not in rows[0]


def test_CANARY_planted_price_not_in_its_quote_is_rejected():
    rows = [_row(Venue_Fee="5500", Price_Quotes={"Venue_Fee": {"quote": "starting at $18,000", "page": 1}})]
    flagged = R2.check_price_quotes(rows)
    assert len(flagged) == 1 and flagged[0]["field"] == "Venue_Fee"
    assert rows[0]["Venue_Fee"] == "Not listed"          # NOT stored as a price
    assert rows[0]["Flagged_Prices"][0]["value"] == "5500"


def test_CANARY_hourly_rate_stored_as_flat_total_is_rejected():
    # model computed 1800 from "$300/HR, 6 hr minimum" and quoted the words it used
    rows = [_row(Venue_Fee="1800", Price_Quotes={"Venue_Fee": {"quote": "$300/HR 6 hr minimum", "page": 3}})]
    assert R2.check_price_quotes(rows)
    assert rows[0]["Venue_Fee"] == "Not listed"


def test_CANARY_missing_quote_is_rejected_non_prices_are_left_alone():
    rows = [_row(FB_Min="9000", Venue_Fee="Included", Ceremony_Fee="")]
    flagged = R2.check_price_quotes(rows)
    assert [f["field"] for f in flagged] == ["FB_Min"] and flagged[0]["reason"] == "no source quote"
    assert rows[0]["Venue_Fee"] == "Included" and rows[0]["Ceremony_Fee"] == ""


def test_only_the_failing_price_is_dropped():
    rows = [_row(Venue_Fee="2000", FB_Min="7000",
                 Price_Quotes={"Venue_Fee": {"quote": "Rental $2,000", "page": 11},
                               "FB_Min": {"quote": "Food Min. $3,000", "page": 11}})]
    R2.check_price_quotes(rows)
    assert rows[0]["Venue_Fee"] == "2000" and rows[0]["FB_Min"] == "Not listed"


def test_check_never_changes_which_rows_exist():
    rows = [_row(), _row(Venue_Fee="500")]
    R2.check_price_quotes(rows)
    assert len(rows) == 2
    assert R2.check_price_quotes("not a list") == []


# ── (a) extras v2: the grade's failure cases ─────────────────────────────────

PDF_TEXT = """Food and beverage is subject to a 25 percent taxable services charge.
Outside caterers are not permitted. Guests may stay in our 24 guest rooms.
All vendors are subject to prior approval by the hotel.
We require a room block of 35 rooms at the Hilton.
Ceremonies are held on the lawn; in case of rain the ballroom is the backup.
Soup station $12 per person. Chef attendant $150 - $200. The cake cutting fee is waived."""


def _facts(**kw):
    base = {"outside_caterer_allowed": {"value": "unknown"}, "lodging_on_site": {"value": "unknown"}}
    base.update(kw)
    return R2.validate_extras_v2(base, PDF_TEXT)


def test_caterer_yes_no_kept_when_quote_in_text_and_states_policy():
    f, d = _facts(outside_caterer_allowed={"value": "no", "source_quote": "Outside caterers are not permitted."})
    assert f["outside_caterer_allowed"]["value"] == "no" and not d


def test_CANARY_service_charge_line_does_not_count_as_a_catering_policy():
    q = "Food and beverage is subject to a 25 percent taxable services charge."
    f, d = _facts(outside_caterer_allowed={"value": "no", "source_quote": q})
    assert f is None and d[0]["field"] == "outside_caterer_allowed"


def test_CANARY_price_line_and_vendor_approval_line_do_not_count():
    for q in ("Soup station $12 per person.", "All vendors are subject to prior approval by the hotel."):
        f, d = _facts(outside_caterer_allowed={"value": "no", "source_quote": q})
        assert f is None, q


def test_CANARY_quote_not_in_pdf_text_is_dropped():
    f, d = _facts(outside_caterer_allowed={"value": "no", "source_quote": "All F&B through hotel only."})
    assert f is None and "not in PDF text" in d[0]["why"]


def test_no_readable_pdf_text_means_unknown_never_a_guess():
    f, d = R2.validate_extras_v2({"outside_caterer_allowed": {"value": "yes", "source_quote": "Outside caterers are not permitted."}}, "")
    assert f is None and "not readable" in d[0]["why"]


def test_approved_list_only_is_a_value():
    txt = "Couples must choose from our approved caterer list."
    f, _ = R2.validate_extras_v2({"outside_caterer_allowed": {"value": "approved_list_only",
                                  "source_quote": "choose from our approved caterer list."}}, txt)
    assert f["outside_caterer_allowed"]["value"] == "approved_list_only"


def test_lodging_room_block_is_not_on_site_lodging():
    f, d = _facts(lodging_on_site={"value": "yes", "rooms": 35, "source_quote": "We require a room block of 35 rooms at the Hilton."})
    assert f is None and "room block" in d[0]["why"]


def test_lodging_on_site_kept_with_rooms():
    f, _ = _facts(lodging_on_site={"value": "yes", "rooms": "24", "source_quote": "Guests may stay in our 24 guest rooms."})
    assert f["lodging_on_site"] == {"value": "yes", "source_quote": "Guests may stay in our 24 guest rooms.", "rooms": 24}


def test_indoor_outdoor_with_quotes_and_rain_backup():
    f, _ = _facts(indoor_outdoor={"setting": "both", "setting_quote": "Ceremonies are held on the lawn",
                                  "rain_backup": "yes", "rain_quote": "in case of rain the ballroom is the backup"})
    io_ = f["indoor_outdoor"]
    assert io_["setting"] == "both" and io_["rain_backup"] == "yes"
    f2, d2 = _facts(indoor_outdoor={"setting": "outdoor", "setting_quote": "Beautiful outdoor space for all"})
    assert f2 is None and d2        # quote not in the PDF text


def test_price_lines_ranges_are_low_high_never_midpoints_and_waived_marked():
    f, _ = _facts(price_lines=[{"name": "Chef attendant", "low": "150", "high": "200", "unit": "each"},
                               {"name": "Soup station", "low": 12, "high": "", "unit": "per person", "per_person": True},
                               {"name": "Cake cutting", "waived": True},
                               {"name": "Bad range", "low": 200, "high": 100},
                               {"name": "No price"}])
    lines = {l["name"]: l for l in f["price_lines"]}
    assert lines["Chef attendant"]["low"] == 150 and lines["Chef attendant"]["high"] == 200
    assert lines["Soup station"]["high"] is None and lines["Soup station"]["per_person"] is True
    assert lines["Cake cutting"]["waived"] is True and lines["Cake cutting"]["low"] is None
    assert "Bad range" not in lines and "No price" not in lines
    json.dumps(f)


# ── (c) image wrap ───────────────────────────────────────────────────────────

def _img(fmt, size=(800, 1000), mode="RGB"):
    from PIL import Image
    buf = io.BytesIO()
    Image.new(mode, size, (200, 30, 30) if mode == "RGB" else 128).save(buf, fmt)
    return buf.getvalue()


def test_magic_bytes_not_extension():
    assert R2.image_kind(_img("PNG")) == "png" and R2.image_kind(_img("JPEG")) == "jpeg"
    assert R2.image_kind(b"%PDF-1.7 ...") is None
    assert R2.image_kind(b"\x00\x00\x00\x18ftypheic" + b"\x00" * 20) == "heic"


@pytest.mark.parametrize("fmt", ["PNG", "JPEG"])
def test_image_is_wrapped_into_a_one_page_pdf(fmt):
    pdf, err = R2.wrap_images_to_pdf(_img(fmt))
    assert err is None and pdf[:4] == b"%PDF"
    assert b"/Count 1" in pdf and pdf.count(b"/Type /Page") >= 1   # exactly one page


def test_transparent_png_wraps_on_white():
    pdf, err = R2.wrap_images_to_pdf(_img("PNG", mode="L"))
    assert err is None and pdf[:4] == b"%PDF"


def test_CANARY_unreadable_images_are_refused_not_guessed():
    good = _img("JPEG")
    for bad in (good[:len(good) // 3],                       # truncated
                b"\xff\xd8\xff" + b"garbage" * 50,           # corrupt JPEG
                _img("PNG", size=(40, 40)),                  # too small to read
                b"\x00\x00\x00\x18ftypheic" + b"\x00" * 200):  # HEIC (no decoder or corrupt)
        pdf, err = R2.wrap_images_to_pdf(bad)
        assert pdf is None and err, bad[:12]


def test_download_wraps_only_with_flag(monkeypatch):
    monkeypatch.setenv("XANO_MACHINE_SECRET", "x")
    import extract_core as E
    data = _img("JPEG")

    class FakeDL:
        def __init__(self, buf, req): self.buf, self.n = buf, 0
        def next_chunk(self):
            self.buf.write(data); return None, True

    class Files:
        def get_media(self, fileId): return object()

    class Drive:
        def files(self): return Files()
    monkeypatch.setattr(E, "MediaIoBaseDownload", FakeDL)
    monkeypatch.delenv("TULLE_READER_IMAGE_WRAP", raising=False)
    out, err = E.download_pdf("https://drive.google.com/file/d/abc123/view", Drive())
    assert out is None and err == "Not a valid PDF"                    # today's behaviour
    monkeypatch.setenv("TULLE_READER_IMAGE_WRAP", "1")
    out, err = E.download_pdf("https://drive.google.com/file/d/abc123/view", Drive())
    assert err is None and out[:4] == b"%PDF"
    data = data[:len(data) // 3]
    out, err = E.download_pdf("https://drive.google.com/file/d/abc123/view", Drive())
    assert out is None and err.startswith("Image submission could not be read")


# ── (d) output ceiling on the pricing step ───────────────────────────────────

def test_pricing_step_ceiling(monkeypatch):
    monkeypatch.setenv("XANO_MACHINE_SECRET", "x")
    import extract_core as E
    import base64
    b64 = base64.b64encode(b"%PDF-fake").decode()
    for f in ("TULLE_READER_FIXES_TOKENS", "TULLE_READER_QUOTES"):
        monkeypatch.delenv(f, raising=False)
    assert E._pricing_step_max_tokens(b64) == 8000                      # today
    monkeypatch.setattr(RF, "pdf_page_count", lambda b: 14)
    monkeypatch.setenv("TULLE_READER_FIXES_TOKENS", "1")
    assert E._pricing_step_max_tokens(b64) == 28000                     # 2000/page, was cut at 8000
    monkeypatch.setattr(RF, "pdf_page_count", lambda b: None)
    assert E._pricing_step_max_tokens(b64) == 32000
    assert RF.call_timeout_for(28000) == RF.LONG_CALL_TIMEOUT_S
    monkeypatch.delenv("TULLE_READER_FIXES_TOKENS")
    monkeypatch.setenv("TULLE_READER_QUOTES", "1")                      # retired: adds no output now
    assert E._pricing_step_max_tokens(b64) == 8000


def test_batch_pricing_request_ceiling(monkeypatch):
    monkeypatch.setenv("XANO_MACHINE_SECRET", "x")
    import extract_core as E
    for f in ("TULLE_READER_FIXES_TOKENS", "TULLE_READER_QUOTES"):
        monkeypatch.delenv(f, raising=False)
    p3 = lambda page_count=None: [r for r in E._build_batch_requests("f", "P1", "V1", "N", page_count=page_count)
                                  if r["custom_id"].endswith("__p3")][0]["params"]["max_tokens"]
    assert p3() == 8000 and p3(14) == 8000
    monkeypatch.setenv("TULLE_READER_FIXES_TOKENS", "1")
    assert p3(14) == 28000 and p3() == 32000


def test_cut_off_reply_is_not_retried_when_ceiling_flag_on(monkeypatch):
    monkeypatch.setenv("XANO_MACHINE_SECRET", "x")
    import extract_core as E
    calls = []

    class Msg:
        stop_reason = "max_tokens"
        class usage:
            input_tokens = 10; output_tokens = 8000
        content = [type("B", (), {"text": '[{"a": "unterminated'})()]

    class Client:
        class messages:
            @staticmethod
            def create(**kw):
                calls.append(kw); return Msg()
    monkeypatch.setattr(E.time, "sleep", lambda s: None)
    monkeypatch.setenv("TULLE_READER_FIXES_TOKENS", "1")
    parsed, note, usage = E._call_claude_messages(Client(), [], "sys", max_tokens=8000)
    assert parsed is None and "cut off at max_tokens=8000" in note and usage["output"] == 8000
    assert len(calls) == 1
    monkeypatch.delenv("TULLE_READER_FIXES_TOKENS")
    calls.clear()
    E._call_claude_messages(Client(), [], "sys", max_tokens=8000)          # today: 3 tries
    assert len(calls) == 3


# ── storage hooks ────────────────────────────────────────────────────────────

@pytest.fixture
def core(monkeypatch):
    monkeypatch.setenv("XANO_MACHINE_SECRET", "x")
    monkeypatch.setenv("XANO_SUMMARY_ENDPOINT", "http://example.invalid/t36")
    monkeypatch.setenv("XANO_PRICING_ENDPOINT", "http://example.invalid/t37")
    import extract_core as E
    E._EXTRA_FACTS_COL.clear(); E._COLUMN_PROBE.clear()
    posted = []
    monkeypatch.setattr(E, "_post_row", lambda ep, payload, attempts=4: posted.append(payload) or True)
    return E, posted


def test_flagged_prices_column_written_only_when_it_exists(core, monkeypatch):
    E, posted = core
    row = _row(Venue_Fee="5500", Price_Quotes={"Venue_Fee": {"quote": "$18,000", "page": 1}})
    R2.check_price_quotes([row])
    monkeypatch.delenv("TULLE_READER_VERIFY", raising=False)
    monkeypatch.setenv("TULLE_T37_FLAGGED", "1")
    E._post_pricing_grid([row], "P1", "V1", "Hall", "2026-11-29T00:00:00")
    assert "Flagged_Prices" not in posted[0] and posted[0]["Venue_Fee"] == ""   # _clean turns "Not listed" into blank, as for every row
    monkeypatch.setenv("TULLE_READER_VERIFY", "1")
    E._post_pricing_grid([row], "P1", "V1", "Hall", "2026-11-29T00:00:00")
    assert json.loads(posted[1]["Flagged_Prices"])[0]["field"] == "Venue_Fee"
    monkeypatch.setenv("TULLE_T37_FLAGGED", "0")
    E._post_pricing_grid([row], "P1", "V1", "Hall", "2026-11-29T00:00:00")
    assert "Flagged_Prices" not in posted[2]


def test_separate_mode_stores_only_checked_facts(core, monkeypatch):
    E, posted = core
    monkeypatch.setenv("TULLE_READER_EXTRAS_SEPARATE", "1")
    monkeypatch.setenv("TULLE_T36_EXTRA_FACTS", "1")
    facts, _ = R2.validate_extras_v2({"end_time": "11 PM"}, "x")
    e = {"pdf_id": {"value": "P1"}, "vendor_id": {"value": "V1"}, "venue_name": {"value": "Hall"},
         "venue_fee_high_sat": {"value": "5000"}, "extra_facts": {"outside_caterer_allowed": {"value": "yes", "source_quote": "q"}}}
    E._post_summary([dict(e)], {}, "2026-11-29T00:00:00")
    assert "extra_facts" not in posted[0]              # an unchecked object is never stored in separate mode
    e2 = dict(e); E._attach_extra_facts([e2], facts)
    E._post_summary([e2], {}, "2026-11-29T00:00:00")
    assert posted[1]["extra_facts"]["end_time"] == "11 PM"


def test_extras_call_uses_its_own_prompt_and_validates(monkeypatch):
    monkeypatch.setenv("XANO_MACHINE_SECRET", "x")
    import extract_core as E
    seen = {}

    def fake_call(client, pdf_b64, system, user, max_tokens=6000, model=None):
        seen.update(system=system, user=user)
        return {"outside_caterer_allowed": {"value": "no", "source_quote": "Outside caterers are not permitted."}}, "", {"input": 1}
    monkeypatch.setattr(E, "call_claude", fake_call)
    facts, note, usage, dropped = E._extract_extras_separate(None, "b64", "Hall", PDF_TEXT)
    assert seen["system"] is R2.EXTRAS_SYSTEM and facts["outside_caterer_allowed"]["value"] == "no"
    assert E.SUMMARY_PROMPT not in seen["system"]


def test_batch_extras_request_shape():
    monkeypatch_env = os.environ.setdefault("XANO_MACHINE_SECRET", "x")
    import extract_core as E
    r = E._build_extras_batch_request("file_1", "P9", "Hall")
    assert r["custom_id"] == "P9__x" and r["params"]["system"] == R2.EXTRAS_SYSTEM
    assert r["params"]["messages"][0]["content"][0]["source"]["file_id"] == "file_1"


# ── (e) vibe proposer ────────────────────────────────────────────────────────

def test_vibe_proposer_rules_and_seeded_sample():
    import propose_vibe_tags as V
    tags, ev = V.propose("A restored castle with mountain views and a modern glass atrium")
    assert tags == ["Castle", "Modern", "Mountain"] and "castle" in ev["Castle"]
    assert V.propose("Garden terrace with string lights")[0] == []
    rows = [{"vendor_id": str(i), "description": ""} for i in range(50)]
    assert V.sample_rows(rows, 10, 1129) == V.sample_rows(rows, 10, 1129)
    assert V.sample_rows(rows, 10, 1129) != V.sample_rows(rows, 10, 7)
