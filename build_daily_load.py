"""Build data/daily_load.csv and data/excluded_sessions.csv from activity files.

Usage: python build_daily_load.py FOLDER
FOLDER holds .fit / .tcx / .gpx files (optionally .gz), e.g. a Strava export.
Only time and heart rate are read, never GPS. Needs: pip install fitdecode
"""
import csv, gzip, io, sys
import xml.etree.ElementTree as ET
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

HR_MAX = 195
# (lower %, upper %, weight) of HR_MAX; a band is lower <= hr < upper
BANDS = [(25, 45, 1.0), (45, 55, 1.0), (55, 65, 1.2), (65, 75, 1.5),
         (75, 85, 2.2), (85, 95, 4.5), (95, 105, 9.0)]
START_DATE = date(2025, 3, 19)       # first local day used
TZ = ZoneInfo("Europe/Budapest")
MIN_COVERAGE = 0.80                  # sessions below this are excluded
# HR is carried forward over gaps up to this many seconds inside the timer.
# Garmin "smart recording" samples every 1-25 s; Polar every second.
CARRY_S = {"garmin": 60, "polar": 10}
FALLBACK_GAP_S = 30                  # files without timer info: longer gaps are pauses
PRIORITY = {"polar": 2, "garmin": 1, "unknown": 0}


def utc(dt):
    return dt.replace(tzinfo=timezone.utc) if dt.tzinfo is None else dt.astimezone(timezone.utc)


def source_of(text):
    t = (text or "").lower()
    return "polar" if "polar" in t else "garmin" if "garmin" in t else "unknown"


def make_session(sid, start, source, sport, records, timer=None):
    """records: [(utc time, hr or None)]; timer: [(utc start, utc end)] or None."""
    records.sort(key=lambda r: r[0])
    rel = lambda t: (t - start).total_seconds()
    t = [rel(ts) for ts, _ in records]
    if timer:
        segments, carry = [(rel(a), rel(b)) for a, b in timer if b > a], CARRY_S.get(source, FALLBACK_GAP_S)
    else:  # no timer in the file: split at long gaps
        segments, carry, a = [], FALLBACK_GAP_S, t[0]
        for x, y in zip(t, t[1:]):
            if y - x > FALLBACK_GAP_S:
                segments.append((a, x))
                a = y
        segments.append((a, t[-1]))
    return {"id": sid, "start": start, "source": source, "sport": sport, "t": t,
            "hr": [h for _, h in records], "segments": segments, "carry_s": carry}


# ---------- parsers (time + HR + timer only) ----------

def parse_fit(sid, data):
    import fitdecode
    man = sport = start = None
    records, events = [], []
    with fitdecode.FitReader(io.BytesIO(data)) as fr:
        for m in fr:
            if not isinstance(m, fitdecode.FitDataMessage):
                continue
            g = lambda k: m.get_value(k, fallback=None)
            if m.name == "file_id" and man is None:
                man = g("manufacturer")
            elif m.name == "session":
                start, sport = g("start_time") or start, g("sport") or sport
            elif m.name == "event" and g("event") == "timer" and g("timestamp"):
                events.append((utc(g("timestamp")), str(g("event_type"))))
            elif m.name == "record" and g("timestamp"):
                hr = g("heart_rate")
                records.append((utc(g("timestamp")), float(hr) if hr else None))
    if not records:
        raise ValueError("no records")
    # timer: each "start" opens a span, any stop closes it
    timer, open_at = [], None
    for ts, kind in sorted(events):
        if kind == "start" and open_at is None:
            open_at = ts
        elif kind.startswith("stop") and open_at is not None:
            timer.append((open_at, ts))
            open_at = None
    if open_at is not None:
        timer.append((open_at, max(r[0] for r in records)))
    start = utc(start) if start else min(r[0] for r in records)
    return make_session(sid, start, source_of(str(man)), str(sport), records, timer)


def tag(el):
    return el.tag.rsplit("}", 1)[-1]


def child(el, name):
    return next((c for c in el if tag(c) == name), None)


def parse_tcx(sid, data):
    root = ET.fromstring(data)
    creator = sport = None
    laps, records = [], []
    for el in root.iter():
        if tag(el) == "Activity" and sport is None:
            sport = el.get("Sport")
        elif tag(el) == "Creator" and creator is None and child(el, "Name") is not None:
            creator = child(el, "Name").text
        elif tag(el) == "Lap":  # laps are the timer: StartTime + TotalTimeSeconds
            a = utc(datetime.fromisoformat(el.get("StartTime").replace("Z", "+00:00")))
            laps.append((a, a + timedelta(seconds=float(child(el, "TotalTimeSeconds").text))))
        elif tag(el) == "Trackpoint":
            ts, hrel = child(el, "Time"), child(el, "HeartRateBpm")
            hr = float(child(hrel, "Value").text) if hrel is not None else None
            records.append((utc(datetime.fromisoformat(ts.text.replace("Z", "+00:00"))), hr))
    start = min([r[0] for r in records] + [a for a, _ in laps])
    return make_session(sid, start, source_of(creator), sport, records, laps)


def parse_gpx(sid, data):
    root = ET.fromstring(data)
    creator = root.get("creator", "")  # "StravaGPX" is the exporter, not the device
    records, sport = [], None
    for el in root.iter():
        if tag(el) == "type" and sport is None:
            sport = el.text
        elif tag(el) == "trkpt":
            ts = hr = None
            for c in el.iter():
                if tag(c) == "time":
                    ts = utc(datetime.fromisoformat(c.text.strip().replace("Z", "+00:00")))
                elif tag(c) == "hr":
                    hr = float(c.text)
            if ts:
                records.append((ts, hr))
    src = "unknown" if "strava" in creator.lower() else source_of(creator)
    return make_session(sid, min(r[0] for r in records), src, sport, records)


def parse_file(path):
    data, name = path.read_bytes(), path.name.lower()
    if name.endswith(".gz"):
        data, name = gzip.decompress(data), name[:-3]
    sid = name.split(".")[0]
    if name.endswith(".fit") or data[8:12] == b".FIT":
        return parse_fit(sid, data)
    if name.endswith(".tcx") or b"<TrainingCenterDatabase" in data[:2048]:
        return parse_tcx(sid, data)
    if name.endswith(".gpx") or b"<gpx" in data[:2048]:
        return parse_gpx(sid, data)
    raise ValueError("unknown file type")


# ---------- calculation ----------

def band_of(hr):
    for i, (lo, hi, _) in enumerate(BANDS):
        if lo * HR_MAX / 100 <= hr < hi * HR_MAX / 100:
            return i
    return None


def coverage(s):
    """Seconds per band, timer seconds and HR-covered seconds, inside the timer only.
    Each record's HR lasts until the next record if that gap is <= carry_s."""
    band_s, covered = [0.0] * len(BANDS), 0.0
    timer = sum(b - a for a, b in s["segments"])
    t, hr = s["t"], s["hr"]
    for a, b in s["segments"]:
        for i in range(len(t)):
            nxt = min(t[i + 1] if i + 1 < len(t) else b, b)
            x0, x1 = max(t[i], a), min(nxt, b)
            if x1 <= x0 or nxt - t[i] > s["carry_s"] or not hr[i]:
                continue  # outside the timer, long gap or no HR: missing
            covered += x1 - x0
            k = band_of(hr[i])
            if k is not None:  # HR outside all bands is measured but adds no load
                band_s[k] += x1 - x0
    return band_s, timer, covered


def is_duplicate(a, b):
    """Same session: starts within 5 min, or overlap > 50% of the shorter one."""
    a0, a1 = a["start"], a["start"] + timedelta(seconds=a["dur"])
    b0, b1 = b["start"], b["start"] + timedelta(seconds=b["dur"])
    overlap = (min(a1, b1) - max(a0, b0)).total_seconds()
    shorter = min(a["dur"], b["dur"])
    return abs((a0 - b0).total_seconds()) <= 300 or (shorter > 0 and overlap / shorter > 0.5)


def build_daily_table(sessions, start=START_DATE, end=None):
    """Sessions (dicts from make_session) -> (daily rows, excluded sessions).

    1. keep sessions on/after `start` (local day)
    2. HR coverage per session (share of timer time with HR)
    3. remove duplicates: good coverage first, then Polar over Garmin, then longer
    4. kept sessions with coverage < MIN_COVERAGE are excluded: their whole day is missing
    5. daily band minutes and HR exertion; days without sessions are rest days (0)
    """
    pool = []
    for s in sessions:
        s["day"] = s["start"].astimezone(TZ).date()
        if s["day"] < start:
            continue
        s["band_s"], s["timer"], s["covered"] = coverage(s)
        s["dur"] = max(s["t"][-1], s["segments"][-1][1] if s["segments"] else 0)
        s["cov"] = s["covered"] / s["timer"] if s["timer"] else 0.0
        pool.append(s)
    rank = lambda s: (s["cov"] < MIN_COVERAGE, -PRIORITY[s["source"]], -s["dur"], s["id"])
    kept = []
    for s in sorted(pool, key=rank):
        if not any(is_duplicate(s, k) for k in kept):
            kept.append(s)

    days, excluded = {}, []
    for s in kept:
        if s["cov"] < MIN_COVERAGE:
            excluded.append(s)
            continue
        acc = days.setdefault(s["day"], [0.0] * len(BANDS))
        for i, sec in enumerate(s["band_s"]):
            acc[i] += sec / 60
    bad_days = {s["day"] for s in excluded}
    end = end or max(s["day"] for s in kept)
    rows, d = [], start
    while d <= end:
        if d in bad_days:
            rows.append({"date": d, "bands": None, "hr_exertion": None, "excluded": 1})
        else:
            mins = days.get(d, [0.0] * len(BANDS))
            load = sum(m * w for m, (_, _, w) in zip(mins, BANDS))
            rows.append({"date": d, "bands": mins, "hr_exertion": load, "excluded": 0})
        d += timedelta(days=1)
    return rows, sorted(excluded, key=lambda s: s["start"])


def write_csvs(rows, excluded, out=Path("data")):
    out.mkdir(exist_ok=True)
    with open(out / "daily_load.csv", "w", newline="") as f:
        w = csv.writer(f)
        w.writerow(["date"] + [f"band{i}_min" for i in range(1, 8)] + ["hr_exertion", "excluded"])
        for r in rows:
            vals = [""] * 8 if r["bands"] is None else [f"{m:.2f}" for m in r["bands"]] + [f"{r['hr_exertion']:.2f}"]
            w.writerow([r["date"].isoformat()] + vals + [r["excluded"]])
    with open(out / "excluded_sessions.csv", "w", newline="") as f:
        w = csv.writer(f)
        w.writerow(["date", "source", "timer_min", "hr_covered_min", "hr_coverage", "reason"])
        for s in excluded:
            w.writerow([s["day"].isoformat(), s["source"], f"{s['timer'] / 60:.1f}", f"{s['covered'] / 60:.1f}",
                        f"{s['cov']:.3f}", "no_hr" if s["covered"] == 0 else "low_coverage"])


if __name__ == "__main__":
    folder = Path(sys.argv[1])
    sessions = []
    for p in sorted(folder.rglob("*")):
        if p.is_file() and any(x in p.name.lower() for x in (".fit", ".tcx", ".gpx")):
            try:
                sessions.append(parse_file(p))
            except Exception as e:
                print(f"skipped {p.name}: {e}")
    rows, excluded = build_daily_table(sessions)
    write_csvs(rows, excluded)
    print(f"{len(sessions)} files, {len(rows)} days, {len(excluded)} excluded sessions")
