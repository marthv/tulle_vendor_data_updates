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
