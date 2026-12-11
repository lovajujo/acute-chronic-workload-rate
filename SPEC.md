# ACWR from HR exertion: build spec

Status: revised 2026-12-11. The Strava API plan is dropped (it now needs a paid subscription). The project is two versions that share one calculation core.

## Goal
Internal-load monitoring from my activities (Garmin and Polar), shown as an EWMA acute:chronic workload ratio on a static portfolio page.

## Two versions, one core
- **Version A (archive):** Strava bulk-export files (Garmin + Polar). The page shows only **April 2025** and **April 2026**, as two panels side by side with identical axes. Built once from the archive; no live updates.
- **Version B (live):** Garmin Connect Personal API (free key), daily GitHub Action. Garmin only (no Polar). Not built yet: first a probe script reports what the API returns (see Development plan).
- Shared core (`acwr/`): parsers, timer/coverage, dedupe, exclusion, daily series, EWMA/ACWR, CSV output.
- Deprecated, kept but optional and not wired into any workflow: `acwr/strava.py`, `acwr/update.py`, `scripts/update_from_strava.py`, `docs/strava_setup.md` (and their tests, which stay green).

## Scope decisions
- Internal load only: HR exertion. Applies to every activity type (football, running, cycling, gym).
- No locomotor/speed-band load and no Player Load.
- Date scope: `START_DATE = 2025-01-01`, compared with the LOCAL (Europe/Budapest) start day. The calculation runs on the full series from START_DATE so the EWMA is warmed up; Version A only crops the display.

## Input file formats (Version A archive)
- `.fit`, `.fit.gz`, `.tcx`, `.tcx.gz`, `.gpx`, `.gpx.gz`. `.gz` wraps another file: decompress and use the inner extension, else sniff the content.
- FIT (Garmin, some Polar): manufacturer in `file_id` decides the source; timer start/stop events give the running timer.
- TCX (Polar: Team Pro "Polar Pro", Polar Beat, Polar Flow app): `Creator/Name` decides the source; laps (StartTime + TotalTimeSeconds) give the timer; HR in `HeartRateBpm/Value`.
- GPX: HR only in the Garmin TrackPointExtension (`gpxtpx:hr`). `creator="StravaGPX"` is the exporter, so the source is "unknown". No timer.
- `activities.csv` (optional): only used to cross-check start times (its dates are UTC).
- Parse time, HR and timer only. Never store GPS.

## Pauses, gaps and HR coverage
- Real pauses come from the device timer: FIT timer start/stop events, TCX laps. Time outside a running timer counts for nothing.
- Inside a running timer each record's HR is carried forward to the next record if the gap is at most `CARRY_FORWARD_S[source]`; a longer gap, or a record without HR, is missing data.
  - Garmin: 60 s (smart recording logs every 1-25 s while moving).
  - Polar: 10 s (records every second, so a longer gap is real data loss and is flagged).
- Fallback for files without timer information (GPX, FIT without timer events) and other sources: `MAX_GAP_S = 30`. Gaps over 30 s are pauses; shorter gaps are carried forward.
- Per activity: `timer_min` (running timer), `hr_covered_min` (timer time with a usable HR value), `hr_coverage = hr_covered_min / timer_min`.
- HR below band 1 or above band 7 is covered (it was measured) but adds no load.

## Exclusion of poor HR coverage
Decision: sessions with poor HR coverage are OUT of the analysis. No imputation, no scaling up.
- `EXCLUDE_COVERAGE = 0.80` (config constant). A session with `hr_coverage < EXCLUDE_COVERAGE` is excluded (reason `low_coverage`; no HR at all: `no_hr`).
- A day containing an excluded session is an **excluded day**: its load is MISSING (not 0), even if other sessions that day were good.
- Excluded days are removed from the EWMA series: no update that day, the EWMA carries over unchanged to the next day, no ACWR value. They are not rest days.
- Every excluded session goes to `data/excluded_sessions.csv`: date, source, timer_min, hr_covered_min, hr_coverage, reason (no GPS).

## Deduplication (runs BEFORE daily load and exclusion)
Context: the same session is sometimes recorded with Polar Team Pro (chest strap, the better signal) and a Garmin on the wrist. Both copies end up in the export, so they must not be summed.
- Duplicate = time ranges overlap by more than 50% of the shorter one, or starts within 5 minutes. Title and sport type are ignored.
- Ranking within a group: usable HR (has HR and coverage >= EXCLUDE_COVERAGE) first, then any HR, then source priority Polar > Garmin > Strava > unknown, then longer duration. So a poor-coverage Polar copy loses to a good Garmin copy.
- Back-to-back non-overlapping sessions are not duplicates and are all kept (a long Garmin spanning two Polar sessions is dropped, both Polar sessions kept).
- Every decision goes to `data/dedupe_log.csv` (kept id and source, dropped ids and sources, overlap %). No averaging or summing of two sources.

## Calculation
- HRmax = 195 bpm (estimated, config constant).
- Bands (% of HRmax, left-closed), weight: 25-45% x1, 45-55% x1, 55-65% x1.2, 65-75% x1.5, 75-85% x2.2, 85-95% x4.5, 95-105% x9.
- Per activity: HR exertion = sum over bands of (minutes in band x weight), counted inside the timer only.
- Daily load = sum of the kept sessions of that local day (Europe/Budapest). Days without sessions are rest days (load 0). Excluded days are missing (see above).
- EWMA: lambda = 2/(N+1); EWMA_t = lambda*load_t + (1-lambda)*EWMA_(t-1), seeded at 0; acute N=7, chronic N=28. ACWR = EWMA7 / EWMA28.
- First 28 days from START_DATE are a warm-up (flagged).
- Reference bands 0.8-1.3 and >=1.5 may be drawn as context only.

## Outputs (public repo, aggregates only)
- `data/daily_load.csv`: date, band1..7 minutes, hr_exertion, ewma7, ewma28, acwr, warmup, excluded. Excluded days have empty values and `excluded=1`.
- `data/dedupe_log.csv`, `data/excluded_sessions.csv`.

## Version A page (`site/a/`)
- Static HTML + JS (Plotly or Chart.js), deployed with a GitHub Pages workflow.
- Only April 2025 and April 2026, two panels side by side, identical axes: daily load bars, EWMA7 and EWMA28 lines, ACWR line, reference bands 0.8-1.3 and 1.5 as context only.
- Excluded days shown as clearly marked gaps (marker or shaded band with a label), never as zero bars.
- Show the data cut-off date.
- "Methods and limitations": HR bands and weights, EWMA formula, dedupe rule, exclusion rule and threshold, HRmax 195 estimated, excluded games probably bias ACWR low around those days, ACWR is descriptive and not a validated injury predictor.

## Version B (Garmin Connect Personal API)
- Step 1 only: `scripts/garmin_probe.py` reads the key/tokens from environment variables, never prints or logs secrets, fetches one recent activity and prints the response STRUCTURE: FIT or JSON, per-sample HR (time + hr) or only summary HR, how far back activities can be listed, whether "since a date" works. Base URL and endpoints configurable.
- The daily fetcher and workflow are built only after the probe result is reported.

## Privacy rules
- Raw activity files contain GPS. Never put them in the public repo (git history keeps them). Raw files stay local or in the Claude Code session only.
- Public repo gets aggregates only.
- Secrets (Garmin keys/tokens) live only in GitHub Actions secrets. Never in chat or in the repo.

## Development plan
1. Calculation module with unit tests. Done.
2. Parsers (FIT, TCX, GPX, gz) and archive summary. Done.
3. Deduplication module. Done.
4. Timer-based pauses, coverage, exclusion, `scripts/build_from_archive.py`. Done (Phase 1); validated in `docs/validation.md`.
5. Version A page and Pages workflow (Phase 2).
6. Version B probe script (Phase 3), then fetcher and workflow after the probe result.

## Known limitations to state on the page
- Wrist optical HR is noisier at high intensity than a chest strap; when both exist, the Polar chest-strap signal is used.
- HRmax is estimated, so band edges are approximate.
- Excluded sessions (mostly games with chest-strap dropouts) are missing, not zero, so ACWR around those days is probably biased low.
- ACWR is a descriptive monitoring tool, with a debated link to injury (mathematical coupling criticism, Impellizzeri et al.). EWMA reduces some issues but does not remove them.
