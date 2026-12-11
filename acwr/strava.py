"""DEPRECATED / optional: the Strava API now needs a paid subscription, so the
project no longer uses it (see SPEC.md). Kept with its tests; not wired into
any workflow.

Minimal Strava API client: token refresh, activity list, detail, HR streams.

Standard library only. Only the `time` and `heartrate` streams are requested;
position (latlng) is never requested or stored.
Credentials come from the caller (GitHub Actions secrets); nothing here logs them.
"""

from __future__ import annotations

import json
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass, field
from typing import Callable

from . import config

API = "https://www.strava.com/api/v3"
TOKEN_URL = "https://www.strava.com/oauth/token"

# http(method, url, params, form) -> (status, headers(lowercase keys), parsed JSON or None)
Http = Callable[[str, str, dict | None, dict | None, dict | None], tuple[int, dict, object]]


class StravaError(RuntimeError):
    pass


class RateLimitExhausted(StravaError):
    """Budget used up for this run; the caller should save progress and stop."""


def urllib_http(method, url, params=None, form=None, headers=None):
    if params:
        url = f"{url}?{urllib.parse.urlencode(params)}"
    data = urllib.parse.urlencode(form).encode() if form else None
    req = urllib.request.Request(url, data=data, method=method, headers=headers or {})
    try:
        with urllib.request.urlopen(req, timeout=60) as resp:
            body = resp.read()
            status, hdrs = resp.status, resp.headers
    except urllib.error.HTTPError as e:
        body, status, hdrs = e.read(), e.code, e.headers
    h = {k.lower(): v for k, v in hdrs.items()}
    try:
        parsed = json.loads(body) if body else None
    except ValueError:
        parsed = None
    return status, h, parsed


def refresh_access_token(client_id: str, client_secret: str, refresh_token: str,
                         http: Http = urllib_http) -> dict:
    """Returns Strava's token response (access_token, refresh_token, expires_at)."""
    status, _h, body = http("POST", TOKEN_URL, None, {
        "client_id": client_id, "client_secret": client_secret,
        "grant_type": "refresh_token", "refresh_token": refresh_token,
    }, None)
    if status != 200 or not isinstance(body, dict) or "access_token" not in body:
        # Do not echo the body: it could contain token material.
        raise StravaError(f"token refresh failed (HTTP {status})")
    return body


def _pair(v: str | None) -> tuple[int, int] | None:
    try:
        a, b = (int(x) for x in v.split(","))
        return a, b
    except (AttributeError, ValueError):
        return None


@dataclass
class RateLimiter:
    """Tracks Strava's limits from response headers.

    Strava reports "15-min,daily" pairs in X-RateLimit-Limit/-Usage and, for
    read endpoints, X-ReadRateLimit-Limit/-Usage. The tighter pair is used.
    Windows reset at :00, :15, :30, :45 and at midnight UTC.
    """
    margin: int = config.RATE_MARGIN
    max_total_sleep_s: float = config.MAX_TOTAL_SLEEP_S
    sleep: Callable[[float], None] = time.sleep
    now: Callable[[], float] = time.time
    limit: tuple[int, int] | None = None
    usage: tuple[int, int] | None = None
    slept_s: float = 0.0
    requests: int = 0

    def update(self, headers: dict) -> None:
        pairs = []
        for lk, uk in (("x-readratelimit-limit", "x-readratelimit-usage"),
                       ("x-ratelimit-limit", "x-ratelimit-usage")):
            lim, use = _pair(headers.get(lk)), _pair(headers.get(uk))
            if lim and use:
                pairs.append((lim, use))
        if pairs:
            # tightest remaining budget in each window
            self.limit, self.usage = min(pairs, key=lambda p: (p[0][0] - p[1][0], p[0][1] - p[1][1]))

    def _wait_for_window(self) -> None:
        wait = 900 - (self.now() % 900) + 5
        if self.slept_s + wait > self.max_total_sleep_s:
            raise RateLimitExhausted("15-minute limit reached and sleep budget used up")
        self.sleep(wait)
        self.slept_s += wait
        self.usage = (0, self.usage[1]) if self.usage else None

    def before_request(self) -> None:
        if not (self.limit and self.usage):
            return
        if self.usage[1] >= self.limit[1] - self.margin:
            raise RateLimitExhausted("daily limit reached")
        if self.usage[0] >= self.limit[0] - self.margin:
            self._wait_for_window()

    def on_429(self) -> None:
        if self.usage and self.limit and self.usage[1] >= self.limit[1] - self.margin:
            raise RateLimitExhausted("daily limit reached (429)")
        self._wait_for_window()


@dataclass
class StravaClient:
    access_token: str
    http: Http = urllib_http
    limiter: RateLimiter = field(default_factory=RateLimiter)

    def _get(self, path: str, params: dict | None = None):
        for _attempt in range(3):
            self.limiter.before_request()
            status, h, body = self.http("GET", f"{API}{path}", params, None,
                                        {"Authorization": f"Bearer {self.access_token}"})
            self.limiter.requests += 1
            self.limiter.update(h)
            if status == 429:
                self.limiter.on_429()
                continue
            if status == 404:
                return None
            if status != 200:
                raise StravaError(f"GET {path} -> HTTP {status}")
            return body
        raise RateLimitExhausted(f"GET {path}: repeated 429")

    def list_activities(self, after: int, before: int, per_page: int = 200) -> list[dict]:
        """All activities with start between the two epoch seconds (paginated)."""
        out, page = [], 1
        while True:
            batch = self._get("/athlete/activities",
                              {"after": after, "before": before, "page": page, "per_page": per_page}) or []
            out.extend(batch)
            if len(batch) < per_page:
                return out
            page += 1

    def get_activity(self, activity_id) -> dict | None:
        return self._get(f"/activities/{activity_id}", {"include_all_efforts": "false"})

    def get_hr_stream(self, activity_id) -> tuple[list[float], list[float]]:
        """(time_s, heartrate) with only samples that carry HR."""
        body = self._get(f"/activities/{activity_id}/streams",
                         {"keys": "time,heartrate", "key_by_type": "true"})
        if not isinstance(body, dict):
            return [], []
        t = (body.get("time") or {}).get("data") or []
        hr = (body.get("heartrate") or {}).get("data") or []
        pairs = [(float(a), float(b)) for a, b in zip(t, hr) if b is not None and b > 0]
        return [a for a, _ in pairs], [b for _, b in pairs]
