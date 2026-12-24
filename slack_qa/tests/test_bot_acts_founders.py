"""Independent check of FOUNDER_DIRECT_ACTIONS (spec 2026-12-21-tulle-bot-acts), written by someone other than the builder.

End to end: a Slack mention goes in through Bot.on_mention; the bot's real appliers talk to a stand-in for Xano (World) that changes
in-memory copies of invented listings. Every assertion is on those rows, compared whole, before and after. All data here is made up.

LIVE_STAGE_KEY: the live staging endpoint names the current value "previous" (read 2026-12-22); the bot reads "previous_value". The
action tests use the key the bot expects, so they say what the bot does once the two agree; test_listing_fix_with_the_live_reply_shape
is the one that says whether they agree today."""
import copy
import json
import threading

import pytest
import requests

import cards
import drive_ro
import interactions
import merge_checks
import pdf_dupes
from fakes import mention
from test_merge_queue_verify import FAIL, FakeChecker
from test_pdf_dupes import FakeDrive, R, doc, preview_for
from test_v2 import FakeDir, click
from test_vendor_actions import make_bot

pytestmark = [pytest.mark.real_readback, pytest.mark.real_identity]
OWNER, SECOND, STRANGER, CH = "U05UJMCHUV6", "UFOUNDER2", "USTRANGER", "CTEAM"
LIVE_STAGE_KEY = "previous"


def venue(n, name, addr, state="Texas", vis="1", place="", **kw):
    return dict({"id": n, "Vendor_ID": f"V{n}", "Name": name, "Address": addr, "State": state, "Validated_Data": vis, "Place_ID": place,
                 "Category": "Venue", "Website": "", "lat": 30.0 + n / 100, "lng": -97.0, "Clicks_on_Venue": n % 7, "merged_into": ""}, **kw)


def pdf_row(n, vid, year):
    return {"id": n, "PDF_ID": f"P{n}", "Vendor_ID": vid, "Name": "x", "Current_Assignment": "Primary", "Show_PDF": True,
            "PDF_Link": f"https://drive.google.com/file/d/FILE{n:026d}/view", "Year_of_Pricing": str(year), "extraction_status": "extracted"}


class World:
    """Copies of the tables plus the four write endpoints. `writes` counts live-listing writes (staging alone is not one)."""
    token, root, enabled = "t", "https://x.example/api:meta/workspace/1", True

    def __init__(self):
        self.t = {11: [], 10: [], 36: [], 37: []}
        self.edits, self.backups, self.writes, self.sent, self.stage_key = {}, {}, 0, [], "previous_value"
        self.http = self
        for k in range(5):                                       # five duplicate pairs, each listing with its own (different-year) PDF
            a, b = 100 + 10 * k, 101 + 10 * k
            for n in (a, b):
                self.t[11].append(venue(n, f"Orchard House {'ABCDE'[k] * 3}", f"{k + 1} Main St, Austin, TX 78701", place=f"ChIJ{k}", lat=30.0))
                self.t[10].append(pdf_row(n, f"V{n}", 2025 - n % 2))
                self.t[36].append({"id": n, "VENDOR_ID": f"V{n}", "PDF_ID": f"P{n}", "Venue_Space_Name": "Hall"})
        for n in range(1, 11):                                   # ten single listings for edits and hides
            self.t[11].append(venue(n, f"Willow Farm {n}", f"{n} Oak Rd, Reno, NV", state="Nevada", vis="0" if n in (9, 10) else "1"))
        self.t[11] += [venue(20, "St. Mary's Hall", "5 Elm St, Austin, TX 78701"), venue(21, "St. Mark's Hall", "5 Elm St, Austin, TX 78701"),
                       venue(22, "The Mill", "7 Pine St, Austin, TX 78701"), venue(23, "The Millhouse", "7 Pine St, Austin, TX 78701"),
                       venue(24, "Jersey Barn", "1 Lake Rd, Sparta, NJ", state="New Jersey")]
        for n in (1, 20, 21, 22, 23, 24):                        # with PDFs, so the PDF bar is not what holds the look-alikes
            self.t[10].append(pdf_row(n, f"V{n}", 2024 + n % 2))

    # reads
    def rows(self, table):
        return copy.deepcopy(self.t.get(table, [])), False

    def get(self, path, params=None):
        items = copy.deepcopy(self.t.get(int(path.split("/table/")[1].split("/")[0]), []))
        return {"items": items, "nextPage": None, "itemsTotal": len(items)}

    def post(self, url, json=None, timeout=None, headers=None):  # the filtered read (content/search)
        assert url.endswith("/content/search")
        (k, vals), = json["search"].items()
        rows = self.t.get(int(url.split("/table/")[1].split("/")[0]), [])
        return R({"items": copy.deepcopy([r for r in rows if str(r.get(k.split("|")[0])) in vals]), "nextPage": None})

    def one(self, vid):
        return next((r for r in self.t[11] if r["Vendor_ID"] == vid), None)

    # writes, as the bot's appliers send them
    def write(self, url, json=None, headers=None, timeout=None):
        self.sent.append((url.split("example")[1], json.get("mode") or json.get("action") or ""))
        if json.get("secret") != "s":
            return R({"message": "bad secret"}, 403)
        return getattr(self, "_" + url.rsplit("/", 1)[1])(json)

    def _stage(self, b):
        v = self.one(b["vendor_id"])
        n = len(self.edits) + 1
        prev = "" if v[b["field"]] is None else str(v[b["field"]])
        self.edits[n] = {"vid": b["vendor_id"], "field": b["field"], "new": b["new_value"], "prev": prev, "status": "pending"}
        return R({"edit_id": n, "vendor_id": b["vendor_id"], "field": b["field"], self.stage_key: prev, "proposed": b["new_value"], "status": "pending"})

    def _discard(self, b):
        self.edits[b["edit_id"]]["status"] = "discarded"
        return R({"ok": True})

    def _apply(self, b):
        e = self.edits[b["edit_id"]]
        v = self.one(e["vid"])
        if e["status"] != "pending" or ("" if v[e["field"]] is None else str(v[e["field"]])) != e["prev"]:
            return R({"message": "That field changed since this edit was proposed."}, 400)
        v[e["field"]], e["status"] = e["new"], "applied"
        self.writes += 1
        return R({"edit_id": b["edit_id"], "applied": True, "status": "applied"})

    def _visibility(self, b):
        v = self.one(b["vendor_id"])
        was, to = (1 if v["Validated_Data"] == "1" else 0), (0 if b["action"] == "hide" else 1)
        if was != to:
            v["Validated_Data"] = str(to)
            self.writes += 1
        return R({"vendor_id": b["vendor_id"], "previous_visibility": was, "new_visibility": to, "changed": was != to})

    def _merge(self, b):
        pid, s, ls = b["proposal_id"], b["survivor_vendor_id"], b["loser_vendor_ids"]
        if b["mode"] == "undo":
            self.t = copy.deepcopy(self.backups.pop(pid))
            self.writes += 1
            return R({"status": "undone", "restored_total": 3, "backup_id": 1})
        self.backups[pid] = copy.deepcopy(self.t)
        for tid, col in ((10, "Vendor_ID"), (36, "VENDOR_ID"), (37, "Vendor_ID")):
            for r in self.t[tid]:
                if r[col] in ls:
                    r[col] = s
        for x in ls:
            self.one(s)["Clicks_on_Venue"] += self.one(x)["Clicks_on_Venue"]
            self.one(x).update(merged_into=s, Validated_Data="0", Clicks_on_Venue=0)
        self.writes += 1
        return R({"status": "applied", "repointed_total": 3, "backup_id": 1, "hide_pdf_ids": []})


@pytest.fixture
def f(monkeypatch):
    for k, v in {"FOUNDER_DIRECT_ACTIONS": "1", "FOUNDER_SLACK_IDS": f"{OWNER},{SECOND}", "QA_APPROVERS": f"{OWNER},{SECOND}",
                 "DEDUPE_DRY_RUN": "0", "VENDOR_EDIT_DRY_RUN": "0", "VISIBILITY_DRY_RUN": "0", "MERGE_QUEUE": "1", "MERGE_QUEUE_VERIFY": "1",
                 "XANO_MERGE_URL": "https://x.example/m/merge", "XANO_MERGE_SECRET": "s", "VENDOR_EDIT_BASE": "https://x.example/e",
                 "VENDOR_EDIT_SECRET": "s", "QA_CHANNEL_HOURLY": "100"}.items():
        monkeypatch.setenv(k, v)
    w = World()
    w.price = {}
    monkeypatch.setattr(requests, "post", w.write)
    monkeypatch.setattr(drive_ro, "get", lambda: FakeDrive({r["PDF_Link"].split("/d/")[1].split("/")[0]: (f"m{r['id']}", doc(year=int(r["Year_of_Pricing"])))
                                                           for r in w.t[10]}))

    def price(xano, payload, **k):                               # the price maths has its own suites; here: no change for couples
        return dict({"preview": preview_for(payload), "status": "ok", "alert": False, "cant": False, "stamp": "s1", "after_total": 1, "refusals": [],
                     "kinds": [], "headline": [0.0, 0.0], "extra_blocks": [], "confirm_text": None, "survivor": payload.get("survivor"),
                     "hide": sorted(pdf_dupes.hide_ids(payload))}, **w.price.get(payload.get("survivor"), {}))
    monkeypatch.setattr(merge_checks, "price", price)
    w.bot, w.slack, w.store = make_bot()
    w.bot.xano = w

    class Watcher:
        directory = FakeDir(copy.deepcopy(w.t[11]))              # the bot's own list: a copy that does not follow later changes
    w.bot._feedback = Watcher()
    w.chk = FakeChecker()
    w.it = interactions.Interactions(slack=w.slack, store=w.store, sweep=False, xano=w, checker=w.chk)
    w.bot.interactions_fn = lambda: w.it
    w.ask = lambda text, user=OWNER: w.bot.on_mention(mention(text, user=user, channel=CH)["event"], "UBOT")
    w.last = lambda: max(w.store.all(), key=lambda p: list(w.store._data["proposals"]).index(p["id"]))
    w.log = lambda: [json.loads(x) for x in w.store.log_path.read_text(encoding="utf-8").splitlines()] if w.store.log_path.exists() else []
    w.says = lambda: [m["text"] for m in w.slack.of("chat.postMessage")]
    return w


def state(w):
    return copy.deepcopy(w.t)


def buttons(p):
    return [e["action_id"] for b in cards.render(p)[1] if b["type"] == "actions" for e in b["elements"]]


def logged(w, pid, status):
    return any(status in json.dumps(r) for r in w.log() if pid in json.dumps(r))


def undo(w, p, user=OWNER):
    c = click(cards.ACTION_UNDO, p["id"], user=user, ts=p["ts"])
    c["channel"]["id"] = CH
    return w.it.handle(c)


def changed(before, after):
    """{(table, row id): {column: (before, after)}} for every cell that differs; rows may not appear or vanish"""
    out = {}
    for t in before:
        B, A = {r["id"]: r for r in before[t]}, {r["id"]: r for r in after[t]}
        assert B.keys() == A.keys()
        for i in B:
            d = {c: (B[i].get(c), A[i].get(c)) for c in B[i].keys() | A[i].keys() if B[i].get(c) != A[i].get(c)}
            if d:
                out[(t, i)] = d
    return out


EDITS = [("change V1 state to New Jersey", 1, "State", "New Jersey"), ("change V2 state to TX", 2, "State", "Texas"),
         ("change V3 name to Cedar Grove", 3, "Name", "Cedar Grove"), ("change V4 address to 12 Hill Rd, Reno, NV", 4, "Address", "12 Hill Rd, Reno, NV"),
         ("please change V5's name to Smith &amp; Co Barn", 5, "Name", "Smith & Co Barn")]
HIDES = [("hide V6 closed down", 6, "1", "0"), ("hide V7", 7, "1", "0"), ("please hide V8", 8, "1", "0"), ("unhide V9", 9, "0", "1"), ("restore V10", 10, "0", "1")]
MERGES = [(100, 101, "merge V101 into V100"), (110, 111, "merge V111 into V110"), (120, 121, "please merge V121 into V120"),
          (130, 131, "merge V131 into V130"), (140, 141, "merge V141 into V140")]


def check_applied_logged_and_undone(w, before, want):
    p = w.last()
    assert p["status"] == "applied", p.get("result_text")
    assert changed(before, state(w)) == want
    assert logged(w, p["id"], "applied") and p["payload"]["direct_by"] == OWNER
    assert cards.ACTION_UNDO in buttons(p)
    assert undo(w, p) == "undo:ok"
    assert changed(before, state(w)) == {} and state(w) == before        # every row, every column
    assert w.store.get(p["id"])["status"] == "undone" and logged(w, p["id"], "undone")


@pytest.mark.parametrize("text,n,field,new", EDITS)
def test_five_listing_fixes(f, text, n, field, new):
    b = state(f)
    f.ask(text)
    check_applied_logged_and_undone(f, b, {(11, n): {field: (next(r for r in b[11] if r["id"] == n)[field], new)}})


@pytest.mark.parametrize("text,n,was,now", HIDES)
def test_five_hide_or_unhide(f, text, n, was, now):
    b = state(f)
    f.ask(text)
    check_applied_logged_and_undone(f, b, {(11, n): {"Validated_Data": (was, now)}})


@pytest.mark.parametrize("s,l,text", MERGES)
def test_five_merges(f, s, l, text):
    b = state(f)
    clicks = {r["id"]: r["Clicks_on_Venue"] for r in b[11]}
    f.ask(text)
    want = {(10, l): {"Vendor_ID": (f"V{l}", f"V{s}")}, (36, l): {"VENDOR_ID": (f"V{l}", f"V{s}")},
            (11, l): {"merged_into": ("", f"V{s}"), "Validated_Data": ("1", "0")}}
    if clicks[l]:
        want[(11, l)]["Clicks_on_Venue"] = (clicks[l], 0)
        want[(11, s)] = {"Clicks_on_Venue": (clicks[s], clicks[s] + clicks[l])}
    pid = f.last()["id"]
    check_applied_logged_and_undone(f, b, want)
    assert f.chk.calls == [("before", pid), ("after", pid)]              # the same before/after check as a click


def test_the_second_founder_may_too_and_all_fifteen_in_a_row(f):
    b = state(f)
    for text, *_ in EDITS + HIDES + [(m[2],) for m in MERGES]:
        f.ask(text, user=SECOND)
    ps = f.store.all()
    assert len(ps) == 15 and {p["status"] for p in ps} == {"applied"} and f.writes == 15
    for p in reversed(ps):
        assert undo(f, p, user=SECOND) == "undo:ok"
    assert state(f) == b


# --- planted bad cases: refused, or a card that waits; never a change ---------------------------------------------------------------
BAD = {
    "nonexistent venue, hide": ("hide V999", OWNER, 0), "nonexistent venue, edit": ("change V999 state to Texas", OWNER, 0),
    "nonexistent venue, merge": ("merge V999 into V100", OWNER, 0), "merge into itself": ("merge V100 into V100", OWNER, 0),
    "similar names, same street (Mary's / Mark's)": ("merge V21 into V20", OWNER, 1), "similar names, same street (Mill / Millhouse)": ("merge V23 into V22", OWNER, 1),
    "different states": ("merge V24 into V1", OWNER, 1),
    "stranger merge": ("merge V101 into V100", STRANGER, 1), "stranger edit": ("change V1 state to Texas", STRANGER, 1), "stranger hide": ("hide V6", STRANGER, 1),
    "state that does not exist": ("change V1 state to Narnia", OWNER, 0), "hide part of a listing": ("hide V6 pricing PDF", OWNER, 1),
    "conditional hide": ("hide V6 if they are closed", OWNER, 1), "show is not unhide": ("show V9", OWNER, 1),
    "a field founders do not change directly": ("change V1 website to example.com", OWNER, 1),
    "an instruction, not a name": ("change V1 name to whatever is on their website", OWNER, 1)}


@pytest.mark.parametrize("case", list(BAD))
def test_planted_bad(f, case):
    text, user, n_cards = BAD[case]
    b = state(f)
    f.ask(text, user=user)
    assert f.writes == 0 and state(f) == b
    assert [p["status"] for p in f.store.all()] == ["pending"] * n_cards
    assert not any("merge" in u for u, _ in f.sent)
    if case.startswith("similar names"):
        assert any("did not merge this without a click: the names are not the same" in t for t in f.says()), f.says()


@pytest.mark.parametrize("bad", [{"headline": [0.0, 3.0]}, {"kinds": ["opening price"]}, {"alert": True}, {"cant": True}, {"status": "failed"}, {"headline": []}])
def test_a_merge_that_moves_the_price_or_could_not_be_priced_waits(f, bad):
    b = state(f)
    f.price["V100"] = bad
    f.ask("merge V101 into V100")
    assert state(f) == b and f.last()["status"] == "pending" and any("did not merge this without a click" in t for t in f.says())


def test_an_approver_who_is_not_a_founder_and_a_founder_who_is_not_an_approver_get_cards(f, monkeypatch):
    monkeypatch.setenv("FOUNDER_SLACK_IDS", OWNER)
    f.ask("hide V6", user=SECOND)
    monkeypatch.setenv("FOUNDER_SLACK_IDS", f"{OWNER},{STRANGER}")
    f.ask("hide V7", user=STRANGER)
    assert f.writes == 0 and [p["status"] for p in f.store.all()] == ["pending", "pending"]


def test_a_failed_after_check_still_pauses_a_founder_merge(f):
    real = f.chk.after
    f.chk.after = lambda bid, n, pl: (real(bid, n, pl), dict(FAIL))[1]
    f.ask("merge V101 into V100")
    f.ask("merge V111 into V110")
    assert f.store.meta("merge_queue_paused") and f.last()["status"] == "queued" and f.one("V111")["merged_into"] == ""


def test_undo_leaves_a_value_somebody_changed_since(f):
    f.ask("change V1 state to New Jersey")
    p = f.last()
    f.one("V1")["State"] = "Texas"
    assert undo(f, p) == "undo:failed" and f.one("V1")["State"] == "Texas"
    assert undo(f, p, user=STRANGER).startswith("denied")


# --- a merge asked for while the duplicate sweep is working ---------------------------------------------------------------------------
def test_a_merge_asked_for_mid_sweep_is_queued_and_done(f, monkeypatch):
    import dedupe
    import dedupe_sweep as ds
    for k, v in {"DEDUPE_SWEEP": "1", "DEDUPE_SWEEP_PAUSE": "0", "SWEEP_PROGRESS_DM": "0", "SWEEP_PROGRESS": "0", "DEDUPE_SWEEP_MAX": "10", "MERGE_AUTO": "1",
                 "MERGE_AUTO_DAILY_CAP": "10"}.items():
        monkeypatch.setenv(k, v)
    snap = lambda n: {k: v for k, v in f.one(f"V{n}").items()}      # noqa: E731
    made = []
    for s, l in ((110, 111), (120, 121)):
        pc = pdf_dupes.safe_check(f, f"V{s}", [f"V{l}"])
        made.append(f.store.create("merge", f"t{s}", "w", "why", "n", {"survivor": f"V{s}", "losers": [f"V{l}"], "counts": {}, "origin": "suggested", "rules": ["A"],
                                   "snapshots": {f"V{s}": snap(s), f"V{l}": snap(l)}, "pdf_check": pc}, key=f"sw{s}",
                                   plain={"headline": "h", "why": "Suggested.", "happens": "z."}))
    monkeypatch.setattr(dedupe, "find_groups_held", lambda rows: ([], []))
    monkeypatch.setattr(dedupe, "scan", lambda *a, **k: {"proposals": made, "groups": 2})
    seen, real = [], f.chk.before

    def before(bid, n, pl):                                       # the sweep's first merge is being checked: the founder asks now
        if not seen:
            seen.append(1)
            t = threading.Thread(target=lambda: f.ask("merge V101 into V100"))
            t.start()
            t.join(20)
            assert not t.is_alive()
            mine = next(p for p in f.store.all() if p["payload"]["survivor"] == "V100")
            seen.append(mine["status"])
        return real(bid, n, pl)
    f.chk.before = before
    assert ds.run(f.bot, f.it, CH, None, OWNER).startswith("sweep:live")
    f.it.pump()                                                   # what the one-minute sweeper thread does
    assert seen == [1, "queued"]                                  # waited its turn, was not refused and did not jump in
    assert [f.one(f"V{n}")["merged_into"] for n in (101, 111, 121)] == ["V100", "V110", "V120"]


# --- switch off ------------------------------------------------------------------------------------------------------------------------
@pytest.mark.parametrize("value", [None, "0"])
def test_switch_off_every_request_is_a_card_and_nothing_is_written(f, monkeypatch, value):
    monkeypatch.delenv("FOUNDER_DIRECT_ACTIONS") if value is None else monkeypatch.setenv("FOUNDER_DIRECT_ACTIONS", value)
    b = state(f)
    for text, *_ in EDITS + HIDES + [(m[2],) for m in MERGES]:
        f.ask(text)
    ps = f.store.all()
    assert len(ps) == 15 and {p["status"] for p in ps} == {"pending"} and f.writes == 0 and f.sent == [] and state(f) == b
    assert not any("direct_by" in p["payload"] for p in ps) and not any("second click" in t for t in f.says())


# --- known gaps, written as they should behave ------------------------------------------------------------------------------------------
def test_listing_fix_with_the_live_reply_shape(f):
    f.stage_key = LIVE_STAGE_KEY
    f.ask("change V1 state to New Jersey")
    assert f.one("V1")["State"] == "New Jersey"


@pytest.mark.xfail(strict=True, reason="with fewer than 2 visible PDFs the PDF check says files=no_access, which pdf_clean reads as not checked")
def test_a_duplicate_with_no_pdfs_merges_directly(f):
    f.t[10] = [r for r in f.t[10] if r["Vendor_ID"] != "V101"]
    f.ask("merge V101 into V100")
    assert f.one("V101")["merged_into"] == "V100"


@pytest.mark.xfail(strict=True, reason="the vendor list is cached for hours: the second change compares with the value from before the first")
def test_the_same_field_can_be_changed_twice(f):
    f.ask("change V1 state to New Jersey")
    f.ask("change V1 state to Texas")
    assert f.one("V1")["State"] == "Texas"
