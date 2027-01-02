"""Pure scoring and ranking rules for Posse Score.

No database access, no Flask, no file I/O -- mirrors audit_rules.py so the
SASS scoring rules can be read and tested independently of the application.

See docs/SCORING.md for the human-readable specification.
"""

# SASS-style penalty values (seconds)
MISS_PENALTY_SECONDS = 5
PROCEDURAL_PENALTY_SECONDS = 10
DQ_PENALTY_SECONDS = 30
DEFAULT_NUM_SHOTS = 24

# MDQ shooters are placed after all scored shooters
MDQ_TOTAL = 999


def stageTotal(rawTime, misses=0, penalties=0, bonus=0, isSdq=False, isDnf=False,
               numShots=DEFAULT_NUM_SHOTS):
    """Compute a stage_total in seconds.

    SDQ and DNF use the fixed stage penalty: 5s per required shot + 30s.
    Otherwise: raw time + 5s per miss + 10s per procedural - bonus.
    """
    if isSdq or isDnf:
        return dqStageTotal(numShots)
    return float(rawTime) + (misses or 0) * MISS_PENALTY_SECONDS \
        + (penalties or 0) * PROCEDURAL_PENALTY_SECONDS - (bonus or 0)


def dqStageTotal(numShots=DEFAULT_NUM_SHOTS):
    """Stage total for an SDQ or DNF: 5 seconds per stage shot plus 30."""
    return float((numShots or DEFAULT_NUM_SHOTS) * MISS_PENALTY_SECONDS
                 + DQ_PENALTY_SECONDS)


def matchTotal(stageTotals):
    """Sum stage totals. Missing stages (None) do not add time."""
    total = 0.0
    for value in stageTotals:
        if value is not None:
            total += value
    return total


def mdqMatchTotal():
    """Match total assigned to an MDQ shooter so they sort last."""
    return float(MDQ_TOTAL)


def penaltyPoints(misses, penalties):
    """Total penalty seconds from misses and procedurals (excludes bonus)."""
    return (misses or 0) * MISS_PENALTY_SECONDS + (penalties or 0) * PROCEDURAL_PENALTY_SECONDS


def cleanMatch(misses, penalties, hasDqOrDnf=False):
    """True when a shooter has no misses, no penalties, and no DQ/DNF."""
    return (misses or 0) == 0 and (penalties or 0) == 0 and not hasDqOrDnf


def overallSortKey(row):
    """Sort key for overall standings.

    Lowest total time first. Ties break by posse number then shooting order
    (roster order), matching how results are displayed and printed.
    """
    return (
        row.get('match_total_time') if row.get('match_total_time') is not None else 0,
        row.get('posse_number') if row.get('posse_number') is not None else 0,
        row.get('shooting_order') if row.get('shooting_order') is not None else 0,
    )


def orderOverall(rows):
    """Return a new list of result rows in overall standings order."""
    return sorted(rows, key=overallSortKey)


def orderStageResults(rows):
    """Return stage results sorted by stage_total (lowest first), stable."""
    return sorted(rows, key=lambda r: r.get('stage_total') if r.get('stage_total') is not None else 0)


def categoryKey(category):
    """Normalize a shooter category for grouping."""
    return category if category else 'Unassigned'


def groupByCategory(rows):
    """Group results rows by category, preserving overall order inside each group.

    Returns a list of (categoryName, [rows]) sorted alphabetically by name.
    """
    groups = {}
    for row in rows:
        key = categoryKey(row.get('category'))
        groups.setdefault(key, []).append(row)
    return [(name, groups[name]) for name in sorted(groups.keys())]
