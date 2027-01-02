# Scoring and Ranking Rules

This document describes how Posse Score computes stage totals, match totals,
and standings. It is written to be reviewed independently of the code against
SASS Cowboy Action Shooting scoring rules. The implementation lives in
`app/src/main/python/scoring_rules.py` (pure functions, no database access),
and the tests that enforce this document are in `tests/test_scoring_rules.py`.

## 1. Stage total

For a normally scored stage:

    stage_total = raw_time + (misses * 5) + (penalties * 10) - bonus

| Component | Value |
|---|---|
| Raw time | shooter's time in seconds, as entered |
| Miss | 5 seconds each |
| Procedural penalty | 10 seconds each |
| Bonus | time bonus in seconds, subtracted from the total (default 0) |

A positive bonus entry lowers the shooter's stage time (a 2-second bonus on a
30.0s run with one miss scores 30.0 + 5 - 2 = 33.0). It is never added to the
penalties; the `- bonus` term is the bonus deduction.

Implemented by: `scoring_rules.stageTotal` (constants `MISS_PENALTY_SECONDS`,
`PROCEDURAL_PENALTY_SECONDS`).

### Stage Disqualification (SDQ) and Did Not Finish (DNF)

An SDQ or DNF stage is assigned a fixed total instead of the formula above:

    dq_stage_total = (num_shots * 5) + 30

`num_shots` is the stage's shot count (default 24), so a 24-shot stage scores
150 seconds. Raw time, misses, penalties and bonus are ignored. If a stage's
`num_shots` is later edited, existing SDQ/DNF score totals for that stage are
recomputed with the new value.

Implemented by: `scoring_rules.dqStageTotal`, `scoring_rules.stageTotal`
with `isSdq=True` or `isDnf=True`. `PosseScoringDB.update_stage` recomputes
existing DQ totals when `num_shots` changes.

### Match Disqualification (MDQ)

An MDQ is recorded on the shooter's match record (`match_shooters.is_mdq`):
all of the shooter's stage scores are deleted, one placeholder score is stored
for the MDQ stage (shown as `MDQ` in results), and the shooter's match total is
set to **999** seconds so they sort after all scored shooters. Misses and
penalty totals are reset to zero.

Implemented by: `PosseScoringDB.set_shooter_mdq`,
`scoring_rules.mdqMatchTotal`.

## 2. Match total

    match_total_time = SUM(stage_total) over the shooter's scored stages

Misses and procedural counts are summed the same way into
`match_total_misses` and `match_total_penalties` for display. These totals are
maintained automatically by SQLite triggers on `stage_scores` insert/update.

**Missing stage scores:** a shooter with no score on a stage simply has no row
for that stage, so that stage contributes 0 to the match total. A walk-on or
late entry can therefore post a time on only the stages they shot. (Match
directors who require all stages should verify the roster before finalizing.)

Implemented by: `scoring_rules.matchTotal`, schema triggers
`update_match_totals_insert` / `update_match_totals_update` in
`posse_scoring_schema.sql`.

## 3. Overall standings

Shooters are ordered by:

1. Lowest `match_total_time` first
2. Ties break by `posse_number` (ascending)
3. Then by `shooting_order` (ascending) -- roster order within the posse

MDQ shooters (total 999) appear at the bottom. If no stage has been scored,
the results list preserves roster order (`posse_number`, `shooting_order`).

Implemented by: `PosseScoringDB.get_match_results` (SQL `ORDER BY
match_total_time, posse_number, shooting_order`) and
`scoring_rules.overallSortKey` / `scoring_rules.orderOverall`.

Placement numbers shown on result screens are sequential 1..N in this order
(the same rank is not shared by tied shooters).

## 4. Stage standings

Stage results are ordered by `stage_total` ascending across all shooters
(or within a stage), and each stage ranks shooters sequentially in that order.

Implemented by: `PosseScoringDB.get_stage_results`,
`scoring_rules.orderStageResults`.

## 5. Categories

Category standings group the overall-ordered results by the shooter's
`category` field. Group names are listed alphabetically; within each group the
overall order (total time, roster tiebreak) is preserved. Shooters without a
category appear under `Unassigned`.

Implemented by: `scoring_rules.categoryKey` / `scoring_rules.groupByCategory`
and the `results ... category` / web results views.

## 6. Clean match

A shooter is listed as a clean shooter when:

- `match_total_misses == 0`, and
- `match_total_penalties == 0`, and
- the shooter has no SDQ, DNF, or MDQ anywhere in the match.

Bonus time alone does not disqualify a clean match listing.

Implemented by: `scoring_rules.cleanMatch` and
`PosseScoringDB.shooter_has_dq_or_dnf`.

## 7. Audit flags (collector, informational)

The master collector's `audit_rules.py` flags events for review; flags never
change scores automatically. Its `long_time` check uses the same
`scoring_rules.stageTotal` formula. Rules: `duplicate_score`,
`unknown_shooter`, `unknown_stage`, `implausible_time`, `long_time`,
`recent_edit`, `zero_time`, penalty/miss sanity checks.

## 8. Test coverage map

| Rule | Tests (`tests/test_scoring_rules.py`) |
|---|---|
| Formula, misses, penalties, bonus | `test_stage_total_*` |
| SDQ/DNF fixed total, num_shots edit | `test_dq_stage_total_*`, `test_sdq_*`, `test_db_update_stage_num_shots_*` |
| Match total and missing stages | `test_match_total_*`, `test_db_match_totals_*` |
| MDQ 999 and last place | `test_mdq_match_total_*`, `test_db_mdq_*` |
| Overall ordering and tiebreaks | `test_order_overall_*`, `test_db_get_match_results_*` |
| Stage ordering | `test_order_stage_results_*` |
| Categories | `test_category_key_*`, `test_group_by_category_*` |
| Clean match | `test_clean_match` |
| Penalty points display | `test_penalty_points` |

Golden end-to-end match validation against hand-computed standings is covered
in `docs/VALIDATION.md` (Phase 3).
