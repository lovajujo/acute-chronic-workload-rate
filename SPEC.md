# ACWR from HR exertion: build spec

Status: decided in chat 2026-12-11. Use this as the starting brief for Claude Code (web) in the portfolio repo.

## Goal
Daily internal-load monitoring from all my activities (Garmin and Polar, via Strava), shown as an EWMA acute:chronic workload ratio on a static portfolio page. It updates automatically every day.

## Scope decisions
- Internal load only: HR exertion. Applies to every activity type (football, running, cycling, gym).
- No locomotor/speed-band load and no Player Load for now (cycling makes speed bands meaningless; no raw IMU data).
- Data source: Strava (contains Garmin and Polar activities).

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
- Per activity: HR exertion = sum over bands of (minutes in band x weight). Time comes from the per-second Strava stream (time + heartrate). Cap sample gaps (e.g. >10 s) so pauses are not counted.
- Daily load = sum of all activities of that local day (Europe/Budapest). Rest days = 0 (never missing).
- EWMA: lambda = 2/(N+1); EWMA_t = lambda*load_t + (1-lambda)*EWMA_(t-1); acute N=7, chronic N=28.
- ACWR = EWMA7 / EWMA28.
- First ~28 days are a warm-up: show greyed out / flagged as unreliable.
- Reference bands 0.8-1.3 and >=1.5 may be drawn as context, but the page must say they are not a validated injury predictor.

## Data flow
1. Strava API app (own account; OAuth done by me in the browser). Refresh token, client id and secret live ONLY in GitHub Actions secrets. Never in chat or in the repo.
2. Scheduled GitHub Action (daily cron, UTC, plus workflow_dispatch) runs a Python script: refresh token, fetch new activities, skip activities without HR (check has_heartrate), fetch streams, compute band minutes and HR exertion.
3. Script appends/updates `data/daily_load.csv` (date, minutes per band 1-7, hr_exertion, ewma7, ewma28, acwr) and commits it.
4. Static page (HTML + JS, Plotly or Chart.js) on GitHub Pages loads the CSV and draws: daily load bars, EWMA7 and EWMA28 lines, ACWR line with warm-up greyed. Add a "Methods and limitations" section.

## Privacy rules
- Strava streams contain GPS. Never commit raw streams or lat/lng. Public repo gets aggregates only.
- Do not display other people's Strava data (Strava API policy).

## Development plan
1. Calculation module with unit tests (synthetic data first; hand-checked example).
2. Validate on the Strava bulk archive (Settings > My Account > Download or delete your account > Request your archive; FIT/GPX/TCX files plus activities.csv), parsing HR from the files.
3. Strava API fetch script, run live only inside the GitHub Action (the Claude Code web sandbox may not reach Strava; test with archive or sample data there).
4. Workflow YAML, then the static page and methods text.

## Known limitations to state on the page
- Wrist optical HR is noisier at high intensity than a chest strap.
- HRmax is estimated, so band edges are approximate.
- ACWR is a descriptive monitoring tool, with a debated link to injury (mathematical coupling criticism, Impellizzeri et al.). EWMA reduces some issues but does not remove them.
