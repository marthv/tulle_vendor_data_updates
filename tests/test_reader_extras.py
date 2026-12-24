"""Tests for TULLE_READER_EXTRAS (extra_facts) and the prose-tolerant JSON parser.

No network, no model calls. Flag off: prompts and batch requests must be byte-identical to
origin/main (compared by running both trees in subprocesses). Run:
    python -m pytest tests/test_reader_extras.py -q
"""
import json
import os
import subprocess
import sys
import tempfile

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
import reader_fixes as RF  # noqa: E402

DUMP = r"""
import json, os, sys
sys.path.insert(0, os.getcwd())
os.environ.setdefault("XANO_MACHINE_SECRET", "x")
import extract_core as E
out = {"summary": E.SUMMARY_PROMPT, "merged": E.MERGED_PROMPT, "pricing": E.PRICING_PROMPT_DIRECT,
       "m": E._build_merged_batch_request("f1", "P1", "V1", "Venue"),
       "k": E._build_merged_batch_request("f1", "P1", "V1", "Venue", category=E.CAT_PHOTOGRAPHY)}
print(json.dumps(out, sort_keys=True))
"""
FLAGS = ("TULLE_READER_EXTRAS", "TULLE_READER_FIXES_HOURLY", "TULLE_READER_FIXES_TOKENS",
         "TULLE_READER_FIXES_CURRENCY", "TULLE_READER_FIXES_INCLUDED_FEE")


def _dump(tree, env_extra=None):
    env = {k: v for k, v in os.environ.items() if k not in FLAGS}
    env.update(env_extra or {})
    r = subprocess.run([sys.executable, "-c", DUMP], cwd=tree, env=env, capture_output=True,
                       text=True, timeout=120)
    assert r.returncode == 0, r.stderr[-800:]
    return r.stdout.strip().splitlines()[-1]


@pytest.fixture(scope="module")
def base_tree():
    tmp = tempfile.mkdtemp(prefix="tvdu_base_")
    for f in ("extract_core.py", "reader_fixes.py"):
        src = subprocess.run(["git", "show", f"origin/main:{f}"], cwd=ROOT, capture_output=True)
        if src.returncode != 0:
            pytest.skip("origin/main not available")
        open(os.path.join(tmp, f), "wb").write(src.stdout)
    return tmp


def test_flag_off_prompts_and_requests_identical_to_origin_main(base_tree):
    assert _dump(ROOT) == _dump(base_tree)


def test_flag_on_changes_only_the_summary_prompt():
    off = json.loads(_dump(ROOT))
    on = json.loads(_dump(ROOT, {"TULLE_READER_EXTRAS": "1"}))
    assert on["summary"] != off["summary"] and "extra_facts" in on["summary"]
    assert "extra_facts" in on["merged"] and "extra_facts" not in off["merged"]
    assert on["pricing"] == off["pricing"] and on["k"] == off["k"]
    assert on["m"][0]["params"]["max_tokens"] == off["m"][0]["params"]["max_tokens"]
    assert "NEVER invent" in on["summary"] and "source_quote" in on["summary"]


# ── parser ───────────────────────────────────────────────────────────────────

def test_parser_strict_json_unchanged():
    assert RF.parse_model_json('{"a": 1}') == {"a": 1}
    assert RF.parse_model_json('```json\n{"a": [1,2]}\n```') == {"a": [1, 2]}


def test_parser_accepts_prose_before_and_after():
    assert RF.parse_model_json('Here is the result:\n{"summary": {"x": 1}}\nLet me know!') == {"summary": {"x": 1}}
    assert RF.parse_model_json('Sure. [{"a": 1}, {"a": 2}] Done.') == [{"a": 1}, {"a": 2}]
    assert RF.parse_model_json('Note {braces} first. ```json\n{"ok": true}\n``` bye') == {"ok": True}


@pytest.mark.parametrize("bad", ["", "no json here", "{broken", None])
def test_parser_still_raises_when_no_json(bad):
    import json as j
    with pytest.raises(j.JSONDecodeError):
        RF.parse_model_json(bad)


def test_parser_wired_into_call_and_batch_paths(monkeypatch):
    monkeypatch.setenv("XANO_MACHINE_SECRET", "x")
    import extract_core as E
    assert E._parse_batch_text('Result: {"summary": {}} thanks') == {"summary": {}}

    class Msg:
        class usage:
            input_tokens = output_tokens = 1
        content = [type("B", (), {"text": 'Sure!\n{"a": 1}\nHope that helps'})()]

    class Client:
        class messages:
            @staticmethod
            def create(**kw):
                return Msg()
    parsed, _n, _u = E._call_claude_messages(Client(), [], "sys")
    assert parsed == {"a": 1}


# ── extra_facts validation ───────────────────────────────────────────────────

GOOD = {
    "outside_caterer_allowed": {"value": "yes", "condition": "with buyout fee",
                                "source_quote": "Outside caterers permitted with a $1,500 buyout fee"},
    "lodging_on_site": {"value": "yes", "rooms": "24", "source_quote": "24 guest rooms on property"},
    "end_time": "11:00 PM", "hours_included": "6 hours",
    "deposit": {"amount": "$2,500", "percent": "", "terms": "non-refundable, balance 30 days out"},
    "price_lines": [{"name": "Plated dinner", "price": "$95", "unit": "per person", "per_person": True},
                    {"name": "Cake cutting", "price": 2, "unit": "per person", "per_person": "true"}],
}


def test_validate_good_object():
    out = RF.validate_extra_facts(GOOD)
    assert out["outside_caterer_allowed"] == {"value": "yes", "source_quote": GOOD["outside_caterer_allowed"]["source_quote"],
                                              "condition": "with buyout fee"}
    assert out["lodging_on_site"]["rooms"] == 24
    assert out["deposit"] == {"amount": 2500, "percent": None, "terms": "non-refundable, balance 30 days out"}
    assert out["price_lines"][0] == {"name": "Plated dinner", "price": 95, "unit": "per person", "per_person": True}
    assert out["price_lines"][1]["per_person"] is True
    json.dumps(out)   # storable


def test_yes_no_without_quote_becomes_unknown():
    g = json.loads(json.dumps(GOOD))
    g["outside_caterer_allowed"]["source_quote"] = ""
    out = RF.validate_extra_facts(g)
    assert out["outside_caterer_allowed"] == {"value": "unknown", "source_quote": "", "condition": ""}


def test_nothing_stated_returns_none_not_empty_object():
    assert RF.validate_extra_facts({}) is None
    assert RF.validate_extra_facts("nope") is None
    assert RF.validate_extra_facts({"outside_caterer_allowed": {"value": "unknown"},
                                    "deposit": {"amount": "", "percent": "", "terms": ""},
                                    "price_lines": [{"name": "", "price": ""}]}) is None


def test_bad_values_dropped_not_invented():
    out = RF.validate_extra_facts({"deposit": {"percent": 250, "amount": -5, "terms": "x"},
                                   "price_lines": [{"name": "Bar", "price": "n/a"}, {"name": "Open bar", "price": 40}, "junk"],
                                   "lodging_on_site": {"value": "maybe", "source_quote": "q"}})
    assert out["deposit"]["percent"] is None and out["deposit"]["amount"] is None
    assert [l["name"] for l in out["price_lines"]] == ["Open bar"]
    assert out["lodging_on_site"]["value"] == "unknown"


def test_price_lines_capped():
    many = [{"name": f"i{i}", "price": i + 1} for i in range(100)]
    assert len(RF.validate_extra_facts({"price_lines": many})["price_lines"]) == RF.MAX_PRICE_LINES


# ── write only when the column exists ────────────────────────────────────────

@pytest.fixture
def core(monkeypatch):
    monkeypatch.setenv("XANO_MACHINE_SECRET", "x")
    monkeypatch.setenv("XANO_SUMMARY_ENDPOINT", "http://example.invalid/t36")
    import extract_core as E
    E._EXTRA_FACTS_COL.clear()
    posted = []
    monkeypatch.setattr(E, "_post_row", lambda ep, payload, attempts=4: posted.append(payload) or True)
    return E, posted


def _entry():
    e = {k: {"value": "", "confidence": "high"} for k in ("pricing_year", "venue_type")}
    e.update({"pdf_id": {"value": "P1"}, "vendor_id": {"value": "V1"}, "venue_name": {"value": "Hall"},
              "venue_fee_high_sat": {"value": "5000"}, "extra_facts": GOOD})
    return e


def test_flag_off_never_writes_extra_facts(core, monkeypatch):
    E, posted = core
    monkeypatch.delenv("TULLE_READER_EXTRAS", raising=False)
    monkeypatch.setenv("TULLE_T36_EXTRA_FACTS", "1")
    E._post_summary([_entry()], {}, "2026-11-29T00:00:00")
    assert posted and "extra_facts" not in posted[0]


def test_flag_on_column_missing_writes_nothing_extra(core, monkeypatch):
    E, posted = core
    monkeypatch.setenv("TULLE_READER_EXTRAS", "1")
    monkeypatch.delenv("TULLE_T36_EXTRA_FACTS", raising=False)

    class R:
        status_code = 200
        def raise_for_status(self): pass
        def json(self): return [{"id": 1, "PDF_ID": "P0"}]      # no extra_facts key
    monkeypatch.setattr(E.requests, "get", lambda *a, **k: R())
    E._post_summary([_entry()], {}, "2026-11-29T00:00:00")
    assert posted and "extra_facts" not in posted[0]


def test_flag_on_column_present_writes_validated_object(core, monkeypatch):
    E, posted = core
    monkeypatch.setenv("TULLE_READER_EXTRAS", "1")
    monkeypatch.delenv("TULLE_T36_EXTRA_FACTS", raising=False)

    class R:
        status_code = 200
        def raise_for_status(self): pass
        def json(self): return {"items": [{"id": 1, "extra_facts": None}]}
    monkeypatch.setattr(E.requests, "get", lambda *a, **k: R())
    E._post_summary([_entry()], {}, "2026-11-29T00:00:00")
    assert posted[0]["extra_facts"]["lodging_on_site"]["rooms"] == 24


def test_probe_error_means_not_written(core, monkeypatch):
    E, posted = core
    monkeypatch.setenv("TULLE_READER_EXTRAS", "1")
    monkeypatch.delenv("TULLE_T36_EXTRA_FACTS", raising=False)
    def boom(*a, **k): raise RuntimeError("503")
    monkeypatch.setattr(E.requests, "get", boom)
    E._post_summary([_entry()], {}, "2026-11-29T00:00:00")
    assert "extra_facts" not in posted[0]
