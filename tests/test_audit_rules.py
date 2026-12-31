"""Phase 3: pure audit rules."""
import audit_rules


class Ctx:
    def __init__(self, existing=None, roster=None, stages=None, recent=None):
        self._e = existing
        self._r = roster if roster is not None else set()
        self._s = stages if stages is not None else {1, 2}
        self._rec = recent if recent is not None else []

    def find_existing_score(self, a, s):
        return self._e

    def roster_aliases(self):
        return self._r

    def stage_numbers(self):
        return self._s

    def recent_events_by_alias_stage(self, a, s):
        return self._rec

    def max_plausible_time(self):
        return audit_rules.PLAUSIBLE_MAX_TIME


def test_clean_score_no_flags():
    ev = {'event_id': 'd1:1', 'device_id': 'd1', 'type': 'score',
          'shooter_alias': 'A', 'stage_number': 1,
          'raw_time': 30, 'misses': 0, 'penalties': 0}
    assert audit_rules.evaluate(ev, Ctx(roster={'A'})) == []


def test_duplicate_from_other_device_flags():
    ev = {'event_id': 'd2:1', 'device_id': 'd2', 'type': 'score',
          'shooter_alias': 'A', 'stage_number': 1,
          'raw_time': 30, 'misses': 0, 'penalties': 0}
    ctx = Ctx(existing={'source_device_id': 'd1', 'raw_time': 40, 'misses': 0,
                        'penalties': 0, 'stage_total': 40}, roster={'A'})
    flags = audit_rules.evaluate(ev, ctx)
    assert any(f['rule'] == 'duplicate_score' for f in flags)


def test_same_device_rescore_no_dup_flag():
    ev = {'event_id': 'd1:2', 'device_id': 'd1', 'type': 'score',
          'shooter_alias': 'A', 'stage_number': 1,
          'raw_time': 30, 'misses': 0, 'penalties': 0}
    ctx = Ctx(existing={'source_device_id': 'd1', 'raw_time': 40, 'misses': 0,
                        'penalties': 0, 'stage_total': 40}, roster={'A'})
    assert not any(f['rule'] == 'duplicate_score' for f in audit_rules.evaluate(ev, ctx))


def test_identical_values_other_device_no_flag():
    ev = {'event_id': 'd2:1', 'device_id': 'd2', 'type': 'score',
          'shooter_alias': 'A', 'stage_number': 1,
          'raw_time': 40, 'misses': 0, 'penalties': 0}
    ctx = Ctx(existing={'source_device_id': 'd1', 'raw_time': 40, 'misses': 0,
                        'penalties': 0, 'stage_total': 40}, roster={'A'})
    assert not any(f['rule'] == 'duplicate_score' for f in audit_rules.evaluate(ev, ctx))


def test_unknown_shooter_and_stage():
    ev = {'event_id': 'd1:1', 'device_id': 'd1', 'type': 'score',
          'shooter_alias': 'GHOST', 'stage_number': 9,
          'raw_time': 30, 'misses': 0, 'penalties': 0}
    rules = {f['rule'] for f in audit_rules.evaluate(ev, Ctx(roster={'A'}, stages={1, 2}))}
    assert 'unknown_shooter' in rules
    assert 'unknown_stage' in rules


def test_zero_and_implausible_time():
    base = {'type': 'score', 'shooter_alias': 'A', 'stage_number': 1,
            'misses': 0, 'penalties': 0}
    zero = dict(base, device_id='d1', raw_time=0)
    assert any(f['rule'] == 'zero_time' for f in audit_rules.evaluate(zero, Ctx(roster={'A'})))
    big = dict(base, device_id='d1', raw_time=9999)
    assert any(f['rule'] == 'implausible_time' for f in audit_rules.evaluate(big, Ctx(roster={'A'})))


def test_sdq_skips_time_rules():
    ev = {'event_id': 'd1:1', 'device_id': 'd1', 'type': 'score', 'shooter_alias': 'A',
          'stage_number': 1, 'raw_time': 0, 'misses': 0, 'penalties': 0, 'is_sdq': True}
    rules = {f['rule'] for f in audit_rules.evaluate(ev, Ctx(roster={'A'}))}
    assert 'zero_time' not in rules and 'implausible_time' not in rules


def test_long_total_time_flagged_for_review():
    base = {'event_id': 'd1:1', 'device_id': 'd1', 'type': 'score',
            'shooter_alias': 'A', 'stage_number': 1}
    slow = dict(base, raw_time=90, misses=1, penalties=1)   # total 105
    flags = audit_rules.evaluate(slow, Ctx(roster={'A'}))
    assert any(f['rule'] == 'long_time' and f['severity'] == 'warn'
               for f in flags)
    ok = dict(base, raw_time=90, misses=1, penalties=0)     # total 95
    assert not any(f['rule'] == 'long_time'
                   for f in audit_rules.evaluate(ok, Ctx(roster={'A'})))
    dq = dict(slow, is_sdq=True, raw_time=0)
    assert not any(f['rule'] == 'long_time'
                   for f in audit_rules.evaluate(dq, Ctx(roster={'A'})))


def test_penalty_and_miss_sanity():
    ev = {'event_id': 'd1:1', 'device_id': 'd1', 'type': 'score', 'shooter_alias': 'A',
          'stage_number': 1, 'raw_time': 30, 'misses': 25, 'penalties': 5}
    rules = {f['rule'] for f in audit_rules.evaluate(ev, Ctx(roster={'A'}))}
    assert 'penalty_sanity' in rules and 'miss_sanity' in rules


def test_rapid_rescore_info():
    ev = {'event_id': 'd1:9', 'device_id': 'd1', 'type': 'score', 'shooter_alias': 'A',
          'stage_number': 1, 'raw_time': 30, 'misses': 0, 'penalties': 0}
    ctx = Ctx(roster={'A'}, recent=[1, 2, 3])
    assert any(f['rule'] == 'rapid_rescore' for f in audit_rules.evaluate(ev, ctx))


def test_walkon_skipped():
    assert audit_rules.evaluate({'type': 'walkon', 'shooter_alias': 'X'}, Ctx()) == []
