"""READ-ONLY filtered reads for the merge-numbers answers (merge_stats.py). Lives apart from xano_search.py so that file keeps its
"one network call, listing tables" test. ONE network call here (_post), two fixed searches, no caller-built filters:
  * table 72 rows with source "tulle_bot_merge" and column_name "merged_into" (one per retired listing)
  * table 11 rows by Vendor_ID or by row id (names only), at most 60 values."""
from __future__ import annotations

PER_PAGE = 250
MAX_PAGES = 8
TIMEOUT = 10
AUDIT_FILTER = {"column_name|in": ["merged_into"]}   # ONE key only: Xano ignores a two-key search (QA 11-29); source is filtered below


class TooManyRows(RuntimeError):
    pass


def _post(xano, table_id: int, search: dict, page: int) -> dict:
    if not getattr(xano, "token", ""):
        raise RuntimeError("no Xano token")
    r = xano.http.post(f"{xano.root}/table/{int(table_id)}/content/search",
                       json={"page": page, "per_page": PER_PAGE, "search": search}, timeout=TIMEOUT,
                       headers={"Authorization": f"Bearer {xano.token}", "Accept": "application/json"})
    if r.status_code != 200:
        raise RuntimeError(f"Xano search t{table_id} -> HTTP {r.status_code}")
    return r.json()


def merge_audit_rows(xano) -> list[dict]:
    """Every 'merged_into' change row the merge bot wrote. Raises on any problem (never a partial count)."""
    out: list[dict] = []
    for page in range(1, MAX_PAGES + 1):
        d = _post(xano, 72, AUDIT_FILTER, page)
        out += d.get("items") or []
        if not d.get("nextPage"):
            if any(str(i.get("column_name") or "") != "merged_into" for i in out):
                raise RuntimeError("Xano search t72: the filter was not applied")      # an ignored filter must never be counted
            return [i for i in out if str(i.get("source") or "") == "tulle_bot_merge"]
    raise TooManyRows("t72: more than 2,000 merge rows")


def vendor_names(xano, vendor_ids: list[str], row_ids: list[str]) -> dict[str, str]:
    """{Vendor_ID: Name, 'row<id>': Name} for the few listings shown in 'latest merges'."""
    out: dict[str, str] = {}
    vids = [str(v) for v in dict.fromkeys(vendor_ids) if str(v).strip()][:60]
    rids = [int(r) for r in dict.fromkeys(row_ids) if str(r).isdigit()][:60]
    for search in ([{"Vendor_ID|in": vids}] if vids else []) + ([{"id|in": rids}] if rids else []):
        d = _post(xano, 11, search, 1)
        for r in d.get("items") or []:
            out[str(r.get("Vendor_ID"))] = str(r.get("Name") or "")
            out["row" + str(r.get("id"))] = str(r.get("Name") or "")
    return out
