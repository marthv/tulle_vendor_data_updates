"""Short-lived login cache for GET /rec/progress only (REC_FIRST_WORDS, 2026-12-12).

WHY: the page polls /rec/progress every 300-400 ms while an answer is written (about 25-40 polls per answer). Each poll
used to re-check the login with Xano (auth/me). This remembers the user row Xano returned for ONE token on ONE request id
for at most 59 s, so a poll after the first costs no Xano call.

WHY IT CANNOT SHOW ONE ACCOUNT ANOTHER'S PROGRESS:
- The key is (sha256 of the exact bearer token, the request id). A different token is a different key, so it always
  goes to Xano; a token Xano rejects is never stored (only a successful check is cached; a failure is never cached).
- A hit returns the user row Xano gave for that same token, so the caller is still the account that token belongs to.
  The owner check stays where it was: progress.get(request_id, user_id) answers 404 for a request owned by anyone else.
  So holding your own valid token and asking for another user's request id still gets 404.
- The entry dies after min(TTL, 59 s) from the Xano check (hits do not renew it); the store is bounded. The only thing the cache changes is how fast a
  REVOKED token stops working for this one read-only route: up to the TTL (30 s default), and never for any other route.
- Tokens are stored only as a hash. Nothing is shared across processes.
"""
import hashlib
import threading
import time

MAX_ENTRIES = 2000
HARD_MAX_TTL_S = 59.0

_lock = threading.Lock()
_entries = {}      # (token sha256, request_id) -> (expires_at monotonic, user row)
stats = {"hits": 0, "misses": 0}


def _key(token, request_id):
    return hashlib.sha256((token or "").encode("utf-8")).hexdigest(), str(request_id or "")


def get(token, request_id, now=None):
    """The cached user row, or None (unknown token / different request id / expired)."""
    if not token or not request_id:
        return None
    now = time.monotonic() if now is None else now
    k = _key(token, request_id)
    with _lock:
        hit = _entries.get(k)
        if hit is None:
            return None
        if hit[0] <= now:
            _entries.pop(k, None)
            return None
        return hit[1]


def put(token, request_id, user, ttl_s, now=None):
    """Remember a SUCCESSFUL Xano check (user must carry an id). Never stores a failure."""
    if not token or not request_id or not isinstance(user, dict) or not user.get("id"):
        return
    now = time.monotonic() if now is None else now
    ttl = max(0.0, min(float(ttl_s), HARD_MAX_TTL_S))
    with _lock:
        if len(_entries) >= MAX_ENTRIES:
            for k in [k for k, v in _entries.items() if v[0] <= now]:
                del _entries[k]
            while len(_entries) >= MAX_ENTRIES:
                del _entries[next(iter(_entries))]
        _entries[_key(token, request_id)] = (now + ttl, user)


def reset():
    """Tests only."""
    with _lock:
        _entries.clear()
        stats.update(hits=0, misses=0)
