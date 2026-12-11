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


@dataclass
class Coverage:
    """HR accounting for one activity, inside its timer segments."""
    band_s: list[float]          # seconds per band (covered time only)
    timer_s: float               # running-timer time
    covered_s: float             # timer time with a usable HR value
    long_gaps: int = 0           # gaps inside the timer longer than carry_s

    @property
    def coverage(self) -> float:
        return self.covered_s / self.timer_s if self.timer_s > 0 else 0.0


def gap_segments(rec_t: Sequence[float], max_gap_s: float = config.MAX_GAP_S) -> list[tuple[float, float]]:
    """Fallback timer for files without one: split the record times at gaps
    longer than max_gap_s (pauses). Returns [(start, end), ...]."""
    ts = sorted(rec_t)
    if not ts:
        return []
    segs, a = [], ts[0]
    for x, y in zip(ts, ts[1:]):
        if y - x > max_gap_s:
            segs.append((a, x))
            a = y
    segs.append((a, ts[-1]))
    return [(a, b) for a, b in segs if b > a]


def timer_coverage(
    rec_t: Sequence[float],
    rec_hr: Sequence[float | None],
    segments: Sequence[tuple[float, float]],
    carry_s: float,
    hr_max: float = config.HR_MAX,
    bands=config.BANDS,
) -> Coverage:
    """Band time and HR coverage, counted only inside timer segments.

    rec_t / rec_hr: every record (seconds since start), HR None where the
    record has none. Each record's HR is carried forward to the next record
    (or to the segment end for the last one) if that gap is <= carry_s.
    A longer gap, or a record without HR, is missing data. Time outside
    the segments (paused timer) counts neither as timer nor as covered.
    HR outside all bands is covered (it was measured) but adds no load.
    """
    if len(rec_t) != len(rec_hr):
        raise ValueError("time and heartrate lists must have equal length")
    segs = sorted((float(a), float(b)) for a, b in segments if b > a)
    out = [0.0] * len(bands)
    timer = sum(b - a for a, b in segs)
    covered, long_gaps = 0.0, 0
    order = sorted(range(len(rec_t)), key=lambda i: rec_t[i])
    ts = [float(rec_t[i]) for i in order]
    hs = [rec_hr[i] for i in order]
    for a, b in segs:
        for i, t in enumerate(ts):
            nxt = ts[i + 1] if i + 1 < len(ts) else b
            if nxt <= a or t >= b:
                continue
            if i + 1 == len(ts) or nxt > b:
                nxt = min(nxt, b)
            x0, x1 = max(t, a), min(nxt, b)
            if x1 <= x0:
                continue
            gap = nxt - t
            if gap > carry_s:
                long_gaps += 1
                continue
            hr = hs[i]
            if hr is None or hr <= 0 or (isinstance(hr, float) and math.isnan(hr)):
                continue
            covered += x1 - x0
            k = band_index(hr, hr_max, bands)
            if k is not None:
                out[k] += x1 - x0
    return Coverage(band_s=out, timer_s=timer, covered_s=covered, long_gaps=long_gaps)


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
    excluded: bool = False   # load missing: a session that day had poor HR coverage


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
    excluded: Iterable[date] = (),
) -> list[DailyRow]:
    """Gap-free daily table from band minutes per local day.

    Days absent from per_day are rest days (load 0). Days in `excluded` have
    MISSING load: they are skipped by the EWMA (no update that day; the value
    carries over unchanged to the next day) and get no ACWR. Their band
    minutes and EWMA fields are None.
    """
    excluded = set(excluded)
    days_known = set(per_day) | excluded
    if not days_known and (start is None or end is None):
        return []
    first = start or min(days_known)
    last = end or max(days_known)
    if last < first:
        raise ValueError("end is before start")

    lam_a, lam_c = 2.0 / (acute_n + 1), 2.0 / (chronic_n + 1)
    ea = ec = 0.0
    rows: list[DailyRow] = []
    d, i = first, 0
    while d <= last:
        if d in excluded:
            rows.append(DailyRow(date=d, band_minutes=[None] * N_BANDS, hr_exertion=None,
                                 ewma7=None, ewma28=None, acwr=None, excluded=True))
        else:
            mins = list(per_day.get(d, [0.0] * N_BANDS))
            if len(mins) != N_BANDS:
                raise ValueError(f"expected {N_BANDS} band values")
            load = hr_exertion(mins)
            ea = lam_a * load + (1 - lam_a) * ea
            ec = lam_c * load + (1 - lam_c) * ec
            rows.append(DailyRow(date=d, band_minutes=mins, hr_exertion=load, ewma7=ea,
                                 ewma28=ec, acwr=ea / ec if ec > 0 else None))
        rows[-1].warmup = i < warmup_days
        d += timedelta(days=1)
        i += 1
    return rows
