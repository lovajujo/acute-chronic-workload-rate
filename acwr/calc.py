"""Pure calculation functions: HR stream -> band minutes -> daily load -> EWMA/ACWR."""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from typing import Iterable, Sequence
from zoneinfo import ZoneInfo

from . import config

N_BANDS = len(config.BANDS)


def band_index(hr: float, hr_max: float = config.HR_MAX, bands=config.BANDS) -> int | None:
    """0-based band index for one HR value, or None if outside all bands.

    Bands are left-closed in bpm: lo*hr_max/100 <= hr < hi*hr_max/100,
    with lo/hi integer percents so edges like 107.25 are exact.
    """
    if hr is None or (isinstance(hr, float) and math.isnan(hr)):
        return None
    for i, (lo, hi, _w) in enumerate(bands):
        if lo * hr_max / 100 <= hr < hi * hr_max / 100:
            return i
    return None


def band_seconds(
    time_s: Sequence[float],
    heartrate: Sequence[float],
    hr_max: float = config.HR_MAX,
    max_gap_s: float = config.MAX_GAP_S,
    bands=config.BANDS,
) -> list[float]:
    """Seconds spent in each band from a Strava-style stream (time + heartrate).

    Each interval [t_i, t_{i+1}) is credited to the band of heartrate[i]
    (the sample that opens the interval). Intervals with dt > max_gap_s are
    pauses and are dropped entirely; non-positive dt is ignored. The last
    sample opens no interval, so it adds no time.
    """
    if len(time_s) != len(heartrate):
        raise ValueError("time and heartrate streams must have equal length")
    out = [0.0] * len(bands)
    for i in range(len(time_s) - 1):
        dt = time_s[i + 1] - time_s[i]
        if dt <= 0 or dt > max_gap_s:
            continue
        b = band_index(heartrate[i], hr_max, bands)
        if b is not None:
            out[b] += dt
    return out


def band_minutes(time_s, heartrate, **kw) -> list[float]:
    return [s / 60.0 for s in band_seconds(time_s, heartrate, **kw)]


def hr_exertion(minutes_per_band: Sequence[float], bands=config.BANDS) -> float:
    """Sum over bands of minutes x weight."""
    if len(minutes_per_band) != len(bands):
        raise ValueError(f"expected {len(bands)} band values")
    return sum(m * w for m, (_lo, _hi, w) in zip(minutes_per_band, bands))


def local_date(start_utc: datetime, tz: str = config.TIMEZONE) -> date:
    """Local calendar day of an activity start (start must be timezone-aware)."""
    if start_utc.tzinfo is None:
        raise ValueError("start time must be timezone-aware")
    return start_utc.astimezone(ZoneInfo(tz)).date()


@dataclass
class DailyRow:
    date: date
    band_minutes: list[float] = field(default_factory=lambda: [0.0] * N_BANDS)
    hr_exertion: float = 0.0
    ewma7: float = 0.0
    ewma28: float = 0.0
    acwr: float | None = None
    warmup: bool = True


def ewma(loads: Iterable[float], n: int, seed: float = 0.0) -> list[float]:
    """EWMA with lambda = 2/(n+1): E_t = lambda*x_t + (1-lambda)*E_{t-1}, E_{-1} = seed."""
    lam = 2.0 / (n + 1)
    prev = seed
    out = []
    for x in loads:
        prev = lam * x + (1 - lam) * prev
        out.append(prev)
    return out


def daily_series(
    activities: Iterable[tuple[datetime, Sequence[float]]],
    end: date | None = None,
    start: date | None = None,
    tz: str = config.TIMEZONE,
    acute_n: int = config.ACUTE_N,
    chronic_n: int = config.CHRONIC_N,
    warmup_days: int = config.WARMUP_DAYS,
) -> list[DailyRow]:
    """Build the full, gap-free daily table.

    activities: (timezone-aware start time, band minutes) per activity.
    Each activity counts on the local day it starts. Every day from `start`
    (default: first activity day) to `end` (default: last activity day) gets
    a row; rest days have load 0. EWMAs are recomputed over the whole range.
    """
    per_day: dict[date, list[float]] = {}
    for start_dt, mins in activities:
        if len(mins) != N_BANDS:
            raise ValueError(f"expected {N_BANDS} band values")
        d = local_date(start_dt, tz)
        acc = per_day.setdefault(d, [0.0] * N_BANDS)
        for i, m in enumerate(mins):
            acc[i] += m
    return series_from_daily(per_day, start=start, end=end, acute_n=acute_n,
                             chronic_n=chronic_n, warmup_days=warmup_days)


def series_from_daily(
    per_day: dict[date, Sequence[float]],
    start: date | None = None,
    end: date | None = None,
    acute_n: int = config.ACUTE_N,
    chronic_n: int = config.CHRONIC_N,
    warmup_days: int = config.WARMUP_DAYS,
) -> list[DailyRow]:
    """Gap-free daily table from band minutes per local day (missing days = rest)."""
    if not per_day and (start is None or end is None):
        return []
    first = start or min(per_day)
    last = end or max(per_day)
    if last < first:
        raise ValueError("end is before start")

    rows: list[DailyRow] = []
    d = first
    while d <= last:
        mins = list(per_day.get(d, [0.0] * N_BANDS))
        if len(mins) != N_BANDS:
            raise ValueError(f"expected {N_BANDS} band values")
        rows.append(DailyRow(date=d, band_minutes=mins, hr_exertion=hr_exertion(mins)))
        d += timedelta(days=1)

    loads = [r.hr_exertion for r in rows]
    for r, a, c in zip(rows, ewma(loads, acute_n), ewma(loads, chronic_n)):
        r.ewma7, r.ewma28 = a, c
        r.acwr = a / c if c > 0 else None
    for i, r in enumerate(rows):
        r.warmup = i < warmup_days
    return rows
