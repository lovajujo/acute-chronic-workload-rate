"""Strava client + update pipeline against a fake Strava (no network)."""

import csv
from datetime import date, datetime, timedelta, timezone

import pytest

from acwr.store import read_daily
from acwr.strava import (
    RateLimiter,
    RateLimitExhausted,
    StravaClient,
    StravaError,
    refresh_access_token,
)
from acwr.update import process_window, run, source_from_summary

UTC = timezone.utc


class FakeStrava:
    """Serves /athlete/activities, /activities/{id}, /activities/{id}/streams."""

    def __init__(self, activities=None, limit="600,6000", usage_start=(0, 0), fail_429_once=False):
        self.acts = {}      # id -> (summary, detail, stream)
        self.calls = []
        self.limit = limit
        self.usage = list(usage_start)
        self.fail_429_once = fail_429_once
        for a in activities or []:
            self.add(**a)

    def add(self, id, start, minutes, hr=150, device=None, external_id=None,
            has_hr=True, stream_hr=True, summary_device=False):
        s = {"id": id, "start_date": start.strftime("%Y-%m-%dT%H:%M:%SZ"),
             "elapsed_time": minutes * 60, "has_heartrate": has_hr, "external_id": external_id}
        if summary_device:
            s["device_name"] = device
        n = minutes * 60
        stream = {"time": {"data": list(range(n + 1))},
                  "heartrate": {"data": [hr] * (n + 1) if stream_hr else []}}
        self.acts[str(id)] = (s, {"id": id, "device_name": device}, stream)

    def __call__(self, method, url, params, form, headers):
        self.calls.append((method, url, dict(params or {})))
        if self.fail_429_once:
            self.fail_429_once = False
            return 429, self._h(), None
        self.usage[0] += 1
        self.usage[1] += 1
        path = url.split("/api/v3")[-1]
        if path == "/athlete/activities":
            after, before = params["after"], params["before"]
            page, per = params["page"], params["per_page"]
            sel = [s for s, _d, _st in self.acts.values()
                   if after < datetime.fromisoformat(s["start_date"].replace("Z", "+00:00")).timestamp() < before]
            sel.sort(key=lambda s: s["start_date"])
            return 200, self._h(), sel[(page - 1) * per: page * per]
        parts = path.strip("/").split("/")
        a = self.acts.get(parts[1])
        if a is None:
            return 404, self._h(), None
        if len(parts) == 3 and parts[2] == "streams":
            return 200, self._h(), a[2]
        return 200, self._h(), a[1]

    def _h(self):
        return {"x-ratelimit-limit": self.limit, "x-ratelimit-usage": f"{self.usage[0]},{self.usage[1]}"}

    def paths(self):
        return [u.split("/api/v3")[-1] for _m, u, _p in self.calls]


def client(fake, **lim):
    return StravaClient("tok", http=fake, limiter=RateLimiter(sleep=lambda s: None, now=lambda: 0, **lim))


def t(day, hh, mm=0):
    return datetime(2025, 3, day, hh, mm, tzinfo=UTC)


# --- token refresh -----------------------------------------------------------

def test_refresh_token_ok_and_error_hides_body():
    ok = lambda *a: (200, {}, {"access_token": "A", "refresh_token": "R"})
    assert refresh_access_token("1", "s", "r", http=ok)["access_token"] == "A"
    bad = lambda *a: (401, {}, {"message": "secret-ish detail"})
    with pytest.raises(StravaError) as e:
        refresh_access_token("1", "s", "r", http=bad)
    assert "secret" not in str(e.value) and "401" in str(e.value)


# --- client ------------------------------------------------------------------

def test_list_activities_paginates():
    fake = FakeStrava()
    for i in range(5):
        fake.add(id=i, start=t(1, 8 + i), minutes=1)
    c = client(fake)
    got = c.list_activities(0, 2**40, per_page=2)
    assert [a["id"] for a in got] == [0, 1, 2, 3, 4]
    assert [p["page"] for _m, _u, p in fake.calls] == [1, 2, 3]


def test_streams_request_only_time_and_heartrate():
    fake = FakeStrava()
    fake.add(id=1, start=t(1, 8), minutes=1)
    tt, hr = client(fake).get_hr_stream(1)
    assert len(tt) == len(hr) == 61
    params = fake.calls[-1][2]
    assert params["keys"] == "time,heartrate"
    assert "latlng" not in str(fake.calls)


# --- rate limiting -----------------------------------------------------------

def test_waits_for_next_window_when_15min_budget_is_used():
    slept = []
    fake = FakeStrava(limit="10,1000", usage_start=(4, 4))
    c = StravaClient("tok", http=fake, limiter=RateLimiter(margin=5, sleep=slept.append, now=lambda: 100))
    c._get("/athlete/activities", {"after": 0, "before": 1, "page": 1, "per_page": 1})  # usage -> 5
    c._get("/athlete/activities", {"after": 0, "before": 1, "page": 1, "per_page": 1})  # must wait first
    assert slept == [805]  # 900 - 100 + 5


def test_daily_limit_stops_the_run():
    fake = FakeStrava(limit="100,10", usage_start=(0, 4))
    c = client(fake, margin=5)
    c._get("/athlete/activities", {"after": 0, "before": 1, "page": 1, "per_page": 1})  # daily 5
    with pytest.raises(RateLimitExhausted):
        c._get("/athlete/activities", {"after": 0, "before": 1, "page": 1, "per_page": 1})


def test_sleep_budget_limits_waiting():
    fake = FakeStrava(limit="6,1000", usage_start=(0, 0))
    c = client(fake, margin=5, max_total_sleep_s=60)
    c._get("/athlete/activities", {"after": 0, "before": 1, "page": 1, "per_page": 1})
    with pytest.raises(RateLimitExhausted):
        c._get("/athlete/activities", {"after": 0, "before": 1, "page": 1, "per_page": 1})


def test_429_waits_and_retries():
    fake = FakeStrava(fail_429_once=True)
    fake.add(id=1, start=t(1, 8), minutes=1)
    slept = []
    c = StravaClient("tok", http=fake, limiter=RateLimiter(sleep=slept.append, now=lambda: 0))
    assert c.get_activity(1)["id"] == 1 and len(slept) == 1


def test_read_limit_header_preferred_when_tighter():
    lim = RateLimiter()
    lim.update({"x-ratelimit-limit": "200,2000", "x-ratelimit-usage": "10,10",
                "x-readratelimit-limit": "100,1000", "x-readratelimit-usage": "95,500"})
    assert lim.limit == (100, 1000) and lim.usage == (95, 500)


# --- source from API fields --------------------------------------------------

def test_source_from_summary():
    assert source_from_summary({"device_name": "Polar Team Pro"}) == "polar"
    assert source_from_summary({"external_id": "garmin_ping_123"}) == "garmin"
    assert source_from_summary({"external_id": "abc.fit"}) is None


# --- pipeline ----------------------------------------------------------------

def test_window_dedupes_with_detail_only_for_overlaps_and_skips_no_hr():
    fake = FakeStrava()
    # 3 Mar: Polar + Garmin copy of one game (Polar wins), plus a solo run.
    fake.add(id=10, start=t(3, 16), minutes=60, hr=150, device="Polar Team Pro")
    fake.add(id=11, start=t(3, 16, 2), minutes=58, hr=180, device="Garmin vivoactive 4S")
    fake.add(id=12, start=t(3, 19), minutes=10, hr=150, device="Garmin vivoactive 4S")
    fake.add(id=13, start=t(3, 8), minutes=30, has_hr=False, device="Strava iPhone App")
    res = process_window(client(fake), date(2025, 3, 3), date(2025, 3, 3))
    day = res.per_day[date(2025, 3, 3)]
    assert day[4] == pytest.approx(70.0)          # 60 + 10 min at 150 bpm, Garmin copy dropped
    assert res.decisions[0].kept_id == "10" and res.decisions[0].dropped_ids == ("11",)
    paths = fake.paths()
    assert "/activities/10" in paths and "/activities/11" in paths   # overlap -> detail
    assert "/activities/12" not in paths                              # solo -> no detail call
    assert not any(p.startswith("/activities/13") for p in paths)     # no HR -> never fetched
    assert "/activities/11/streams" not in paths                      # dropped -> no stream


def test_kept_copy_without_stream_hr_falls_back_to_next_source():
    fake = FakeStrava()
    fake.add(id=20, start=t(4, 16), minutes=30, device="Polar Team Pro", stream_hr=False)
    fake.add(id=21, start=t(4, 16, 1), minutes=30, hr=150, device="Garmin Venu")
    res = process_window(client(fake), date(2025, 3, 4), date(2025, 3, 4))
    assert res.per_day[date(2025, 3, 4)][4] == pytest.approx(30.0)
    assert res.decisions[0].kept_id == "21"


def test_midnight_straddling_duplicate_seen_across_chunks():
    fake = FakeStrava()
    # 22:58 UTC on 5 Mar = 23:58 Budapest; Garmin copy starts 00:01 local on 6 Mar.
    fake.add(id=30, start=t(5, 22, 58), minutes=40, hr=150, device="Polar H10 / Polar Flow")
    fake.add(id=31, start=t(5, 23, 1), minutes=40, hr=150, device="Garmin Venu")
    a = process_window(client(fake), date(2025, 3, 5), date(2025, 3, 5))
    b = process_window(client(fake), date(2025, 3, 6), date(2025, 3, 6))
    assert a.per_day[date(2025, 3, 5)][4] == pytest.approx(40.0)
    assert b.per_day[date(2025, 3, 6)] == [0.0] * 7   # Garmin copy not counted again


def _fake_month():
    fake = FakeStrava()
    for d in range(1, 29):
        fake.add(id=100 + d, start=t(d, 16), minutes=10, hr=150, device="Garmin Venu")
    return fake


def test_backfill_writes_csv_from_start_date(tmp_path):
    fake = _fake_month()
    csv_path, log = tmp_path / "daily.csv", tmp_path / "log.csv"
    rep = run(client(fake), today=date(2025, 3, 28), csv_path=csv_path, log_path=log,
              start_date=date(2025, 3, 1), chunk_days=10)
    assert rep.processed[0] == (date(2025, 3, 1), date(2025, 3, 10))
    assert rep.done_through == date(2025, 3, 28) and not rep.stopped_early
    rows = list(csv.DictReader(csv_path.open()))
    assert len(rows) == 28 and rows[0]["date"] == "2025-03-01"
    assert float(rows[0]["band5_min"]) == pytest.approx(10.0)
    assert float(rows[0]["hr_exertion"]) == pytest.approx(22.0)
    assert rows[0]["warmup"] == "1" and "lat" not in rows[0]


def test_backfill_resumes_after_rate_limit(tmp_path):
    fake = _fake_month()
    fake.limit = "1000,25"                 # daily budget runs out mid-backfill
    csv_path, log = tmp_path / "daily.csv", tmp_path / "log.csv"
    rep1 = run(client(fake, margin=0), today=date(2025, 3, 28), csv_path=csv_path, log_path=log,
               start_date=date(2025, 3, 1), chunk_days=10)
    assert rep1.stopped_early and rep1.processed == [(date(2025, 3, 1), date(2025, 3, 10)),
                                                     (date(2025, 3, 11), date(2025, 3, 20))]
    assert max(read_daily(csv_path)) == date(2025, 3, 20)

    fake.usage = [0, 0]                    # next day: fresh budget
    rep2 = run(client(fake, margin=0), today=date(2025, 3, 28), csv_path=csv_path, log_path=log,
               start_date=date(2025, 3, 1), chunk_days=10)
    assert rep2.processed[0][0] == date(2025, 3, 21) and not rep2.stopped_early
    assert len(read_daily(csv_path)) == 28


def test_daily_run_refreshes_last_7_days_and_picks_up_late_sync(tmp_path):
    fake = _fake_month()
    csv_path, log = tmp_path / "daily.csv", tmp_path / "log.csv"
    kw = dict(csv_path=csv_path, log_path=log, start_date=date(2025, 3, 1), chunk_days=31)
    run(client(fake), today=date(2025, 3, 28), **kw)
    # A Polar copy of 25 Mar syncs late, plus a new session today.
    fake.add(id=900, start=t(25, 16), minutes=10, hr=180, device="Polar Team Pro")
    fake.calls.clear()
    rep = run(client(fake), today=date(2025, 3, 28), **kw)
    assert rep.processed == [(date(2025, 3, 22), date(2025, 3, 28))]
    day = read_daily(csv_path)[date(2025, 3, 25)]
    assert day[5] == pytest.approx(10.0) and day[4] == 0     # Polar (180 bpm) replaced Garmin
    assert len(read_daily(csv_path)) == 28                     # older days kept untouched
    rows = list(csv.DictReader(log.open()))
    assert any(r["kept_id"] == "900" for r in rows)
