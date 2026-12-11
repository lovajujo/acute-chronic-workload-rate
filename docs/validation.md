# Validation on Strava archive files (step 3, partial)

Sample: 5 files from the Strava bulk archive (3 FIT, 2 GPX). Only aggregates
are recorded here; the raw files (which contain GPS) are not in the repo.

## What the files contain

| Date (local) | Format | Sport | Device (FIT file_id) | HR samples | Recording |
|---|---|---|---|---|---|
| 2020-08-02 | GPX (StravaGPX) | cycling | not in file | none | 1-3 s |
| 2020-08-10 | GPX (StravaGPX) | cycling | not in file | none | 1-2 s |
| 2021-12-30 | FIT | running | Garmin Venu Sq Music | 580 | smart (1-31 s) |
| 2021-12-31 | FIT | football (training) | Garmin Venu Sq Music | 3342 | smart (1-25 s) |
| 2022-01-03 | FIT | running | Garmin Venu Sq Music | 3363 | every 1 s |

Findings:
- FIT `file_id.manufacturer` reliably names the source (`garmin`), so the
  dedupe source rule works for archive FIT files.
- GPX exports are written by Strava (`creator="StravaGPX"`) and carry no device
  info; these two also have no HR, so they are skipped (no load), as the spec
  requires for activities without HR.
- No Polar file was in the sample, so the Polar side of source detection is
  still unchecked against real data (and so is Strava's API `device_name`).

## Pause cap (MAX_GAP_S): changed from 10 s to 30 s

Garmin "smart recording" writes a sample only when something changes, so
gaps of 10-25 s happen while still moving. Minutes counted vs the watch's own
timer time (which excludes pauses):

| Session | Timer time | cap 10 s | cap 30 s | no cap |
|---|---|---|---|---|
| Football 2021-12-31 (smart) | 127.2 min | 120.3 (-6.9) | 127.4 | 129.6 |
| Run 2021-12-30 (smart) | 39.2 min | 39.3 | 39.5 | 42.2 |
| Run 2022-01-03 (1 s) | 56.0 min | 56.0 | 56.0 | 60.4 |

HR exertion for the football session: 339.7 (cap 10) vs 360.7 (cap 30), i.e.
cap 10 under-counted load by about 6%. With cap 30 all three sessions match
the timer within 0.3 min, and every real pause in these files (52-158 s) is
still excluded. `MAX_GAP_S` is now 30.

## End-to-end result (parse -> dedupe -> daily load)

| Date | HR exertion | EWMA7 | EWMA28 | ACWR |
|---|---|---|---|---|
| 2021-12-30 | 137.2 | 34.3 | 9.5 | 3.62 (warm-up) |
| 2021-12-31 | 360.7 | 115.9 | 33.7 | 3.44 (warm-up) |
| 2022-01-03 | 195.7 | 97.8 | 40.7 | 2.40 (warm-up) |

No duplicates in this sample (dedupe made no decisions). The high ACWR values
are the expected warm-up artefact of starting both EWMAs at 0, and are flagged.

## Still to check with more data
- A Polar Team Pro file (manufacturer value, HR quality) and a real Polar+Garmin
  duplicate pair.
- Whether Polar-synced activities have original files in the archive.
