"""Tests for scoring_rules.py - the SASS scoring and ranking rules.

See docs/SCORING.md for the specification these tests enforce.
"""
import pytest

import scoring_rules as sr


# ---------------------------------------------------------------
# Stage total
# ---------------------------------------------------------------

def test_stage_total_clean_run_is_raw_time():
    assert sr.stageTotal(25.5) == 25.5


def test_stage_total_adds_misses_and_procedurals():
    # 20.5 + 1 miss (5) + 2 procedural (20) = 45.5
    assert sr.stageTotal(20.5, misses=1, penalties=2) == 45.5


def test_stage_total_deducts_bonus():
    # 30.0 + 1 miss (5) - bonus 2 = 33.0
    assert sr.stageTotal(30.0, misses=1, bonus=2) == 33.0


def test_stage_total_none_and_zero_inputs():
    assert sr.stageTotal(15.0, misses=None, penalties=None, bonus=None) == 15.0
    assert sr.stageTotal(0, misses=2) == 10.0


def test_dq_stage_total_is_five_per_shot_plus_thirty():
    assert sr.dqStageTotal(24) == 150.0
    assert sr.dqStageTotal(10) == 80.0
    assert sr.dqStageTotal(5) == 55.0


def test_sdq_and_dnf_use_fixed_dq_total():
    # raw time, misses, penalties and bonus are ignored for DQ stages
    assert sr.stageTotal(12.3, misses=4, penalties=3, bonus=5, isSdq=True) == 150.0
    assert sr.stageTotal(12.3, misses=4, penalties=3, bonus=5, isDnf=True) == 150.0
    assert sr.stageTotal(12.3, isSdq=True, numShots=10) == 80.0


def test_sdq_takes_precedence_even_with_zero_raw_time():
    assert sr.stageTotal(0, isSdq=True) == 150.0


# ---------------------------------------------------------------
# Penalty points
# ---------------------------------------------------------------

def test_penalty_points():
    assert sr.penaltyPoints(0, 0) == 0
    assert sr.penaltyPoints(2, 1) == 20
    assert sr.penaltyPoints(None, None) == 0


# ---------------------------------------------------------------
# Match total / MDQ
# ---------------------------------------------------------------

def test_match_total_sums_stages():
    assert sr.matchTotal([25.5, 30.0, 41.25]) == 96.75


def test_match_total_missing_stage_adds_nothing():
    # A shooter missing one of three stages is only timed on scored stages
    assert sr.matchTotal([25.5, None, 30.0]) == 55.5
    assert sr.matchTotal([]) == 0.0


def test_mdq_match_total_sorts_last():
    assert sr.mdqMatchTotal() == 999.0


# ---------------------------------------------------------------
# Clean match
# ---------------------------------------------------------------

def test_clean_match():
    assert sr.cleanMatch(0, 0) is True
    assert sr.cleanMatch(None, None) is True
    assert sr.cleanMatch(1, 0) is False
    assert sr.cleanMatch(0, 1) is False
    assert sr.cleanMatch(0, 0, hasDqOrDnf=True) is False


# ---------------------------------------------------------------
# Ordering and ranking
# ---------------------------------------------------------------

def _row(alias, total, posse=1, order=1, category=None):
    return {
        'alias': alias,
        'match_total_time': total,
        'posse_number': posse,
        'shooting_order': order,
        'category': category,
    }


def test_order_overall_lowest_time_first():
    rows = [_row('C', 40.0), _row('A', 25.0), _row('B', 30.0)]
    assert [r['alias'] for r in sr.orderOverall(rows)] == ['A', 'B', 'C']


def test_order_overall_ties_break_by_posse_then_shooting_order():
    rows = [
        _row('POSSE2', 30.0, posse=2, order=1),
        _row('POSSE1_2', 30.0, posse=1, order=2),
        _row('POSSE1_1', 30.0, posse=1, order=1),
    ]
    assert [r['alias'] for r in sr.orderOverall(rows)] == [
        'POSSE1_1', 'POSSE1_2', 'POSSE2']


def test_order_overall_mdq_is_last():
    rows = [_row('DQ', 999.0), _row('FAST', 20.0), _row('SLOW', 100.0)]
    assert [r['alias'] for r in sr.orderOverall(rows)] == ['FAST', 'SLOW', 'DQ']


def test_order_overall_does_not_mutate_input():
    rows = [_row('B', 30.0), _row('A', 20.0)]
    ordered = sr.orderOverall(rows)
    assert ordered is not rows
    assert rows[0]['alias'] == 'B'


def test_order_stage_results_lowest_total_first():
    rows = [{'alias': 'A', 'stage_total': 40.0},
            {'alias': 'B', 'stage_total': 25.0},
            {'alias': 'C', 'stage_total': 30.0}]
    assert [r['alias'] for r in sr.orderStageResults(rows)] == ['B', 'C', 'A']


def test_category_key_defaults_unassigned():
    assert sr.categoryKey('Wrangler') == 'Wrangler'
    assert sr.categoryKey(None) == 'Unassigned'
    assert sr.categoryKey('') == 'Unassigned'


def test_group_by_category_sorted_and_preserves_order():
    rows = [
        _row('A', 20.0, category='Duelist'),
        _row('B', 25.0, category='Wrangler'),
        _row('C', 15.0, category='Duelist'),
        _row('D', 30.0, category=None),
    ]
    grouped = sr.groupByCategory(rows)
    assert [name for name, _ in grouped] == ['Duelist', 'Unassigned', 'Wrangler']
    duelist = dict(grouped)['Duelist']
    assert [r['alias'] for r in duelist] == ['A', 'C']


# ---------------------------------------------------------------
# Integration with PosseScoringDB
# ---------------------------------------------------------------

def _setup_match(db):
    match_id = db.create_match('Rules Match', '2026-01-01', 'Range', 3)
    for n in (1, 2, 3):
        db.add_stage(match_id, n, f'Stage {n}', 24)
    a = db.add_shooter('FAST', 'Fast Shooter', '1', 'Wrangler')
    b = db.add_shooter('SLOW', 'Slow Shooter', '2', 'Duelist')
    db.add_shooter_to_match(match_id, a, posse_number=1, shooting_order=1)
    db.add_shooter_to_match(match_id, b, posse_number=1, shooting_order=2)
    stages = db.get_match_stages(match_id)
    return match_id, stages, a, b


def test_db_score_stage_uses_scoring_rules(db):
    match_id, stages, a, b = _setup_match(db)
    st = stages[0]
    db.score_stage(match_id, a, st['stage_id'], 20.5, misses=1, penalties=2, bonus=2)
    score = db.get_shooter_stage_score(match_id, a, st['stage_id'])
    # 20.5 + 5 + 20 - 2 = 43.5
    assert score['stage_total'] == pytest.approx(43.5)

    db.score_stage(match_id, b, st['stage_id'], 0, is_sdq=True)
    sdq = db.get_shooter_stage_score(match_id, b, st['stage_id'])
    assert sdq['stage_total'] == 150.0  # 24 shots * 5 + 30


def test_db_match_totals_sum_stage_totals(db):
    match_id, stages, a, b = _setup_match(db)
    db.score_stage(match_id, a, stages[0]['stage_id'], 20.0)
    db.score_stage(match_id, a, stages[1]['stage_id'], 25.0, misses=1)
    db.score_stage(match_id, a, stages[2]['stage_id'], 30.0, is_dnf=True)
    results = {r['shooter_id']: r for r in db.get_match_results(match_id)}
    # 20 + 30 + (24*5+30=150) = 200
    assert results[a]['match_total_time'] == pytest.approx(200.0)
    assert results[a]['match_total_misses'] == 1


def test_db_get_match_results_orders_by_total(db):
    match_id, stages, a, b = _setup_match(db)
    db.score_stage(match_id, b, stages[0]['stage_id'], 25.0)
    db.score_stage(match_id, a, stages[0]['stage_id'], 30.0)
    results = db.get_match_results(match_id)
    assert [r['alias'] for r in results] == ['SLOW', 'FAST']


def test_db_get_match_results_tiebreak_roster_order(db):
    match_id, stages, a, b = _setup_match(db)
    # Same total for both; FAST has lower shooting order so ranks first
    db.score_stage(match_id, b, stages[0]['stage_id'], 25.0)
    db.score_stage(match_id, a, stages[0]['stage_id'], 25.0)
    results = db.get_match_results(match_id)
    assert [r['alias'] for r in results] == ['FAST', 'SLOW']


def test_db_mdq_total_and_ordering(db):
    match_id, stages, a, b = _setup_match(db)
    db.score_stage(match_id, a, stages[0]['stage_id'], 20.0)
    db.score_stage(match_id, b, stages[0]['stage_id'], 40.0)
    db.set_shooter_mdq(match_id, b, 2, reason='Safety violation', changed_by='MD')
    results = db.get_match_results(match_id)
    by_alias = {r['alias']: r for r in results}
    assert by_alias['SLOW']['match_total_time'] == 999.0
    assert by_alias['FAST']['match_total_time'] == pytest.approx(20.0)
    assert [r['alias'] for r in results] == ['FAST', 'SLOW']


def test_db_update_stage_num_shots_recomputes_dq_totals(db):
    match_id, stages, a, b = _setup_match(db)
    st = stages[0]
    db.score_stage(match_id, a, st['stage_id'], 0, is_sdq=True)
    assert db.get_shooter_stage_score(match_id, a, st['stage_id'])['stage_total'] == 150.0
    db.update_stage(match_id, 1, num_shots=10)
    assert db.get_shooter_stage_score(
        match_id, a, st['stage_id'])['stage_total'] == 80.0  # 10*5 + 30
