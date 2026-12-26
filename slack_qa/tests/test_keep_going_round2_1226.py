"""Round 2 tests for MERGE_QUEUE_KEEP_GOING and the strict rule, written from CONTRACT_keep_going.md ("Added after the independent check",
R1 to R5, plus two older gaps) by a session that did not write the code. Fakes and in-memory rows only: no Xano, no Slack, no network.

A "process death" here is exact: the store file is copied at the instant of death, then put back before the next process loads it, so
nothing an unwinding `finally` might write survives (the same as a kill).
"""
import copy
import itertools
import subprocess
import sys
import types
from pathlib import Path

import pytest

import cards
import config
import dedupe
import interactions
import merge_auto as ma
import pdf_dupes
from proposals import Store
from test_keep_going_suite_1226 import (BEFORE_CANT, BEFORE_FAIL, BIG, CH, CLEAN_PDF, LOOKALIKES, OK_BEFORE, SMALL, Chk, _no_network,  # noqa: F401
                                        auto_on, finished, kg, listing, on, pause_posts, paused, restart, retry_in, same_venue,
                                        stop_problems, switch, tick)
from test_merge_queue import card_text, q  # noqa: F401
from test_merge_queue_verify import FAIL, PASS, WARN, v  # noqa: F401
from test_pdf_dupes import live, pdf  # noqa: F401
from test_v2 import OWNER

AFTER_CANT = {"ok": False, "cant": True, "text": "couldn't check (it took too long)"}
SAME = {"stamp": "s2"}                      # the answer changed, couples see no change


# =====================================================================================================================================
# R4. the strict rule
# =====================================================================================================================================
def row(addr, name="Maple Hall", place="ChIJsame1", website=None):
    r = listing(name, addr, place)
    if website is not None:
        r["Website"] = website
    return r


REFUSED = {
    "house: contract 120/140": ("120 Main St", "140 Main St"),
    "house: contract 12A/40B": ("12A Main St", "40B Main St"),
    "house: contract venue name first": ("The Grand Hall, 120 Main St", "300 Oak Ave"),
    "house: with city and ZIP": ("7 Oak St, Austin, TX 78701", "9 Oak St, Austin, TX 78701"),
    "house: off by one": ("1200 Elm Ave, Austin, TX 78701", "1201 Elm Ave, Austin, TX 78701"),
    "house: venue name first, same street": ("River Barn, 55 River Rd, Austin, TX", "57 River Rd, Austin, TX"),
    "street: contract Main/Oak": ("120 Main St", "120 Oak Ave"),
    "street: with city and ZIP": ("45 Elm St, Austin, TX 78701", "45 Pine St, Austin, TX 78701"),
    "street: same type": ("9 Harbor Rd", "9 Valley Rd"),
    "street: venue name first": ("Stone House, 88 Cedar Ln, Austin, TX", "88 Willow Ln, Austin, TX"),
    "unit: contract Suite": ("Suite 200", "Suite 300"),
    "unit: contract Suite on a street": ("120 Main St Suite 200", "120 Main St Suite 300"),
    "unit: contract bare": ("120 Main St, 200", "120 Main St, 300"),
    "unit: letters": ("120 Main St Unit A, Austin, TX 78701", "120 Main St Unit B, Austin, TX 78701"),
    "unit: hash": ("120 Main St #4, Austin, TX", "120 Main St #5, Austin, TX"),
    "unit: Ste vs Suite": ("120 Main St, Ste. 10, Austin, TX 78701", "120 Main St, Suite 12, Austin, TX 78701"),
    "unit: bare with city": ("120 Main St, 200, Austin, TX 78701", "120 Main St, 300, Austin, TX 78701"),
    "unit: word on one side, bare on the other": ("120 Main St Suite 200, Austin, TX", "120 Main St, 300, Austin, TX"),
    "zip: contract": ("120 Main St, Austin, TX 78701", "120 Main St, Austin, TX 78702"),
    "zip: far apart": ("120 Main St, Austin, TX 78701", "120 Main St, Austin, TX 75201"),
    "zip: ZIP+4 on a different base": ("120 Main St, Austin, TX 78701-1234", "120 Main St, Austin, TX 78745-1234"),
    "zip: no comma before it": ("120 Main St 78701", "120 Main St 75201"),
    "city: contract Austin/Dallas": ("120 Main St, Austin, TX", "120 Main St, Dallas, TX"),
    "city: ZIP on one side only": ("120 Main St, Austin, TX 78701", "120 Main St, Dallas, TX"),
    "city: two-word cities": ("120 Main St, Round Rock, TX", "120 Main St, Cedar Park, TX"),
    "city: no state": ("120 Main St, Austin", "120 Main St, Dallas"),
    "city: no comma before the state": ("120 Main St, Austin TX", "120 Main St, Dallas TX"),
    "city: contract, one side without a state": ("120 Main St, Austin", "120 Main St, Dallas TX"),
    "city: other towns, no comma before the state": ("45 Elm St, Waco TX", "45 Elm St, Tyler TX"),
    "city: two-word town, one side without a state": ("300 Oak Ave, Round Rock", "300 Oak Ave, Lockhart TX"),
    "city: no comma after the street": ("12 Lake Dr Marfa TX", "12 Lake Dr, Alpine TX"),
    "city: towns sharing a first word (Cedar Park/Cedar Hill)": ("120 Main St, Cedar Park TX", "120 Main St, Cedar Hill TX"),
    "city: towns sharing a first word (San Marcos/San Antonio)": ("120 Main St, San Marcos TX", "120 Main St, San Antonio TX"),
    "no number: contract": ("120 Main St", "Oak Avenue"),
    "no number: with city": ("45 Elm St, Austin, TX", "Pine Road, Austin, TX"),
    "no number: other way": ("Harbor Blvd, Austin, TX 78701", "9 Valley Rd, Austin, TX 78701"),
}
NOT_CONFLICT = {
    "spelling: Ave/Avenue": ("120 Oak Ave", "120 Oak Avenue"),
    "spelling: Street/St": ("120 Main Street, Austin, TX 78701", "120 Main St, Austin, TX 78701"),
    "spelling: Road/Rd and case": ("9 VALLEY ROAD, AUSTIN, TX", "9 Valley Rd, Austin, TX"),
    "spelling: Boulevard/Blvd": ("5 Harbor Boulevard, Austin, TX 78701", "5 Harbor Blvd., Austin, TX 78701"),
    "spelling: Drive and ZIP+4": ("5 Lake Drive, Austin, TX 78701-4400", "5 Lake Dr, Austin, TX 78701"),
    "city on the street line": ("120 Main St Austin, TX 78701", "120 Main St, Austin, TX 78701"),
    "city on the street line, no ZIP": ("120 Main St Austin, TX", "120 Main St, Austin, TX"),
    "USA at the end": ("120 Main St, Austin, TX 78701, USA", "120 Main St, Austin, TX 78701"),
    "USA at the end, no ZIP": ("120 Main St, Austin, TX, USA", "120 Main St, Austin, TX"),
    "address missing on one side": ("", "120 Main St, Austin, TX 78701"),
    "address missing on both": ("", ""),
    "city-only on one side": ("Austin, TX", "120 Main St, Austin, TX 78701"),
    "city and ZIP only on one side": ("Austin, TX 78701", "120 Main St, Austin, TX 78701"),
    "PO box on one side": ("PO Box 9, Austin, TX 78701", "120 Main St, Austin, TX 78701"),
    "P.O. Box on one side": ("P.O. Box 1200, Austin, TX", "120 Main St, Austin, TX"),
    "unit on one side only": ("120 Main St Suite 200, Austin, TX 78701", "120 Main St, Austin, TX 78701"),
    "bare unit on one side only": ("120 Main St, 200, Austin, TX 78701", "120 Main St, Austin, TX 78701"),
    "hash unit on one side only": ("120 Main St #4", "120 Main St"),
    "identical": ("120 Main St, Austin, TX 78701", "120 Main St, Austin, TX 78701"),
    "same town: with and without the comma": ("45 Elm St, Waco TX", "45 Elm St, Waco, TX"),
    "same town: state spelled out on one side": ("300 Oak Ave, Round Rock", "300 Oak Avenue, Round Rock, Texas"),
    "same town: no comma after the street": ("9 Valley Rd Tyler TX", "9 Valley Rd, Tyler, TX"),
    "same town: state and USA on one side": ("120 Main St, Austin", "120 Main St, Austin TX, USA"),
    "same town: Ft./Fort": ("120 Main St, Fort Worth", "120 Main St, Ft. Worth TX"),
    "same unit on both, written two ways": ("120 Main St Suite 200, Austin, TX", "120 Main St, Ste 200, Austin, TX"),
}


def _name_for(a):
    return "The Grand Hall" if a.startswith("The Grand Hall,") else "Maple Hall"


@pytest.mark.parametrize("case", list(REFUSED))
def test_r4_refused(case):
    a, b = REFUSED[case]
    rows = [row(a, name=_name_for(a)), row(b, name=_name_for(a))]
    assert dedupe.strict_identity(rows), f"passed: {a!r} with {b!r}"
    assert dedupe.strict_identity(rows[::-1]), f"passed the other way round: {b!r} with {a!r}"


@pytest.mark.parametrize("case", list(NOT_CONFLICT))
def test_r4_not_a_conflict(case):
    a, b = NOT_CONFLICT[case]
    rows = [row(a), row(b)]
    assert dedupe.strict_identity(rows) == "", f"refused: {a!r} with {b!r}"
    assert dedupe.strict_identity(rows[::-1]) == "", f"refused the other way round: {b!r} with {a!r}"


ADDR = "120 Main St, Austin, TX 78701"


@pytest.mark.parametrize("a,b", [
    ("https://maplehall.com", "https://oakbarn.com"), ("www.maplehall.com/weddings", "http://maplehallevents.net"),
    ("maplehall.com", "maplehall.org"), ("https://www.maplehallaustin.com/", "maplehalldallas.com")])
def test_r4_two_different_own_websites_are_refused(a, b):
    rows = [row(ADDR, website=a), row(ADDR, website=b)]
    assert dedupe.strict_identity(rows), f"passed {a} with {b}"
    assert dedupe.strict_identity(rows[::-1])


@pytest.mark.parametrize("a,b", [
    ("https://facebook.com/maplehall", "https://maplehall.com"), ("https://www.instagram.com/maplehall", "maplehall.com"),
    ("https://www.theknot.com/marketplace/maple-hall", "maplehall.com"), ("https://facebook.com/a", "https://instagram.com/b"),
    ("https://facebook.com/maplehall", "https://facebook.com/maplehallweddings"), ("https://m.facebook.com/maplehall", "maplehall.com"),
    ("https://www.weddingwire.com/biz/maple", "maplehall.com"), ("https://maplehall.com", ""), ("", "maplehall.com"),
    ("https://maplehall.com", None), ("N/A", "maplehall.com"),
    ("https://www.maplehall.com/pricing", "http://maplehall.com"), ("MapleHall.com", "maplehall.com")])
def test_r4_generic_host_one_sided_or_same_website_passes(a, b):
    rows = [row(ADDR, website=a), row(ADDR, website=b)]
    assert dedupe.strict_identity(rows) == "", f"refused {a!r} with {b!r}"
    assert dedupe.strict_identity(rows[::-1]) == ""


def test_r4_a_third_row_with_the_conflict_refuses_the_group():
    a, b = row(ADDR), row(ADDR)
    assert dedupe.strict_identity([a, b]) == ""
    for odd in (row("140 Main St, Austin, TX 78701"), row("120 Main St, Austin, TX 75201")):
        for order in itertools.permutations([a, b, odd]):
            assert dedupe.strict_identity(list(order))


def _main_dedupe(tmp_path):
    root = Path(__file__).resolve().parents[2]
    src = subprocess.run(["git", "-C", str(root), "show", "origin/main:slack_qa/dedupe.py"], capture_output=True, check=True).stdout
    path = tmp_path / "dedupe_main.py"
    path.write_bytes(src)
    mod = types.ModuleType("dedupe_main")
    mod.__file__ = str(path)
    sys.modules["dedupe_main"] = mod
    try:
        exec(compile(src.decode("utf-8"), str(path), "exec"), mod.__dict__)
    finally:
        sys.modules.pop("dedupe_main", None)
    return mod


def test_r4_can_only_turn_a_pass_into_a_refusal(tmp_path):
    main = _main_dedupe(tmp_path)
    addrs = sorted({x for pair in list(REFUSED.values())[::3] + list(NOT_CONFLICT.values())[::3] for x in pair})
    rows = [row(a) for a in addrs]
    rows += [row(ADDR, place=p) for p in ("", "N/A", "ChIJother")]
    rows += [row(ADDR, name=n) for n in ("Maple Hall Events", "Maple Hall B", "Oak Barn", "")]
    rows += [row(ADDR, website=w) for w in ("maplehall.com", "oakbarn.com", "facebook.com/x")]
    rows += [dict(row(ADDR), State="Oklahoma"), row("10 First St, Austin, TX 78701", place=""), row("99 Second Ave, Austin, TX 78701", place="")]
    checked, broken, newly, passed_both = 0, [], 0, 0
    for a, b in itertools.product(rows, rows):
        old, new = main.strict_identity([a, b]), dedupe.strict_identity([a, b])
        checked += 1
        if old and not new:
            broken.append((a, b, old))
        newly += bool(new and not old)
        passed_both += not new and not old
    assert checked > 36 and newly > 0 and passed_both > 0, (checked, newly, passed_both)      # the comparison is live, both ways
    assert broken == [], broken[:3]


# =====================================================================================================================================
# process death
# =====================================================================================================================================
class Died(BaseException):
    """Not an Exception: nothing in the bot may catch and survive it."""


class Dying(Chk):
    """A checker that kills the process inside `which`."""
    def __init__(self, store, which, **kw):
        super().__init__(**kw)
        self.store, self.which, self.disk = store, which, None

    def _die(self, which, pid):
        self.calls.append((which, pid))
        self.disk = self.store.path.read_bytes()
        raise Died()

    def before(self, bid, n, payload):
        return self._die("before", n) if self.which == "before" else super().before(bid, n, payload)

    def after(self, bid, n, payload):
        return self._die("after", n) if self.which == "after" else super().after(bid, n, payload)


def die(w, dying, fn):
    """Run fn until the checker kills the process; the disk goes back to how it was at that instant."""
    with pytest.raises(Died):
        fn()
    dying.store.path.write_bytes(dying.disk)


def boot(w, chk):
    """A new process: the store is read from disk, nothing held in memory. Not yet swept."""
    old = w.it
    w.store = Store()
    w.it = interactions.Interactions(slack=w.slack, store=w.store, apply_fns={"merge": w.ep}, sweep=False, checker=chk,
                                     xano=getattr(old, "xano", None) if hasattr(w, "prices") else None)
    if hasattr(w, "prices"):
        w.it._rules = lambda pl: ""
    w.chk = chk
    return w.it


# =====================================================================================================================================
# R1. two restarts in a row
# =====================================================================================================================================
def _sent_then_died_in_after_check(v):
    """Card 0 is sent and applied; the process dies inside its after-check. Card 1 waits behind it."""
    first, second = v.cards[0], v.cards[1]
    dying = Dying(v.store, "after")
    v.it._checker = v.chk = dying
    v.approve(first)
    v.approve(second)
    v.finish()
    die(v, dying, v.it.pump)
    assert [c[0] for c in v.ep.calls] == [first["id"]]
    return first["id"], second["id"]


def _dies_again_in_the_rerun(v):
    dying = Dying(v.store, "after")
    it = boot(v, dying)
    die(v, dying, it.sweep)
    assert dying.calls and dying.calls[-1][0] == "after", "the second start-up never ran the after-check again"


def test_r1_control_one_restart_the_rerun_passes_and_the_queue_carries_on(v, on):
    first, second = _sent_then_died_in_after_check(v)
    chk = Chk()
    boot(v, chk).sweep()
    assert chk.count("after", first) == 1 and not paused(v)
    assert v.it.pump() == ["approved:applied"] and [c[0] for c in v.ep.calls] == [first, second]


@pytest.mark.parametrize("restarts", [2, 4])
def test_r1_restart_during_the_rerun_then_it_passes_checked_no_pause(v, on, restarts):
    first, second = _sent_then_died_in_after_check(v)
    for _ in range(restarts - 1):
        _dies_again_in_the_rerun(v)
    chk = Chk()
    it = boot(v, chk)
    it.sweep()
    assert chk.count("after", first) == 1, "a sent merge was left unchecked with no pause"
    assert not paused(v) and not pause_posts(v)
    assert chk.count("before", first) == 0
    assert it.pump() == ["approved:applied"]
    assert [c[0] for c in v.ep.calls] == [first, second], "the merge was sent twice or the next one did not run"


@pytest.mark.parametrize("after", [FAIL, WARN, AFTER_CANT, {}], ids=["fails", "warns", "cannot run", "no answer"])
def test_r1_restart_during_the_rerun_then_it_does_not_pass_pauses_and_says_not_checked(v, on, after):
    first, second = _sent_then_died_in_after_check(v)
    _dies_again_in_the_rerun(v)
    it = boot(v, Chk(after_for={first: after}))
    it.sweep()
    assert stop_problems(v, behind=[second]) == []
    assert "Not checked" in card_text(it, v.store.get(first))
    assert it.pump() == [] and [c[0] for c in v.ep.calls] == [first]


def test_r1_a_pump_right_after_the_second_restart_never_sends_the_next_one_before_the_check(v, on):
    first, second = _sent_then_died_in_after_check(v)
    _dies_again_in_the_rerun(v)
    chk = Chk()
    it = boot(v, chk)                                     # no sweep first: the sweeper's pump gets there before it
    it.sweep()
    it.pump()
    assert chk.calls.index(("after", first)) < chk.calls.index(("before", second))


def test_r1_switch_turned_off_after_the_second_death_still_never_leaves_it_unchecked_without_a_pause(v, on, monkeypatch):
    first, second = _sent_then_died_in_after_check(v)
    _dies_again_in_the_rerun(v)
    monkeypatch.delenv("MERGE_QUEUE_KEEP_GOING")
    it = boot(v, Chk())
    it.sweep()
    assert paused(v) and "Not checked" in card_text(it, v.store.get(first))
    assert it.pump() == [] and [c[0] for c in v.ep.calls] == [first]


# =====================================================================================================================================
# R2. an accepted price answer stays accepted for the same approval
# =====================================================================================================================================
ACCEPTABLE = [("no change for couples", "strict", SAME), ("small alert, strict pair", "strict", SMALL),
              ("no change, look-alike a person approved", "loose", SAME)]
IDS = [a[0] for a in ACCEPTABLE]


def _card(kg, kind, n=1):
    if kind == "loose":
        return kg.add(n, rows=LOOKALIKES["same name, different street, no Place_ID"], origin="named")
    return kg.add(n)


def _stale_free(out):
    assert not any("stale" in o for o in out), out


@pytest.mark.parametrize("what,kind,new", ACCEPTABLE, ids=IDS)
@pytest.mark.parametrize("fails", [1, 3])
def test_r2_k4_then_before_check_cannot_run_the_next_turn_merges(kg, on, what, kind, new, fails):
    card, behind = _card(kg, kind), kg.add(2)
    kg.queue([card, behind])
    kg.prices[kg.sv(card)] = new
    kg.chk.before_for = {card: [BEFORE_CANT] * fails + [OK_BEFORE]}
    out = []
    for n in range(fails):
        got = kg.it.pump()
        assert got == ["queued:retry"], (n, got)
        out += got
        tick(kg, (125, 305, 905)[n])
    out += kg.it.pump()
    _stale_free(out)
    assert out[-2:] == ["approved:applied", "approved:applied"], out
    assert kg.ep.sent == [card, behind]


def test_r2_k4_then_the_4th_failure_pauses_and_resume_merges_it(kg, on):
    card = kg.add(1)
    kg.queue([card])
    kg.prices[kg.sv(card)] = SAME
    kg.chk.before_for = {card: BEFORE_CANT}
    for d in (125, 305, 905):
        assert kg.it.pump() == ["queued:retry"]
        tick(kg, d)
    assert kg.it.pump() == ["queued:paused"] and kg.ep.sent == []
    kg.chk.before_for = {}
    assert kg.it.resume_command(OWNER, CH, None, "9.9") == "queue:resumed"
    assert kg.ep.sent == [card] and kg.store.get(card)["status"] == "applied"


@pytest.mark.parametrize("what,kind,new", ACCEPTABLE, ids=IDS)
def test_r2_k4_then_restart_in_the_before_check_the_next_turn_merges(kg, on, what, kind, new):
    card, behind = _card(kg, kind), kg.add(2)
    kg.queue([card, behind])
    kg.prices[kg.sv(card)] = new
    dying = Dying(kg.store, "before")
    kg.it._checker = dying
    die(kg, dying, kg.it.pump)
    assert kg.ep.sent == []
    it = boot(kg, Chk())
    it.sweep()
    out = it.pump()
    _stale_free(out)
    assert out == ["approved:applied", "approved:applied"] and kg.ep.sent == [card, behind]


def test_r2_two_restarts_in_the_before_check_after_k4_still_merge(kg, on):
    card = kg.add(1)
    kg.queue([card])
    kg.prices[kg.sv(card)] = SMALL
    for i in range(2):
        dying = Dying(kg.store, "before")
        if i:
            boot(kg, dying).sweep()
        else:
            kg.it._checker = dying
        die(kg, dying, kg.it.pump)
    it = boot(kg, Chk())
    it.sweep()
    assert it.pump() == ["approved:applied"] and kg.ep.sent == [card]


def test_r2_an_automatic_merge_keeps_its_accepted_answer_over_a_retry(kg, on, monkeypatch):
    auto_on(monkeypatch)
    card = kg.add(1)
    monkeypatch.setenv("MERGE_HOLD", "test")
    kg.auto([card])
    assert kg.store.queue_ids() == [card]
    monkeypatch.delenv("MERGE_HOLD")
    kg.prices[kg.sv(card)] = SAME
    kg.chk.before_for = {card: [BEFORE_CANT, OK_BEFORE]}
    assert kg.it.pump() == ["queued:retry"]
    tick(kg, 125)
    assert kg.it.pump() == ["approved:applied"] and kg.ep.sent == [card]


def _retrying_after_k4(kg, new=SAME, card=None):
    """One card whose moved answer was accepted and whose before-check then could not run. It is waiting for its retry."""
    card = card or kg.add(1)
    behind = kg.add(2)
    kg.queue([card, behind])
    kg.prices[kg.sv(card)] = new
    kg.chk.before_for = {card: [BEFORE_CANT, OK_BEFORE]}
    assert kg.it.pump() == ["queued:retry"] and kg.price_of(card)["stamp"] == new["stamp"]
    return card, behind


def _stored(kg, pid):
    return kg.store._data["proposals"][pid]["payload"]


def _swap(kg, pid):
    """The card now keeps the other listing (as if swapped), with a price answer for that direction."""
    pl = _stored(kg, pid)
    old, new = pl["survivor"], pl["losers"][0]
    pl["survivor"], pl["losers"] = new, [old]
    pl["price"]["survivor"] = new
    kg.prices[new] = dict(kg.prices.get(old) or {})
    kg.store._save()


def _allow(kg, pid):
    _stored(kg, pid)["allow"] = {"gold": True}
    kg.store._save()


CHANGES = pytest.mark.parametrize("change,label", [(_swap, "recheck-needed:stale:changed"), (_allow, "recheck-needed:pdf:stale")],
                                  ids=["direction", "an OK"])


@CHANGES
def test_r2_still_refused_when_the_card_differs_from_what_was_clicked(kg, on, change, label):
    card, behind = _retrying_after_k4(kg)
    change(kg, card)
    tick(kg, 125)
    out = kg.it.pump()
    assert card not in kg.ep.sent, out
    assert out == [label, "approved:applied"], out


@CHANGES
def test_r2_still_refused_after_a_restart_when_the_card_differs(kg, on, change, label):
    card = kg.add(1)
    kg.queue([card])
    kg.prices[kg.sv(card)] = SAME
    dying = Dying(kg.store, "before")
    kg.it._checker = dying
    die(kg, dying, kg.it.pump)
    boot(kg, Chk()).sweep()
    change(kg, card)
    out = kg.it.pump()
    assert kg.ep.sent == [] and out == [label], out


def test_r2_still_refused_when_a_pdf_choice_differs_from_what_was_clicked(kg, on, monkeypatch):
    monkeypatch.setattr(pdf_dupes, "recheck_live", lambda xano, payload: None)
    card = kg.add(1)
    _with_pdf_flag(kg, card)
    card, behind = _retrying_after_k4(kg, card=card)
    _choose_hide(kg, card)
    tick(kg, 125)
    out = kg.it.pump()
    assert card not in kg.ep.sent, out
    assert out == ["recheck-needed:pdf:stale", "approved:applied"], out


@pytest.mark.parametrize("bad", [BIG, {"stamp": "s3", "refusals": ["Xano would refuse"]}, dict(SMALL, stamp="s3", cant=True)],
                         ids=["big change", "refusal", "can't compute"])
def test_r2_still_refused_when_the_live_answer_at_the_retry_fails_the_bar(kg, on, bad):
    card, behind = _retrying_after_k4(kg)
    kg.prices[kg.sv(card)] = dict(bad, stamp="s3")
    tick(kg, 125)
    out = kg.it.pump()
    assert card not in kg.ep.sent, out
    assert out[0].startswith("recheck-needed:price") and out[1] == "approved:applied", out
    assert kg.store.get(card)["status"] == "pending"


def test_r2_the_bar_is_applied_again_to_the_answer_now_on_the_card_even_if_it_did_not_move(kg, on):
    card, behind = _retrying_after_k4(kg)
    _stored(kg, card)["price"].update(BIG, stamp="s3")
    kg.store._save()
    kg.prices[kg.sv(card)] = dict(BIG, stamp="s3")             # stored == live, and both are over the limit
    tick(kg, 125)
    out = kg.it.pump()
    assert card not in kg.ep.sent, f"merged a 25% price change nobody was shown: {out}"
    assert kg.store.get(card)["status"] == "pending"
    assert behind in kg.ep.sent


def _enqueue_with_no_record(kg, pid):
    """A queued approval with no record of what was clicked (expect = None)."""
    block = next(b["block_id"] for b in cards.render(kg.store.get(pid))[1] if b["type"] == "actions"
                 and any(e.get("action_id") == cards.ACTION_APPROVE for e in b["elements"]))
    _q, why, _pos = kg.store.enqueue(pid, {"pending", "partial"}, OWNER, {"channel": CH, "block_id": block, "expect": None})
    assert not why


@pytest.mark.parametrize("new", [SAME, SMALL], ids=["no change for couples", "small alert"])
def test_r2_an_approval_with_no_record_of_the_click_gets_no_k4(kg, on, new):
    card = kg.add(1)
    _enqueue_with_no_record(kg, card)
    kg.prices[kg.sv(card)] = new
    out = kg.it.pump()
    assert kg.ep.sent == [], out
    assert out == ["recheck-needed:price:moved"], out


@pytest.mark.parametrize("keep_going", [None, "1"], ids=["switch off", "switch on"])
def test_r2_a_resumed_half_done_merge_behaves_the_same_with_the_switch_on_or_off(kg, monkeypatch, keep_going):
    """Today's code does not re-run the price gate on a Resume (status "partial"), so a moved price does not stop it either way."""
    switch(monkeypatch, keep_going)
    card = kg.add(1)
    kg.store._data["proposals"][card]["status"] = "partial"
    kg.store._save()
    _enqueue_with_no_record(kg, card)
    kg.prices[kg.sv(card)] = SMALL
    assert kg.it.pump() == ["approved:applied"] and kg.ep.sent == [card]
    assert kg.price_of(card)["stamp"] == "s1"


# =====================================================================================================================================
# R3. switch turned off mid-retry
# =====================================================================================================================================
def _retrying(v, second=OK_BEFORE):
    slow, good = v.cards[0], v.cards[1]
    v.chk = v.it._checker = Chk({slow["id"]: [BEFORE_CANT, second]})
    v.approve(slow)
    v.approve(good)
    v.finish()
    assert v.it.pump() == ["queued:retry"] and retry_in(v) > 100
    return slow["id"], good["id"]


@pytest.mark.parametrize("value", [None, "0"], ids=["unset", "0"])
def test_r3_switch_off_the_leftover_timer_does_not_delay_the_next_look(v, on, monkeypatch, value):
    slow, good = _retrying(v)
    switch(monkeypatch, value)
    assert v.it.pump() == ["approved:applied", "approved:applied"]
    assert [c[0] for c in v.ep.calls] == [slow, good]


def test_r3_switch_off_and_still_cannot_check_is_todays_pause_at_once(v, on, monkeypatch):
    slow, good = _retrying(v, second=BEFORE_CANT)
    switch(monkeypatch, None)
    assert v.it.pump() == ["queued:paused"] and paused(v).get("card") == slow and v.ep.calls == []


def test_r3_switch_off_by_a_redeploy(v, on, monkeypatch):
    slow, good = _retrying(v)
    switch(monkeypatch, None)
    it = restart(v)
    it.sweep()
    assert it.pump() == ["approved:applied", "approved:applied"]


def test_r3_control_switch_still_on_the_timer_holds(v, on):
    _retrying(v)
    assert v.it.pump() == [] and v.ep.calls == []


@pytest.mark.parametrize("value", [None, "1"], ids=["switched off after", "still on"])
def test_r3_mains_own_busy_wait_is_still_respected(v, on, monkeypatch, value):
    card = v.cards[0]
    v.approve(card)
    v.finish()
    v.ep.busy = 1
    assert v.it.pump() == ["queued:1:busy"]
    switch(monkeypatch, value)
    assert v.it.pump() == [] and v.ep.calls == []
    tick(v, 65)
    assert v.it.pump() == ["approved:applied"]


def test_r3_a_busy_wait_after_a_k2_retry_is_still_respected_when_switched_off(v, on, monkeypatch):
    slow, good = _retrying(v)
    tick(v, 125)
    v.ep.busy = 1
    assert v.it.pump() == ["queued:1:busy"]
    switch(monkeypatch, None)
    assert v.it.pump() == [] and v.ep.calls == [], "main waits a minute after Xano said it was busy"


# =====================================================================================================================================
# R5. the daily automatic-merges message
# =====================================================================================================================================
def _daily(kg):
    """The latest text of the daily message (posts and edits)."""
    got = [p["text"] for _m, p in kg.slack.calls if str(p.get("text", "")).startswith("*Automatic merges")]
    assert got, "no daily message"
    return got[-1]


def _assert_shown_not_merged(kg, pid, good=None):
    text = _daily(kg)
    assert "status: pending" not in text, text
    sv = kg.sv(pid)
    lines = [ln for ln in text.splitlines() if f"({sv} with " in ln]
    assert len(lines) == 1, f"the counted pair has no line of its own:\n{text}"
    assert "not merged" in lines[0].lower() and "card for a person" in lines[0].lower(), lines[0]
    if good:
        other = next(ln for ln in text.splitlines() if f"({kg.sv(good)} with " in ln)
        assert ": merged." in other, other


def test_r5_a_counted_pair_set_aside_at_its_before_check(kg, on, monkeypatch):
    auto_on(monkeypatch)
    bad, good = kg.add(1), kg.add(2)
    kg.chk.before_for = {bad: BEFORE_FAIL}
    kg.auto([bad, good])
    assert kg.store.get(bad)["status"] == "pending" and kg.ep.sent == [good]
    ma.AutoMerger(kg.it).refresh()
    _assert_shown_not_merged(kg, bad, good)


def _auto_queued(kg, monkeypatch, n=2):
    auto_on(monkeypatch)
    ids = [kg.add(i) for i in range(1, n + 1)]
    monkeypatch.setenv("MERGE_HOLD", "test")
    kg.auto(ids)
    assert kg.store.queue_ids() == ids
    monkeypatch.delenv("MERGE_HOLD")
    return ids


def test_r5_a_counted_pair_bounced_back_by_a_moved_price(kg, on, monkeypatch):
    bad, good = _auto_queued(kg, monkeypatch)
    kg.prices[kg.sv(bad)] = BIG
    assert kg.it.pump() == ["recheck-needed:price:moved", "approved:applied"]
    ma.AutoMerger(kg.it).refresh()
    _assert_shown_not_merged(kg, bad, good)


def test_r5_a_counted_pair_set_aside_on_a_later_pump(kg, on, monkeypatch):
    bad, good = _auto_queued(kg, monkeypatch)
    kg.chk.before_for = {bad: BEFORE_FAIL}
    assert kg.it.pump() == ["skipped:before-failed", "approved:applied"]
    ma.AutoMerger(kg.it).refresh()
    _assert_shown_not_merged(kg, bad, good)


# =====================================================================================================================================
# gap (a): K4 accepts a moved price, but the card's PDF choice or direction changed after approval
# =====================================================================================================================================
def _with_pdf_flag(kg, pid):
    """One duplicate-PDF flag the approver left as "keep"."""
    one, two = pdf(1).public(), pdf(2).public()
    one["visible"], two["visible"] = True, True
    flag = {"n": 1, "type": "SAME_TEXT", "choice": "keep", "keep_pdf_id": "P1", "hide_pdf_id": "P2", "keep": one, "hide": two,
            "confidence": "high", "what_matched": "the text", "what_differed": "nothing", "year_label_differs": False, "stored_diff": []}
    _stored(kg, pid)["pdf_check"] = dict(copy.deepcopy(CLEAN_PDF), pdfs=[one, two], flags=[flag])
    kg.store._save()
    kg.it._price(pid, OWNER, CH, None)


def _choose_hide(kg, pid):
    pl = _stored(kg, pid)
    pl["pdf_check"]["flags"][0]["choice"] = "hide"
    pl["price"]["hide"] = sorted(pdf_dupes.hide_ids(pl))
    kg.store._save()


def test_gap_a_control_a_flagged_card_left_alone_merges_on_a_moved_price(kg, on):
    card = kg.add(1)
    _with_pdf_flag(kg, card)
    kg.queue([card])
    kg.prices[kg.sv(card)] = SAME
    assert kg.it.pump() == ["approved:applied"] and kg.ep.sent == [card]


@pytest.mark.parametrize("new", [SAME, SMALL], ids=["no change for couples", "small alert"])
@pytest.mark.parametrize("what", ["PDF choice", "direction"])
def test_gap_a_changed_after_approval_is_refused_at_the_queued_turn(kg, on, monkeypatch, what, new):
    monkeypatch.setattr(pdf_dupes, "recheck_live", lambda xano, payload: None)          # so only the card change can stop it
    card, behind = kg.add(1), kg.add(2)
    if what == "PDF choice":
        _with_pdf_flag(kg, card)
    kg.queue([card, behind])
    kg.prices[kg.sv(card)] = new
    _choose_hide(kg, card) if what == "PDF choice" else _swap(kg, card)
    out = kg.it.pump()
    assert card not in kg.ep.sent, out
    refusals = ["recheck-needed:stale:changed"] + (["recheck-needed:pdf:stale"] if what == "PDF choice" else [])
    assert out[0] in refusals and out[1] == "approved:applied", out
    assert kg.store.get(card)["status"] == "pending" and kg.chk.count("after", card) == 0


# =====================================================================================================================================
# gap (b): the after-check is re-run only for a merge that was applied
# =====================================================================================================================================
@pytest.mark.parametrize("status", ["partial", "unknown", "failed", "applying", "pending", "dry_run", "gone"])
def test_gap_b_a_verifying_note_on_a_card_that_was_not_applied_pauses(v, on, status):
    c, nxt = v.cards[0], v.cards[1]
    v.approve(nxt)
    v.finish()
    v.store.dequeue(nxt["id"])
    if status == "gone":
        del v.store._data["proposals"][c["id"]]
    else:
        v.store._data["proposals"][c["id"]]["status"] = status
        v.store._data["proposals"][c["id"]]["status_at"] = "2026-12-26T10:00:00+00:00"
    v.store.enqueue(nxt["id"], {"pending"}, OWNER, {"channel": CH})
    v.store.set_meta("merge_queue_verifying", {"card": c["id"], "at": "2026-12-26T10:00:00+00:00"})
    chk = Chk()                                                   # it would say PASS if asked
    it = restart(v, chk)
    it.sweep()
    assert paused(v), f"a {status} card was waved through"
    assert chk.count("after", c["id"]) == 0, "the after-check was re-run for a merge that was not applied"
    assert it.pump() == [] and v.ep.calls == []
