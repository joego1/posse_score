"""Pytest fixtures for the Posse Score live-sync test suite.

The application Python sources live under app/src/main/python (the source of
truth for this repo).  We put that directory on sys.path so tests can import
posse_scoring_db, tablet_sync, collector, audit_rules, web_server, etc.
"""
import os
import sys
import importlib

import pytest

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PY_DIR = os.path.join(REPO_ROOT, "app", "src", "main", "python")
if PY_DIR not in sys.path:
    sys.path.insert(0, PY_DIR)


@pytest.fixture
def db(tmp_path):
    """A fresh, initialized database in a temp dir."""
    import posse_scoring_db
    importlib.reload(posse_scoring_db)
    d = posse_scoring_db.PosseScoringDB(str(tmp_path / "posse_scoring.db"))
    d.init_database()
    d.ensure_schema_updates()
    yield d
    d.close()


@pytest.fixture
def seeded_db(db):
    """DB with one match (6 stages), two shooters on posse 1, one stage scored.

    Returns (db, ctx-dict) where ctx has match_id, stage_id, shooter ids/aliases.
    """
    match_id = db.create_match("Test Match", "2026-01-01", "Test Range", 6)
    for n in range(1, 7):
        db.add_stage(match_id, n, f"Stage {n}", 24)

    a = db.add_shooter("DUSTY", "Dusty Rhodes", "12345", "Wrangler")
    b = db.add_shooter("SLIM", "Slim Jim", "54321", "Duelist")
    db.add_shooter_to_match(match_id, a, posse_number=1, shooting_order=1)
    db.add_shooter_to_match(match_id, b, posse_number=1, shooting_order=2)

    stages = db.get_match_stages(match_id)
    stage_id = stages[0]["stage_id"]
    return db, {
        "match_id": match_id,
        "stage_id": stage_id,
        "stage_number": 1,
        "shooter_a_id": a,
        "shooter_b_id": b,
        "alias_a": "DUSTY",
        "alias_b": "SLIM",
    }
