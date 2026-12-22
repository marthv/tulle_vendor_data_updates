"""Runs merge_checker.py (the independent checker) as its own process for batch.py and reads its answer. A crash, a time-out or
an unreadable answer is "couldn't check" ({"ok": False, "cant": True}), never a pass: the batch then stops.

Files for one pair live on the bot's volume (STATE_DIR/batches/<batch>/<n>/), so a restart can still check a merge that was
under way: before.json (the state before it) is only ever written before the merge is sent.
"""
from __future__ import annotations

import json
import logging
import os
import subprocess
import sys
import time
from pathlib import Path

import config
import merge_checks
import pdf_dupes

log = logging.getLogger("slack_qa.batch_checker")
SCRIPT = Path(__file__).resolve().parent / "merge_checker.py"
BEFORE_SECS, AFTER_SECS, DRAIN_SECS = 240, 540, 300
WATCH_START, WATCH_FRESH = 90, 120          # seconds: the watcher's first full pass; the oldest its last pass may be when the undo ends
UNDO_FILES = ("preundo.json", "undo_journal.jsonl", "undo_journal.jsonl.beat", "undo_watched.json")
# what the checker process may see: no Slack, Anthropic or merge secrets
ENV = ("PATH", "SYSTEMROOT", "SystemRoot", "TEMP", "TMP", "HOME", "LANG", "PYTHONPATH", "LD_LIBRARY_PATH", "XANO_METADATA_TOKEN",
       "XANO_META_BASE", "XANO_WORKSPACE_ID")


def cant(why: str) -> dict:
    return {"ok": False, "cant": True, "text": f"couldn't check ({why})"}


def exact_ids(payload: dict) -> list[str]:
    """The duplicates' PDFs the card marks as the very same file as one that stays."""
    who = {p.get("pdf_id"): p.get("vendor_id") for p in (payload.get("pdf_check") or {}).get("pdfs") or []}
    return sorted({pid for f in (payload.get("pdf_check") or {}).get("flags") or [] if f.get("type") == "EXACT"
                   for pid in (f.get("hide_pdf_id"), f.get("keep_pdf_id")) if who.get(pid) in set(payload.get("losers") or [])})


class Checker:
    def __init__(self, root: Path | None = None, run=subprocess.run, popen=subprocess.Popen, preview=merge_checks.preview):
        self.root, self._run, self._popen, self._preview = root, run, popen, preview
        self._watch: dict = {}

    def dir(self, bid: str, n: int) -> Path:
        d = (self.root or config.state_dir() / "batches") / str(bid) / str(n)
        d.mkdir(parents=True, exist_ok=True)
        return d

    @staticmethod
    def _fast() -> list[str]:
        """MERGE_CHECK_FAST (default off): parallel reads and a short first wait for the rebuild; see merge_checker.after_check."""
        return ["--fast", "--quiet", str(config.merge_check_quiet())] if config.merge_check_fast() else []

    def _env(self) -> dict:
        return {k: os.environ[k] for k in ENV if k in os.environ}

    def _call(self, args: list[str], d: Path, out: str, secs: float) -> dict:
        p = d / out
        p.unlink(missing_ok=True)
        try:
            r = self._run([sys.executable, str(SCRIPT), *args, "--dir", str(d), "-o", out], timeout=secs, env=self._env(),
                          cwd=str(d), stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        except subprocess.TimeoutExpired:
            return cant("it took too long")
        except OSError as e:
            return cant(f"it didn't start: {type(e).__name__}")
        try:
            ans = json.loads(p.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return cant(f"it stopped without an answer (exit {r.returncode})")
        if not isinstance(ans, dict) or not isinstance(ans.get("ok"), bool) or (r.returncode == 0) != ans["ok"]:
            return cant("its answer makes no sense")
        if ans.get("trace"):
            log.error("checker %s could not run:\n%s", args[0], ans["trace"])
        return ans

    def pins(self) -> dict:
        """Read-only: are the live Xano functions still the copies the checker expects? {"ok": True} or "drift": [ids]."""
        return self._call(["pins"], self.dir("pins", 0), "result_pins.json", BEFORE_SECS)

    def before(self, bid: str, n: int, payload: dict) -> dict:
        """The state before the merge, plus the pilot's pre-check against Xano's own full plan read just now."""
        d = self.dir(bid, n)
        for f in ("before.json", "after.json", "preundo.json", "undone.json", "journal.jsonl", *UNDO_FILES[1:], "conflicts.json"):
            (d / f).unlink(missing_ok=True)
        pv = self._preview(payload, pdf_dupes.hide_ids(payload))
        if not pv:
            return cant("no preview from Xano")
        (d / "preview.json").write_text(json.dumps(pv), encoding="utf-8")
        args = ["before", payload["survivor"], *payload["losers"], "--preview", str(d / "preview.json"), *self._fast()]
        if exact_ids(payload):
            args += ["--exact", ",".join(exact_ids(payload))]
        ans = self._call(args, d, "result_before.json", BEFORE_SECS)
        if ans.get("ok"):                     # watches couples' rows while the merge runs (a save made mid-merge must not be lost)
            return self._start_watch(bid, n, d, "before.json", "journal.jsonl") or ans
        return ans

    def _start_watch(self, bid: str, n: int, d: Path, of: str, out: str) -> dict | None:
        self.release(bid, n)
        try:
            self._watch[(bid, n)] = self._popen(
                [sys.executable, str(SCRIPT), "watch", "--dir", str(d), "-o", out, "--of", of, "--secs", "900"],
                env=self._env(), cwd=str(d), stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        except OSError as e:
            return cant(f"the watcher didn't start: {type(e).__name__}")
        return None

    def release(self, bid: str, n: int) -> None:
        w = self._watch.pop((bid, n), None)
        if w is not None:
            try:
                w.terminate()
                w.wait(10)
            except Exception as e:  # noqa: BLE001
                log.warning("watcher: %s", type(e).__name__)

    def after(self, bid: str, n: int, payload: dict) -> dict:
        d = self.dir(bid, n)
        if not (d / "before.json").exists():
            return cant("the state before the merge is gone")
        args = ["after", "--secs", str(DRAIN_SECS), *self._fast()]
        for k, v in (("--hide", pdf_dupes.hide_ids(payload)), ("--exact", exact_ids(payload))):
            if v:
                args += [k, ",".join(v)]
        try:
            return self._call(args, d, "result_after.json", AFTER_SECS)
        finally:
            self.release(bid, n)

    def preundo(self, bid: str, n: int, payload: dict) -> dict:
        """The state right before an undo. Needs the state after the merge; without it the undo isn't started."""
        d = self.dir(bid, n)
        if not (d / "before.json").exists() or not (d / "after.json").exists():
            return cant("the states around the merge are gone")
        self.abandon(bid, n)
        try:
            r = self._run([sys.executable, str(SCRIPT), "preundo", str(d)], timeout=BEFORE_SECS, env=self._env(), cwd=str(d),
                          stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        except (subprocess.TimeoutExpired, OSError) as e:
            return cant(type(e).__name__)
        if r.returncode != 0 or not (d / "preundo.json").exists():
            return cant("it stopped")
        bad = self._start_watch(bid, n, d, "preundo.json", "undo_journal.jsonl")
        if bad:
            return bad
        end = time.monotonic() + WATCH_START              # nothing is undone before the watcher has really looked once
        while self._beat(d) is None:
            if self._watch[(bid, n)].poll() is not None or time.monotonic() > end:
                self.abandon(bid, n)
                return cant("the watcher didn't start")
            time.sleep(0.5)
        return {"ok": True, "text": "read"}

    @staticmethod
    def _beat(d: Path) -> float | None:
        """When the undo watcher last finished a full pass; None = never."""
        try:
            b = json.loads((d / "undo_journal.jsonl.beat").read_text(encoding="utf-8"))
            return float(b["at"]) if b["passes"] >= 1 else None
        except (OSError, ValueError, KeyError, TypeError):
            return None

    def abandon(self, bid: str, n: int) -> None:
        """This undo attempt isn't happening (refused, not sent, or someone else undid it): what it saw proves nothing."""
        self.release(bid, n)
        for f in UNDO_FILES:
            (self.dir(bid, n) / f).unlink(missing_ok=True)

    def _was_watched(self, bid: str, n: int, d: Path) -> bool:
        """True when the watcher was alive, and had just finished a pass, at the moment the undo's answer was in. Remembered, so
        pressing Undo again can re-run the check but never turn an unwatched undo into a watched one."""
        mark, w = d / "undo_watched.json", self._watch.get((bid, n))
        if w is not None:
            at = self._beat(d)
            ok = w.poll() is None and at is not None and time.time() - at <= WATCH_FRESH and (d / "undo_journal.jsonl").exists()
            mark.write_text(json.dumps({"ok": ok}), encoding="utf-8")
        try:
            return json.loads(mark.read_text(encoding="utf-8")).get("ok") is True
        except (OSError, ValueError, AttributeError):
            return False

    def undone(self, bid: str, n: int, payload: dict, conflicts: list) -> dict:
        d = self.dir(bid, n)
        watched = self._was_watched(bid, n, d)
        self.release(bid, n)                  # it watched from the pre-undo state to the undo's answer; later edits can't be overwritten
        if not (d / "preundo.json").exists():
            return dict(cant("the state before the undo is gone"), final=True)
        if not watched:
            return dict(cant("nobody was watching the couples' rows while the undo ran"), final=True)
        (d / "conflicts.json").write_text(json.dumps(conflicts or []), encoding="utf-8")
        return self._call(["undone", "--secs", str(DRAIN_SECS), "--conflicts", str(d / "conflicts.json")], d, "result_undone.json",
                          AFTER_SECS)
