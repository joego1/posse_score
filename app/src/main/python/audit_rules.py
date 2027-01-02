"""Pure audit rules for the master collector.

``evaluate(event, ctx)`` returns a list of flag dicts (no I/O, no DB).  ``ctx``
supplies the read-only lookups the rules need:

    find_existing_score(alias, stage) -> dict | None
    roster_aliases() -> set[str]
    stage_numbers() -> set[int]
    recent_events_by_alias_stage(alias, stage) -> list
    max_plausible_time() -> float

Keeping this pure makes the rules trivially unit-testable and lets the
collector assemble ctx from the master DB.
"""

import scoring_rules

PLAUSIBLE_MAX_TIME = 300.0
LONG_TIME_REVIEW = 99.0


def evaluate(ev, ctx):
    """Evaluate all rules for one event; returns a list of flag dicts."""
    flags = []
    if ev.get('type') in ('walkon', 'mdq'):
        return flags
    alias = ev.get('shooter_alias')
    stage = ev.get('stage_number')

    # R1: shooter not on master roster (walk-on) -> warn
    if alias and alias not in ctx.roster_aliases():
        flags.append(_f('unknown_shooter', 'warn', ev,
                        "'%s' is not on the master roster (walk-on?)." % alias))

    # R2: stage not part of the match -> error
    if stage is not None and stage not in ctx.stage_numbers():
        flags.append(_f('unknown_stage', 'error', ev,
                        "Stage %s is not in this match." % stage))

    # R3: duplicate / conflicting score from another device -> error
    existing = ctx.find_existing_score(alias, stage) if alias and stage else None
    if existing and existing.get('source_device_id') != ev.get('device_id'):
        if not _same_values(existing, ev):
            flags.append(_f('duplicate_score', 'error', ev,
                            "%s stage %s already scored by another device "
                            "(existing total %.2f). Review."
                            % (alias, stage, existing.get('stage_total') or 0.0)))

    # R4: implausible time
    if not ev.get('is_sdq') and not ev.get('is_dnf'):
        rt = ev.get('raw_time')
        if rt is None or rt == 0:
            flags.append(_f('zero_time', 'warn', ev,
                            "%s stage %s: time 0 with no SDQ/DNF." % (alias, stage)))
        elif rt < 0 or rt > ctx.max_plausible_time():
            flags.append(_f('implausible_time', 'error', ev,
                            "%s stage %s: time %s out of range." % (alias, stage, rt)))
        elif rt is not None and rt > 0:
            total = scoring_rules.stageTotal(
                rt, ev.get('misses') or 0, ev.get('penalties') or 0,
                ev.get('bonus') or 0)
            if total > LONG_TIME_REVIEW:
                flags.append(_f('long_time', 'warn', ev,
                                "%s stage %s: total %.2f s over %g s — review."
                                % (alias, stage, total, LONG_TIME_REVIEW)))

    # R5: penalties/misses sanity
    if (ev.get('penalties') or 0) > 3:
        flags.append(_f('penalty_sanity', 'warn', ev,
                        "%s stage %s: %s penalties." % (alias, stage, ev.get('penalties'))))
    if (ev.get('misses') or 0) > 20:
        flags.append(_f('miss_sanity', 'warn', ev,
                        "%s stage %s: %s misses." % (alias, stage, ev.get('misses'))))

    # R6: out-of-order rapid re-score (same alias+stage within window)
    recent = ctx.recent_events_by_alias_stage(alias, stage)
    if len(recent) >= 3:
        flags.append(_f('rapid_rescore', 'info', ev,
                        "%s stage %s re-scored %d times." % (alias, stage, len(recent))))
    return flags


def _f(rule, severity, ev, message):
    return {'rule': rule, 'severity': severity,
            'event_id': ev.get('event_id'), 'device_id': ev.get('device_id'),
            'shooter_alias': ev.get('shooter_alias'), 'stage_number': ev.get('stage_number'),
            'message': message}


def _same_values(existing, ev):
    return (abs((existing.get('raw_time') or 0) - (ev.get('raw_time') or 0)) < 0.001
            and (existing.get('misses') or 0) == (ev.get('misses') or 0)
            and (existing.get('penalties') or 0) == (ev.get('penalties') or 0))
