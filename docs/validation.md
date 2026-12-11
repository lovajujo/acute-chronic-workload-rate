# Validation on Strava archive files

Only aggregates are recorded here. Raw files (they contain GPS) stay out of the
repo; they were processed in a private session only.

Reproduce: `python scripts/build_from_archive.py <archive folder>` (outputs in `data/`) and `python scripts/archive_summary.py <folder or files>`.

## Round 3 (2026-12-11): full Drive folder, timer-based pauses, exclusion

The earlier 72-file batch was incomplete. The whole Drive folder was
re-scanned: 1,228 files, of which **561 were read** (every file with a
Strava id >= 13,000,000,000; lower ids were checked to be before 2025).
559 are on/after START_DATE (2025-01-01, local day), 2 are earlier
(calibration files from 2024). No file was unreadable. Raw files stayed in the
session scratch folder; only the aggregates below are in the repo.

### Archive summary

| File type | Source (from file) | Timer from | Files |
|---|---|---|---|
| FIT | Garmin (`file_id.manufacturer = garmin`) | timer start/stop events | 495 |
| TCX | Polar (`Creator/Name`: 56 "Polar Pro" = Team Pro, 4 Polar Flow app, 2 Polar BEAT) | laps | 62 |
| FIT | Polar (`polar_electro`) | timer start/stop events | 2 |

No GPX and no `activities.csv` in this folder. Every FIT file had timer
events and every TCX file had laps, so the 30 s fallback was not needed for
any in-scope file. All Polar files record every second; no Polar file had a
gap over 10 s inside its timer.

### Counted minutes vs device timer (all 559 in-scope files)

"Device timer" = FIT `session.total_timer_time` or the sum of TCX lap
`TotalTimeSeconds`.

| Method | Median difference | Within 0.5 min | Within 2% |
|---|---|---|---|
| New timer (events / laps) | 0.00 min | 559 / 559 | 559 / 559 |
| New HR-covered minutes | 0.00 min | 450 / 559 | 528 / 559 |
| Old rule (HR samples, gaps > 30 s dropped) | -0.66 min | 246 / 559 | 375 / 559 |

- The old 30 s rule undercounted 179 of 495 Garmin sessions by more than 2%
  (smart-recording gaps of 31-60 s). The new rule fixes that: Garmin gaps up
  to 60 s inside a running timer are carried forward.
- Garmin gaps over 60 s inside a running timer: 110 gaps in 76 sessions.
  They count as missing data and lower coverage.
- Coverage (HR-covered / timer): Garmin 467 sessions >= 0.98, 19 between
  0.80 and 0.98, 9 below 0.80. Polar 60 >= 0.98, 2 between 0.80 and 0.98,
  2 below 0.80. For the 548 sessions at or above 0.80, the median of
  covered minutes / device timer is 1.000.

### Deduplication

29 duplicates dropped, all Garmin copies of a Polar session (overlap
93-100%); every Polar copy had good coverage, so Polar was kept each time.
No case in this data needed the new "good copy beats poor copy" rule; it is
covered by unit tests.

### Exclusion (EXCLUDE_COVERAGE = 0.80)

11 kept sessions are excluded (`data/excluded_sessions.csv`), giving 11
excluded days. 10 are long sessions (100-141 min, mostly weekend games)
with chest-strap dropouts; one is a 2025 Polar BEAT session with no HR at all.

| Date | Source | Timer min | HR min | Coverage |
|---|---|---|---|---|
| 2025-01-19 | polar | 27.6 | 0.0 | 0.000 (no HR) |
| 2025-03-22 | garmin | 131.4 | 32.0 | 0.244 |
| 2025-04-05 | garmin | 109.5 | 82.4 | 0.752 |
| 2025-04-13 | garmin | 104.8 | 13.9 | 0.132 |
| 2025-09-21 | garmin | 141.4 | 82.7 | 0.584 |
| 2026-05-01 | polar | 103.3 | 73.7 | 0.714 |
| 2026-10-11 | garmin | 107.4 | 79.1 | 0.737 |
| 2026-10-24 | garmin | 103.4 | 74.3 | 0.719 |
| 2026-11-01 | garmin | 113.5 | 15.4 | 0.136 |
| 2026-11-07 | garmin | 116.0 | 48.9 | 0.421 |
| 2026-11-14 | garmin | 109.3 | 54.7 | 0.500 |

### Pipeline result (`scripts/build_from_archive.py`)

- 530 kept sessions (466 Garmin, 64 Polar), 707 days from 2025-01-01 to
  2026-12-08 (last activity, the data cut-off), 11 excluded days.
- Excluded days: Jan-Mar 2025: 2; April 2025: 2; April 2026: 0.
- Files per month: January 2025 has 2, February 2025 has none, March 2025
  has 10. With so little data before March, EWMA28 is low in early April
  2025 and ACWR there reaches about 2.0. Whether February was real rest or a
  missing upload is open.

Rounds 1 and 2 below used the older 30 s gap rule and are kept for history.

## Round 2 (2026-12-11): 72 FIT files from Drive + 5 earlier files

### Archive summary (SPEC: print before fixing the source rule)

| | count |
|---|---|
| files | 77 (0 parse errors) |
| by inner type | 75 FIT, 2 GPX |
| before START_DATE (2025-01-01, local day) | 5 (2020 GPX rides, 2021-22 Garmin) |
| in scope | 72, all with HR |
| FIT `file_id.manufacturer` | `garmin` 73, `polar_electro` 2 |
| GPX `creator` | `StravaGPX` 2 (exporter, says nothing about the device) |
| in-scope source | Garmin 70 (Vivoactive 4S), Polar 2 |

Note: round-1 FIT files were already decompressed; all Drive files are `.fit.gz`.

**Source rule decided from this:** FIT manufacturer decides (`polar_electro`
-> Polar, `garmin` -> Garmin). The first version only matched the exact string
`polar` and would have labelled real Polar files "unknown"; fixed and tested.
GPX gives "unknown" (lowest priority). For API data the rule falls back to
Strava's `device_name` (still to be checked in step 5).

Garmin files sometimes list a paired Polar chest strap
(`device_info: polar_electro / heart_rate`). The source is still Garmin (the
recorder), but the HR in those files comes from a chest strap.

### Deduplication on real data

One real duplicate pair: 2026-12-08, Polar run 12:20 (25.8 min) and Garmin run
12:21 (25.1 min), overlap 100% of the shorter. Polar kept, Garmin dropped.
HR exertion of the two copies: 38.2 (Polar) vs 37.3 (Garmin), so the two
devices agree within 3% on this session.

### Time handling

- Local day: Europe/Budapest, from the FIT session start time (UTC).
  START_DATE is compared with the local day, so a session starting 00:30 local
  on 1 Jan 2025 (23:30 UTC on 31 Dec) is in scope; unit-tested.
- Latest local start in the sample: 22:47 (no cross-midnight session here).

### Counted minutes vs device timer (MAX_GAP_S = 30)

For 60 of 72 sessions counted minutes are within 1 min of the device timer.
The rest fall in two groups with different causes:

1. **Smart-recording gaps with no pause** (May-Aug 2026, cycling and long
   runs): the timer never stopped, but Garmin wrote some samples 31-77 s
   apart. The 30 s cap drops that real time: -3.9 to -7.5 min (2-7%) per
   session. No single cap separates these from real pauses (a 2021 run had
   real pauses of 52-85 s). Since Sept 2026 the watch records every second
   and this no longer happens. Possible fix for FIT input: use the timer
   start/stop events instead of a gap cap (not done; API streams have no
   timer events).
2. **HR dropouts** (football, mostly ~110 min weekend sessions): records
   continue every second, but HR is missing for long stretches (up to 21 min).

   | Date | Timer | Minutes with HR | HR samples |
   |---|---|---|---|
   | 2026-11-01 | 113.5 | 15.4 | 14% |
   | 2026-11-07 | 116.0 | 48.9 | 42% |
   | 2026-11-14 | 109.3 | 55.4 | 50% |
   | 2026-10-24 | 103.4 | 100.5 | 72% |
   | 2026-10-11 | 107.4 | 88.7 | 74% |

   Cause (confirmed by the athlete): these were games recorded on the Garmin
   with a paired Polar H10 chest strap, and the strap was probably not wet
   enough to keep contact. There is no separate Polar recording, so dedupe
   cannot help. The dropouts are spread across the whole game, not only the
   start (HR coverage per 10-min block on 2026-11-01: 35, 13, 16, 18, 9, 42,
   6, 2, 0, 5, 6, 4 %). The wrist sensor does not fill in while a strap is
   paired. Those minutes are unmeasured, so as computed now they add 0 load
   and game days are under-counted. Handling still to be decided.

### Pipeline result

72 activities -> 71 after dedupe -> 208 days (2026-05-15 .. 2026-12-08),
62 training days, total HR exertion 7743.

## Round 1 (earlier): 5 uploaded files

3 Garmin Venu Sq FIT files (2021-22) and 2 Strava GPX rides (2020, no HR).
Showed that a 10 s gap cap dropped ~6% of a smart-recorded football session;
`MAX_GAP_S` was raised to 30 s (counted minutes then matched the timer within
0.3 min). All 5 files are now outside START_DATE.
