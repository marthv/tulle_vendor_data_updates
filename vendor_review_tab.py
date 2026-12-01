"""Vendor review tab for the Tulle admin dash (owner 2026-12-01; replaces the retired Vendor Portal tab).

    from vendor_review_tab import render_vendor_review_tab
    with tab_vr:
        render_vendor_review_tab(user_email)

Reads the queue from Xano ep249 and records decisions through vendor_review_core.send_update (ep252), the single write,
which is a DRY RUN until VENDOR_REVIEW_DRY_RUN=0. Approve/Reject only RECORD a decision and a note the vendor sees; they
never publish anything to the live pricing tables. 'applied' is not offered here.

Widget keys are all prefixed `vrev_` (Streamlit keys are global across tabs; `vp_*` belongs to Venue Pricing).
"""
from __future__ import annotations

import streamlit as st

import vendor_review_core as core

STATUS_LABEL = {"pending": "Pending review", "approved": "Approved (not yet applied)", "rejected": "Rejected",
                "applied": "Applied to live data", "withdrawn": "Withdrawn by the vendor"}


@st.cache_data(ttl=30, show_spinner=False)
def _load():
    return core.fetch_queue(timeout=8)


def _md_esc(v) -> str:
    """Vendor-typed text used inside a Markdown context (expander titles, captions): escape every Markdown control char."""
    out = []
    for ch in str(v if v is not None else ""):
        out.append("\\" + ch if ch in "\\`*_{}[]()#+-.!<>|~$:" else ch)
    return "".join(out).replace("\n", " ")


def filter_submissions(subs: list[dict], kinds: list[str] | None, statuses: list[str] | None) -> list[dict]:
    out = [s for s in subs if (not kinds or s.get("kind") in kinds) and (not statuses or s.get("status") in statuses)]
    return sorted(out, key=lambda s: s.get("created_at") or 0, reverse=True)


def _render_submission(sub: dict, account: dict | None, labels: dict, actor: str) -> None:
    d = core.describe(sub, account, labels)
    for head, rows in d["sections"]:
        st.markdown(f"**{head}**")
        for lab, txt in rows:
            st.text(f"{lab.rstrip('?')}: {txt}")          # plain text: vendor-typed values are never rendered as Markdown
    if d["links"]:
        st.markdown("**Links for the reviewer**")
        for lab, url in d["links"]:
            if str(url).lower().startswith(("http://", "https://")):
                st.link_button(str(lab), str(url))
            else:
                st.text(f"{lab}: {url}")
    if sub.get("status") != "pending" and (sub.get("reviewed_by") or sub.get("review_note")):
        st.text(f"Decision: {STATUS_LABEL.get(sub.get('status'), sub.get('status'))} by {sub.get('reviewed_by') or '-'} "
                f"at {core.fmt_dt(sub.get('reviewed_at'))}" + (f". Note the vendor sees: {sub['review_note']}" if sub.get("review_note") else ""))


def _after(res: dict) -> None:
    if res.get("ok") and res.get("changed"):
        st.cache_data.clear()
        st.success(res["message"])
    elif res.get("ok"):
        st.info(res["message"])                    # dry run: nothing changed, so no refresh
    else:
        st.error(res.get("message") or "Not saved.")


def _claim_picker(sub: dict) -> None:
    """DESIGN ONLY: pick the existing Tulle page this business belongs to. Hidden unless VENDOR_REVIEW_CLAIM_PICKER=1,
    and saving needs the Xano change in docs/vendor_review_design.md (ep252 accepting vendor_id)."""
    if not core.claim_picker_enabled() or sub.get("kind") != "business_profile":
        return
    st.markdown("**Which Tulle page is this business?** (design preview: searching works, saving does not exist yet)")
    q = st.text_input("Search by name", value=(sub.get("payload") or {}).get("name") or "", key=f"vrev_q_{sub['id']}")
    hits = core.search_pages(q, sub.get("kind"))
    for h in hits:
        st.text(f"{h['name']} - {h['vendor_id']} ({h['state']}, {h['category']})")
    if not hits:
        st.caption("No match. A page can only be linked to one business account.")


def render_vendor_review_tab(user_email: str = "") -> None:
    labels = core.load_labels()
    actor = f"dash:{user_email or 'unknown'}"
    st.subheader("Vendor review")
    if core.dry_run():
        st.warning("DRY RUN is on: Approve / Reject / Undo are logged but change nothing in Xano. "
                   "Set VENDOR_REVIEW_DRY_RUN=0 on this service to make decisions real.")
    st.caption("Approving records a decision and a note. It does not copy anything into live pricing; that stays a manual step.")
    # Streamlit runs every tab's code on every page load. Nothing is fetched from Xano until someone asks for it here,
    # so this tab can never slow down or break the other tabs.
    if not st.session_state.get("vrev_open"):
        if st.button("Load the review queue", key="vrev_load", type="primary"):
            st.session_state["vrev_open"] = True
        else:
            return
    if st.button("Refresh", key="vrev_refresh"):
        _load.clear()
    q = _load()
    if q is None:
        st.error("Couldn't read the vendor review queue (Xano). Check ANALYTICS_EXPORT_SECRET and the Xano vendor group.")
        return
    subs, accounts = q["submissions"], q["accounts"]
    kinds_all = sorted({s.get("kind") for s in subs if s.get("kind")})
    c1, c2 = st.columns(2)
    kinds = c1.multiselect("Kind", kinds_all, default=[k for k in kinds_all if k in core.REVIEW_KINDS] or kinds_all, key="vrev_kind")
    pending_view, history_view = st.tabs(["Pending", "History"])

    with pending_view:
        todo = filter_submissions(subs, kinds, ["pending"])
        st.caption(f"{len(todo)} waiting")
        if not todo:
            st.info("Nothing waiting.")
        for s in todo:
            acct = accounts.get(s.get("vendor_account_id"))
            try:
                d = core.describe(s, acct, labels)
            except Exception as e:  # noqa: BLE001 - one malformed submission must not hide the rest
                st.error(f"Submission #{s.get('id')} could not be shown ({type(e).__name__}). Open it in Xano.")
                continue
            with st.expander(f"#{s['id']} - {_md_esc(d['title'])} - {core.fmt_dt(s.get('created_at'))}", expanded=False):
                _render_submission(s, acct, labels, actor)
                _claim_picker(s)
                note = st.text_area("Note (required to reject; the vendor sees it)", key=f"vrev_note_{s['id']}", max_chars=core.NOTE_MAX)
                b1, b2, _ = st.columns([1, 1, 4])
                if b1.button("Approve", key=f"vrev_ok_{s['id']}", type="primary"):
                    _after(core.decide(s["id"], "approve", actor, note, source="dash"))
                if b2.button("Reject", key=f"vrev_no_{s['id']}"):
                    _after(core.decide(s["id"], "reject", actor, note, source="dash"))

    with history_view:
        statuses = st.multiselect("Status", list(STATUS_LABEL), default=["approved", "rejected", "applied"], key="vrev_status")
        done = filter_submissions(subs, kinds, statuses)
        st.caption(f"{len(done)} shown")
        for s in done:
            acct = accounts.get(s.get("vendor_account_id"))
            try:
                d = core.describe(s, acct, labels)
            except Exception as e:  # noqa: BLE001
                st.error(f"Submission #{s.get('id')} could not be shown ({type(e).__name__}). Open it in Xano.")
                continue
            with st.expander(f"#{s['id']} - {_md_esc(d['title'])} - {STATUS_LABEL.get(s.get('status'), s.get('status'))}", expanded=False):
                _render_submission(s, acct, labels, actor)
                if s.get("status") in core.UNDO_FROM and st.button("Undo (set back to pending)", key=f"vrev_undo_{s['id']}"):
                    _after(core.decide(s["id"], "undo", actor, "", source="dash"))
        log = core.read_decisions(50)
        if log:
            st.markdown("**Recent clicks (this service's log, dry runs included)**")
            st.dataframe([{k: r.get(k) for k in ("at", "submission_id", "from", "to", "actor", "dry_run", "ok", "source")} for r in log],
                         use_container_width=True, hide_index=True)
