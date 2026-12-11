"""Timer-based pause handling, HR coverage, exclusion and excluded-day EWMA."""

import csv
from datetime import date, datetime, timedelta, timezone

import pytest

from acwr import config
from acwr.archive import from_fit_messages, parse_tcx_bytes, timer_segments_from_events
from acwr.build import Session, build, write_excluded
from acwr.calc import Coverage, gap_segments, series_from_daily, timer_coverage
from acwr.dedupe import Activity, deduplicate
from acwr.store import read_daily, write_daily

T0 = datetime(2025, 4, 10, 8, 0, tzinfo=timezone.utc)   # 10:00 Budapest
B5 = 150   # bpm in band 5 (x2.2)


# --- timer_coverage -----------------------------------------------------------

def test_sparse_samples_carried_forward_up_to_limit():
    # Garmin smart recording: samples 0, 20, 80 s; timer 0..80 s.
    cov = timer_coverage([0, 20, 80], [B5, B5, B5], [(0, 80)], carry_s=60)
    assert cov.timer_s == 80 and cov.covered_s == 80 and cov.long_gaps == 0
    assert cov.band_s[4] == 80


def test_gap_longer_than_limit_is_missing():
    cov = timer_coverage([0, 20, 90], [B5, B5, B5], [(0, 90)], carry_s=60)
    assert cov.covered_s == 20 and cov.long_gaps == 1      # 20..90 is a 70 s gap
    assert cov.coverage == pytest.approx(20 / 90)


def test_time_outside_timer_not_counted():
    # Timer paused between 30 and 300 s; records keep coming every 10 s.
    t = list(range(0, 331, 10))
    cov = timer_coverage(t, [B5] * len(t), [(0, 30), (300, 330)], carry_s=60)
    assert cov.timer_s == 60 and cov.covered_s == 60


def test_record_without_hr_is_missing_not_carried():
    cov = timer_coverage([0, 10, 20, 30], [B5, None, None, B5], [(0, 30)], carry_s=60)
    assert cov.covered_s == 10 and cov.long_gaps == 0


def test_hr_outside_bands_counts_as_covered_but_no_load():
    cov = timer_coverage([0, 10], [40, 40], [(0, 10)], carry_s=60)   # 40 bpm < band 1
    assert cov.covered_s == 10 and sum(cov.band_s) == 0


def test_polar_gap_over_10s_is_data_loss():
    cov = timer_coverage([0, 1, 2, 20, 21], [B5] * 5, [(0, 21)], carry_s=config.CARRY_FORWARD_S["polar"])
    assert cov.long_gaps == 1 and cov.covered_s == 3


def test_gap_segments_fallback():
    assert gap_segments([0, 10, 20, 100, 110], max_gap_s=30) == [(0, 20), (100, 110)]


# --- FIT timer events -----------------------------------------------------------

def test_timer_segments_from_events():
    ev = [(T0, "start"), (T0 + timedelta(seconds=60), "stop_all"),
          (T0 + timedelta(seconds=120), "start"), (T0 + timedelta(seconds=130), "start"),
          (T0 + timedelta(seconds=180), "stop")]
    segs = timer_segments_from_events(ev, end=None)
    assert [(a - T0).seconds for a, _ in segs] == [0, 120]
    assert [(b - T0).seconds for _, b in segs] == [60, 180]


def test_timer_left_open_closes_at_last_record():
    segs = timer_segments_from_events([(T0, "start")], end=T0 + timedelta(seconds=90))
    assert segs == [(T0, T0 + timedelta(seconds=90))]


def test_fit_pause_from_timer_events_excluded():
    msgs = [("file_id", {"manufacturer": "garmin"}),
            ("session", {"start_time": T0, "total_elapsed_time": 600.0, "total_timer_time": 240.0})]
    msgs += [("event", {"timestamp": T0, "event": "timer", "event_type": "start"}),
             ("event", {"timestamp": T0 + timedelta(seconds=120), "event": "timer", "event_type": "stop_all"}),
             ("event", {"timestamp": T0 + timedelta(seconds=480), "event": "timer", "event_type": "start"}),
             ("event", {"timestamp": T0 + timedelta(seconds=600), "event": "timer", "event_type": "stop_all"})]
    # samples every 20 s for the whole 10 minutes (the paused part too)
    msgs += [("record", {"timestamp": T0 + timedelta(seconds=s), "heart_rate": B5}) for s in range(0, 601, 20)]
    a = from_fit_messages("1", msgs)
    assert a.segment_kind == "timer"
    cov = a.coverage()
    assert cov.timer_s == 240 and cov.covered_s == 240 and a.hr_coverage == 1.0
    assert a.band_minutes()[4] == pytest.approx(4.0)


def test_fit_without_timer_events_uses_30s_fallback():
    msgs = [("file_id", {"manufacturer": "garmin"}), ("session", {"start_time": T0})]
    msgs += [("record", {"timestamp": T0 + timedelta(seconds=s), "heart_rate": B5})
             for s in [0, 10, 20, 200, 210]]
    a = from_fit_messages("2", msgs)
    assert a.segment_kind == "gaps" and a.carry_s() == config.MAX_GAP_S
    assert a.coverage().timer_s == 30


# --- TCX (Polar) ---------------------------------------------------------------

TCX = """<?xml version="1.0" encoding="UTF-8"?>
<TrainingCenterDatabase xmlns="http://www.garmin.com/xmlschemas/TrainingCenterDatabase/v2">
<Activities><Activity Sport="Other"><Id>2025-04-10T08:00:00.000Z</Id>
<Lap StartTime="2025-04-10T08:00:00.000Z"><TotalTimeSeconds>4.0</TotalTimeSeconds><Track>
<Trackpoint><Time>2025-04-10T08:00:00.000Z</Time><Position><LatitudeDegrees>1</LatitudeDegrees><LongitudeDegrees>2</LongitudeDegrees></Position><HeartRateBpm><Value>150</Value></HeartRateBpm></Trackpoint>
<Trackpoint><Time>2025-04-10T08:00:01.000Z</Time><HeartRateBpm><Value>150</Value></HeartRateBpm></Trackpoint>
<Trackpoint><Time>2025-04-10T08:00:02.000Z</Time></Trackpoint>
<Trackpoint><Time>2025-04-10T08:00:03.000Z</Time><HeartRateBpm><Value>150</Value></HeartRateBpm></Trackpoint>
<Trackpoint><Time>2025-04-10T08:00:04.000Z</Time><HeartRateBpm><Value>150</Value></HeartRateBpm></Trackpoint>
</Track></Lap></Activity></Activities>
<Author><Name>x</Name></Author>
</TrainingCenterDatabase>"""


def test_tcx_polar_laps_and_missing_hr():
    tcx = TCX.replace("<Id>", '<Creator><Name>Polar Pro</Name></Creator><Id>')
    a = parse_tcx_bytes("9", tcx.encode())
    assert a.source == "polar" and a.file_type == "tcx" and a.segment_kind == "laps"
    assert a.timer_s == 4.0 and a.start == T0
    cov = a.coverage()
    assert cov.timer_s == 4 and cov.covered_s == 3          # second 2..3 has no HR
    assert not hasattr(a, "lat") and "Position" not in repr(a)


# --- exclusion ------------------------------------------------------------------

def session(id, start, timer_min, covered_min, source="garmin", band=4):
    band_s = [0.0] * 7
    band_s[band] = covered_min * 60
    cov = Coverage(band_s=band_s, timer_s=timer_min * 60, covered_s=covered_min * 60)
    act = Activity(id, start, timer_min * 60, source, covered_min > 0, hr_coverage=cov.coverage)
    return Session(act, cov)


def test_session_just_below_threshold_is_excluded():
    s = session("a", T0, 100, 79.9)
    out = build([s], start=date(2025, 4, 10))
    assert [e.reason for e in out.excluded] == ["low_coverage"]
    assert out.rows[0].excluded and out.rows[0].hr_exertion is None


def test_session_at_or_just_above_threshold_is_kept():
    for covered in (80.0, 80.1):
        out = build([session("a", T0, 100, covered)], start=date(2025, 4, 10))
        assert out.excluded == [] and not out.rows[0].excluded
        assert out.rows[0].hr_exertion == pytest.approx(covered * 2.2)


def test_session_without_hr_is_excluded_as_no_hr():
    out = build([session("a", T0, 60, 0)], start=date(2025, 4, 10))
    assert out.excluded[0].reason == "no_hr" and out.rows[0].excluded


def test_day_with_one_good_and_one_excluded_session_is_excluded():
    good = session("g", T0, 60, 60)
    bad = session("b", T0 + timedelta(hours=5), 100, 20)
    out = build([good, bad], start=date(2025, 4, 10), end=date(2025, 4, 11))
    d10, d11 = out.rows
    assert d10.excluded and d10.hr_exertion is None and d10.acwr is None
    assert [e.id for e in out.excluded] == ["b"]
    assert not d11.excluded and d11.hr_exertion == 0        # next day is a rest day


def test_dedupe_keeps_good_copy_over_poor_higher_priority_copy():
    polar_poor = session("p", T0, 90, 30, source="polar")
    garmin_good = session("g", T0 + timedelta(minutes=1), 89, 88, source="garmin")
    out = build([polar_poor, garmin_good], start=date(2025, 4, 10))
    assert [s.activity.id for s in out.kept] == ["g"] and out.excluded == []
    assert out.decisions[0].dropped_ids == ("p",)


def test_dedupe_polar_still_wins_when_both_good():
    kept, _ = deduplicate([Activity("p", T0, 5400, "polar", True, hr_coverage=0.95),
                           Activity("g", T0, 5400, "garmin", True, hr_coverage=1.0)])
    assert [k.id for k in kept] == ["p"]


def test_both_copies_poor_keeps_one_and_excludes_it():
    out = build([session("p", T0, 90, 30, source="polar"), session("g", T0, 90, 40)],
                start=date(2025, 4, 10))
    assert len(out.kept) == 1 and len(out.excluded) == 1 and out.rows[0].excluded


# --- EWMA across excluded days -------------------------------------------------

def test_ewma_continues_across_excluded_day():
    d = [date(2025, 4, 1) + timedelta(days=i) for i in range(4)]
    mins = lambda m: [0, 0, 0, 0, m, 0, 0]   # noqa: E731  band 5 minutes
    per_day = {d[0]: mins(100), d[2]: mins(50)}  # d1 excluded, d3 rest
    rows = series_from_daily(per_day, start=d[0], end=d[3], excluded={d[1]}, warmup_days=0)
    la, lc = 2 / 8, 2 / 29
    a0, c0 = la * 220, lc * 220
    assert rows[0].ewma7 == pytest.approx(a0)
    # Excluded day: no values, no ACWR, flagged
    assert rows[1].excluded and rows[1].ewma7 is None and rows[1].acwr is None
    assert rows[1].band_minutes == [None] * 7
    # Next day updates from day 0's value once (no decay step for the excluded day)
    a2, c2 = la * 110 + (1 - la) * a0, lc * 110 + (1 - lc) * c0
    assert rows[2].ewma7 == pytest.approx(a2) and rows[2].ewma28 == pytest.approx(c2)
    assert rows[2].acwr == pytest.approx(a2 / c2)
    # A rest day still decays
    assert rows[3].ewma7 == pytest.approx((1 - la) * a2)


def test_excluded_day_is_not_a_rest_day():
    d = [date(2025, 4, 1) + timedelta(days=i) for i in range(2)]
    load = {d[0]: [0, 0, 0, 0, 100, 0, 0]}
    rest = series_from_daily(load, start=d[0], end=d[1], warmup_days=0)
    excl = series_from_daily(load, start=d[0], end=d[1], excluded={d[1]}, warmup_days=0)
    assert rest[1].hr_exertion == 0 and rest[1].ewma7 < rest[0].ewma7
    assert excl[1].hr_exertion is None and excl[1].ewma7 is None


# --- CSV output -----------------------------------------------------------------

def test_csv_outputs(tmp_path):
    out = build([session("g", T0, 60, 60), session("b", T0 + timedelta(days=1), 100, 10, "polar")],
                start=date(2025, 4, 10))
    write_daily(tmp_path / "daily.csv", out.rows)
    rows = list(csv.DictReader((tmp_path / "daily.csv").open()))
    assert [r["excluded"] for r in rows] == ["0", "1"]
    assert rows[1]["hr_exertion"] == "" and rows[1]["acwr"] == "" and rows[1]["band1_min"] == ""
    assert list(read_daily(tmp_path / "daily.csv")) == [date(2025, 4, 10)]   # excluded day skipped
    write_excluded(tmp_path / "ex.csv", out.excluded)
    ex = list(csv.DictReader((tmp_path / "ex.csv").open()))
    assert list(ex[0]) == ["date", "source", "timer_min", "hr_covered_min", "hr_coverage", "reason"]
    assert ex[0] == {"date": "2025-04-11", "source": "polar", "timer_min": "100.0",
                     "hr_covered_min": "10.0", "hr_coverage": "0.100", "reason": "low_coverage"}
