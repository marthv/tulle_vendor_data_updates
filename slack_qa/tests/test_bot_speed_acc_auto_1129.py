"""Tulle Bot speed / accuracy / autonomy build (2026-11-29). Pass bars were written before the build (see
.claude/merge_bot_2026-11-22/speed_acc_auto_build_2026-11-29.md):
 (1) speed: fast mode never changes an outcome, and its after-check wait is shorter (virtual clock);
 (2) accuracy: the two false alarms of 11-29 (Aldworth DERIVED_STALE, Calamigos COUNTER) no longer fail, and >= 5 planted REAL failures still FAIL;
 (3) autonomy: MERGE_AUTO is off by default; on, it never merges a pair with a price alert / failed / can't-compute price, a failed live rule,
     a non-clean PDF check, or past the daily cap; an after-check failure still pauses (tests in test_merge_auto_1129.py);
 (4) no safety rule loosened (the `g in e` Time_of_Submission test and every verify_applied rule are untouched).
No network, no real waiting."""
import copy
import json
import os
import shutil
import subprocess
import sys
import types

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import merge_checker as mc  # noqa: E402
import merge_timing  # noqa: E402


# ============================================================================================ A. accuracy: the two false alarms
def test_long_airtable_dates_are_read():
    assert mc.when("February 5, 2025 at 4:44 PM").year == 2025
    assert mc.when("6/25/2026").month == 6 and mc.when("11/7/2025 3:27:49").day == 7 and mc.when("2025-03-01T10:00:00Z").year == 2025
    assert mc.when("not a date") is None and mc.when("") is None and mc.when(None) is None


def _tos(survivor, *losers):
    rows = [{"Time_of_Submission": t} for t in (survivor,) + losers]
    return mc.expect_t11(rows[0], rows[1:])[0]["Time_of_Submission"]


def test_calamigos_and_canyonwood_expect_the_earliest_date_the_live_merge_picked():
    # 11-29 10:33 and 10:48: expected ["6/25/2026"] / ["10/2/2026"], live wrote the February 2025 value; both paused the queue
    assert _tos("6/25/2026", "February 5, 2025 at 4:44 PM") == ["February 5, 2025 at 4:44 PM"]
    assert _tos("February 2, 2025 at 5:14 PM", "10/2/2026") == ["February 2, 2025 at 5:14 PM"]


def test_time_of_submission_rule_still_rejects_a_wrong_value():
    exp = _tos("6/25/2026", "February 5, 2025 at 4:44 PM")
    assert "6/25/2026" not in exp and "February 6, 2025 at 4:44 PM" not in exp       # the later date is a real COUNTER failure
    assert _tos("6/25/2026", "garbage") == ["6/25/2026"]                              # one unreadable date: ep578 keeps the survivor's
    assert _tos("", "") == [""] and _tos("3/1/2025", "3/1/2025") == ["3/1/2025", "3/1/2025"]


# the variant-merge loop of live fn54 (copied from getFunction 54 on 2026-11-29), run in node on Aldworth's real t36 rows
MERGE_JS = r"""
const slugOf=(s)=>{let t=String(s).trim().toLowerCase();if(t.indexOf('the ')===0)t=t.substring(4);let o='';for(const c of t)if((c>='a'&&c<='z')||(c>='0'&&c<='9'))o+=c;return o;};
const rows=JSON.parse(process.argv[1]);const groups={};
for(const r of rows){const sl=slugOf(r.n);if(!groups[sl])groups[sl]={slug:sl,recs:[]};groups[sl].recs.push({cap:r.cap});}
const capOf=(g)=>{let c=null;for(const r of g.recs)if(r.cap!==null&&(c===null||r.cap>c))c=r.cap;return c;};
let changed=true;
while(changed){changed=false;const slugs=Object.keys(groups);
 for(let i=0;i<slugs.length&&!changed;i++)for(let j=i+1;j<slugs.length&&!changed;j++){
  const a=groups[slugs[i]],b=groups[slugs[j]];if(!a||!b)continue;
  const sa=a.slug,sb=b.slug;const shorter=sa.length<=sb.length?a:b,longer=sa.length<=sb.length?b:a;
  if(shorter.slug.length<4)continue;if(longer.slug.indexOf(shorter.slug)===-1)continue;
  const ca=capOf(a),cb=capOf(b);if(ca!==null&&cb!==null&&ca!==cb)continue;
  const keepA=a.recs.length>b.recs.length||(a.recs.length===b.recs.length&&sa.length>=sb.length);
  const keep=keepA?a:b,drop=keepA?b:a;for(const r of drop.recs)keep.recs.push(r);delete groups[drop.slug];changed=true;}}
console.log(JSON.stringify(Object.keys(groups).sort()));
"""
ALDWORTH = [  # real V5343 table-36 rows (id, room, capacity), read 2026-11-29 after the merge
    {"id": 679, "n": "Manor and grounds", "cap": 200}, {"id": 6729, "n": "Aldworth Manor", "cap": 200},
    {"id": 6831, "n": "Aldworth Manor", "cap": 200}, {"id": 7216, "n": "Aldworth Manor", "cap": 200},
    {"id": 11594, "n": "Aldworth Manor and grounds", "cap": 200}]


def _groups(rows):
    out = subprocess.run(["node", "-e", MERGE_JS, json.dumps(rows)], capture_output=True, text=True, timeout=30)
    return json.loads(out.stdout)


@pytest.mark.skipif(shutil.which("node") is None, reason="node not installed")
def test_aldworth_room_depends_on_row_order_and_live_order_keeps_manorandgrounds():
    asc = _groups(sorted(ALDWORTH, key=lambda r: r["id"]))
    desc = _groups(sorted(ALDWORTH, key=lambda r: -r["id"]))
    assert "manorandgrounds" not in asc                     # what the old checker predicted: the false DERIVED_STALE
    assert "manorandgrounds" in desc                        # what live fn54 wrote (t62 V5343|manorandgrounds)


def test_fn54_is_handed_table_36_newest_first(monkeypatch):
    seen = {}
    monkeypatch.setattr(mc, "lambdas", lambda fid: ["code"])
    monkeypatch.setattr(mc, "node", lambda code, var: seen.update(var) or {"rows": []})
    t36 = [{"id": i, "VENDOR_ID": "V1"} for i in (3, 1, 2)] + [{"id": 9, "VENDOR_ID": "V7"}]
    mc.fn54("V1", t36, [{"id": 5, "Vendor_ID": "V1"}, {"id": 4, "Vendor_ID": "V1"}], [], {"id": 1})
    assert [r["id"] for r in seen["t36"]] == [3, 2, 1] and [r["id"] for r in seen["t37"]] == [5, 4]     # t37 order unchanged


# ============================================================================================ B. canaries: real failures still FAIL
def _t11(i, v, **kw):
    r = {"id": i, "Vendor_ID": v, "Name": "Rose Hall", "Category": "Venue", "Validated_Data": "1", "Clicks_on_Venue": 10 * i,
         "scrape_cost_usd": 0, "Collection": [], "Flags": "", "Max_Capacity_Seated": 100, "Time_of_Submission": "3/1/2025",
         "scrape_last_attempted_at": None, "gold_chip": False, "merged_into": "", "lat": 1.5, "lng": 2.5, "Coordinates": None, "Place_ID": "",
         "Address": "1 Main St", "Website": "", "Description": "", "Contact_Information": "", "Venue_Type": "",
         "Type_of_Photography": "", "Type_of_Entertainment": "", "scrape_status": "", "scrape_last_error": "", "User_Email": ""}
    r.update({c: [] for c in mc.DERIVED11})
    r.update(flt_glance={}, flt_outdoor_ceremony=False, flt_space_count=1, mk_name_key="rosehall", mk_domain="")
    r.update(kw)
    return r


ROOM = {"id": 41, "VENDOR_ID": "V1", "space_key": "V1|ballroom", "space_slug": "ballroom", "space_label": "Ballroom", "chip_label": "Ballroom 100",
        "venue_fee": 5000, "computed_at": 1}


def world():
    """(B, A): a clean merge of V2 into V1 that verify_applied passes. The canaries below each break ONE thing."""
    B = {"S": "V1", "L": ["V2"], "rid": {"V1": 1, "V2": 2}, "t11_at": 100, "counts": {"11": 5, "10": 2},
         "tables": {"11": {"1": _t11(1, "V1"), "2": _t11(2, "V2", Time_of_Submission="4/1/2025")},
                    "10": {"11": {"id": 11, "PDF_ID": "P1", "Vendor_ID": "V1", "Show_PDF": True, "Current_Assignment": "Primary", "Year_of_Pricing": "2026"},
                           "12": {"id": 12, "PDF_ID": "P2", "Vendor_ID": "V2", "Show_PDF": True, "Current_Assignment": "Supplemental 1", "Year_of_Pricing": "2026"}},
                    "36": {"21": {"id": 21, "VENDOR_ID": "V2", "PDF_ID": "P2", "Venue_Space_Name": "Ballroom"}},
                    "1": {"31": {"id": 31, "favorited_vendors": ["V2"], "last_viewed_vendor_id": "", "last_viewed_vendor_name": "",
                                 "pricing_viewed_ctx": None, "last_active_at": 1}},
                    "62": {"41": dict(ROOM)}}}
    A = copy.deepcopy(B)
    A["t11_at"] = 200
    A["tables"]["11"]["1"]["Clicks_on_Venue"] = 30        # 10 + 20
    A["tables"]["11"]["2"].update(merged_into="V1", Validated_Data="0", Clicks_on_Venue=0)
    A["tables"]["10"]["12"]["Vendor_ID"] = "V1"
    A["tables"]["36"]["21"]["VENDOR_ID"] = "V1"
    A["tables"]["1"]["31"]["favorited_vendors"] = ["V1"]
    der = {c: A["tables"]["11"]["1"][c] for c in mc.DERIVED11}
    A["fresh"] = {v: {"t11": dict(der), "t62": [dict(ROOM)] if v == "V1" else [], "t71": [], "has_source": True, "_cap_fill": 0}
                  for v in ("V1", "V2")}
    A["fresh"]["V1"]["t11"]["_cap_fill"] = 0
    return B, A


def run(B, A):
    return mc.verify_applied(B, A, hide=(), journal=None, clicks=None, exact=())


def test_baseline_clean_merge_passes():
    B, A = world()
    assert run(B, A).f == []


def test_calamigos_replay_no_longer_fails_but_a_wrong_date_does():
    B, A = world()
    B["tables"]["11"]["1"]["Time_of_Submission"] = "6/25/2026"
    B["tables"]["11"]["2"]["Time_of_Submission"] = "February 5, 2025 at 4:44 PM"
    A["tables"]["11"]["1"]["Time_of_Submission"] = "February 5, 2025 at 4:44 PM"
    A["tables"]["11"]["2"]["Time_of_Submission"] = "February 5, 2025 at 4:44 PM"
    assert run(B, A).f == []
    A["tables"]["11"]["1"]["Time_of_Submission"] = "6/25/2026"                  # the later date was kept: a real counter failure
    assert "COUNTER" in {x[0] for x in run(B, A).f}


def test_aldworth_replay_a_room_the_rebuild_writes_is_not_stale_but_a_real_stale_room_is():
    B, A = world()
    extra = dict(ROOM, id=42, space_key="V1|manorandgrounds", space_slug="manorandgrounds", space_label="Manor And Grounds")
    A["tables"]["62"]["42"] = dict(extra)
    A["fresh"]["V1"]["t62"].append(dict(extra))                                 # the checker now predicts it (fn54 reads t36 newest-first)
    assert run(B, A).f == []
    A["tables"]["62"]["43"] = dict(ROOM, id=43, space_key="V1|ghostroom", space_slug="ghostroom", space_label="Ghost Room")
    assert [(x[0], x[3]) for x in run(B, A).f] == [("DERIVED_STALE", "(row)")]  # a room no fresh rebuild would write: still a failure


CANARIES = {
    "leftover row pointing at the retired listing": (lambda B, A: A["tables"]["36"]["21"].update(VENDOR_ID="V2"), "LEFT_BEHIND"),
    "a moved PDF is missing": (lambda B, A: A["tables"]["10"].pop("12"), "LOST_ROW"),
    "a couple's saved favourite not repointed": (lambda B, A: A["tables"]["1"]["31"].update(favorited_vendors=["V2"]), "LEFT_BEHIND"),
    "a real stale room (rebuild would not write it)": (lambda B, A: A["tables"]["62"].update({"43": dict(ROOM, id=43, space_key="V1|ghost")}), "DERIVED_STALE"),
    "a row count off (clicks not summed)": (lambda B, A: A["tables"]["11"]["1"].update(Clicks_on_Venue=10), "COUNTER"),
    "the retired listing is still visible": (lambda B, A: A["tables"]["11"]["2"].update(Validated_Data="1"), "LOSER_ROW"),
}


@pytest.mark.parametrize("name", sorted(CANARIES))
def test_planted_real_failure_still_fails(name):
    B, A = world()
    mut, rule = CANARIES[name]
    mut(B, A)
    assert rule in {x[0] for x in run(B, A).f}, (name, run(B, A).f)


def test_at_least_five_canaries():
    assert len(CANARIES) >= 5


# ============================================================================================ C. speed: timing records + replay
@pytest.mark.parametrize("fast", [False, True])
def test_after_check_gives_the_same_outcome_fast_or_not_and_records_per_look_timing(monkeypatch, fast):
    monkeypatch.setattr(mc, "drain", lambda B, quiet=60, maxs=900, poll=5, par=False, trace=None: 0)
    monkeypatch.setattr(mc, "snapshot", lambda S, L, base=None, **k: {"secs": 4.2})
    monkeypatch.setattr(mc, "get_clicks", lambda *a, **k: None)
    monkeypatch.setattr(mc, "verify_applied", lambda *a, **k: mc.Rep())
    out = mc.after_check({"S": "V1", "L": ["V2"]}, 300, fast, 20, lambda n, v: None, None, set(), set())
    assert out["ok"] is True and "looked_again" not in out
    assert out["drain"]["fast" if fast else "full"]["snapshot_s"] == 4.2


class Clock:
    def __init__(self):
        self.now = 0.0

    def time(self):
        return self.now

    def sleep(self, s):
        self.now += s


def _waits(monkeypatch, last_rewrite, quiet, poll, par):
    """Virtual seconds drain() waits when the pair's last rebuild write lands `last_rewrite` s after the start."""
    clk = Clock()
    monkeypatch.setattr(mc, "time", types.SimpleNamespace(time=clk.time, sleep=clk.sleep))
    monkeypatch.setattr(mc, "search", lambda t, q, per=250: [{"id": 1, "flt_synced_at": int(clk.now >= last_rewrite), "mk_keys_at": 0,
                                                              "computed_at": 0, "x": t}])
    tr = {}
    assert mc.drain({"S": "V1", "L": ["V2"]}, quiet=quiet, maxs=900, poll=poll, par=par, trace=tr) == 0
    return tr["waited"]


@pytest.mark.parametrize("last_rewrite", [0, 15, 40, 90])
def test_fast_first_look_waits_at_least_38_seconds_less_when_the_rebuild_is_quiet(monkeypatch, last_rewrite):
    base = _waits(monkeypatch, last_rewrite, 60, 5, False)
    fast = _waits(monkeypatch, last_rewrite, 20, 2, True)
    assert base - fast >= 38 and base >= 60 and fast >= 20          # never below the quiet window itself


def test_timing_records_and_median():
    from proposals import Store
    st = Store()
    for b, a, f in ((20, 50, 90), (22, 54, 100), (30, 60, 140)):
        merge_timing.record(st, "p", before_s=b, apply_s=a, after_s=f, fast=False)
    s = merge_timing.summary(st)
    assert s["n"] == 3 and s["median"]["apply_s"] == 54 and s["median"]["total_s"] == 176
    assert "Typical time per merge (median of 3)" in merge_timing.line(st)
    assert merge_timing.summary(st, fast=True)["n"] == 0
