"""Cohorts tab: internal account 40131 never counts; ordinary payers do (Xano is faked, no network)."""
import sys
from pathlib import Path

from streamlit.testing.v1 import AppTest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import cohorts  # noqa: E402


def row(uid, paid, hub):
    return dict(id=uid, role="user", total_amount_paid=paid, total_payments=1,
                total_vendor_views=3, total_pdf_views=2, hub_key=hub,
                Wedding_Budget=30000, Wedding_Guest_Count=100, How_did_you_hear_about_us="Google",
                venue_customization=None, Planning_Phase="Researching", Age_Range="25-34",
                signup_at=1_790_000_000_000, last_active_at=1_790_100_000_000)


def app():
    import cohorts as c
    c.render_cohorts_tab("http://xano.invalid")


def test_internal_user_40131_is_not_counted(monkeypatch):
    def fake_xget(url, **_):
        if "analytics_users_export" in url:
            return {"items": [row(40131, 60, "austin"), row(999001, 45, "dallas")]}
        return {"items": [{"hub_key": "dallas", "vendor_count": 5}]}

    monkeypatch.setattr(cohorts, "_xget", fake_xget)
    cohorts.load_users.clear()
    cohorts.load_hubs.clear()

    at = AppTest.from_function(app, default_timeout=30).run()
    assert not at.exception

    shown = {m.label: m.value for m in at.metric}
    assert shown["Signups"] == "1"
    assert shown["Revenue"] == "$45"
    assert shown["Payment rate"] == "100.00%"  # 1 payer of 1 signup
    assert shown["ARPU (per payer)"] == "$45.00"

    for group in cohorts._GROUP_OPTS:
        at.selectbox(key="co_gb").select(group).run()
        table = next(d.value for d in at.dataframe if "revenue_$" in d.value.columns)
        totals = table[["signups", "payers", "revenue_$"]].sum()
        assert totals.tolist() == [1, 1, 45], group

    cohorts.load_users.clear()
    cohorts.load_hubs.clear()
