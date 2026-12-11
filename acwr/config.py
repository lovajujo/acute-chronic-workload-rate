"""Tunable constants. Change here, nowhere else."""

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

# Stream intervals longer than this (seconds) are treated as pauses and dropped.
MAX_GAP_S = 10

TIMEZONE = "Europe/Budapest"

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
