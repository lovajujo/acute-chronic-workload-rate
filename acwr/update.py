"""DEPRECATED / optional: the Strava API now needs a paid subscription, so the
project no longer uses it (see SPEC.md). Kept with its tests; not wired into
any workflow.

Strava -> daily_load.csv. One code path for backfill and daily runs.

Each run:
1. Reads data/daily_load.csv (the state). It covers START_DATE .. done_through.
2. Recomputes from min(done_through + 1, today - REFRESH_DAYS + 1) to today,
   in chunks of CHUNK_DAYS local days. Per chunk: list activities (padded by
   FETCH_PAD_HOURS so midnight-straddling duplicates are seen together), skip
   those without HR (has_heartrate), deduplicate, fetch HR streams of the kept
   ones, band minutes per local day.
3. After every finished chunk, rewrites the CSV (EWMAs over the full history)
   and the dedupe log. If the rate limit stops the run, finished chunks are
   kept and the next run resumes after them.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, datetime, time, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

from . import config
from .calc import N_BANDS, band_minutes, local_date, series_from_daily
from .dedupe import Activity, Decision, deduplicate, detect_source, is_duplicate, write_dedupe_log
from .store import read_daily, write_daily
from .strava import RateLimitExhausted, StravaClient


def _parse_utc(s: str) -> datetime:
    return datetime.fromisoformat(s.replace("Z", "+00:00")).astimezone(timezone.utc)


def source_from_summary(a: dict) -> str | None:
    """Source from fields already in the activity list, or None if unknown.

    device_name ("Garmin ...", "Polar ...", "Strava iPhone App") decides when
    present. Garmin Connect uploads also carry external_id "garmin_ping_..." /
    "garmin_push_...". Anything else needs the detail call.
    """
    if a.get("device_name"):
        return detect_source(a["device_name"])
    ext = (a.get("external_id") or "").lower()
    if ext.startswith("garmin"):
        return "garmin"
    return None


@dataclass
class WindowResult:
    per_day: dict[date, list[float]]
    decisions: list[Decision]
    activities_used: int = 0


def process_window(client: StravaClient, first: date, last: date,
                   tz: str = config.TIMEZONE,
                   pad_hours: int = config.FETCH_PAD_HOURS) -> WindowResult:
    """Band minutes per local day for first..last (inclusive), deduplicated."""
    zone = ZoneInfo(tz)
    after = datetime.combine(first, time.min, zone) - timedelta(hours=pad_hours)
    before = datetime.combine(last + timedelta(days=1), time.min, zone) + timedelta(hours=pad_hours)
    summaries = client.list_activities(int(after.timestamp()), int(before.timestamp()))

    acts: dict[str, Activity] = {}
    sources: dict[str, str | None] = {}
    for s in summaries:
        if not s.get("has_heartrate"):
            continue
        aid = str(s["id"])
        acts[aid] = Activity(aid, _parse_utc(s["start_date"]), float(s.get("elapsed_time") or 0),
                             "unknown", True)
        sources[aid] = source_from_summary(s)

    # The source only matters when an activity may be a duplicate: fetch the
    # detail (device_name) just for those, to save rate-limit budget.
    ids = sorted(acts, key=lambda i: acts[i].start)
    for i, a in enumerate(ids):
        for b in ids[i + 1:]:
            if acts[b].start > acts[a].end + timedelta(seconds=config.DEDUPE_START_TOL_S):
                break
            if is_duplicate(acts[a], acts[b]):
                for x in (a, b):
                    if sources[x] is None:
                        detail = client.get_activity(x) or {}
                        sources[x] = detect_source(detail.get("device_name"))
    for aid, a in acts.items():
        acts[aid] = Activity(a.id, a.start, a.duration_s, sources[aid] or "unknown", True)

    # Dedupe, then fetch streams of the kept ones. If a kept activity's stream
    # has no usable HR, mark it so and dedupe again: the next source wins.
    streams: dict[str, tuple[list[float], list[float]]] = {}
    while True:
        kept, decisions = deduplicate(acts.values())
        retry = False
        for k in kept:
            if not k.has_hr or k.id in streams:
                continue
            t, hr = client.get_hr_stream(k.id)
            streams[k.id] = (t, hr)
            if len(hr) < 2:
                acts[k.id] = Activity(k.id, k.start, k.duration_s, k.source, False)
                retry = True
        if not retry:
            break

    per_day: dict[date, list[float]] = {}
    d = first
    while d <= last:
        per_day[d] = [0.0] * N_BANDS
        d += timedelta(days=1)
    used = 0
    kept_ids = set()
    for k in kept:
        day = local_date(k.start, tz)
        if not (first <= day <= last) or not k.has_hr:
            continue
        t, hr = streams[k.id]
        for i, m in enumerate(band_minutes(t, hr)):
            per_day[day][i] += m
        used += 1
        kept_ids.add(k.id)
    decisions = [dc for dc in decisions if dc.kept_id in kept_ids]
    return WindowResult(per_day, decisions, used)


@dataclass
class RunReport:
    processed: list[tuple[date, date]] = field(default_factory=list)
    stopped_early: bool = False
    reason: str = ""
    done_through: date | None = None
    requests: int = 0
    activities_used: int = 0


def run(client: StravaClient, today: date,
        csv_path: str | Path = config.DAILY_CSV,
        log_path: str | Path = config.DEDUPE_LOG,
        start_date: date = config.START_DATE,
        refresh_days: int = config.REFRESH_DAYS,
        chunk_days: int = config.CHUNK_DAYS) -> RunReport:
    table = read_daily(csv_path)
    # Only trust a contiguous history from start_date.
    done_through = start_date - timedelta(days=1)
    while done_through + timedelta(days=1) in table:
        done_through += timedelta(days=1)
    table = {d: v for d, v in table.items() if start_date <= d <= done_through}

    begin = max(start_date, min(done_through + timedelta(days=1),
                                today - timedelta(days=refresh_days - 1)))
    rep = RunReport(done_through=done_through if done_through >= start_date else None)
    first = begin
    while first <= today:
        last = min(today, first + timedelta(days=chunk_days - 1))
        try:
            res = process_window(client, first, last)
        except RateLimitExhausted as e:
            rep.stopped_early, rep.reason = True, str(e)
            break
        table.update(res.per_day)
        rows = series_from_daily(table, start=start_date, end=last)
        write_daily(csv_path, rows)
        write_dedupe_log(log_path, res.decisions)
        rep.processed.append((first, last))
        rep.activities_used += res.activities_used
        rep.done_through = max(last, rep.done_through or last)
        first = last + timedelta(days=1)
    rep.requests = client.limiter.requests
    return rep
