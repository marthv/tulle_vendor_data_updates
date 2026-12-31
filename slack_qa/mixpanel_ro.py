"""READ-ONLY Mixpanel reads for project 3963130: event names, an event's count by day and its unique users.

GET /api/query/events/names and /api/query/segmentation (docs.mixpanel.com/reference, read 2026-12-30: service account
over HTTP Basic, project_id required). The credentials are read from MIXPANEL_SA_USER and MIXPANEL_SA_SECRET at call
time and are only ever handed to the HTTP library: no error, log line or message carries them, a response body or an
exception's text."""
from __future__ import annotations

import json
import logging
import os
from datetime import date

import requests

log = logging.getLogger("slack_qa.mixpanel")

PROJECT_ID = 3963130
URL = "https://mixpanel.com/api/query/"                  # US host; the project's links are on mixpanel.com
EXPORT_URL = "https://data.mixpanel.com/api/2.0/export"  # raw events, one JSON object a line
USER_VAR, SECRET_VAR = "MIXPANEL_SA_USER", "MIXPANEL_SA_SECRET"


class Failed(Exception):
    """A read that gave no number; the message is safe to post."""


def missing() -> list[str]:
    return [v for v in (USER_VAR, SECRET_VAR) if not os.environ.get(v, "").strip()]


def missing_text() -> str:
    return (f"Mixpanel is not connected ({', '.join(f'`{v}`' for v in missing())} not set in Railway, service "
            "`tulle-slack-qa`), so no number.")


class Client:
    def __init__(self, session=None):
        self.http = session or requests.Session()

    def _get(self, path: str, params: dict):
        auth = (os.environ.get(USER_VAR, "").strip(), os.environ.get(SECRET_VAR, "").strip())
        try:
            r = self.http.get(URL + path, params=dict(params, project_id=PROJECT_ID), auth=auth, timeout=60,
                              headers={"Accept": "application/json"}, allow_redirects=False)
            status = int(r.status_code)
            data = r.json() if status == 200 else None
        except Exception as e:  # noqa: BLE001 - the type only
            log.warning("mixpanel read failed: %s", type(e).__name__)
            raise Failed("Mixpanel didn't answer, so no number.") from None
        if status != 200:
            log.warning("mixpanel read failed: HTTP %s", status)
            if status in (401, 403):
                raise Failed(f"Mixpanel refused the service account (HTTP {status}). Check `{USER_VAR}` and "
                             f"`{SECRET_VAR}` in Railway, and that the account can open project {PROJECT_ID}.")
            raise Failed(f"Mixpanel returned HTTP {status}, so no number.")
        return data

    def page_views(self, user_id: int, start: date, end: date) -> list[tuple[float, str]]:
        """(UTC seconds, page address) of one account's events, for page_link.py only. The address can carry anything,
        so the caller must never show or keep it as it is. Every event is checked to be that account's: a filter the
        server ignored must not hand over somebody else's page."""
        uid = str(int(user_id))
        auth = (os.environ.get(USER_VAR, "").strip(), os.environ.get(SECRET_VAR, "").strip())
        try:
            r = self.http.get(EXPORT_URL, params={"project_id": PROJECT_ID, "from_date": str(start), "to_date": str(end),
                                                  "where": f'properties["$user_id"] == "{uid}"'},
                              auth=auth, timeout=20, headers={"Accept": "text/plain"}, allow_redirects=False)
            status = int(r.status_code)
            text = r.text if status == 200 else ""
        except Exception as e:  # noqa: BLE001 - the type only
            log.warning("mixpanel export failed: %s", type(e).__name__)
            raise Failed("Mixpanel didn't answer, so no page.") from None
        if status != 200:
            log.warning("mixpanel export failed: HTTP %s", status)
            raise Failed(f"Mixpanel returned HTTP {status}, so no page.")
        out = []
        for one in text.splitlines():
            try:
                p = json.loads(one)["properties"]
                if str(p.get("$user_id") or p.get("distinct_id") or "") != uid or not p.get("$current_url"):
                    continue
                ms = p.get("mp_processing_time_ms")          # UTC; "time" may be in the project's own time zone
                out.append((float(ms) / 1000 if ms else float(p["time"]), str(p["$current_url"])))
            except (ValueError, KeyError, TypeError, AttributeError):
                continue
        return out

    def event_names(self) -> list[str]:
        data = self._get("events/names", {"type": "general", "limit": 255})
        if not isinstance(data, list):
            raise Failed("Mixpanel's list of events wasn't in the shape I expect.")
        return [str(x) for x in data]

    def _series(self, event: str, params: dict) -> dict:
        data = self._get("segmentation", dict(params, event=event))
        try:
            values = data["data"]["values"]
            if values and event not in values:
                raise Failed("Mixpanel's reply wasn't about that event, so no number.")
            return {str(k)[:10]: int(v) for k, v in sorted(values.get(event, {}).items())}
        except (KeyError, TypeError, ValueError, AttributeError):
            raise Failed("Mixpanel's reply wasn't in the shape I expect, so no number.") from None

    def by_day(self, event: str, start: date, end: date, unique: bool = False) -> dict:
        return self._series(event, {"from_date": str(start), "to_date": str(end), "unit": "day",
                                    "type": "unique" if unique else "general"})

    def unique_users(self, event: str, start: date, end: date) -> int:
        """One bucket as long as the whole range, so a person on two days counts once. More than one bucket back means
        the figure can't be had this way: daily uniques are never added up."""
        got = self._series(event, {"from_date": str(start), "to_date": str(end), "type": "unique",
                                   "interval": (end - start).days + 1})
        if len(got) > 1:
            raise Failed("Mixpanel split the range in two, so I have no de-duplicated figure. Ask for unique users by day.")
        return next(iter(got.values()), 0)
