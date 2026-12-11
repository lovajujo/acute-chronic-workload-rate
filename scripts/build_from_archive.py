"""Version A: Strava bulk-export files -> data/daily_load.csv (+ dedupe log,
excluded sessions). Aggregates only; raw files are read in place and never
copied into the repo.

Usage:
    python scripts/build_from_archive.py ARCHIVE_DIR [--activities-csv PATH]
        [--end YYYY-MM-DD] [--out-dir data]

ARCHIVE_DIR holds the archive's activity files (*.fit[.gz], *.tcx[.gz],
*.gpx[.gz]), e.g. the export's activities/ folder. The full series starts
at START_DATE so the EWMA is warmed up; the page crops the display.
activities.csv (optional) is only used to cross-check start times.
"""

from __future__ import annotations

import argparse
import csv
import sys
from collections import Counter
from datetime import date, datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from acwr import config  # noqa: E402
from acwr.archive import load_archive  # noqa: E402
from acwr.build import Session, build, write_excluded  # noqa: E402
from acwr.dedupe import write_dedupe_log  # noqa: E402
from acwr.store import write_daily  # noqa: E402

PATTERNS = ("*.fit", "*.fit.gz", "*.tcx", "*.tcx.gz", "*.gpx", "*.gpx.gz")


def read_activities_csv(path: Path) -> dict[str, datetime]:
    """Strava's activities.csv: Activity ID -> Activity Date (UTC)."""
    out = {}
    with path.open(newline="", encoding="utf-8-sig") as f:
        for r in csv.DictReader(f):
            aid, raw = r.get("Activity ID"), r.get("Activity Date")
            if not aid or not raw:
                continue
            try:
                out[aid] = datetime.strptime(raw, "%b %d, %Y, %I:%M:%S %p").replace(tzinfo=timezone.utc)
            except ValueError:
                continue
    return out


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("archive_dir", type=Path)
    ap.add_argument("--activities-csv", type=Path)
    ap.add_argument("--end", type=date.fromisoformat, help="last day of the series (default: last activity day)")
    ap.add_argument("--out-dir", type=Path, default=Path("data"))
    args = ap.parse_args(argv)

    paths = sorted({p for pat in PATTERNS for p in args.archive_dir.rglob(pat)})
    res = load_archive(paths)
    print(f"files: {len(paths)}  in scope: {len(res.activities)}  before START_DATE: "
          f"{len(res.out_of_scope)}  unreadable: {len(res.errors)}")
    for name, err in res.errors:
        print(f"  unreadable {name}: {err}")

    if args.activities_csv and args.activities_csv.exists():
        meta = read_activities_csv(args.activities_csv)
        off = [a.id for a in res.activities if a.id in meta and abs((a.start - meta[a.id]).total_seconds()) > 120]
        missing = len({k for k, v in meta.items() if v.date() >= config.START_DATE} - {a.id for a in res.activities})
        print(f"activities.csv: {len(meta)} rows; start differs > 2 min for {len(off)}; "
              f"in-scope rows without a file: {missing}")

    sessions = []
    for a in res.activities:
        sessions.append(Session(a.to_activity(), a.coverage()))
    out = build(sessions, end=args.end)

    d = args.out_dir
    write_daily(d / Path(config.DAILY_CSV).name, out.rows)
    log = d / Path(config.DEDUPE_LOG).name
    if log.exists():
        log.unlink()  # archive build is a full rebuild
    write_dedupe_log(log, out.decisions)
    write_excluded(d / Path(config.EXCLUDED_CSV).name, out.excluded)

    print(f"kept sessions: {len(out.kept)}  dropped duplicates: "
          f"{sum(len(x.dropped_ids) for x in out.decisions)}  excluded sessions: {len(out.excluded)}")
    print(f"days: {len(out.rows)} ({out.rows[0].date} .. {out.rows[-1].date})  "
          f"excluded days: {sum(r.excluded for r in out.rows)}")
    print("sources kept:", dict(Counter(s.activity.source for s in out.kept)))
    return 0


if __name__ == "__main__":
    sys.exit(main())
