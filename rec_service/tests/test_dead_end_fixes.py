"""REC_DEAD_END_FIXES (2026-12-08): source-document requests, commands that are not venue names, no bare refusals.
Offline: Xano and the model are stubbed. Anything that needs a live model reading DEAD_END_RULES is NOT tested here."""
import sys
import pathlib

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent))
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
import pytest  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

import agent  # noqa: E402
import app  # noqa: E402
import config  # noqa: E402
import dead_ends  # noqa: E402
import xano  # noqa: E402
from test_name_lookup import env, settle  # noqa: E402,F401

KOHL_ROWS = [{"id": 2, "PDF_ID": "P2", "PDF_Link": "https://drive.example/kohl", "Current_Assignment": "Primary",
              "Year_of_Pricing": "2026"}]


@pytest.fixture
def on(monkeypatch):
    monkeypatch.setattr(config, "DEAD_END_FIXES", True)


@pytest.fixture
def pdfs(monkeypatch):
    st = {"asked": [], "rows": {"V1675": KOHL_ROWS}}
    monkeypatch.setattr(xano, "pdf_rows", lambda token, vid: st["asked"].append(vid) or st["rows"].get(vid, []))
    return st


def refine(text, surface=None, chat_id=9):
    params = {"surface": surface} if surface else {}
    r = TestClient(app.app).post("/rec/refine", params=params, json={"chat_id": chat_id, "message": text})
    assert r.status_code == 200, r.text
    return r.json()


KOHL = {"vendor_id": "V1675", "vendor_idx": 77, "name": "Kohl Mansion", "state": "California", "category": "Venue"}


# ---------------------------------------------------------------- the flag
def test_flag_default_off():
    assert config.DEAD_END_FIXES is False


def test_flag_off_prompt_is_unchanged_and_on_only_appends(monkeypatch):
    monkeypatch.setattr(config, "DEAD_END_FIXES", False)
    off = agent.system_prompt()
    assert "NO BARE REFUSALS" not in off and "dead_ends" not in off
    monkeypatch.setattr(config, "DEAD_END_FIXES", True)
    on_ = agent.system_prompt()
    assert on_ == off + "\n\n" + dead_ends.DEAD_END_RULES      # appended last: nothing else moves
    assert "NO BARE REFUSALS" not in agent.SYSTEM     # SYSTEM itself is untouched (origin/main parity: test_next_step_chips)


def test_flag_off_nothing_new_runs(env, pdfs, monkeypatch):
    def boom(*a, **k):
        raise AssertionError("dead_ends code ran with the flag off")
    monkeypatch.setattr(app, "_source_fast", boom)
    monkeypatch.setattr(dead_ends, "classify", boom)
    monkeypatch.setattr(dead_ends, "is_source_request", boom)
    j = refine("show me the actual pdf")
    # Today's dead end, pinned: "the actual pdf" is read as a venue called "The Actual" and answered "We don't have ... yet".
    assert "We don't have The Actual yet" in j["text"] and env["model"] == 0


def test_flag_off_pdf_endpoint_still_passes_undefined_through(monkeypatch, pdfs):
    monkeypatch.setattr(app, "_auth", lambda a: ("tok", {"id": 7}))
    monkeypatch.setattr(xano, "plan_label", lambda u: "Free")
    TestClient(app.app).post("/rec/pdf", json={"vendor_id": "undefined"}, headers={"Authorization": "Bearer x"})
    assert pdfs["asked"] == ["undefined"]          # today's behaviour, pinned


# ---------------------------------------------------------------- 1. "undefined" is no venue
@pytest.mark.parametrize("v", ["undefined", "null", "", " ", "None", "NaN", "0", None])
def test_real_id_rejects_placeholders(v):
    assert dead_ends.real_id(v) is None


def test_page_refs():
    assert dead_ends.page_vendor_ref("bubble:/vendors/undefined?v=4321") == ("idx", "4321")
    assert dead_ends.page_vendor_ref("bubble:/vendors/undefined?v=V1675") == ("id", "V1675")
    for s in ("bubble:/vendors/undefined?v=undefined", "bubble:/vendors/undefined-copy", "bubble:/vendors/undefined?v=",
              "planner", "", None):
        assert dead_ends.page_vendor_ref(s) is None
    assert dead_ends.page_vendor_idx("bubble:/vendors/undefined?v=V1675") is None


def test_pdf_endpoint_refuses_undefined_vendor_id(on, monkeypatch, pdfs):
    monkeypatch.setattr(app, "_auth", lambda a: ("tok", {"id": 7}))
    r = TestClient(app.app).post("/rec/pdf", json={"vendor_id": "undefined"}, headers={"Authorization": "Bearer x"})
    assert r.status_code == 400 and pdfs["asked"] == []        # no Xano read for a vendor that is "undefined"


def test_source_request_with_v_undefined_does_not_use_it(on, env, pdfs, monkeypatch):
    seen = []
    monkeypatch.setattr(xano, "vendor_card_by_idx", lambda i: seen.append(i) or KOHL)
    monkeypatch.setattr(xano, "cached_vendor_card", lambda v, stats=None: seen.append(v) or KOHL)
    j = refine("show me the actual pdf", surface="bubble:/vendors/undefined?v=undefined", chat_id=9)
    assert seen == [] and j["cards"] == [] and "Discover Vendors" in j["text"]


# ---------------------------------------------------------------- 1. source requests
@pytest.mark.parametrize("text", [
    "the source pdf and not ai summary", "show me the actual pdf", "where does this number come from",
    "can I see the pricing sheet", "Can I see the pricing PDF for Kohl Mansion", "i want the original pricing document",
    "where did these prices come from?", "open the pdf not the summary"])
def test_source_requests_detected(text):
    assert dead_ends.is_source_request(text)


@pytest.mark.parametrize("text", [
    "barn venues in Georgia", "how much does Kohl Mansion cost", "Is a venue I like realistic?", "thanks",
    "what is the average price of a photographer", "Cost breakdown for Kohl Mansion", "nevermind"])
def test_other_messages_are_not_source_requests(text):
    assert not dead_ends.is_source_request(text)


def test_last_venue_discussed_leads_with_its_card(on, env, pdfs):
    env["history"] = [{"role": "user", "text": "Khol mansion", "cards": []},
                      {"role": "assistant", "text": "Here's Kohl Mansion.", "cards": [KOHL], "chips": []}]
    j = refine("the source pdf and not ai summary")
    assert env["model"] == 0 and [c["vendor_id"] for c in j["cards"]] == ["V1675"]
    assert j["lookup"]["status"] == "source" and "pricing PDF" in j["text"]
    assert pdfs["asked"] == ["V1675"]
    assert j["text"].startswith("Here is Kohl Mansion")        # the card (with the Open pricing PDF control) leads


def test_page_venue_beats_last_discussed(on, env, pdfs, monkeypatch):
    other = dict(KOHL, vendor_id="V9", name="Other Place")
    env["history"] = [{"role": "assistant", "text": "x", "cards": [other], "chips": []}]
    pdfs["rows"]["V1675"] = KOHL_ROWS
    monkeypatch.setattr(xano, "vendor_card_by_idx", lambda i: KOHL if str(i) == "77" else None)
    j = refine("where does this number come from", surface="bubble:/vendors/undefined?v=77")
    assert [c["vendor_id"] for c in j["cards"]] == ["V1675"]


def test_page_venue_by_vendor_id_string(on, env, pdfs, monkeypatch):
    monkeypatch.setattr(xano, "cached_vendor_card", lambda v, stats=None: KOHL if v == "V1675" else None)
    j = refine("show me the actual pdf", surface="bubble:/vendors/undefined?v=V1675")
    assert [c["vendor_id"] for c in j["cards"]] == ["V1675"]


def test_venue_named_in_the_message_wins(on, env, pdfs):
    env["history"] = [{"role": "assistant", "text": "x", "cards": [dict(KOHL, vendor_id="V9", name="Other")], "chips": []}]
    j = refine("show me the actual pdf for Khol mansion")
    assert [c["vendor_id"] for c in j["cards"]] == ["V1675"] and env["model"] == 0


def test_no_venue_says_so_and_offers_a_next_step(on, env, pdfs):
    j = refine("show me the actual pdf")          # no page, no history
    assert j["cards"] == [] and env["model"] == 0
    assert "Discover Vendors" in j["text"] and j["text"].count(".") == 2 and "name" in j["text"].lower()


def test_several_venues_last_turn_asks_which(on, env, pdfs):
    env["history"] = [{"role": "assistant", "text": "x", "cards": [KOHL, dict(KOHL, vendor_id="V2", name="B")], "chips": []}]
    j = refine("show me the actual pdf")
    assert j["cards"] == [] and "which" in j["text"]


def test_venue_without_pdf_says_so(on, env, pdfs):
    pdfs["rows"]["V1675"] = []
    env["history"] = [{"role": "assistant", "text": "x", "cards": [KOHL], "chips": []}]
    j = refine("show me the actual pdf")
    assert j["cards"] == [] and "don't have a pricing PDF" in j["text"] and "Discover Vendors" in j["text"]


def test_pdf_lookup_failure_falls_back_to_the_model(on, env, monkeypatch):
    def boom(token, vid):
        raise xano.XanoError("500")
    monkeypatch.setattr(xano, "pdf_rows", boom)
    env["history"] = [{"role": "assistant", "text": "x", "cards": [KOHL], "chips": []}]
    assert refine("show me the actual pdf")["text"] == "model picks"      # never "no PDF" because of our own failure


def test_free_couple_card_has_no_price(on, env, pdfs):
    env["forever"], env["access"] = False, False
    env["history"] = [{"role": "assistant", "text": "x", "cards": [dict(KOHL, venue_fee_range=[19000, 19000])], "chips": []}]
    j = refine("show me the actual pdf")
    c = j["cards"][0]
    assert c["vendor_id"] == "V1675" and "venue_fee_range" not in c and c.get("price_locked") and "$" not in j["text"]


# ---------------------------------------------------------------- 2. commands are not venue names
@pytest.mark.parametrize("text,kind", [
    ("nevermind", "control"), ("never mind - disregard", "control"), ("no", "control"), ("stop", "control"),
    ("start over", "control"), ("Nevermind, thanks!", "control"), ("cancel", "control"), ("go back", "control"),
    ("exclude New York City", "exclusion"), ("exclude NYC", "exclusion"), ("not in Ohio", "exclusion"),
    ("no Texas", "exclusion"), ("skip Chicago", "exclusion"), ("without Brooklyn", "exclusion")])
def test_classify(text, kind):
    assert dead_ends.classify(text) == kind


@pytest.mark.parametrize("text", ["oheka castle", "Khol mansion", "Bacchus, Brooklyn", "The Barn at Forest Hill",
                                  "garden venues in Ohio under 30k", "Kohl Mansion pricing"])
def test_real_names_and_searches_are_not_commands(text):
    assert dead_ends.classify(text) is None


@pytest.mark.parametrize("text", ["exclude New York City", "cancel", "go back", "clear filters", "skip Chicago",
                                  "exclude the Plaza Hotel"])
def test_these_were_looked_up_as_venue_names_without_the_fix(text):
    """The bad case: with the flag off the lookup reads them as a venue name (detect() returns a name)."""
    import lookup
    kw = dict(v2=True, guard=True, dym=True, v3=True, edits=True, strict=True)
    assert lookup.detect(text, **kw) is not None


@pytest.mark.parametrize("text", ["exclude New York City", "cancel", "go back", "exclude the Plaza Hotel"])
def test_with_the_flag_on_they_never_reach_the_lookup(on, env, monkeypatch, text):
    called = []
    monkeypatch.setattr(app.lookup, "detect", lambda *a, **k: called.append(a) or None)
    j = refine(text)
    assert called == [] and env["model"] == 1 and j["text"] == "model picks" and j["cards"] == []


def test_flag_off_the_lookup_is_asked_as_before(env, monkeypatch):
    called = []
    monkeypatch.setattr(app.lookup, "detect", lambda *a, **k: called.append(a) or None)
    refine("exclude New York City")
    assert len(called) == 1


def test_a_real_name_still_looks_up_with_the_flag_on(on, env):
    j = refine("Khol mansion")
    assert env["model"] == 0 and j["lookup"]["status"] == "found"


# ---------------------------------------------------------------- 3. no bare refusals
def test_rules_text_has_the_three_parts():
    t = dead_ends.DEAD_END_RULES
    assert "FIRST sentence says plainly what you cannot do" in t
    assert "the closest thing Tulle does hold" in t and "ENDS with one concrete next step" in t
    assert "good price" not in t.lower() and "bargain" not in t.lower()
    assert "the planner" not in t.lower()                       # the feature has no name or persona


def test_no_second_model_call_was_added():
    import inspect
    src = inspect.getsource(dead_ends)
    assert "anthropic" not in src and "claude" not in src.lower()
