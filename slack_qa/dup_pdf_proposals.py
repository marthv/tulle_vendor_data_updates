"""Exact-copy PDFs shown twice on one venue page: one proposal card per venue (owner brief 2026-12-08).

Table 10 now holds drive_md5 / drive_size / drive_file_id for nearly every row. When two or more rows of the SAME
listing (Vendor_ID) have the same non-empty drive_md5 and are both visible to couples (Show_PDF not false), a couple
sees the same file twice. This module finds those groups, picks the ONE copy to keep, and posts one card per venue
proposing to hide the others. The bot only proposes: the card has "Hide the extra copy" / "Leave as is" buttons and
nothing changes without an approver's click (same Approve / Reject machinery, audit log and store as every other card;
the card kind is "pdf_hide").

THE KEEP RULE (first match wins; written from the data, see dup_proposals/README in the decision folder):
  1. the copy labelled Primary (Current_Assignment) - the venue page's featured PDF and its label stay put;
  2. the copy with the most extracted pricing rows tied to it (tables 36/37/84/85/87/92/93 carry PDF_ID);
  3. the copy with the newest pricing year;
  4. the lowest row id (the oldest row).

HELD BACK FOR A PERSON (no card is posted; they are listed, never silently dropped):
  - a copy to hide has more extracted pricing rows than the kept copy (pricing tied to the copy that would be hidden);
  - hiding would leave the listing with no visible Primary PDF that it has now;
  - a copy to hide has no PDF_ID, or its PDF_ID is shared with another row (it cannot be addressed safely);
  - the pricing rows could not be read (never guessed).

THE WRITE: ep578's hide-only modes (proposed 2026-12-09, see .claude/xano_backups/ep578_PROPOSED_hide_only_2026-12-09.xs): hide_apply
hides the listed PDFs on ONE listing with no losers, through the same URL, secret, lock, table-72 backup rows and result shape
as a merge; hide_undo restores them (the merge's own undo refuses a record with no losers, so it cannot be used). Until that
endpoint version is live, an approve with PDF_HIDE_DRY_RUN off gets "doesn't know the hide-only mode yet" and nothing changes.
PDF_HIDE_DRY_RUN (on by default) means nothing is sent anywhere: approve only re-checks the live rows and says what it would
do. A reply never says a PDF was hidden unless the endpoint lists it in hide_pdf_ids. Hiding does not remove prices either way:
fn21 / fn54 ignore Show_PDF.

Behind DUP_PDF_PROPOSALS_SLACK (default off) and DUP_PDF_PROPOSALS_CHANNEL (no default).

AUTOMATIC HIDE (owner 2026-12-09), the ONE case the bot acts without a click, behind DUP_PDF_AUTO_HIDE (default OFF):
a pair that is a byte-for-byte identical copy (same md5, re-read from Drive at action time) of another PDF on the SAME listing,
with the same year label and the same number of extracted prices, nothing held back, no earlier card/decision/undo for the pair,
under the daily cap (DUP_PDF_AUTO_HIDE_DAILY_CAP, default 10). It goes through the same apply() as a click (re-read of the live rows,
Drive md5 re-read, ep578 hide_apply, table-72 backup row) and posts ONE card in the channel with an Undo button. PDF_HIDE_DRY_RUN
(on by default) makes it post "would hide" and write nothing. Everything less certain stays a proposal card needing a click.
"""
from __future__ import annotations

import logging
import re
import threading
import time
from datetime import datetime, timezone
from dataclasses import dataclass, field

import config
from cards import esc

log = logging.getLogger("slack_qa.dup_pdf_proposals")

TABLE = 10
EMPTY_MD5 = "d41d8cd98f00b204e9800998ecf8427e"
PRICE_TABLES = (36, 37, 84, 85, 87, 92, 93)      # all carry PDF_ID (36 is read by VENDOR_ID: no index on PDF_ID there)
MAX_COPIES = 4
KEY_PREFIX = "pdfdup:"
AUTO_SOURCE = "dup_pdf_auto"
_AUTO_LOCK = threading.Lock()


def visible(r: dict) -> bool:
    return r.get("Show_PDF") is not False


def md5_of(r: dict) -> str:
    m = str(r.get("drive_md5") or "").strip().lower()
    return m if re.fullmatch(r"[0-9a-f]{32}", m) and m != EMPTY_MD5 else ""


def is_primary(r: dict) -> bool:
    return str(r.get("Current_Assignment") or "").strip().lower() == "primary"


def newest_year(r: dict) -> int:
    ys = [int(y) for y in re.findall(r"(?<!\d)20[12345]\d(?!\d)", str(r.get("Year_of_Pricing") or ""))]
    return max(ys) if ys else 0


@dataclass
class Group:
    vendor_id: str
    md5: str
    rows: list[dict] = field(default_factory=list)       # the visible copies, lowest id first


def find_groups(rows: list[dict]) -> list[Group]:
    """Groups of 2+ VISIBLE rows with the same Vendor_ID and the same real md5. Rows with an empty md5, or hidden, never
    join a group; the same md5 under different venues is not a group."""
    by: dict[tuple, list[dict]] = {}
    for r in rows:
        vid, m = str(r.get("Vendor_ID") or "").strip(), md5_of(r)
        if vid and m and visible(r):
            by.setdefault((vid, m), []).append(r)
    out = [Group(v, m, sorted(rs, key=lambda x: int(x.get("id") or 0))) for (v, m), rs in by.items() if len(rs) > 1]
    return sorted(out, key=lambda g: (g.vendor_id, g.md5))


def choose_keep(group: Group, counts: dict[str, int]) -> tuple[dict, list[dict]]:
    """(the copy to keep, the copies to hide). counts = {PDF_ID: priced rows tied to it}."""
    def key(r):
        return (0 if is_primary(r) else 1, -counts.get(str(r.get("PDF_ID") or "").strip(), 0), -newest_year(r),
                int(r.get("id") or 0))
    ordered = sorted(group.rows, key=key)
    return ordered[0], ordered[1:]


def hold_reasons(group: Group, keep: dict, hide: list[dict], all_rows: list[dict], counts: dict[str, int] | None) -> list[str]:
    """Why a person should look first. [] = safe to propose."""
    why: list[str] = []
    if counts is None:
        return ["the extracted pricing rows could not be read, so what the copy carries is not known"]
    pid = lambda r: str(r.get("PDF_ID") or "").strip()      # noqa: E731
    ids = [pid(r) for r in all_rows if str(r.get("Vendor_ID") or "").strip() == group.vendor_id]
    for h in hide:
        if not pid(h):
            why.append(f"row {h.get('id')} has no PDF_ID, so it cannot be hidden by id")
        elif ids.count(pid(h)) > 1:
            why.append(f"{pid(h)} is shared by more than one row")
        if counts.get(pid(h), 0) > counts.get(pid(keep), 0):
            why.append(f"{pid(h) or h.get('id')} has {counts.get(pid(h), 0)} extracted pricing rows tied to it, the kept copy "
                       f"{counts.get(pid(keep), 0)}")
    if years_differ(keep, hide) and any(counts.get(pid(h), 0) != counts.get(pid(keep), 0) for h in hide):
        why.append("the copies carry different years and different numbers of extracted prices, so the prices may differ: "
                   "a person should check them first")
    hid = {int(h.get("id") or 0) for h in hide}
    vis = [r for r in all_rows if str(r.get("Vendor_ID") or "").strip() == group.vendor_id and visible(r)]
    if any(is_primary(r) for r in vis) and not any(is_primary(r) for r in vis if int(r.get("id") or 0) not in hid):
        why.append("hiding would leave the listing with no visible Primary PDF")
    return why


# --- the card ---------------------------------------------------------------------------------------------------------
def _link(r: dict) -> str:
    u = str(r.get("PDF_Link") or "").strip()
    return u if re.fullmatch(r"https?://[^\s<>|]+", u) else ""


def _line(r: dict) -> str:
    label = esc(r.get("Current_Assignment") or "PDF")
    bits = [label, esc(r.get("Year_of_Pricing") or "no year"), esc(r.get("PDF_ID") or f"row {r.get('id')}")]
    text = " · ".join(bits)
    u = _link(r)
    return f"<{u}|{text}>" if u else text


def _year_label(r: dict) -> str:
    return re.sub(r"\s+", " ", str(r.get("Year_of_Pricing") or "").strip().lower())


def years_differ(keep: dict, hide: list[dict]) -> bool:
    """True when the copies of the one file carry different Year_of_Pricing labels (review 2026-12-09: 6 of 15)."""
    return len({_year_label(r) for r in [keep] + list(hide)}) > 1


def snap(r: dict) -> dict:
    return {"row_id": int(r.get("id") or 0), "pdf_id": str(r.get("PDF_ID") or "").strip(), "link": str(r.get("PDF_Link") or "").strip(),
            "year": str(r.get("Year_of_Pricing") or ""), "assignment": str(r.get("Current_Assignment") or ""),
            "file_id": str(r.get("drive_file_id") or "")}


def build(group: Group, keep: dict, hide: list[dict], counts: dict[str, int]) -> dict:
    """Proposal fields (store.create arguments) for one venue."""
    name = str(group.rows[0].get("Name") or group.vendor_id)
    n = len(hide)
    what = (f"*{esc(name)}* ({group.vendor_id}) shows the same PDF file {n + 1} times to couples. Keep this one:\n"
            f"• {_line(keep)}\n"
            f"and hide the extra cop{'ies' if n != 1 else 'y'}:\n" + "\n".join(f"• {_line(h)}" for h in hide))
    why = (f"Same file (identical Drive md5) on {n + 1} visible rows of this listing. The kept copy is "
           + ("the Primary" if is_primary(keep) else "chosen by pricing rows, then year, then oldest row")
           + f"; {counts.get(str(keep.get('PDF_ID') or '').strip(), 0)} extracted pricing rows are tied to it.")
    if years_differ(keep, hide):
        why += ("\n:warning: *The copies are labelled with different years* (kept: "
                + esc(keep.get("Year_of_Pricing") or "no year") + "; to hide: "
                + esc(", ".join(str(h.get("Year_of_Pricing") or "no year") for h in hide))
                + "). It is the same file, but check the prices and which year couples should see before you hide anything.")
    steps = ("*Hide the extra copy* hides only the copy listed above (Show_PDF off; the row and its PDF are not deleted). "
             "Prices already read from a hidden copy stay in the venue's pricing, because the pricing code ignores Show_PDF. "
             "*Leave as is* closes this card and it is not proposed again.")
    return {"kind": "pdf_hide", "title": f"{esc(name)} ({group.vendor_id}): repeated PDF", "what": what, "why": why,
            "next_steps": steps, "key": f"{KEY_PREFIX}{group.vendor_id}:{group.md5[:12]}",
            "payload": {"vendor_id": group.vendor_id, "name": name, "md5": group.md5, "keep": snap(keep),
                        "hide": [snap(h) for h in hide]}}


# --- decide for the whole table ---------------------------------------------------------------------------------------
@dataclass
class Decision:
    group: Group
    keep: dict
    hide: list[dict]
    counts: dict
    held: list[str]


def auto_reasons(d: "Decision") -> list[str]:
    """Why a pair is NOT certain enough to hide without a click. [] = every automatic-hide condition holds (the md5 is re-read from
    Drive at action time by apply(); same listing and same md5 are what a Group is)."""
    if d.held:
        return list(d.held)
    why: list[str] = []
    pid = lambda r: str(r.get("PDF_ID") or "").strip()      # noqa: E731
    if years_differ(d.keep, d.hide):
        why.append("the copies carry different year labels")
    if any(d.counts.get(pid(h)) is None or d.counts.get(pid(h)) != d.counts.get(pid(d.keep)) for h in d.hide):
        why.append("the copies carry different numbers of extracted prices")
    if len(d.group.rows) != 1 + len(d.hide) or any(md5_of(r) != d.group.md5 for r in d.group.rows):
        why.append("the md5 is not the same on every copy")
    return why


def decide(rows: list[dict], price_counts) -> list[Decision]:
    """price_counts(vendor_id, [pdf_ids]) -> {pdf_id: n} or None when it could not be read."""
    out = []
    for g in find_groups(rows):
        if len(g.rows) > MAX_COPIES:
            held = [f"{len(g.rows)} copies, more than a card handles"]
            out.append(Decision(g, g.rows[0], g.rows[1:], {}, held))
            continue
        pids = [str(r.get("PDF_ID") or "").strip() for r in g.rows if str(r.get("PDF_ID") or "").strip()]
        try:
            counts = price_counts(g.vendor_id, pids)
        except Exception as e:  # noqa: BLE001
            log.warning("dup pdf: pricing rows unreadable for %s (%s)", g.vendor_id, type(e).__name__)
            counts = None
        keep, hide = choose_keep(g, counts or {})
        out.append(Decision(g, keep, hide, counts or {}, hold_reasons(g, keep, hide, rows, counts)))
    return out


def xano_price_counts(xano):
    """price_counts reader on the bot's read-only filtered search (tables 36 by VENDOR_ID, the rest by PDF_ID)."""
    import xano_search

    def read(vendor_id: str, pdf_ids: list[str]) -> dict[str, int]:
        c: dict[str, int] = {p: 0 for p in pdf_ids}
        for tid in PRICE_TABLES:
            col, vals = ("VENDOR_ID", [vendor_id]) if tid == 36 else ("PDF_ID", pdf_ids)
            if not vals:
                continue
            for r in xano_search.search(xano, tid, col, vals):
                p = str(r.get("PDF_ID") or "").strip()
                if p in c:
                    c[p] += 1
        return c
    return read


# --- posting ----------------------------------------------------------------------------------------------------------
class DupPdfProposals:
    def __init__(self, slack, xano, store=None, price_counts=None, clock=time.time):
        self.slack, self.xano = slack, xano
        self.store = store
        self.price_counts = price_counts or xano_price_counts(xano)
        self.clock = clock
        self._last = 0.0
        self.last_auto: list[str] = []

    def poll(self) -> list[str]:
        """Venues a card was posted for (automatic hides are in self.last_auto). Nothing unless a flag is on AND a channel is set;
        at most once per interval."""
        auto_on, cards_on = config.dup_pdf_auto_hide(), config.dup_pdf_slack()
        self.last_auto = []
        if not (auto_on or cards_on):
            return []
        channel = config.dup_pdf_channel()
        if not channel:
            return []
        now = self.clock()
        if self._last and now - self._last < config.dup_pdf_interval_h() * 3600:
            return []
        self._last = now
        try:
            rows, truncated = self.xano.rows(TABLE)
        except Exception as e:  # noqa: BLE001
            log.warning("dup pdf: table 10 unreadable (%s)", type(e).__name__)
            return []
        if truncated:                                  # a partly read table could miss a copy: no proposals from it
            log.warning("dup pdf: table 10 only partly read; no proposals this run")
            return []
        from interactions import post_proposal
        from proposals import Store
        store = self.store or Store()
        posted: list[str] = []
        for d in decide(rows, self.price_counts):
            if d.held:
                continue
            if config.dup_pdf_auto_hide() and not auto_reasons(d):      # kill switch re-read before every pair
                if self.auto_hide(d, store, channel):
                    self.last_auto.append(d.group.vendor_id)
                continue                                  # certain enough for the bot: never also a card
            if not cards_on or len(posted) >= config.dup_pdf_max_per_run():
                continue
            pr = build(d.group, d.keep, d.hide, d.counts)
            p = store.create(pr["kind"], pr["title"], pr["what"], pr["why"], pr["next_steps"], pr["payload"],
                             key=pr["key"], source="dup_pdf_proposals")
            if p is None:                              # already proposed, applied or answered: never again
                continue
            res = post_proposal(self.slack, store, channel, p, notify=True) if config.notify_gate(channel) else post_proposal(self.slack, store, channel, p)
            if res.get("ok"):
                posted.append(d.group.vendor_id)
            else:
                log.warning("dup pdf card for %s not posted: %s", d.group.vendor_id, res.get("error"))
        return posted

    # --- the one automatic action ------------------------------------------------------------------------------------
    def _blocked_by_history(self, store, key: str, dry: bool) -> bool:
        """Any earlier card or decision for this pair (pending, answered, rejected, dry run by a person, failed, undone ...) means a
        person has the pair: the bot never acts on it. Only the bot's OWN earlier would-hide (dry run) lets it go live later."""
        for q in store.by_key(key):
            if q.get("status") == "post_failed":
                continue
            if q.get("source") == AUTO_SOURCE and q.get("status") == "dry_run" and not dry:
                continue
            return True
        return False

    def auto_hide(self, d: "Decision", store, channel: str) -> bool:
        """Hide the extra copy of ONE qualifying pair, or do nothing. True = a record was made and its message posted."""
        import cards
        from interactions import post_proposal
        dry = config.pdf_hide_dry_run()
        pr = build(d.group, d.keep, d.hide, d.counts)
        key, payload = pr["key"], pr["payload"]
        if self._blocked_by_history(store, key, dry):
            return False
        # certain-or-nothing: re-read the live rows and Drive BEFORE any record exists (a failed read leaves no sticky record, the next scan retries)
        try:
            why = recheck(payload, live_rows(d.group.vendor_id)) or drive_md5_check(payload)
        except Exception as e:  # noqa: BLE001
            why = f"the live rows or Drive could not be read ({type(e).__name__})"
        if why:
            log.info("dup pdf auto-hide skipped %s: %s", key, why)
            return False
        with _AUTO_LOCK:                                   # the cap is claimed by creating the record, under one lock
            cap = config.dup_pdf_auto_hide_daily_cap()
            day = datetime.now(timezone.utc).strftime("%Y-%m-%d")
            if cap <= 0 or store.count_source_since(AUTO_SOURCE, day) >= cap:
                log.info("dup pdf auto-hide: today's cap of %s is used up", cap)
                return False
            if not config.dup_pdf_auto_hide():
                return False
            why_txt = ("Handled by Tulle Bot without a click because the file is byte-for-byte identical (same md5, read from Drive just now) to the kept copy "
                       "on the SAME venue listing, with the same year label and the same number of extracted prices. "
                       f"The kept copy has {d.counts.get(str(d.keep.get('PDF_ID') or '').strip(), 0)} extracted pricing rows.")
            steps = ("If the copy was hidden, the Undo button puts it back on the venue page (it restores the Show_PDF flag from the backup row). "
                     "Nothing is deleted, and prices already read from the copy stay in the venue's pricing.")
            p = store.create(pr["kind"], pr["title"], pr["what"], why_txt, steps, payload, key=key, source=AUTO_SOURCE, dry_run=dry)
        if p is None:
            return False
        pid = p["id"]
        p, why = store.transition(pid, {"pending"}, "applying", cards.AUTO_USER)
        if why:
            return False
        try:
            res = apply(payload, cards.AUTO_USER, pid, dry_run=dry)
        except Exception as e:  # noqa: BLE001
            log.exception("dup pdf auto-hide apply failed for %s", pid)
            res = {"ok": False, "unknown": True, "dry_run": False, "text": f"The automatic hide hit an error ({type(e).__name__}), so I can't tell whether it ran.",
                   "result": {}}
        to = "unknown" if res.get("unknown") else "failed" if not res.get("ok") else "dry_run" if res.get("dry_run") else "applied"
        store.transition(pid, {"applying"}, to, cards.AUTO_USER, result_text=res.get("text") or "", result=res.get("result") or {})
        store._log({"event": "auto_hide", "id": pid, "key": key, "vendor_id": d.group.vendor_id, "hide": [h.get("pdf_id") for h in payload["hide"]],
                    "keep": payload["keep"].get("pdf_id"), "outcome": to, "dry_run": dry})
        p = store.get(pid)
        if to in ("applied", "failed", "unknown") and config.notify_gate(channel):     # something happened (or needs a person): one mention
            res_post = post_proposal(self.slack, store, channel, p, notify=True)
        else:
            res_post = post_proposal(self.slack, store, channel, p)
        if not res_post.get("ok"):
            log.warning("dup pdf auto-hide message for %s not posted: %s", d.group.vendor_id, res_post.get("error"))
        return True


# --- at click time ----------------------------------------------------------------------------------------------------
def live_rows(vendor_id: str) -> list[dict]:
    """The listing's live table-10 rows (one filtered read). Tests replace this."""
    import xano_search
    from xano_ro import ReadOnlyXano
    return xano_search.search(ReadOnlyXano(cache_ttl=0), TABLE, "Vendor_ID", [vendor_id])


def recheck(payload: dict, rows: list[dict]) -> str | None:
    """None when the live rows are exactly what the card showed; else why not."""
    vid, md5 = payload.get("vendor_id"), payload.get("md5")
    keep, hide = payload.get("keep") or {}, payload.get("hide") or []
    mine = [r for r in rows if str(r.get("Vendor_ID") or "").strip() == vid]
    by_id = {int(r.get("id") or 0): r for r in mine}
    for s in [keep] + list(hide):
        r = by_id.get(int(s.get("row_id") or 0))
        if r is None:
            return "a PDF on this listing is gone"
        if not visible(r) or md5_of(r) != md5 or str(r.get("PDF_Link") or "").strip() != s.get("link")                 or str(r.get("PDF_ID") or "").strip() != str(s.get("pdf_id") or ""):
            return "a PDF on this listing changed since the card was posted"
    now = {int(r.get("id") or 0) for r in mine if visible(r) and md5_of(r) == md5}
    shown = {int(keep.get("row_id") or 0)} | {int(h.get("row_id") or 0) for h in hide}
    if now != shown:
        return "the copies of this file on the listing are not the same as when the card was posted"
    return None


def drive_md5_check(payload: dict) -> str | None:
    """Click-time re-read of every copy's md5 straight from Drive (read-only). None = all match the card's md5; else why not.
    Table 10's drive_md5 was filled once, so it cannot show that a Drive file was revised in place since. Unreadable Drive,
    no credential, a missing file id, a trashed file or a different md5 all refuse: never 'same file' on a guess."""
    import drive_ro
    d = drive_ro.get()
    if d is None:
        return "Google Drive could not be read (no read access), so I can't confirm the copies are still the same file"
    want = str(payload.get("md5") or "").lower()
    for s in [payload.get("keep") or {}] + list(payload.get("hide") or []):
        fid = str(s.get("file_id") or "").strip() or drive_ro.file_id(s.get("link"))
        if not fid:
            return "a copy has no Drive file id, so I can't confirm it is still the same file"
        try:
            m = d.meta(fid)
        except Exception as e:  # noqa: BLE001
            return f"Google Drive could not be read just now ({type(e).__name__}), so I can't confirm the copies are still the same file"
        if m.get("trashed"):
            return "a copy is in Drive's trash"
        if str(m.get("md5Checksum") or "").lower() != want:
            return "a copy no longer has the same Drive fingerprint (md5) as when the card was posted"
    return None


def apply(payload: dict, user: str, proposal_id: str, dry_run: bool = True, mode: str = "apply") -> dict:
    """mode = apply | undo. The write is ep578's hide-only mode: hide_apply / hide_undo (same URL, secret, lock, backup rows in
    table 72 and result shape as a merge). With dry_run (PDF_HIDE_DRY_RUN, on by default) nothing is sent anywhere."""
    import appliers

    def out(ok, text, dry=False, unknown=False, result=None):
        return {"ok": ok, "dry_run": dry, "unknown": unknown, "text": text, "result": result or {}}
    hide = payload.get("hide") or []
    vid = payload.get("vendor_id")
    if not vid or not hide or not (payload.get("keep") or {}).get("row_id"):
        return out(False, "This card is missing the listing or the PDFs, so nothing was sent.")
    ids = [str(h.get("pdf_id") or "").strip() for h in hide]
    if not all(ids):
        return out(False, "A PDF on this card has no PDF_ID, so it cannot be hidden by id. Nothing was sent.")
    names = ", ".join(esc(i) for i in ids)
    undo = mode == "undo"
    if not undo:
        try:
            why = recheck(payload, live_rows(vid))
        except Exception as e:  # noqa: BLE001
            return out(False, f"I couldn't re-read the listing's PDFs just now ({type(e).__name__}). Nothing was changed.")
        if why:
            return out(False, f"Nothing was changed: {esc(why)}. A new card will not be posted for this file; check it by hand.")
        try:
            why = drive_md5_check(payload)
        except Exception as e:  # noqa: BLE001
            why = f"Google Drive check failed ({type(e).__name__})"
        if why:
            return out(False, f"Nothing was changed: {esc(why)}. A new card will not be posted for this file; check it by hand.")
    if dry_run:
        log.info("DRY RUN pdf_hide %s %s %s by %s (%s)", mode, vid, names, user, proposal_id)
        verb = "would show again" if undo else "would hide"
        return out(True, f"Dry run: {verb} {names} on {vid}"
                         + ("" if undo else f" and keep {esc((payload.get('keep') or {}).get('pdf_id'))}") + ". Nothing was written.",
                   dry=True)
    if not config.merge_url() or not config.merge_secret():
        return out(False, "The merge endpoint isn't configured (XANO_MERGE_URL / XANO_MERGE_SECRET), so nothing was sent.")
    body = {"mode": "hide_undo" if undo else "hide_apply", "survivor_vendor_id": vid, "proposal_id": proposal_id,
            "approved_by": user, "secret": config.merge_secret()}
    if not undo:
        body["hide_pdf_ids"] = ids
    res = appliers._post(config.merge_url(), body, timeout=config.merge_timeout())
    if res.get("unknown"):
        return out(False, f"I sent it but got {esc(res['error'])}, so I can't tell whether it ran.", unknown=True)
    err = str(res.get("error") or "")
    if not res.get("ok"):
        if re.search(r"mode must be", err, re.I):
            return out(False, "Xano's merge endpoint doesn't know the hide-only mode yet (it hasn't been updated), so nothing "
                              "was changed.")
        if appliers.ASK_STATUS.search(err):
            return out(False, f"Xano says: {esc(err)}", unknown=True)
        if appliers._is_running(res):
            return out(False, appliers.RUNNING_TEXT, unknown=True)
        plain = appliers.plain_refusals(err)
        if plain:
            return out(False, "Xano refused, so nothing was changed. " + " ".join(plain))
        return out(False, f"Xano answered something I don't recognise ({esc(err)}), so I can't tell whether it ran.", unknown=True)
    result = {k: v for k, v in res.items() if k != "secret"}
    st = res.get("status")
    if st in ("applied_rebuild_failed", "undone_rebuild_failed", "rebuild_failed"):   # 2026-12-18: hide/unhide wrote, the price rebuild did not finish
        return out(False, ":warning: Not finished: the PDF flag changed on " + esc(vid) + " but the listing's prices were not rebuilt "
                          "(" + esc(", ".join(str(x.get("fn")) for x in (res.get("rebuild_log") or []) if isinstance(x, dict) and x.get("ok") is False)[:200]) + "). "
                          "Couples may still see the old prices. Press Rebuild again, then Re-check.",
                   unknown=True, result=result)
    if st not in (("undone", "undone_with_warnings") if undo else ("applied", "applied_with_warnings")):
        return out(False, f"Xano replied with a status I don't know ({esc(st or 'none')}), so I can't tell whether it ran.",
                   unknown=True, result=result)
    note = appliers._warnings(res) if not undo else (
        " :warning: Not everything was put back: " + esc("; ".join(str(x.get("detail") or x.get("code")) if isinstance(x, dict) else str(x)
                                                          for x in (res.get("warnings") or [])[:3])[:300]) if res.get("warnings") else "")
    if undo:
        return out(True, f"Showing again: {esc(res.get('restored_total', res.get('repointed_total', '?')))} PDF(s) restored from "
                         f"backup {esc(res.get('backup_id', '?'))}.{note}", result=result)
    done = res.get("hide_pdf_ids")
    if not (isinstance(done, list) and set(ids) <= {str(x) for x in done}):
        # never say a PDF was hidden unless the endpoint lists it as hidden
        return out(False, f"I asked Xano to hide {names} but it didn't confirm that: check the listing, then press Re-check.",
                   unknown=True, result=result)
    return out(True, f"Hid {names} on {esc(vid)} (backup {esc(res.get('backup_id', '?'))}). The kept copy stays visible.{note}",
               result=result)


def rebuild(payload: dict, proposal_id: str) -> dict:
    """The "Rebuild again" button: ep578 hide_rebuild re-runs the three idempotent price rebuilds for the listing (no Show_PDF write).
    Skipped while PDF_HIDE_DRY_RUN is on. Returns {"ok": bool, "text": str}."""
    import appliers
    if config.pdf_hide_dry_run():
        return {"ok": False, "text": "Hide cards are paused (dry run is on), so I did not rebuild anything."}
    if not proposal_id or not config.merge_url() or not config.merge_secret():
        return {"ok": False, "text": "No endpoint is set up, so I did not rebuild anything."}
    res = appliers._post(config.merge_url(), {"mode": "hide_rebuild", "survivor_vendor_id": payload.get("vendor_id"),
                                              "proposal_id": proposal_id, "approved_by": "tulle-bot", "secret": config.merge_secret()},
                         timeout=config.merge_timeout())
    if not res.get("ok"):
        return {"ok": False, "text": f"The rebuild did not run ({esc(res.get('error'))})."}
    if res.get("not_finished"):
        return {"ok": False, "text": "The rebuild ran but did not finish. Press Rebuild again."}
    return {"ok": True, "text": "Rebuilt."}


def status(payload: dict, proposal_id: str = "") -> dict:
    """Re-check is a READ. 'Done' needs the extra copy hidden in table 10 AND ep578 status saying the price rebuild finished
    (not_finished false). Hiding takes the PDF's prices off the listing, so Show_PDF alone proves nothing about what couples see."""
    import appliers
    vid = payload["vendor_id"]
    try:
        rows = live_rows(vid)
    except Exception as e:  # noqa: BLE001
        return {"state": "unknown", "text": f"Reading the listing failed ({type(e).__name__})."}
    ids = {int(h.get("row_id") or 0) for h in payload.get("hide") or []}
    still = [r for r in rows if int(r.get("id") or 0) in ids and visible(r)]
    if still:
        return {"state": "none", "text": "Confirmed: the extra copy is still visible, so nothing changed."}
    if not proposal_id or not config.merge_url() or not config.merge_secret():
        return {"state": "unknown", "text": "The extra copy is hidden, but I can't check the listing's prices (no endpoint set up), so I can't call it done."}
    res = appliers._post(config.merge_url(), {"mode": "status", "proposal_id": proposal_id, "survivor_vendor_id": vid,
                                              "approved_by": "tulle-bot", "secret": config.merge_secret()}, timeout=config.merge_timeout())
    if not res.get("ok"):
        return {"state": "unknown", "text": f"The extra copy is hidden, but I couldn't check the listing's prices ({esc(res.get('error'))}). Not done yet."}
    if res.get("not_finished") is not False or res.get("status") not in ("applied", "applied_with_warnings"):
        return {"state": "unknown", "text": "The extra copy is hidden, but the listing's prices are not rebuilt yet. Not done: press Rebuild again."}
    return {"state": "applied", "text": "Confirmed: the extra copy is hidden and the listing's prices were rebuilt."}
