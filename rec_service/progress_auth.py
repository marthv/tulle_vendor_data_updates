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


UNCACHED_LIMIT = 5          # Xano login checks allowed per (token, request id) per UNCACHED_WINDOW_S when REC_FIRST_WORDS is OFF
UNCACHED_WINDOW_S = 60.0
_uncached = {}              # (token sha256, request id) -> [monotonic times of the checks in the window]


def uncached_allowed(token, request_id, now=None):
    """REC_FIRST_WORDS off: may this poll still cost a Xano login check? True for the first UNCACHED_LIMIT per token and request id per
    window, False after (the route then answers 429 without calling Xano). A request with no token or no id is always let through: it fails
    in _auth as it always did."""
    if not token or not request_id:
        return True
    now = time.monotonic() if now is None else now
    k = _key(token, request_id)
    with _lock:
        if len(_uncached) >= MAX_ENTRIES:
            for kk in [kk for kk, v in _uncached.items() if not v or v[-1] <= now - UNCACHED_WINDOW_S]:
                del _uncached[kk]
            while len(_uncached) >= MAX_ENTRIES:
                del _uncached[next(iter(_uncached))]
        hits = [t for t in _uncached.get(k, []) if t > now - UNCACHED_WINDOW_S]
        if len(hits) >= UNCACHED_LIMIT:
            _uncached[k] = hits
            return False
        hits.append(now)
        _uncached[k] = hits
        return True


def reset():
    """Tests only."""
    with _lock:
        _entries.clear()
        _uncached.clear()
        stats.update(hits=0, misses=0)
