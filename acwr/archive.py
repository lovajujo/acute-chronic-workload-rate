"""Read HR streams from a Strava bulk archive (FIT / GPX, plain or .gz).

Only timestamps and heart rate are kept; GPS is never read into the result,
so nothing here can leak position data into the repo.

FIT needs the optional `fitdecode` package (pip install fitdecode).
Archive file names are the Strava activity id (e.g. activities/6853465239.fit.gz),
which is used as the activity id.
"""

from __future__ import annotations

import gzip
import io
import xml.etree.ElementTree as ET
from collections import Counter
from dataclasses import dataclass
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Iterable

from . import config
from .calc import band_minutes, local_date
from .dedupe import Activity, detect_source


@dataclass
class ParsedActivity:
    id: str
    start: datetime            # timezone-aware UTC
    duration_s: float          # elapsed (FIT session value, else first to last sample)
    source: str
    time_s: list[float]        # seconds since start, only samples with HR
    heartrate: list[float]
    sport: str | None = None
    file_type: str = ""        # "fit" / "gpx" (inner type for .gz)
    raw_source: str | None = None   # FIT manufacturer or GPX creator, as found
    timer_s: float | None = None    # FIT moving/timer time, if present
    n_records: int = 0              # all samples, with or without HR

    @property
    def has_hr(self) -> bool:
        return len(self.heartrate) >= 2

    @property
    def hr_fraction(self) -> float:
        """Share of samples that carry HR (dropouts lower it)."""
        return len(self.heartrate) / self.n_records if self.n_records else 0.0

    def local_day(self, tz: str = config.TIMEZONE) -> date:
        return local_date(self.start, tz)

    def in_scope(self, start_date: date = config.START_DATE, tz: str = config.TIMEZONE) -> bool:
        """START_DATE is compared with the LOCAL start day, so a session at
        00:30 Budapest on 1 Jan (23:30 UTC on 31 Dec) is in scope."""
        return self.local_day(tz) >= start_date

    def to_activity(self) -> Activity:
        return Activity(self.id, self.start, self.duration_s, self.source, self.has_hr)

    def band_minutes(self, **kw) -> list[float]:
        return band_minutes(self.time_s, self.heartrate, **kw)


# --- file type ---------------------------------------------------------------

def _activity_id(path: Path) -> str:
    name = path.name
    for suf in (".gz", ".fit", ".gpx", ".tcx"):
        if name.lower().endswith(suf):
            name = name[: -len(suf)]
    return name.split("-")[-1]  # tolerate "prefix-<id>" upload names


def read_payload(path: str | Path) -> tuple[str, bytes]:
    """Return (inner file type, decompressed bytes).

    The type comes from the inner extension (x.fit.gz -> fit). If that is
    missing or unknown, the content is sniffed: FIT files carry ".FIT" at
    byte 8, GPX starts with XML.
    """
    path = Path(path)
    data = path.read_bytes()
    name = path.name.lower()
    if name.endswith(".gz"):
        data = gzip.decompress(data)
        name = name[:-3]
    ext = name.rsplit(".", 1)[-1] if "." in name else ""
    if ext in ("fit", "gpx"):
        return ext, data
    if data[8:12] == b".FIT":
        return "fit", data
    if data.lstrip()[:5] in (b"<?xml", b"<gpx ") and b"<gpx" in data[:2048]:
        return "gpx", data
    return ext or "unknown", data


def _utc(dt: datetime) -> datetime:
    return dt.replace(tzinfo=timezone.utc) if dt.tzinfo is None else dt.astimezone(timezone.utc)


# --- FIT ---------------------------------------------------------------------

def from_fit_messages(act_id: str, messages: Iterable[tuple[str, dict]]) -> ParsedActivity:
    """Build a ParsedActivity from (message name, fields) pairs. Kept separate
    from the decoder so it can be unit-tested without a binary FIT file."""
    manufacturer = sport = session_start = elapsed = timer = first_ts = None
    samples: list[tuple[datetime, float]] = []
    n_records = 0
    for name, f in messages:
        if name == "file_id" and manufacturer is None:
            manufacturer = f.get("manufacturer")
        elif name == "session":
            session_start = f.get("start_time") or session_start
            elapsed = f.get("total_elapsed_time") or elapsed
            timer = f.get("total_timer_time") or timer
            sport = f.get("sport") or sport
        elif name == "record":
            ts, hr = f.get("timestamp"), f.get("heart_rate")
            if ts is None:
                continue
            n_records += 1
            ts = _utc(ts)
            if first_ts is None or ts < first_ts:
                first_ts = ts
            if hr is not None and hr > 0:
                samples.append((ts, float(hr)))
    samples.sort(key=lambda s: s[0])
    start = _utc(session_start) if session_start else first_ts
    if start is None:
        raise ValueError(f"{act_id}: no start time")
    if elapsed is None:
        elapsed = (samples[-1][0] - start).total_seconds() if samples else 0.0
    return ParsedActivity(
        id=act_id,
        start=start,
        duration_s=float(elapsed),
        source=detect_source(None, manufacturer),
        time_s=[(t - start).total_seconds() for t, _ in samples],
        heartrate=[h for _, h in samples],
        sport=str(sport) if sport is not None else None,
        file_type="fit",
        raw_source=str(manufacturer) if manufacturer is not None else None,
        timer_s=float(timer) if timer is not None else None,
        n_records=n_records,
    )


_FIT_FIELDS = {
    "file_id": ("manufacturer",),
    "session": ("start_time", "total_elapsed_time", "total_timer_time", "sport"),
    "record": ("timestamp", "heart_rate"),
}


def parse_fit_bytes(act_id: str, data: bytes) -> ParsedActivity:
    import fitdecode  # optional dependency

    def messages():
        with fitdecode.FitReader(io.BytesIO(data)) as fr:
            for frame in fr:
                if isinstance(frame, fitdecode.FitDataMessage) and frame.name in _FIT_FIELDS:
                    yield frame.name, {k: frame.get_value(k, fallback=None) for k in _FIT_FIELDS[frame.name]}

    return from_fit_messages(act_id, messages())


# --- GPX ---------------------------------------------------------------------

def _local(tag: str) -> str:
    return tag.rsplit("}", 1)[-1]


def parse_gpx_bytes(act_id: str, data: bytes) -> ParsedActivity:
    """GPX: HR only in the Garmin TrackPointExtension (<gpxtpx:hr>)."""
    root = ET.fromstring(data)
    creator = root.get("creator", "") or None
    sport = None
    points: list[tuple[datetime, float | None]] = []
    for el in root.iter():
        tag = _local(el.tag)
        if tag == "type" and sport is None:
            sport = (el.text or "").strip() or None
        elif tag == "trkpt":
            ts = hr = None
            for child in el.iter():
                ct = _local(child.tag)
                if ct == "time":
                    ts = datetime.fromisoformat((child.text or "").strip().replace("Z", "+00:00"))
                elif ct == "hr" and child.text:
                    hr = float(child.text)
            if ts is not None:
                points.append((_utc(ts), hr))
    if not points:
        raise ValueError(f"{act_id}: no trackpoints")
    points.sort(key=lambda p: p[0])
    start = points[0][0]
    hr_pts = [(t, h) for t, h in points if h is not None and h > 0]
    return ParsedActivity(
        id=act_id,
        start=start,
        duration_s=(points[-1][0] - start).total_seconds(),
        # "StravaGPX" is Strava's export format, not the recorder.
        source=detect_source(creator if creator and "strava" not in creator.lower() else None),
        time_s=[(t - start).total_seconds() for t, _ in hr_pts],
        heartrate=[h for _, h in hr_pts],
        sport=sport,
        file_type="gpx",
        raw_source=creator,
        n_records=len(points),
    )


# --- entry points ------------------------------------------------------------

def parse_file(path: str | Path) -> ParsedActivity:
    path = Path(path)
    kind, data = read_payload(path)
    if kind == "fit":
        return parse_fit_bytes(_activity_id(path), data)
    if kind == "gpx":
        return parse_gpx_bytes(_activity_id(path), data)
    raise ValueError(f"unsupported file type ({kind}): {path.name}")


# Backwards-compatible names
def parse_fit(path):
    return parse_file(path)


def parse_gpx(path):
    return parse_file(path)


@dataclass
class LoadResult:
    activities: list[ParsedActivity]       # parsed, in scope (may lack HR)
    out_of_scope: list[ParsedActivity]     # before START_DATE
    errors: list[tuple[str, str]]          # (file name, reason)


def load_archive(paths: Iterable[str | Path], start_date: date = config.START_DATE) -> LoadResult:
    res = LoadResult([], [], [])
    for p in paths:
        try:
            a = parse_file(p)
        except Exception as e:  # keep going; report at the end
            res.errors.append((Path(p).name, f"{type(e).__name__}: {e}"))
            continue
        (res.activities if a.in_scope(start_date) else res.out_of_scope).append(a)
    return res


def summarize(res: LoadResult) -> dict:
    """Counts the SPEC asks for before fixing the source rule."""
    allp = res.activities + res.out_of_scope
    return {
        "files": len(allp) + len(res.errors),
        "errors": len(res.errors),
        "by_type": dict(Counter(a.file_type for a in allp)),
        "in_scope": len(res.activities),
        "out_of_scope": len(res.out_of_scope),
        "in_scope_with_hr": sum(a.has_hr for a in res.activities),
        "raw_source": dict(Counter(f"{a.file_type}:{a.raw_source}" for a in allp)),
        "source": dict(Counter(a.source for a in res.activities)),
    }
