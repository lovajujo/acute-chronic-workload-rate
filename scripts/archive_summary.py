"""Print an archive summary and run the pipeline on archive files.

Usage: python scripts/archive_summary.py PATH [PATH ...]   (files or folders)

Prints aggregates only (counts, dates, minutes, loads). Never prints GPS.
Raw archive files must stay out of the public repo.
"""

import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from acwr import config  # noqa: E402
from acwr.archive import load_archive, summarize  # noqa: E402
from acwr.calc import daily_series, hr_exertion  # noqa: E402
from acwr.dedupe import deduplicate  # noqa: E402


def iter_files(args):
    for a in args:
        p = Path(a)
        if p.is_dir():
            yield from sorted(x for x in p.rglob("*") if x.is_file())
        else:
            yield p


def main(argv):
    res = load_archive(iter_files(argv))
    print("== summary"); print(json.dumps(summarize(res), indent=1))
    for name, err in res.errors:
        print("error", name, err)

    with_hr = [a for a in res.activities if a.has_hr]
    print("\n== activities in scope with HR (counted inside the device timer; see SPEC)")
    print("local_start       source sport      timer  counted  diff  hr%   exertion")
    for a in sorted(with_hr, key=lambda a: a.start):
        m = a.band_minutes()
        timer = a.timer_s / 60 if a.timer_s else float("nan")
        print(f"{a.start.astimezone(__import__('zoneinfo').ZoneInfo(config.TIMEZONE)):%Y-%m-%d %H:%M}  "
              f"{a.source:6} {str(a.sport)[:10]:10} {timer:6.1f} {sum(m):7.1f} {sum(m)-timer:5.1f} "
              f"{a.hr_fraction*100:4.0f} {hr_exertion(m):9.1f}")

    kept, decisions = deduplicate(a.to_activity() for a in with_hr)
    print(f"\n== dedupe: {len(with_hr)} in, {len(kept)} kept")
    by = {a.id: a for a in with_hr}
    for d in decisions:
        print(f"  {by[d.kept_id].local_day()} kept {d.kept_source} dropped {list(d.dropped_sources)} overlap {list(d.overlap_pcts)}%")

    rows = daily_series([(by[k.id].start, by[k.id].band_minutes()) for k in kept])
    print(f"\n== daily series: {len(rows)} days {rows[0].date}..{rows[-1].date}, "
          f"{sum(r.hr_exertion > 0 for r in rows)} training days, total load {sum(r.hr_exertion for r in rows):.0f}")
    return res, rows


if __name__ == "__main__":
    main(sys.argv[1:])
