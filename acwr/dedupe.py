"""Deduplicate activities recorded by several devices (Polar / Garmin / Strava).

Runs BEFORE daily load. Pure logic plus a small CSV writer; no network.

Source rule (checked on 77 archive files, docs/validation.md): FIT
file_id.manufacturer is "garmin" or "polar_electro" in every FIT file, so it
decides the source. GPX exports say creator="StravaGPX" (the exporter, not
the recorder) and give "unknown". For API data, Strava's device_name is used.

Rule:
1. Two activities are duplicates if their time ranges overlap by more than
   DEDUPE_MIN_OVERLAP of the shorter one, or their starts are within
   DEDUPE_START_TOL_S. Title and sport type are ignored.
2. Duplicates are linked into groups (connected components).
3. Within a group, activities are ranked by: usable HR (has HR and coverage
   >= EXCLUDE_COVERAGE), then has any HR, then source priority (Polar > Garmin > Strava > unknown), then longer duration, then id.
   Greedily: the best is kept; everything that duplicates a kept activity is
   dropped; anything left that duplicates no kept activity is also kept. So a
   long Garmin recording spanning two back-to-back Polar sessions drops the
   Garmin but keeps both Polar sessions.
4. Nothing is averaged or summed across sources.
"""

from __future__ import annotations

import csv
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path
from typing import Iterable, Sequence

from . import config

# Garmin device names as they appear in Strava's device_name (e.g. "Garmin Forerunner 255").
_GARMIN_HINTS = ("garmin", "forerunner", "fenix", "fēnix", "venu", "vivoactive",
                 "instinct", "epix", "enduro", "edge", "approach")
# FIT file_id.manufacturer numeric ids (FIT SDK profile).
_FIT_MANUFACTURER_IDS = {1: "garmin", 123: "polar"}


def detect_source(device_name: str | None = None, manufacturer: str | int | None = None) -> str:
    """Map Strava device_name and/or FIT file_id manufacturer to a source label.

    Returns "polar", "garmin", "strava" or "unknown". FIT manufacturer wins
    when given, because it comes from the recording device itself.
    """
    if manufacturer is not None:
        if isinstance(manufacturer, int):
            src = _FIT_MANUFACTURER_IDS.get(manufacturer)
        else:
            # FIT profile strings are e.g. "garmin", "polar_electro".
            m = manufacturer.strip().lower()
            src = "polar" if "polar" in m else "garmin" if "garmin" in m else None
        if src:
            return src
    name = (device_name or "").strip().lower()
    if "polar" in name:
        return "polar"
    if any(h in name for h in _GARMIN_HINTS):
        return "garmin"
    if "strava" in name:
        return "strava"
    return "unknown"


@dataclass(frozen=True)
class Activity:
    id: str
    start: datetime          # timezone-aware
    duration_s: float        # elapsed time
    source: str              # polar / garmin / strava / unknown
    has_hr: bool
    hr_coverage: float | None = None   # share of timer time with HR; None = not known

    @property
    def usable(self) -> bool:
        """Has HR and (if known) coverage at or above EXCLUDE_COVERAGE."""
        return self.has_hr and (self.hr_coverage is None or self.hr_coverage >= config.EXCLUDE_COVERAGE)

    @property
    def end(self) -> datetime:
        return self.start + timedelta(seconds=self.duration_s)


@dataclass(frozen=True)
class Decision:
    kept_id: str
    kept_source: str
    dropped_ids: tuple[str, ...]
    dropped_sources: tuple[str, ...]
    overlap_pcts: tuple[float, ...]   # overlap of each dropped one with its kept match, % of shorter


def overlap_fraction(a: Activity, b: Activity) -> float:
    """Overlap as a fraction of the shorter activity (0 if either has no duration)."""
    shorter = min(a.duration_s, b.duration_s)
    if shorter <= 0:
        return 0.0
    ov = (min(a.end, b.end) - max(a.start, b.start)).total_seconds()
    return max(0.0, ov) / shorter


def is_duplicate(
    a: Activity,
    b: Activity,
    min_overlap: float = config.DEDUPE_MIN_OVERLAP,
    start_tol_s: float = config.DEDUPE_START_TOL_S,
) -> bool:
    if abs((a.start - b.start).total_seconds()) <= start_tol_s:
        return True
    return overlap_fraction(a, b) > min_overlap


def _rank(a: Activity):
    pri = config.SOURCE_PRIORITY.get(a.source, config.SOURCE_PRIORITY["unknown"])
    # Sort ascending, so negate "bigger is better" fields.
    return (not a.usable, not a.has_hr, -pri, -a.duration_s, a.id)


def deduplicate(
    activities: Iterable[Activity], **kw
) -> tuple[list[Activity], list[Decision]]:
    """Return (kept activities sorted by start, decisions for groups that dropped something)."""
    acts = sorted(activities, key=lambda a: (a.start, a.id))
    if len({a.id for a in acts}) != len(acts):
        raise ValueError("activity ids must be unique")
    for a in acts:
        if a.start.tzinfo is None:
            raise ValueError(f"activity {a.id}: start must be timezone-aware")

    # Union-find over duplicate pairs. Sorted by start, so we can stop scanning
    # once a later activity starts after this one ends (+ start tolerance).
    parent = list(range(len(acts)))

    def find(i):
        while parent[i] != i:
            parent[i] = parent[parent[i]]
            i = parent[i]
        return i

    tol = timedelta(seconds=kw.get("start_tol_s", config.DEDUPE_START_TOL_S))
    for i, a in enumerate(acts):
        horizon = max(a.end, a.start + tol)
        for j in range(i + 1, len(acts)):
            b = acts[j]
            if b.start > horizon:
                break
            if is_duplicate(a, b, **kw):
                parent[find(j)] = find(i)

    groups: dict[int, list[Activity]] = {}
    for i, a in enumerate(acts):
        groups.setdefault(find(i), []).append(a)

    kept: list[Activity] = []
    decisions: list[Decision] = []
    for members in groups.values():
        group_kept: list[Activity] = []
        dropped_by: dict[str, list[tuple[Activity, float]]] = {}
        for a in sorted(members, key=_rank):
            match = next((k for k in group_kept if is_duplicate(a, k, **kw)), None)
            if match is None:
                group_kept.append(a)
            else:
                dropped_by.setdefault(match.id, []).append((a, overlap_fraction(a, match)))
        kept.extend(group_kept)
        for k in group_kept:
            drops = dropped_by.get(k.id)
            if drops:
                decisions.append(Decision(
                    kept_id=k.id,
                    kept_source=k.source,
                    dropped_ids=tuple(d.id for d, _ in drops),
                    dropped_sources=tuple(d.source for d, _ in drops),
                    overlap_pcts=tuple(round(f * 100, 1) for _, f in drops),
                ))

    kept.sort(key=lambda a: (a.start, a.id))
    decisions.sort(key=lambda d: d.kept_id)
    return kept, decisions


LOG_FIELDS = ("kept_id", "kept_source", "dropped_ids", "dropped_sources", "overlap_pct")


def write_dedupe_log(path: str | Path, decisions: Sequence[Decision]) -> None:
    """Write decisions to CSV. Lists are ';'-joined. Rows are upserted by kept_id,
    so re-running over the same activities does not create duplicate rows."""
    path = Path(path)
    rows: dict[str, dict] = {}
    if path.exists():
        with path.open(newline="") as f:
            for r in csv.DictReader(f):
                rows[r["kept_id"]] = r
    for d in decisions:
        rows[d.kept_id] = {
            "kept_id": d.kept_id,
            "kept_source": d.kept_source,
            "dropped_ids": ";".join(d.dropped_ids),
            "dropped_sources": ";".join(d.dropped_sources),
            "overlap_pct": ";".join(f"{p:g}" for p in d.overlap_pcts),
        }
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=LOG_FIELDS)
        w.writeheader()
        for k in sorted(rows):
            w.writerow(rows[k])
