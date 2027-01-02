"""Golden-match validation: import a known match and compare every standing
to the hand-computed expected output in tests/fixtures/golden_results.txt.

Covers: scoring formula, misses/procedurals/bonus, SDQ, DNF, MDQ-free overall
ordering, roster tiebreak, categories, stage rankings, missing stage (walk-on),
and clean-match detection.

See docs/VALIDATION.md for the hand calculation.
"""
import os

import pytest

import scoring_rules as sr

FIXTURES = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'fixtures')
MATCH_CSV = os.path.join(FIXTURES, 'golden_match.csv')
EXPECTED_TXT = os.path.join(FIXTURES, 'golden_results.txt')


@pytest.fixture
def golden_db(db):
    """Import the golden CSV into a fresh DB.

    Imported stages use the default stage shot count (24), so SDQ/DNF score
    24*5 + 30 = 150 s as defined in docs/SCORING.md.
    """
    match_id = db.import_practiscore_csv(MATCH_CSV, match_name='Golden Match',
                                         match_date='2026-01-01')
    return db, match_id


def render_results(db, match_id):
    """Render canonical standings text from the database."""
    lines = []

    results = db.get_match_results(match_id)
    lines.append('OVERALL')
    for rank, r in enumerate(results, 1):
        lines.append('%d %s %.2f M%d P%d %s' % (
            rank, r['alias'], r['match_total_time'],
            r['match_total_misses'], r['match_total_penalties'],
            sr.categoryKey(r.get('category'))))

    lines.append('CATEGORIES')
    for cat_name, cat_rows in sr.groupByCategory(results):
        lines.append(cat_name)
        for rank, r in enumerate(cat_rows, 1):
            lines.append('%d %s %.2f M%d P%d' % (
                rank, r['alias'], r['match_total_time'],
                r['match_total_misses'], r['match_total_penalties']))

    lines.append('STAGES')
    for stage in db.get_match_stages(match_id):
        lines.append('Stage %d' % stage['stage_number'])
        stage_rows = db.get_stage_results(match_id, stage['stage_number'])
        for rank, r in enumerate(stage_rows, 1):
            lines.append('%d %s %.2f' % (rank, r['alias'], r['stage_total']))

    lines.append('CLEAN')
    for r in results:
        if sr.cleanMatch(r['match_total_misses'], r['match_total_penalties'],
                         db.shooter_has_dq_or_dnf(match_id, r['shooter_id'])):
            lines.append(r['alias'])

    return '\n'.join(lines) + '\n'


def test_golden_match_standings_match_expected(golden_db):
    db, match_id = golden_db
    actual = render_results(db, match_id)
    with open(EXPECTED_TXT, encoding='utf-8') as f:
        expected = f.read()
    assert actual == expected


def test_golden_match_special_cases(golden_db):
    db, match_id = golden_db
    results = {r['alias']: r for r in db.get_match_results(match_id)}

    # SDQ stage 2 + DNF stage 3 each score 24*5 + 30 = 150 s
    sharps_stages = {
        r['stage_number']: db.get_shooter_stage_score(
            match_id, results['SHARPS']['shooter_id'], r['stage_id'])
        for r in db.get_match_stages(match_id)
    }
    assert sharps_stages[2]['is_sdq']
    assert sharps_stages[2]['stage_total'] == pytest.approx(150.0)
    assert sharps_stages[2]['notes'] is None

    drover_stages = {
        r['stage_number']: db.get_shooter_stage_score(
            match_id, results['DROVER']['shooter_id'], r['stage_id'])
        for r in db.get_match_stages(match_id)
    }
    assert drover_stages[3]['is_dnf']
    assert drover_stages[3]['stage_total'] == pytest.approx(150.0)

    # Walk-on has no stage-1 score; missing stage contributes 0
    walkon_stages = {
        r['stage_number']: db.get_shooter_stage_score(
            match_id, results['WALKON']['shooter_id'], r['stage_id'])
        for r in db.get_match_stages(match_id)
    }
    assert walkon_stages[1] is None
    assert results['WALKON']['match_total_time'] == pytest.approx(90.0)

    # CACTUS and BUCK tie at 85.00; CACTUS posted first in roster order
    assert results['CACTUS']['match_total_time'] == pytest.approx(85.0)
    assert results['BUCK']['match_total_time'] == pytest.approx(85.0)
    ordered = [r['alias'] for r in db.get_match_results(match_id)]
    assert ordered.index('CACTUS') < ordered.index('BUCK')


def test_golden_match_only_dusty_is_clean(golden_db):
    db, match_id = golden_db
    clean = []
    for r in db.get_match_results(match_id):
        if sr.cleanMatch(r['match_total_misses'], r['match_total_penalties'],
                         db.shooter_has_dq_or_dnf(match_id, r['shooter_id'])):
            clean.append(r['alias'])
    assert clean == ['DUSTY']
