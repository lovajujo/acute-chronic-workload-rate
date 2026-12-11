# ACWR from HR exertion: build spec

Status: decided in chat 2026-12-11 (dedupe, file formats and date scope added later the same day). Use this as the starting brief for Claude Code (web) in the portfolio repo.

## Goal
Daily internal-load monitoring from all my activities (Garmin and Polar, via Strava), shown as an EWMA acute:chronic workload ratio on a static portfolio page. It updates automatically every day.

## Scope decisions
- Internal load only: HR exertion. Applies to every activity type (football, running, cycling, gym).
- No locomotor/speed-band load and no Player Load for now (cycling makes speed bands meaningless; no raw IMU data).
- Data source: Strava (contains Garmin and Polar activities; I almost never record in Strava itself).
- Date scope: only activities from 2025-01-01 onwards. Config constant `START_DATE = 2025-01-01`; both the archive importer and the API fetch skip anything earlier. The first ~28 days are the EWMA warm-up.

## Input file formats (Strava archive)
- Mostly `.gz` and `.gpx` files. `.gz` wraps another file (e.g. `.fit.gz` or `.gpx.gz`): decompress with Python gzip and look at the inner extension.
- Support `.fit`, `.fit.gz`, `.gpx`, `.gpx.gz`.
- GPX carries heart rate only in the Garmin TrackPointExtension (`gpxtpx:hr`); a plain GPX reader skips it. Many GPX files may have no HR: detect and treat as "no usable HR".
- GPX has no manufacturer field; the `creator` attribute may name the device/app (reliability unknown). FIT has the manufacturer in `file_id`.
- Sampling may be irregular: use time differences between points and cap long gaps.
- Parse HR and time only. Never store GPS.
- BEFORE writing the dedupe source-detection rule, print an archive summary: counts per file type, how many have HR, and the distribution of `creator` / manufacturer values. Decide the Polar vs Garmin rule from that. Fallback: match files to rows in `activities.csv` (activity ID or filename) and use Strava's own metadata for the source.
- `activities.csv` dates may be UTC; check the boundary around midnight (e.g. 1 Jan 2025) when applying START_DATE and when assigning local days.

## Deduplication (must run BEFORE daily load)
Context: I sometimes record the same session with Polar Team Pro (chest-strap quality HR, the better signal) and a Garmin on the wrist. Sometimes only Polar, sometimes only Garmin, sometimes a Garmin or Strava-recorded run/ride. Both copies end up in Strava, so they must not be summed.
- Duplicate = activities whose time ranges overlap substantially (e.g. overlap > 50% of the shorter one) or whose start times are within a few minutes. Do not rely on title or sport type.
- Keep one activity per overlap group. Source priority: Polar > Garmin > Strava-recorded.
- Identify the source from available metadata (see input formats above; Strava API device_name / activity fields). Document the rule used.
- A source with no usable HR stream cannot win over one that has it (fallback to the next source).
- Back-to-back non-overlapping sessions are NOT duplicates and are all kept.
- Write every decision to `data/dedupe_log.csv` (kept id and source, dropped ids and sources, overlap %). No averaging or summing of two sources.
- Unit tests: Polar + Garmin overlap -> Polar kept; Garmin + Strava overlap -> Garmin kept; single activity kept; adjacent sessions both kept; Polar without HR + Garmin with HR -> Garmin kept.

## Calculation
- HRmax = 195 bpm (estimated). Make it a config constant.
- Bands (% of HRmax -> bpm, left-closed), weight:
  1. 25-45% (48.75-87.75): x1
  2. 45-55% (87.75-107.25): x1
  3. 55-65% (107.25-126.75): x1.2
  4. 65-75% (126.75-146.25): x1.5
  5. 75-85% (146.25-165.75): x2.2
  6. 85-95% (165.75-185.25): x4.5
  7. 95-105% (185.25-204.75): x9
- HR below band 1 or above band 7 contributes 0.
- Per activity: HR exertion = sum over bands of (minutes in band x weight). Time comes from the per-second HR stream (time + heartrate). Cap sample gaps (e.g. >10 s) so pauses are not counted.
- Daily load = sum of the kept (deduplicated) activities of that local day (Europe/Budapest). Rest days = 0 (never missing).
- EWMA: lambda = 2/(N+1); EWMA_t = lambda*load_t + (1-lambda)*EWMA_(t-1); acute N=7, chronic N=28.
- ACWR = EWMA7 / EWMA28.
- First ~28 days are a warm-up: show greyed out / flagged as unreliable.
- Reference bands 0.8-1.3 and >=1.5 may be drawn as context, but the page must say they are not a validated injury predictor.

## Data flow
Two roles for data:
- Archive (one-time download): development and validation only. Raw files are private (see privacy rules); only files from START_DATE onwards are used.
- Strava API: production. Both the history backfill and the daily updates.

1. Strava API app (own account; OAuth done by me in the browser). Refresh token, client id and secret live ONLY in GitHub Actions secrets. Never in chat or in the repo.
2. Scheduled GitHub Action (daily cron, UTC, plus workflow_dispatch) runs a Python script: refresh token, fetch activities (`after` filter), skip activities without HR (check has_heartrate), deduplicate, fetch streams, compute band minutes and HR exertion.
3. Backfill: the first manual run (workflow_dispatch) pulls everything since START_DATE; throttle to Strava's limits (400 requests / 15 min, 4,000 / day) and make the script resumable across runs. Daily runs continue from there with the same code path.
4. Each daily run re-fetches and recomputes the last ~7 days (late Garmin/Polar syncs, delayed duplicates), then re-runs dedupe on that window. State is the existing `data/daily_load.csv`.
5. Script updates `data/daily_load.csv` (date, minutes per band 1-7, hr_exertion, ewma7, ewma28, acwr) and `data/dedupe_log.csv` and commits them.
6. Static page (HTML + JS, Plotly or Chart.js) on GitHub Pages loads the CSV and draws: daily load bars, EWMA7 and EWMA28 lines, ACWR line with warm-up greyed. Add a "Methods and limitations" section.

## Privacy rules
- Raw activity files and Strava streams contain GPS. Never put them in a public repo (git history keeps them). Raw files stay in a private repo or the local/Claude Code session only.
- Public repo gets aggregates only (daily_load.csv, dedupe_log.csv without GPS).
- Do not display other people's Strava data (Strava API policy).

## Development plan
1. Calculation module with unit tests (synthetic data first; hand-checked example). (Claude Code has built the first step.)
2. Archive summary script (file types, HR presence, creator/manufacturer values), then the file parsers (FIT, GPX HR extension, gz).
3. Deduplication module with the tests above.
4. Validate on the Strava bulk archive (Settings > My Account > Download or delete your account > Request your archive; plus activities.csv), files from START_DATE only. Check whether Polar-synced activities have original files; if not, use the API streams for them.
5. Strava API fetch script with throttling and resumable backfill, run live only inside the GitHub Action (the Claude Code web sandbox may not reach Strava; test with archive or sample data there).
6. Workflow YAML, then the static page and methods text.

## Known limitations to state on the page
- Wrist optical HR is noisier at high intensity than a chest strap; when both exist, the Polar chest-strap signal is used.
- HRmax is estimated, so band edges are approximate.
- ACWR is a descriptive monitoring tool, with a debated link to injury (mathematical coupling criticism, Impellizzeri et al.). EWMA reduces some issues but does not remove them.
