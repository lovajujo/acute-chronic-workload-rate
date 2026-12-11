"""Tunable constants. Change here, nowhere else."""

from datetime import date

HR_MAX = 195  # bpm, estimated

# (lower %, upper %, weight) as integer percents of HR_MAX, so bpm edges are
# exact (pct*hr_max/100). Bands are left-closed: lower <= hr < upper.
BANDS = (
    (25, 45, 1.0),
    (45, 55, 1.0),
    (55, 65, 1.2),
    (65, 75, 1.5),
    (75, 85, 2.2),
    (85, 95, 4.5),
    (95, 105, 9.0),
)

# --- Gaps, pauses and HR coverage -------------------------------------------
# Real pauses come from the device timer where the file has it (FIT timer
# start/stop events, TCX laps): time outside a running timer is not counted.
# Inside a running timer, the HR of a sample is carried forward to the next
# sample if the gap is at most CARRY_FORWARD_S[source]; a longer gap (or a
# sample without HR) is missing data. Garmin "smart recording" logs every
# 1-25 s while moving, hence 60 s. Polar records every second, so a gap over
# 10 s there is real data loss and is flagged.
CARRY_FORWARD_S = {"garmin": 60, "polar": 10}

# Fallback for files without timer information (GPX, FIT without timer events)
# and for sources not listed above: gaps longer than this are pauses (outside
# the timer); shorter gaps are carried forward.
MAX_GAP_S = 30

# A session whose HR covers less than this share of its timer time is excluded.
# A day containing an excluded session is an excluded day: load missing (not 0),
# no EWMA update that day, no ACWR shown. No imputation, no scaling up.
EXCLUDE_COVERAGE = 0.80

TIMEZONE = "Europe/Budapest"

# Only activities whose LOCAL (Europe/Budapest) start day is on/after this are used.
START_DATE = date(2025, 1, 1)

ACUTE_N = 7
CHRONIC_N = 28
WARMUP_DAYS = CHRONIC_N

# Deduplication: two activities are the same session if their time ranges
# overlap by more than this fraction of the shorter one, OR their start
# times are within DEDUPE_START_TOL_S of each other.
DEDUPE_MIN_OVERLAP = 0.5
DEDUPE_START_TOL_S = 300

# Higher wins. "unknown" can still be kept, but loses to any known source.
SOURCE_PRIORITY = {"polar": 3, "garmin": 2, "strava": 1, "unknown": 0}

# --- Strava API (DEPRECATED: needs a paid subscription; kept, not used) ---
# Each run re-fetches and recomputes this many most recent days (late syncs,
# late duplicates). Backfill runs in chunks of CHUNK_DAYS; each finished chunk
# is saved, so a run stopped by the rate limit resumes where it ended.
REFRESH_DAYS = 7
CHUNK_DAYS = 31
# Activities this close to a chunk edge are fetched too, so duplicates that
# straddle local midnight are still seen together.
FETCH_PAD_HOURS = 6
# Stay this many requests below Strava's limits. When the 15-minute window is
# full, wait for the next window (at most MAX_TOTAL_SLEEP_S per run); when the
# daily limit is reached, stop and let the next run resume.
RATE_MARGIN = 5
MAX_TOTAL_SLEEP_S = 4 * 3600

DAILY_CSV = "data/daily_load.csv"
DEDUPE_LOG = "data/dedupe_log.csv"
EXCLUDED_CSV = "data/excluded_sessions.csv"
