"""REC_VENDOR_YEAR_ASSISTANT (owner 2026-12-14): a vendor-year holder is entitled to Tulle Assistant under the Forever-only switch.
Entitled = Wedding_Vendor true + access in the future + latest payment-log row Type "52 weeks". Flag off = identical to before.
"""
import datetime as dt

import pytest

from test_assistant_forever_only import CUT, NOW, PAYMENTS, day, ms  # noqa: F401  (also sets up the anthropic stub)


def vend(uid, vendor=True, days=300):
    return {"id": uid, "Wedding_Vendor": vendor, "date_until_access": day(NOW + dt.timedelta(days=days)),
            "created_at": ms(CUT + dt.timedelta(days=1))}


YEAR = (CUT + dt.timedelta(days=2), "52 weeks")


@pytest.fixture
def aa(monkeypatch):
    import assistant_access
    import config
    monkeypatch.setattr(config, "ASSISTANT_FOREVER_ONLY", True)
    monkeypatch.setattr(config, "ASSISTANT_FOREVER_ONLY_FROM", CUT.isoformat())
    monkeypatch.setattr(config, "ASSISTANT_UNPAID_ACCESS", "refuse")
    monkeypatch.setattr(config, "ASSISTANT_MEMBERS_ONLY", False)
    monkeypatch.setattr(config, "ASSISTANT_ALWAYS_USER_IDS", set())
    monkeypatch.setattr(assistant_access, "payments_for", lambda uid: sorted(PAYMENTS.get(int(uid), [])))
    assistant_access.clear_cache()
    yield assistant_access
    assistant_access.clear_cache()


def has(aa, user, pays):
    PAYMENTS[user["id"]] = pays
    aa.clear_cache()
    return aa.has_assistant(user)


def test_flag_off_vendor_year_is_refused_exactly_as_before(aa, monkeypatch):
    import config
    monkeypatch.setattr(config, "VENDOR_YEAR_ASSISTANT", False)
    assert config.VENDOR_YEAR_ASSISTANT is False                      # default is off
    PAYMENTS[101] = [YEAR]
    aa.clear_cache()
    assert aa.verdict(vend(101)) == (False, "assistant_forever_only")


def test_flag_default_is_off(monkeypatch):
    import importlib
    import config
    monkeypatch.delenv("REC_VENDOR_YEAR_ASSISTANT", raising=False)
    assert importlib.reload(config).VENDOR_YEAR_ASSISTANT is False


def test_flag_off_matches_origin_main_for_every_case(aa, monkeypatch):
    """Flag off: the verdict for vendor and non-vendor accounts with any payments equals the same call with the vendor
    field removed (the field is never read)."""
    import config
    monkeypatch.setattr(config, "VENDOR_YEAR_ASSISTANT", False)
    for i, pays in enumerate(([], [YEAR], [(CUT - dt.timedelta(days=20), "4 weeks")], [(CUT + dt.timedelta(days=1), "1 week")])):
        u = vend(200 + i)
        stripped = {k: v for k, v in u.items() if k != "Wedding_Vendor"}
        PAYMENTS[u["id"]] = pays
        aa.clear_cache()
        a = aa.verdict(u)
        aa.clear_cache()
        assert a == aa.verdict(stripped)


def test_flag_on_entitled_cases(aa, monkeypatch):
    import config
    monkeypatch.setattr(config, "VENDOR_YEAR_ASSISTANT", True)
    assert has(aa, vend(301), [YEAR])
    # latest row decides: a later 52 weeks after an older short plan
    assert has(aa, vend(302), [(CUT + dt.timedelta(days=1), "1 week"), YEAR])


def test_flag_on_not_entitled_cases(aa, monkeypatch):
    import config
    monkeypatch.setattr(config, "VENDOR_YEAR_ASSISTANT", True)
    assert not has(aa, vend(311, vendor=False), [YEAR])                               # not a vendor
    u = vend(312); u.pop("Wedding_Vendor")
    assert not has(aa, u, [YEAR])                                                     # field missing = not entitled
    assert not has(aa, vend(313), [])                                                 # no payment on file
    assert not has(aa, vend(314), [YEAR, (CUT + dt.timedelta(days=5), "1 week")])     # latest row is a short plan
    assert not has(aa, vend(315), [(CUT + dt.timedelta(days=2), "4 weeks")])          # not a year
    expired = vend(316); expired["date_until_access"] = day(NOW - dt.timedelta(days=3))
    assert aa.vendor_year(expired, [YEAR], NOW) is False                              # access ended: never entitled by this rule
    assert not has(aa, dict(vend(317), Wedding_Vendor="true"), [YEAR])                # only a real True counts


def test_flag_on_does_not_change_non_vendor_rules(aa, monkeypatch):
    import config
    monkeypatch.setattr(config, "VENDOR_YEAR_ASSISTANT", True)
    pre = {"id": 321, "date_until_access": day(CUT + dt.timedelta(days=9)), "created_at": ms(CUT - dt.timedelta(days=60))}
    assert has(aa, pre, [(CUT - dt.timedelta(days=20), "4 weeks")])
    post = dict(pre, id=322)
    assert not has(aa, post, [(CUT + dt.timedelta(days=1), "1 week")])


def test_log_unreadable_still_refuses_a_vendor(aa, monkeypatch):
    import config
    monkeypatch.setattr(config, "VENDOR_YEAR_ASSISTANT", True)
    monkeypatch.setattr(aa, "payments_for", lambda uid: (_ for _ in ()).throw(RuntimeError("down")))
    aa.clear_cache()
    assert aa.verdict(vend(331)) == (False, "assistant_recheck")


# ------------------------------------------------ the SECOND gate (xano.beta_member = full detail) and both together

def test_flag_on_vendor_year_gets_full_detail_like_forever(aa, monkeypatch):
    import config
    import xano
    monkeypatch.setattr(config, "VENDOR_YEAR_ASSISTANT", True)
    monkeypatch.setattr(config, "BETA_AUDIENCE", "forever")
    PAYMENTS[401] = [YEAR]
    aa.clear_cache()
    assert xano.beta_member(vend(401)) is True


def test_flag_off_beta_member_unchanged_and_reads_nothing(aa, monkeypatch):
    import config
    import xano
    monkeypatch.setattr(config, "VENDOR_YEAR_ASSISTANT", False)
    monkeypatch.setattr(config, "BETA_AUDIENCE", "forever")
    monkeypatch.setattr(aa, "payments_for", lambda uid: (_ for _ in ()).throw(AssertionError("read")))
    aa.clear_cache()
    assert xano.beta_member(vend(402)) is False
    assert xano.beta_member({"id": 1, "forever_access_purchased": True}) is True
    monkeypatch.setattr(config, "BETA_AUDIENCE", "paid")
    assert xano.beta_member(vend(403)) is True            # the existing "paid" audience still works


def test_flag_on_other_accounts_stay_light_and_never_read_the_log(aa, monkeypatch):
    import config
    import xano
    monkeypatch.setattr(config, "VENDOR_YEAR_ASSISTANT", True)
    monkeypatch.setattr(config, "BETA_AUDIENCE", "forever")
    monkeypatch.setattr(aa, "payments_for", lambda uid: (_ for _ in ()).throw(AssertionError("read")))
    aa.clear_cache()
    assert xano.beta_member(vend(411, vendor=False)) is False          # a couple on a plan
    free = vend(412); free["date_until_access"] = None
    assert xano.beta_member(free) is False                              # a free vendor
    assert xano.beta_member({"id": 413, "forever_access_purchased": True}) is True


def test_flag_on_short_plan_vendor_is_light_and_unreadable_log_is_light(aa, monkeypatch):
    import config
    import xano
    monkeypatch.setattr(config, "VENDOR_YEAR_ASSISTANT", True)
    monkeypatch.setattr(config, "BETA_AUDIENCE", "forever")
    PAYMENTS[421] = [(CUT + dt.timedelta(days=2), "4 weeks")]
    aa.clear_cache()
    assert xano.beta_member(vend(421)) is False
    monkeypatch.setattr(aa, "payments_for", lambda uid: (_ for _ in ()).throw(RuntimeError("down")))
    aa.clear_cache()
    assert xano.beta_member(vend(422)) is False


@pytest.mark.parametrize("pays,vendor", [([YEAR], True), ([YEAR], False), ([(CUT + dt.timedelta(days=2), "4 weeks")], True),
                                         ([], True), ([YEAR, (CUT + dt.timedelta(days=5), "1 week")], True)])
def test_both_gates_agree_never_entitled_with_the_light_assistant(aa, monkeypatch, pays, vendor):
    """With the flag on: whenever the verdict says entitled BECAUSE of the vendor year, full detail must be on too."""
    import config
    import xano
    monkeypatch.setattr(config, "VENDOR_YEAR_ASSISTANT", True)
    monkeypatch.setattr(config, "BETA_AUDIENCE", "forever")
    u = vend(430, vendor=vendor)
    PAYMENTS[430] = pays
    aa.clear_cache()
    entitled = aa.has_assistant(u)
    aa.clear_cache()
    full = xano.beta_member(u)
    year = aa.vendor_year_active(u)
    assert (not year) or (entitled and full)           # a vendor-year holder: verdict yes AND full detail
    if entitled and not full:                          # entitled only by an existing rule (e.g. no-payment path), never the year
        assert not year
