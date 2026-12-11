from datetime import date, datetime, timezone

import pytest

from acwr import config
from acwr.calc import (
    band_index,
    band_minutes,
    band_seconds,
    daily_series,
    ewma,
    hr_exertion,
    local_date,
)

UTC = timezone.utc


def utc(*a):
    return datetime(*a, tzinfo=UTC)


# --- bands -----------------------------------------------------------------

@pytest.mark.parametrize(
    "hr, expected",
    [
        (48.7, None),     # below band 1
        (48.75, 0),       # band 1 lower edge (inclusive)
        (87.74, 0),
        (87.75, 1),       # left-closed: edge belongs to the upper band
        (107.25, 2),
        (126.75, 3),
        (146.25, 4),
        (165.75, 5),
        (185.25, 6),
        (204.7, 6),
        (204.75, None),   # above band 7
        (None, None),
        (float("nan"), None),
    ],
)
def test_band_index_edges(hr, expected):
    assert band_index(hr, hr_max=195) == expected


def test_band_bpm_edges_match_spec():
    edges = [(lo * 195 / 100, hi * 195 / 100) for lo, hi, _ in config.BANDS]
    assert edges[0] == pytest.approx((48.75, 87.75))
    assert edges[6] == pytest.approx((185.25, 204.75))


# --- streams -----------------------------------------------------------------

def hand_example_stream():
    """3 minutes at 1 Hz: 60 s @100 bpm (band 2), 60 s @150 (band 5), 60 s @180 (band 6)."""
    t = list(range(181))
    hr = [100] * 60 + [150] * 60 + [180] * 60 + [180]
    return t, hr


def test_hand_checked_example():
    t, hr = hand_example_stream()
    mins = band_minutes(t, hr)
    assert mins == pytest.approx([0, 1, 0, 0, 1, 1, 0])
    # 1*1.0 + 1*2.2 + 1*4.5
    assert hr_exertion(mins) == pytest.approx(7.7)


def test_gaps_longer_than_cap_are_dropped():
    t = [0, 5, 30, 35]           # 25 s gap is a pause
    hr = [150, 150, 150, 150]
    assert band_seconds(t, hr, max_gap_s=10)[4] == pytest.approx(10)


def test_gap_at_exactly_cap_is_kept():
    assert sum(band_seconds([0, 10], [150, 150], max_gap_s=10)) == 10


def test_out_of_band_hr_contributes_zero():
    t = [0, 1, 2, 3]
    hr = [40, 210, 0, 40]
    assert sum(band_seconds(t, hr)) == 0
    assert hr_exertion(band_minutes(t, hr)) == 0


def test_interval_uses_opening_sample():
    # 0->1 at 100 (band 2), 1->2 at 150 (band 5); last sample adds nothing.
    s = band_seconds([0, 1, 2], [100, 150, 999])
    assert s[1] == 1 and s[4] == 1 and sum(s) == 2


def test_non_monotonic_time_ignored_and_length_mismatch_raises():
    assert sum(band_seconds([0, 0, -1], [150, 150, 150])) == 0
    with pytest.raises(ValueError):
        band_seconds([0, 1], [150])


def test_hr_exertion_all_weights():
    assert hr_exertion([1] * 7) == pytest.approx(1 + 1 + 1.2 + 1.5 + 2.2 + 4.5 + 9)
    with pytest.raises(ValueError):
        hr_exertion([1, 2])


# --- local day ---------------------------------------------------------------

def test_local_date_budapest_winter_and_summer():
    # Winter (UTC+1): 23:30Z -> 00:30 next day
    assert local_date(utc(2026, 1, 10, 23, 30)) == date(2026, 1, 11)
    assert local_date(utc(2026, 1, 10, 22, 30)) == date(2026, 1, 10)
    # Summer (UTC+2): 22:30Z -> 00:30 next day, 21:30Z -> 23:30 same day
    assert local_date(utc(2026, 7, 1, 22, 30)) == date(2026, 7, 2)
    assert local_date(utc(2026, 7, 1, 21, 30)) == date(2026, 7, 1)


def test_local_date_requires_aware_datetime():
    with pytest.raises(ValueError):
        local_date(datetime(2026, 1, 1, 12))


# --- EWMA / ACWR -------------------------------------------------------------

def test_ewma_hand_checked():
    # lambda7 = 0.25
    assert ewma([10, 0, 0], 7) == pytest.approx([2.5, 1.875, 1.40625])
    # lambda28 = 2/29
    l = 2 / 29
    assert ewma([10, 0, 0], 28) == pytest.approx(
        [10 * l, 10 * l * (1 - l), 10 * l * (1 - l) ** 2]
    )


def test_ewma_constant_load_converges_to_load():
    assert ewma([50] * 500, 28)[-1] == pytest.approx(50)


def b5(minutes):
    """Band minutes with everything in band 5 (weight 2.2)."""
    return [0, 0, 0, 0, minutes, 0, 0]


def test_daily_series_fills_rest_days_and_sums_same_day():
    acts = [
        (utc(2026, 3, 1, 8), b5(10)),
        (utc(2026, 3, 1, 17), b5(5)),   # same local day -> summed
        (utc(2026, 3, 4, 8), b5(10)),
    ]
    rows = daily_series(acts)
    assert [r.date for r in rows] == [date(2026, 3, d) for d in (1, 2, 3, 4)]
    assert [r.hr_exertion for r in rows] == pytest.approx([33, 0, 0, 22])
    assert rows[0].band_minutes[4] == 15
    assert rows[1].band_minutes == [0.0] * 7


def test_daily_series_ewma_and_acwr_hand_checked():
    rows = daily_series([(utc(2026, 3, 1, 8), b5(10))], end=date(2026, 3, 3))
    load = 22.0
    assert rows[0].ewma7 == pytest.approx(0.25 * load)
    assert rows[0].ewma28 == pytest.approx(2 / 29 * load)
    assert rows[0].acwr == pytest.approx(0.25 / (2 / 29))  # 3.625
    assert rows[2].ewma7 == pytest.approx(0.25 * load * 0.75 ** 2)


def test_acwr_none_when_chronic_zero():
    rows = daily_series([], start=date(2026, 1, 1), end=date(2026, 1, 3))
    assert len(rows) == 3
    assert all(r.acwr is None and r.hr_exertion == 0 for r in rows)


def test_warmup_flag_first_28_days():
    rows = daily_series(
        [(utc(2026, 1, 1, 8), b5(30)), (utc(2026, 2, 9, 8), b5(30))]
    )
    assert len(rows) == 40
    assert all(r.warmup for r in rows[:28])
    assert not any(r.warmup for r in rows[28:])


def test_explicit_end_extends_with_rest_days():
    rows = daily_series([(utc(2026, 1, 1, 8), b5(30))], end=date(2026, 1, 10))
    assert len(rows) == 10 and rows[-1].hr_exertion == 0


def test_activity_counts_on_local_start_day():
    # 23:30Z on 10 Jan = 00:30 on 11 Jan in Budapest
    rows = daily_series([(utc(2026, 1, 10, 23, 30), b5(10))])
    assert rows[0].date == date(2026, 1, 11)


def test_full_pipeline_stream_to_daily():
    t, hr = hand_example_stream()
    rows = daily_series([(utc(2026, 5, 1, 9), band_minutes(t, hr))])
    assert rows[0].hr_exertion == pytest.approx(7.7)
