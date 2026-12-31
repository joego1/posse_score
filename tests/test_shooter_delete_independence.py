"""Removing a shooter from a match, deleting a shooter, and deleting a shadow
registry entry must be independent operations."""

import builtins

import pytest


def _roster_aliases(db, match_id):
    return [r["alias"].upper() for r in db.get_posse_roster(match_id, posse_number=None)]


def test_remove_shooter_from_match_keeps_shooter_and_shadow(seeded_db):
    db, ctx = seeded_db
    match_id = ctx["match_id"]
    shooter_id = ctx["shooter_a_id"]

    db.score_stage(match_id, shooter_id, ctx["stage_id"], raw_time=25.0)
    assert db.get_shadow_shooter_by_alias("DUSTY") is not None

    removed = db.remove_shooter_from_match(match_id, shooter_id)

    assert removed == 1
    assert "DUSTY" not in _roster_aliases(db, match_id)
    assert db.get_shooter(shooter_id) is not None
    assert db.get_shooter_by_alias("DUSTY") is not None
    assert db.get_shadow_shooter_by_alias("DUSTY") is not None
    assert db.get_shooter_stage_score(match_id, shooter_id, ctx["stage_id"]) is None


def test_remove_shooter_from_match_only_affects_one_match(db, seeded_db):
    db, ctx = seeded_db
    match_id = ctx["match_id"]
    shooter_id = ctx["shooter_a_id"]

    other_match_id = db.create_match("Other Match", "2026-02-01", "Range", 1)
    other_stage_id = db.add_stage(other_match_id, 1, "S1", 24)
    db.add_shooter_to_match(other_match_id, shooter_id)
    db.score_stage(other_match_id, shooter_id, other_stage_id, raw_time=30.0)
    db.score_stage(match_id, shooter_id, ctx["stage_id"], raw_time=25.0)

    db.remove_shooter_from_match(match_id, shooter_id)

    assert db.get_shooter_stage_score(match_id, shooter_id, ctx["stage_id"]) is None
    assert db.get_shooter_stage_score(other_match_id, shooter_id, other_stage_id) is not None
    assert "DUSTY" in _roster_aliases(db, other_match_id)


def test_delete_shooter_keeps_shadow_registry_entry(seeded_db):
    db, ctx = seeded_db
    shooter_id = ctx["shooter_a_id"]
    assert db.get_shadow_shooter_by_alias("DUSTY") is not None

    db.delete_shooter(shooter_id)

    assert db.get_shooter(shooter_id) is None
    assert db.get_shadow_shooter_by_alias("DUSTY") is not None


def test_delete_shadow_shooter_is_independent(seeded_db):
    db, ctx = seeded_db
    shooter_id = ctx["shooter_a_id"]
    db.score_stage(ctx["match_id"], shooter_id, ctx["stage_id"], raw_time=25.0)

    db.delete_shadow_shooter("DUSTY")

    assert db.get_shadow_shooter_by_alias("DUSTY") is None
    assert db.get_shooter(shooter_id) is not None
    assert "DUSTY" in _roster_aliases(db, ctx["match_id"])
    assert db.get_shooter_stage_score(ctx["match_id"], shooter_id, ctx["stage_id"]) is not None


def test_cli_delete_shooter_only_affects_current_match(seeded_db, monkeypatch):
    import posse_scoring_cmd

    db, ctx = seeded_db
    match_id = ctx["match_id"]
    shooter_id = ctx["shooter_a_id"]
    other_match_id = db.create_match("Other Match", "2026-02-01", "Range", 1)
    other_stage_id = db.add_stage(other_match_id, 1, "S1", 24)
    db.add_shooter_to_match(other_match_id, shooter_id)
    db.score_stage(other_match_id, shooter_id, other_stage_id, raw_time=30.0)
    db.score_stage(match_id, shooter_id, ctx["stage_id"], raw_time=25.0)

    shell = posse_scoring_cmd.PosseScoringShell(db=db)
    shell.current_match_id = match_id

    monkeypatch.setattr(builtins, "input", lambda *a, **k: "yes")
    shell.do_delete_shooter("DUSTY")

    assert "DUSTY" not in _roster_aliases(db, match_id)
    assert db.get_shooter_stage_score(match_id, shooter_id, ctx["stage_id"]) is None
    assert db.get_shooter(shooter_id) is not None
    assert db.get_shadow_shooter_by_alias("DUSTY") is not None
    assert "DUSTY" in _roster_aliases(db, other_match_id)
    assert db.get_shooter_stage_score(other_match_id, shooter_id, other_stage_id) is not None


def test_cli_remove_shooter_preserves_shadow(seeded_db, monkeypatch):
    import posse_scoring_cmd

    db, ctx = seeded_db
    db.score_stage(ctx["match_id"], ctx["shooter_a_id"], ctx["stage_id"], raw_time=25.0)
    shell = posse_scoring_cmd.PosseScoringShell(db=db)
    shell.current_match_id = ctx["match_id"]

    monkeypatch.setattr(builtins, "input", lambda *a, **k: "y")
    shell.do_remove_shooter("DUSTY")

    assert "DUSTY" not in _roster_aliases(db, ctx["match_id"])
    assert db.get_shooter(ctx["shooter_a_id"]) is not None
    assert db.get_shadow_shooter_by_alias("DUSTY") is not None


def test_cli_shadow_delete_preserves_match_shooter(seeded_db, monkeypatch):
    import posse_scoring_cmd

    db, ctx = seeded_db
    shell = posse_scoring_cmd.PosseScoringShell(db=db)

    monkeypatch.setattr(builtins, "input", lambda *a, **k: "y")
    shell.do_shadow_delete("DUSTY")

    assert db.get_shadow_shooter_by_alias("DUSTY") is None
    assert "DUSTY" in _roster_aliases(db, ctx["match_id"])
    assert db.get_shooter(ctx["shooter_a_id"]) is not None
