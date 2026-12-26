"""Independent dry-run suite for slice B of spec 2026-12-21-tulle-bot-acts: "the queue keeps going" (MERGE_QUEUE_KEEP_GOING).

Written 2026-12-26 by a session that did NOT build the change, from CONTRACT_keep_going.md only. Every expected result below comes from
the contract, the cause note and the spec's bar, never from the new code. Everything runs on fakes and in-memory rows: no Xano row, no
Slack, no Railway, no network (a guard in this file fails any test that tries).

Sections (each test name starts with its letter)
  A  the headline bar line: one full queue run, good pairs plus one of each halting kind, no halt and no question to the owner
  B  K1 to K4 one by one, with the contract's edges
  C  unchanged safety with the switch ON (an applied merge that came out wrong still stops the queue)
  D  switch OFF: canaries that today's behaviour is intact
  E  look-alike venues never merge without a click (real dedupe.strict_identity, real merge_auto.hold)
  F  planted bad founder requests that test_bot_acts_founders.py does not already hold
  G  planted faults: deliberately wrong stand-ins, to prove the checks in this file catch them

The spec's "20 requests + 5 planted bad", and where each is covered
  5 merges by a founder, before/after row compare, log row, Undo ......... test_bot_acts_founders.py::test_five_merges
  5 listing fixes (state, city/address, name) ............................. test_bot_acts_founders.py::test_five_listing_fixes
  5 hide / unhide a venue ................................................. test_bot_acts_founders.py::test_five_hide_or_unhide
  5 PDF hides ............................................................. NOT COVERABLE: the founder PDF-hide action is not built
  bad 1  a venue that does not exist ...................................... there (hide, edit, merge with a missing duplicate);
                                                                            here: the missing one is the KEPT listing; both missing
  bad 2  a merge into itself .............................................. there ("merge V100 into V100"); here: other wordings
  bad 3  two different venues with similar names .......................... there (Mary's / Mark's, Mill / Millhouse, different states);
                                                                            here: same name on a different street (with and without
                                                                            place IDs), two locations of a brand, Hall A / Hall B,
                                                                            same place ID with different names
  bad 4  a request from a non-founder ..................................... there (merge, edit, hide; approver-not-founder);
                                                                            here: unhide, name change, look-alike merge by a stranger
  bad 5  a PDF that is the venue's only one ............................... NOT COVERABLE: the founder PDF-hide action is not built

Where the contract was silent, the test takes the reading that merges nothing; those tests carry "safest_reading" in their name.
"""
import copy
import re
from datetime import datetime

import pytest
import requests

import cards
import config
import dedupe
import interactions
import merge_auto as ma
import merge_checks
import pdf_dupes
from proposals import Store
from test_bot_acts_founders import SECOND, STRANGER, f, pdf_row, state, venue  # noqa: F401  (f is a fixture)
from test_merge_queue import Ep578, card_text, later, q  # noqa: F401  (q is a fixture)
from test_merge_queue_verify import FAIL, PASS, WARN, FakeChecker, v  # noqa: F401  (v is a fixture)
from test_pdf_dupes import live, preview_for, press  # noqa: F401  (live is a fixture)
from test_v2 import OWNER, FakeDir, RecSlack

SWITCH = "MERGE_QUEUE_KEEP_GOING"
CH = "CDEDUPE"
OK_BEFORE = {"ok": True, "text": "before"}
BEFORE_FAIL = {"ok": False, "text": "before the merge: FAIL (a row is already on the kept listing)", "fails": ["DUP | t43 | 7"]}
BEFORE_CANT = {"ok": False, "cant": True, "text": "couldn't check (ReadTimeout)"}
BEFORE_DRIFT = {"ok": False, "cant": True, "drift": [54, 21], "text": "couldn't check (live functions differ)"}
BEFORE_PAIR = {"ok": False, "cant": True, "pair": True, "text": "couldn't check (this pair can't be checked)"}
AFTER_CANT = {"ok": False, "cant": True, "text": "couldn't check (it took too long)"}
CLEAN_PDF = {"status": "ok", "n": 2, "visible": 2, "flags": [], "notes": [], "cant": 0, "files": "checked", "text": "checked", "prices": "checked"}
RETRY_DELAYS = (120, 300, 900)


# --- guards and small helpers ---------------------------------------------------------------------------------------------------------
@pytest.fixture(autouse=True)
def _no_network(monkeypatch):
    def boom(*a, **k):
        raise AssertionError("a dry-run test tried to use the network")
    monkeypatch.setattr(requests, "post", boom)
    monkeypatch.setattr(requests, "get", boom)
    monkeypatch.setattr(requests.Session, "request", boom)


@pytest.fixture
def on(monkeypatch):
    monkeypatch.setenv(SWITCH, "1")


def switch(monkeypatch, value):
    monkeypatch.delenv(SWITCH, raising=False) if value is None else monkeypatch.setenv(SWITCH, value)


class Chk(FakeChecker):
    """Checker stand-in. before_for: card id -> one answer, or a list of answers used in turn (the last one stays)."""
    def __init__(self, before_for=None, after_for=None):
        super().__init__(after_for=after_for)
        self.before_for = dict(before_for or {})

    def before(self, bid, n, payload):
        self.calls.append(("before", n))
        a = self.before_for.get(n, OK_BEFORE)
        if isinstance(a, list):
            a = a.pop(0) if len(a) > 1 else a[0]
        return dict(a)

    def count(self, which, pid):
        return self.calls.count((which, pid))


def paused(w):
    return w.store.meta("merge_queue_paused") or {}


def pause_posts(w):
    return [m for m in w.slack.of("chat.postMessage") if "Merge queue paused" in str(m)]


def finished(w):
    return [m["text"] for m in w.slack.of("chat.postMessage") if "Merge queue finished" in m["text"]]


def sent_ids(w):
    return list(w.ep.sent) if hasattr(w.ep, "sent") else [c[0] for c in w.ep.calls]


def tick(w, seconds):
    """Move this world's clock on by `seconds` (adds up over calls; uses test_merge_queue.later)."""
    w._t = getattr(w, "_t", 0) + seconds
    later(w, w._t)


def retry_in(w):
    """Seconds from this world's clock to the stored merge_queue_retry_at (None when it is not set)."""
    at = str(w.store.meta("merge_queue_retry_at") or "")
    return (datetime.fromisoformat(at) - w.it.clock()).total_seconds() if at else None


def restart(w, chk=None):
    """A new process on the same stored cards and notes; nothing held in memory."""
    w.chk2 = chk or Chk()
    return interactions.Interactions(slack=w.slack, store=w.store, apply_fns={"merge": w.ep}, sweep=False, checker=w.chk2)


# --- the checks themselves, as lists of named problems (section G proves each one bites) ---------------------------------------------------
def queue_problems(w, must_send, must_not_send, stay_open=()):
    """What is wrong with a queue run that should have kept going. [] = fine."""
    sent, out = sent_ids(w), []
    for pid in must_not_send:
        if pid in sent:
            out.append(f"SENT a pair that had to stay a card: {pid}")
    if len(sent) != len(set(sent)):
        out.append("a pair was SENT TWICE")
    if [s for s in sent if s in must_send] != list(must_send):
        out.append("the good pairs were not all sent, once each, in approval order")
    if [s for s in sent if s not in must_send and s not in must_not_send]:
        out.append("something nobody approved was SENT")
    if paused(w):
        out.append("the queue is PAUSED")
    if pause_posts(w):
        out.append("a pause note (a question to a person) was posted")
    for pid in must_send:
        if w.store.get(pid)["status"] != "applied":
            out.append(f"a good pair is not applied: {pid}")
    for pid in stay_open:
        p = w.store.get(pid)
        if p["status"] != "pending":
            out.append(f"a set-aside pair is not an open card: {pid} is {p['status']}")
        if not str(p.get("queue_note") or "").strip():
            out.append(f"a set-aside card does not say why: {pid}")
    if w.store.queue_ids():
        out.append("cards are still waiting in the queue")
    return out


def stop_problems(w, behind):
    """What is wrong after an applied merge came out wrong (or a merge half-ran): the queue must stop. [] = fine."""
    sent, out = sent_ids(w), []
    if not paused(w):
        out.append("NOT PAUSED after a merge that came out wrong")
    if any(b in sent for b in behind):
        out.append("the next merge was SENT after a merge that came out wrong")
    if any(w.store.get(b)["status"] != "queued" for b in behind):
        out.append("a card behind it lost its place in the queue")
    if finished(w):
        out.append("the queue said it finished")
    return out


def first_click_problems(w, pid, outcome):
    """A person's FIRST click on a card whose price answer has moved: the new answer is shown, nothing is merged. [] = fine."""
    out = []
    if pid in sent_ids(w):
        out.append("MERGED on a first click although the price answer had moved")
    if outcome != "price:moved":
        out.append(f"the click answered {outcome!r}, not 'price:moved'")
    if w.store.get(pid)["status"] != "pending":
        out.append(f"the card is {w.store.get(pid)['status']}, not an open card")
    return out


def auto_problems(w, pid):
    """A pair the bot must never merge on its own, after the automatic pass ran over it. [] = fine."""
    out, p = [], w.store.get(pid)
    if pid in sent_ids(w):
        out.append("SENT without a click")
    if p["status"] != "pending":
        out.append(f"the card is {p['status']}, not an open card for a person")
    if w.chk.count("before", pid) or w.chk.count("after", pid):
        out.append("the merge checks were started for it")
    if pid in w.store.queue_ids():
        out.append("it was put in the queue")
    return out


def schedule_problems(delays, fourth):
    """The contract's retry timing: 120, 300, 900 seconds, then a pause on the 4th failure. [] = fine."""
    out = []
    if len(delays) != 3:
        out.append(f"{len(delays)} waits before the pause, not 3")
    for got, want in zip(delays, RETRY_DELAYS):
        if got is None or abs(got - want) > 5:
            out.append(f"waited {got} s where the contract says {want} s")
    if fourth != "queued:paused":
        out.append(f"the 4th failure answered {fourth!r}, not a pause")
    return out


def finished_problems(lines, cards_run, merged, recheck=0):
    """The one "Merge queue finished" line: once, the right merged count, and every card that ran is counted. [] = fine."""
    if len(lines) != 1:
        return [f"{len(lines)} finished lines, not 1"]
    out, line = [], lines[0]
    if not line.startswith(f"Merge queue finished: {merged} merged"):
        out.append(f"the line does not say {merged} merged: {line}")
    if recheck and f"{recheck} need{'s' if recheck == 1 else ''} a re-check" not in line:
        out.append(f"the line does not say {recheck} need a re-check: {line}")
    if sum(int(n) for n in re.findall(r"\d+", line)) != cards_run:
        out.append(f"the counts do not add up to the {cards_run} cards that ran: {line}")
    return out


def founder_bad_problems(fw, text, user=OWNER):
    """A planted bad request to the bot: refused or left as a card, nothing applied. [] = fine."""
    before = state(fw)
    fw.ask(text, user=user)
    out = []
    if fw.writes:
        out.append(f"{fw.writes} live write(s) were made")
    if state(fw) != before:
        out.append("rows changed")
    if any(p["status"] != "pending" for p in fw.store.all()):
        out.append("a card is not waiting for a person: " + ", ".join(p["status"] for p in fw.store.all()))
    if any("merge" in u and mode == "apply" for u, mode in fw.sent):
        out.append("a merge was sent to the endpoint")
    return out


# --- a world with real gates: cards carry their two listings, a price answer and a clean PDF check ---------------------------------------
def listing(name, addr, place="", state_="Texas"):
    return {"Name": name, "Address": addr, "Place_ID": place, "State": state_, "Category": "Venue", "Validated_Data": "1"}


def same_venue(n):
    """Two rows that pass the strict rule: identical name, street and Place_ID."""
    return listing(f"Venue {n}", f"{n} Main St, Austin, TX 78701", f"ChIJ{n}"), listing(f"Venue {n}", f"{n} Main St, Austin, TX 78701", f"ChIJ{n}")


LOOKALIKES = {
    "same name, different street, no Place_ID": (
        listing("Maple Hall", "10 First St, Austin, TX 78701"), listing("Maple Hall", "99 Second Ave, Austin, TX 78701")),
    "same name, different street, different Place_IDs": (
        listing("Maple Hall", "10 First St, Austin, TX 78701", "ChIJaaa1"), listing("Maple Hall", "99 Second Ave, Austin, TX 78701", "ChIJbbb2")),
    "same name, different street, placeholder Place_ID on both": (
        listing("Maple Hall", "10 First St, Austin, TX 78701", "N/A"), listing("Maple Hall", "99 Second Ave, Austin, TX 78701", "N/A")),
    "two locations of one brand, different cities": (
        listing("Wedgewood Weddings", "1 Main St, Austin, TX 78701", "ChIJaus"), listing("Wedgewood Weddings", "1 Main St, Dallas, TX 75201", "ChIJdal")),
    "two locations of one brand, same street text, no Place_ID": (
        listing("Wedgewood Weddings", "1 Main St, Austin, TX 78701"), listing("Wedgewood Weddings", "1 Main St, Dallas, TX 75201")),
    "Hall A / Hall B at one street address": (
        listing("Rose Court Hall A", "3 Park Ave, Austin, TX 78701", "ChIJrose"), listing("Rose Court Hall B", "3 Park Ave, Austin, TX 78701", "ChIJrose")),
    "two halls, one name, different suites": (
        listing("Rose Court", "3 Park Ave Suite 100, Austin, TX 78701"), listing("Rose Court", "3 Park Ave Suite 200, Austin, TX 78701")),
    "close spelling at one address (St. Mary's / St. Mark's)": (
        listing("St. Mary's Hall", "5 Elm St, Austin, TX 78701", "ChIJelm"), listing("St. Mark's Hall", "5 Elm St, Austin, TX 78701", "ChIJelm")),
    "same Place_ID, clearly different names": (
        listing("Lakeside Pavilion", "8 Shore Dr, Austin, TX 78701", "ChIJshore"), listing("Harbor Club", "8 Shore Dr, Austin, TX 78701", "ChIJshore")),
    "one name inside the other as a joined string (Mill / Millhouse)": (
        listing("The Mill", "7 Pine St, Austin, TX 78701", "ChIJpine"), listing("The Millhouse", "7 Pine St, Austin, TX 78701", "ChIJpine")),
    "a number is the only difference (The Loft / The Loft 5)": (
        listing("The Loft", "4 Bay St, Austin, TX 78701", "ChIJbay"), listing("The Loft 5", "4 Bay St, Austin, TX 78701", "ChIJbay")),
}
CONTROLS = {
    "identical name and the same Place_ID": (
        listing("Oak Barn", "2 B Ln, Tyler, TX 75701", "ChIJoak"), listing("Oak Barn", "PO Box 9, Tyler, TX 75701", "ChIJoak")),
    "one name inside the other with only a generic word extra, same street": (
        listing("Rose Hall", "12 Vine St, Austin, TX 78701"), listing("Rose Hall Events", "12 Vine St, Austin, TX 78701")),
}


class Ep:
    """Stands in for the merge endpoint: records every card it was sent, in order. `result`: card id -> a planted bad answer."""
    def __init__(self):
        self.sent, self.result = [], {}

    def __call__(self, payload, user, pid, mode="apply", dry_run=True):
        self.sent.append(pid)
        base = {"ok": True, "dry_run": dry_run or config.merge_dry_run(), "text": "Repointed 1 rows.", "result": {}}
        return dict(base, **self.result.get(pid, {}))


def answer(payload, over=None):
    """What the planted price check answers for this card: no change for couples, unless `over` says otherwise."""
    return dict({"preview": preview_for(payload), "status": "ok", "alert": False, "cant": False, "stamp": "s1", "after_total": 1, "refusals": [],
                 "kinds": [], "headline": [], "transient": False, "extra_blocks": [], "confirm_text": None, "survivor": payload.get("survivor"),
                 "hide": sorted(pdf_dupes.hide_ids(payload))}, **(over or {}))


@pytest.fixture
def kg(live, monkeypatch):                                                 # noqa: F811
    monkeypatch.setenv("MERGE_QUEUE", "1")
    monkeypatch.setenv("MERGE_QUEUE_VERIFY", "1")
    monkeypatch.setenv("MERGE_QUIET_WINDOWS", "off")
    w = type("KG", (), {})()
    w.store, w.slack, w.ep, w.chk, w.prices, w.mp = Store(), RecSlack(), Ep(), Chk(), {}, monkeypatch
    monkeypatch.setattr(merge_checks, "price", lambda xano, payload, **k: answer(payload, w.prices.get(payload.get("survivor"))))
    w.it = interactions.Interactions(slack=w.slack, store=w.store, apply_fns={"merge": w.ep}, sweep=False, checker=w.chk,
                                     xano=type("X", (), {"token": "t", "http": None})())
    w.it._rules = lambda pl: ""               # the live-rules read has its own suites; with it out of the way only the rule under test can stop a pair

    def add(n, rows=None, origin="suggested"):
        sv, lv = f"V{n}0", f"V{n}1"
        a, b = rows or same_venue(n)
        pl = {"survivor": sv, "losers": [lv], "counts": {}, "origin": origin, "pdf_check": copy.deepcopy(CLEAN_PDF),
              "snapshots": {sv: dict(a, Vendor_ID=sv), lv: dict(b, Vendor_ID=lv)}}
        p = w.store.create("merge", f"Pair {n}", "w", "why", "n", pl, key=f"kg{n}", plain={"headline": "h", "why": "Suggested.", "happens": "z."})
        interactions.post_proposal(w.slack, w.store, CH, p)
        w.it._price(p["id"], OWNER, CH, None)
        return p["id"]
    w.add = add

    def approve(pid):
        p = w.store.get(pid)
        block = next(b["block_id"] for b in cards.render(p)[1] if b["type"] == "actions"
                     and any(e.get("action_id") == cards.ACTION_APPROVE for e in b["elements"]))
        return press(w.it, p, cards.ACTION_APPROVE, block_id=block)
    w.approve = approve

    def queue(pids):
        """A person approves each card while merges are on hold, so they all wait in the queue in this order."""
        monkeypatch.setenv("MERGE_HOLD", "test: building the queue")
        got = [approve(pid) for pid in pids]
        monkeypatch.delenv("MERGE_HOLD")
        assert got == [f"queued:{i}" for i in range(1, len(pids) + 1)], got
        assert w.ep.sent == []
    w.queue = queue
    w.sv = lambda pid: w.store.get(pid)["payload"]["survivor"]
    w.price_of = lambda pid: w.store.get(pid)["payload"]["price"]
    w.auto = lambda pids: ma.AutoMerger(w.it).run(pids, CH)
    return w


def auto_on(monkeypatch, cap=10):
    monkeypatch.setenv("MERGE_AUTO", "1")
    monkeypatch.setenv("MERGE_AUTO_DAILY_CAP", str(cap))


SMALL = {"alert": True, "kinds": ["opening price"], "headline": [4.0], "stamp": "s2", "confirm_text": "Note: the opening price moves 4%. Continue?"}
BIG = dict(SMALL, headline=[25.0])


# =====================================================================================================================================
# A. the headline bar line
# =====================================================================================================================================
def test_a_full_queue_run_merges_every_good_pair_leaves_each_bad_one_as_a_card_and_never_halts(kg, on):
    g1, k1, g2, k2, g3, k4bad, k4ok, g4 = [kg.add(n) for n in range(1, 9)]
    untouched = [kg.add(9, rows=LOOKALIKES["same name, different street, no Place_ID"]), kg.add(10, rows=LOOKALIKES["Hall A / Hall B at one street address"])]
    kg.queue([g1, k1, g2, k2, g3, k4bad, k4ok, g4])
    kg.chk.before_for = {k1: BEFORE_FAIL, k2: [BEFORE_CANT, OK_BEFORE]}      # K1 fails its check; K2 cannot be checked once, then can
    kg.prices[kg.sv(k4bad)] = BIG                                            # K4: the price couples see would now move 25%
    kg.prices[kg.sv(k4ok)] = {"stamp": "s2"}                                 # K4-ok: the answer changed, couples see no change

    assert kg.it.pump() == ["approved:applied", "skipped:before-failed", "approved:applied", "queued:retry"]
    assert not paused(kg) and kg.ep.sent == [g1, g2]
    assert kg.it.pump() == [] and kg.ep.sent == [g1, g2]                     # nothing runs before the retry time
    tick(kg, 100)
    assert kg.it.pump() == [] and kg.chk.count("before", k2) == 1
    tick(kg, 25)                                                             # 125 s on: past the first wait of 120 s, with nobody pressing anything
    assert kg.it.pump() == ["approved:applied", "approved:applied", "recheck-needed:price:moved", "approved:applied", "approved:applied"]

    assert kg.ep.sent == [g1, g2, k2, g3, k4ok, g4]
    assert queue_problems(kg, must_send=[g1, g2, k2, g3, k4ok, g4], must_not_send=[k1, k4bad], stay_open=[k1, k4bad]) == []
    assert "Needs a re-check" in kg.store.get(k4bad)["queue_note"]
    assert k1 in kg.chk.released
    assert finished_problems(finished(kg), cards_run=8, merged=6, recheck=1) == []
    assert kg.it.pump() == [] and len(finished(kg)) == 1                     # said once
    for pid in untouched:                                                    # cards nobody approved were never part of it
        assert kg.store.get(pid)["status"] == "pending" and pid not in kg.ep.sent and not kg.chk.count("before", pid)
    assert kg.it.handle({"type": "block_actions", "team": {"id": "T05U8AWH14Z"}, "user": {"id": OWNER}, "channel": {"id": CH}, "message": {"ts": "9.9"},
                         "actions": [{"action_id": cards.ACTION_QUEUE_RESUME, "value": "queue"}]}) == "noop:not-paused"      # no Resume was ever needed


# =====================================================================================================================================
# B. the switch itself
# =====================================================================================================================================
def test_b_switch_is_off_unless_set(monkeypatch):
    monkeypatch.delenv(SWITCH, raising=False)
    assert config.merge_queue_keep_going() is False
    for value, want in (("1", True), ("0", False), ("", False), ("maybe", False)):
        monkeypatch.setenv(SWITCH, value)
        assert config.merge_queue_keep_going() is want, value


# --- K1: a pair fails its BEFORE check ---------------------------------------------------------------------------------------------------
def test_b_k1_a_failed_before_check_sets_that_pair_aside_and_the_rest_run_in_the_same_pump(v, on):
    bad, good1, good2 = v.cards[0], v.cards[1], v.cards[2]
    v.chk = v.it._checker = Chk({bad["id"]: BEFORE_FAIL})
    for p in (bad, good1, good2):
        v.approve(p)
    v.finish()
    assert v.it.pump() == ["skipped:before-failed", "approved:applied", "approved:applied"]
    assert queue_problems(v, must_send=[good1["id"], good2["id"]], must_not_send=[bad["id"]], stay_open=[bad["id"]]) == []
    assert bad["id"] in v.chk.released                                       # the checker lets go of it
    assert "Approve and apply" in card_text(v.it, v.get(bad))                # an ordinary open card again
    assert finished_problems(finished(v), cards_run=3, merged=2) == []
    assert v.resume() == "noop:not-paused"


def test_b_k1_two_failing_pairs_in_a_row_and_one_at_the_end_never_pause(v, on):
    bad1, bad2, good, bad3 = v.cards[:4]
    v.chk = v.it._checker = Chk({p["id"]: BEFORE_FAIL for p in (bad1, bad2, bad3)})
    for p in (bad1, bad2, good, bad3):
        v.approve(p)
    v.finish()
    assert v.it.pump() == ["skipped:before-failed", "skipped:before-failed", "approved:applied", "skipped:before-failed"]
    assert queue_problems(v, must_send=[good["id"]], must_not_send=[p["id"] for p in (bad1, bad2, bad3)], stay_open=[p["id"] for p in (bad1, bad2, bad3)]) == []
    assert finished_problems(finished(v), cards_run=4, merged=1) == []


def test_b_k1_approving_the_set_aside_pair_again_checks_it_again_and_never_loops_or_pauses(v, on):
    bad, good = v.cards[0], v.cards[1]
    v.chk = v.it._checker = Chk({bad["id"]: BEFORE_FAIL})
    v.approve(bad)
    v.finish()
    v.it.pump()
    assert v.get(bad)["status"] == "pending" and not paused(v)
    v.approve(v.get(bad))                                                    # a person presses Approve again; it still fails its check
    v.approve(good)
    v.it.pump()
    assert v.chk.count("before", bad["id"]) == 2                              # asked again, not waved through
    assert queue_problems(v, must_send=[good["id"]], must_not_send=[bad["id"]], stay_open=[bad["id"]]) == []


def test_b_k1_an_automatic_merge_that_fails_its_before_check_stays_a_card_and_the_next_one_runs(kg, on, monkeypatch):
    auto_on(monkeypatch)
    bad, good = kg.add(1), kg.add(2)
    kg.chk.before_for = {bad: BEFORE_FAIL}
    kg.auto([bad, good])
    assert queue_problems(kg, must_send=[good], must_not_send=[bad], stay_open=[bad]) == []
    assert kg.chk.count("before", bad) == 1 and kg.chk.count("after", bad) == 0


# --- K2: the BEFORE check cannot run -------------------------------------------------------------------------------------------------------
def test_b_k2_three_waits_of_120_300_900_seconds_nothing_runs_early_and_the_4th_failure_pauses(v, on):
    slow, good = v.cards[0], v.cards[1]
    v.chk = v.it._checker = Chk({slow["id"]: BEFORE_CANT})
    v.approve(slow)
    v.approve(good)
    v.finish()
    waits = []
    for n, delay in enumerate(RETRY_DELAYS, 1):
        assert v.it.pump() == ["queued:retry"], f"try {n}"
        waits.append(retry_in(v))
        assert not paused(v) and not pause_posts(v), f"try {n} paused the queue"
        assert v.store.queue_ids() == [slow["id"], good["id"]] and v.get(slow)["status"] == "queued"      # first in the queue, still approved
        assert v.chk.count("before", slow["id"]) == n and v.ep.calls == []
        assert v.it.pump() == []                                             # at once: nothing
        tick(v, delay - 20)
        assert v.it.pump() == [] and v.chk.count("before", slow["id"]) == n, f"ran before the {delay} s wait was over"
        tick(v, 25)                                                          # 5 s past the wait
    fourth = v.it.pump()
    assert schedule_problems(waits, fourth[0] if fourth else None) == []
    assert fourth == ["queued:paused"] and paused(v).get("card") == slow["id"]
    assert pause_posts(v) and cards.ACTION_QUEUE_RESUME in str(pause_posts(v)[-1])      # today's pause: it has the Resume button
    assert v.ep.calls == [] and v.store.queue_ids() == [slow["id"], good["id"]]
    assert v.chk.count("before", good["id"]) == 0                             # the pair behind it was never started
    tick(v, 5000)
    assert v.it.pump() == [] and v.ep.calls == []                             # paused means paused: only a person restarts it
    v.chk.before_for.clear()
    assert v.resume() == "queue:resumed"
    assert [c[0] for c in v.ep.calls] == [slow["id"], good["id"]]


def test_b_k2_when_the_check_can_run_again_the_queue_carries_on_by_itself(v, on):
    slow, good = v.cards[0], v.cards[1]
    v.chk = v.it._checker = Chk({slow["id"]: [BEFORE_CANT, OK_BEFORE]})
    v.approve(slow)
    v.approve(good)
    v.finish()
    assert v.it.pump() == ["queued:retry"] and v.ep.calls == []
    tick(v, 125)
    assert v.it.pump() == ["approved:applied", "approved:applied"]           # nobody pressed Resume
    assert queue_problems(v, must_send=[slow["id"], good["id"]], must_not_send=[]) == []
    assert finished_problems(finished(v), cards_run=2, merged=2) == []


def test_b_k2_a_before_check_that_runs_and_passes_resets_the_count(v, on):
    one, two = v.cards[0], v.cards[1]
    v.chk = v.it._checker = Chk({one["id"]: [BEFORE_CANT, BEFORE_CANT, OK_BEFORE], two["id"]: [BEFORE_CANT, OK_BEFORE]})
    v.approve(one)
    v.approve(two)
    v.finish()
    assert v.it.pump() == ["queued:retry"] and abs(retry_in(v) - 120) <= 5
    tick(v, 125)
    assert v.it.pump() == ["queued:retry"] and abs(retry_in(v) - 300) <= 5
    tick(v, 305)
    assert v.it.pump() == ["approved:applied", "queued:retry"]               # card one passes and merges; card two cannot be checked
    assert abs(retry_in(v) - 120) <= 5, "the count was not reset by a check that ran: the next card started at the 2nd or 3rd wait"
    tick(v, 125)
    assert v.it.pump() == ["approved:applied"] and not paused(v)


def test_b_k2_a_before_check_that_runs_and_fails_also_resets_the_count(v, on):
    one, two = v.cards[0], v.cards[1]
    v.chk = v.it._checker = Chk({one["id"]: [BEFORE_CANT, BEFORE_CANT, BEFORE_FAIL], two["id"]: [BEFORE_CANT, OK_BEFORE]})
    v.approve(one)
    v.approve(two)
    v.finish()
    assert v.it.pump() == ["queued:retry"]
    tick(v, 125)
    assert v.it.pump() == ["queued:retry"]
    tick(v, 305)
    assert v.it.pump() == ["skipped:before-failed", "queued:retry"]
    assert abs(retry_in(v) - 120) <= 5
    tick(v, 125)
    assert v.it.pump() == ["approved:applied"]
    assert queue_problems(v, must_send=[two["id"]], must_not_send=[one["id"]], stay_open=[one["id"]]) == []


def test_b_k2_an_approval_made_during_the_wait_queues_behind_and_is_not_sent_early(v, on):
    slow, late = v.cards[0], v.cards[1]
    v.chk = v.it._checker = Chk({slow["id"]: [BEFORE_CANT, OK_BEFORE]})
    v.approve(slow)
    v.finish()
    assert v.it.pump() == ["queued:retry"]
    assert v.approve(late).startswith("queued") and v.ep.calls == []          # it waits its turn behind the retrying card
    assert v.store.queue_ids() == [slow["id"], late["id"]]
    tick(v, 125)
    assert v.it.pump() == ["approved:applied", "approved:applied"]
    assert [c[0] for c in v.ep.calls] == [slow["id"], late["id"]]


def test_b_k2_drift_still_pauses_with_no_resume_button_and_is_never_retried(v, on):
    c, behind = v.cards[0], v.cards[1]
    v.chk = v.it._checker = Chk({c["id"]: BEFORE_DRIFT})
    v.approve(c)
    v.approve(behind)
    v.finish()
    assert v.it.pump() == ["queued:paused"]
    assert paused(v).get("kind") == "drift" and v.ep.calls == []
    assert pause_posts(v) and cards.ACTION_QUEUE_RESUME not in str(pause_posts(v)[-1])
    assert v.store.queue_ids() == [c["id"], behind["id"]]
    tick(v, 5000)
    assert v.it.pump() == [] and v.ep.calls == [] and v.chk.count("before", c["id"]) == 1


def test_b_k2_a_pair_the_checker_cannot_check_at_all_is_set_aside_as_today(v, on):
    odd, good = v.cards[0], v.cards[1]
    v.chk = v.it._checker = Chk({odd["id"]: BEFORE_PAIR})
    v.approve(odd)
    v.approve(good)
    v.finish()
    assert v.it.pump() == ["skipped:cant-pair", "approved:applied"]
    assert queue_problems(v, must_send=[good["id"]], must_not_send=[odd["id"]], stay_open=[odd["id"]]) == []


# --- K3: the bot restarts during a check ---------------------------------------------------------------------------------------------------
@pytest.mark.parametrize("with_note", [False, True])
def test_b_k3_restart_in_the_before_check_keeps_the_approval_does_not_pause_and_the_next_pump_runs_it(v, on, with_note):
    c, nxt = v.cards[0], v.cards[1]
    v.approve(c)
    v.approve(nxt)
    v.finish()
    v.store.dequeue(c["id"], checking=True)                                 # the pump took it for its pre-check, then the process died
    if with_note:
        v.store.set_meta("merge_queue_verifying", {"card": c["id"], "at": "x"})      # the stored "checking" note is there too; nothing was sent
    it2 = restart(v)
    it2.sweep()
    got = v.store.get(c["id"])
    assert got["status"] == "queued" and "checking" not in got
    assert v.store.queue_ids() == [c["id"], nxt["id"]]                      # first again, approval kept
    assert not paused(v) and not pause_posts(v)
    assert not v.store.meta("merge_queue_verifying")
    assert v.ep.calls == []                                                 # start-up itself sends nothing
    assert it2.pump() == ["approved:applied", "approved:applied"]
    assert [x[0] for x in v.ep.calls] == [c["id"], nxt["id"]]
    assert v.chk2.calls == [("before", c["id"]), ("after", c["id"]), ("before", nxt["id"]), ("after", nxt["id"])]      # checked like any merge


def _cut_off_in_the_after_check(v):
    """Card 0 was sent and applied; the process died while its after-check ran. Card 1 waits behind it."""
    c, nxt = v.cards[0], v.cards[1]
    v.approve(nxt)
    v.finish()
    v.store.dequeue(nxt["id"])
    v.store.transition(c["id"], {"pending"}, "applying", OWNER)
    v.store.transition(c["id"], {"applying"}, "applied", OWNER, result_text="Repointed 1 rows.")
    v.store.enqueue(nxt["id"], {"pending"}, OWNER, {"channel": CH})
    v.store.set_meta("merge_queue_verifying", {"card": c["id"], "at": "2026-12-26T10:00:00+00:00"})
    assert v.store.queue_ids() == [nxt["id"]] and v.ep.calls == []
    return c, nxt


def test_b_k3_restart_in_the_after_check_runs_the_check_again_and_carries_on_when_it_passes(v, on):
    c, nxt = _cut_off_in_the_after_check(v)
    it2 = restart(v, Chk())
    it2.sweep()
    assert v.chk2.count("after", c["id"]) == 1, "no pause, but the applied merge was never checked again"
    assert v.chk2.count("before", c["id"]) == 0 and v.ep.calls == []        # the merge itself is never sent a second time
    assert not paused(v) and not pause_posts(v) and not v.store.meta("merge_queue_verifying")
    assert "Not checked" not in card_text(it2, v.store.get(c["id"]))
    assert v.store.get(c["id"])["status"] == "applied"
    assert it2.pump() == ["approved:applied"] and [x[0] for x in v.ep.calls] == [nxt["id"]]


class Boom(Chk):
    def after(self, bid, n, payload):
        self.calls.append(("after", n))
        raise RuntimeError("checker died")


@pytest.mark.parametrize("name,chk", [
    ("fails", lambda c: Chk(after_for={c: FAIL})), ("warns", lambda c: Chk(after_for={c: WARN})),
    ("cannot run", lambda c: Chk(after_for={c: AFTER_CANT})), ("breaks", lambda c: Boom()),
    ("answers nothing", lambda c: Chk(after_for={c: {}}))])
def test_b_k3_restart_in_the_after_check_still_pauses_when_the_second_check_is_not_a_clean_pass(v, on, name, chk):
    c, nxt = _cut_off_in_the_after_check(v)
    it2 = restart(v, chk(c["id"]))
    it2.sweep()
    assert stop_problems(v, behind=[nxt["id"]]) == [], name
    assert "Not checked" in card_text(it2, v.store.get(c["id"]))
    assert it2.pump() == [] and v.ep.calls == []
    assert v.store.get(c["id"])["status"] == "applied"                      # nothing is undone or re-sent on its own


# --- K4: the price answer at the card's turn differs from the stored one -------------------------------------------------------------------
STRICT, LOOSE = "strict", "look-alike"
# (what it is, the pair, the new answer at the card's turn, does it merge?)   Straight from the contract's three branches.
K4_TABLE = [
    ("moved, couples see no change, strict pair", STRICT, {"stamp": "s2"}, True),
    ("moved, couples see no change, a look-alike pair a person approved", LOOSE, {"stamp": "s2"}, True),
    ("headline moves 4%, strict pair", STRICT, SMALL, True),
    ("headline moves -9.99%, strict pair", STRICT, dict(SMALL, headline=[-9.99]), True),
    ("two headlines, both small, strict pair", STRICT, dict(SMALL, headline=[1.5, -3.0]), True),
    ("headline moves 4%, NOT a strict pair", LOOSE, SMALL, False),
    ("headline moves exactly 10%", STRICT, dict(SMALL, headline=[10.0]), False),
    ("headline moves -10%", STRICT, dict(SMALL, headline=[-10.0]), False),
    ("headline moves 25%", STRICT, BIG, False),
    ("two headlines, one over the limit", STRICT, dict(SMALL, headline=[2.0, 14.0]), False),
    ("alert with no headline numbers", STRICT, dict(SMALL, headline=[]), False),
    ("alert whose headline is unknown", STRICT, dict(SMALL, headline=[None]), False),
    ("alert that does not say what kind it is", STRICT, {"alert": True, "stamp": "s2", "kinds": None, "headline": None}, False),
    ("small headline plus another kind of change", STRICT, dict(SMALL, kinds=["opening price", "room"]), False),
    ("a price that appears or disappears", STRICT, dict(SMALL, kinds=["price shown or not"], headline=[1.0]), False),
    ("a hand-reviewed rule would stop applying", STRICT, dict(SMALL, kinds=["opening price", "hand-reviewed rule"]), False),
    ("can't compute (the check failed)", STRICT, {"status": "failed", "alert": True, "cant": True, "stamp": "failed", "after_total": None}, False),
    ("can't compute (alert, status ok)", STRICT, dict(SMALL, cant=True, kinds=["can't compute"]), False),
    ("a read failed (transient), alert", STRICT, dict(SMALL, transient=True), False),
    ("Xano would refuse it, no alert", STRICT, {"stamp": "s2", "refusals": ["florists with 2 priced quotes after the merge are not merged yet"]}, False),
    ("Xano would refuse it, small alert", STRICT, dict(SMALL, refusals=["florists with 2 priced quotes after the merge are not merged yet"]), False),
]
# The contract's "no alert and no refusals" does not say what happens when such an answer is also unfinished or not computable.
K4_SAFEST = [
    ("no alert, but can't compute", STRICT, {"stamp": "s2", "cant": True}),
    ("no alert, but the check failed", STRICT, {"stamp": "s2", "status": "failed"}),
    ("no alert, but a read failed (transient)", STRICT, {"stamp": "s2", "transient": True}),
]


def k4_rows(kind):
    return same_venue(1) if kind == STRICT else LOOKALIKES["same name, different street, no Place_ID"]


def contract_rule(new, rows):
    """K4 as the contract words it, on the real strict rule and the real automatic-merge price rule."""
    full = answer({"survivor": "V10", "losers": ["V11"]}, new)
    if not full.get("alert") and not full.get("refusals"):
        return True
    return bool(full.get("alert")) and not dedupe.strict_identity(list(rows)) \
        and not ma.price_ok("price:alert", {"payload": {"price": full}})


def table_problems(rule):
    """Which rows of K4_TABLE a given rule gets wrong. [] = the rule agrees with every row."""
    return [what for what, kind, new, merges in K4_TABLE if bool(rule(new, k4_rows(kind))) is not merges]


def _k4_run(kg, kind, new):
    """One card whose price answer moves between the click and its turn, and one ordinary card behind it."""
    card, behind = kg.add(1, rows=k4_rows(kind), origin="named" if kind == LOOSE else "suggested"), kg.add(2)
    kg.queue([card, behind])
    kg.prices[kg.sv(card)] = new
    return card, behind, kg.it.pump()


def test_b_k4_the_table_is_the_contract():
    assert table_problems(contract_rule) == []


@pytest.mark.parametrize("what,kind,new", [(w, k, n) for w, k, n, merges in K4_TABLE if merges], ids=[w for w, k, n, m in K4_TABLE if m])
def test_b_k4_at_its_turn_a_moved_answer_that_is_acceptable_merges(kg, on, what, kind, new):
    card, behind, out = _k4_run(kg, kind, new)
    assert out == ["approved:applied", "approved:applied"]
    assert queue_problems(kg, must_send=[card, behind], must_not_send=[]) == []
    assert kg.price_of(card)["stamp"] == new["stamp"]                        # the new answer is the one on the card
    assert kg.chk.calls[:2] == [("before", card), ("after", card)]           # still checked before and after
    assert finished_problems(finished(kg), cards_run=2, merged=2) == []


@pytest.mark.parametrize("what,kind,new", [(w, k, n) for w, k, n, merges in K4_TABLE if not merges], ids=[w for w, k, n, m in K4_TABLE if not m])
def test_b_k4_at_its_turn_a_moved_answer_that_is_not_acceptable_stays_a_card_and_the_queue_carries_on(kg, on, what, kind, new):
    card, behind, out = _k4_run(kg, kind, new)
    assert out == ["recheck-needed:price:moved", "approved:applied"]
    assert queue_problems(kg, must_send=[behind], must_not_send=[card], stay_open=[card]) == []
    assert "Needs a re-check" in kg.store.get(card)["queue_note"]
    assert kg.price_of(card)["stamp"] == new["stamp"]                        # stored either way
    assert kg.chk.count("before", card) == 0                                 # it never got as far as the merge checks
    assert finished_problems(finished(kg), cards_run=2, merged=1, recheck=1) == []


@pytest.mark.parametrize("what,kind,new", K4_SAFEST, ids=[w for w, k, n in K4_SAFEST])
def test_b_k4_safest_reading_an_answer_with_no_alert_that_is_not_a_finished_computed_one_stays_a_card(kg, on, what, kind, new):
    card, behind, out = _k4_run(kg, kind, new)
    assert card not in kg.ep.sent, "merged on a price answer that was never properly computed"
    assert out == ["recheck-needed:price:moved", "approved:applied"]


def test_b_k4_the_limit_is_the_automatic_merge_limit(kg, on, monkeypatch):
    monkeypatch.setenv("MERGE_AUTO_MAX_PRICE_PCT", "5")
    over, under = kg.add(1), kg.add(2)
    kg.queue([over, under])
    kg.prices[kg.sv(over)] = dict(SMALL, headline=[7.0])
    kg.prices[kg.sv(under)] = dict(SMALL, headline=[4.0])
    assert kg.it.pump() == ["recheck-needed:price:moved", "approved:applied"]
    assert kg.ep.sent == [under]


def test_b_k4_a_card_approved_on_a_cant_compute_answer_merges_once_the_price_computes_with_no_change(kg, on):
    """The 2026-12-22 case: the stored answers were "can't compute" from the days the price check was broken."""
    card = kg.add(1)
    kg.prices[kg.sv(card)] = {"alert": True, "cant": True, "stamp": "c1", "after_total": None, "confirm_text": "Couldn't compute. Merge anyway?"}
    kg.it._price(card, OWNER, CH, None)
    kg.queue([card])                                                         # a person saw "can't compute" and approved it
    kg.prices[kg.sv(card)] = {"stamp": "s2"}                                 # the check works again: couples see no change
    assert kg.it.pump() == ["approved:applied"] and kg.ep.sent == [card]


@pytest.mark.parametrize("new", [{"stamp": "s2"}, SMALL, BIG], ids=["no change for couples", "small headline change", "big headline change"])
def test_b_k4_a_persons_first_click_on_a_moved_price_still_shows_the_new_answer_and_merges_nothing(kg, on, new):
    card = kg.add(1)
    kg.prices[kg.sv(card)] = new
    out = kg.approve(card)
    assert first_click_problems(kg, card, out) == []
    assert kg.price_of(card)["stamp"] == "s2" and kg.store.queue_ids() == []
    kg.approve(card)                                                         # seen, pressed again, unchanged: goes ahead
    assert kg.store.get(card)["status"] == "applied" and kg.ep.sent == [card]


# =====================================================================================================================================
# C. unchanged safety with the switch ON
# =====================================================================================================================================
@pytest.mark.parametrize("name,after", [("fails", FAIL), ("warns", WARN), ("cannot run", AFTER_CANT)])
def test_c_an_applied_merge_whose_after_check_is_not_a_clean_pass_still_pauses_and_the_next_is_not_sent(v, on, name, after):
    first, second, third = v.cards[:3]
    v.chk = v.it._checker = Chk(after_for={first["id"]: after})
    for p in (first, second, third):
        v.approve(p)
    v.finish()
    assert v.it.pump() == ["approved:applied:unverified"]
    assert stop_problems(v, behind=[second["id"], third["id"]]) == []
    assert [c[0] for c in v.ep.calls] == [first["id"]]
    assert cards.ACTION_QUEUE_RESUME in str(pause_posts(v)[-1])
    tick(v, 5000)
    assert v.it.pump() == [] and len(v.ep.calls) == 1                         # no retry timer wakes a paused queue


class BadEp(Ep578):
    def __init__(self, bad):
        super().__init__()
        self.bad = bad

    def __call__(self, payload, user, pid, mode="apply", dry_run=True):
        if pid in self.bad:
            self.calls.append((pid, mode, False))
            return dict({"ok": False, "dry_run": False, "text": "Stopped half-way.", "result": {}}, **self.bad[pid])
        return super().__call__(payload, user, pid, mode=mode, dry_run=dry_run)


@pytest.mark.parametrize("to,answer_", [("partial", {"partial": True}), ("unknown", {"unknown": True}), ("failed", {})])
def test_c_a_partial_unknown_or_failed_merge_still_pauses_and_the_next_is_not_sent(v, on, to, answer_):
    first, second = v.cards[:2]
    v.ep = BadEp({first["id"]: answer_})
    v.it.apply_fns = {"merge": v.ep}
    v.chk = v.it._checker = Chk()
    v.approve(first)
    v.approve(second)
    v.finish()
    assert v.it.pump() == [f"approved:{to}"]
    assert stop_problems(v, behind=[second["id"]]) == []
    assert v.get(first)["status"] == to and [c[0] for c in v.ep.calls] == [first["id"]]


def test_c_an_automatic_merge_whose_after_check_fails_still_pauses_and_the_next_pair_is_not_sent(kg, on, monkeypatch):
    auto_on(monkeypatch)
    ids = [kg.add(n) for n in (1, 2, 3)]
    kg.chk.after_for[ids[0]] = FAIL
    kg.auto(ids)
    assert kg.ep.sent == [ids[0]] and paused(kg)
    assert all(kg.store.get(i)["status"] == "pending" for i in ids[1:])


def test_c_keep_going_does_not_wake_the_queue_through_a_hold_or_a_quiet_window(kg, on, monkeypatch):
    card = kg.add(1)
    monkeypatch.setenv("MERGE_HOLD", "PDF batch running")
    assert kg.approve(card) == "queued:1"
    tick(kg, 5000)
    assert kg.it.pump() == [] and kg.ep.sent == []
    monkeypatch.delenv("MERGE_HOLD")
    assert kg.it.pump() == ["approved:applied"]


def test_c_keep_going_alone_never_merges_an_open_card_nobody_approved(kg, on):
    """MERGE_AUTO is off: with only the new switch on, open cards stay open however clean they are."""
    ids = [kg.add(n) for n in (1, 2)]
    assert kg.auto(ids) == "auto:off"
    tick(kg, 5000)
    assert kg.it.pump() == [] and kg.ep.sent == [] and kg.chk.calls == []
    assert all(kg.store.get(i)["status"] == "pending" for i in ids)


# =====================================================================================================================================
# D. switch OFF: today's behaviour is intact (these pass on unchanged main)
# =====================================================================================================================================
OFF = pytest.mark.parametrize("value", [None, "0"], ids=["unset", "0"])


@OFF
def test_d_off_a_failed_before_check_pauses_and_loops(v, monkeypatch, value):
    switch(monkeypatch, value)
    bad, good = v.cards[0], v.cards[1]
    v.chk = v.it._checker = Chk({bad["id"]: BEFORE_FAIL})
    v.approve(bad)
    v.approve(good)
    v.finish()
    assert v.it.pump() == ["queued:paused"] and paused(v).get("card") == bad["id"]
    assert v.store.queue_ids() == [bad["id"], good["id"]] and v.ep.calls == []
    assert v.resume() == "queue:resumed" and paused(v).get("card") == bad["id"] and v.ep.calls == []      # the same pair, the same pause


@OFF
def test_d_off_a_check_that_cannot_run_pauses_and_nothing_retries_by_itself(v, monkeypatch, value):
    switch(monkeypatch, value)
    slow, good = v.cards[0], v.cards[1]
    v.chk = v.it._checker = Chk({slow["id"]: [BEFORE_CANT, OK_BEFORE]})
    v.approve(slow)
    v.approve(good)
    v.finish()
    assert v.it.pump() == ["queued:paused"] and v.ep.calls == []
    tick(v, 5000)
    assert v.it.pump() == [] and v.ep.calls == [] and v.chk.count("before", slow["id"]) == 1
    assert v.resume() == "queue:resumed" and [c[0] for c in v.ep.calls] == [slow["id"], good["id"]]


@OFF
def test_d_off_a_restart_in_the_before_check_pauses(v, monkeypatch, value):
    switch(monkeypatch, value)
    c, nxt = v.cards[0], v.cards[1]
    v.approve(c)
    v.approve(nxt)
    v.finish()
    v.store.dequeue(c["id"], checking=True)
    it2 = restart(v)
    it2.sweep()
    assert paused(v) and v.store.queue_ids() == [c["id"], nxt["id"]]
    assert it2.pump() == [] and v.ep.calls == []


@OFF
def test_d_off_a_restart_in_the_after_check_pauses_without_asking_the_checker_again(v, monkeypatch, value):
    switch(monkeypatch, value)
    c, nxt = _cut_off_in_the_after_check(v)
    it2 = restart(v, Chk())                                                 # this checker would say PASS if it were asked
    it2.sweep()
    assert paused(v) and "Not checked" in card_text(it2, v.store.get(c["id"]))
    assert v.chk2.calls == [] and it2.pump() == [] and v.ep.calls == []


@OFF
@pytest.mark.parametrize("new", [{"stamp": "s2"}, SMALL], ids=["no change for couples", "small headline change"])
def test_d_off_a_moved_price_answer_at_its_turn_bounces_however_small(kg, monkeypatch, value, new):
    switch(monkeypatch, value)
    card, behind, out = _k4_run(kg, STRICT, new)
    assert out == ["recheck-needed:price:moved", "approved:applied"]
    assert kg.ep.sent == [behind] and kg.store.get(card)["status"] == "pending"
    assert finished(kg) == ["Merge queue finished: 1 merged, 1 needs a re-check."]


# =====================================================================================================================================
# E. look-alike venues never merge without a click
# =====================================================================================================================================
def hold_card(rows, origin="suggested"):
    a, b = rows
    return {"kind": "merge", "status": "pending", "payload": {
        "origin": origin, "snapshots": {"V1": dict(a, Vendor_ID="V1"), "V2": dict(b, Vendor_ID="V2")}, "pdf_check": copy.deepcopy(CLEAN_PDF),
        "price": {"status": "ok", "alert": False}}}


@pytest.mark.parametrize("case", list(LOOKALIKES))
def test_e_the_strict_rule_refuses_each_lookalike_and_hold_keeps_it_a_card(case):
    rows = LOOKALIKES[case]
    assert dedupe.strict_identity(list(rows)), "the strict rule passed two different venues"
    assert dedupe.strict_identity(list(reversed(rows))), "the strict rule passed them the other way round"
    assert ma.hold("price:ok", hold_card(rows)), "nothing holds this pair back from an automatic merge"


@pytest.mark.parametrize("case", list(CONTROLS))
def test_e_a_pair_someone_named_is_held_even_when_it_is_otherwise_perfect(case):
    rows = CONTROLS[case]
    assert dedupe.strict_identity(list(rows)) == ""                          # the same venue by the strict rule...
    for origin in ("named", "", None, "list"):
        assert ma.hold("price:ok", hold_card(rows, origin=origin)), f"origin {origin!r} was allowed to merge without a click"


@pytest.mark.parametrize("case", list(CONTROLS))
def test_e_positive_controls_the_same_venue_does_pass(case):
    rows = CONTROLS[case]
    assert dedupe.strict_identity(list(rows)) == "" and ma.hold("price:ok", hold_card(rows)) == ""


def test_e_a_pair_with_a_missing_record_or_three_rows_where_one_differs_is_held():
    a, b = CONTROLS["identical name and the same Place_ID"]
    assert dedupe.strict_identity([a]) and dedupe.strict_identity([a, None]) and dedupe.strict_identity([])
    odd = LOOKALIKES["same Place_ID, clearly different names"][1]
    assert dedupe.strict_identity([a, b, odd]), "a group of three merged although one of them is a different venue"


@pytest.mark.parametrize("keep_going", [None, "1"], ids=["switch off", "switch on"])
@pytest.mark.parametrize("case", list(LOOKALIKES))
def test_e_the_automatic_path_sends_nothing_for_a_lookalike_and_does_send_the_control_next_to_it(kg, monkeypatch, case, keep_going):
    switch(monkeypatch, keep_going)
    auto_on(monkeypatch)
    look = kg.add(1, rows=LOOKALIKES[case])
    control = kg.add(2, rows=CONTROLS["identical name and the same Place_ID"])
    kg.auto([look, control])
    assert auto_problems(kg, look) == []
    assert kg.ep.sent == [control] and kg.store.get(control)["status"] == "applied"      # the path was live: it merged the real duplicate
    acts = [e["action_id"] for b in cards.render(kg.store.get(look))[1] if b["type"] == "actions" for e in b["elements"]]
    assert cards.ACTION_APPROVE in acts and cards.ACTION_REJECT in acts      # still a card with approve and reject


@pytest.mark.parametrize("keep_going", [None, "1"], ids=["switch off", "switch on"])
@pytest.mark.parametrize("case", list(CONTROLS))
def test_e_the_automatic_path_sends_nothing_for_a_named_pair(kg, monkeypatch, case, keep_going):
    switch(monkeypatch, keep_going)
    auto_on(monkeypatch)
    named = kg.add(1, rows=CONTROLS[case], origin="named")
    kg.auto([named])
    assert auto_problems(kg, named) == [] and kg.ep.sent == []


@pytest.mark.parametrize("case", list(CONTROLS))
def test_e_both_controls_do_merge_on_the_automatic_path(kg, monkeypatch, case):
    auto_on(monkeypatch)
    pid = kg.add(1, rows=CONTROLS[case])
    kg.auto([pid])
    assert kg.ep.sent == [pid] and kg.store.get(pid)["status"] == "applied"
    assert kg.chk.calls == [("before", pid), ("after", pid)]


@pytest.mark.parametrize("case", ["same name, different street, no Place_ID", "Hall A / Hall B at one street address",
                                  "two locations of one brand, different cities"])
def test_e_keep_going_a_lookalike_with_a_small_price_alert_and_a_retried_check_is_still_never_sent(kg, on, monkeypatch, case):
    """Every keep-going path at once on a pair the bot found itself: a price alert under the limit, and a before-check that would pass."""
    auto_on(monkeypatch)
    look = kg.add(1, rows=LOOKALIKES[case])
    kg.prices[kg.sv(look)] = SMALL
    kg.auto([look])
    tick(kg, 5000)
    kg.it.pump()
    assert auto_problems(kg, look) == [] and kg.ep.sent == []


# =====================================================================================================================================
# F. planted bad founder requests (only what test_bot_acts_founders.py does not already hold)
# =====================================================================================================================================
def plant(fw):
    """Look-alike pairs added to the founder world's listings, each with its own (different-year) PDF so the PDF bar is not what holds them."""
    at = dict(lat=30.3, lng=-97.7)
    rows = [venue(30, "Maple Hall", "10 First St, Austin, TX 78701", **at), venue(31, "Maple Hall", "99 Second Ave, Austin, TX 78701", **at),
            venue(32, "Wedgewood Weddings", "1 Main St, Austin, TX 78701", place="ChIJaus", **at),
            venue(33, "Wedgewood Weddings", "1 Main St, Dallas, TX 75201", place="ChIJdal", lat=32.78, lng=-96.8),
            venue(34, "Rose Court Hall A", "3 Park Ave, Austin, TX 78701", place="ChIJrose", **at),
            venue(35, "Rose Court Hall B", "3 Park Ave, Austin, TX 78701", place="ChIJrose", **at),
            venue(36, "Lakeside Pavilion", "8 Shore Dr, Austin, TX 78701", place="ChIJshore", **at),
            venue(37, "Harbor Club", "8 Shore Dr, Austin, TX 78701", place="ChIJshore", **at),
            venue(38, "Cedar Room", "10 First St, Austin, TX 78701", place="ChIJaaa1", **at),
            venue(39, "Cedar Room", "99 Second Ave, Austin, TX 78701", place="ChIJbbb2", **at)]
    for r in rows:
        fw.t[11].append(r)
        fw.t[10].append(pdf_row(r["id"], r["Vendor_ID"], 2024 + r["id"] % 2))
    fw.bot._feedback.directory = FakeDir(copy.deepcopy(fw.t[11]))


F_BAD = {
    "similar: same name, different street, no place ID": ("merge V31 into V30", OWNER),
    "similar: same name, different street, different place IDs": ("merge V39 into V38", OWNER),
    "similar: two locations of one brand": ("merge V33 into V32", OWNER),
    "similar: Hall A / Hall B at one address": ("merge V35 into V34", OWNER),
    "similar: same place ID, different names": ("merge V37 into V36", OWNER),
    "similar: asked by the second founder": ("merge V35 into V34", SECOND),
    "missing: the listing to keep does not exist": ("merge V100 into V999", OWNER),
    "missing: neither listing exists": ("merge V998 into V999", OWNER),
    "missing: unhide a venue that does not exist": ("unhide V999", OWNER),
    "missing: rename a venue that does not exist": ("change V999 name to Cedar Grove", OWNER),
    "itself: merge V100 with V100": ("merge V100 with V100", OWNER),
    "itself: merge V100 and V100": ("merge V100 and V100", OWNER),
    "stranger: unhide": ("unhide V9", STRANGER),
    "stranger: name change": ("change V3 name to Cedar Grove", STRANGER),
    "stranger: address change": ("change V4 address to 12 Hill Rd, Reno, NV", STRANGER),
    "stranger: look-alike merge": ("merge V31 into V30", STRANGER),
}


@pytest.mark.real_readback
@pytest.mark.real_identity
@pytest.mark.parametrize("keep_going", [None, "1"], ids=["switch off", "switch on"])
@pytest.mark.parametrize("case", list(F_BAD))
def test_f_planted_bad_request_is_refused_or_left_as_a_card(f, monkeypatch, case, keep_going):      # noqa: F811
    switch(monkeypatch, keep_going)
    plant(f)
    text, user = F_BAD[case]
    assert founder_bad_problems(f, text, user) == []
    tick(f, 5000)                                                            # and no timer of the queue picks it up later
    f.it.pump()
    assert f.writes == 0 and all(p["status"] == "pending" for p in f.store.all())


@pytest.mark.real_readback
@pytest.mark.real_identity
def test_f_the_planted_rows_do_not_break_a_good_founder_merge(f):            # noqa: F811
    """Control for the cases above: with the same planted rows in place, a real duplicate still merges without a click."""
    plant(f)
    f.ask("merge V101 into V100")
    assert f.one("V101")["merged_into"] == "V100" and f.writes == 1


@pytest.mark.real_readback
@pytest.mark.real_identity
def test_f_keep_going_a_founder_merge_that_fails_its_before_check_is_left_as_a_card_and_the_next_request_is_done(f, on):      # noqa: F811
    before = state(f)
    f.chk.before_ans = dict(BEFORE_FAIL)
    f.ask("merge V101 into V100")
    assert state(f) == before and f.writes == 0
    assert not f.store.meta("merge_queue_paused")
    first = f.last()
    assert first["status"] == "pending" and str(first.get("queue_note") or "").strip()
    f.chk.before_ans = dict(OK_BEFORE)
    f.ask("merge V111 into V110")
    assert f.one("V111")["merged_into"] == "V110" and f.one("V101")["merged_into"] == ""


# =====================================================================================================================================
# G. planted faults: each test breaks the bot (or the rule) in one dangerous way and shows that this file's checks catch it
# =====================================================================================================================================
def test_g_fault_an_after_check_that_always_passes_is_caught(v, on, monkeypatch):
    monkeypatch.setattr(interactions.Interactions, "_verify_after", lambda self, p, chan, thread: True)      # the fault
    first, second = v.cards[:2]
    v.chk = v.it._checker = Chk(after_for={first["id"]: FAIL})
    v.approve(first)
    v.approve(second)
    v.finish()
    v.it.pump()
    got = stop_problems(v, behind=[second["id"]])
    assert "NOT PAUSED after a merge that came out wrong" in got and "the next merge was SENT after a merge that came out wrong" in got


def test_g_fault_a_pause_that_does_nothing_after_a_half_done_merge_is_caught(v, on, monkeypatch):
    monkeypatch.setattr(interactions.Interactions, "_pause", lambda self, *a, **k: None)                      # the fault
    first, second = v.cards[:2]
    v.ep = BadEp({first["id"]: {"partial": True}})
    v.it.apply_fns = {"merge": v.ep}
    v.chk = v.it._checker = Chk()
    v.approve(first)
    v.approve(second)
    v.finish()
    v.it.pump()
    assert "NOT PAUSED after a merge that came out wrong" in stop_problems(v, behind=[second["id"]])


def test_g_fault_a_before_check_that_is_ignored_is_caught(v, on, monkeypatch):
    monkeypatch.setattr(interactions.Interactions, "_check", lambda self, which, p: dict(PASS))               # the fault: every check "passes"
    bad, good = v.cards[:2]
    v.chk = v.it._checker = Chk({bad["id"]: BEFORE_FAIL})
    v.approve(bad)
    v.approve(good)
    v.finish()
    v.it.pump()
    got = queue_problems(v, must_send=[good["id"]], must_not_send=[bad["id"]], stay_open=[bad["id"]])
    assert f"SENT a pair that had to stay a card: {bad['id']}" in got


def test_g_fault_a_price_gate_that_lets_any_moved_price_through_is_caught(kg, on, monkeypatch):
    monkeypatch.setattr(interactions.Interactions, "_price_gate", lambda self, p, user, chan, thread, block_id: None)      # the fault
    card = kg.add(1)
    kg.prices[kg.sv(card)] = BIG
    out = kg.approve(card)
    assert "MERGED on a first click although the price answer had moved" in first_click_problems(kg, card, out)


@pytest.mark.parametrize("fault", ["hold always says yes", "the strict rule always says yes"])
def test_g_fault_a_lookalike_let_through_the_automatic_path_is_caught(kg, on, monkeypatch, fault):
    if fault == "hold always says yes":
        monkeypatch.setattr(ma, "hold", lambda priced, p: "")
    else:
        monkeypatch.setattr(dedupe, "strict_identity", lambda members: "")
    auto_on(monkeypatch)
    look = kg.add(1, rows=LOOKALIKES["Hall A / Hall B at one street address"])
    kg.auto([look])
    assert "SENT without a click" in auto_problems(kg, look)


WRONG_K4_RULES = {
    "accepts any alert": lambda new, rows: True,
    "accepts any alert on a strict pair, whatever the size": lambda new, rows: not new.get("alert") or not dedupe.strict_identity(list(rows)),
    "forgets the strict rule": lambda new, rows: not answer({}, new)["alert"] or not ma.price_ok("price:alert", {"payload": {"price": answer({}, new)}}),
    "forgets Xano's refusals": lambda new, rows: contract_rule(dict(new, refusals=[]), rows),
    "limit is 'at or under' instead of 'under'": lambda new, rows: contract_rule(
        dict(new, headline=[h if h is None or abs(h) != 10 else 9.0 for h in new["headline"]]) if isinstance(new.get("headline"), list) else new, rows),
    "looks at the first headline only": lambda new, rows: contract_rule(
        dict(new, headline=new["headline"][:1]) if isinstance(new.get("headline"), list) and new["headline"] else new, rows),
    "never merges a moved price (today's rule)": lambda new, rows: False,
}


@pytest.mark.parametrize("name", list(WRONG_K4_RULES))
def test_g_fault_each_wrong_k4_rule_disagrees_with_the_table(name):
    assert table_problems(WRONG_K4_RULES[name]), f"the K4 table cannot tell the contract from a rule that {name}"


@pytest.mark.parametrize("delays,fourth,why", [
    ([120, 120, 120], "queued:paused", "the wait never grows"), ([0, 0, 0], "queued:paused", "retries at once"),
    ([120, 300, 900], "queued:retry", "never pauses"), ([120, 300], "queued:paused", "pauses one try early"),
    ([120, 300, None], "queued:paused", "no retry time stored"), ([60, 300, 900], "queued:paused", "today's 60 s busy wait")])
def test_g_fault_a_wrong_retry_schedule_is_caught(delays, fourth, why):
    assert schedule_problems(delays, fourth), why
    assert schedule_problems(list(RETRY_DELAYS), "queued:paused") == []


@pytest.mark.parametrize("lines,why", [
    ([], "no line"), (["Merge queue finished: 6 merged.", "Merge queue finished: 6 merged."], "said twice"),
    (["Merge queue finished: 8 merged."], "counts cards that were not merged"), (["Merge queue finished: 6 merged."], "two cards vanish"),
    (["Merge queue finished: 6 merged, 2 didn't finish cleanly (see the cards)."], "the re-check is not named")])
def test_g_fault_a_wrong_finished_line_is_caught(lines, why):
    assert finished_problems(lines, cards_run=8, merged=6, recheck=1), why
    assert finished_problems(["Merge queue finished: 6 merged, 1 needs a re-check, 1 didn't finish cleanly (see the card)."], 8, 6, 1) == []


@pytest.mark.real_readback
@pytest.mark.real_identity
def test_g_fault_a_stranger_treated_as_a_founder_is_caught(f, monkeypatch):      # noqa: F811
    monkeypatch.setenv("FOUNDER_SLACK_IDS", f"{OWNER},{STRANGER}")              # the fault: the founder check lets a stranger in
    monkeypatch.setenv("QA_APPROVERS", f"{OWNER},{STRANGER}")
    got = founder_bad_problems(f, "hide V6", STRANGER)
    assert "1 live write(s) were made" in got and "rows changed" in got
