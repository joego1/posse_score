-- Posse Match Scoring Database Schema
-- SQLite database for scoring cowboy action matches
-- Compatible with Android and desktop Python

-- ============================================
-- MATCHES
-- ============================================

CREATE TABLE matches (
    match_id INTEGER PRIMARY KEY AUTOINCREMENT,
    match_name TEXT NOT NULL,
    match_date TEXT NOT NULL,
    location TEXT,
    match_director TEXT,
    contact_email TEXT,
    contact_phone TEXT,
    num_stages INTEGER,
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
);

-- ============================================
-- SHOOTERS
-- ============================================

CREATE TABLE shooters (
    shooter_id INTEGER PRIMARY KEY AUTOINCREMENT,
    alias TEXT NOT NULL UNIQUE,
    full_name TEXT,
    sass_number TEXT,
    category TEXT,
    email TEXT,
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
);

-- Index for fast alias lookups
CREATE INDEX idx_shooters_alias ON shooters(alias COLLATE NOCASE);

-- ============================================
-- MATCH SHOOTERS (Many-to-Many)
-- ============================================

CREATE TABLE match_shooters (
    match_shooter_id INTEGER PRIMARY KEY AUTOINCREMENT,
    match_id INTEGER NOT NULL,
    shooter_id INTEGER NOT NULL,
    posse_number INTEGER DEFAULT 1,
    shooting_order INTEGER,
    match_total_time REAL DEFAULT 0,
    match_total_misses INTEGER DEFAULT 0,
    match_total_penalties INTEGER DEFAULT 0,
    is_mdq BOOLEAN DEFAULT 0,
    mdq_stage INTEGER,
    mdq_reason TEXT,
    mdq_by TEXT,
    FOREIGN KEY (match_id) REFERENCES matches(match_id) ON DELETE CASCADE,
    FOREIGN KEY (shooter_id) REFERENCES shooters(shooter_id) ON DELETE CASCADE,
    UNIQUE(match_id, shooter_id)
);

CREATE INDEX idx_match_shooters_match ON match_shooters(match_id);
CREATE INDEX idx_match_shooters_posse ON match_shooters(match_id, posse_number);

-- ============================================
-- STAGES
-- ============================================

CREATE TABLE stages (
    stage_id INTEGER PRIMARY KEY AUTOINCREMENT,
    match_id INTEGER NOT NULL,
    stage_number INTEGER NOT NULL,
    stage_name TEXT NOT NULL,
    num_shots INTEGER DEFAULT 24,
    description TEXT,
    FOREIGN KEY (match_id) REFERENCES matches(match_id) ON DELETE CASCADE,
    UNIQUE(match_id, stage_number)
);

CREATE INDEX idx_stages_match ON stages(match_id);

-- ============================================
-- STAGE SCORES
-- ============================================

CREATE TABLE stage_scores (
    score_id INTEGER PRIMARY KEY AUTOINCREMENT,
    match_id INTEGER NOT NULL,
    shooter_id INTEGER NOT NULL,
    stage_id INTEGER NOT NULL,
    raw_time REAL,
    misses INTEGER DEFAULT 0,
    penalties INTEGER DEFAULT 0,
    bonus INTEGER DEFAULT 0,
    stage_total REAL,
    is_sdq BOOLEAN DEFAULT 0,
    is_dnf BOOLEAN DEFAULT 0,
    notes TEXT,
    edit_count INTEGER DEFAULT 0,
    scored_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    FOREIGN KEY (match_id) REFERENCES matches(match_id) ON DELETE CASCADE,
    FOREIGN KEY (shooter_id) REFERENCES shooters(shooter_id) ON DELETE CASCADE,
    FOREIGN KEY (stage_id) REFERENCES stages(stage_id) ON DELETE CASCADE,
    UNIQUE(match_id, shooter_id, stage_id)
);

CREATE INDEX idx_scores_match ON stage_scores(match_id);
CREATE INDEX idx_scores_shooter ON stage_scores(shooter_id);
CREATE INDEX idx_scores_stage ON stage_scores(stage_id);

-- ============================================
-- POSSES
-- ============================================

CREATE TABLE posses (
    posse_id INTEGER PRIMARY KEY AUTOINCREMENT,
    match_id INTEGER NOT NULL,
    posse_number INTEGER NOT NULL,
    posse_name TEXT,
    posse_leader TEXT,
    assistant_leader TEXT,
    FOREIGN KEY (match_id) REFERENCES matches(match_id) ON DELETE CASCADE,
    UNIQUE(match_id, posse_number)
);

-- ============================================
-- CUSTOM CATEGORIES
-- ============================================

CREATE TABLE custom_categories (
    category_id INTEGER PRIMARY KEY AUTOINCREMENT,
    category_name TEXT NOT NULL UNIQUE,
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
);

-- ============================================
-- VIEWS FOR COMMON QUERIES
-- ============================================

-- Complete shooter scores for a match
CREATE VIEW v_match_results AS
SELECT 
    m.match_id,
    m.match_name,
    m.match_date,
    s.shooter_id,
    s.alias,
    s.full_name,
    s.category,
    ms.posse_number,
    ms.shooting_order,
    ms.match_total_time,
    ms.match_total_misses,
    ms.match_total_penalties
FROM matches m
JOIN match_shooters ms ON m.match_id = ms.match_id
JOIN shooters s ON ms.shooter_id = s.shooter_id
ORDER BY ms.match_total_time;

-- Stage results
CREATE VIEW v_stage_results AS
SELECT 
    st.match_id,
    st.stage_number,
    st.stage_name,
    s.shooter_id,
    s.alias,
    sc.raw_time,
    sc.misses,
    sc.penalties,
    sc.bonus,
    sc.stage_total,
    sc.is_sdq,
    sc.is_dnf
FROM stages st
JOIN stage_scores sc ON st.stage_id = sc.stage_id
JOIN shooters s ON sc.shooter_id = s.shooter_id
ORDER BY st.stage_number, sc.stage_total;

-- Posse roster
CREATE VIEW v_posse_roster AS
SELECT 
    m.match_id,
    m.match_name,
    ms.posse_number,
    s.shooter_id,
    s.alias,
    s.full_name,
    ms.shooting_order
FROM matches m
JOIN match_shooters ms ON m.match_id = ms.match_id
JOIN shooters s ON ms.shooter_id = s.shooter_id
ORDER BY ms.posse_number, ms.shooting_order;

-- ============================================
-- TRIGGERS FOR AUTO-UPDATING TOTALS
-- ============================================

-- Update match totals when stage score is inserted
CREATE TRIGGER update_match_totals_insert
AFTER INSERT ON stage_scores
BEGIN
    UPDATE match_shooters
    SET 
        match_total_time = (
            SELECT COALESCE(SUM(stage_total), 0)
            FROM stage_scores
            WHERE match_id = NEW.match_id 
              AND shooter_id = NEW.shooter_id
        ),
        match_total_misses = (
            SELECT COALESCE(SUM(misses), 0)
            FROM stage_scores
            WHERE match_id = NEW.match_id 
              AND shooter_id = NEW.shooter_id
        ),
        match_total_penalties = (
            SELECT COALESCE(SUM(penalties), 0)
            FROM stage_scores
            WHERE match_id = NEW.match_id 
              AND shooter_id = NEW.shooter_id
        )
    WHERE match_id = NEW.match_id 
      AND shooter_id = NEW.shooter_id;
END;

-- Update match totals when stage score is updated
CREATE TRIGGER update_match_totals_update
AFTER UPDATE ON stage_scores
BEGIN
    UPDATE match_shooters
    SET 
        match_total_time = (
            SELECT COALESCE(SUM(stage_total), 0)
            FROM stage_scores
            WHERE match_id = NEW.match_id 
              AND shooter_id = NEW.shooter_id
        ),
        match_total_misses = (
            SELECT COALESCE(SUM(misses), 0)
            FROM stage_scores
            WHERE match_id = NEW.match_id 
              AND shooter_id = NEW.shooter_id
        ),
        match_total_penalties = (
            SELECT COALESCE(SUM(penalties), 0)
            FROM stage_scores
            WHERE match_id = NEW.match_id 
              AND shooter_id = NEW.shooter_id
        )
    WHERE match_id = NEW.match_id 
      AND shooter_id = NEW.shooter_id;
END;

-- Calculate stage total automatically
-- Note: SQLite BEFORE triggers with NEW updates have limitations
-- We'll calculate in application code instead for reliability

-- ============================================
-- METADATA
-- ============================================

CREATE TABLE database_metadata (
    key TEXT PRIMARY KEY,
    value TEXT
);

INSERT INTO database_metadata (key, value) VALUES 
    ('schema_version', '1.0'),
    ('created_date', datetime('now')),
    ('app_name', 'Posse Match Scoring');

-- ============================================
-- SHADOW SHOOTERS (Persistent Shooter Registry)
-- ============================================
-- This table stores shooter data that persists even when all matches are deleted.
-- Used for autocomplete when adding shooters to new matches.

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
);

CREATE INDEX idx_shadow_shooters_alias ON shadow_shooters(alias COLLATE NOCASE);

-- ============================================
-- LIVE SYNC: OUTBOX, DEVICES, EVENTS, FLAGS
-- ============================================
-- Slave-side outbox: score events awaiting delivery to the master collector.
-- Enqueue is local-only and never blocks scoring (decision #1/#10).

CREATE TABLE IF NOT EXISTS sync_outbox (
    outbox_id    INTEGER PRIMARY KEY AUTOINCREMENT,
    event_id     TEXT NOT NULL UNIQUE,          -- stable id, also the dedupe key on the master
    event_type   TEXT NOT NULL,                 -- score | mdq | walkon | meta
    payload      TEXT NOT NULL,                 -- JSON blob (the event body)
    created_at   TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    attempts     INTEGER DEFAULT 0,
    last_error   TEXT,
    delivered_at TIMESTAMP
);
CREATE INDEX IF NOT EXISTS idx_sync_outbox_undelivered
    ON sync_outbox(delivered_at) WHERE delivered_at IS NULL;

-- Device identity + liveness registry (populated on the master from heartbeats/events).
CREATE TABLE IF NOT EXISTS sync_devices (
    device_id    TEXT PRIMARY KEY,
    device_name  TEXT,
    posse        INTEGER,
    first_seen   TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    last_seen    TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    last_ping_at TIMESTAMP,
    last_ping_ms INTEGER,
    ip_addr      TEXT
);

-- Raw inbound events on the master (audit trail + idempotency store).
CREATE TABLE IF NOT EXISTS incoming_events (
    event_id      TEXT PRIMARY KEY,
    device_id     TEXT,
    device_name   TEXT,
    event_type    TEXT,
    shooter_alias TEXT,
    stage_number  INTEGER,
    payload       TEXT,
    received_at   TIMESTAMP DEFAULT CURRENT_TIMESTAMP
);
CREATE INDEX IF NOT EXISTS idx_incoming_alias_stage
    ON incoming_events(shooter_alias, stage_number);

-- Audit flags raised by audit_rules during ingest.
CREATE TABLE IF NOT EXISTS audit_flags (
    flag_id       INTEGER PRIMARY KEY AUTOINCREMENT,
    rule          TEXT NOT NULL,
    severity      TEXT NOT NULL DEFAULT 'warn',  -- warn | error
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
);
CREATE INDEX IF NOT EXISTS idx_audit_flags_open
    ON audit_flags(resolved_at) WHERE resolved_at IS NULL;

-- Collector before/after score log: exact score entry applied per event.
-- before_* are NULL when the event created a new score.
CREATE TABLE IF NOT EXISTS score_entry_log (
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
);
CREATE INDEX IF NOT EXISTS idx_score_entry_log_created
    ON score_entry_log(created_at);
