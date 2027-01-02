# Validation Against Known Results

This document records how Posse Score's scoring output was validated against
an independently hand-computed match, and how match directors can repeat the
check on their own data.

## Method

1. A synthetic but rule-complete match (`tests/fixtures/golden_match.csv`) was
   authored with known inputs. It exercises:
   - the normal formula: raw + 5*misses + 10*procedurals - bonus
   - a clean shooter (DUSTY: no misses, no penalties, no DQ)
   - a bonus deduction (CACTUS stage 2: 23.00 + 1 miss - 2 bonus = 26.00)
   - an SDQ (SHARPS stage 2) and a DNF (DROVER stage 3), each on a 24-shot
     stage: 24*5 + 30 = 150.00 seconds
   - a late entry / walk-on missing one stage (WALKON has no stage 1 score;
     the missing stage contributes 0)
   - a tie at 85.00 between CACTUS and BUCK, broken by roster order
   - two categories (Wrangler, Duelist)
2. Expected overall standings, category standings, stage rankings, and clean
   shooters were calculated by hand (below) and saved to
   `tests/fixtures/golden_results.txt`.
3. `tests/test_golden_results.py` imports the CSV through the real application
   import path (`PosseScoringDB.import_practiscore_csv`), then compares the
   rendered standings byte-for-byte against the expected file.

Note on stage shot count: imported stages use the schema/application default
of 24 shots per stage, so the fixture's SDQ and DNF stages score
24*5 + 30 = 150 s. SDQ and DNF are encoded in the fixture's raw-time column as
``150.00`` and ``999.00``, which the importer recognizes as DQ markers.

## Hand calculation

Stage totals:

| Shooter | Category | S1 | S2 | S3 | Match total | M | P |
|---|---|---|---|---|---|---|---|
| DUSTY | Wrangler | 20.00 | 22.50 | 19.25 | 61.75 | 0 | 0 |
| SLIM | Duelist | 21.00+5 = 26.00 | 20.00+10 = 30.00 | 18.00 | 74.00 | 1 | 1 |
| CACTUS | Wrangler | 25.00+10 = 35.00 | 23.00+5-2 = 26.00 | 24.00 | 85.00 | 3 | 0 |
| MAGGIE | Duelist | 22.00 | 21.50+5 = 26.50 | 20.00+10 = 30.00 | 78.50 | 1 | 1 |
| BUCK | Wrangler | 31.00+5 = 36.00 | 19.00+10 = 29.00 | 20.00 | 85.00 | 1 | 1 |
| WALKON | Wrangler | (not shot) | 45.00+5 = 50.00 | 40.00 | 90.00 | 1 | 0 |
| JOSIE | Duelist | 26.00+15 = 41.00 | 24.00+20 = 44.00 | 22.00 | 107.00 | 3 | 2 |
| SHARPS | Duelist | 23.00 | SDQ = 150.00 | 21.00 | 194.00 | 0 | 0 |
| DROVER | Wrangler | 27.00+10 = 37.00 | 27.00 | DNF = 150.00 | 214.00 | 0 | 1 |

Overall order (total ascending; CACTUS before BUCK on the 85.00 tie because
CACTUS has the lower shooting order):

1. DUSTY 61.75
2. SLIM 74.00
3. MAGGIE 78.50
4. CACTUS 85.00
5. BUCK 85.00
6. WALKON 90.00
7. JOSIE 107.00
8. SHARPS 194.00
9. DROVER 214.00

Categories:

- Duelist: SLIM 74.00, MAGGIE 78.50, JOSIE 107.00, SHARPS 194.00
- Wrangler: DUSTY 61.75, CACTUS 85.00, BUCK 85.00, WALKON 90.00, DROVER 214.00

Stage rankings:

- Stage 1: DUSTY 20.00, MAGGIE 22.00, SHARPS 23.00, SLIM 26.00, CACTUS 35.00,
  BUCK 36.00, DROVER 37.00, JOSIE 41.00 (WALKON not scored)
- Stage 2: DUSTY 22.50, CACTUS 26.00, MAGGIE 26.50, DROVER 27.00, BUCK 29.00,
  SLIM 30.00, JOSIE 44.00, WALKON 50.00, SHARPS 150.00
- Stage 3: SLIM 18.00, DUSTY 19.25, BUCK 20.00, SHARPS 21.00, JOSIE 22.00,
  CACTUS 24.00, MAGGIE 30.00, WALKON 40.00, DROVER 150.00

Clean shooters: DUSTY only (SHARPS and DROVER have zero misses/penalties but
are excluded because of their SDQ/DNF).

## Provenance

The fixture is synthetic (invented aliases and times) and was authored
specifically for this repository to be rule-complete and reproducible. It is
not a copy of a sanctioned match result sheet. The hand calculation is the
independent reference; the implementation is checked against it.

## Running the validation

```bash
.venv/bin/pip install -r requirements-dev.txt
.venv/bin/pytest tests/test_golden_results.py -v
```

Expected: 3 passed.

The lower-level rule tests are in `tests/test_scoring_rules.py` (see the
coverage map in docs/SCORING.md). Together these cover every formula term and
ranking rule documented in docs/SCORING.md.

## Validating your own match

1. Score or import your match as usual.
2. Export results (CLI `export`, or the web Export button / `audit_logs/` CSV).
3. Recalculate a sample of shooters by hand using docs/SCORING.md:
   `raw + 5*misses + 10*penalties - bonus`, SDQ/DNF = `shots*5 + 30`,
   total = sum of scored stages.
4. Compare against the overall, category, and stage standings screens.
5. If a discrepancy appears, open an issue with the exported CSV (remove
   shooter personal information first) so it can be added as a regression
   fixture.
