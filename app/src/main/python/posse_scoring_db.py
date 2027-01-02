#!/usr/bin/env python3
"""
Posse Match Scoring Database Module
SQLite-based scoring system for cowboy action matches
Compatible with desktop and Android
"""

import sqlite3
import csv
import json
import functools
import time
from datetime import datetime
from typing import Optional, List, Dict, Tuple
import os
import sys
import hashlib
import scoring_rules


# ----------------------------------------------------------------------
# Auth-lite match PIN + seed sanitization (shared by web + CLI)
# ----------------------------------------------------------------------
# Settings a slave must NOT inherit from the master's database when it loads
# a seed.  `match_pin` is deliberately NOT stripped: it travels with the
# seed so slave entry devices gate on the same PIN.
SEED_STRIP_KEYS = ('live_sync_mode', 'master_url', 'device_id', 'device_name')


def isValidMatchPin(value):
    """True when value is a 4-digit match PIN string."""
    return isinstance(value, str) and len(value) == 4 and value.isdigit()


def sanitizeSeedConnection(seed_conn):
    """Strip master-owned identity/sync settings from a seed copy.

    Shared by the web seed exporter and the CLI `seed` command so both
    produce identical seeds: device_role becomes slave, master identity and
    live-sync wiring are removed, while match_pin + roster/stages are kept.
    """
    seed_conn.execute(
        "INSERT OR REPLACE INTO database_metadata (key, value) VALUES ('device_role', 'slave')")
    for key in SEED_STRIP_KEYS:
        seed_conn.execute("DELETE FROM database_metadata WHERE key = ?", (key,))


def retryOnLocked(func):
    """Decorator: retry a DB write method on SQLite 'database is locked'.

    Rolls back the open transaction between attempts and backs off briefly
    (50ms, 150ms, 400ms) so concurrent posses do not fail scoring.
    """
    @functools.wraps(func)
    def wrapper(self, *args, **kwargs):
        last = None
        for delay in (0, 0.05, 0.15, 0.4):
            if delay:
                time.sleep(delay)
            try:
                return func(self, *args, **kwargs)
            except sqlite3.OperationalError as exc:
                msg = str(exc).lower()
                if 'locked' not in msg and 'busy' not in msg:
                    raise
                last = exc
                try:
                    self.conn.rollback()
                except Exception:
                    pass
        raise last
    return wrapper

def get_resource_path(filename):
    """Get path to resource file, works for dev and Nuitka onefile"""
    # Check if running as Nuitka onefile (extracted to temp dir)
    if hasattr(sys, '_MEIPASS'):
        # PyInstaller
        return os.path.join(sys._MEIPASS, filename)
    
    # Nuitka onefile extracts to same dir as __file__
    base_path = os.path.dirname(os.path.abspath(__file__))
    resource_path = os.path.join(base_path, filename)
    if os.path.exists(resource_path):
        return resource_path
    
    # Fallback: current directory
    if os.path.exists(filename):
        return filename
    
    return None

class PosseScoringDB:
    """Database interface for Posse match scoring"""
    
    def __init__(self, db_path='posse_scoring.db'):
        """Initialize database connection"""
        self.db_path = db_path
        self.conn = None
        self.connect()
        
    def connect(self):
        """Connect to database, enable foreign keys and concurrency PRAGMAs.

        WAL allows concurrent readers alongside a writer; busy_timeout waits
        up to 5s on a locked database instead of failing immediately.
        """
        self.conn = sqlite3.connect(self.db_path, timeout=15)
        self.conn.row_factory = sqlite3.Row  # Return rows as dictionaries
        self.conn.execute('PRAGMA foreign_keys = ON')
        self.conn.execute('PRAGMA busy_timeout = 5000')
        self.conn.execute('PRAGMA journal_mode = WAL')
        self.conn.execute('PRAGMA synchronous = NORMAL')
        self.conn.execute('PRAGMA temp_store = MEMORY')
        self.ensure_schema_updates()
        
    def ensure_schema_updates(self):
        """Ensure database schema is up to date"""
        # Check if matches table exists
        cursor = self.conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND name='matches'"
        )
        if not cursor.fetchone():
            # Table doesn't exist yet. Attempt auto-initialization if schema exists.
            # This prevents "no such table" errors for users who skip --init
            self.init_database()
            # Fall through to migration checks below so tables/columns NOT in
            # the schema file (e.g. score_audit_log) still get created.

        # Check for new matches columns
        cursor = self.conn.execute("PRAGMA table_info(matches)")
        columns = [row['name'] for row in cursor.fetchall()]
        
        if 'match_director' not in columns:
            print("Adding match_director column...")
            self.conn.execute("ALTER TABLE matches ADD COLUMN match_director TEXT")
            
        if 'contact_email' not in columns:
            print("Adding contact_email column...")
            self.conn.execute("ALTER TABLE matches ADD COLUMN contact_email TEXT")
            
        if 'contact_phone' not in columns:
            print("Adding contact_phone column...")
            self.conn.execute("ALTER TABLE matches ADD COLUMN contact_phone TEXT")
            
        # Check for edit_count in stage_scores
        cursor = self.conn.execute("PRAGMA table_info(stage_scores)")
        score_cols = [row['name'] for row in cursor.fetchall()]
        if 'edit_count' not in score_cols:
            print("Adding edit_count column to stage_scores...")
            self.conn.execute("ALTER TABLE stage_scores ADD COLUMN edit_count INTEGER DEFAULT 0")

        # Check for email column in shooters
        cursor = self.conn.execute("PRAGMA table_info(shooters)")
        shooter_cols = [row['name'] for row in cursor.fetchall()]
        if 'email' not in shooter_cols:
            print("Adding email column to shooters...")
            self.conn.execute("ALTER TABLE shooters ADD COLUMN email TEXT")

        self.conn.commit()

        # Check for database_metadata table
        cursor = self.conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND name='database_metadata'"
        )
        if not cursor.fetchone():
            self.conn.execute("""
                CREATE TABLE database_metadata (
                    key TEXT PRIMARY KEY,
                    value TEXT
                )
            """)

        # Check for score_audit_log table
        cursor = self.conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND name='score_audit_log'"
        )
        if not cursor.fetchone():
            print("Creating score_audit_log table...")
            self.conn.execute("""
                CREATE TABLE score_audit_log (
                    log_id INTEGER PRIMARY KEY AUTOINCREMENT,
                    score_id INTEGER NOT NULL,
                    previous_values TEXT,
                    new_values TEXT,
                    changed_by TEXT,
                    changed_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                    FOREIGN KEY (score_id) REFERENCES stage_scores(score_id) ON DELETE CASCADE
                )
            """)
            self.conn.execute("CREATE INDEX idx_audit_score ON score_audit_log(score_id)")

        # Additive migration: attribution columns on score_audit_log
        cursor = self.conn.execute("PRAGMA table_info(score_audit_log)")
        audit_cols = {row['name'] for row in cursor.fetchall()}
        for col_name, col_type in (('action', 'TEXT'), ('source', 'TEXT'),
                                   ('source_ip', 'TEXT'), ('device_id', 'TEXT')):
            if col_name not in audit_cols:
                self.conn.execute(
                    "ALTER TABLE score_audit_log ADD COLUMN %s %s" % (col_name, col_type))

        # Check for score_entry_log table (collector before/after score log)
        cursor = self.conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND name='score_entry_log'"
        )
        if not cursor.fetchone():
            print("Creating score_entry_log table...")
            self.conn.execute("""
                CREATE TABLE score_entry_log (
                    log_id            INTEGER PRIMARY KEY AUTOINCREMENT,
                    event_id          TEXT,
                    device_id         TEXT,
                    device_name       TEXT,
                    shooter_alias     TEXT,
                    stage_number      INTEGER,
                    before_time       REAL,
                    before_misses     INTEGER,
                    before_penalties  INTEGER,
                    before_bonus      INTEGER,
                    before_sdq        INTEGER DEFAULT 0,
                    before_dnf        INTEGER DEFAULT 0,
                    after_time        REAL,
                    after_misses      INTEGER,
                    after_penalties   INTEGER,
                    after_bonus       INTEGER,
                    after_sdq         INTEGER DEFAULT 0,
                    after_dnf         INTEGER DEFAULT 0,
                    created_at        TIMESTAMP DEFAULT CURRENT_TIMESTAMP
                )
            """)
            self.conn.execute(
                "CREATE INDEX idx_score_entry_log_created ON score_entry_log(created_at)")

        # Check for shadow_shooters table (persistent shooter registry)
        cursor = self.conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND name='shadow_shooters'"
        )
        if not cursor.fetchone():
            print("Creating shadow_shooters table...")
            self.conn.execute("""
                CREATE TABLE shadow_shooters (
                    shadow_id INTEGER PRIMARY KEY AUTOINCREMENT,
                    alias TEXT NOT NULL UNIQUE,
                    full_name TEXT,
                    sass_number TEXT,
                    category TEXT,
                    email TEXT,
                    last_match_date TEXT,
                    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                    updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
                )
            """)
            self.conn.execute("CREATE INDEX idx_shadow_shooters_alias ON shadow_shooters(alias COLLATE NOCASE)")

        # Check for is_mdq column in match_shooters
        cursor = self.conn.execute("PRAGMA table_info(match_shooters)")
        match_shooter_cols = [row['name'] for row in cursor.fetchall()]
        if 'is_mdq' not in match_shooter_cols:
            print("Adding is_mdq column to match_shooters...")
            self.conn.execute("ALTER TABLE match_shooters ADD COLUMN is_mdq BOOLEAN DEFAULT 0")
        if 'mdq_stage' not in match_shooter_cols:
            print("Adding mdq_stage column to match_shooters...")
            self.conn.execute("ALTER TABLE match_shooters ADD COLUMN mdq_stage INTEGER")
        if 'mdq_reason' not in match_shooter_cols:
            print("Adding mdq_reason column to match_shooters...")
            self.conn.execute("ALTER TABLE match_shooters ADD COLUMN mdq_reason TEXT")
        if 'mdq_by' not in match_shooter_cols:
            print("Adding mdq_by column to match_shooters...")
            self.conn.execute("ALTER TABLE match_shooters ADD COLUMN mdq_by TEXT")

        # source_device_id on stage_scores: which device last wrote this score.
        if 'source_device_id' not in score_cols:
            print("Adding source_device_id column to stage_scores...")
            self.conn.execute("ALTER TABLE stage_scores ADD COLUMN source_device_id TEXT")

        self.conn.commit()

        # ------------------------------------------------------------------
        # Live-sync tables (Phase 1). Created here so existing databases get
        # them on upgrade, matching the definitions in posse_scoring_schema.sql.
        # ------------------------------------------------------------------
        self.conn.execute("""
            CREATE TABLE IF NOT EXISTS sync_outbox (
                outbox_id    INTEGER PRIMARY KEY AUTOINCREMENT,
                event_id     TEXT NOT NULL UNIQUE,
                event_type   TEXT NOT NULL,
                payload      TEXT NOT NULL,
                created_at   TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                attempts     INTEGER DEFAULT 0,
                last_error   TEXT,
                delivered_at TIMESTAMP
            )
        """)
        self.conn.execute("CREATE INDEX IF NOT EXISTS idx_sync_outbox_undelivered "
                          "ON sync_outbox(delivered_at) WHERE delivered_at IS NULL")
        self.conn.execute("""
            CREATE TABLE IF NOT EXISTS sync_devices (
                device_id    TEXT PRIMARY KEY,
                device_name  TEXT,
                posse        INTEGER,
                first_seen   TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                last_seen    TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                last_ping_at TIMESTAMP,
                last_ping_ms INTEGER,
                ip_addr      TEXT
            )
        """)
        self.conn.execute("""
            CREATE TABLE IF NOT EXISTS incoming_events (
                event_id      TEXT PRIMARY KEY,
                device_id     TEXT,
                device_name   TEXT,
                event_type    TEXT,
                shooter_alias TEXT,
                stage_number  INTEGER,
                payload       TEXT,
                received_at   TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            )
        """)
        self.conn.execute("CREATE INDEX IF NOT EXISTS idx_incoming_alias_stage "
                          "ON incoming_events(shooter_alias, stage_number)")
        self.conn.execute("""
            CREATE TABLE IF NOT EXISTS audit_flags (
                flag_id       INTEGER PRIMARY KEY AUTOINCREMENT,
                rule          TEXT NOT NULL,
                severity      TEXT NOT NULL DEFAULT 'warn',
                device_id     TEXT,
                device_name   TEXT,
                shooter_alias TEXT,
                stage_number  INTEGER,
                event_id      TEXT,
                message       TEXT,
                detail        TEXT,
                created_at    TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                resolved_at   TIMESTAMP,
                resolution    TEXT
            )
        """)
        self.conn.execute("CREATE INDEX IF NOT EXISTS idx_audit_flags_open "
                          "ON audit_flags(resolved_at) WHERE resolved_at IS NULL")

        self.conn.commit()
        
    def close(self):
        """Close database connection"""
        if self.conn:
            self.conn.close()
            
    def init_database(self, schema_file='posse_scoring_schema.sql'):
        """Initialize database from schema file"""
        # Find schema file (handles Nuitka bundled files)
        schema_path = get_resource_path(schema_file)
        
        if schema_path and os.path.exists(schema_path):
            try:
                with open(schema_path, 'r') as f:
                    self.conn.executescript(f.read())
                self.conn.commit()
                print(f"Database initialized from {schema_path}")
            except sqlite3.OperationalError as e:
                if "already exists" in str(e):
                    print("Database already initialized.")
                else:
                    print(f"Error initializing database: {e}")
        else:
            print(f"Schema file {schema_file} not found")
            print("Please ensure posse_scoring_schema.sql is in the same directory.")
            
    # =========================================
    # SETTINGS (key-value in database_metadata)
    # =========================================

    def getSetting(self, key):
        """Get a setting value from database_metadata"""
        cursor = self.conn.execute(
            "SELECT value FROM database_metadata WHERE key = ?", (key,)
        )
        row = cursor.fetchone()
        return row['value'] if row else None

    def setSetting(self, key, value):
        """Set a setting value in database_metadata"""
        self.conn.execute(
            "INSERT OR REPLACE INTO database_metadata (key, value) VALUES (?, ?)",
            (key, value)
        )
        self.conn.commit()

    # =========================================
    # MATCH OPERATIONS
    # =========================================
    
    def create_match(self, match_name: str, match_date: str, 
                     location: str = None, num_stages: int = 6) -> int:
        """Create a new match and return match_id"""
        cursor = self.conn.execute(
            """INSERT INTO matches (match_name, match_date, location, num_stages)
               VALUES (?, ?, ?, ?)""",
            (match_name, match_date, location, num_stages)
        )
        self.conn.commit()
        return cursor.lastrowid
        
    def get_match(self, match_id: int) -> Optional[Dict]:
        """Get match by ID"""
        cursor = self.conn.execute(
            "SELECT * FROM matches WHERE match_id = ?",
            (match_id,)
        )
        row = cursor.fetchone()
        return dict(row) if row else None

    def get_match_by_name(self, match_name: str) -> Optional[Dict]:
        """Get match by name (returns most recent if duplicates)"""
        cursor = self.conn.execute(
            "SELECT * FROM matches WHERE match_name = ? COLLATE NOCASE ORDER BY match_date DESC",
            (match_name,)
        )
        row = cursor.fetchone()
        return dict(row) if row else None
        
    def list_matches(self) -> List[Dict]:
        """List all matches"""
        cursor = self.conn.execute(
            "SELECT * FROM matches ORDER BY match_date DESC, match_name"
        )
        return [dict(row) for row in cursor.fetchall()]

    def delete_match(self, match_id: int):
        """Delete a match and all associated data"""
        self.conn.execute("DELETE FROM matches WHERE match_id = ?", (match_id,))
        self.conn.commit()
    
    def clone_match(self, source_match_id: int, new_name: str) -> int:
        """Clone a match with new name, copying stages and roster (no scores)"""
        source = self.get_match(source_match_id)
        if not source:
            raise ValueError(f"Source match {source_match_id} not found")
        
        # Create new match with same settings
        new_match_id = self.create_match(
            new_name,
            source['match_date'],
            source.get('location'),
            source['num_stages']
        )
        
        # Update additional fields
        self.conn.execute(
            """UPDATE matches SET 
               match_director = ?, contact_email = ?, contact_phone = ?
               WHERE match_id = ?""",
            (source.get('match_director'), source.get('contact_email'), 
             source.get('contact_phone'), new_match_id)
        )
        
        # Clone stages
        source_stages = self.get_match_stages(source_match_id)
        for stage in source_stages:
            self.add_stage(new_match_id, stage['stage_number'], 
                          stage['stage_name'], stage.get('num_shots', 24))
        
        # Clone shooter roster (without scores)
        roster = self.get_posse_roster(source_match_id, posse_number=None)
        for r in roster:
            self.add_shooter_to_match(
                new_match_id, r['shooter_id'],
                r['posse_number'], r['shooting_order']
            )
        
        self.conn.commit()
        return new_match_id
        
    # =========================================
    # SHOOTER OPERATIONS
    # =========================================
    
    def add_shooter(self, alias: str, full_name: str = None, 
                    sass_number: str = None, category: str = None,
                    email: str = None) -> int:
        """Add a shooter (or get existing)"""
        # Normalize alias
        alias_normalized = alias.upper().strip()
        
        # Check if shooter exists by alias
        cursor = self.conn.execute(
            "SELECT shooter_id FROM shooters WHERE alias = ? COLLATE NOCASE",
            (alias_normalized,)
        )
        existing = cursor.fetchone()
        
        if existing:
            return existing['shooter_id']
        
        # Generate hash-based ID from alias
        alias_lower = alias.lower().strip()
        hash_object = hashlib.md5(alias_lower.encode())
        shooter_id = int.from_bytes(hash_object.digest()[:7], byteorder='big')
        
        # Check if this hash ID already exists (collision with different alias)
        cursor = self.conn.execute(
            "SELECT alias FROM shooters WHERE shooter_id = ?",
            (shooter_id,)
        )
        id_collision = cursor.fetchone()
        
        if id_collision:
            # Hash collision - use a modified hash
            hash_object = hashlib.md5((alias_lower + "_salt").encode())
            shooter_id = int.from_bytes(hash_object.digest()[:7], byteorder='big')
        
        # Create new shooter
        try:
            self.conn.execute(
                """INSERT INTO shooters (shooter_id, alias, full_name, sass_number, category, email)
                   VALUES (?, ?, ?, ?, ?, ?)""",
                (shooter_id, alias_normalized, full_name, sass_number, category, email)
            )
            self.conn.commit()
            return shooter_id
        except sqlite3.IntegrityError as e:
            # One more check - maybe alias was added between our check and insert
            cursor = self.conn.execute(
                "SELECT shooter_id FROM shooters WHERE alias = ? COLLATE NOCASE",
                (alias_normalized,)
            )
            existing = cursor.fetchone()
            if existing:
                return existing['shooter_id']
            # Otherwise re-raise
            print(f"Warning: Constraint error for {alias}: {e}")
            raise

    def get_shooter(self, shooter_id: int) -> Optional[Dict]:
        """Get shooter by ID"""
        cursor = self.conn.execute(
            "SELECT * FROM shooters WHERE shooter_id = ?",
            (shooter_id,)
        )
        row = cursor.fetchone()
        return dict(row) if row else None
        
    def update_shooter(self, shooter_id: int, alias: str = None, 
                      full_name: str = None, sass_number: str = None, 
                      category: str = None, email: str = None):
        """Update shooter details"""
        updates = []
        params = []
        
        if alias is not None:
            updates.append("alias = ?")
            params.append(alias.upper())
        if full_name is not None:
            updates.append("full_name = ?")
            params.append(full_name)
        if sass_number is not None:
            updates.append("sass_number = ?")
            params.append(sass_number)
        if category is not None:
            updates.append("category = ?")
            params.append(category)
        if email is not None:
            updates.append("email = ?")
            params.append(email)
            
        if not updates:
            return
            
        params.append(shooter_id)
        query = f"UPDATE shooters SET {', '.join(updates)} WHERE shooter_id = ?"
        
        self.conn.execute(query, params)
        self.conn.commit()

    def delete_shooter(self, shooter_id: int):
        """Delete a shooter and all their scores from ALL matches.

        Does NOT touch shadow_shooters (the persistent registry): use
        delete_shadow_shooter() to remove the registry entry independently.
        """
        self.conn.execute(
            "DELETE FROM stage_scores WHERE shooter_id = ?", (shooter_id,))
        self.conn.execute(
            "DELETE FROM match_shooters WHERE shooter_id = ?", (shooter_id,))
        self.conn.execute("DELETE FROM shooters WHERE shooter_id = ?", (shooter_id,))
        self.conn.commit()

    def remove_shooter_from_match(self, match_id: int, shooter_id: int):
        """Remove a shooter from ONE match (roster row + that match's scores).

        The global shooters row and the shadow_shooters registry entry are
        left intact.  Removing from the registry is a separate operation
        (delete_shadow_shooter).
        """
        self.conn.execute(
            "DELETE FROM stage_scores WHERE match_id = ? AND shooter_id = ?",
            (match_id, shooter_id))
        cursor = self.conn.execute(
            "DELETE FROM match_shooters WHERE match_id = ? AND shooter_id = ?",
            (match_id, shooter_id))
        self.conn.commit()
        return cursor.rowcount

    def get_shooter_by_alias(self, alias: str) -> Optional[Dict]:
        """Get shooter by alias"""
        cursor = self.conn.execute(
            "SELECT * FROM shooters WHERE alias = ? COLLATE NOCASE",
            (alias.upper(),)
        )
        row = cursor.fetchone()
        return dict(row) if row else None
    
    def set_shooter_mdq(self, match_id: int, shooter_id: int, stage_number: int, 
                        reason: str = None, changed_by: str = None):
        """Set MDQ (Match Disqualification) for a shooter - clears all scores except MDQ stage"""
        # Set MDQ flag with reason and changed_by stored in database
        # Use 999 for total so MDQ shooters sort to bottom of results
        self.conn.execute(
            """UPDATE match_shooters 
               SET is_mdq = 1, mdq_stage = ?, mdq_reason = ?, mdq_by = ?,
                   match_total_time = ?, match_total_misses = 0, match_total_penalties = 0
               WHERE match_id = ? AND shooter_id = ?""",
            (stage_number, reason, changed_by, scoring_rules.mdqMatchTotal(),
             match_id, shooter_id)
        )
        
        # Delete all stage scores for this shooter in this match
        self.conn.execute(
            """DELETE FROM stage_scores 
               WHERE match_id = ? AND shooter_id = ?""",
            (match_id, shooter_id)
        )
        
        # Get stage_id for the MDQ stage
        cursor = self.conn.execute(
            "SELECT stage_id FROM stages WHERE match_id = ? AND stage_number = ?",
            (match_id, stage_number)
        )
        stage_row = cursor.fetchone()
        
        if stage_row:
            # Insert a score record for the MDQ stage to show "MDQ" in results
            # Stage total is 999 for MDQ
            self.conn.execute(
                """INSERT INTO stage_scores 
                   (match_id, shooter_id, stage_id, raw_time, misses, penalties, 
                    bonus, is_sdq, is_dnf, stage_total, notes)
                   VALUES (?, ?, ?, 999, 0, 0, 0, 1, 0, 999, ?)""",
                (match_id, shooter_id, stage_row['stage_id'], 
                 f"MDQ: {reason or 'Not specified'}")
            )
        
        self.conn.commit()
    
    def is_shooter_mdq(self, match_id: int, shooter_id: int) -> Optional[Dict]:
        """Check if shooter has MDQ status. Returns dict with is_mdq and mdq_stage or None"""
        cursor = self.conn.execute(
            """SELECT is_mdq, mdq_stage FROM match_shooters 
               WHERE match_id = ? AND shooter_id = ?""",
            (match_id, shooter_id)
        )
        row = cursor.fetchone()
        if row and row['is_mdq']:
            return {'is_mdq': True, 'mdq_stage': row['mdq_stage']}
        return None
    
    def get_match_dq_info(self, match_id: int) -> Dict:
        """Get all MDQ, SDQ and DNF info for a match"""
        result = {'mdq': [], 'sdq': [], 'dnf': []}
        
        # Get MDQ info from match_shooters
        cursor = self.conn.execute(
            """SELECT s.alias, ms.mdq_stage, ms.mdq_reason, ms.mdq_by
               FROM match_shooters ms
               JOIN shooters s ON ms.shooter_id = s.shooter_id
               WHERE ms.match_id = ? AND ms.is_mdq = 1""",
            (match_id,)
        )
        for row in cursor.fetchall():
            result['mdq'].append({
                'alias': row['alias'],
                'stage': row['mdq_stage'],
                'reason': row['mdq_reason'],
                'by': row['mdq_by']
            })
        
        # Get SDQ info from stage_scores (is_sdq=1 but not MDQ)
        cursor = self.conn.execute(
            """SELECT s.alias, st.stage_number, ss.notes
               FROM stage_scores ss
               JOIN shooters s ON ss.shooter_id = s.shooter_id
               JOIN stages st ON ss.stage_id = st.stage_id
               JOIN match_shooters ms ON ss.match_id = ms.match_id AND ss.shooter_id = ms.shooter_id
               WHERE ss.match_id = ? AND ss.is_sdq = 1 
               AND (ms.is_mdq = 0 OR ms.is_mdq IS NULL OR ms.mdq_stage != st.stage_number)""",
            (match_id,)
        )
        for row in cursor.fetchall():
            result['sdq'].append({
                'alias': row['alias'],
                'stage': row['stage_number'],
                'reason': row['notes']
            })
        
        # Get DNF info from stage_scores
        cursor = self.conn.execute(
            """SELECT s.alias, st.stage_number, ss.notes
               FROM stage_scores ss
               JOIN shooters s ON ss.shooter_id = s.shooter_id
               JOIN stages st ON ss.stage_id = st.stage_id
               WHERE ss.match_id = ? AND ss.is_dnf = 1""",
            (match_id,)
        )
        for row in cursor.fetchall():
            result['dnf'].append({
                'alias': row['alias'],
                'stage': row['stage_number'],
                'reason': row['notes']
            })
        
        return result
    
    def shooter_has_dq_or_dnf(self, match_id: int, shooter_id: int) -> bool:
        """Check if shooter has any MDQ, SDQ, or DNF in this match"""
        # Check for MDQ
        cursor = self.conn.execute(
            """SELECT is_mdq FROM match_shooters 
               WHERE match_id = ? AND shooter_id = ? AND is_mdq = 1""",
            (match_id, shooter_id)
        )
        if cursor.fetchone():
            return True
        
        # Check for SDQ or DNF in any stage
        cursor = self.conn.execute(
            """SELECT 1 FROM stage_scores 
               WHERE match_id = ? AND shooter_id = ? AND (is_sdq = 1 OR is_dnf = 1)""",
            (match_id, shooter_id)
        )
        if cursor.fetchone():
            return True
        
        return False
        
    def add_shooter_to_match(self, match_id: int, shooter_id: int,
                            posse_number: int = 1, shooting_order: int = 0):
        """Add shooter to a match"""
        self.conn.execute(
            """INSERT OR IGNORE INTO match_shooters 
               (match_id, shooter_id, posse_number, shooting_order)
               VALUES (?, ?, ?, ?)""",
            (match_id, shooter_id, posse_number, shooting_order)
        )
        self.conn.commit()
        
        # Also sync shooter to shadow_shooters for autocomplete
        shooter = self.get_shooter(shooter_id)
        if shooter:
            match = self.get_match(match_id)
            match_date = match['match_date'] if match else None
            self.add_shadow_shooter(
                shooter['alias'], 
                shooter.get('full_name'),
                shooter.get('sass_number'),
                shooter.get('category'),
                shooter.get('email'),
                match_date
            )

    # ==================================================================
    # Live-sync: roster helpers (walk-on shooters, alias-keyed)
    # ==================================================================
    def registerShooterInMatch(self, match_id, alias, full_name=None,
                               sass_number=None, category=None, email=None,
                               posse_number=1, shooting_order=0):
        """Idempotent: ensure the shooter exists and is on the match roster.

        Existing match_shooters rows are never modified (posse/order stay as
        first set).  Returns the local shooter_id.
        """
        sid = self.add_shooter(alias, full_name, sass_number, category, email)
        existing = self.conn.execute(
            "SELECT 1 FROM match_shooters WHERE match_id = ? AND shooter_id = ?",
            (match_id, sid)).fetchone()
        if existing:
            return sid
        order = shooting_order
        if not order:
            row = self.conn.execute(
                "SELECT COALESCE(MAX(shooting_order), 0) + 1 FROM match_shooters "
                "WHERE match_id = ? AND posse_number = ?",
                (match_id, posse_number)).fetchone()
            order = row[0] if row else 1
        self.add_shooter_to_match(match_id, sid, posse_number, order)
        return sid

    def getMatchRosterForSync(self, match_id):
        """Return (revision, entries) for a match roster.

        Entries are alias-keyed dicts (identity across devices is the alias,
        not the local shooter_id).
        """
        import hashlib
        import json as _json
        rows = self.conn.execute(
            "SELECT s.alias, s.full_name, s.sass_number, s.category, s.email, "
            "       ms.posse_number, ms.shooting_order "
            "FROM match_shooters ms JOIN shooters s ON ms.shooter_id = s.shooter_id "
            "WHERE ms.match_id = ? ORDER BY s.alias COLLATE NOCASE",
            (match_id,)).fetchall()
        entries = [dict(r) for r in rows]
        rev = hashlib.sha1(
            _json.dumps(entries, sort_keys=True).encode()).hexdigest()[:12]
        return rev, entries

    def applyRosterDelta(self, match_id, entries):
        """Add-only merge of roster entries from the master.

        Missing shooters are added; existing shooters keep their local
        metadata, posse and order.  Returns count of newly created shooters.
        """
        added = 0
        for e in entries or []:
            alias = (e.get('alias') or '').strip()
            if not alias:
                continue
            if self.get_shooter_by_alias(alias) is None:
                added += 1
            self.registerShooterInMatch(
                match_id, alias, e.get('full_name'), e.get('sass_number'),
                e.get('category'), e.get('email'),
                e.get('posse_number') or 1, e.get('shooting_order') or 0)
        return added

    # =========================================
    # SHADOW SHOOTER OPERATIONS (Persistent Registry)
    # =========================================
    
    def add_shadow_shooter(self, alias: str, full_name: str = None,
                           sass_number: str = None, category: str = None,
                           email: str = None, last_match_date: str = None):
        """Add or update a shooter in the shadow registry"""
        cursor = self.conn.execute(
            "SELECT shadow_id FROM shadow_shooters WHERE alias = ? COLLATE NOCASE",
            (alias.upper(),)
        )
        existing = cursor.fetchone()
        
        if existing:
            self.conn.execute(
                """UPDATE shadow_shooters SET 
                   full_name = COALESCE(?, full_name),
                   sass_number = COALESCE(?, sass_number),
                   category = COALESCE(?, category),
                   email = COALESCE(?, email),
                   last_match_date = COALESCE(?, last_match_date),
                   updated_at = CURRENT_TIMESTAMP
                   WHERE shadow_id = ?""",
                (full_name, sass_number, category, email, last_match_date, existing['shadow_id'])
            )
        else:
            self.conn.execute(
                """INSERT INTO shadow_shooters 
                   (alias, full_name, sass_number, category, email, last_match_date)
                   VALUES (?, ?, ?, ?, ?, ?)""",
                (alias.upper(), full_name, sass_number, category, email, last_match_date)
            )
        self.conn.commit()
    
    def search_shadow_shooters(self, prefix: str) -> List[Dict]:
        """Search shadow shooters by alias prefix for autocomplete"""
        cursor = self.conn.execute(
            """SELECT * FROM shadow_shooters 
               WHERE alias LIKE ? COLLATE NOCASE
               ORDER BY last_match_date DESC, alias
               LIMIT 20""",
            (prefix.upper() + '%',)
        )
        return [dict(row) for row in cursor.fetchall()]
    
    def update_shadow_shooter_alias(self, old_alias: str, new_alias: str):
        """Update a shadow shooter's alias (for when shooter is renamed)"""
        self.conn.execute(
            """UPDATE shadow_shooters SET alias = ?, updated_at = CURRENT_TIMESTAMP
               WHERE alias = ? COLLATE NOCASE""",
            (new_alias.upper(), old_alias.upper())
        )
        self.conn.commit()
    
    def delete_shadow_shooter(self, alias: str):
        """Delete a shadow shooter by alias"""
        self.conn.execute(
            "DELETE FROM shadow_shooters WHERE alias = ? COLLATE NOCASE",
            (alias.upper(),)
        )
        self.conn.commit()
    
    def clear_shadow_shooters(self, keep_aliases: List[str] = None) -> int:
        """Clear shadow shooters, optionally keeping specified aliases"""
        if keep_aliases:
            # Delete all except the ones to keep
            placeholders = ','.join('?' * len(keep_aliases))
            cursor = self.conn.execute(
                f"SELECT COUNT(*) FROM shadow_shooters WHERE alias NOT IN ({placeholders})",
                keep_aliases
            )
            count = cursor.fetchone()[0]
            self.conn.execute(
                f"DELETE FROM shadow_shooters WHERE alias NOT IN ({placeholders})",
                keep_aliases
            )
        else:
            cursor = self.conn.execute("SELECT COUNT(*) FROM shadow_shooters")
            count = cursor.fetchone()[0]
            self.conn.execute("DELETE FROM shadow_shooters")
        self.conn.commit()
        return count
    
    def get_all_shadow_shooters(self) -> List[Dict]:
        """Get all shooters from shadow registry"""
        cursor = self.conn.execute(
            "SELECT * FROM shadow_shooters ORDER BY alias"
        )
        return [dict(row) for row in cursor.fetchall()]
    
    def get_shadow_shooter_by_alias(self, alias: str) -> Optional[Dict]:
        """Get a shadow shooter by alias"""
        cursor = self.conn.execute(
            "SELECT * FROM shadow_shooters WHERE alias = ? COLLATE NOCASE",
            (alias.upper(),)
        )
        row = cursor.fetchone()
        return dict(row) if row else None
    
    def get_shadow_shooter_columns(self) -> List[str]:
        """Get list of columns in shadow_shooters table"""
        cursor = self.conn.execute("PRAGMA table_info(shadow_shooters)")
        return [row['name'] for row in cursor.fetchall()]
    
    def add_shadow_shooter_column(self, column_name: str, column_type: str = "TEXT"):
        """Add a new column to shadow_shooters table"""
        safe_name = column_name.lower().replace(' ', '_').replace('-', '_')
        self.conn.execute(f"ALTER TABLE shadow_shooters ADD COLUMN {safe_name} {column_type}")
        self.conn.commit()
        return safe_name
    
    def update_shadow_shooter_field(self, alias: str, field: str, value: str):
        """Update a specific field for a shadow shooter"""
        self.conn.execute(
            f"""UPDATE shadow_shooters SET {field} = ?, updated_at = CURRENT_TIMESTAMP
               WHERE alias = ? COLLATE NOCASE""",
            (value, alias.upper())
        )
        self.conn.commit()
        
    # =========================================
    # STAGE OPERATIONS
    # =========================================
    
    def add_stage(self, match_id: int, stage_number: int, 
                  stage_name: str, num_shots: int = 24) -> int:
        """Add a stage to a match"""
        cursor = self.conn.execute(
            """INSERT INTO stages (match_id, stage_number, stage_name, num_shots)
               VALUES (?, ?, ?, ?)""",
            (match_id, stage_number, stage_name, num_shots)
        )
        self.conn.commit()
        return cursor.lastrowid
        
    def update_stage(self, match_id: int, stage_number: int,
                     stage_name: str = None, num_shots: int = None) -> bool:
        """
        Update an existing stage's name and/or num_shots.
        Returns True if updated, False if stage not found.
        If num_shots changes, any existing SDQ/DNF scores for that stage have
        their stage_total recomputed to (num_shots * 5 + 30).
        """
        cursor = self.conn.execute(
            "SELECT stage_id, num_shots FROM stages WHERE match_id = ? AND stage_number = ?",
            (match_id, stage_number)
        )
        row = cursor.fetchone()
        if not row:
            return False
        stage_id = row['stage_id']
        old_num_shots = row['num_shots']

        sets = []
        params = []
        if stage_name is not None:
            sets.append("stage_name = ?")
            params.append(stage_name)
        if num_shots is not None:
            sets.append("num_shots = ?")
            params.append(num_shots)
        if not sets:
            return True

        params.extend([match_id, stage_number])
        self.conn.execute(
            f"UPDATE stages SET {', '.join(sets)} WHERE match_id = ? AND stage_number = ?",
            params
        )

        # Recompute stage_total for SDQ/DNF scores if num_shots changed
        if num_shots is not None and num_shots != old_num_shots:
            new_total = scoring_rules.dqStageTotal(num_shots)
            self.conn.execute(
                """UPDATE stage_scores SET stage_total = ?
                   WHERE stage_id = ? AND (is_sdq = 1 OR is_dnf = 1)""",
                (new_total, stage_id)
            )

        self.conn.commit()
        return True

    def delete_stage(self, match_id: int, stage_number: int):
        """Delete a stage and its scores from a match"""
        cursor = self.conn.execute(
            "SELECT stage_id FROM stages WHERE match_id = ? AND stage_number = ?",
            (match_id, stage_number)
        )
        row = cursor.fetchone()
        if not row:
            raise ValueError(f"Stage {stage_number} not found")
        self.conn.execute(
            "DELETE FROM stages WHERE stage_id = ?",
            (row['stage_id'],)
        )
        self.conn.commit()

    def get_match_stages(self, match_id: int) -> List[Dict]:
        """Get all stages for a match"""
        cursor = self.conn.execute(
            """SELECT * FROM stages 
               WHERE match_id = ? 
               ORDER BY stage_number""",
            (match_id,)
        )
        return [dict(row) for row in cursor.fetchall()]
        
    # =========================================
    # SCORING OPERATIONS
    # =========================================
    
    def reorder_posse_by_stage_entry(self, match_id: int, posse_number: int, stage_number: int):
        """
        Reorder the posse roster based on the order scores were entered for a specific stage.
        Shooters with no scores for that stage will remain at the end.
        """
        # 1. Get stage_id
        cursor = self.conn.execute(
            "SELECT stage_id FROM stages WHERE match_id = ? AND stage_number = ?",
            (match_id, stage_number)
        )
        res = cursor.fetchone()
        if not res:
            raise ValueError(f"Stage {stage_number} not found")
        stage_id = res['stage_id']
        
        # 2. Get scores ordered by score_id (insertion order)
        # We only care about shooters in this posse
        query = """
            SELECT ss.shooter_id 
            FROM stage_scores ss
            JOIN match_shooters ms ON ss.shooter_id = ms.shooter_id AND ss.match_id = ms.match_id
            WHERE ss.match_id = ? 
              AND ss.stage_id = ?
              AND ms.posse_number = ?
            ORDER BY ss.score_id ASC
        """
        cursor = self.conn.execute(query, (match_id, stage_id, posse_number))
        scored_shooter_ids = [row['shooter_id'] for row in cursor.fetchall()]
        
        # 3. Get all shooters in posse to find those not yet scored
        roster = self.get_posse_roster(match_id, posse_number)
        all_shooter_ids = [r['shooter_id'] for r in roster]
        
        # 4. Construct new order
        new_order_ids = []
        seen = set()
        
        # Add scored ones first
        for sid in scored_shooter_ids:
            if sid not in seen:
                new_order_ids.append(sid)
                seen.add(sid)
                
        # Add remaining
        for sid in all_shooter_ids:
            if sid not in seen:
                new_order_ids.append(sid)
                seen.add(sid)
                
        # 5. Update shooting_order
        for i, sid in enumerate(new_order_ids, 1):
            self.conn.execute(
                """UPDATE match_shooters 
                   SET shooting_order = ? 
                   WHERE match_id = ? AND shooter_id = ? AND posse_number = ?""",
                (i, match_id, sid, posse_number)
            )
            
        self.conn.commit()
        return len(scored_shooter_ids)

    def update_posse_order(self, match_id: int, posse_number: int, ordered_shooter_ids: List[int]):
        """Update the shooting order for a posse based on a list of shooter IDs"""
        for i, sid in enumerate(ordered_shooter_ids, 1):
            self.conn.execute(
                """UPDATE match_shooters 
                   SET shooting_order = ? 
                   WHERE match_id = ? AND shooter_id = ? AND posse_number = ?""",
                (i, match_id, sid, posse_number)
            )
        self.conn.commit()

    def change_shooter_posse(self, match_id: int, shooter_id: int, new_posse: int):
        """Change a shooter's posse assignment"""
        # Get max shooting order in target posse
        cursor = self.conn.execute(
            """SELECT MAX(shooting_order) as max_order FROM match_shooters 
               WHERE match_id = ? AND posse_number = ?""",
            (match_id, new_posse)
        )
        row = cursor.fetchone()
        new_order = (row['max_order'] or 0) + 1
        
        self.conn.execute(
            """UPDATE match_shooters 
               SET posse_number = ?, shooting_order = ?
               WHERE match_id = ? AND shooter_id = ?""",
            (new_posse, new_order, match_id, shooter_id)
        )
        self.conn.commit()

    @retryOnLocked
    def score_stage(self, match_id: int, shooter_id: int, stage_id: int,
                   raw_time: float, misses: int = 0, penalties: int = 0,
                   bonus: int = 0, is_sdq: bool = False, is_dnf: bool = False,
                   notes: str = None, changed_by: str = None,
                   source_device_id: str = None,
                   source: str = None, source_ip: str = None,
                   device_id: str = None):
        """Score a shooter on a stage"""
        # Calculate stage total (see scoring_rules.py / docs/SCORING.md)
        if is_sdq or is_dnf:
            # Look up num_shots for this stage
            cursor = self.conn.execute(
                "SELECT num_shots FROM stages WHERE stage_id = ?", (stage_id,)
            )
            row = cursor.fetchone()
            num_shots = row['num_shots'] if row else scoring_rules.DEFAULT_NUM_SHOTS
            stage_total = scoring_rules.stageTotal(
                0, isSdq=is_sdq, isDnf=is_dnf, numShots=num_shots)
        else:
            stage_total = scoring_rules.stageTotal(
                raw_time, misses, penalties, bonus, isSdq=is_sdq, isDnf=is_dnf)
            
        # Check for existing score
        existing = self.get_shooter_stage_score(match_id, shooter_id, stage_id)
        
        if existing:
            # Update existing
            score_id = existing['score_id']
            current_edit_count = existing.get('edit_count', 0) or 0
            
            # Record audit log if values changed
            # Compare relevant fields
            prev_vals = {
                'raw_time': existing['raw_time'],
                'misses': existing['misses'],
                'penalties': existing['penalties'],
                'bonus': existing['bonus'],
                'is_sdq': existing['is_sdq'],
                'is_dnf': existing['is_dnf'],
                'stage_total': existing['stage_total']
            }
            
            new_vals = {
                'raw_time': raw_time,
                'misses': misses,
                'penalties': penalties,
                'bonus': bonus,
                'is_sdq': is_sdq,
                'is_dnf': is_dnf,
                'stage_total': stage_total
            }
            
            # Only update if something actually changed
            if prev_vals != new_vals:
                self.conn.execute(
                    """INSERT INTO score_audit_log 
                       (score_id, previous_values, new_values, changed_by,
                        action, source, source_ip, device_id)
                       VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
                    (score_id, json.dumps(prev_vals), json.dumps(new_vals), changed_by,
                     'score_update', source, source_ip, device_id)
                )
                
                self.conn.execute(
                    """UPDATE stage_scores 
                       SET raw_time=?, misses=?, penalties=?, bonus=?, 
                           is_sdq=?, is_dnf=?, stage_total=?, notes=?,
                           edit_count=?, source_device_id=?
                       WHERE score_id=?""",
                    (raw_time, misses, penalties, bonus, is_sdq, is_dnf, 
                     stage_total, notes, current_edit_count + 1, source_device_id, score_id)
                )
        else:
            # Insert new
            cursor = self.conn.execute(
                """INSERT INTO stage_scores 
                   (match_id, shooter_id, stage_id, raw_time, misses, penalties, 
                    bonus, is_sdq, is_dnf, stage_total, notes, edit_count, source_device_id)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 0, ?)""",
                (match_id, shooter_id, stage_id, raw_time, misses, penalties,
                 bonus, is_sdq, is_dnf, stage_total, notes, source_device_id)
            )
            score_id = cursor.lastrowid
            new_vals = {
                'raw_time': raw_time,
                'misses': misses,
                'penalties': penalties,
                'bonus': bonus,
                'is_sdq': is_sdq,
                'is_dnf': is_dnf,
                'stage_total': stage_total
            }
            self.conn.execute(
                """INSERT INTO score_audit_log 
                   (score_id, previous_values, new_values, changed_by,
                    action, source, source_ip, device_id)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
                (score_id, None, json.dumps(new_vals), changed_by,
                 'score_add', source, source_ip, device_id)
            )
            
        self.conn.commit()
        
    def get_shooter_stage_score(self, match_id: int, shooter_id: int, 
                               stage_id: int) -> Optional[Dict]:
        """Get a specific stage score"""
        cursor = self.conn.execute(
            """SELECT * FROM stage_scores 
               WHERE match_id = ? AND shooter_id = ? AND stage_id = ?""",
            (match_id, shooter_id, stage_id)
        )
        row = cursor.fetchone()
        return dict(row) if row else None
        
    # =========================================
    # REPORTING
    # =========================================
    
    def get_match_results(self, match_id: int, posse_number: int = None) -> List[Dict]:
        """Get complete match results, optionally filtered by posse.
        When no scores have been recorded, preserves roster order."""
        query = """SELECT * FROM v_match_results 
                   WHERE match_id = ?"""
        params = [match_id]
        
        if posse_number:
            query += " AND posse_number = ?"
            params.append(posse_number)
        
        check_query = """SELECT COUNT(*) as scored FROM stage_scores WHERE match_id = ?"""
        check_params = [match_id]
        cursor = self.conn.execute(check_query, check_params)
        scored_count = cursor.fetchone()['scored']
        
        if scored_count == 0:
            query += " ORDER BY posse_number, shooting_order"
        else:
            # Overall standings: lowest total first; ties break by roster order
            # (see scoring_rules.overallSortKey and docs/SCORING.md)
            query += " ORDER BY match_total_time, posse_number, shooting_order"
        
        cursor = self.conn.execute(query, params)
        return [dict(row) for row in cursor.fetchall()]
        
    def get_stage_results(self, match_id: int, stage_number: int = None) -> List[Dict]:
        """Get stage results"""
        if stage_number:
            cursor = self.conn.execute(
                """SELECT * FROM v_stage_results 
                   WHERE match_id = ? AND stage_number = ?
                   ORDER BY stage_total""",
                (match_id, stage_number)
            )
        else:
            cursor = self.conn.execute(
                """SELECT * FROM v_stage_results 
                   WHERE match_id = ?
                   ORDER BY stage_number, stage_total""",
                (match_id,)
            )
        return [dict(row) for row in cursor.fetchall()]
        
    def get_posse_roster(self, match_id: int, posse_number: int = None) -> List[Dict]:
        """Get posse roster"""
        # We use a direct query instead of view to ensure we get category and other details
        # if the view doesn't have them (v_posse_roster might lack category in current schema)
        query = """
            SELECT 
                ms.match_id, ms.posse_number, ms.shooting_order,
                s.shooter_id, s.alias, s.full_name, s.sass_number, s.category
            FROM match_shooters ms
            JOIN shooters s ON ms.shooter_id = s.shooter_id
            WHERE ms.match_id = ?
        """
        params = [match_id]
        
        if posse_number:
            query += " AND ms.posse_number = ?"
            params.append(posse_number)
            
        query += " ORDER BY ms.posse_number, ms.shooting_order"
        
        cursor = self.conn.execute(query, params)
        return [dict(row) for row in cursor.fetchall()]
        
    def get_match_audit_logs(self, match_id: int, limit: int = None,
                             score_id: int = None) -> List[Dict]:
        """Get audit logs for a specific match (optionally one score / limited)"""
        query = """
            SELECT 
                sal.log_id,
                sal.changed_at,
                sal.changed_by,
                sal.action,
                sal.source,
                sal.source_ip,
                sal.device_id,
                sal.previous_values,
                sal.new_values,
                s.alias,
                st.stage_number,
                st.stage_name
            FROM score_audit_log sal
            JOIN stage_scores ss ON sal.score_id = ss.score_id
            JOIN shooters s ON ss.shooter_id = s.shooter_id
            JOIN stages st ON ss.stage_id = st.stage_id
            WHERE ss.match_id = ?
            """
        params = [match_id]
        if score_id is not None:
            query += " AND sal.score_id = ?"
            params.append(score_id)
        query += " ORDER BY sal.changed_at, sal.log_id"
        if limit is not None:
            query += " LIMIT ?"
            params.append(limit)
        cursor = self.conn.execute(query, params)
        return [dict(row) for row in cursor.fetchall()]

    # =========================================
    # CSV IMPORT
    # =========================================
    
    def import_practiscore_csv(self, csv_file: str, match_name: str = None,
                              match_date: str = None) -> int:
        """Import CSV file and return match_id"""
        
        if not os.path.exists(csv_file):
            raise FileNotFoundError(f"File not found: {csv_file}")

        if not match_name:
            match_name = os.path.splitext(os.path.basename(csv_file))[0]
        if not match_date:
            match_date = datetime.now().strftime('%Y-%m-%d')
            
        # Pre-process file to find header
        with open(csv_file, 'r', newline='', encoding='utf-8-sig') as f:
            lines = f.readlines()
            
        header_idx = 0
        for i, line in enumerate(lines):
            # Check for common header columns
            if "Shooter" in line or "Name" in line or "alias" in line.lower():
                header_idx = i
                break
                
        # Create match
        match_id = self.create_match(match_name, match_date, num_stages=0)
        
        # Parse
        reader = csv.DictReader(lines[header_idx:])
        fieldnames = reader.fieldnames or []
        
        # Detect Format
        is_export_format = 'Shooter' in fieldnames
        
        stages_created = False
        actual_num_stages = 0
        shooting_order = 0
        
        # If Export Format, pre-calculate stages from headers
        if is_export_format:
            import re
            max_stage = 0
            for col in fieldnames:
                m = re.match(r'S(\d+)-', col)
                if m:
                    max_stage = max(max_stage, int(m.group(1)))
            
            actual_num_stages = max_stage
            if actual_num_stages > 0:
                for i in range(1, actual_num_stages + 1):
                    self.add_stage(match_id, i, f'Stage {i}')
                stages_created = True
                self.conn.execute(
                    "UPDATE matches SET num_stages = ? WHERE match_id = ?",
                    (actual_num_stages, match_id)
                )
                self.conn.commit()

        try:
            for row in reader:
                # Get Alias - always prefer the Alias column over Name (real name)
                alias = None
                if is_export_format:
                    alias = row.get('Shooter')
                else:
                    alias = (row.get('Alias') or row.get('alias')
                             or row.get('Name') or row.get('name'))

                # Capture real name (full_name) if present alongside Alias
                full_name = None
                if not is_export_format and (row.get('Alias') or row.get('alias')):
                    full_name = row.get('Name') or row.get('name')
                    
                if not alias:
                    continue
                    
                # Skip metadata rows (from export footer)
                if alias.upper() in ['MATCH DETAILS', 'NAME', 'DATE', 'LOCATION', 'DIRECTOR', 'AUDIT LOG']:
                    continue
                
                # Get Category/SASS/Email
                category = row.get('category') or row.get('Category') or row.get('Division') or row.get('division')
                sass_number = row.get('Sass #') or row.get('sass #') or row.get('SASS #') or row.get('Member #')
                email = row.get('email') or row.get('Email') or row.get('E-mail') or row.get('e-mail')

                # Add Shooter (alias is the cowboy alias; full_name is the real name)
                shooter_id = self.add_shooter(alias, full_name=full_name,
                                              category=category, sass_number=sass_number,
                                              email=email)

                # Update existing info if needed
                if shooter_id:
                     self.conn.execute(
                        """UPDATE shooters 
                           SET full_name = COALESCE(?, full_name),
                               category = COALESCE(?, category), 
                               sass_number = COALESCE(?, sass_number),
                               email = COALESCE(?, email)
                           WHERE shooter_id = ?""",
                        (full_name, category, sass_number, email, shooter_id)
                    )

                shooting_order += 1
                self.add_shooter_to_match(match_id, shooter_id, 
                                         posse_number=1, 
                                         shooting_order=shooting_order)
                                         
                # Import Scores
                if is_export_format:
                    # Parse S#-R, S#-M, S#-P, S#-B
                    for i in range(1, actual_num_stages + 1):
                        # Helper to get int/float safely
                        def get_val(key, type_func, default=0):
                            v = row.get(key, '')
                            try: return type_func(v)
                            except (ValueError, TypeError): return default
                            
                        raw = get_val(f'S{i}-R', float, 0.0)
                        # Check for SDQ/DNF strings in raw field if csv stores them?
                        # The export format puts numbers in columns. 
                        # But wait, check previous export logic: 
                        # if is_sdq, total=150. In export: row.extend([score['raw_time']...])
                        # So it exports the raw time (150.0).
                        # We don't explicitly track SDQ/DNF in the export columns currently 
                        # unless we infer it from time (150/999) or add a flag column.
                        # The previous `export_to_csv` writes raw_time.
                        
                        # Let's assume standard scoring:
                        is_sdq = (raw == 150.0) # Heuristic? Or check other fields?
                        is_dnf = (raw == 999.0)
                        
                        misses = get_val(f'S{i}-M', int, 0)
                        penalties = get_val(f'S{i}-P', int, 0)
                        bonus = get_val(f'S{i}-B', int, 0)
                        
                        if raw > 0 or misses > 0 or penalties > 0:
                            # Find stage_id
                            cursor = self.conn.execute(
                                "SELECT stage_id FROM stages WHERE match_id = ? AND stage_number = ?",
                                (match_id, i)
                            )
                            res = cursor.fetchone()
                            if res:
                                self.score_stage(match_id, shooter_id, res['stage_id'],
                                                raw, misses, penalties, bonus,
                                                is_sdq=is_sdq, is_dnf=is_dnf)
                else:
                    # CSV Format (Logic from before)
                    # Create stages from first data row if not done
                    if not stages_created and None in row:
                        stages_data = row[None]
                        # Logic assuming 6 cols per stage
                        if len(stages_data) >= 6:
                            actual_num_stages = len(stages_data) // 6
                            for i in range(1, actual_num_stages + 1):
                                self.add_stage(match_id, i, f'Stage {i}')
                            stages_created = True
                            self.conn.execute(
                                "UPDATE matches SET num_stages = ? WHERE match_id = ?",
                                (actual_num_stages, match_id)
                            )
                            self.conn.commit()
                            
                    if stages_created and None in row:
                        stages_data = list(row[None])
                        stages_data.reverse()
                        
                        for stage_num in range(1, actual_num_stages + 1):
                            if len(stages_data) < 6: break
                            
                            raw_time = stages_data.pop()
                            miss_val = stages_data.pop()
                            pen_val = stages_data.pop()
                            blank = stages_data.pop()
                            final_time = stages_data.pop()
                            rank = stages_data.pop()
                            
                            try: misses = int(float(miss_val)) if miss_val else 0
                            except: misses = 0
                            try: penalties = int(float(pen_val)) if pen_val else 0
                            except: penalties = 0
                            
                            actual_penalties = 0
                            if penalties > 0:
                                if (misses * 5) - penalties < 0:
                                    actual_penalties = 1
                                    
                            is_sdq = False
                            raw_float = 0.0
                            try:
                                if isinstance(raw_time, str) and raw_time.upper() in ['SDQ', 'DQ']:
                                    is_sdq = True
                                    raw_float = 0.0
                                elif raw_time:
                                    raw_float = float(raw_time)
                            except: raw_float = 0.0
                            
                            cursor = self.conn.execute(
                                "SELECT stage_id FROM stages WHERE match_id = ? AND stage_number = ?",
                                (match_id, stage_num)
                            )
                            res = cursor.fetchone()
                            if res:
                                self.score_stage(match_id, shooter_id, res['stage_id'],
                                                raw_float, misses, actual_penalties, is_sdq=is_sdq)

        except Exception as e:
            print(f"Warning: Error parsing CSV data: {e}")
            raise e

        self.conn.commit()
        print(f"Imported match '{match_name}' with {actual_num_stages} stages")
        return match_id
        
    def merge_csv_into_match(self, match_id: int, csv_file: str) -> Dict:
        """
        Merge results from a CSV file into an existing match.
        Returns a report dictionary.
        """
        if not os.path.exists(csv_file):
            raise FileNotFoundError(f"File not found: {csv_file}")
            
        report = {
            'shooters_added': [],
            'scores_added': 0,
            'scores_updated': 0,
            'conflicts': []
        }
        
        # 1. Detect headers and read file
        with open(csv_file, 'r', newline='', encoding='utf-8-sig') as f:
            lines = f.readlines()
            
        header_idx = 0
        for i, line in enumerate(lines):
            if "Shooter" in line or "Name" in line or "alias" in line.lower():
                header_idx = i
                break
                
        reader = csv.DictReader(lines[header_idx:])
        fieldnames = reader.fieldnames or []
        is_export_format = 'Shooter' in fieldnames
        
        # 2. Determine number of stages from headers (if Export format) or existing match
        existing_stages = self.get_match_stages(match_id)
        num_stages = len(existing_stages)
        
        # If export format, we can try to verify stage count
        if is_export_format:
            import re
            max_stage_csv = 0
            for col in fieldnames:
                m = re.match(r'S(\d+)-', col)
                if m:
                    max_stage_csv = max(max_stage_csv, int(m.group(1)))
            if max_stage_csv > num_stages:
                # Warn?
                print(f"Warning: CSV has {max_stage_csv} stages, match has {num_stages}. Using match stages.")
        
        # Map stage_number -> stage_id
        stage_map = {s['stage_number']: s['stage_id'] for s in existing_stages}
        
        # 3. Process rows
        for row in reader:
            if is_export_format:
                alias = row.get('Shooter')
                full_name = None
            else:
                # Always prefer the Alias column over Name (real name)
                alias = (row.get('Alias') or row.get('alias')
                         or row.get('Name') or row.get('name'))
                full_name = (row.get('Name') or row.get('name')) if (row.get('Alias') or row.get('alias')) else None
            if not alias: continue
            
            # Skip metadata rows (from export footer)
            if alias.upper() in ['MATCH DETAILS', 'NAME', 'DATE', 'LOCATION', 'DIRECTOR', 'AUDIT LOG']:
                continue
            
            # Check if shooter exists in DB
            shooter = self.get_shooter_by_alias(alias)
            shooter_id = None
            
            if not shooter:
                # Add new shooter
                cat = row.get('category') or row.get('Category') or row.get('Division')
                sass = row.get('Sass #') or row.get('sass #') or row.get('SASS #')
                email = row.get('email') or row.get('Email') or row.get('E-mail') or row.get('e-mail')

                shooter_id = self.add_shooter(alias, full_name=full_name,
                                              category=cat, sass_number=sass, email=email)
                self.add_shooter_to_match(match_id, shooter_id)
                report['shooters_added'].append(alias)
            else:
                shooter_id = shooter['shooter_id']
                # Ensure in match
                self.add_shooter_to_match(match_id, shooter_id)
                
            # 4. Process Scores
            if is_export_format:
                for i in range(1, num_stages + 1):
                    if i not in stage_map: continue
                    
                    # Helpers
                    def get_val(key, type_func, default=0):
                        v = row.get(key, '')
                        try: return type_func(v)
                        except: return default
                    
                    raw_key = f'S{i}-R'
                    if raw_key not in row: continue # Skip if no column
                    
                    raw = get_val(raw_key, float, 0.0)
                    misses = get_val(f'S{i}-M', int, 0)
                    penalties = get_val(f'S{i}-P', int, 0)
                    bonus = get_val(f'S{i}-B', int, 0)
                    
                    # Only process if there is data
                    # Note: raw=0 might be valid if unshot, but usually means no data
                    # Check if any value is non-zero OR raw_key present and non-empty string?
                    # We used get_val with default 0. 
                    # If the cell is empty string, it returns 0.
                    # Ideally we check if cells are empty.
                    if row.get(raw_key, '') == '' and row.get(f'S{i}-M', '') == '':
                        continue
                        
                    is_sdq = (raw == 150.0)
                    is_dnf = (raw == 999.0)
                    
                    stage_id = stage_map[i]
                    
                    # Check existing score
                    existing = self.get_shooter_stage_score(match_id, shooter_id, stage_id)
                    
                    if existing:
                        # Compare
                        # Floating point comparison tolerance?
                        match = (abs(existing['raw_time'] - raw) < 0.001 and
                                 existing['misses'] == misses and
                                 existing['penalties'] == penalties and
                                 (existing['bonus'] or 0) == bonus)
                                 
                        if not match:
                            report['conflicts'].append(
                                f"Conflict {alias} Stage {i}: DB({existing['raw_time']}/{existing['misses']}/{existing['penalties']}) vs CSV({raw}/{misses}/{penalties})"
                            )
                    else:
                        # Insert
                        self.score_stage(match_id, shooter_id, stage_id,
                                        raw, misses, penalties, bonus,
                                        is_sdq=is_sdq, is_dnf=is_dnf,
                                        changed_by="Merge")
                        report['scores_added'] += 1
                        
            else:
                # CSV format not supported for merge yet? 
                # Or adapt the logic.
                # Given the user context, they care about the proprietary format.
                pass
                
        return report

    # =========================================
    # EXPORT TO CSV/SPREADSHEET
    # =========================================
    
    def export_to_csv(self, match_id: int, output_file: str = None, posse_number: int = None):
        """Export match results to CSV, optionally filtered by posse"""
        match = self.get_match(match_id)
        if not output_file:
            suffix = f"_P{posse_number}" if posse_number else ""
            output_file = f"{match['match_name'].replace(' ', '_')}{suffix}.csv"
            
        results = self.get_match_results(match_id, posse_number=posse_number)
        stages = self.get_match_stages(match_id)
        
        # Build header
        header = ['Shooter', 'Total', 'Pen', 'M', 'P/S']
        for stage in stages:
            num = stage['stage_number']
            header.extend([f'S{num}-R', 'M', 'P', 'B', f'S{num}-T'])
            
        with open(output_file, 'w', newline='') as f:
            writer = csv.writer(f)
            writer.writerow(header)
            
            for shooter_result in results:
                shooter_id = shooter_result['shooter_id']
                
                # Calculate penalty points
                pen_pts = scoring_rules.penaltyPoints(shooter_result['match_total_misses'],
                                                      shooter_result['match_total_penalties'])
                
                row = [
                    shooter_result['alias'],
                    shooter_result['match_total_time'],
                    pen_pts,
                    shooter_result['match_total_misses'],
                    shooter_result['match_total_penalties']
                ]
                
                for stage in stages:
                    score = self.get_shooter_stage_score(
                        match_id, shooter_id, stage['stage_id']
                    )
                    if score:
                        row.extend([
                            score['raw_time'],
                            score['misses'],
                            score['penalties'],
                            score['bonus'] or 0,
                            score['stage_total']
                        ])
                    else:
                        row.extend(['', '', '', '', ''])
                        
                writer.writerow(row)
            
            # Add Match Details and Audit Log at the bottom
            writer.writerow([])
            writer.writerow([])
            writer.writerow(['MATCH DETAILS'])
            writer.writerow(['Name', match['match_name']])
            writer.writerow(['Date', match['match_date']])
            writer.writerow(['Location', match.get('location', '')])
            writer.writerow(['Director', match.get('match_director', '')])
            
            # Audit Log
            logs = self.get_match_audit_logs(match_id)
            if logs:
                writer.writerow([])
                writer.writerow(['AUDIT LOG'])
                writer.writerow(['Date/Time', 'Stage', 'Shooter', 'Changed By', 'Changes'])
                
                for log in logs:
                    try:
                        prev = json.loads(log['previous_values'])
                        new = json.loads(log['new_values'])
                    except json.JSONDecodeError:
                        continue
                        
                    changes = []
                    key_map = {
                        'raw_time': 'Raw',
                        'misses': 'Misses', 
                        'penalties': 'Penalties', 
                        'bonus': 'Bonus', 
                        'is_sdq': 'SDQ', 
                        'is_dnf': 'DNF'
                    }
                    
                    for k, label in key_map.items():
                        v_old = prev.get(k)
                        v_new = new.get(k)
                        if str(v_old) != str(v_new):
                            changes.append(f"{label}: {v_old}->{v_new}")
                            
                    writer.writerow([
                        log['changed_at'],
                        log['stage_number'],
                        log['alias'],
                        log['changed_by'],
                        "; ".join(changes)
                    ])

        print(f"Exported to {output_file}")
        return output_file

    # =========================================
    # DEVICE ROLE & SYNC
    # =========================================

    def getDeviceRole(self):
        """Get device role: 'master', 'slave', or None"""
        return self.getSetting('device_role')

    def setDeviceRole(self, role, posse_number=None):
        """Set device role and optionally assigned posse"""
        self.setSetting('device_role', role)
        if posse_number is not None:
            self.setSetting('assigned_posse', str(posse_number))

    def getAssignedPosse(self):
        """Get assigned posse number for this device"""
        val = self.getSetting('assigned_posse')
        return int(val) if val else None

    def getNavState(self):
        """Get navigation state (match, stage, posse, shooter) from database_metadata"""
        match_id = self.getSetting('nav_match_id')
        stage = self.getSetting('nav_stage')
        posse = self.getSetting('nav_posse')
        shooter_id = self.getSetting('nav_shooter_id')
        shooter_alias = self.getSetting('nav_shooter_alias')
        return {
            'match_id': int(match_id) if match_id else None,
            'stage': int(stage) if stage else 1,
            'posse': int(posse) if posse else 1,
            'shooter_id': int(shooter_id) if shooter_id else None,
            'shooter_alias': shooter_alias or None,
        }

    # ==================================================================
    # Live-sync: device identity & master configuration (Phase 1)
    # ==================================================================
    def getDeviceId(self):
        """Stable per-device id, generated once and persisted in metadata."""
        did = self.getSetting('device_id')
        if not did:
            import uuid
            did = 'dev-' + uuid.uuid4().hex[:12]
            self.setSetting('device_id', did)
        return did

    def getDeviceName(self):
        """Friendly device name (shown on the public display).

        Explicit name if set, otherwise derived from role/posse:
        master -> 'm1', slave posse N -> 'pN'.  Falls back to the raw device id
        only when neither role nor posse has been configured yet.
        """
        name = (self.getSetting('device_name') or '').strip()
        if name:
            return name
        if self.getDeviceRole() == 'master':
            return 'm1'
        posse = self.getAssignedPosse()
        if posse:
            return 'p%d' % posse
        return self.getDeviceId()

    def setDeviceName(self, name):
        self.setSetting('device_name', (name or '').strip() or None)

    def getMasterUrl(self):
        """Master collector base URL, e.g. http://192.168.0.200:5000 (no trailing slash).

        Tolerates a bare ``host:port`` (no scheme) by assuming http:// so a URL
        typed as ``192.168.0.200:5000`` still works with requests.
        """
        url = self.getSetting('master_url')
        if not url:
            return None
        url = url.strip().rstrip('/')
        if url and '://' not in url:
            url = 'http://' + url
        return url

    def setMasterUrl(self, url):
        self.setSetting('master_url', (url or '').strip().rstrip('/') or None)

    # ==================================================================
    # Live-sync: slave outbox (Phase 1/2)
    # ==================================================================
    def enqueueEvent(self, event_type, payload, event_id=None):
        """Insert a score/mdq/walkon event into the outbox. Idempotent by event_id.

        Never raises into the caller's scoring path when possible; returns the
        event_id (or None on failure). Local-only; no network here.
        """
        import uuid
        if event_id is None:
            event_id = self.getDeviceId() + ':' + uuid.uuid4().hex[:16]
        if isinstance(payload, dict):
            import json as _json
            payload = _json.dumps(payload)
        try:
            self.conn.execute(
                "INSERT OR IGNORE INTO sync_outbox (event_id, event_type, payload) VALUES (?,?,?)",
                (event_id, event_type, payload))
            self.conn.commit()
        except Exception as e:  # pragma: no cover - outbox must never break scoring
            print(f"enqueueEvent failed: {e}")
            return None
        return event_id

    def getPendingEvents(self, limit=200):
        """Undelivered outbox rows, oldest first (sqlite3.Row list)."""
        return self.conn.execute(
            "SELECT * FROM sync_outbox WHERE delivered_at IS NULL "
            "ORDER BY outbox_id LIMIT ?", (limit,)).fetchall()

    def countPending(self):
        row = self.conn.execute(
            "SELECT COUNT(*) FROM sync_outbox WHERE delivered_at IS NULL").fetchone()
        return row[0] if row else 0

    @retryOnLocked
    def markDelivered(self, event_ids):
        if not event_ids:
            return
        q = ",".join("?" for _ in event_ids)
        self.conn.execute(
            f"UPDATE sync_outbox SET delivered_at=CURRENT_TIMESTAMP, last_error=NULL "
            f"WHERE event_id IN ({q})", tuple(event_ids))
        self.conn.commit()

    @retryOnLocked
    def markFailed(self, event_ids, error):
        if not event_ids:
            return
        q = ",".join("?" for _ in event_ids)
        self.conn.execute(
            f"UPDATE sync_outbox SET attempts=attempts+1, last_error=? "
            f"WHERE event_id IN ({q})", (str(error)[:500],) + tuple(event_ids))
        self.conn.commit()

    # ==================================================================
    # Live-sync: master ingest (Phase 1/3)
    # ==================================================================
    @retryOnLocked
    def recordIncomingEvent(self, ev):
        """Store a raw inbound event. Returns True if new, False if duplicate."""
        import json as _json
        eid = ev.get('event_id')
        if not eid:
            return False
        try:
            self.conn.execute(
                "INSERT INTO incoming_events "
                "(event_id, device_id, device_name, event_type, shooter_alias, stage_number, payload) "
                "VALUES (?,?,?,?,?,?,?)",
                (eid, ev.get('device_id'), ev.get('device_name'), ev.get('type'),
                 ev.get('shooter_alias'), ev.get('stage_number'), _json.dumps(ev)))
            self.conn.commit()
            return True
        except sqlite3.IntegrityError:
            # UNIQUE violation -> already seen
            return False

    def touchDevice(self, ev, ip=None):
        """Upsert a device seen via an incoming event (no ping info)."""
        did = ev.get('device_id')
        if not did:
            return
        self.conn.execute(
            "INSERT INTO sync_devices (device_id, device_name, posse, last_seen, ip_addr) "
            "VALUES (?,?,?,CURRENT_TIMESTAMP,?) "
            "ON CONFLICT(device_id) DO UPDATE SET "
            "  last_seen=CURRENT_TIMESTAMP, "
            "  device_name=COALESCE(excluded.device_name, sync_devices.device_name), "
            "  posse=COALESCE(excluded.posse, sync_devices.posse), "
            "  ip_addr=COALESCE(excluded.ip_addr, sync_devices.ip_addr)",
            (did, ev.get('device_name'), ev.get('posse'), ip))
        self.conn.commit()

    def recordHeartbeat(self, device_id, device_name=None, posse=None, ping_ms=None, ip=None):
        if not device_id:
            return
        self.conn.execute(
            "INSERT INTO sync_devices (device_id, device_name, posse, last_seen, last_ping_at, last_ping_ms, ip_addr) "
            "VALUES (?,?,?,CURRENT_TIMESTAMP,CURRENT_TIMESTAMP,?,?) "
            "ON CONFLICT(device_id) DO UPDATE SET "
            "  last_seen=CURRENT_TIMESTAMP, last_ping_at=CURRENT_TIMESTAMP, "
            "  last_ping_ms=excluded.last_ping_ms, posse=COALESCE(excluded.posse, sync_devices.posse), "
            "  device_name=COALESCE(excluded.device_name, sync_devices.device_name), ip_addr=excluded.ip_addr",
            (device_id, device_name, posse, ping_ms, ip))
        self.conn.commit()

    def getDevices(self):
        return self.conn.execute(
            "SELECT * FROM sync_devices ORDER BY posse, device_name").fetchall()

    def getDevicesWithComms(self):
        """Devices + a live comms_state computed from last_ping_at vs comms_stale_sec."""
        from datetime import datetime, timezone
        stale = int(self.getSetting('comms_stale_sec') or 45)
        rows = self.conn.execute("SELECT * FROM sync_devices ORDER BY posse, device_name").fetchall()
        now = datetime.now(timezone.utc).replace(tzinfo=None)
        out = []
        for r in rows:
            d = dict(r)
            ts = d.get('last_ping_at') or d.get('last_seen')
            age = None
            if ts:
                try:
                    age = int((now - datetime.strptime(ts[:19], '%Y-%m-%d %H:%M:%S')).total_seconds())
                except Exception:
                    age = None
            d['age_sec'] = age
            d['comms_state'] = 'up' if age is not None and age <= stale else (
                'stale' if age is not None and age <= stale * 3 else 'down')
            d['device_label'] = self.friendlyDeviceName(
                d.get('device_id'), d.get('device_name'), d.get('posse'))
            out.append(d)
        return out

    def friendlyDeviceName(self, device_id=None, device_name=None,
                           posse=None, alias=None, match_id=None):
        """Resolve a human-readable device name. Never returns a raw dev-xxxx id."""
        name = (device_name or '').strip()
        if name and not name.startswith('dev-'):
            return name
        if device_id:
            row = self.conn.execute(
                "SELECT device_name, posse FROM sync_devices WHERE device_id=?",
                (device_id,)).fetchone()
            if row:
                rname = (row['device_name'] or '').strip()
                if rname and not rname.startswith('dev-'):
                    return rname
                if posse is None:
                    posse = row['posse']
        if posse is None and alias:
            try:
                q = ("SELECT ms.posse_number FROM match_shooters ms "
                     "JOIN shooters s ON ms.shooter_id = s.shooter_id "
                     "WHERE s.alias = ?")
                params = [alias]
                if match_id:
                    q += " AND ms.match_id = ?"
                    params.append(match_id)
                q += " LIMIT 1"
                row = self.conn.execute(q, params).fetchone()
                if row:
                    posse = row['posse_number']
            except Exception:
                pass
        if posse:
            return 'p%d' % posse
        return '?'

    @retryOnLocked
    def logScoreEntry(self, ev, before, after, match_id=None):
        """Record an applied score event with its exact before/after values.

        `before` is the existing stage_scores row (or None for a new score);
        `after` is the dict of values the event applied. Device name is stored
        friendly (never the raw device id).
        """
        label = self.friendlyDeviceName(
            device_id=ev.get('device_id'), device_name=ev.get('device_name'),
            posse=ev.get('posse'), alias=ev.get('shooter_alias'),
            match_id=match_id)
        b = before or {}
        a = after or {}
        self.conn.execute(
            "INSERT INTO score_entry_log "
            "(event_id, device_id, device_name, shooter_alias, stage_number, "
            " before_time, before_misses, before_penalties, before_bonus, "
            " before_sdq, before_dnf, "
            " after_time, after_misses, after_penalties, after_bonus, "
            " after_sdq, after_dnf) "
            "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (ev.get('event_id'), ev.get('device_id'), label,
             ev.get('shooter_alias'), ev.get('stage_number'),
             b.get('raw_time'), b.get('misses'), b.get('penalties'),
             b.get('bonus'), 1 if b.get('is_sdq') else 0,
             1 if b.get('is_dnf') else 0,
             a.get('raw_time'), a.get('misses'), a.get('penalties'),
             a.get('bonus'), 1 if a.get('is_sdq') else 0,
             1 if a.get('is_dnf') else 0))
        self.conn.commit()

    def getScoreEntryLog(self, limit=100):
        """Newest-first before/after score entries for the collector dashboard."""
        from datetime import datetime, timezone
        try:
            limit = int(limit)
        except Exception:
            limit = 100

        def _fmt_time(t):
            if t is None:
                return None
            try:
                f = float(t)
            except Exception:
                return str(t)
            if f == int(f):
                return str(int(f))
            return ('%.2f' % f).rstrip('0').rstrip('.')

        def _fmt(row, prefix):
            t = row.get(prefix + '_time')
            if t is None:
                return None
            # set_shooter_mdq stores the MDQ sentinel as raw_time=999, sdq=1.
            if row.get(prefix + '_sdq') and t == 999:
                return 'MDQ'
            s = '%s %s %s %s' % (
                _fmt_time(t),
                row.get(prefix + '_misses') or 0,
                row.get(prefix + '_penalties') or 0,
                row.get(prefix + '_bonus') or 0)
            flags = []
            if row.get(prefix + '_sdq'):
                flags.append('SDQ')
            if row.get(prefix + '_dnf'):
                flags.append('DNF')
            if flags:
                s += ' ' + '/'.join(flags)
            return s

        rows = self.conn.execute(
            "SELECT * FROM score_entry_log ORDER BY log_id DESC LIMIT ?",
            (limit,)).fetchall()
        out = []
        for r in rows:
            d = dict(r)
            ts = d.get('created_at')
            try:
                dt = datetime.strptime(str(ts)[:19], '%Y-%m-%d %H:%M:%S')
                dt = dt.replace(tzinfo=timezone.utc).astimezone()
                d['time_local'] = dt.strftime('%Y-%m-%d %H:%M:%S')
                d['clock'] = dt.strftime('%H:%M:%S')
            except Exception:
                d['time_local'] = ts
                d['clock'] = ts
            d['before_text'] = _fmt(d, 'before')
            d['after_text'] = _fmt(d, 'after')
            # Never expose a raw dev-xxxx label.
            if not d.get('device_name') or str(d['device_name']).startswith('dev-'):
                d['device_name'] = self.friendlyDeviceName(
                    d.get('device_id'), d.get('device_name'),
                    alias=d.get('shooter_alias'))
            out.append(d)
        return out

    def incomingCount(self):
        """Total raw inbound events stored (idempotent ingest counter)."""
        row = self.conn.execute("SELECT COUNT(*) FROM incoming_events").fetchone()
        return row[0] if row else 0

    def getLiveFeed(self, match_id=None, limit=300):
        """Unified, newest-first live feed for the public display.

        Merges every score event this device knows about, each tagged with its
        source so entries can be tracked back to the device that produced them:

          * local  - stage_scores written on THIS device (source_device_id
                     IS NULL): a lone/offline tablet shows its own entries, and
                     the master shows scores it entered itself.
          * remote - raw inbound events received from slave tablets, parroted
                     verbatim (raw_time / misses / penalties / bonus / sdq / dnf).

        Remote scores never appear twice: their applied stage_scores carry a
        source_device_id and are therefore excluded from the local side.

        Rows also carry any open audit flag ('under review') matched by
        alias+stage (falling back to alias-only).  Timestamps are stored by
        SQLite as UTC; we convert to local clock and also expose epoch seconds
        so the template can flash just-arrived rows.  Returns plain dicts.
        """
        import json as _json
        from datetime import datetime, timezone
        try:
            limit = int(limit)
        except Exception:
            limit = 300

        def _clock(ts):
            if not ts:
                return None, None
            try:
                dt = datetime.strptime(str(ts)[:19], '%Y-%m-%d %H:%M:%S')
            except Exception:
                return str(ts), None
            dt = dt.replace(tzinfo=timezone.utc).astimezone()  # stored UTC -> local
            return dt.strftime('%H:%M:%S'), int(dt.timestamp())

        # alias -> posse_number for the current match (authoritative roster).
        posse_by_alias = {}
        try:
            q = ("SELECT s.alias AS alias, ms.posse_number AS posse_number "
                 "FROM match_shooters ms JOIN shooters s "
                 "  ON ms.shooter_id = s.shooter_id")
            params = ()
            if match_id:
                q += " WHERE ms.match_id = ?"
                params = (match_id,)
            for r in self.conn.execute(q, params).fetchall():
                posse_by_alias[r['alias']] = r['posse_number']
        except Exception:
            pass

        local_label = self.getDeviceName() or self.getDeviceId() or 'THIS DEVICE'
        feed = []

        # ---- local scores entered on this device ----
        try:
            lq = ("SELECT ss.raw_time, ss.misses, ss.penalties, ss.bonus, "
                  "ss.is_sdq, ss.is_dnf, ss.scored_at, s.alias AS alias, "
                  "st.stage_number AS stage_number, "
                  "COALESCE(ms.is_mdq, 0) AS is_mdq, ms.mdq_stage AS mdq_stage "
                  "FROM stage_scores ss "
                  "JOIN shooters s ON ss.shooter_id = s.shooter_id "
                  "JOIN stages st ON ss.stage_id = st.stage_id "
                  "LEFT JOIN match_shooters ms ON ms.match_id = ss.match_id "
                  "  AND ms.shooter_id = ss.shooter_id "
                  "WHERE ss.source_device_id IS NULL")
            lp = ()
            if match_id:
                lq += " AND ss.match_id = ?"
                lp = (match_id,)
            for r in self.conn.execute(lq, lp).fetchall():
                d = dict(r)
                alias = d.get('alias')
                # An MDQ writes a stage_scores row with is_sdq=1 raw_time=999
                # at the MDQ stage; mark it as MDQ, not SDQ.
                is_mdq = bool(d.get('is_mdq')) and \
                    d.get('mdq_stage') == d.get('stage_number')
                clock, epoch = _clock(d.get('scored_at'))
                feed.append({
                    'src': 'local', 'kind': 'mdq' if is_mdq else 'score',
                    'clock': clock, 'epoch': epoch,
                    'posse_number': posse_by_alias.get(alias),
                    'alias': alias, 'device_label': local_label,
                    'device_id': None,
                    'stage_number': d.get('stage_number'),
                    'raw_time': d.get('raw_time'), 'misses': d.get('misses'),
                    'penalties': d.get('penalties'), 'bonus': d.get('bonus'),
                    'is_sdq': bool(d.get('is_sdq')) and not is_mdq,
                    'is_dnf': bool(d.get('is_dnf')),
                })
        except Exception:
            pass

        # ---- remote inbound events, parroted verbatim ----
        try:
            rows = self.conn.execute(
                "SELECT * FROM incoming_events "
                "ORDER BY received_at DESC, rowid DESC LIMIT ?",
                (limit,)).fetchall()
        except Exception:
            rows = []
        for r in rows:
            d = dict(r)
            try:
                p = _json.loads(d.get('payload') or '{}')
            except Exception:
                p = {}
            if match_id and p.get('match_id') not in (None, match_id):
                continue
            alias = d.get('shooter_alias') or p.get('shooter_alias')
            posse = posse_by_alias.get(alias)
            if posse is None:
                posse = p.get('posse')
            clock, epoch = _clock(d.get('received_at'))
            dev_label = (d.get('device_name') or '').strip()
            if not dev_label or dev_label.startswith('dev-'):
                # Never surface the raw device number on the public display;
                # fall back to the posse-derived name when the slave had no name.
                dev_label = ('p%d' % posse) if posse else '?'
            feed.append({
                'src': 'remote', 'kind': d.get('event_type') or p.get('type'),
                'clock': clock, 'epoch': epoch,
                'posse_number': posse, 'alias': alias,
                'device_label': dev_label,
                'device_id': d.get('device_id'),
                'stage_number': d.get('stage_number'),
                'raw_time': p.get('raw_time'), 'misses': p.get('misses'),
                'penalties': p.get('penalties'), 'bonus': p.get('bonus'),
                'is_sdq': bool(p.get('is_sdq')), 'is_dnf': bool(p.get('is_dnf')),
            })

        # ---- annotate with open audit flags (alias+stage, alias fallback) ----
        by_key, by_alias = {}, {}
        try:
            for f in self.getOpenFlags():
                if f['severity'] not in ('error', 'warn'):
                    continue
                msg = f['message'] or 'under review'
                a, st = f['shooter_alias'], f['stage_number']
                if a and st is not None:
                    by_key.setdefault((a, st), []).append(msg)
                elif a:
                    by_alias.setdefault(a, []).append(msg)
        except Exception:
            pass
        for row in feed:
            msgs = (by_key.get((row['alias'], row['stage_number']))
                    or by_alias.get(row['alias']))
            row['flag'] = msgs[0] if msgs else None
            row['flag_count'] = len(msgs) if msgs else 0

        feed.sort(key=lambda r: (r['epoch'] or 0), reverse=True)
        return feed[:limit]

    # ==================================================================
    # Live-sync: audit flags (Phase 1/3)
    # ==================================================================
    def createFlag(self, rule, severity, ev, message, detail=None):
        import json as _json
        self.conn.execute(
            "INSERT INTO audit_flags "
            "(rule, severity, device_id, device_name, shooter_alias, stage_number, event_id, message, detail) "
            "VALUES (?,?,?,?,?,?,?,?,?)",
            (rule, severity, ev.get('device_id'), ev.get('device_name'),
             ev.get('shooter_alias'), ev.get('stage_number'), ev.get('event_id'),
             message, _json.dumps(detail) if isinstance(detail, (dict, list)) else detail))
        self.conn.commit()

    def getOpenFlags(self, severity=None):
        if severity:
            return self.conn.execute(
                "SELECT * FROM audit_flags WHERE resolved_at IS NULL AND severity=? "
                "ORDER BY created_at DESC", (severity,)).fetchall()
        return self.conn.execute(
            "SELECT * FROM audit_flags WHERE resolved_at IS NULL "
            "ORDER BY created_at DESC").fetchall()

    def resolveFlag(self, flag_id, resolution):
        self.conn.execute(
            "UPDATE audit_flags SET resolved_at=CURRENT_TIMESTAMP, resolution=? WHERE flag_id=?",
            (resolution, flag_id))
        self.conn.commit()

    def getFlag(self, flag_id):
        return self.conn.execute(
            "SELECT * FROM audit_flags WHERE flag_id=?", (flag_id,)).fetchone()

    _NAV_UNSET = object()  # sentinel: "don't update this field"

    def setNavState(self, match_id=_NAV_UNSET, stage=_NAV_UNSET, posse=_NAV_UNSET,
                    shooter_id=_NAV_UNSET, shooter_alias=_NAV_UNSET):
        """Set navigation state in database_metadata (only updates provided fields).
        Pass None to clear a field; omit to leave unchanged."""
        if match_id is not self._NAV_UNSET:
            self.setSetting('nav_match_id', str(match_id) if match_id else '')
        if stage is not self._NAV_UNSET:
            self.setSetting('nav_stage', str(stage) if stage else '1')
        if posse is not self._NAV_UNSET:
            self.setSetting('nav_posse', str(posse) if posse else '1')
        if shooter_id is not self._NAV_UNSET:
            self.setSetting('nav_shooter_id', str(shooter_id) if shooter_id else '')
        if shooter_alias is not self._NAV_UNSET:
            self.setSetting('nav_shooter_alias', shooter_alias or '')

    def mergeFromSlaveDb(self, slave_db_path, match_id):
        """Merge scores from a slave database into this (master) database.
        Returns a report dict with new_shooters, scores_added, conflicts."""
        import shutil

        report = {
            'slave_db': slave_db_path,
            'new_shooters': [],
            'scores_added': 0,
            'conflicts': [],
            'errors': []
        }

        try:
            self.conn.execute("ATTACH DATABASE ? AS slave", (slave_db_path,))

            # 1. Find walk-on shooters (in slave but not in master)
            new_shooters = self.conn.execute("""
                SELECT alias, full_name, sass_number, category, email
                FROM slave.shooters
                WHERE alias NOT IN (SELECT alias FROM main.shooters)
            """).fetchall()

            for s in new_shooters:
                report['new_shooters'].append({
                    'alias': s[0],
                    'full_name': s[1],
                    'sass_number': s[2],
                    'category': s[3]
                })

            # 2. Find scores to merge
            scores = self.conn.execute("""
                SELECT
                    s.alias,
                    st.stage_number,
                    sc.raw_time, sc.misses, sc.penalties, sc.bonus,
                    sc.is_sdq, sc.is_dnf, sc.notes, sc.edit_count
                FROM slave.stage_scores sc
                JOIN slave.shooters s ON sc.shooter_id = s.shooter_id
                JOIN slave.stages st ON sc.stage_id = st.stage_id
                WHERE sc.match_id = (
                    SELECT match_id FROM slave.matches
                    WHERE match_name = (SELECT match_name FROM main.matches WHERE match_id = ?)
                    LIMIT 1
                )
            """, (match_id,)).fetchall()

            for row in scores:
                alias = row[0]
                stage_num = row[1]
                raw_time, misses, penalties, bonus = row[2], row[3], row[4], row[5]
                is_sdq, is_dnf, notes, edit_count = row[6], row[7], row[8], row[9]

                # Resolve master IDs
                master_shooter = self.conn.execute(
                    "SELECT shooter_id FROM main.shooters WHERE alias = ? COLLATE NOCASE",
                    (alias,)
                ).fetchone()

                if not master_shooter:
                    # Shooter not yet imported - will be handled if user accepts walk-ons
                    report['errors'].append(f"Shooter {alias} not in master (walk-on not yet accepted)")
                    continue
                sid = master_shooter[0]

                master_stage = self.conn.execute(
                    "SELECT stage_id FROM main.stages WHERE match_id = ? AND stage_number = ?",
                    (match_id, stage_num)
                ).fetchone()
                if not master_stage:
                    report['errors'].append(f"Stage {stage_num} not found in master")
                    continue
                stid = master_stage[0]

                # Check for existing score in master
                existing = self.get_shooter_stage_score(match_id, sid, stid)

                if existing:
                    # Conflict - same shooter/stage scored in both
                    if is_sdq or is_dnf:
                        st_row = self.conn.execute("SELECT num_shots FROM stages WHERE stage_id = ?", (stid,)).fetchone()
                        num_shots = st_row['num_shots'] if st_row else scoring_rules.DEFAULT_NUM_SHOTS
                        stage_total = scoring_rules.stageTotal(0, isSdq=is_sdq, isDnf=is_dnf, numShots=num_shots)
                    else:
                        stage_total = scoring_rules.stageTotal(raw_time, misses, penalties, bonus or 0)
                    match_vals = (abs(existing['raw_time'] - raw_time) < 0.001 and
                                  existing['misses'] == misses and
                                  existing['penalties'] == penalties and
                                  (existing['bonus'] or 0) == (bonus or 0))
                    if not match_vals:
                        report['conflicts'].append({
                            'alias': alias,
                            'stage_number': stage_num,
                            'master': {
                                'raw_time': existing['raw_time'],
                                'misses': existing['misses'],
                                'penalties': existing['penalties'],
                                'bonus': existing['bonus'] or 0,
                                'stage_total': existing['stage_total'],
                                'is_sdq': existing['is_sdq'],
                                'is_dnf': existing['is_dnf']
                            },
                            'slave': {
                                'raw_time': raw_time,
                                'misses': misses,
                                'penalties': penalties,
                                'bonus': bonus or 0,
                                'stage_total': stage_total,
                                'is_sdq': is_sdq,
                                'is_dnf': is_dnf
                            }
                        })
                else:
                    # No conflict - insert score
                    if is_sdq or is_dnf:
                        st_row = self.conn.execute("SELECT num_shots FROM stages WHERE stage_id = ?", (stid,)).fetchone()
                        num_shots = st_row['num_shots'] if st_row else scoring_rules.DEFAULT_NUM_SHOTS
                        stage_total = scoring_rules.stageTotal(0, isSdq=is_sdq, isDnf=is_dnf, numShots=num_shots)
                    else:
                        stage_total = scoring_rules.stageTotal(raw_time, misses, penalties, bonus or 0)
                    self.score_stage(match_id, sid, stid,
                                    raw_time, misses, penalties, bonus or 0,
                                    is_sdq=is_sdq, is_dnf=is_dnf,
                                    notes=notes, changed_by="Sync", source="sync")
                    report['scores_added'] += 1

            # 3. Check slave posse assignments for walk-on match_shooters
            walkon_roster = self.conn.execute("""
                SELECT s.alias, ms.posse_number, ms.shooting_order
                FROM slave.match_shooters ms
                JOIN slave.shooters s ON ms.shooter_id = s.shooter_id
                WHERE s.alias NOT IN (
                    SELECT s2.alias FROM main.match_shooters mms
                    JOIN main.shooters s2 ON mms.shooter_id = s2.shooter_id
                    WHERE mms.match_id = ?
                )
                AND ms.match_id = (
                    SELECT match_id FROM slave.matches
                    WHERE match_name = (SELECT match_name FROM main.matches WHERE match_id = ?)
                    LIMIT 1
                )
            """, (match_id, match_id)).fetchall()

            for wr in walkon_roster:
                # Store posse info in new_shooters for the review UI
                for ns in report['new_shooters']:
                    if ns['alias'] == wr[0]:
                        ns['posse_number'] = wr[1]
                        ns['shooting_order'] = wr[2]
                        break

            self.conn.execute("DETACH DATABASE slave")

        except Exception as e:
            report['errors'].append(str(e))
            try:
                self.conn.execute("DETACH DATABASE slave")
            except:
                pass

        return report

    def acceptWalkonShooter(self, match_id, alias, full_name=None, sass_number=None,
                            category=None, posse_number=1, shooting_order=0):
        """Add a walk-on shooter from a slave DB into the master"""
        shooter_id = self.add_shooter(alias, full_name, sass_number, category)
        self.add_shooter_to_match(match_id, shooter_id, posse_number, shooting_order)
        return shooter_id

    def applyConflictResolution(self, match_id, alias, stage_number, use_slave_data):
        """Apply conflict resolution - use_slave_data is a dict with slave score values"""
        shooter = self.get_shooter_by_alias(alias)
        if not shooter:
            return False

        stage = self.conn.execute(
            "SELECT stage_id FROM stages WHERE match_id = ? AND stage_number = ?",
            (match_id, stage_number)
        ).fetchone()
        if not stage:
            return False

        self.score_stage(
            match_id, shooter['shooter_id'], stage['stage_id'],
            use_slave_data['raw_time'],
            use_slave_data['misses'],
            use_slave_data['penalties'],
            use_slave_data.get('bonus', 0),
            is_sdq=use_slave_data.get('is_sdq', False),
            is_dnf=use_slave_data.get('is_dnf', False),
            changed_by="Sync-Arbitration"
        )
        return True


# =========================================
# COMMAND LINE INTERFACE
# =========================================

def main():
    """Simple CLI for testing"""
    import cmd
    
    class SASScoringCLI(cmd.Cmd):
        """Command line interface for SASS scoring"""
        
        intro = 'SASS Match Scoring System. Type help or ? to list commands.\n'
        prompt = '(sass) '
        
        def __init__(self):
            super().__init__()
            self.db = SASScoringDB()
            self.current_match_id = None
            
        def do_init(self, arg):
            """Initialize database: init"""
            self.db.init_database()
            print("Database initialized")
            
        def do_import(self, arg):
            """Import CSV: import <filename>"""
            if not arg:
                print("Usage: import <csv_file>")
                return
            try:
                match_id = self.db.import_practiscore_csv(arg)
                self.current_match_id = match_id
                print(f"Imported match_id: {match_id}")
            except Exception as e:
                print(f"Error: {e}")
                
        def do_list(self, arg):
            """List all matches: list"""
            matches = self.db.list_matches()
            print(f"\n{'ID':<5} {'Name':<30} {'Date':<12} {'Stages':<8}")
            print("-" * 60)
            for m in matches:
                print(f"{m['match_id']:<5} {m['match_name']:<30} "
                      f"{m['match_date']:<12} {m['num_stages']:<8}")
                      
        def do_results(self, arg):
            """Show match results: results [match_id]"""
            match_id = int(arg) if arg else self.current_match_id
            if not match_id:
                print("No match selected. Use 'results <match_id>'")
                return
                
            results = self.db.get_match_results(match_id)
            print(f"\n{'Rank':<5} {'Shooter':<25} {'Total':<10} {'M':<5} {'P':<5}")
            print("-" * 55)
            for i, r in enumerate(results, 1):
                print(f"{i:<5} {r['alias']:<25} {r['match_total_time']:<10.2f} "
                      f"{r['match_total_misses']:<5} {r['match_total_penalties']:<5}")
                      
        def do_export(self, arg):
            """Export to CSV: export [match_id]"""
            match_id = int(arg) if arg else self.current_match_id
            if not match_id:
                print("No match selected. Use 'export <match_id>'")
                return
            self.db.export_to_csv(match_id)
            
        def do_quit(self, arg):
            """Exit the program: quit"""
            self.db.close()
            return True
            
        def do_EOF(self, arg):
            """Exit on Ctrl-D"""
            print()
            return self.do_quit(arg)
            
    SASScoringCLI().cmdloop()


if __name__ == '__main__':
    main()
