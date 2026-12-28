"""The short Experiments list (owner 2026-12-28): the tab's default view.

Two groups, one row each: "A/B tests" (a running split) and "Feature usage" (shipped to see whether
people use it; no split). A row is four things: the plain name, one line on what is being tested, one
line on the result so far with its date, and a link to its Mixpanel board or report. Tests that were
switched off or ended in the last 30 days sit on one small line underneath.

Where the words come from (this module works out nothing):
- experiments/experiment_log.json, per entry, all optional: `kind` ("ab" | "usage"), `one_line_test`,
  `one_line_result`, `result_as_of` (YYYY-MM-DD), `mixpanel_url`, `report_source` (e.g. "Brevo").
- experiments/feature_usage.json `rows[]`: the same fields plus `id` and `plain_name`, for features
  that have no registry entry. A new Mixpanel usage report goes in that row's `mixpanel_url`.

A link is drawn only for an https mixpanel.com address inside project 3963130. Anything else shows as
"no report yet" (or the named source, with no link). All text is escaped.

EXP_TAB_SIMPLE=0 (also off / false / no) switches this view off and leaves the tab exactly as before.
"""
from __future__ import annotations

import datetime as _dt
import html
import json
import os
from urllib.parse import urlsplit

MIXPANEL_PROJECT = "3963130"
ENV_FLAG = "EXP_TAB_SIMPLE"
NO_SUMMARY = "no summary yet"
NO_REPORT = "no report yet"
ENDED_DAYS = 30
_LIVE = ("live", "running")
_SPLIT_TYPES = ("split", "flag_split")
USAGE_PATH = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                          "experiments", "feature_usage.json")


def simple_on(env=None) -> bool:
    """On unless EXP_TAB_SIMPLE is 0 / off / false / no."""
    env = os.environ if env is None else env
    return str(env.get(ENV_FLAG, "1")).strip().lower() not in ("0", "off", "false", "no")


def safe_mixpanel_url(value) -> str | None:
    """The address when it is https://mixpanel.com/project/3963130/..., else None."""
    if not isinstance(value, str):
        return None
    url = value.strip()
    if not url or any(c.isspace() for c in url) or len(url) > 400:
        return None
    try:
        parts = urlsplit(url)
        host, port = parts.hostname, parts.port
    except ValueError:
        return None
    if parts.scheme != "https" or host != "mixpanel.com" or port is not None or parts.username or parts.password:
        return None
    if "\\" in url or ".." in parts.path or "%2e" in parts.path.lower():
        return None
    if not parts.path.startswith(f"/project/{MIXPANEL_PROJECT}/"):
        return None
    return url


def _text(value) -> str:
    return " ".join(str(value).split()) if isinstance(value, (str, int, float)) and not isinstance(value, bool) else ""


def plain_name(e) -> str:
    """`plain_name`, else the entry's name cut at its first bracket (and at the colon when still long)."""
    n = _text(e.get("plain_name"))
    if n:
        return n
    n = _text(e.get("name")) or _text(e.get("id")) or "(no name)"
    n = n.split(" (", 1)[0]
    if len(n) > 32 and ": " in n:
        n = n.split(": ", 1)[0]
    return n if len(n) <= 60 else n[:57].rsplit(" ", 1)[0] + "..."


def _date(value):
    try:
        return _dt.date.fromisoformat(str(value)[:10])
    except ValueError:
        return None


def _kind(e) -> str:
    k = _text(e.get("kind")).lower()
    if k in ("ab", "usage"):
        return k
    a = e.get("assignment")
    return "ab" if isinstance(a, dict) and _text(a.get("type")).lower() in _SPLIT_TYPES else "usage"


def _row(e) -> dict:
    as_of = _date(e.get("result_as_of"))
    return {"id": _text(e.get("id")), "name": plain_name(e), "kind": _kind(e),
            "test": _text(e.get("one_line_test")), "result": _text(e.get("one_line_result")),
            "as_of": as_of.isoformat() if as_of else "", "url": safe_mixpanel_url(e.get("mixpanel_url")),
            "source": _text(e.get("report_source"))}


def load_usage_rows(path=USAGE_PATH) -> list:
    """rows[] of experiments/feature_usage.json; [] when the file is missing or unreadable."""
    try:
        with open(path, encoding="utf-8") as f:
            data = json.load(f)
    except (OSError, ValueError):
        return []
    rows = data.get("rows") if isinstance(data, dict) else None
    return [r for r in rows if isinstance(r, dict)] if isinstance(rows, list) else []


def build_groups(registry, usage_rows=None, today=None) -> dict:
    """{"ab": [...], "usage": [...], "ended": [...]}: rows in registry order, then the usage file's rows.

    A registry entry is listed when it is live. One that is not live is listed under "ended" only when it
    carries `kind` and a `result_as_of` within the last 30 days."""
    today = today or _dt.date.today()
    out = {"ab": [], "usage": [], "ended": []}
    seen = set()
    exps = registry.get("experiments") if isinstance(registry, dict) else None
    for e in exps if isinstance(exps, list) else []:
        if not isinstance(e, dict):
            continue
        row = _row(e)
        if row["id"] in seen:
            continue
        status = _text(e.get("status")).lower()
        if status in _LIVE:
            out[row["kind"]].append(row)
        elif _text(e.get("kind")).lower() in ("ab", "usage"):
            as_of = _date(e.get("result_as_of"))
            if not as_of or not (0 <= (today - as_of).days <= ENDED_DAYS):
                continue
            out["ended"].append(row)
        else:
            continue
        seen.add(row["id"])
    for e in usage_rows or []:
        if not isinstance(e, dict):
            continue
        row = _row(e)
        if row["id"] and row["id"] in seen:
            continue
        seen.add(row["id"])
        out[row["kind"]].append(row)
    return out


_CSS = """<style>
.xs{font-size:15px;line-height:1.45;max-width:860px}
.xs h4{font-size:13px;letter-spacing:.04em;text-transform:uppercase;opacity:.7;margin:18px 0 6px;padding:0}
.xs .r{padding:10px 0;border-top:1px solid rgba(128,128,128,.28)}
.xs .n{font-weight:600}
.xs .l{margin-top:2px}
.xs .k{opacity:.65}
.xs .e{font-size:13.5px;opacity:.85;padding:6px 0}
.xs a{white-space:nowrap}
.xs .none{opacity:.65;padding:6px 0}
</style>"""


def _link(row) -> str:
    if row["url"]:
        label = "Mixpanel experiment" if "/app/experiments/" in row["url"] else (
            "Mixpanel board" if "/app/boards" in row["url"] else "Mixpanel report")
        return (f'<a href="{html.escape(row["url"], quote=True)}" target="_blank" '
                f'rel="noopener noreferrer">{label}</a>')
    if row["source"]:
        return f'<span class="k">Read in {html.escape(row["source"])} (no link)</span>'
    return f'<span class="k">{NO_REPORT}</span>'


def _row_html(row) -> str:
    if not row["test"] and not row["result"]:
        body = f'<div class="l k">{NO_SUMMARY}</div>'
    else:
        when = f' <span class="k">(as of {html.escape(row["as_of"])})</span>' if row["as_of"] and row["result"] else ""
        body = (f'<div class="l"><span class="k">Testing:</span> {html.escape(row["test"] or NO_SUMMARY)}</div>'
                f'<div class="l"><span class="k">So far:</span> {html.escape(row["result"] or NO_SUMMARY)}{when}</div>')
    return f'<div class="r"><div class="n">{html.escape(row["name"])}</div>{body}<div class="l">{_link(row)}</div></div>'


def _ended_html(row) -> str:
    return (f'<div class="e"><b>{html.escape(row["name"])}</b>: {html.escape(row["result"] or NO_SUMMARY)} '
            f'{_link(row)}</div>')


def render_html(groups) -> str:
    """The whole short list as one HTML string (no script, every value escaped)."""
    parts = [_CSS, '<div class="xs">']
    for key, title in (("ab", "A/B tests"), ("usage", "Feature usage")):
        rows = groups.get(key) or []
        parts.append(f"<h4>{title} ({len(rows)})</h4>")
        parts.extend(_row_html(r) for r in rows)
        if not rows:
            parts.append('<div class="none">None running.</div>')
    ended = groups.get("ended") or []
    if ended:
        parts.append("<h4>Paused or ended</h4>")
        parts.extend(_ended_html(r) for r in ended)
    parts.append("</div>")
    return "".join(parts)
