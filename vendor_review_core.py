"""Vendor-submission review: the shared core used by BOTH the admin dash tab (vendor_review_tab.py) and the Tulle Bot
Slack buttons (slack_qa/vendor_review.py).

Pure Python (requests + stdlib, no Streamlit, no Slack), so it runs in either Railway service.

THE ONE WRITE
-------------
send_update() is the only function in this module (and in both front ends) that can change data. It calls Xano
ep252 (POST vendor_admin/submission_update), which patches ONLY status / reviewed_by / reviewed_at / review_note on one
vendor_submission row. It never touches the payload and never touches live pricing tables. 'applied' is NOT offered
here: copying an approved change into the live tables stays a deliberate manual step.

  VENDOR_REVIEW_DRY_RUN   defaults to ON (fail closed: only 0/false/no/off turns it off). Dry run = log what would be
                          sent (secret redacted) and return; no network call at all.
  VENDOR_REVIEW_ENABLED   kill switch for writes, default ON here; the Slack side has its own switch, default OFF.

The secret (ANALYTICS_EXPORT_SECRET) is read here only, passed to Xano as an input, and never logged, returned or
rendered: every log line and return value carries "[secret]" instead.
"""
from __future__ import annotations

import json
import logging
import os
import re
import threading
import time
from datetime import datetime, timezone
from pathlib import Path

import requests

log = logging.getLogger("vendor_review")

# Vendor Portal API group (id 13). 404s here almost always mean the wrong base.
DEFAULT_BASE = "https://xqtb-2ma7-ijfy.n7e.xano.io/api:BjliGATR"
DEFAULT_FILE_BASE = "https://xqtb-2ma7-ijfy.n7e.xano.io"
REDACTED = "[secret]"

DECISIONS = ("approved", "rejected")          # what a click may set
UNDO_FROM = ("approved", "rejected")          # statuses an undo may reset to pending
STATUSES = ("pending", "approved", "rejected", "applied", "withdrawn")
SENDABLE = ("pending", "approved", "rejected")   # 'applied' is deliberately never sent from here
REVIEW_KINDS = ("business_profile", "venue_intel")   # kinds the Slack bot cards; the dash shows every kind
KIND_LABEL = {"business_profile": "Business page edit", "venue_intel": "Venue intel",
              "sign_up": "Sign-up"}
NOTE_MAX = 500

_LABELS_PATH = Path(__file__).resolve().parent / "vendor_review_labels.json"


# --- settings (read at call time so a Railway variable change / test monkeypatch takes effect) ---------------------
def _s(name: str, default: str = "") -> str:
    v = os.environ.get(name)
    return default if v is None or v.strip() == "" else v.strip()


def _flag(name: str, default: bool) -> bool:
    v = os.environ.get(name)
    if v is None or v.strip() == "":
        return default
    return v.strip().lower() in ("1", "true", "yes", "on")


def vendor_base() -> str:
    return _s("XANO_VENDOR_BASE", DEFAULT_BASE).rstrip("/")


def file_base() -> str:
    return _s("XANO_FILE_BASE", DEFAULT_FILE_BASE).rstrip("/")


def secret() -> str:
    return _s("ANALYTICS_EXPORT_SECRET")


def dry_run() -> bool:
    """FAIL CLOSED: only an explicit 0/false/no/off turns dry run off. A typo ("O", "flase") stays dry."""
    v = os.environ.get("VENDOR_REVIEW_DRY_RUN")
    return not (v is not None and v.strip().lower() in ("0", "false", "no", "off"))


def writes_enabled() -> bool:
    return _flag("VENDOR_REVIEW_ENABLED", True)


def claim_picker_enabled() -> bool:
    """The 'which Tulle page is this business?' picker in the dash. ON unless VENDOR_REVIEW_CLAIM_PICKER=0."""
    return _flag("VENDOR_REVIEW_CLAIM_PICKER", True)


LINK_RE = re.compile(r"V[0-9]+")                      # always used with .fullmatch
NEEDS_PAGE = "Choose the Tulle page for this business, or 'no page yet', in the admin dash before approving."


def check_link(link) -> str:
    """'' if `link` is a sendable claim link (None = not sent, 'none' = clear, 'V123' = link), else a plain reason."""
    if link is None:
        return ""
    if not isinstance(link, str) or not (link == "none" or LINK_RE.fullmatch(link)):
        return "That isn't a Tulle page id (it should look like V123)."
    return ""


def decisions_log_path() -> Path:
    return Path(_s("STATE_DIR", ".")) / "vendor_review_decisions.jsonl"


def redact(text) -> str:
    """Remove the secret from any text before it is logged, returned or shown."""
    t = str(text)
    sec = secret()
    return t.replace(sec, REDACTED) if sec else t


# --- reading ---------------------------------------------------------------------------------------------------------
def load_labels() -> dict:
    try:
        return json.loads(_LABELS_PATH.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {"categories": []}


def fetch_queue(status: str | None = None, *, get=None, timeout: int = 30) -> dict | None:
    """GET vendor_admin/queue (ep249). Returns {"accounts","claims","submissions","messages"} or None on any failure.
    A read: safe in dry run."""
    get = get or requests.get
    params = {"secret": secret()}
    if status:
        params["status"] = status
    try:
        r = get(f"{vendor_base()}/vendor_admin/queue", params=params, timeout=timeout)
        if getattr(r, "status_code", 200) != 200:
            log.warning("vendor_admin/queue -> HTTP %s", r.status_code)
            return None
        return parse_queue(r.json())
    except Exception as e:  # noqa: BLE001 - never let the secret travel inside an exception message
        log.warning("vendor_admin/queue failed: %s", type(e).__name__)
        return None


def parse_queue(raw) -> dict | None:
    if not isinstance(raw, dict):
        return None
    subs = [s for s in (raw.get("submissions") or []) if isinstance(s, dict) and s.get("id") is not None]
    accts = {a.get("id"): a for a in (raw.get("accounts") or []) if isinstance(a, dict)}
    return {"accounts": accts, "claims": raw.get("claims") or [], "submissions": subs,
            "messages": raw.get("messages") or []}


def find_submission(queue: dict | None, submission_id) -> dict | None:
    try:
        sid = int(submission_id)
    except (TypeError, ValueError):
        return None
    for s in (queue or {}).get("submissions") or []:
        if s.get("id") == sid:
            return s
    return None


def fresh_submission(submission_id, *, get=None) -> tuple[dict | None, str]:
    """Re-read the row right before a decision. Returns (row, "") or (None, reason)."""
    q = fetch_queue(get=get)
    if q is None:
        return None, "I couldn't read the review queue just now. Nothing was changed; try again in a minute."
    row = find_submission(q, submission_id)
    if row is None:
        return None, f"Submission #{submission_id} isn't in the queue any more. Nothing was changed."
    return row, ""


def ms_to_dt(v):
    try:
        v = float(v)
    except (TypeError, ValueError):
        return None
    if v <= 0:
        return None
    return datetime.fromtimestamp(v / 1000.0, tz=timezone.utc)


def fmt_dt(v, fmt: str = "%Y-%m-%d %H:%M UTC") -> str:
    d = ms_to_dt(v)
    return d.strftime(fmt) if d else "-"


def file_url(f) -> str:
    """Public link to an uploaded Xano file object ({"path": "/vault/..."}); '' when there is none."""
    path = (f or {}).get("path") if isinstance(f, dict) else ""
    if not path or not isinstance(path, str):
        return ""
    return path if path.startswith("http") else file_base() + (path if path.startswith("/") else "/" + path)


# --- the decision rules -----------------------------------------------------------------------------------------------
def check_decision(row: dict | None, action: str, note: str = "", link=None) -> str:
    """'' if the click may go ahead, otherwise a plain-English reason. action: approve | reject | undo | link.
    `link` (claim link: None / 'none' / 'V123') is only allowed with approve, or with 'link' on an approved row."""
    if row is None:
        return "That submission isn't in the queue any more."
    status = row.get("status")
    why = check_link(link)
    if why:
        return why
    if link is not None:
        if action not in ("approve", "link"):
            return "A Tulle page can only be linked when approving."
        if row.get("kind") != "business_profile":
            return "A Tulle page can only be linked to a business profile."
    if action == "approve" and row.get("kind") == "business_profile" and link is None and status == "pending":
        return NEEDS_PAGE                                    # a business profile is never approved without a page choice
    if action == "link":
        if link is None:
            return "Choose a Tulle page (or none) to link."
        if status == "applied":
            return f"Submission #{row.get('id')} is already applied to live data, so its link can't be changed from here."
        if status != "approved":
            return f"Submission #{row.get('id')} is {status}; a page can only be linked on an approved profile."
        return ""
    if action in ("approve", "reject"):
        if status != "pending":
            by = f" by {row['reviewed_by']}" if row.get("reviewed_by") else ""
            return f"Submission #{row.get('id')} is already {status}{by}, so nothing was changed."
        if action == "reject" and not (note or "").strip():
            return "A short reason is needed to reject, because the vendor sees it."
        return ""
    if action == "undo":
        if status not in UNDO_FROM:
            return f"Submission #{row.get('id')} is {status}, so there is nothing to undo."
        return ""
    return f"Unknown action '{action}'."


ACTION_STATUS = {"approve": "approved", "reject": "rejected", "undo": "pending", "link": "approved"}


_LOCKS: dict[int, threading.Lock] = {}
_LOCKS_GUARD = threading.Lock()


def _lock_for(sid: int) -> threading.Lock:
    with _LOCKS_GUARD:
        return _LOCKS.setdefault(sid, threading.Lock())


def decide(submission_id, action: str, actor: str, note: str = "", *, get=None, post=None,
           source: str = "dash", link_vendor_id: str | None = None) -> dict:
    """Re-read the row, check the rule, then (one call) send_update. Returns
    {"ok": bool, "changed": bool, "dry_run": bool, "message": str, "row": dict|None}.
    A per-submission lock makes a double click in this process a no-op for the second click."""
    try:
        sid = int(submission_id)
    except (TypeError, ValueError):
        return {"ok": False, "changed": False, "dry_run": dry_run(), "message": "Bad submission id.", "row": None}
    with _lock_for(sid):
        row, why = fresh_submission(sid, get=get)
        if why:
            return {"ok": False, "changed": False, "dry_run": dry_run(), "message": why, "row": None}
        why = check_decision(row, action, note, link_vendor_id)
        if why:
            return {"ok": False, "changed": False, "dry_run": dry_run(), "message": why, "row": row}
        new = ACTION_STATUS[action]
        # ep252 clears review_note whenever it is empty on pending / approved, so a link-only change re-sends the note
        # that is already on the row (the vendor's text is unchanged); everything else always sends its own note.
        send_note = (row.get("review_note") or "") if action == "link" else (note if action == "reject" else (note or ""))
        res = send_update(sid, new, actor, send_note, post=post, before=row.get("status"), source=source,
                          link_vendor_id=link_vendor_id, before_link=row.get("vendor_id") or "")
        res["row"] = row
        return res


# --- THE ONE WRITE ----------------------------------------------------------------------------------------------------
def send_update(submission_id, status: str, actor: str, review_note: str | None = None, *, post=None,
                before: str | None = None, source: str = "dash", timeout: int = 30,
                link_vendor_id: str | None = None, before_link: str | None = None) -> dict:
    """The only data-changing call. POST vendor_admin/submission_update (ep252).

    Honours VENDOR_REVIEW_DRY_RUN (default ON: nothing is sent) and VENDOR_REVIEW_ENABLED (kill switch). Every attempt,
    real or dry, is appended to the decisions log (who, when, id, from, to, note, dry_run, ok) with the secret redacted.
    """
    out = {"ok": False, "changed": False, "dry_run": dry_run(), "message": "", "request": None}
    if status not in SENDABLE:
        out["message"] = f"Status '{status}' can't be set from here."
        return out
    try:
        sid = int(submission_id)
    except (TypeError, ValueError):
        out["message"] = "Bad submission id."
        return out
    note = None if review_note is None else str(review_note).strip()[:NOTE_MAX]
    actor = (str(actor or "").strip() or "unknown")[:120]
    why = check_link(link_vendor_id)                       # refused before any request, dry run included
    if not why and link_vendor_id is not None and status != "approved":
        why = "A Tulle page can only be linked when approving."
    if why:
        out["message"] = why
        return out
    body = {"submission_id": sid, "status": status, "actor": actor}
    if note is not None:
        body["review_note"] = note
    if link_vendor_id is not None:
        body["link_vendor_id"] = link_vendor_id
    link = (before_link or "", link_vendor_id) if link_vendor_id is not None else None
    out["request"] = dict(body, secret=REDACTED)          # what a human may see; the real body is built below

    if not writes_enabled():
        out["message"] = "Vendor review writes are switched off (VENDOR_REVIEW_ENABLED=0). Nothing was changed."
        _record(sid, before, status, actor, note, source, out, link)
        return out
    if out["dry_run"]:
        out["ok"] = True
        extra = f" and link it to {link_vendor_id}" if link_vendor_id not in (None, "none") else (
            " and clear its Tulle page link" if link_vendor_id == "none" else "")
        out["message"] = f"DRY RUN: would set submission #{sid} to {status}{extra} as {actor}. Nothing was changed."
        log.info("DRY RUN vendor_admin/submission_update %s", json.dumps(out["request"]))
        _record(sid, before, status, actor, note, source, out, link)
        return out
    if not secret():
        out["message"] = "The Xano review secret isn't configured here (ANALYTICS_EXPORT_SECRET). Nothing was changed."
        _record(sid, before, status, actor, note, source, out, link)
        return out

    post = post or requests.post
    real = dict(body, secret=secret())
    last = "no response"
    for i in range(3):
        try:
            r = post(f"{vendor_base()}/vendor_admin/submission_update", json=real, timeout=timeout)
            code = getattr(r, "status_code", 200)
            if code == 200:
                out.update(ok=True, changed=True, message=f"Submission #{sid} is now {status}.")
                break
            if code < 500:
                last = f"HTTP {code}"
                try:                                   # show the server's own reason (e.g. "That Tulle page is already linked ...")
                    msg = r.json().get("message")
                    if isinstance(msg, str) and msg.strip():
                        last = msg.strip()[:300]
                except Exception:  # noqa: BLE001
                    pass
                break
            last = f"HTTP {code}"
        except Exception as e:  # noqa: BLE001 - exception text can carry the URL/body; keep only the type
            last = type(e).__name__
        if i < 2:
            time.sleep(1.5 * (i + 1))
    if not out["ok"]:
        out["message"] = f"The change was NOT saved ({redact(last)}). Check the row before trying again."
    log.info("vendor_admin/submission_update #%s -> %s ok=%s", sid, status, out["ok"])
    _record(sid, before, status, actor, note, source, out, link)
    return out


def _record(sid, before, after, actor, note, source, out, link=None) -> None:
    rec = {"at": datetime.now(timezone.utc).isoformat(timespec="seconds"), "submission_id": sid, "from": before,
           "to": after, "actor": actor, "note": note, "source": source, "dry_run": bool(out.get("dry_run")),
           "ok": bool(out.get("ok")), "changed": bool(out.get("changed"))}
    if link:                                              # (old link, new link): "" / "none" both mean no link
        rec["link_from"] = link[0] or "none"
        rec["link_to"] = link[1]
    try:
        p = decisions_log_path()
        p.parent.mkdir(parents=True, exist_ok=True)
        with p.open("a", encoding="utf-8") as f:
            f.write(redact(json.dumps(rec, ensure_ascii=False)) + "\n")
    except OSError:
        log.warning("decisions log not writable")
    log.info("vendor_review decision %s", redact(json.dumps(rec, ensure_ascii=False)))


def read_decisions(limit: int = 200) -> list[dict]:
    try:
        lines = decisions_log_path().read_text(encoding="utf-8").splitlines()[-limit:]
    except OSError:
        return []
    out = []
    for ln in reversed(lines):
        try:
            out.append(json.loads(ln))
        except ValueError:
            continue
    return out


# --- readable submissions ---------------------------------------------------------------------------------------------
def _money(n) -> str:
    try:
        return f"${float(n):,.0f}"
    except (TypeError, ValueError):
        return ""


def _opt_label(options: list, key) -> str:
    for o in options or []:
        if o.get("key") == key:
            return o.get("label") or str(key)
    return str(key)


def answer_lines(answers: dict | None, labels: dict | None = None) -> list[tuple[str, list[tuple[str, str]]]]:
    """[(category title, [(question label, answer text), ...]), ...] for a venue_intel payload's answers."""
    labels = labels or load_labels()
    out = []
    answers = answers if isinstance(answers, dict) else {}
    seen_cats = set()
    for cat in labels.get("categories", []):
        a = answers.get(cat["key"])
        if not isinstance(a, dict):
            continue
        seen_cats.add(cat["key"])
        rows = []
        for q in cat.get("questions", []):
            if q["key"] not in a:
                continue
            v = a[q["key"]]
            if isinstance(v, list):
                txt = ", ".join(_opt_label(q.get("options"), x) for x in v)
            elif isinstance(v, (int, float)) and not isinstance(v, bool):
                txt = str(v)
            else:
                txt = _opt_label(q.get("options"), v)
            rows.append((q["label"], txt or "-"))
        if rows:
            out.append((cat["title"], rows))
    for k, a in answers.items():                 # a category this build has no label for: show it raw, never drop it
        if k not in seen_cats:
            out.append((str(k), [(str(kk), str(vv)) for kk, vv in (a.items() if isinstance(a, dict) else [("value", a)])]))
    return out


def describe(sub: dict, account: dict | None = None, labels: dict | None = None) -> dict:
    """A readable view of one submission: {"title", "kind", "sections": [(heading, [(label, text)])], "links": [(label, url)]}.
    Never raises on a malformed payload."""
    labels = labels or load_labels()
    p = sub.get("payload") if isinstance(sub.get("payload"), dict) else {}
    kind = sub.get("kind") or "?"
    sections: list = []
    links: list = []
    acct = account or {}
    who = [("Account", " - ".join(x for x in (acct.get("contact_name"), acct.get("company")) if x) or "-")]
    sections.append(("Submitted by", who))
    title = KIND_LABEL.get(kind, kind)
    if kind == "business_profile":
        title = f"{p.get('name') or 'Business'} (business page edit)"
        where = ", ".join(x for x in (p.get("city"), p.get("state")) if x)
        rows = [("Name", p.get("name") or "-"), ("Category", p.get("category") or "-"), ("Where", where or "-"),
                ("Website", p.get("website") or "-"), ("Instagram", p.get("instagram") or "-"),
                ("Bio", p.get("bio") or "-")]
        for key, lab, mk in (("years_in_business", "Years in business", "years"), ("weddings_done", "Weddings done", "weddings"),
                             ("typical_guests", "Typical guests", "guests")):
            if p.get(key):
                rows.append((lab, _opt_label(labels.get(mk), p[key])))
        if p.get("travels_to"):
            rows.append(("Travels to", str(p["travels_to"])))
        if isinstance(p.get("specialties"), list) and p["specialties"]:
            rows.append(("Specialties", ", ".join(str(_opt_label(labels.get("specialties"), k)) for k in p["specialties"]
                                                  if isinstance(k, str))))
        sections.append(("Business", rows))
        if p.get("website"):
            links.append(("Website", p["website"]))
        pr = p.get("pricing")
        if isinstance(pr, dict):
            basis = _opt_label(labels.get("pricing_bases"), pr.get("basis"))
            prow = [("Basis", basis), ("Starting price", _money(pr.get("starting_price")) or "-"), ("Year", str(pr.get("year") or "-"))]
            if pr.get("typical_low") or pr.get("typical_high"):
                prow.append(("Most couples pay", f"{_money(pr.get('typical_low')) or '?'} to {_money(pr.get('typical_high')) or '?'}"))
            if pr.get("note"):
                prow.append(("Note", str(pr["note"])))
            sections.append(("Pricing", prow))
            if pr.get("guide_link"):
                links.append(("Pricing guide (link)", str(pr["guide_link"])))
            u = file_url(pr.get("guide_file"))
            if u:
                links.append(("Pricing guide (file)", u))
        m = p.get("matched")
        # The vendor_id column holds the reviewer's choice once a profile is approved (ep252 requires one); before that it
        # can only be the vendor's own sign-up pick, copied forward. Label it for what it is in each state.
        decided = sub.get("status") in ("approved", "applied")
        page_label = "Linked Tulle page (chosen by a reviewer)" if decided else "Page on this submission before review (the vendor's own pick, not verified)"
        sections.append(("Tulle page", [("Vendor's own pick at sign-up (not verified)", "none recorded" if not m else json.dumps(m, ensure_ascii=False)),
                                         (page_label, sub.get("vendor_id") or "none")]))
    elif kind == "venue_intel":
        v = p.get("venue") if isinstance(p.get("venue"), dict) else {}
        title = f"{v.get('name') or sub.get('vendor_id') or 'Venue'} (venue intel)"
        know = next((k for k in labels.get("knowledge", []) if k.get("key") == p.get("knowledge")), None)
        proof = p.get("proof") if isinstance(p.get("proof"), dict) else {}
        sections.append(("Venue", [("Venue", f"{v.get('name') or '-'} ({v.get('vendor_id') or sub.get('vendor_id') or '?'})"),
                                   ("State", v.get("state") or "-"),
                                   ("Knows the venue", f"{know['label']} ({know['sub']})" if know else str(p.get("knowledge") or "-"))]))
        prow = [("Event / tour month", proof.get("date") or "-")]
        sections.append(("Proof", prow))
        if proof.get("link"):
            links.append(("Proof link", str(proof["link"])))
        u = file_url(proof.get("file"))
        if u:
            links.append(("Proof photo", u))
        g = p.get("gate") or {}
        for head, rows in answer_lines(p.get("answers"), labels):
            sections.append((head, rows))
        sections.append(("Totals", [("Answers", f"{g.get('answers', '?')} across {g.get('categories', '?')} categories")]))
        tips = [t for t in (p.get("tips") or []) if isinstance(t, dict)]
        if tips:
            cat_title = {c["key"]: c["title"] for c in labels.get("categories", [])}
            sections.append(("Tips", [(f"{cat_title.get(t.get('category'), t.get('category'))} ({'credited' if t.get('credit') else 'anonymous'})",
                                       str(t.get("text") or "")) for t in tips]))
        tags = [t for t in (p.get("tags") or []) if isinstance(t, dict)]
        if tags:
            sections.append(("Tagged vendors", [(t.get("source", "?"), str(t.get("name") or "")) for t in tags]))
    else:
        title = f"{KIND_LABEL.get(kind, kind)} #{sub.get('id')}"
        sections.append(("Payload", [(str(k), json.dumps(v, ensure_ascii=False)[:400]) for k, v in p.items()]))
    return {"title": title, "kind": kind, "sections": sections, "links": links}


def short_summary(sub: dict, account: dict | None = None, labels: dict | None = None, max_lines: int = 14) -> str:
    """Plain text lines for a Slack card (no secrets, no raw JSON)."""
    d = describe(sub, account, labels)
    lines = []
    for head, rows in d["sections"]:
        if head in ("Submitted by", "Tulle page") or not rows:
            continue
        if sub.get("kind") == "venue_intel" and head not in ("Venue", "Proof", "Totals", "Tips"):
            continue                              # the card shows the gate counts; full answers are on the dash tab
        for lab, txt in rows:
            lines.append(f"{lab.rstrip('?')}: {txt}")
    return "\n".join(lines[:max_lines])


# --- claim picker (reads only; the save goes through decide()/send_update) ---------------------------------------------
def search_pages(q: str, kind: str, *, get=None, timeout: int = 15) -> list[dict]:
    """Candidates for 'which Tulle page is this?': venues -> vendor/venues/search, everything else -> vendor/network/businesses.
    Public GET reads. Returns [{vendor_id, name, state, category}]. Never writes."""
    q = (q or "").strip()
    if len(q) < 2:
        return []
    get = get or requests.get
    path = "vendor/venues/search" if kind == "venue_intel" else "vendor/network/businesses"
    try:
        r = get(f"{vendor_base()}/{path}", params={"q": q}, timeout=timeout)
        data = r.json() if getattr(r, "status_code", 200) == 200 else []
    except Exception:  # noqa: BLE001
        return []
    out = []
    for it in data if isinstance(data, list) else []:
        if not isinstance(it, dict):
            continue
        if it.get("source") not in (None, "tulle"):
            continue                                # 'preferred' rows are not Tulle pages yet
        vid = it.get("vendor_id") or it.get("Vendor_ID") or it.get("key")
        if vid:
            out.append({"vendor_id": str(vid), "name": it.get("name") or it.get("Name") or "",
                        "state": it.get("state") or it.get("State") or "", "category": it.get("category") or it.get("Category") or ""})
    return out
