"""Replay evals/full_answers_questions.json through the real /rec/refine code with REC_FULL_ANSWERS on, on this computer.
Read-only: every non-GET call except Xano's content search is refused. Secrets are read from ~/.tulle_rec.env in code and
never printed. Uses a made-up Forever account (120 guests, Brooklyn). Costs model credits (about 1 question each).
Run: python -X utf8 evals/full_answers_replay.py out.json [start] [end]"""
import json, os, re, sys, time

HERE = os.path.dirname(os.path.abspath(__file__))
for line in open(os.path.expanduser("~/.tulle_rec.env"), encoding="utf-8-sig"):
    m = re.match(r"\s*(?:export\s+)?(ANTHROPIC_API_KEY|XANO_METADATA_TOKEN|REC_TEST_TOKEN)\s*=(.*)", line)
    if m:
        os.environ[m.group(1)] = m.group(2).strip().strip("\"'")
# production switches as recorded on 2026-12-29 (not read from the live server), plus the two under test
for k in ("REC_CORE_V2", "REC_DIRECT_ANSWER", "REC_PHOTO_FIRST", "REC_COST_TOOLS_IN_CHAT", "REC_NAME_MATCH_V2", "REC_DID_YOU_MEAN",
          "REC_DEAD_END_FIXES", "REC_LOOKUP_GUARD", "REC_COMPARE_MEMORY", "REC_PAGE_VENUE", "REC_FULL_ANSWERS", "REC_FIRST_WORDS"):
    os.environ[k] = "1"

import requests

BLOCKED, CALLS, RAW = [], [], {}
_real = requests.sessions.Session.request


def _guard(self, method, url, *a, **kw):
    path = url.split("?")[0]
    if not (method.upper() == "GET" or (method.upper() == "POST" and path.endswith("/content/search"))):
        BLOCKED.append(method.upper())
        raise RuntimeError("write blocked in local replay")
    t0 = time.time()
    try:
        return _real(self, method, url, *a, **kw)
    finally:
        CALLS.append((round(t0 - RAW.get("t0", t0), 2), round(time.time() - t0, 2), path.split("/api:")[-1][-60:]))


requests.sessions.Session.request = _guard
sys.path.insert(0, os.path.dirname(HERE))
import agent, app, full_answers, photo_first, progress, xano  # noqa: E402

NOOP = lambda *a, **k: None
for name in ("add_message", "touch_chat", "log_usage", "add_memory_note", "mp_track", "set_user_context", "update_profile",
             "record_vendor_view", "mark_questions_asked", "merge_preferences", "set_preferences"):
    setattr(xano, name, NOOP)
xano.create_chat = lambda uid, title: {"id": 0, "user_id": uid, "title": title}
app.sheet_log.event = NOOP
app.venue_log.record = NOOP
_run = agent.run


def run_spy(*a, **k):
    RAW["model_start"] = time.time() - RAW["t0"]
    result, usage = _run(*a, **k)
    RAW["model_end"] = time.time() - RAW["t0"]
    RAW["usage"], RAW["model_text"] = usage, result.get("text")
    return result, usage


agent.run = run_spy


class Bg:
    def add_task(self, *a, **k):
        pass


class Track(progress.Tracker):
    def __init__(self):
        super().__init__({"state": "running", "label": "", "step": 0, "text": "", "cancel": False})
        self.first = None

    def text(self, partial):
        super().text(partial)
        if self._e.get("text") and self.first is None:
            self.first = time.time() - RAW["t0"]


def ask(question, saved=()):
    user = {"id": 999999901, "forever_access_purchased": True, "Wedding_Guest_Count": 120,
            "Wedding_Location_Updated": ["New York"], "Major_City": "Brooklyn", "favorited_vendors": list(saved)}
    RAW.clear(); CALLS.clear()
    photo_first.REQ.set(True); photo_first.seen(user)
    xano.SURFACE.set("planner")
    full_answers.ENTRY.set("typed")
    body = app.RefineBody(message=question, messages=[{"role": "user", "content": question}], entry="typed")
    track = Track()
    RAW["t0"] = time.time()
    res = app._refine(os.environ.get("REC_TEST_TOKEN", ""), user, body, Bg(), track)
    total = time.time() - RAW["t0"]
    u = RAW.get("usage") or {}
    return {"q": question, "shape_asked": full_answers.shape_for(question, "typed"), "shown": res.get("text"), "full_answer": bool(res.get("full_answer")),
            "words": len(str(res.get("text") or "").split()), "model_text": RAW.get("model_text"),
            "judging_shown": [s for s in re.split(r"(?<=[.!?])\s+", res.get("text") or "") if full_answers.judges(s)],
            "cards": [c.get("name") for c in res.get("cards") or []], "total_s": round(total, 1),
            "first_words_s": track.first and round(track.first, 1), "model_start_s": round(RAW.get("model_start", 0), 2),
            "model_end_s": round(RAW.get("model_end", 0), 2), "prefetch_ms": u.get("prefetch_ms"), "turns": u.get("turns"),
            "tools": u.get("tool_calls"), "calls": list(CALLS)}


if __name__ == "__main__":
    qs = json.load(open(os.path.join(HERE, "full_answers_questions.json"), encoding="utf-8"))["questions"]
    out_path = sys.argv[1]
    a, b = (int(sys.argv[2]), int(sys.argv[3])) if len(sys.argv) > 3 else (0, len(qs))
    out = []
    for x in qs[a:b]:
        try:
            out.append(ask(x["q"], x.get("saved") or ()))
        except Exception as e:
            out.append({"q": x["q"], "error": repr(e)[:200]})
        json.dump(out, open(out_path, "w", encoding="utf-8"), indent=1, default=str)
        print(len(out), out[-1].get("total_s"), out[-1].get("words"), out[-1].get("error", "")[:60], flush=True)
    print("blocked writes:", BLOCKED)
