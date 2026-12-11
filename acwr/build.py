"""Archive pipeline core: parsed activities -> dedupe -> exclusion -> daily table.

Shared by scripts/build_from_archive.py (Version A) and, later, the Garmin
fetcher (Version B). Pure logic plus small CSV writers; aggregates only.
"""

from __future__ import annotations

import csv
from dataclasses import dataclass
from datetime import date
from pathlib import Path
from typing import Iterable, Sequence

from . import config
from .calc import N_BANDS, DailyRow, Coverage, local_date, series_from_daily
from .dedupe import Activity, Decision, deduplicate


@dataclass
class Session:
    """One recorded activity, reduced to what the pipeline needs (no GPS)."""
    activity: Activity           # id, start, duration, source, has_hr, hr_coverage
    cov: Coverage                # band seconds, timer, covered

    @property
    def day(self) -> date:
        return local_date(self.activity.start)


@dataclass
class Excluded:
    date: date
    id: str
    source: str
    timer_min: float
    hr_covered_min: float
    hr_coverage: float
    reason: str                  # "no_hr" or "low_coverage"


@dataclass
class BuildResult:
    rows: list[DailyRow]
    decisions: list[Decision]
    excluded: list[Excluded]
    kept: list[Session]


def exclusion_reason(cov: Coverage, threshold: float = config.EXCLUDE_COVERAGE) -> str | None:
    if cov.covered_s <= 0:
        return "no_hr"
    if cov.coverage < threshold:
        return "low_coverage"
    return None


def build(
    sessions: Iterable[Session],
    start: date = config.START_DATE,
    end: date | None = None,
    threshold: float = config.EXCLUDE_COVERAGE,
) -> BuildResult:
    """Dedupe (a copy with good coverage beats a poor one), then exclude kept
    sessions with poor coverage. A day with any excluded session is an
    excluded day: its load is missing, not 0, even if other sessions that day
    were good."""
    sessions = [s for s in sessions if s.day >= start and (end is None or s.day <= end)]
    by_id = {s.activity.id: s for s in sessions}
    kept_acts, decisions = deduplicate(s.activity for s in sessions)
    kept = [by_id[a.id] for a in kept_acts]

    per_day: dict[date, list[float]] = {}
    excluded: list[Excluded] = []
    for s in kept:
        reason = exclusion_reason(s.cov, threshold)
        if reason:
            excluded.append(Excluded(s.day, s.activity.id, s.activity.source, s.cov.timer_s / 60,
                                     s.cov.covered_s / 60, s.cov.coverage, reason))
            continue
        acc = per_day.setdefault(s.day, [0.0] * N_BANDS)
        for i, sec in enumerate(s.cov.band_s):
            acc[i] += sec / 60.0
    excluded_days = {e.date for e in excluded}
    last = end or max([s.day for s in kept] or [start])
    rows = series_from_daily(per_day, start=start, end=last, excluded=excluded_days)
    return BuildResult(rows=rows, decisions=decisions, excluded=excluded, kept=kept)


EXCLUDED_FIELDS = ("date", "source", "timer_min", "hr_covered_min", "hr_coverage", "reason")


def write_excluded(path: str | Path, excluded: Sequence[Excluded]) -> None:
    """data/excluded_sessions.csv: one row per excluded session (no GPS, no ids)."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", newline="") as f:
        w = csv.writer(f)
        w.writerow(EXCLUDED_FIELDS)
        for e in sorted(excluded, key=lambda e: (e.date, e.id)):
            w.writerow([e.date.isoformat(), e.source, f"{e.timer_min:.1f}",
                        f"{e.hr_covered_min:.1f}", f"{e.hr_coverage:.3f}", e.reason])
