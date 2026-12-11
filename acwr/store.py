"""data/daily_load.csv: the public state file (aggregates only, no GPS)."""

from __future__ import annotations

import csv
from datetime import date
from pathlib import Path
from typing import Sequence

from .calc import N_BANDS, DailyRow

BAND_COLS = [f"band{i}_min" for i in range(1, N_BANDS + 1)]
FIELDS = ["date", *BAND_COLS, "hr_exertion", "ewma7", "ewma28", "acwr", "warmup", "excluded"]


def read_daily(path: str | Path) -> dict[date, list[float]]:
    """Band minutes per day from an existing CSV ({} if the file is absent).
    Excluded days (missing load) are left out."""
    path = Path(path)
    if not path.exists():
        return {}
    out: dict[date, list[float]] = {}
    with path.open(newline="") as f:
        for r in csv.DictReader(f):
            if r.get("excluded") == "1" or r[BAND_COLS[0]] == "":
                continue
            out[date.fromisoformat(r["date"])] = [float(r[c]) for c in BAND_COLS]
    return out


def _fmt(x: float | None, nd: int) -> str:
    return "" if x is None else f"{round(x, nd):.{nd}f}"


def write_daily(path: str | Path, rows: Sequence[DailyRow]) -> None:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    with tmp.open("w", newline="") as f:
        w = csv.writer(f)
        w.writerow(FIELDS)
        for r in rows:
            w.writerow([r.date.isoformat(), *[_fmt(m, 2) for m in r.band_minutes],
                        _fmt(r.hr_exertion, 2), _fmt(r.ewma7, 2), _fmt(r.ewma28, 2),
                        _fmt(r.acwr, 3), int(r.warmup), int(r.excluded)])
    tmp.replace(path)  # atomic: a crash never leaves a half-written CSV
