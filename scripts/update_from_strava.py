"""DEPRECATED / optional: the Strava API now needs a paid subscription, so the
project no longer uses it (see SPEC.md). Kept with its tests; not wired into
any workflow.

Run the Strava -> daily_load.csv update. Meant for GitHub Actions.

Needs env vars (GitHub Actions secrets): STRAVA_CLIENT_ID,
STRAVA_CLIENT_SECRET, STRAVA_REFRESH_TOKEN. Never prints them.
Exit code 0 also when the rate limit stopped the run early: finished chunks
are saved and the next run resumes.
"""

import os
import sys
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from acwr import config  # noqa: E402
from acwr.strava import StravaClient, refresh_access_token  # noqa: E402
from acwr.update import run  # noqa: E402


def main() -> int:
    missing = [k for k in ("STRAVA_CLIENT_ID", "STRAVA_CLIENT_SECRET", "STRAVA_REFRESH_TOKEN")
               if not os.environ.get(k)]
    if missing:
        print("missing env vars:", ", ".join(missing))
        return 2
    tok = refresh_access_token(os.environ["STRAVA_CLIENT_ID"], os.environ["STRAVA_CLIENT_SECRET"],
                               os.environ["STRAVA_REFRESH_TOKEN"])
    if os.environ.get("GITHUB_ACTIONS"):
        print(f"::add-mask::{tok['access_token']}")
    if tok.get("refresh_token") and tok["refresh_token"] != os.environ["STRAVA_REFRESH_TOKEN"]:
        print("WARNING: Strava issued a new refresh token. The stored secret still works "
              "until Strava revokes it; if runs start failing at token refresh, re-authorize "
              "and update STRAVA_REFRESH_TOKEN.")
    today = datetime.now(ZoneInfo(config.TIMEZONE)).date()
    rep = run(StravaClient(tok["access_token"]), today)
    for a, b in rep.processed:
        print(f"processed {a}..{b}")
    print(f"done through {rep.done_through}; activities used {rep.activities_used}; "
          f"API requests {rep.requests}")
    if rep.stopped_early:
        print(f"stopped early ({rep.reason}); next run resumes from {rep.done_through}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
