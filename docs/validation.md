# Validation on Strava archive files

Only aggregates are recorded here. Raw files (they contain GPS) stay out of the
repo; they were processed in a private session only.

Reproduce: `python scripts/archive_summary.py <folder or files>`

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
