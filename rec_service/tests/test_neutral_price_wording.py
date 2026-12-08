"""REC_NEUTRAL_PRICE_WORDING (2026-12-08): no price-as-good/bad wording, no giant budget percentage. Offline."""
import json, os, pathlib, re, sys, types
os.environ.setdefault("REC_FOREVER_ONLY", "0")
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent))
for mod in ("anthropic",):
    sys.modules.setdefault(mod, types.ModuleType(mod))
sys.modules["anthropic"].beta_tool = getattr(sys.modules["anthropic"], "beta_tool", lambda f: f)
import config  # noqa: E402
import estimate  # noqa: E402
import xano  # noqa: E402

FIX = pathlib.Path(__file__).resolve().parent / "fixtures"
BANNED = re.compile(r"expensive|cheap|pricey|afford|steep|bargain|luxury|great value|budget-friendly", re.I)


def band(name):
    return json.loads((FIX / name).read_text(encoding="utf8"))["space"]["band"]


def on(monkeypatch, v=True):
    monkeypatch.setattr(config, "NEUTRAL_PRICE_WORDING", v)


def test_default_is_off():
    assert config.NEUTRAL_PRICE_WORDING is False


def test_flag_off_is_byte_identical(monkeypatch):
    on(monkeypatch, False)
    b = band("pi_V586_2026-11-20.json")
    assert estimate.neutral_band_sentence(b) == "This sits at the expensive end for New York."
    assert estimate.budget_phrase(38200, 4000) == " (955% of your budget)"
    e = {"total_before_tax_and_gratuity": 38200, "guests": 75, "per_guest": 509, "lines": [], "estimated_lines": []}
    assert estimate.label(e, 4000).endswith("(955% of your budget)")
    assert estimate.summary(e, 4000)["share_of_budget_pct"] == 955


def test_band_sentence_high_priced_venue_has_no_banned_words(monkeypatch):
    on(monkeypatch)
    for f in ("pi_V586_2026-11-20.json", "pi_V762_2026-11-20.json", "pi_V5699_2026-11-20.json", "pi_V2574.json"):
        s = estimate.neutral_band_sentence(band(f))
        assert not BANNED.search(s), s
        assert "above the typical" in s
    s = estimate.neutral_band_sentence(band("pi_V586_2026-11-20.json"))
    assert "$221 to $661 a guest" in s and "New York" in s


def test_band_sentence_other_cases_untouched(monkeypatch):
    on(monkeypatch)
    for f in ("pi_V1040.json", "pi_v29_V2355_default.json"):
        b = band(f)
        assert estimate.neutral_band_sentence(b) == b["sentence"]


def test_normal_budget_case(monkeypatch):
    on(monkeypatch)
    assert estimate.budget_phrase(30000, 40000) == " (75% of your budget)"


def test_extreme_budget_case_955(monkeypatch):
    """The live case: a $38,200 estimate against a $4,000 profile budget = 9.55x, a real ratio, not a units bug."""
    on(monkeypatch)
    p = estimate.budget_phrase(38200, 4000)
    assert p == " (about 9.6 times your budget of $4,000)" and "%" not in p
    e = {"total_before_tax_and_gratuity": 38200, "guests": 75, "per_guest": 509, "lines": [], "estimated_lines": []}
    assert "955" not in estimate.label(e, 4000)
    s = estimate.summary(e, 4000)
    assert "share_of_budget_pct" not in s and s["times_your_budget"] == 9.6 and s["your_budget"] == 4000
    assert estimate.budget_phrase(380000, 4000) == " (about 95 times your budget of $4,000)"


def test_missing_budget(monkeypatch):
    on(monkeypatch)
    assert estimate.budget_phrase(30000, 0) == ""
    e = {"total_before_tax_and_gratuity": 30000, "guests": 100, "per_guest": 300, "lines": [], "estimated_lines": []}
    assert "budget" not in estimate.label(e, 0)
    assert "share_of_budget_pct" not in estimate.summary(e, 0)


def test_venue_pricing_verdict_rewritten_only_with_flag(monkeypatch):
    d = json.loads((FIX / "pi_V586_2026-11-20.json").read_text(encoding="utf8"))
    monkeypatch.setattr(xano, "_get", lambda *a, **k: d)
    on(monkeypatch, False)
    assert "expensive end" in xano.venue_pricing("t", "V586", True)["verdict"]
    on(monkeypatch)
    assert not BANNED.search(xano.venue_pricing("t", "V586", True)["verdict"])
