"""Read HR streams from a Strava bulk archive (FIT / TCX / GPX, plain or .gz).

Only timestamps, heart rate and timer information are kept; GPS is never read
into the result, so nothing here can leak position data into the repo.

Timer: FIT timer start/stop events, TCX laps (StartTime + TotalTimeSeconds).
Files without either (GPX, FIT without events) fall back to splitting the
record times at gaps > MAX_GAP_S.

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
from .calc import Coverage, band_minutes, gap_segments, local_date, timer_coverage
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
    timer_s: float | None = None    # device timer time as the file states it (FIT session / TCX laps)
    n_records: int = 0              # all samples, with or without HR
    rec_t: list[float] | None = None          # every record, seconds since start
    rec_hr: list[float | None] | None = None  # HR per record (None = no HR)
    segments: list[tuple[float, float]] | None = None  # running-timer spans, s since start
    segment_kind: str = "gaps"      # "timer" (FIT events), "laps" (TCX) or "gaps" (fallback)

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

    def carry_s(self) -> float:
        """HR carry-forward limit: per source when the file has a timer,
        else the MAX_GAP_S fallback."""
        if self.segment_kind == "gaps":
            return config.MAX_GAP_S
        return config.CARRY_FORWARD_S.get(self.source, config.MAX_GAP_S)

    def coverage(self) -> Coverage:
        rec_t = self.rec_t if self.rec_t is not None else self.time_s
        rec_hr = self.rec_hr if self.rec_hr is not None else self.heartrate
        segs = self.segments if self.segments else gap_segments(rec_t, config.MAX_GAP_S)
        return timer_coverage(rec_t, rec_hr, segs, self.carry_s())

    @property
    def hr_coverage(self) -> float:
        return self.coverage().coverage

    def excluded(self, threshold: float = config.EXCLUDE_COVERAGE) -> bool:
        return self.coverage().coverage < threshold

    def to_activity(self) -> Activity:
        return Activity(self.id, self.start, self.duration_s, self.source, self.has_hr,
                        hr_coverage=self.coverage().coverage)

    def band_minutes(self, **kw) -> list[float]:
        """Minutes per band, counted inside the timer (see calc.timer_coverage)."""
        if kw:  # legacy call path: plain stream with a fixed gap cap
            return band_minutes(self.time_s, self.heartrate, **kw)
        return [x / 60.0 for x in self.coverage().band_s]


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
    if ext in ("fit", "gpx", "tcx"):
        return ext, data
    if data[8:12] == b".FIT":
        return "fit", data
    if data.lstrip()[:5] in (b"<?xml", b"<gpx ") and b"<gpx" in data[:2048]:
        return "gpx", data
    if b"<TrainingCenterDatabase" in data[:2048]:
        return "tcx", data
    return ext or "unknown", data


def _utc(dt: datetime) -> datetime:
    return dt.replace(tzinfo=timezone.utc) if dt.tzinfo is None else dt.astimezone(timezone.utc)


# --- FIT ---------------------------------------------------------------------

_TIMER_STOPS = {"stop", "stop_all", "stop_disable", "stop_disable_all"}


def timer_segments_from_events(events: Iterable[tuple[datetime, str]], end: datetime | None) -> list[tuple[datetime, datetime]]:
    """Running-timer spans from FIT timer events [(timestamp, event_type)].
    A start opens a span, any stop closes it; a span still open at the end is
    closed at `end` (last record). Repeated starts/stops are ignored."""
    spans, open_at = [], None
    for ts, et in sorted(events, key=lambda e: e[0]):
        if et == "start":
            if open_at is None:
                open_at = ts
        elif et in _TIMER_STOPS and open_at is not None:
            if ts > open_at:
                spans.append((open_at, ts))
            open_at = None
    if open_at is not None and end is not None and end > open_at:
        spans.append((open_at, end))
    return spans


def from_fit_messages(act_id: str, messages: Iterable[tuple[str, dict]]) -> ParsedActivity:
    """Build a ParsedActivity from (message name, fields) pairs. Kept separate
    from the decoder so it can be unit-tested without a binary FIT file."""
    manufacturer = sport = session_start = elapsed = timer = first_ts = None
    records: list[tuple[datetime, float | None]] = []
    events: list[tuple[datetime, str]] = []
    for name, f in messages:
        if name == "file_id" and manufacturer is None:
            manufacturer = f.get("manufacturer")
        elif name == "session":
            session_start = f.get("start_time") or session_start
            elapsed = f.get("total_elapsed_time") or elapsed
            timer = f.get("total_timer_time") or timer
            sport = f.get("sport") or sport
        elif name == "event":
            if f.get("event") == "timer" and f.get("timestamp") is not None and f.get("event_type"):
                events.append((_utc(f["timestamp"]), str(f["event_type"])))
        elif name == "record":
            ts, hr = f.get("timestamp"), f.get("heart_rate")
            if ts is None:
                continue
            ts = _utc(ts)
            if first_ts is None or ts < first_ts:
                first_ts = ts
            records.append((ts, float(hr) if hr is not None and hr > 0 else None))
    records.sort(key=lambda r: r[0])
    start = _utc(session_start) if session_start else first_ts
    if start is None:
        raise ValueError(f"{act_id}: no start time")
    samples = [(t, h) for t, h in records if h is not None]
    if elapsed is None:
        elapsed = (records[-1][0] - start).total_seconds() if records else 0.0
    last = records[-1][0] if records else None
    spans = timer_segments_from_events(events, last)
    rel = lambda t: (t - start).total_seconds()  # noqa: E731
    return ParsedActivity(
        id=act_id,
        start=start,
        duration_s=float(elapsed),
        source=detect_source(None, manufacturer),
        time_s=[rel(t) for t, _ in samples],
        heartrate=[h for _, h in samples],
        sport=str(sport) if sport is not None else None,
        file_type="fit",
        raw_source=str(manufacturer) if manufacturer is not None else None,
        timer_s=float(timer) if timer is not None else None,
        n_records=len(records),
        rec_t=[rel(t) for t, _ in records],
        rec_hr=[h for _, h in records],
        segments=[(rel(a), rel(b)) for a, b in spans] or None,
        segment_kind="timer" if spans else "gaps",
    )


_FIT_FIELDS = {
    "file_id": ("manufacturer",),
    "session": ("start_time", "total_elapsed_time", "total_timer_time", "sport"),
    "event": ("timestamp", "event", "event_type"),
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
    rel = lambda t: (t - start).total_seconds()  # noqa: E731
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
        rec_t=[rel(t) for t, _ in points],
        rec_hr=[h if h is not None and h > 0 else None for _, h in points],
        segment_kind="gaps",
    )


# --- TCX ---------------------------------------------------------------------

def parse_tcx_bytes(act_id: str, data: bytes) -> ParsedActivity:
    """TCX (Garmin Training Center): Polar exports. HR in HeartRateBpm/Value;
    laps (StartTime + TotalTimeSeconds) are the timer. Position is skipped."""
    root = ET.fromstring(data)
    creator = sport = None
    laps: list[tuple[datetime, float]] = []
    points: list[tuple[datetime, float | None]] = []
    for el in root.iter():
        tag = _local(el.tag)
        if tag == "Activity" and sport is None:
            sport = el.get("Sport")
        elif tag == "Creator" and creator is None:
            name = next((c for c in el if _local(c.tag) == "Name"), None)
            creator = (name.text or "").strip() if name is not None else None
        elif tag == "Lap":
            st = el.get("StartTime")
            tt = next((c for c in el if _local(c.tag) == "TotalTimeSeconds"), None)
            if st and tt is not None and tt.text:
                laps.append((_utc(datetime.fromisoformat(st.replace("Z", "+00:00"))), float(tt.text)))
        elif tag == "Trackpoint":
            ts = hr = None
            for c in el:
                ct = _local(c.tag)
                if ct == "Time" and c.text:
                    ts = _utc(datetime.fromisoformat(c.text.strip().replace("Z", "+00:00")))
                elif ct == "HeartRateBpm":
                    v = next((x for x in c if _local(x.tag) == "Value"), None)
                    if v is not None and v.text:
                        hr = float(v.text)
            if ts is not None:
                points.append((ts, hr if hr and hr > 0 else None))
    if not points:
        raise ValueError(f"{act_id}: no trackpoints")
    points.sort(key=lambda p: p[0])
    start = min([points[0][0]] + [a for a, _ in laps])
    rel = lambda t: (t - start).total_seconds()  # noqa: E731
    segs = [(rel(a), rel(a) + d) for a, d in laps if d > 0]
    hr_pts = [(t, h) for t, h in points if h is not None]
    timer = sum(d for _, d in laps) if laps else None
    return ParsedActivity(
        id=act_id,
        start=start,
        duration_s=max(rel(points[-1][0]), timer or 0.0),
        source=detect_source(creator),
        time_s=[rel(t) for t, _ in hr_pts],
        heartrate=[h for _, h in hr_pts],
        sport=sport,
        file_type="tcx",
        raw_source=creator,
        timer_s=timer,
        n_records=len(points),
        rec_t=[rel(t) for t, _ in points],
        rec_hr=[h for _, h in points],
        segments=segs or None,
        segment_kind="laps" if segs else "gaps",
    )


# --- entry points ------------------------------------------------------------

def parse_file(path: str | Path) -> ParsedActivity:
    path = Path(path)
    kind, data = read_payload(path)
    if kind == "fit":
        return parse_fit_bytes(_activity_id(path), data)
    if kind == "gpx":
        return parse_gpx_bytes(_activity_id(path), data)
    if kind == "tcx":
        return parse_tcx_bytes(_activity_id(path), data)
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
