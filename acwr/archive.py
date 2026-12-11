"""Read HR streams from a Strava bulk archive (FIT / FIT.gz / GPX).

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
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Iterable

from .calc import band_minutes
from .dedupe import Activity, detect_source


@dataclass
class ParsedActivity:
    id: str
    start: datetime            # timezone-aware UTC
    duration_s: float          # elapsed (first to last sample, or FIT session value)
    source: str
    time_s: list[float]        # seconds since start, only samples with HR
    heartrate: list[float]
    sport: str | None = None

    @property
    def has_hr(self) -> bool:
        return len(self.heartrate) >= 2

    def to_activity(self) -> Activity:
        return Activity(self.id, self.start, self.duration_s, self.source, self.has_hr)

    def band_minutes(self, **kw) -> list[float]:
        return band_minutes(self.time_s, self.heartrate, **kw)


def _activity_id(path: Path) -> str:
    name = path.name
    for suf in (".gz", ".fit", ".gpx", ".tcx"):
        if name.lower().endswith(suf):
            name = name[: -len(suf)]
    return name.split("-")[-1]  # tolerate "prefix-<id>" upload names


def _open_bytes(path: Path) -> bytes:
    data = path.read_bytes()
    return gzip.decompress(data) if path.name.lower().endswith(".gz") else data


def _utc(dt: datetime) -> datetime:
    return dt.replace(tzinfo=timezone.utc) if dt.tzinfo is None else dt.astimezone(timezone.utc)


# --- FIT ---------------------------------------------------------------------

def from_fit_messages(act_id: str, messages: Iterable[tuple[str, dict]]) -> ParsedActivity:
    """Build a ParsedActivity from (message name, fields) pairs. Kept separate
    from the decoder so it can be unit-tested without a binary FIT file."""
    manufacturer = None
    sport = None
    session_start = None
    elapsed = None
    samples: list[tuple[datetime, float]] = []
    first_ts = None
    for name, f in messages:
        if name == "file_id" and manufacturer is None:
            manufacturer = f.get("manufacturer")
        elif name == "session":
            session_start = f.get("start_time") or session_start
            elapsed = f.get("total_elapsed_time") or elapsed
            sport = f.get("sport") or sport
        elif name == "record":
            ts, hr = f.get("timestamp"), f.get("heart_rate")
            if ts is not None and (first_ts is None or _utc(ts) < first_ts):
                first_ts = _utc(ts)
            if ts is not None and hr is not None and hr > 0:
                samples.append((_utc(ts), float(hr)))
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
    )


def parse_fit(path: str | Path) -> ParsedActivity:
    import fitdecode  # optional dependency

    path = Path(path)
    wanted = {
        "file_id": ("manufacturer",),
        "session": ("start_time", "total_elapsed_time", "sport"),
        "record": ("timestamp", "heart_rate"),
    }

    def messages():
        with fitdecode.FitReader(io.BytesIO(_open_bytes(path))) as fr:
            for frame in fr:
                if isinstance(frame, fitdecode.FitDataMessage) and frame.name in wanted:
                    yield frame.name, {k: frame.get_value(k, fallback=None) for k in wanted[frame.name]}

    return from_fit_messages(_activity_id(path), messages())


# --- GPX ---------------------------------------------------------------------

def _local(tag: str) -> str:
    return tag.rsplit("}", 1)[-1]


def parse_gpx(path: str | Path) -> ParsedActivity:
    """Strava GPX export. HR, if present, is in a trackpoint extension (<gpxtpx:hr>)."""
    path = Path(path)
    root = ET.fromstring(_open_bytes(path))
    creator = root.get("creator", "")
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
        raise ValueError(f"{path.name}: no trackpoints")
    points.sort(key=lambda p: p[0])
    start = points[0][0]
    hr_pts = [(t, h) for t, h in points if h is not None and h > 0]
    return ParsedActivity(
        id=_activity_id(path),
        start=start,
        duration_s=(points[-1][0] - start).total_seconds(),
        # "StravaGPX" is Strava's *export* format, not the recorder: we can't
        # tell the device from it, so treat as unknown unless the creator says.
        source=detect_source(creator if "strava" not in creator.lower() else None),
        time_s=[(t - start).total_seconds() for t, _ in hr_pts],
        heartrate=[h for _, h in hr_pts],
        sport=sport,
    )


def parse_file(path: str | Path) -> ParsedActivity:
    name = Path(path).name.lower()
    if name.endswith((".fit", ".fit.gz")):
        return parse_fit(path)
    if name.endswith((".gpx", ".gpx.gz")):
        return parse_gpx(path)
    raise ValueError(f"unsupported file type: {path}")
