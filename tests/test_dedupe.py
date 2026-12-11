import csv
from datetime import datetime, timedelta, timezone

import pytest

from acwr.dedupe import (
    Activity,
    deduplicate,
    detect_source,
    is_duplicate,
    overlap_fraction,
    write_dedupe_log,
)

T0 = datetime(2026, 12, 1, 17, 0, tzinfo=timezone.utc)


def act(id, start_min, dur_min, source, has_hr=True):
    return Activity(id, T0 + timedelta(minutes=start_min), dur_min * 60, source, has_hr)


def kept_ids(acts):
    return [a.id for a in deduplicate(acts)[0]]


# --- the five tests listed in SPEC.md ---------------------------------------

def test_polar_and_garmin_overlap_keeps_polar():
    acts = [act("g", 2, 88, "garmin"), act("p", 0, 90, "polar")]
    kept, decisions = deduplicate(acts)
    assert [a.id for a in kept] == ["p"]
    assert decisions[0].kept_source == "polar"
    assert decisions[0].dropped_ids == ("g",)
    assert decisions[0].dropped_sources == ("garmin",)


def test_garmin_and_strava_overlap_keeps_garmin():
    assert kept_ids([act("s", 0, 45, "strava"), act("g", 1, 45, "garmin")]) == ["g"]


def test_single_activity_kept():
    kept, decisions = deduplicate([act("only", 0, 60, "garmin")])
    assert [a.id for a in kept] == ["only"] and decisions == []


def test_adjacent_sessions_both_kept():
    # Back-to-back: warm-up run 17:00-17:20, football 17:20-18:50 (touching, no overlap).
    acts = [act("run", 0, 20, "garmin"), act("ball", 20, 90, "polar")]
    assert kept_ids(acts) == ["run", "ball"]


def test_polar_without_hr_loses_to_garmin_with_hr():
    acts = [act("p", 0, 90, "polar", has_hr=False), act("g", 1, 89, "garmin")]
    kept, decisions = deduplicate(acts)
    assert [a.id for a in kept] == ["g"]
    assert decisions[0].dropped_ids == ("p",)


# --- extra edge cases ---------------------------------------------------------

def test_three_way_overlap_keeps_polar_only():
    acts = [act("s", 0, 60, "strava"), act("g", 0, 60, "garmin"), act("p", 1, 58, "polar")]
    kept, decisions = deduplicate(acts)
    assert [a.id for a in kept] == ["p"]
    assert set(decisions[0].dropped_ids) == {"g", "s"}


def test_long_garmin_spanning_two_polar_sessions():
    # Garmin left running across two separate Polar sessions: drop Garmin, keep both Polar.
    acts = [
        act("g", 0, 180, "garmin"),
        act("p1", 0, 80, "polar"),
        act("p2", 100, 80, "polar"),
    ]
    kept, decisions = deduplicate(acts)
    assert [a.id for a in kept] == ["p1", "p2"]
    assert sum(len(d.dropped_ids) for d in decisions) == 1


def test_start_within_tolerance_counts_as_duplicate_even_with_small_overlap():
    a, b = act("p", 0, 90, "polar"), act("g", 4, 10, "garmin")  # starts 4 min apart
    assert is_duplicate(a, b)


def test_small_overlap_with_distant_start_is_not_duplicate():
    a, b = act("a", 0, 60, "garmin"), act("b", 50, 60, "polar")  # 10/60 overlap, 50 min apart
    assert overlap_fraction(a, b) == pytest.approx(10 / 60)
    assert kept_ids([a, b]) == ["a", "b"]


def test_overlap_threshold_is_strictly_greater_than_half():
    a, b = act("a", 0, 60, "garmin"), act("b", 30, 60, "polar")  # exactly 50%
    assert not is_duplicate(a, b, start_tol_s=0)
    b2 = act("b", 29, 60, "polar")
    assert is_duplicate(a, b2, start_tol_s=0)


def test_no_hr_anywhere_still_keeps_one_by_priority():
    acts = [act("g", 0, 60, "garmin", has_hr=False), act("p", 0, 60, "polar", has_hr=False)]
    assert kept_ids(acts) == ["p"]


def test_unknown_source_loses_to_known():
    assert kept_ids([act("u", 0, 60, "unknown"), act("s", 0, 60, "strava")]) == ["s"]


def test_input_order_does_not_matter():
    acts = [act("g", 2, 88, "garmin"), act("p", 0, 90, "polar"), act("x", 200, 30, "strava")]
    assert kept_ids(acts) == kept_ids(list(reversed(acts))) == ["p", "x"]


def test_rejects_duplicate_ids_and_naive_times():
    with pytest.raises(ValueError):
        deduplicate([act("a", 0, 10, "polar"), act("a", 50, 10, "polar")])
    with pytest.raises(ValueError):
        deduplicate([Activity("n", datetime(2026, 1, 1), 60, "polar", True)])


# --- source detection ---------------------------------------------------------

@pytest.mark.parametrize(
    "device, manufacturer, expected",
    [
        ("Polar Team Pro", None, "polar"),
        ("Polar Verity Sense", None, "polar"),
        ("Garmin Forerunner 255", None, "garmin"),
        ("Garmin fēnix 7", None, "garmin"),
        ("Strava iPhone App", None, "strava"),
        ("Strava Android App", None, "strava"),
        (None, None, "unknown"),
        ("Some Watch", None, "unknown"),
        (None, 1, "garmin"),
        (None, 123, "polar"),
        (None, "Polar", "polar"),
        ("Strava iPhone App", "garmin", "garmin"),  # FIT manufacturer wins
    ],
)
def test_detect_source(device, manufacturer, expected):
    assert detect_source(device, manufacturer) == expected


# --- log ------------------------------------------------------------------

def test_dedupe_log_written_and_upserted(tmp_path):
    path = tmp_path / "data" / "dedupe_log.csv"
    acts = [act("p", 0, 90, "polar"), act("g", 2, 88, "garmin"), act("s", 1, 89, "strava")]
    _, decisions = deduplicate(acts)
    write_dedupe_log(path, decisions)
    write_dedupe_log(path, decisions)  # re-run: no duplicate rows
    rows = list(csv.DictReader(path.open()))
    assert len(rows) == 1
    r = rows[0]
    assert r["kept_id"] == "p" and r["kept_source"] == "polar"
    assert set(r["dropped_ids"].split(";")) == {"g", "s"}
    assert len(r["overlap_pct"].split(";")) == 2
    assert all(float(x) > 50 for x in r["overlap_pct"].split(";"))
