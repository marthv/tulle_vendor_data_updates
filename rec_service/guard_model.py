"""REC_GUARD_MODEL (owner 2026-12-29): a small model reads a finished full answer's sentences in ONE call and marks those
that judge a price or claim something about a PDF the tool data does not support. It adds to the word list in full_answers;
the figure check and the never-cut sentences stay in code. Past TIMEOUT_S, or on any failure, today's word list alone."""
import json
import re
import time
from concurrent.futures import ThreadPoolExecutor

import config

MODEL = "claude-haiku-5-5"
TIMEOUT_S = 2.0

SYSTEM = """You check sentences from a wedding-venue assistant before a couple reads them. The rule: a price is never called good or bad.
Mark a sentence "verdict" when it judges or ranks an amount of money in any words: cheap, expensive, a deal, fair, high, low, modest, normal, above or below what others pay, hard to beat, worth it, a lot, generous, or similar idioms.
Mark it "pdf" ONLY when it says a PDF, kit, guide, sheet or brochure lacks, omits, skips, never lists or is silent on something, or says Tulle's data is unreliable. A sentence saying what a PDF DOES list or show is not marked, and neither is telling the couple to open or check a PDF.
Otherwise do not mark it. Stating a figure, what it covers, its source, that it is an estimate, a capacity, a fit of guests to seats, a date that costs less by the venue's own figures, a benchmark figure given as a plain number, a question, "I can't find" or "I don't have" is NOT a verdict.
Reply with JSON only: {"marked":[{"i":<number>,"why":"verdict"|"pdf"}]}"""


_POOL = ThreadPoolExecutor(max_workers=8)


def _call(payload):
    import agent
    client = agent.claude_client().with_options(timeout=TIMEOUT_S, max_retries=0)
    return client.messages.create(model=MODEL, max_tokens=400, system=SYSTEM, thinking={"type": "disabled"},
                                  messages=[{"role": "user", "content": payload}])


def mark(sentences, tool_data=""):
    """({sentence: "verdict"|"pdf"}, stats), or (None, stats) when the word list alone must decide."""
    t0 = time.time()
    stats = {"ms": 0, "input_tokens": 0, "output_tokens": 0, "cost_usd": 0.0, "ok": False}
    if not sentences:
        return {}, dict(stats, ok=True)
    payload = json.dumps({"TOOL_DATA": str(tool_data)[:6000],
                          "SENTENCES": [{"i": i, "text": s} for i, s in enumerate(sentences)]}, ensure_ascii=False)
    try:
        msg = _POOL.submit(_call, payload).result(timeout=TIMEOUT_S)     # a hard 2 s: the client's timeout is per read
        u = msg.usage
        price = config.PRICES.get(MODEL) or {}
        stats.update(input_tokens=u.input_tokens or 0, output_tokens=u.output_tokens or 0,
                     cost_usd=((u.input_tokens or 0) * price.get("in", 0) + (u.output_tokens or 0) * price.get("out", 0)) / 1e6)
        raw = "".join(b.text for b in msg.content if b.type == "text")
        data = json.loads(re.search(r"\{.*\}", raw, re.S).group(0))
        out = {sentences[m["i"]]: str(m.get("why") or "verdict") for m in data.get("marked") or []
               if isinstance(m, dict) and isinstance(m.get("i"), int) and 0 <= m["i"] < len(sentences)}
        stats.update(ok=True)
    except Exception as e:
        print("guard_model: word list only:", repr(e)[:160])
        out = None
    stats["ms"] = int((time.time() - t0) * 1000)
    return out, stats
