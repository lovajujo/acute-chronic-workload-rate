from datetime import datetime, timedelta, timezone

import pytest

from acwr.archive import from_fit_messages, parse_file, parse_gpx

T0 = datetime(2021, 12, 31, 10, 32, 38, tzinfo=timezone.utc)


def test_fit_messages_to_activity():
    msgs = [("file_id", {"manufacturer": "garmin"}),
            ("session", {"start_time": T0, "total_elapsed_time": 120.0, "sport": "training"})]
    msgs += [("record", {"timestamp": T0 + timedelta(seconds=s), "heart_rate": 150}) for s in range(0, 61)]
    msgs += [("record", {"timestamp": T0 + timedelta(seconds=61), "heart_rate": None})]
    a = from_fit_messages("123", msgs)
    assert a.source == "garmin" and a.sport == "training"
    assert a.start == T0 and a.duration_s == 120
    assert a.has_hr and len(a.heartrate) == 61
    # 61 s at 150 bpm -> band 5: the HR at 60 s carries forward to the next record (61 s)
    assert a.band_minutes()[4] == pytest.approx(61 / 60)
    assert a.to_activity().id == "123"


def test_fit_polar_manufacturer_and_no_hr():
    a = from_fit_messages("9", [("file_id", {"manufacturer": "polar"}),
                                ("record", {"timestamp": T0, "heart_rate": None})])
    assert a.source == "polar" and not a.has_hr


GPX = """<?xml version="1.0" encoding="UTF-8"?>
<gpx creator="{creator}" version="1.1" xmlns="http://www.topografix.com/GPX/1/1"
 xmlns:gpxtpx="http://www.garmin.com/xmlschemas/TrackPointExtension/v1">
 <trk><type>running</type><trkseg>
{points}
 </trkseg></trk></gpx>"""


def _pt(sec, hr=None):
    t = (T0 + timedelta(seconds=sec)).strftime("%Y-%m-%dT%H:%M:%SZ")
    ext = f"<extensions><gpxtpx:TrackPointExtension><gpxtpx:hr>{hr}</gpxtpx:hr></gpxtpx:TrackPointExtension></extensions>" if hr else ""
    return f'<trkpt lat="1.0" lon="2.0"><time>{t}</time>{ext}</trkpt>'


def test_gpx_with_hr(tmp_path):
    p = tmp_path / "555.gpx"
    p.write_text(GPX.format(creator="StravaGPX", points="\n".join(_pt(s, 150) for s in range(61))))
    a = parse_file(p)
    assert a.id == "555" and a.sport == "running" and a.source == "unknown"
    assert a.duration_s == 60 and a.band_minutes()[4] == pytest.approx(1.0)


def test_gpx_without_hr_is_flagged(tmp_path):
    p = tmp_path / "x-777.gpx"
    p.write_text(GPX.format(creator="StravaGPX", points="\n".join(_pt(s) for s in range(10))))
    a = parse_gpx(p)
    assert a.id == "777" and not a.has_hr


def test_parsed_activity_holds_no_position():
    a = from_fit_messages("1", [("record", {"timestamp": T0, "heart_rate": 100,
                                            "position_lat": 1, "position_long": 2})])
    assert not any("lat" in k or "long" in k for k in vars(a))


# --- SPEC: file formats -------------------------------------------------------

import gzip  # noqa: E402

from acwr.archive import (  # noqa: E402
    ParsedActivity,
    load_archive,
    read_payload,
    summarize,
)
from acwr.dedupe import detect_source  # noqa: E402


def _gpx(n=10, hr=150, creator="StravaGPX"):
    return GPX.format(creator=creator, points="\n".join(_pt(s, hr) for s in range(n))).encode()


def test_gz_inner_extension_decides_type(tmp_path):
    p = tmp_path / "42.gpx.gz"
    p.write_bytes(gzip.compress(_gpx()))
    kind, data = read_payload(p)
    assert kind == "gpx" and data.startswith(b"<?xml")
    assert parse_file(p).id == "42"


def test_gz_without_inner_extension_is_sniffed(tmp_path):
    p = tmp_path / "43.gz"
    p.write_bytes(gzip.compress(_gpx()))
    assert read_payload(p)[0] == "gpx"
    fit_header = b"\x0e\x10\x00\x00\x00\x00\x00\x00.FIT\x00\x00"
    q = tmp_path / "44.gz"
    q.write_bytes(gzip.compress(fit_header))
    assert read_payload(q)[0] == "fit"


def test_unknown_type_is_reported_not_crashing(tmp_path):
    p = tmp_path / "45.txt"
    p.write_text("hello")
    res = load_archive([p])
    assert res.activities == [] and res.errors and res.errors[0][0] == "45.txt"


def test_polar_fit_manufacturer_string_as_found_in_archive():
    # Real archive FIT files say "polar_electro", not "polar".
    assert detect_source(None, "polar_electro") == "polar"
    a = from_fit_messages("1", [("file_id", {"manufacturer": "polar_electro"}),
                                ("record", {"timestamp": T0, "heart_rate": 120}),
                                ("record", {"timestamp": T0 + timedelta(seconds=1), "heart_rate": 120})])
    assert a.source == "polar" and a.raw_source == "polar_electro"


def test_hr_fraction_counts_dropouts():
    msgs = [("record", {"timestamp": T0 + timedelta(seconds=s), "heart_rate": 150 if s < 25 else None})
            for s in range(100)]
    a = from_fit_messages("1", msgs)
    assert a.n_records == 100 and a.hr_fraction == pytest.approx(0.25)


# --- SPEC: date scope and midnight boundary ---------------------------------

def _act(start_utc):
    return ParsedActivity(id="x", start=start_utc, duration_s=60, source="garmin",
                          time_s=[0, 1], heartrate=[150, 150])


def test_start_date_uses_local_day_across_utc_midnight():
    from datetime import date
    sd = date(2025, 1, 1)
    # 23:30 UTC on 31 Dec = 00:30 Budapest on 1 Jan -> in scope
    assert _act(datetime(2024, 12, 31, 23, 30, tzinfo=timezone.utc)).in_scope(sd)
    # 22:30 UTC on 31 Dec = 23:30 Budapest on 31 Dec -> out of scope
    assert not _act(datetime(2024, 12, 31, 22, 30, tzinfo=timezone.utc)).in_scope(sd)
    assert _act(datetime(2025, 1, 1, 12, 0, tzinfo=timezone.utc)).in_scope(sd)


def test_default_start_date_is_2025():
    from datetime import date
    from acwr import config
    assert config.START_DATE == date(2025, 1, 1)


def test_load_archive_splits_by_scope_and_summarizes(tmp_path):
    old = tmp_path / "1.gpx"   # T0 is 2021 -> out of scope
    old.write_bytes(_gpx())
    new = tmp_path / "2.gpx"
    new.write_bytes(_gpx().replace(b"2021-12-31", b"2025-06-01"))
    nohr = tmp_path / "3.gpx.gz"
    nohr.write_bytes(gzip.compress(_gpx(hr=None).replace(b"2021-12-31", b"2025-06-02")))
    res = load_archive([old, new, nohr])
    assert [a.id for a in res.activities] == ["2", "3"]
    assert [a.id for a in res.out_of_scope] == ["1"]
    s = summarize(res)
    assert s["files"] == 3 and s["by_type"] == {"gpx": 3}
    assert s["in_scope"] == 2 and s["in_scope_with_hr"] == 1
    assert s["raw_source"] == {"gpx:StravaGPX": 3}
