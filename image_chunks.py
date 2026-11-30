"""Walk a vendor ID range through the three Xano image endpoints in small chunks.

Why this exists (2026-11-29): one call over ~1,200 IDs times out or dies partway, so
the owner was hand-running 150-ID batches per image slot. The Xano endpoints save each
vendor's photo as soon as it is fetched and only pick vendors whose slot is still empty,
so re-running a range resumes where it stopped. That makes "small chunk, retry on
failure" safe: a retried chunk only does the vendors it hasn't done yet.

Caveat: a vendor whose Google data has no photo for a slot (e.g. only 2 photos, slot 3)
is picked again on every run and never filled. So a chunk that returns 200 is DONE;
we never loop "until zero candidates", which would never end.
"""
from __future__ import annotations

import time
from typing import Callable, Optional

# call(slot, start, end) -> (status_code or None on timeout/error, response data)
CallFn = Callable[[int, int, int], tuple]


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
    retry_wait_s: float = 20.0,
    on_progress: Optional[Callable[[int, int, str], None]] = None,
    sleep: Callable[[float], None] = time.sleep,
) -> dict:
    """Run every chunk through each slot in order (1, 2, 3 per chunk).

    On a timeout / non-200 the same chunk is retried after `retry_wait_s` (gives a
    still-running Xano request time to finish, so the retry doesn't fetch the same
    photos twice). After `max_attempts` the chunk is recorded as failed and we move on;
    re-running the whole range later picks up exactly what is missing.
    """
    ranges = chunk_ranges(start, end, chunk_size)
    total_steps = len(ranges) * len(slots)
    step = 0
    summary = {
        "chunks": len(ranges),
        "candidates": {s: 0 for s in slots},   # vendors each endpoint looked at (not writes)
        "ok_calls": 0,
        "retries": 0,
        "failed": [],                          # [{"slot", "start", "end", "error"}]
    }
    for a, b in ranges:
        for slot in slots:
            step += 1
            last_err = ""
            for attempt in range(1, max_attempts + 1):
                code, data = call(slot, a, b)
                if code == 200:
                    n = data.get("processed_count", 0) if isinstance(data, dict) else 0
                    summary["candidates"][slot] += int(n or 0)
                    summary["ok_calls"] += 1
                    last_err = ""
                    break
                last_err = "timeout" if code is None else f"status {code}"
                if attempt < max_attempts:
                    summary["retries"] += 1
                    if on_progress:
                        on_progress(step, total_steps,
                                    f"IDs {a}-{b}, image {slot}: {last_err}, retrying ({attempt + 1}/{max_attempts})")
                    sleep(retry_wait_s)
            if last_err:
                summary["failed"].append({"slot": slot, "start": a, "end": b, "error": last_err})
            if on_progress:
                on_progress(step, total_steps, f"IDs {a}-{b}, image {slot}: " + ("failed" if last_err else "done"))
    return summary
