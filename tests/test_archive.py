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
    assert a.band_minutes()[4] == pytest.approx(1.0)   # 60 s at 150 bpm -> band 5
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
