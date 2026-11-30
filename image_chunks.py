"""Walk a vendor ID range through the three Xano image endpoints in small chunks.

Why this exists (2026-11-29): one call over ~1,200 IDs times out or dies partway, so
the owner was hand-running 150-ID batches per image slot. The Xano endpoints save each
vendor's photo as soon as it is fetched and only pick vendors whose slot is still empty,
so re-running a range resumes where it stopped.

Retry rules (QA 2026-11-29):
- Timeout / 502 / 504: Xano may STILL be running that request (closing the HTTP
  connection does not stop it). Retrying straight away would fetch the same photos twice.
  So the chunk is DEFERRED: we carry on with the other chunks and come back to it only
  once at least `busy_wait_s` (default 300 s = the request timeout) has passed.
- Other 5xx: Xano finished with an error, nothing is still running -> retry after a
  short wait.
- 4xx (e.g. bad secret): retrying won't help -> fail at once.

Caveat: a vendor whose Google data has no photo for a slot (e.g. only 2 photos, slot 3)
is picked again on every run and never filled. So a chunk that returns 200 is DONE;
we never loop "until zero candidates", which would never end.
"""
from __future__ import annotations

import time
from typing import Callable, Optional

# call(slot, start, end) -> (status_code or None on timeout/error, response data)
CallFn = Callable[[int, int, int], tuple]

_MAYBE_STILL_RUNNING = {None, 502, 504}


def chunk_ranges(start: int, end: int, size: int) -> list[tuple[int, int]]:
    """Inclusive [a, b] ranges covering start..end. The endpoints are inclusive on both ends."""
    if size < 1:
        raise ValueError("chunk size must be >= 1")
    if end < start:
        return []
    out, a = [], start
    while a <= end:
        b = min(a + size - 1, end)
        out.append((a, b))
        a = b + 1
    return out


def run_images_in_chunks(
    call: CallFn,
    start: int,
    end: int,
    chunk_size: int = 50,
    slots: tuple = (1, 2, 3),
    max_attempts: int = 3,
    error_wait_s: float = 20.0,
    busy_wait_s: float = 300.0,
    on_progress: Optional[Callable[[int, int, str], None]] = None,
    sleep: Callable[[float], None] = time.sleep,
    clock: Callable[[], float] = time.monotonic,
) -> dict:
    """Run each chunk through slots 1, 2, 3 in order, then revisit deferred ones."""
    ranges = chunk_ranges(start, end, chunk_size)
    total_steps = len(ranges) * len(slots)
    done_steps = 0
    summary = {
        "chunks": len(ranges),
        "candidates": {s: 0 for s in slots},   # vendors each endpoint looked at (not writes)
        "ok_calls": 0,
        "retries": 0,
        "failed": [],                          # [{"slot", "start", "end", "error"}]
    }
    # work item: [a, b, slot_index, attempts_used, not_before_time]
    queue = [[a, b, 0, 0, 0.0] for a, b in ranges]
    deferred: list = []

    def progress(msg):
        if on_progress:
            on_progress(done_steps, total_steps, msg)

    while queue or deferred:
        if not queue:
            # only deferred chunks left: wait until the earliest is safe, then resume it
            deferred.sort(key=lambda w: w[4])
            wait = deferred[0][4] - clock()
            if wait > 0:
                progress(f"waiting {int(wait)} s for Xano to finish IDs {deferred[0][0]}-{deferred[0][1]} before retrying")
                sleep(wait)
            queue.append(deferred.pop(0))
            continue
        item = queue.pop(0)
        a, b, si, attempts, _ = item
        while si < len(slots):
            slot = slots[si]
            code, data = call(slot, a, b)
            attempts += 1
            if code == 200:
                n = data.get("processed_count", 0) if isinstance(data, dict) else 0
                summary["candidates"][slot] += int(n or 0)
                summary["ok_calls"] += 1
                done_steps += 1
                progress(f"IDs {a}-{b}, image {slot}: done")
                si, attempts = si + 1, 0
                continue
            err = "timeout" if code is None else f"status {code}"
            retryable = code in _MAYBE_STILL_RUNNING or (isinstance(code, int) and code >= 500)
            if not retryable or attempts >= max_attempts:
                summary["failed"].append({"slot": slot, "start": a, "end": b, "error": err})
                done_steps += len(slots) - si   # later slots of this chunk are skipped too
                progress(f"IDs {a}-{b}, image {slot}: failed ({err}); skipping the rest of this batch")
                break
            summary["retries"] += 1
            if code in _MAYBE_STILL_RUNNING:
                # Xano may still be working on it: come back later, don't double-fetch
                deferred.append([a, b, si, attempts, clock() + busy_wait_s])
                progress(f"IDs {a}-{b}, image {slot}: {err}; will retry after the other batches")
                break
            progress(f"IDs {a}-{b}, image {slot}: {err}; retrying in {int(error_wait_s)} s")
            sleep(error_wait_s)
    return summary
