> **Deprecated / optional.** The Strava API now needs a paid subscription, so the project no longer uses it (see SPEC.md). This guide is kept for reference only; nothing runs it.

# Strava API setup (one-time, done by the athlete)

Do all of this in your own browser/terminal. Never paste the secret, the
code or the tokens into a chat, an issue or a commit.

1. Create the API app: https://www.strava.com/settings/api
   - Application name: anything; Website: your portfolio URL.
   - Authorization Callback Domain: `localhost`
   - Note the **Client ID** and **Client Secret**.
2. Authorize your own account, with read access to all activities
   (`activity:read_all`, so "Only me" activities are included). Open, with
   your Client ID filled in:
   `https://www.strava.com/oauth/authorize?client_id=CLIENT_ID&response_type=code&redirect_uri=http://localhost/exchange_token&approval_prompt=force&scope=activity:read_all`
   After "Authorize" the browser goes to a localhost page that fails to load.
   That is expected: copy the `code=...` value from its address bar.
3. Exchange the code for a refresh token (the code works once, for a few minutes):

   ```bash
   curl -X POST https://www.strava.com/oauth/token \
     -F client_id=CLIENT_ID -F client_secret=CLIENT_SECRET \
     -F code=CODE -F grant_type=authorization_code
   ```

   Keep the `refresh_token` value from the response.
4. In the GitHub repo: Settings > Secrets and variables > Actions > New
   repository secret. Add `STRAVA_CLIENT_ID`, `STRAVA_CLIENT_SECRET` and
   `STRAVA_REFRESH_TOKEN`.

The workflow (step 6) runs `python scripts/update_from_strava.py` with those
secrets. The script refreshes a short-lived access token on every run.

## What the script does with the API

- `GET /athlete/activities` with `after`/`before` (paginated, 200 per page).
- Skips activities with `has_heartrate: false` (no further calls for them).
- `GET /activities/{id}` only for activities that overlap another one and
  whose source is not clear from the list (`device_name`, or `external_id`
  starting with `garmin`). This keeps the backfill cheap.
- `GET /activities/{id}/streams?keys=time,heartrate` for kept activities only.
  Position (`latlng`) is never requested.

## Rate limits and resuming

Limits are read from every response (`X-RateLimit-*` and, if present, the
tighter `X-ReadRateLimit-*` headers), so the script adapts if Strava changes
them. When the 15-minute window is nearly full it waits for the next window
(up to 4 h per run). When the daily limit is nearly reached it stops cleanly.
History is processed in 31-day chunks and the CSV is saved after each one,
so the next run continues where the last one stopped. Every run also
recomputes the last 7 days (late Garmin/Polar syncs, late duplicates).

Rough cost of the backfill: 1 request per 200 activities listed, 1 stream
request per kept activity with HR, plus 1 detail request per possible
duplicate whose source is unclear.
