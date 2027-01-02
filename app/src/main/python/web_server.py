#!/usr/bin/env python3
"""
Posse Match Scoring - Flask Web Server Module
Designed to run in a background thread alongside the CLI.

This module provides a web interface for scoring that runs concurrently
with the command-line interface, sharing the same SQLite database.
"""

from flask import Flask, render_template, request, redirect, url_for, flash, jsonify, send_file, session
from werkzeug.utils import secure_filename
from posse_scoring_db import PosseScoringDB, sanitizeSeedConnection, isValidMatchPin
import scoring_rules
import backup
import os
import sys
import tempfile
import threading
import csv
import json
import hmac
import hashlib
import time
from datetime import datetime, timedelta
import socket
import logging


def _app_tmp_dir(subdir=''):
    """Return a writable temp directory that works on Linux, macOS, Termux and Windows.
    Prefers $HOME (Termux/Linux/macOS) and falls back to the OS temp dir (Windows)."""
    base = os.environ.get('HOME') or os.environ.get('USERPROFILE') or tempfile.gettempdir()
    path = os.path.join(base, '.posse_score_tmp')
    if subdir:
        path = os.path.join(path, subdir)
    try:
        os.makedirs(path, exist_ok=True)
        return path
    except OSError:
        # Fall back to the OS temp dir if HOME isn't writable
        path = os.path.join(tempfile.gettempdir(), 'posse_score', subdir) if subdir else \
               os.path.join(tempfile.gettempdir(), 'posse_score')
        os.makedirs(path, exist_ok=True)
        return path

app = Flask(__name__)

# Suppress Flask/Werkzeug request logging by default (keeps CLI clean)
# Set to logging.INFO to see requests
log = logging.getLogger('werkzeug')
log.setLevel(logging.ERROR)

# Audit log directory
AUDIT_LOG_DIR = "audit_logs"
os.makedirs(AUDIT_LOG_DIR, exist_ok=True)

def _get_downloads_dir():
    """Return a writable Downloads directory, or None.
    Tries Android paths first, then Termux, then common Linux."""
    candidates = [
        '/storage/emulated/0/Download',
        '/sdcard/Download',
        os.path.join(os.environ.get('HOME', ''), 'storage', 'downloads'),
        os.path.join(os.environ.get('HOME', ''), 'Downloads'),
    ]
    for d in candidates:
        if os.path.isdir(d):
            # Verify writable
            try:
                test_file = os.path.join(d, '.posse_test')
                with open(test_file, 'w') as f:
                    f.write('test')
                os.remove(test_file)
                return d
            except (OSError, IOError):
                continue
    return None

def get_audit_log_path(match_name):
    """Get the audit log file path for a match"""
    safe_name = "".join(c if c.isalnum() or c in '-_ ' else '_' for c in match_name)
    date_str = datetime.now().strftime("%Y%m%d")
    return os.path.join(AUDIT_LOG_DIR, f"session_{safe_name}_{date_str}.csv")

def log_score_action(match_name, action, shooter_alias, stage, raw_time=None, 
                     misses=0, penalties=0, bonus=0, is_sdq=False, is_dnf=False,
                     mdq_reason=None, scorer=None):
    """Log a scoring action to the audit file"""
    log_path = get_audit_log_path(match_name)
    file_exists = os.path.exists(log_path)
    
    with open(log_path, 'a', newline='') as f:
        writer = csv.writer(f)
        if not file_exists:
            writer.writerow(['timestamp', 'action', 'shooter_alias', 'stage', 
                           'raw_time', 'misses', 'penalties', 'bonus', 
                           'is_sdq', 'is_dnf', 'mdq_reason', 'scorer'])
        
        writer.writerow([
            datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
            action,
            shooter_alias,
            stage,
            raw_time if raw_time is not None else '',
            misses,
            penalties,
            bonus,
            1 if is_sdq else 0,
            1 if is_dnf else 0,
            mdq_reason or '',
            scorer or ''
        ])

def _get_stable_secret_key():
    # Use CWD (where the database lives) so the key persists across
    # Nuitka standalone runs (__file__ may point to a temp extraction dir).
    key_file = os.path.join(os.getcwd(), '.flask_secret_key')
    try:
        with open(key_file, 'rb') as f:
            key = f.read()
            if len(key) >= 24:
                return key
    except FileNotFoundError:
        pass
    key = os.urandom(24)
    try:
        with open(key_file, 'wb') as f:
            f.write(key)
    except OSError:
        pass
    return key

app.secret_key = _get_stable_secret_key()
# Auth-lite: an unlocked device keeps a persistent cookie (prompted once).
app.permanent_session_lifetime = timedelta(days=365)

# Sync-only mode: when True, only sync/transfer routes are accessible
_sync_only_mode = False

def set_sync_only_mode(enabled):
    """Enable or disable sync-only mode (disables scoring UI)"""
    global _sync_only_mode
    _sync_only_mode = enabled

def is_sync_only_mode():
    """Check if running in sync-only mode"""
    return _sync_only_mode

# Thread-local database connections for concurrent access
db_local = threading.local()
_db_generation = 0  # Incremented when the database file is replaced

def get_db():
    """Get thread-local database connection"""
    if not hasattr(db_local, 'db') or getattr(db_local, 'gen', -1) != _db_generation:
        if hasattr(db_local, 'db'):
            try:
                db_local.db.conn.close()
            except Exception:
                pass
        db_local.db = PosseScoringDB()
        db_local.gen = _db_generation
    return db_local.db

def invalidate_all_db_connections():
    """Force all threads to reconnect to the database on next access"""
    global _db_generation
    _db_generation += 1


def _maybeStageBackup(dbObj):
    """Backup on stage-to-stage transitions when auto_backup_on_stage is on."""
    try:
        backup.backupOnStageChange(dbObj)
    except Exception:
        pass


def _maybeAutoBackup(dbObj, reason='score'):
    """Throttled automatic backup; never break scoring if backup fails."""
    try:
        backup.maybeAutoBackup(dbObj, reason=reason)
    except Exception:
        pass

# Create a property-like object that always returns thread-local db
class ThreadSafeDB:
    """Wrapper that returns thread-local database on every access"""
    def __getattr__(self, name):
        return getattr(get_db(), name)

db = ThreadSafeDB()

def _is_local_request():
    """Check if the request originates from the same device"""
    addr = request.remote_addr
    return addr in ('127.0.0.1', '::1')

def get_session_state():
    """Get scoring state from session (per-browser).
    For local requests, sync navigation state from the database."""
    if _is_local_request():
        nav = get_db().getNavState()
        session['match_id'] = nav['match_id']
        session['stage'] = nav['stage']
        session['posse'] = nav['posse']
        session['shooter_id'] = nav['shooter_id']
        if 'auto_decimal' not in session:
            session['auto_decimal'] = True
        if 'scorer_name' not in session:
            session['scorer_name'] = None
    elif 'match_id' not in session:
        session['match_id'] = None
        session['stage'] = 1
        session['posse'] = 1
        session['shooter_id'] = None
        session['auto_decimal'] = True
        session['scorer_name'] = None
    return session

# Simple state class for template compatibility
class ScoringState:
    def __init__(self, sess):
        self.current_match_id = sess.get('match_id')
        self.current_stage = sess.get('stage', 1)
        self.current_posse = sess.get('posse', 1)
        self.current_shooter_id = sess.get('shooter_id')
        self.auto_decimal = sess.get('auto_decimal', True)
        self.scorer_name = sess.get('scorer_name')

# Legacy compatibility
state = None  # Will be set per-request

# Routes allowed in sync-only mode
_SYNC_ALLOWED_PREFIXES = ('/sync', '/static', '/debug', '/collect', '/collector',
                          '/display', '/unlock', '/logout')
_SYNC_ALLOWED_ENDPOINTS = ('sync_only_index',)

# Live-sync collector blueprint (master ingest + dashboard). Safe to register
# here: collector.py only imports flask/audit_rules at module level and pulls
# get_db/state from web_server lazily inside its view functions.
try:
    import collector as _collector_mod
    app.register_blueprint(_collector_mod.collector)
except Exception as _e:  # pragma: no cover - never block app import
    print(f"collector blueprint registration failed: {_e}")


# ----------------------------------------------------------------------
# Auth lite: optional 4-digit match PIN (set on master, travels via seed)
# ----------------------------------------------------------------------
_PIN_EXEMPT_PATHS = ('/unlock', '/logout', '/api/ping', '/qrcode_page')
_PIN_API_PREFIXES = ('/api/', '/collect/', '/collector', '/sync/')
_PIN_MAX_ATTEMPTS = 5
_PIN_WINDOW_SECONDS = 60
_pin_attempts = {}
_pin_attempts_lock = threading.Lock()


def _getMatchPin():
    """Return the DB's 4-digit match_pin, or None when no PIN is set."""
    try:
        pin = get_db().getSetting('match_pin')
    except Exception:
        return None
    return pin if isValidMatchPin(pin) else None


def _pinRequired():
    return _getMatchPin() is not None


def _pinMatches(required, presented):
    if not required or not presented:
        return False
    return hmac.compare_digest(str(presented), str(required))


def _pinSig(required):
    """Bind an unlock session to the current PIN so changing it re-locks."""
    raw = ('%s:%s' % (required, app.secret_key)).encode('utf-8')
    return hashlib.sha256(raw).hexdigest()[:16]


def _sessionUnlocked(required):
    return bool(session.get('match_unlocked')) and \
        session.get('match_unlock_sig') == _pinSig(required)


def _pinExempt(path):
    if path.startswith('/static/'):
        return True
    if path in _PIN_EXEMPT_PATHS:
        return True
    if path == '/display' or path.startswith('/display/shooter/'):
        return True
    return False


def _outgoingPin(dbObj):
    """PIN this device presents to another point (master_pin overrides seed pin)."""
    for key in ('master_pin', 'match_pin'):
        try:
            v = dbObj.getSetting(key)
        except Exception:
            v = None
        if isValidMatchPin(v):
            return v
    return None


def _pinHeaders(pin):
    return {'X-Match-Pin': pin} if pin else {}


def _safeNext(target):
    if target and target.startswith('/') and not target.startswith('//'):
        return target
    return url_for('index')


def _pinRateLimited(ip):
    now = time.time()
    with _pin_attempts_lock:
        attempts = [t for t in _pin_attempts.get(ip, []) if now - t < _PIN_WINDOW_SECONDS]
        _pin_attempts[ip] = attempts
        return len(attempts) >= _PIN_MAX_ATTEMPTS


def _recordPinFailure(ip):
    now = time.time()
    with _pin_attempts_lock:
        attempts = [t for t in _pin_attempts.get(ip, []) if now - t < _PIN_WINDOW_SECONDS]
        attempts.append(now)
        _pin_attempts[ip] = attempts


def _clearPinFailures(ip):
    with _pin_attempts_lock:
        _pin_attempts.pop(ip, None)


@app.route('/unlock', methods=['GET', 'POST'])
def unlock():
    """Auth-lite PIN prompt (exempt from the gate)."""
    nxt = request.values.get('next') or ''
    required = _getMatchPin()
    if not required:
        return redirect(_safeNext(nxt))
    ip = request.remote_addr or 'unknown'
    error = None
    status = 200
    if request.method == 'POST':
        if _pinRateLimited(ip):
            error = 'Too many attempts. Wait a minute and try again.'
            status = 429
        else:
            pin = (request.form.get('pin') or '').strip()
            if _pinMatches(required, pin):
                session['match_unlocked'] = True
                session['match_unlock_sig'] = _pinSig(required)
                session.permanent = True
                _clearPinFailures(ip)
                return redirect(_safeNext(nxt))
            _recordPinFailure(ip)
            error = 'Incorrect PIN.'
    return render_template('unlock.html', error=error, next=nxt), status


@app.route('/logout', methods=['GET', 'POST'])
def logout():
    """Lock this device again (clears the persistent unlock session)."""
    session.pop('match_unlocked', None)
    session.pop('match_unlock_sig', None)
    if _getMatchPin():
        return redirect(url_for('unlock'))
    return redirect(url_for('index'))


@app.before_request
def before_request():
    """Set up per-request state from session"""
    global state

    # In sync-only mode, block all non-sync routes
    if _sync_only_mode:
        path = request.path
        if path == '/':
            return _sync_only_page()
        if not any(path.startswith(p) for p in _SYNC_ALLOWED_PREFIXES):
            return _sync_only_page()

    # Auth-lite gate: only active when the match DB has a 4-digit match_pin.
    if request.method != 'OPTIONS' and not _pinExempt(request.path):
        required = _getMatchPin()
        if required and not _sessionUnlocked(required):
            if not _pinMatches(required, request.headers.get('X-Match-Pin')):
                is_api = request.path.startswith(_PIN_API_PREFIXES)
                if request.method == 'GET' and not is_api:
                    nxt = request.full_path if request.query_string else request.path
                    return redirect(url_for('unlock', next=nxt))
                return jsonify({'error': 'PIN required'}), 401

    get_session_state()  # Initialize session if needed
    # If device has an assigned posse (slave mode), use it as default
    if session.get('posse', 1) == 1 and session.get('match_id'):
        tdb = get_db()
        assigned = tdb.getAssignedPosse()
        if assigned:
            session['posse'] = assigned
    state = ScoringState(session)

def _sync_only_page():
    """Return a simple page indicating sync-only mode"""
    from flask import make_response
    html = """<!DOCTYPE html>
<html><head><meta charset="UTF-8">
<meta name="viewport" content="width=device-width, initial-scale=1.0">
<title>Posse Score - Sync Only</title>
<style>
body { background: #1a1a2e; color: #eee; font-family: sans-serif; padding: 20px; text-align: center; }
.card { background: #16213e; padding: 20px; border-radius: 8px; max-width: 500px; margin: 40px auto; }
h2 { color: #e94560; }
.btn { display: inline-block; padding: 12px 24px; background: #4CAF50; color: white;
       border-radius: 5px; text-decoration: none; margin: 10px; font-size: 1.1em; }
</style>
</head><body>
<div class="card">
    <h2>📡 Sync-Only Mode</h2>
    <p>This server is running in <strong>sync-only mode</strong> for data transfer.</p>
    <p>Scoring is disabled on this device. Use your tablet's Posse Score app to score.</p>
    <hr style="border-color: #333; margin: 20px 0;">
    <a href="/sync" class="btn">Go to Sync Dashboard</a>
</div>
</body></html>"""
    return make_response(html, 200)

@app.route('/qrcode_page')
def qrcode_page():
    """Show a full-screen QR code for the server's LAN URL"""
    import segno
    import io
    ip = get_local_ip()
    port = request.host.split(':')[-1] if ':' in request.host else '5000'
    server_url = f"http://{ip}:{port}"
    qr = segno.make(server_url)
    buf = io.BytesIO()
    qr.save(buf, kind='svg', scale=10, border=2, dark='#000', light='#fff')
    qr_svg = buf.getvalue().decode('utf-8')
    return render_template('qrcode.html', server_url=server_url, qr_svg=qr_svg, state=state)

@app.route('/debug/db_info')
def debug_db_info():
    """Diagnostic: show database state"""
    tdb = get_db()
    import sqlite3
    info = {
        'db_path': os.path.abspath(tdb.db_path),
        'db_exists': os.path.exists(tdb.db_path),
        'db_size_kb': round(os.path.getsize(tdb.db_path) / 1024, 1) if os.path.exists(tdb.db_path) else 0,
        'wal_exists': os.path.exists(tdb.db_path + '-wal'),
        'generation': _db_generation,
        'thread': threading.current_thread().name,
    }
    try:
        info['tables'] = [r[0] for r in tdb.conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table' ORDER BY name").fetchall()]
        info['match_count'] = tdb.conn.execute("SELECT count(*) FROM matches").fetchone()[0]
        info['matches'] = [dict(r) for r in tdb.conn.execute("SELECT * FROM matches").fetchall()]
        info['session_match_id'] = session.get('match_id')
    except Exception as e:
        info['error'] = str(e)
    return jsonify(info)

@app.route('/')
def index():
    """Home page - match selection"""
    matches = db.list_matches()
    return render_template('index.html', matches=matches, state=state)

@app.route('/set_scorer', methods=['POST'])
def set_scorer():
    """Set scorer name for audit trail"""
    name = request.form.get('name', '').strip()
    if name:
        session['scorer_name'] = name
        flash(f'Scoring as: {name}', 'success')
    return redirect(request.referrer or url_for('index'))

@app.route('/init_db')
def init_db():
    """Initialize database"""
    db.init_database()
    flash('Database initialized', 'success')
    return redirect(url_for('index'))

@app.route('/select_match/<int:match_id>')
def select_match(match_id):
    """Select a match"""
    match = db.get_match(match_id)
    if match:
        session['match_id'] = match_id
        session['stage'] = 1
        session['posse'] = 1
        session['shooter_id'] = None
        if _is_local_request():
            get_db().setNavState(match_id=match_id, stage=1, posse=1,
                                shooter_id=None, shooter_alias=None)
        flash(f"Selected: {match['match_name']}", 'success')
    return redirect(url_for('scoring'))

@app.route('/create_match', methods=['GET', 'POST'])
def create_match():
    """Create a new match manually"""
    if request.method == 'POST':
        match_name = request.form.get('match_name', '').strip()
        match_date = request.form.get('match_date', '').strip()
        num_stages = request.form.get('num_stages', 6, type=int)
        
        if not match_name:
            flash('Match name is required', 'error')
            return redirect(request.url)
        
        try:
            # Create match
            cursor = get_db().conn.execute(
                "INSERT INTO matches (match_name, match_date, num_stages) VALUES (?, ?, ?)",
                (match_name, match_date or None, num_stages)
            )
            match_id = cursor.lastrowid
            
            # Create stages
            for i in range(1, num_stages + 1):
                get_db().conn.execute(
                    "INSERT INTO stages (match_id, stage_number, stage_name) VALUES (?, ?, ?)",
                    (match_id, i, f"Stage {i}")
                )
            
            get_db().conn.commit()
            
            session['match_id'] = match_id
            session['stage'] = 1
            session['posse'] = 1
            if _is_local_request():
                get_db().setNavState(match_id=match_id, stage=1, posse=1,
                                    shooter_id=None, shooter_alias=None)
            flash(f'Created match: {match_name}', 'success')
            return redirect(url_for('manage_match'))
            
        except Exception as e:
            flash(f'Error creating match: {e}', 'error')
    
    from datetime import date
    return render_template('create_match.html', state=state, today=date.today().isoformat())

@app.route('/manage_match')
def manage_match():
    """Manage match - add shooters, edit stages"""
    if not state.current_match_id:
        flash('Please select or create a match first', 'warning')
        return redirect(url_for('index'))
    
    match = db.get_match(state.current_match_id)
    stages = db.get_match_stages(state.current_match_id)
    roster = db.get_posse_roster(state.current_match_id, posse_number=None)
    
    # Group roster by posse
    posses = {}
    for r in roster:
        p = r['posse_number']
        if p not in posses:
            posses[p] = []
        posses[p].append(r)
    
    return render_template('manage_match.html', match=match, stages=stages, posses=posses, state=state)

@app.route('/add_shooter', methods=['POST'])
def add_shooter():
    """Add a shooter to the current match"""
    if not state.current_match_id:
        return redirect(url_for('index'))
    
    alias = request.form.get('alias', '').strip()
    posse = request.form.get('posse', 1, type=int)
    category = request.form.get('category', '').strip() or None
    
    if not alias:
        flash('Shooter alias is required', 'error')
        return redirect(url_for('manage_match'))
    
    try:
        tdb = get_db()
        shooter_id = tdb.registerShooterInMatch(
            state.current_match_id, alias, category=category, posse_number=posse)
        row = tdb.conn.execute(
            "SELECT shooting_order FROM match_shooters WHERE match_id = ? AND shooter_id = ?",
            (state.current_match_id, shooter_id)).fetchone()
        order = row[0] if row else 1
        # Tell the master about a shooter added on a slave (no-op otherwise).
        from tablet_sync import maybe_enqueue_roster
        maybe_enqueue_roster(tdb, state.current_match_id, alias, category=category,
                             posse_number=posse, shooting_order=order)

        flash(f'Added {alias} to Posse {posse}', 'success')
        
    except Exception as e:
        flash(f'Error adding shooter: {e}', 'error')
    
    return redirect(url_for('manage_match'))

@app.route('/change_posse', methods=['POST'])
def change_posse():
    """Move a shooter to a different posse"""
    if not state.current_match_id:
        return redirect(url_for('index'))

    shooter_id = request.form.get('shooter_id', type=int)
    new_posse = request.form.get('new_posse', type=int)
    if not shooter_id or not new_posse:
        flash('Missing shooter or posse number', 'error')
        return redirect(url_for('manage_match'))

    try:
        tdb = get_db()
        tdb.change_shooter_posse(state.current_match_id, shooter_id, new_posse)
        shooter = tdb.conn.execute("SELECT alias FROM shooters WHERE shooter_id = ?", (shooter_id,)).fetchone()
        flash(f"Moved {shooter['alias']} to Posse {new_posse}", 'success')
    except Exception as e:
        flash(f'Error changing posse: {e}', 'error')

    return redirect(url_for('manage_match'))

@app.route('/add_multiple_shooters', methods=['POST'])
def add_multiple_shooters():
    """Add multiple shooters at once"""
    if not state.current_match_id:
        return redirect(url_for('index'))
    
    shooters_text = request.form.get('shooters', '').strip()
    posse = request.form.get('posse', 1, type=int)
    
    if not shooters_text:
        flash('No shooters entered', 'error')
        return redirect(url_for('manage_match'))
    
    # Parse aliases (one per line)
    aliases = [line.strip() for line in shooters_text.split('\n') if line.strip()]
    
    added = 0
    try:
        tdb = get_db()
        from tablet_sync import maybe_enqueue_roster
        
        for alias in aliases:
            was_on_roster = tdb.conn.execute(
                "SELECT 1 FROM match_shooters ms JOIN shooters s ON ms.shooter_id = s.shooter_id "
                "WHERE ms.match_id = ? AND UPPER(s.alias) = UPPER(?)",
                (state.current_match_id, alias)).fetchone()
            shooter_id = tdb.registerShooterInMatch(
                state.current_match_id, alias, posse_number=posse)
            row = tdb.conn.execute(
                "SELECT shooting_order FROM match_shooters WHERE match_id = ? AND shooter_id = ?",
                (state.current_match_id, shooter_id)).fetchone()
            order = row[0] if row else 1
            if not was_on_roster:
                maybe_enqueue_roster(tdb, state.current_match_id, alias,
                                     posse_number=posse, shooting_order=order)
            added += 1
        
        flash(f'Added {added} shooters to Posse {posse}', 'success')
        
    except Exception as e:
        flash(f'Error adding shooters: {e}', 'error')
    
    return redirect(url_for('manage_match'))

def get_usb_csv_files():
    """Find CSV files on mounted USB devices or storage"""
    csv_files = []
    # Common paths for USB/storage on Linux and Termux
    usb_paths = ['/media', '/storage/emulated/0/Download', '/sdcard/Download', '.']
    
    for base_path in usb_paths:
        if not os.path.exists(base_path):
            continue
        for root, dirs, files in os.walk(base_path):
            depth = root.count(os.sep) - base_path.count(os.sep)
            if depth > 2:
                dirs.clear()
                continue
            for f in files:
                if f.lower().endswith('.csv'):
                    full_path = os.path.join(root, f)
                    try:
                        size = os.path.getsize(full_path)
                        csv_files.append({
                            'path': full_path,
                            'name': f,
                            'size': size,
                            'size_kb': round(size / 1024, 1)
                        })
                    except OSError:
                        pass
            if len(csv_files) >= 50:
                break
    return csv_files

@app.route('/import', methods=['GET', 'POST'])
def import_csv():
    """Import CSV"""
    if request.method == 'POST':
        usb_file = request.form.get('usb_file')
        
        if usb_file:
            if not os.path.exists(usb_file):
                flash('File not found', 'error')
                return redirect(request.url)
            filepath = usb_file
            remove_after = False
        elif 'file' in request.files and request.files['file'].filename:
            file = request.files['file']
            # secure_filename strips path separators and unsafe chars
            # (the browser may send "C:\fakepath\foo.csv" on Windows).
            safe_name = secure_filename(file.filename) or 'upload.csv'
            filepath = os.path.join(_app_tmp_dir('uploads'), safe_name)
            file.save(filepath)
            remove_after = True
        else:
            flash('No file selected', 'error')
            return redirect(request.url)
        
        match_name = request.form.get('match_name') or None
        try:
            match_id = db.import_practiscore_csv(filepath, match_name=match_name)
            session['match_id'] = match_id
            if _is_local_request():
                get_db().setNavState(match_id=match_id, stage=1, posse=1,
                                    shooter_id=None, shooter_alias=None)
            flash(f'Imported match ID: {match_id}', 'success')
            return redirect(url_for('scoring'))
        except Exception as e:
            flash(f'Import error: {e}', 'error')
        finally:
            if remove_after and os.path.exists(filepath):
                os.remove(filepath)
    
    usb_files = get_usb_csv_files()
    return render_template('import.html', state=state, usb_files=usb_files)

@app.route('/scoring')
def scoring():
    """Main scoring interface"""
    if not state.current_match_id:
        flash('Please select a match first', 'warning')
        return redirect(url_for('index'))
    
    match = db.get_match(state.current_match_id)
    stages = db.get_match_stages(state.current_match_id)
    roster = db.get_posse_roster(state.current_match_id, state.current_posse)
    
    # Get current stage info
    current_stage_obj = next((s for s in stages if s['stage_number'] == state.current_stage), None)
    
    # Auto-select first unscored shooter if none selected and roster exists
    current_shooter_id = session.get('shooter_id')
    if not current_shooter_id and roster:
        # Find first unscored shooter
        selected_alias = None
        for r in roster:
            if current_stage_obj:
                score = db.get_shooter_stage_score(state.current_match_id, r['shooter_id'], current_stage_obj['stage_id'])
                if not score:
                    current_shooter_id = r['shooter_id']
                    selected_alias = r['alias']
                    session['shooter_id'] = current_shooter_id
                    break
        # If all scored, select first shooter
        if not current_shooter_id and roster:
            current_shooter_id = roster[0]['shooter_id']
            selected_alias = roster[0]['alias']
            session['shooter_id'] = current_shooter_id
        if current_shooter_id and _is_local_request():
            get_db().setNavState(shooter_id=current_shooter_id, shooter_alias=selected_alias)
    
    # Get scores for roster
    roster_with_scores = []
    for i, r in enumerate(roster, 1):
        score = None
        if current_stage_obj:
            score = db.get_shooter_stage_score(state.current_match_id, r['shooter_id'], current_stage_obj['stage_id'])
        roster_with_scores.append({
            'index': i,
            'shooter_id': r['shooter_id'],
            'alias': r['alias'],
            'score': score,
            'is_current': r['shooter_id'] == current_shooter_id
        })
    
    # Count posses - default to [1] if no shooters yet
    all_roster = db.get_posse_roster(state.current_match_id, posse_number=None)
    posses = sorted(set(r['posse_number'] for r in all_roster)) if all_roster else [1]
    
    return render_template('scoring.html', 
                         match=match,
                         stages=stages,
                         roster=roster_with_scores,
                         posses=posses,
                         state=state,
                         current_shooter_id=current_shooter_id)

@app.route('/set_stage/<int:stage_num>')
def set_stage(stage_num):
    """Set current stage"""
    previous_stage = state.current_stage
    session['stage'] = stage_num
    session['shooter_id'] = None
    if _is_local_request():
        get_db().setNavState(stage=stage_num, shooter_id=None, shooter_alias=None)
    if stage_num != previous_stage:
        _maybeStageBackup(db)
    return redirect(url_for('scoring'))

@app.route('/set_posse/<int:posse_num>')
def set_posse(posse_num):
    """Set current posse"""
    session['posse'] = posse_num
    session['shooter_id'] = None
    if _is_local_request():
        get_db().setNavState(posse=posse_num, shooter_id=None, shooter_alias=None)
    # Return to referring page if from manage, otherwise go to scoring
    referrer = request.referrer or ''
    if 'manage_match' in referrer:
        return redirect(url_for('manage_match'))
    return redirect(url_for('scoring'))

@app.route('/select_shooter/<int:shooter_id>')
def select_shooter(shooter_id):
    """Select a shooter for scoring"""
    session['shooter_id'] = shooter_id
    if _is_local_request():
        tdb = get_db()
        shooter = tdb.conn.execute(
            "SELECT alias FROM shooters WHERE shooter_id = ?", (shooter_id,)
        ).fetchone()
        alias = shooter['alias'] if shooter else None
        tdb.setNavState(shooter_id=shooter_id, shooter_alias=alias)
    return redirect(url_for('scoring'))

@app.route('/next_shooter')
def next_shooter():
    """Select next unscored shooter"""
    if not state.current_match_id:
        return redirect(url_for('index'))
    
    stages = db.get_match_stages(state.current_match_id)
    stage = next((s for s in stages if s['stage_number'] == state.current_stage), None)
    if not stage:
        return redirect(url_for('scoring'))
    
    roster = db.get_posse_roster(state.current_match_id, state.current_posse)
    
    # Find first unscored, starting after the current shooter
    start_idx = 0
    current_sid = session.get('shooter_id')
    if current_sid:
        for i, r in enumerate(roster):
            if r['shooter_id'] == current_sid:
                start_idx = i + 1
                break
    
    search_sequence = list(range(start_idx, len(roster))) + list(range(0, start_idx))
    
    found_unscored = False
    for i in search_sequence:
        r = roster[i]
        score = db.get_shooter_stage_score(state.current_match_id, r['shooter_id'], stage['stage_id'])
        if not score:
            session['shooter_id'] = r['shooter_id']
            if _is_local_request():
                get_db().setNavState(shooter_id=r['shooter_id'], shooter_alias=r['alias'])
            found_unscored = True
            break
    
    if not found_unscored:
        # All shooters scored for this stage - check if there's a next stage
        next_stage_num = state.current_stage + 1
        next_stage_obj = next((s for s in stages if s['stage_number'] == next_stage_num), None)
        
        if next_stage_obj:
            flash(f'All shooters scored for Stage {state.current_stage}! Ready for Stage {next_stage_num}?', 'success')
            return redirect(url_for('stage_complete'))
        else:
            flash(f'All shooters scored for Stage {state.current_stage}! This was the final stage.', 'success')
    
    return redirect(url_for('scoring'))

@app.route('/stage_complete')
def stage_complete():
    """Show stage complete page with option to advance"""
    if not state.current_match_id:
        return redirect(url_for('index'))
    
    stages = db.get_match_stages(state.current_match_id)
    next_stage_num = state.current_stage + 1
    next_stage_obj = next((s for s in stages if s['stage_number'] == next_stage_num), None)
    
    return render_template('stage_complete.html', 
                          current_stage=state.current_stage,
                          next_stage=next_stage_num if next_stage_obj else None,
                          state=state)

def _live_enqueue(kind, match_id, alias, stage_number, **vals):
    """Queue a locally-entered score event for the master when in slave mode.

    No-op unless live_sync_mode == 'slave'.  All failures are swallowed so a
    sync hiccup can never break local scoring.
    """
    try:
        tdb = get_db()
        if tdb.getSetting('live_sync_mode') != 'slave':
            return
        from datetime import datetime
        ev = {
            'type': kind,
            'device_id': tdb.getDeviceId(),
            'device_name': tdb.getDeviceName(),
            'posse': tdb.getAssignedPosse(),
            'match_id': match_id,
            'shooter_alias': alias,
            'stage_number': stage_number,
            'ts': datetime.now().isoformat(timespec='seconds'),
        }
        ev.update(vals)
        tdb.enqueueEvent(kind, ev)
    except Exception as e:  # never break scoring on sync failure
        print(f"live_enqueue failed: {e}")


@app.route('/score', methods=['POST'])
def score():
    """Submit a score with conflict detection"""
    if not state.current_match_id:
        return redirect(url_for('index'))
    
    shooter_id = request.form.get('shooter_id', type=int) or session.get('shooter_id')
    if not shooter_id:
        flash('No shooter selected', 'error')
        return redirect(url_for('scoring'))
    
    raw_str = request.form.get('raw_time', '').strip()
    # Handle empty values - default to 0
    misses_str = request.form.get('misses', '').strip()
    penalties_str = request.form.get('penalties', '').strip()
    bonus_str = request.form.get('bonus', '').strip()
    
    # Parse numeric fields with error handling
    try:
        misses = int(misses_str) if misses_str else 0
    except ValueError:
        flash(f'Invalid misses value: {misses_str}', 'error')
        return redirect(url_for('scoring'))
    
    try:
        penalties = int(penalties_str) if penalties_str else 0
    except ValueError:
        flash(f'Invalid penalties value: {penalties_str}', 'error')
        return redirect(url_for('scoring'))
    
    try:
        bonus = int(bonus_str) if bonus_str else 0
    except ValueError:
        flash(f'Invalid bonus value: {bonus_str}', 'error')
        return redirect(url_for('scoring'))
    
    force_overwrite = request.form.get('force_overwrite') == 'yes'
    
    # Cowboy action rules: typically 1 procedural per stage, but a procedural
    # plus a safety is allowed (both 10pt penalties). Warn but allow.
    if penalties > 1:
        flash(f'Note: {penalties} penalties recorded (e.g. procedural + safety).', 'warning')
    
    is_sdq = False
    is_dnf = False
    raw_time = 0.0
    
    if raw_str.upper() == 'SDQ':
        is_sdq = True
        raw_time = 0.0
    elif raw_str.upper() == 'DNF':
        is_dnf = True
        raw_time = 0.0
    else:
        try:
            # Auto-decimal
            if state.auto_decimal and '.' not in raw_str and len(raw_str) > 2:
                raw_str = raw_str[:2] + '.' + raw_str[2:]
            raw_time = float(raw_str)
        except ValueError:
            flash(f'Invalid time: {raw_str}', 'error')
            return redirect(url_for('scoring'))
    
    # Get stage
    stages = db.get_match_stages(state.current_match_id)
    stage = next((s for s in stages if s['stage_number'] == state.current_stage), None)
    if not stage:
        flash('Stage not found', 'error')
        return redirect(url_for('scoring'))
    
    # Get shooter alias for messages
    all_roster = db.get_posse_roster(state.current_match_id, posse_number=None)
    alias = next((r['alias'] for r in all_roster if r['shooter_id'] == shooter_id), 'Unknown')
    
    # Check for existing score (conflict detection)
    existing_score = db.get_shooter_stage_score(state.current_match_id, shooter_id, stage['stage_id'])
    
    if existing_score and not force_overwrite:
        # Score already exists - redirect to conflict page
        session['pending_score'] = {
            'shooter_id': shooter_id,
            'alias': alias,
            'raw_time': raw_time,
            'raw_str': raw_str,
            'misses': misses,
            'penalties': penalties,
            'bonus': bonus,
            'is_sdq': is_sdq,
            'is_dnf': is_dnf,
            'existing': {
                'raw_time': existing_score['raw_time'],
                'misses': existing_score['misses'],
                'penalties': existing_score['penalties'],
                'bonus': existing_score['bonus'],
                'stage_total': existing_score['stage_total']
            }
        }
        return redirect(url_for('score_conflict'))
    
    try:
        # Get scorer name for audit
        scorer = session.get('scorer_name', 'Unknown')
        
        db.score_stage(
            state.current_match_id, shooter_id, stage['stage_id'],
            raw_time, misses, penalties, bonus, is_sdq, is_dnf,
            changed_by=scorer,
            source='web',
            source_ip=request.remote_addr,
            device_id=request.headers.get('X-Device-Id')
        )
        _live_enqueue('score', state.current_match_id, alias, state.current_stage,
                      raw_time=raw_time, misses=misses, penalties=penalties,
                      bonus=bonus, is_sdq=is_sdq, is_dnf=is_dnf)
        _maybeAutoBackup(db, 'score')
        
        total = scoring_rules.stageTotal(raw_time, misses, penalties, bonus)
        if is_sdq or is_dnf:
            num_shots = stage['num_shots'] if stage.get('num_shots') else scoring_rules.DEFAULT_NUM_SHOTS
            total = scoring_rules.dqStageTotal(num_shots)
        
        # Log to audit file
        match = db.get_match(state.current_match_id)
        match_name = match['match_name'] if match else f"match_{state.current_match_id}"
        action = 'SDQ' if is_sdq else ('DNF' if is_dnf else ('UPDATE' if existing_score else 'SCORE'))
        log_score_action(
            match_name=match_name,
            action=action,
            shooter_alias=alias,
            stage=state.current_stage,
            raw_time=raw_time,
            misses=misses,
            penalties=penalties,
            bonus=bonus,
            is_sdq=is_sdq,
            is_dnf=is_dnf,
            scorer=scorer
        )
        
        if existing_score:
            flash(f'Updated {alias}: {total:.2f} (was {existing_score["stage_total"]:.2f})', 'warning')
        else:
            flash(f'Scored {alias}: {total:.2f}', 'success')
        
        # Auto-advance to next shooter in roster order
        roster = db.get_posse_roster(state.current_match_id, state.current_posse)
        current_idx = next((i for i, r in enumerate(roster) if r['shooter_id'] == shooter_id), 0)
        
        # Move to next shooter (or stay on last one)
        if current_idx + 1 < len(roster):
            session['shooter_id'] = roster[current_idx + 1]['shooter_id']
        
        # Check if all shooters are scored for this stage
        all_scored = True
        for r in roster:
            score = db.get_shooter_stage_score(state.current_match_id, r['shooter_id'], stage['stage_id'])
            if not score:
                all_scored = False
                break
        
        if all_scored:
            # All done - go to stage complete page
            return redirect(url_for('stage_complete'))
        
        return redirect(url_for('scoring'))
        
    except Exception as e:
        flash(f'Error: {e}', 'error')
    
    return redirect(url_for('scoring'))

@app.route('/apply_mdq', methods=['POST'])
def apply_mdq():
    """Apply Match Disqualification to a shooter"""
    if not state.current_match_id:
        flash('No match selected', 'error')
        return redirect(url_for('index'))
    
    shooter_id = int(request.form.get('shooter_id', 0))
    reason = request.form.get('mdq_reason', 'Not specified')
    
    if not shooter_id:
        flash('No shooter selected', 'error')
        return redirect(url_for('scoring'))
    
    try:
        scorer = session.get('scorer_name', 'Unknown')
        
        # Get shooter alias for message
        all_roster = db.get_posse_roster(state.current_match_id, posse_number=None)
        alias = next((r['alias'] for r in all_roster if r['shooter_id'] == shooter_id), 'Unknown')
        
        db.set_shooter_mdq(
            state.current_match_id, 
            shooter_id, 
            state.current_stage,
            reason=reason,
            changed_by=scorer
        )
        _live_enqueue('mdq', state.current_match_id, alias, state.current_stage,
                      reason=reason)
        _maybeAutoBackup(db, 'score')
        
        # Log MDQ to audit file
        match = db.get_match(state.current_match_id)
        match_name = match['match_name'] if match else f"match_{state.current_match_id}"
        log_score_action(
            match_name=match_name,
            action='MDQ',
            shooter_alias=alias,
            stage=state.current_stage,
            mdq_reason=reason,
            scorer=scorer
        )
        
        flash(f'MDQ applied to {alias}: {reason}', 'warning')
    except Exception as e:
        flash(f'Error applying MDQ: {e}', 'error')
    
    return redirect(url_for('scoring'))

@app.route('/score_conflict')
def score_conflict():
    """Show conflict resolution page when score already exists"""
    pending = session.get('pending_score')
    if not pending:
        return redirect(url_for('scoring'))
    
    # Compute SDQ/DNF total using formula (num_shots * 5) + 30 for current stage
    stages = db.get_match_stages(state.current_match_id)
    stage = next((s for s in stages if s['stage_number'] == state.current_stage), None)
    num_shots = (stage['num_shots'] if stage and stage.get('num_shots') else scoring_rules.DEFAULT_NUM_SHOTS)
    dq_total = scoring_rules.dqStageTotal(num_shots)
    
    return render_template('score_conflict.html', pending=pending, state=state, dq_total=dq_total)

@app.route('/score_conflict_resolve', methods=['POST'])
def score_conflict_resolve():
    """Resolve score conflict"""
    pending = session.pop('pending_score', None)
    if not pending:
        return redirect(url_for('scoring'))
    
    action = request.form.get('action')
    
    if action == 'overwrite':
        # Resubmit with force flag
        stages = db.get_match_stages(state.current_match_id)
        stage = next((s for s in stages if s['stage_number'] == state.current_stage), None)
        
        scorer = request.form.get('changed_by', '').strip() or session.get('scorer_name', 'Unknown')
        
        try:
            db.score_stage(
                state.current_match_id, pending['shooter_id'], stage['stage_id'],
                pending['raw_time'], pending['misses'], pending['penalties'], 
                pending['bonus'], pending['is_sdq'], pending['is_dnf'],
                changed_by=scorer,
                source='web',
                source_ip=request.remote_addr,
                device_id=request.headers.get('X-Device-Id')
            )
            _live_enqueue('score', state.current_match_id, pending['alias'],
                          state.current_stage, raw_time=pending['raw_time'],
                          misses=pending['misses'], penalties=pending['penalties'],
                          bonus=pending['bonus'], is_sdq=pending['is_sdq'],
                          is_dnf=pending['is_dnf'])
            _maybeAutoBackup(db, 'score')
            
            total = scoring_rules.stageTotal(pending['raw_time'], pending['misses'],
                                             pending['penalties'], pending['bonus'])
            if pending['is_sdq'] or pending['is_dnf']:
                num_shots = stage['num_shots'] if stage.get('num_shots') else scoring_rules.DEFAULT_NUM_SHOTS
                total = scoring_rules.dqStageTotal(num_shots)
            
            # Log overwrite to audit file
            match = db.get_match(state.current_match_id)
            match_name = match['match_name'] if match else f"match_{state.current_match_id}"
            log_score_action(
                match_name=match_name,
                action='OVERWRITE',
                shooter_alias=pending['alias'],
                stage=state.current_stage,
                raw_time=pending['raw_time'],
                misses=pending['misses'],
                penalties=pending['penalties'],
                bonus=pending['bonus'],
                is_sdq=pending['is_sdq'],
                is_dnf=pending['is_dnf'],
                scorer=scorer
            )
            
            flash(f'Overwrote {pending["alias"]}: {total:.2f}', 'warning')
        except Exception as e:
            flash(f'Error: {e}', 'error')
    else:
        flash('Score not changed', 'info')
    
    return redirect(url_for('next_shooter'))

@app.route('/quick_score/<int:shooter_id>')
def quick_score_form(shooter_id):
    """Show quick score form for a specific shooter"""
    session['shooter_id'] = shooter_id
    
    roster = db.get_posse_roster(state.current_match_id, state.current_posse)
    shooter = next((r for r in roster if r['shooter_id'] == shooter_id), None)
    
    return render_template('quick_score.html', shooter=shooter, state=state)

@app.route('/results')
def results():
    """Show match results"""
    if not state.current_match_id:
        flash('Please select a match first', 'warning')
        return redirect(url_for('index'))
    
    match = db.get_match(state.current_match_id)
    results = db.get_match_results(state.current_match_id)
    stages = db.get_match_stages(state.current_match_id)
    
    return render_template('results.html', match=match, results=results, stages=stages, state=state)

@app.route('/stage_results/<int:stage_num>')
def stage_results(stage_num):
    """Show results for a specific stage"""
    if not state.current_match_id:
        return redirect(url_for('index'))
    
    match = db.get_match(state.current_match_id)
    stages = db.get_match_stages(state.current_match_id)
    stage = next((s for s in stages if s['stage_number'] == stage_num), None)
    
    if not stage:
        flash('Stage not found', 'error')
        return redirect(url_for('results'))
    
    stage_results = db.get_stage_results(state.current_match_id, stage_num)
    
    # Add full score details
    results_with_details = []
    for r in stage_results:
        score = db.get_shooter_stage_score(state.current_match_id, r['shooter_id'], stage['stage_id'])
        results_with_details.append({
            'alias': r['alias'],
            'score': score
        })
    
    return render_template('stage_results.html', 
                         match=match, 
                         stage=stage, 
                         results=results_with_details,
                         state=state)

@app.route('/full_results')
def full_results():
    """Show complete match results - summary + all stages"""
    if not state.current_match_id:
        flash('Please select a match first', 'warning')
        return redirect(url_for('index'))
    
    tdb = get_db()
    match = tdb.get_match(state.current_match_id)
    overall_results = tdb.get_match_results(state.current_match_id)
    stages = tdb.get_match_stages(state.current_match_id)
    
    # Get results for each stage
    stage_data = []
    for stage in stages:
        stage_results = tdb.get_stage_results(state.current_match_id, stage['stage_number'])
        results_with_details = []
        for r in stage_results:
            score = tdb.get_shooter_stage_score(state.current_match_id, r['shooter_id'], stage['stage_id'])
            results_with_details.append({
                'alias': r['alias'],
                'score': score
            })
        stage_data.append({
            'stage': stage,
            'results': results_with_details
        })
    
    # Find clean shooters (no misses or penalties for entire match)
    clean_shooters = []
    for r in overall_results:
        if scoring_rules.cleanMatch(r['match_total_misses'], r['match_total_penalties'],
                tdb.shooter_has_dq_or_dnf(state.current_match_id, r['shooter_id'])):
                clean_shooters.append(r['alias'])
    
    # Get audit log (newest first; uses the shared audit query so columns match)
    audit_log = []
    try:
        raw_logs = tdb.get_match_audit_logs(state.current_match_id)
        for row in reversed(raw_logs):
            try:
                prev = json.loads(row['previous_values']) if row.get('previous_values') else None
                new = json.loads(row['new_values']) if row.get('new_values') else None
            except (ValueError, TypeError):
                prev, new = None, None
            audit_log.append({
                'changed_at': row.get('changed_at'),
                'alias': row.get('alias'),
                'stage_number': row.get('stage_number'),
                'changed_by': row.get('changed_by'),
                'old_raw_time': prev.get('raw_time') if prev else None,
                'new_raw_time': new.get('raw_time') if new else None,
            })
        audit_log = audit_log[:50]
    except Exception:
        pass  # Audit table may not exist in older databases
    
    return render_template('full_results.html',
                         match=match,
                         overall_results=overall_results,
                         stage_data=stage_data,
                         clean_shooters=clean_shooters,
                         audit_log=audit_log,
                         state=state)

@app.route('/audit')
def audit_view():
    """Show score audit trail for the current match."""
    if not state.current_match_id:
        flash('Please select a match first', 'warning')
        return redirect(url_for('index'))

    tdb = get_db()
    match = tdb.get_match(state.current_match_id)
    raw_logs = tdb.get_match_audit_logs(state.current_match_id)
    logs = []
    for row in raw_logs:
        entry = dict(row)
        try:
            prev = json.loads(row['previous_values']) if row.get('previous_values') else None
            new = json.loads(row['new_values']) if row.get('new_values') else None
        except (ValueError, TypeError):
            prev, new = None, None

        changes = []
        if prev is None and new is not None:
            changes.append('new: raw=%s M%s P%s B%s total=%.2f' % (
                new.get('raw_time'), new.get('misses'), new.get('penalties'),
                new.get('bonus'), new.get('stage_total') or 0))
        elif prev is not None and new is not None:
            for key, label in (('raw_time', 'Raw'), ('misses', 'M'),
                               ('penalties', 'P'), ('bonus', 'B'),
                               ('is_sdq', 'SDQ'), ('is_dnf', 'DNF'),
                               ('stage_total', 'Total')):
                if str(prev.get(key)) != str(new.get(key)):
                    changes.append('%s: %s -> %s' % (label, prev.get(key), new.get(key)))
        entry['changes'] = ', '.join(changes)
        entry['action'] = entry.get('action') or 'legacy'
        logs.append(entry)

    return render_template('audit.html', match=match, logs=logs, state=state)


@app.route('/export')
def export():
    """Export results to CSV"""
    if not state.current_match_id:
        return redirect(url_for('index'))
    
    try:
        # First write to local working directory (always works)
        output_file = db.export_to_csv(state.current_match_id)
        local_path = os.path.abspath(output_file)
        filename = os.path.basename(local_path)
        
        # Try to copy to Downloads directory
        downloads_dir = _get_downloads_dir()
        if downloads_dir:
            import shutil
            dest = os.path.join(downloads_dir, filename)
            shutil.copy2(local_path, dest)
            flash(f'Exported to Downloads/{filename}', 'success')
            return redirect(url_for('results'))
        
        # No writable Downloads — try Android JS bridge
        return f"""<!DOCTYPE html>
<html><head><meta charset="UTF-8">
<meta name="viewport" content="width=device-width, initial-scale=1.0">
<title>Export</title>
<style>
body {{ background: #1a1a2e; color: #eee; font-family: sans-serif; padding: 20px; }}
.card {{ background: #16213e; padding: 15px; border-radius: 8px; margin: 10px 0; }}
.btn {{ display: inline-block; padding: 10px 20px; background: #e94560; color: white;
        border: none; border-radius: 5px; text-decoration: none; margin: 5px; cursor: pointer; }}
.btn.secondary {{ background: #0f3460; }}
.success {{ color: #4CAF50; }}
.error {{ color: #f44; }}
</style>
</head><body>
<div class="card">
    <h2>Export CSV</h2>
    <p id="status">Saving {filename}...</p>
    <p id="path" style="color: #888; font-size: 0.9em;"></p>
    <a href="{url_for('results')}" class="btn secondary">← Back to Results</a>
</div>
<script>
var status = document.getElementById('status');
var pathEl = document.getElementById('path');
if (typeof Android !== 'undefined' && Android.saveToDownloads) {{
    var ok = Android.saveToDownloads("{local_path}", "{filename}");
    if (ok) {{
        status.innerHTML = '<span class="success">✅ Saved {filename} to Downloads</span>';
        pathEl.textContent = 'File: Downloads/{filename}';
    }} else {{
        status.innerHTML = '<span class="error">⚠ Could not save to Downloads</span>';
        pathEl.textContent = 'File saved locally at: {local_path}';
    }}
}} else {{
    status.innerHTML = 'File exported: {filename}';
    pathEl.textContent = 'Saved to: {local_path}';
}}
</script>
</body></html>"""
    except Exception as e:
        flash(f'Export error: {e}', 'error')
        return redirect(url_for('results'))

@app.route('/export_session')
def export_session():
    """Download the current session audit log"""
    if not state.current_match_id:
        flash('No match selected', 'error')
        return redirect(url_for('index'))
    
    match = db.get_match(state.current_match_id)
    match_name = match['match_name'] if match else f"match_{state.current_match_id}"
    log_path = get_audit_log_path(match_name)
    
    if not os.path.exists(log_path):
        flash('No session log exists yet. Score some shooters first.', 'warning')
        return redirect(url_for('scoring'))
    
    local_path = os.path.abspath(log_path)
    filename = os.path.basename(local_path)
    
    downloads_dir = _get_downloads_dir()
    if downloads_dir:
        import shutil
        dest = os.path.join(downloads_dir, filename)
        shutil.copy2(local_path, dest)
        flash(f'Saved to Downloads/{filename}', 'success')
        return redirect(url_for('results'))
    
    # Fall back to JS bridge with visible feedback
    return f"""<!DOCTYPE html>
<html><head><meta charset="UTF-8">
<meta name="viewport" content="width=device-width, initial-scale=1.0">
<title>Export Session</title>
<style>
body {{ background: #1a1a2e; color: #eee; font-family: sans-serif; padding: 20px; }}
.card {{ background: #16213e; padding: 15px; border-radius: 8px; margin: 10px 0; }}
.btn {{ display: inline-block; padding: 10px 20px; background: #e94560; color: white;
        border: none; border-radius: 5px; text-decoration: none; margin: 5px; cursor: pointer; }}
.btn.secondary {{ background: #0f3460; }}
.success {{ color: #4CAF50; }}
.error {{ color: #f44; }}
</style>
</head><body>
<div class="card">
    <h2>Export Session Log</h2>
    <p id="status">Saving {filename}...</p>
    <p id="path" style="color: #888; font-size: 0.9em;"></p>
    <a href="{url_for('results')}" class="btn secondary">\u2190 Back to Results</a>
</div>
<script>
var status = document.getElementById('status');
var pathEl = document.getElementById('path');
if (typeof Android !== 'undefined' && Android.saveToDownloads) {{
    var ok = Android.saveToDownloads("{local_path}", "{filename}");
    if (ok) {{
        status.innerHTML = '<span class="success">\u2705 Saved {filename} to Downloads</span>';
        pathEl.textContent = 'File: Downloads/{filename}';
    }} else {{
        status.innerHTML = '<span class="error">\u26a0 Could not save to Downloads</span>';
        pathEl.textContent = 'File saved locally at: {local_path}';
    }}
}} else {{
    status.innerHTML = 'File exported: {filename}';
    pathEl.textContent = 'Saved to: {local_path}';
}}
</script>
</body></html>"""

@app.route('/next_stage')
def next_stage():
    """Advance to next stage"""
    if not state.current_match_id:
        return redirect(url_for('index'))
    
    stages = db.get_match_stages(state.current_match_id)
    next_stage_num = state.current_stage + 1
    next_stage_obj = next((s for s in stages if s['stage_number'] == next_stage_num), None)
    
    if next_stage_obj:
        session['stage'] = next_stage_num
        session['shooter_id'] = None
        if _is_local_request():
            get_db().setNavState(stage=next_stage_num, shooter_id=None, shooter_alias=None)
        _maybeStageBackup(db)
        flash(f'Advanced to Stage {next_stage_num}', 'success')
    else:
        flash('Already on final stage', 'info')
    
    return redirect(url_for('scoring'))

# API endpoints for AJAX updates
@app.route('/api/ping')
def api_ping():
    """Simple endpoint to check server connectivity"""
    return jsonify({'status': 'online', 'match_id': state.current_match_id})

@app.route('/api/score', methods=['POST'])
def api_score():
    """API endpoint for submitting scores (used by offline sync)"""
    if not state.current_match_id:
        return jsonify({'error': 'No match selected'}), 400
    
    data = request.get_json()
    if not data:
        return jsonify({'error': 'No data provided'}), 400
    
    shooter_alias = data.get('shooter_alias', '').strip()
    stage_num = data.get('stage', 0)
    raw_time = data.get('raw_time', 0)
    misses = data.get('misses', 0)
    penalties = data.get('penalties', 0)
    bonus = data.get('bonus', 0)
    is_sdq = data.get('is_sdq', False)
    is_dnf = data.get('is_dnf', False)
    scorer = data.get('scorer', 'offline')
    forceOverwrite = data.get('force_overwrite', False)
    changedBy = data.get('changed_by', '')
    
    # Get shooter by alias
    shooter = db.get_shooter_by_alias(shooter_alias)
    if not shooter:
        return jsonify({'error': f'Shooter not found: {shooter_alias}'}), 404
    
    # Get stage
    stages = db.get_match_stages(state.current_match_id)
    stage = next((s for s in stages if s['stage_number'] == stage_num), None)
    if not stage:
        return jsonify({'error': f'Stage {stage_num} not found'}), 404
    
    # Check for existing score
    existing = db.get_shooter_stage_score(state.current_match_id, shooter['shooter_id'], stage['stage_id'])
    if existing and not forceOverwrite:
        return jsonify({
            'conflict': True,
            'alias': shooter_alias,
            'existing': {
                'raw_time': existing['raw_time'],
                'misses': existing['misses'],
                'penalties': existing['penalties'],
                'bonus': existing['bonus'],
                'stage_total': existing['stage_total']
            }
        }), 409
    
    try:
        db.score_stage(
            state.current_match_id, shooter['shooter_id'], stage['stage_id'],
            float(raw_time), int(misses), int(penalties), int(bonus),
            is_sdq, is_dnf,
            changed_by=changedBy or scorer,
            source='web',
            source_ip=request.remote_addr,
            device_id=request.headers.get('X-Device-Id')
        )

        # Live-sync: queue this score for the master when this tablet is a
        # slave.  No-op in any other mode; failures are swallowed internally.
        _live_enqueue('score', state.current_match_id, shooter_alias, stage_num,
                      raw_time=float(raw_time), misses=int(misses),
                      penalties=int(penalties), bonus=int(bonus),
                      is_sdq=is_sdq, is_dnf=is_dnf)
        _maybeAutoBackup(db, 'score')

        # Log to audit file
        match = db.get_match(state.current_match_id)
        match_name = match['match_name'] if match else f"match_{state.current_match_id}"
        action = 'SDQ' if is_sdq else ('DNF' if is_dnf else ('OVERWRITE' if existing else 'SCORE'))
        log_score_action(
            match_name=match_name,
            action=action,
            shooter_alias=shooter_alias,
            stage=stage_num,
            raw_time=raw_time,
            misses=misses,
            penalties=penalties,
            bonus=bonus,
            is_sdq=is_sdq,
            is_dnf=is_dnf,
            scorer=changedBy or scorer
        )
        
        total = scoring_rules.stageTotal(raw_time, int(misses), int(penalties), int(bonus))
        if is_sdq or is_dnf:
            num_shots = stage['num_shots'] if stage.get('num_shots') else scoring_rules.DEFAULT_NUM_SHOTS
            total = scoring_rules.dqStageTotal(num_shots)
            
        return jsonify({'success': True, 'total': total, 'alias': shooter_alias})
    except Exception as e:
        return jsonify({'error': str(e)}), 500

@app.route('/api/roster')
def api_roster():
    """Get current roster with scores as JSON"""
    if not state.current_match_id:
        return jsonify({'error': 'No match selected'})
    
    stages = db.get_match_stages(state.current_match_id)
    stage = next((s for s in stages if s['stage_number'] == state.current_stage), None)
    roster = db.get_posse_roster(state.current_match_id, state.current_posse)
    
    data = []
    for i, r in enumerate(roster, 1):
        score = None
        if stage:
            score_data = db.get_shooter_stage_score(state.current_match_id, r['shooter_id'], stage['stage_id'])
            if score_data:
                score = {
                    'raw': score_data['raw_time'],
                    'misses': score_data['misses'],
                    'penalties': score_data['penalties'],
                    'bonus': score_data['bonus'],
                    'total': score_data['stage_total']
                }
        
        data.append({
            'index': i,
            'shooter_id': r['shooter_id'],
            'alias': r['alias'],
            'score': score
        })
    
    return jsonify(data)


@app.route('/set_email_config', methods=['POST'])
def set_email_config():
    """Set email credentials, persisted in database for future sessions"""
    emailUser = request.form.get('email_user', '').strip()
    emailPassword = request.form.get('email_password', '').strip()
    
    if not emailUser or not emailPassword:
        flash('Both email address and password are required', 'error')
    else:
        os.environ['EMAIL_USER'] = emailUser
        os.environ['EMAIL_PASSWORD'] = emailPassword
        tdb = get_db()
        tdb.setSetting('email_user', emailUser)
        tdb.setSetting('email_password', emailPassword)
        flash(f'Email configured: {emailUser}', 'success')
    
    return redirect(url_for('send_results'))

@app.route('/send_results', methods=['GET', 'POST'])
def send_results():
    """Email match results to participants"""
    if not state.current_match_id:
        flash('Please select a match first', 'warning')
        return redirect(url_for('index'))
    
    import smtplib
    import time as _time
    from email.mime.multipart import MIMEMultipart
    from email.mime.text import MIMEText
    from email.mime.base import MIMEBase
    from email import encoders
    
    tdb = get_db()
    match = tdb.get_match(state.current_match_id)
    results = tdb.get_match_results(state.current_match_id)
    stages = tdb.get_match_stages(state.current_match_id)
    
    # Build recipient list
    roster = tdb.get_posse_roster(state.current_match_id, posse_number=None)
    recipients = []
    for r in roster:
        alias = r['alias']
        email = None
        shooter = tdb.get_shooter(r['shooter_id'])
        if shooter and shooter.get('email'):
            email = shooter['email']
        else:
            shadow = tdb.get_shadow_shooter_by_alias(alias)
            if shadow and shadow.get('email'):
                email = shadow['email']
        if email:
            recipients.append((alias, email))
    
    if request.method == 'GET':
        emailUser = os.environ.get('EMAIL_USER', '')
        if not emailUser:
            savedUser = tdb.getSetting('email_user')
            savedPass = tdb.getSetting('email_password')
            if savedUser and savedPass:
                os.environ['EMAIL_USER'] = savedUser
                os.environ['EMAIL_PASSWORD'] = savedPass
                emailUser = savedUser
        return render_template('send_results.html',
                             match=match,
                             results=results,
                             recipients=recipients,
                             email_configured=bool(emailUser),
                             email_user=emailUser,
                             state=state)
    
    # POST - send emails
    senderEmail = os.environ.get('EMAIL_USER')
    senderPassword = os.environ.get('EMAIL_PASSWORD')
    
    if not senderEmail or not senderPassword:
        flash('EMAIL_USER and EMAIL_PASSWORD environment variables must be set', 'error')
        return redirect(url_for('send_results'))
    
    if not recipients:
        flash('No participants have email addresses', 'error')
        return redirect(url_for('send_results'))
    
    if not results:
        flash('No scores recorded yet', 'error')
        return redirect(url_for('send_results'))
    
    # Generate summary text for email body
    summaryLines = []
    summaryLines.append("=" * 65)
    summaryLines.append(f"  {match['match_name']}")
    summaryLines.append(f"  Date: {match['match_date']}    Stages: {len(stages)}")
    summaryLines.append("=" * 65)
    summaryLines.append("")
    summaryLines.append("OVERALL STANDINGS")
    summaryLines.append("-" * 65)
    summaryLines.append(f"{'Rank':<5} {'Shooter':<22} {'Total':>9} {'Misses':>7} {'Proc':>5}")
    summaryLines.append("-" * 65)
    for rank, r in enumerate(results, 1):
        alias = r['alias'][:21]
        total = f"{r['match_total_time']:.2f}"
        summaryLines.append(f"{rank:<5} {alias:<22} {total:>9} {r['match_total_misses']:>7} {r['match_total_penalties']:>5}")
    summaryLines.append("-" * 65)
    
    cleanShooters = []
    for r in results:
        if scoring_rules.cleanMatch(r['match_total_misses'], r['match_total_penalties'],
                tdb.shooter_has_dq_or_dnf(state.current_match_id, r['shooter_id'])):
                cleanShooters.append(r['alias'])
    if cleanShooters:
        summaryLines.append("")
        summaryLines.append("CLEAN SHOOTERS (No Misses or Penalties)")
        summaryLines.append("-" * 40)
        for a in cleanShooters:
            summaryLines.append(f"  {a}")
        summaryLines.append(f"Total: {len(cleanShooters)} clean shooter(s)")
    summaryLines.append("")
    summaryLines.append("Full stage-by-stage results attached.")
    summaryLines.append("")
    summaryLines.append("Thank you for participating!")
    summaryText = '\n'.join(summaryLines)
    
    # Generate full results for attachment
    fullLines = []
    fullLines.append("=" * 78)
    fullLines.append(f"  {match['match_name']}")
    fullLines.append(f"  Date: {match['match_date']}    Stages: {len(stages)}")
    fullLines.append("=" * 78)
    fullLines.append("")
    fullLines.append("OVERALL STANDINGS")
    fullLines.append("-" * 78)
    fullLines.append(f"{'Rank':<5} {'Shooter':<22} {'Posse':<6} {'Total':>9} {'Misses':>7} {'Proc':>5}")
    fullLines.append("-" * 78)
    for rank, r in enumerate(results, 1):
        alias = r['alias'][:21]
        total = f"{r['match_total_time']:.2f}"
        fullLines.append(f"{rank:<5} {alias:<22} {r['posse_number']:<6} {total:>9} {r['match_total_misses']:>7} {r['match_total_penalties']:>5}")
    fullLines.append("")
    fullLines.append("")
    fullLines.append("STAGE RESULTS")
    fullLines.append("-" * 78)
    for stage in stages:
        fullLines.append("")
        fullLines.append(f"Stage {stage['stage_number']}: {stage['stage_name'] or ''}")
        fullLines.append(f"{'Rank':<5} {'Shooter':<22} {'Raw':>8} {'M':>3} {'P':>3} {'B':>3} {'Total':>9}")
        fullLines.append("-" * 58)
        stageResults = tdb.get_stage_results(state.current_match_id, stage['stage_number'])
        for rank, sr in enumerate(stageResults, 1):
            score = tdb.get_shooter_stage_score(state.current_match_id, sr['shooter_id'], stage['stage_id'])
            if score:
                a = sr['alias'][:21]
                if score.get('is_sdq'):
                    rawStr = "SDQ"
                elif score.get('is_dnf'):
                    rawStr = "DNF"
                else:
                    rawStr = f"{score['raw_time']:.2f}"
                totalStr = f"{score['stage_total']:.2f}"
                fullLines.append(f"{rank:<5} {a:<22} {rawStr:>8} {score['misses']:>3} {score['penalties']:>3} {score['bonus']:>3} {totalStr:>9}")
    if cleanShooters:
        fullLines.append("")
        fullLines.append("")
        fullLines.append("CLEAN SHOOTERS (No Misses or Penalties)")
        fullLines.append("-" * 40)
        for a in cleanShooters:
            fullLines.append(f"  {a}")
        fullLines.append(f"Total: {len(cleanShooters)} clean shooter(s)")
    fullLines.append("")
    fullLines.append("=" * 78)
    fullLines.append(f"  Generated: {datetime.now().strftime('%Y-%m-%d %H:%M')}")
    fullLines.append("=" * 78)
    fullText = '\n'.join(fullLines)
    
    subject = f"Match Results: {match['match_name']}, {match['match_date']}"
    safeName = match['match_name'].replace(' ', '_').replace('/', '-')
    attachmentName = f"{safeName}_results.txt"
    
    try:
        server = smtplib.SMTP("smtp.gmail.com", 587)
        server.starttls()
        server.login(senderEmail, senderPassword)
        
        sentCount = 0
        failed = []
        
        for alias, email in recipients:
            try:
                msg = MIMEMultipart()
                msg['From'] = senderEmail
                msg['To'] = email
                msg['Subject'] = subject
                msg.attach(MIMEText(summaryText, 'plain'))
                
                attachment = MIMEBase('text', 'plain')
                attachment.set_payload(fullText.encode('utf-8'))
                encoders.encode_base64(attachment)
                attachment.add_header(
                    'Content-Disposition',
                    f'attachment; filename="{attachmentName}"'
                )
                msg.attach(attachment)
                
                server.send_message(msg)
                sentCount += 1
                _time.sleep(2)
            except Exception as e:
                failed.append((alias, email, str(e)))
        
        server.quit()
        
        if failed:
            failedList = ", ".join(f"{a} <{e}>" for a, e, _ in failed)
            flash(f'Sent {sentCount}/{len(recipients)}. Failed: {failedList}', 'warning')
        else:
            flash(f'Successfully sent results to {sentCount} recipient(s)', 'success')
        
    except smtplib.SMTPAuthenticationError as e:
        flash('Gmail rejected the login. You must use a 16-character Google App '
              'Password (not your normal Gmail password). Turn on 2-Step '
              'Verification, create one at myaccount.google.com/apppasswords, '
              'then save it here again. See docs/EMAIL_SETUP.md. (%s)' % e, 'error')
    except Exception as e:
        flash(f'Email error: {e}', 'error')
    
    return redirect(url_for('send_results'))


@app.route('/print_results')
@app.route('/print_results/<mode>')
def print_results(mode='summary'):
    """Print-friendly results page for thermal printers"""
    if not state.current_match_id:
        flash('Please select a match first', 'warning')
        return redirect(url_for('index'))
    
    tdb = get_db()
    match = tdb.get_match(state.current_match_id)
    results = tdb.get_match_results(state.current_match_id)
    stages = tdb.get_match_stages(state.current_match_id)
    
    # Get stage data for full mode
    stage_data = []
    if mode == 'full':
        for stage in stages:
            stage_results = tdb.get_stage_results(state.current_match_id, stage['stage_number'])
            results_with_scores = []
            for r in stage_results:
                score = tdb.get_shooter_stage_score(state.current_match_id, r['shooter_id'], stage['stage_id'])
                results_with_scores.append({
                    'alias': r['alias'],
                    'score': score
                })
            stage_data.append({
                'stage': stage,
                'results': results_with_scores
            })
    
    # Find clean shooters
    clean_shooters = []
    for r in results:
        if scoring_rules.cleanMatch(r['match_total_misses'], r['match_total_penalties'],
                tdb.shooter_has_dq_or_dnf(state.current_match_id, r['shooter_id'])):
                clean_shooters.append(r['alias'])
    
    return render_template('print_results.html',
                         match=match,
                         results=results,
                         stages=stages,
                         stage_data=stage_data,
                         clean_shooters=clean_shooters,
                         mode=mode,
                         now=datetime.now().strftime("%Y-%m-%d %H:%M"),
                         state=state)

@app.route('/bt_print/<mode>')
@app.route('/bt_print')
def bt_print(mode='summary'):
    """Send results directly to Bluetooth thermal printer"""
    if not state.current_match_id:
        flash('Please select a match first', 'warning')
        return redirect(url_for('index'))
    
    try:
        from bt_print_server import (
            load_config, format_results_escpos, send_to_printer,
            queue_print_job
        )
    except ImportError:
        flash('Bluetooth print module not available', 'error')
        return redirect(url_for('print_results', mode=mode))
    
    config = load_config()
    if not config.get('mac_address'):
        flash('Bluetooth printer not configured. Run bt_setup in CLI.', 'error')
        return redirect(url_for('print_results', mode=mode))
    
    tdb = get_db()
    match = tdb.get_match(state.current_match_id)
    results = tdb.get_match_results(state.current_match_id)
    stages_db = tdb.get_match_stages(state.current_match_id)
    
    # Build stage data for full mode
    stage_data = None
    if mode == 'full':
        stage_data = []
        for stage in stages_db:
            stage_results = tdb.get_stage_results(state.current_match_id, stage['stage_number'])
            results_with_scores = []
            for r in stage_results:
                score = tdb.get_shooter_stage_score(state.current_match_id, r['shooter_id'], stage['stage_id'])
                results_with_scores.append({
                    'alias': r['alias'],
                    'score': score
                })
            stage_data.append({
                'stage': stage,
                'results': results_with_scores
            })
    
    # Find clean shooters
    clean_shooters = []
    for r in results:
        if scoring_rules.cleanMatch(r['match_total_misses'], r['match_total_penalties'],
                tdb.shooter_has_dq_or_dnf(state.current_match_id, r['shooter_id'])):
                clean_shooters.append(r['alias'])
    
    # Format ESC/POS data
    escpos_data = format_results_escpos(
        match, results,
        stages=stage_data,
        mode=mode,
        clean_shooters=clean_shooters
    )
    
    # Try to send directly
    success, msg = send_to_printer(escpos_data, config)
    
    if success:
        flash(f'Printed to {config["printer_name"]}!', 'success')
    else:
        # Queue the job for later
        queue_print_job(escpos_data, match['match_name'])
        flash(f'Print queued. Printer may be off or out of range. Error: {msg}', 'warning')
    
    return redirect(url_for('print_results', mode=mode))

@app.route('/download_print_file')
def download_print_file():
    """Download results as a text file formatted for thermal printing"""
    if not state.current_match_id:
        return redirect(url_for('index'))
    
    tdb = get_db()
    match = tdb.get_match(state.current_match_id)
    results = tdb.get_match_results(state.current_match_id)
    
    # Generate thermal-formatted text (32 chars wide)
    W = 32
    lines = []
    
    lines.append("=" * W)
    lines.append(match['match_name'][:W].center(W))
    lines.append(match['match_date'].center(W))
    lines.append("=" * W)
    lines.append("")
    lines.append("OVERALL STANDINGS")
    lines.append("-" * W)
    lines.append(f"{'Rk':<3}{'Shooter':<17}{'Time':>7}{'M':>3}{'P':>2}")
    lines.append("-" * W)
    
    for rank, r in enumerate(results, 1):
        alias = r['alias'][:16]
        total = f"{r['match_total_time']:.2f}"
        lines.append(f"{rank:<3}{alias:<17}{total:>7}{r['match_total_misses']:>3}{r['match_total_penalties']:>2}")
    
    lines.append("-" * W)
    lines.append(f"Total: {len(results)} shooters")
    lines.append("")
    lines.append("=" * W)
    
    content = "\n".join(lines)
    safe_name = match['match_name'].replace(' ', '_').replace('/', '-')
    filename = f"{safe_name}_results.txt"
    
    # Write locally first
    tmp_dir = _app_tmp_dir('print_files')
    local_path = os.path.join(tmp_dir, filename)
    with open(local_path, 'w') as f:
        f.write(content)
    
    downloads_dir = _get_downloads_dir()
    if downloads_dir:
        import shutil
        dest = os.path.join(downloads_dir, filename)
        shutil.copy2(local_path, dest)
        flash(f'Saved to Downloads/{filename}', 'success')
        return redirect(url_for('print_results'))
    
    # Fall back to JS bridge with visible feedback
    return f"""<!DOCTYPE html>
<html><head><meta charset="UTF-8">
<meta name="viewport" content="width=device-width, initial-scale=1.0">
<title>Download Print File</title>
<style>
body {{ background: #1a1a2e; color: #eee; font-family: sans-serif; padding: 20px; }}
.card {{ background: #16213e; padding: 15px; border-radius: 8px; margin: 10px 0; }}
.btn {{ display: inline-block; padding: 10px 20px; background: #e94560; color: white;
        border: none; border-radius: 5px; text-decoration: none; margin: 5px; cursor: pointer; }}
.btn.secondary {{ background: #0f3460; }}
.success {{ color: #4CAF50; }}
.error {{ color: #f44; }}
</style>
</head><body>
<div class="card">
    <h2>Download Print File</h2>
    <p id="status">Saving {filename}...</p>
    <p id="path" style="color: #888; font-size: 0.9em;"></p>
    <a href="{url_for('print_results')}" class="btn secondary">\u2190 Back</a>
</div>
<script>
var status = document.getElementById('status');
var pathEl = document.getElementById('path');
if (typeof Android !== 'undefined' && Android.saveToDownloads) {{
    var ok = Android.saveToDownloads("{local_path}", "{filename}");
    if (ok) {{
        status.innerHTML = '<span class="success">\u2705 Saved {filename} to Downloads</span>';
        pathEl.textContent = 'File: Downloads/{filename}';
    }} else {{
        status.innerHTML = '<span class="error">\u26a0 Could not save to Downloads</span>';
        pathEl.textContent = 'File saved locally at: {local_path}';
    }}
}} else {{
    status.innerHTML = 'File exported: {filename}';
    pathEl.textContent = 'Saved to: {local_path}';
}}
</script>
</body></html>"""

@app.route('/share_print_file')
@app.route('/share_print_file/<mode>')
def share_print_file(mode='summary'):
    """Write thermal-formatted results to a file and trigger Android share intent.
    On Android (WebView with Android JS bridge), this opens the share menu
    so the user can pick RawBT or another printer app.
    On non-Android, falls back to file download."""
    if not state.current_match_id:
        flash('Please select a match first', 'warning')
        return redirect(url_for('index'))
    
    tdb = get_db()
    match = tdb.get_match(state.current_match_id)
    results = tdb.get_match_results(state.current_match_id)
    stages = tdb.get_match_stages(state.current_match_id)
    
    W = 32
    lines = []
    
    lines.append("=" * W)
    lines.append(match['match_name'][:W].center(W))
    lines.append(match['match_date'].center(W))
    lines.append("=" * W)
    lines.append("")
    lines.append("OVERALL STANDINGS")
    lines.append("-" * W)
    lines.append(f"{'Rk':<3}{'Shooter':<17}{'Time':>7}{'M':>3}{'P':>2}")
    lines.append("-" * W)
    
    for rank, r in enumerate(results, 1):
        alias = r['alias'][:16]
        total = f"{r['match_total_time']:.2f}"
        lines.append(f"{rank:<3}{alias:<17}{total:>7}{r['match_total_misses']:>3}{r['match_total_penalties']:>2}")
    
    lines.append("-" * W)
    
    if mode == 'full':
        lines.append("")
        lines.append("STAGE RESULTS")
        for stage in stages:
            lines.append("")
            stage_name = f"Stage {stage['stage_number']}"
            lines.append(stage_name.center(W))
            lines.append(f"{'Rk':<3}{'Shooter':<15}{'Raw':>7}{'Tot':>7}")
            lines.append("-" * W)
            stage_results = tdb.get_stage_results(state.current_match_id, stage['stage_number'])
            for rank, sr in enumerate(stage_results, 1):
                score = tdb.get_shooter_stage_score(state.current_match_id, sr['shooter_id'], stage['stage_id'])
                if score:
                    alias = sr['alias'][:14]
                    if score.get('is_sdq'):
                        raw_str = "SDQ"
                    elif score.get('is_dnf'):
                        raw_str = "DNF"
                    else:
                        raw_str = f"{score['raw_time']:.2f}"
                    total_str = f"{score['stage_total']:.2f}"
                    lines.append(f"{rank:<3}{alias:<15}{raw_str:>7}{total_str:>7}")
    
    # Clean shooters
    clean_shooters = []
    for r in results:
        if scoring_rules.cleanMatch(r['match_total_misses'], r['match_total_penalties'],
                tdb.shooter_has_dq_or_dnf(state.current_match_id, r['shooter_id'])):
                clean_shooters.append(r['alias'])
    if clean_shooters:
        lines.append("")
        lines.append("CLEAN SHOOTERS")
        lines.append("-" * W)
        for alias in clean_shooters:
            lines.append(f"  {alias[:28]}")
    
    lines.append("")
    lines.append("=" * W)
    
    content = "\n".join(lines)
    safe_name = match['match_name'].replace(' ', '_').replace('/', '-')
    filename = f"{safe_name}-print.txt"
    
    # Write file to a location accessible by the Android app
    tmp_dir = _app_tmp_dir('print_files')
    filepath = os.path.join(tmp_dir, filename)
    with open(filepath, 'w') as f:
        f.write(content)
    
    # Return a page that calls the Android JS bridge to share,
    # or falls back to download
    return f"""<!DOCTYPE html>
<html><head><meta charset="UTF-8">
<meta name="viewport" content="width=device-width, initial-scale=1.0">
<title>Sharing...</title>
<style>body {{ background: #1a1a2e; color: #eee; font-family: sans-serif; padding: 20px; text-align: center; }}</style>
</head><body>
<p>Opening share menu...</p>
<script>
if (typeof Android !== 'undefined' && Android.shareFile) {{
    Android.shareFile("{filepath}");
    setTimeout(function() {{ window.location.href = "{url_for('print_results', mode=mode)}"; }}, 1000);
}} else {{
    // Not in Android WebView — redirect to file download
    window.location.href = "{url_for('download_print_file')}";
}}
</script>
</body></html>"""


# ---------------------------------------------------------------------------
# Web CLI: interactive command interface that pauses at each input() prompt
# ---------------------------------------------------------------------------
import sys
import io
import queue as _queue
import builtins as _builtins

class WebShellBridge:
    """Runs PosseScoringShell in a background thread, pausing at each input()
    so the browser can supply answers one at a time."""

    def __init__(self):
        from posse_scoring_cmd import PosseScoringShell
        # Create a dedicated db connection for the shell
        # Allow cross-thread use since we serialize access via _bridge_lock
        shell_db = PosseScoringDB()
        shell_db.conn.close()
        import sqlite3
        shell_db.conn = sqlite3.connect(shell_db.db_path, check_same_thread=False)
        shell_db.conn.row_factory = sqlite3.Row
        shell_db.conn.execute('PRAGMA foreign_keys = ON')
        self.shell = PosseScoringShell(db=shell_db)
        self.input_queue = _queue.Queue()
        self.output_pieces = []
        self.output_ready = threading.Event()
        self.waiting_for_input = False
        self.command_running = False

    def submit(self, text):
        """Called from the web route with user text."""
        if self.waiting_for_input:
            # Feed the answer to the blocked input() call
            self.waiting_for_input = False
            self.output_ready.clear()
            self.input_queue.put(text)
            # Wait for command to produce more output, hit another input(), or finish
            self.output_ready.wait(timeout=10)
        else:
            # Start a new command
            self.output_pieces = []
            self.output_ready.clear()
            self.command_running = True
            t = threading.Thread(target=self._run, args=(text,), daemon=True)
            t.start()
            self.output_ready.wait(timeout=120)

        # Collect whatever output was produced
        result = ''.join(self.output_pieces)
        self.output_pieces = []
        return result, self.waiting_for_input

    def _run(self, cmd_text):
        """Execute the command in a background thread with stdout captured."""
        old_stdout = sys.stdout
        old_stdin = sys.stdin
        old_input = _builtins.input
        sys.stdout = self
        _builtins.input = self._web_input

        try:
            if cmd_text:
                self.shell.onecmd(cmd_text)
            else:
                self.shell.emptyline()
        except SystemExit:
            self.output_pieces.append("(quit ignored in web mode)\n")
        except Exception as e:
            self.output_pieces.append(f"Error: {e}\n")
        finally:
            sys.stdout = old_stdout
            sys.stdin = old_stdin
            _builtins.input = old_input
            self.command_running = False
            self.waiting_for_input = False
            self.output_ready.set()

    def _web_input(self, prompt=''):
        """Replacement for input() that pauses and waits for browser response."""
        if prompt:
            self.output_pieces.append(prompt)
        self.waiting_for_input = True
        self.output_ready.set()  # Signal the web route to return with the prompt
        # Block until the browser sends an answer
        try:
            answer = self.input_queue.get(timeout=120)
            # Echo the answer like a real terminal would
            self.output_pieces.append(answer + '\n')
            return answer
        except _queue.Empty:
            self.output_pieces.append('\n')
            return ''

    # -- file-like interface so sys.stdout = self works --
    def write(self, text):
        self.output_pieces.append(text)

    def flush(self):
        pass


_bridge = None
_bridge_lock = threading.Lock()

@app.route('/command')
def command():
    """Command line interface page"""
    return render_template('command.html', state=state)

@app.route('/command', methods=['POST'])
def command_exec():
    """Execute a CLI command or answer an input() prompt."""
    data = request.get_json()
    cmd_text = data.get('cmd', '')

    global _bridge
    with _bridge_lock:
        if _bridge is None:
            _bridge = WebShellBridge()

        bridge = _bridge

        # Sync shell navigation state from database before each command
        bridge.shell._load_nav_from_db()
        bridge.shell._refresh_prompt()

    output, waiting = bridge.submit(cmd_text)

    return jsonify({
        'output': output,
        'prompt': bridge.shell.prompt,
        'waiting': waiting
    })


@app.route('/command_upload', methods=['POST'])
def command_upload():
    """Handle file upload from the command terminal, run a CLI command on it."""
    if 'file' not in request.files or not request.files['file'].filename:
        return jsonify({'output': 'No file selected.\n', 'prompt': '(score) ', 'waiting': False})

    uploaded = request.files['file']
    action = request.form.get('action', 'shadow_load')

    # Save to a temp location. Use secure_filename to strip any path
    # components the browser may include (e.g. "C:\fakepath\foo.csv").
    safe_name = secure_filename(uploaded.filename) or 'upload.dat'
    tmp_dir = _app_tmp_dir('uploads')
    save_path = os.path.join(tmp_dir, safe_name)
    uploaded.save(save_path)

    # Run the CLI command with the saved file path
    global _bridge
    with _bridge_lock:
        if _bridge is None:
            _bridge = WebShellBridge()

    cmd = f"{action} {save_path}"
    output, waiting = _bridge.submit(cmd)

    return jsonify({
        'output': f"> {action} {uploaded.filename}\n{output}",
        'prompt': _bridge.shell.prompt,
        'waiting': waiting
    })


@app.route('/command_complete', methods=['POST'])
def command_complete():
    """Return autocomplete suggestions for the current input."""
    data = request.get_json()
    text = data.get('text', '')

    global _bridge
    with _bridge_lock:
        if _bridge is None:
            _bridge = WebShellBridge()

    db = _bridge.shell.db
    suggestions = []

    # Parse what the user is typing to figure out context
    parts = text.strip().split()
    cmd = parts[0].lower() if parts else ''
    partial = parts[-1] if len(parts) > 1 else ''

    # Commands that autocomplete shooter aliases
    shooter_cmds = ['as', 'add_shooter', 's', 'shooter', 'score', 'sc',
                    'es', 'edit_shooter', 'ds', 'delete_shooter',
                    'rs', 'remove_shooter', 'ms', 'move_shooter',
                    'cp', 'change_posse', 'shadow_delete']

    if cmd in shooter_cmds and len(parts) >= 2:
        # Autocomplete the alias argument
        try:
            matches = db.search_shadow_shooters(partial)
            suggestions = [s['alias'] for s in matches]
            # Also search current match roster
            if _bridge.shell.current_match_id:
                roster = db.get_posse_roster(_bridge.shell.current_match_id, posse_number=None)
                for r in roster:
                    if r['alias'].upper().startswith(partial.upper()) and r['alias'] not in suggestions:
                        suggestions.append(r['alias'])
        except Exception:
            pass
    elif cmd in shooter_cmds and len(parts) == 1 and text.endswith(' '):
        # Show all shadow shooters (user typed command + space)
        try:
            shooters = db.get_all_shadow_shooters()
            suggestions = [s['alias'] for s in shooters[:20]]
        except Exception:
            pass
    elif _bridge.waiting_for_input:
        # If waiting for input and it looks like a shooter name prompt, offer shadow list
        try:
            shooters = db.search_shadow_shooters(text) if text else db.get_all_shadow_shooters()
            suggestions = [s['alias'] for s in shooters[:20]]
        except Exception:
            pass

    return jsonify({'suggestions': suggestions[:15]})


# =========================================
# SYNC / MASTER-SLAVE ROUTES
# =========================================

SYNC_UPLOAD_DIR = "sync_uploads"
os.makedirs(SYNC_UPLOAD_DIR, exist_ok=True)

@app.route('/sync')
def sync_dashboard():
    """Sync dashboard — one role, adapts to solo / master / slave."""
    tdb = get_db()
    role = tdb.getDeviceRole()

    # Migration: older installs predate the per-device live_stream toggle.
    # A slave whose stored live_sync_mode was 'off' keeps live sync off.
    if tdb.getSetting('live_stream') is None and role == 'slave':
        tdb.setSetting('live_stream',
                       'off' if (tdb.getSetting('live_sync_mode') or 'off') == 'off' else 'on')
    live_stream = tdb.getSetting('live_stream') or 'on'

    # Get list of received slave DBs
    received = []
    if os.path.isdir(SYNC_UPLOAD_DIR):
        for f in sorted(os.listdir(SYNC_UPLOAD_DIR)):
            if f.endswith('.db'):
                fpath = os.path.join(SYNC_UPLOAD_DIR, f)
                received.append({
                    'filename': f,
                    'size_kb': round(os.path.getsize(fpath) / 1024, 1),
                    'time': datetime.fromtimestamp(os.path.getmtime(fpath)).strftime("%H:%M:%S")
                })
    
    # Get posse info for the current match
    posses = []
    if state.current_match_id:
        all_roster = tdb.get_posse_roster(state.current_match_id, posse_number=None)
        posse_nums = sorted(set(r['posse_number'] for r in all_roster)) if all_roster else []
        for p in posse_nums:
            count = sum(1 for r in all_roster if r['posse_number'] == p)
            posses.append({'number': p, 'count': count})
    
    return render_template('sync.html', 
                          role=role,
                          received=received,
                          posses=posses,
                          live_mode=tdb.getSetting('live_sync_mode') or 'off',
                          live_stream=live_stream,
                          master_url=_normalize_master_url(tdb.getMasterUrl()) or '',
                          master_pin=tdb.getSetting('master_pin') or '',
                          pin_required=_pinRequired(),
                          device_id=tdb.getDeviceId(),
                          device_name=tdb.getDeviceName(),
                          device_name_custom=tdb.getSetting('device_name') or '',
                          pending=tdb.countPending(),
                          local_ip=get_local_ip(),
                          display_show_flags=tdb.getSetting('display_show_flags') or 'on',
                          state=state)

@app.route('/sync/set_role', methods=['POST'])
def sync_set_role():
    """Set this device's role, posse, master address, name and stream toggle."""
    tdb = get_db()
    role = (request.form.get('role') or '').strip().lower()
    if role not in ('standalone', 'master', 'slave'):
        role = None
    posse = request.form.get('posse', type=int)
    master_url = request.form.get('master_url') if 'master_url' in request.form else None
    device_name = request.form.get('device_name') if 'device_name' in request.form else None
    master_pin = request.form.get('master_pin') if 'master_pin' in request.form else None
    live_stream = None
    if 'live_stream_submitted' in request.form:
        live_stream = 'on' if request.form.get('live_stream') == 'on' else 'off'
    mode = _apply_sync_settings(tdb, role=role, posse=posse,
                                master_url=master_url, live_stream=live_stream,
                                device_name=device_name, master_pin=master_pin)
    if posse:
        session['posse'] = posse
    role_now = tdb.getDeviceRole() or 'standalone'
    flash(f'Device set as {role_now.upper()}' + (f' (Posse {posse})' if posse else ''), 'success')
    return redirect(url_for('sync_dashboard'))

@app.route('/sync/config', methods=['POST'])
def sync_config():
    """Legacy live-sync settings endpoint (kept for back-compat).

    Maps the old live_sync_mode dropdown onto role + live_stream and delegates
    to _apply_sync_settings, the single writer.
    """
    tdb = get_db()
    mode = (request.form.get('live_sync_mode') or '').strip().lower()
    role = None
    live_stream = None
    if mode == 'off':
        live_stream = 'off'
    elif mode == 'slave':
        role, live_stream = 'slave', 'on'
    elif mode == 'master':
        role, live_stream = 'master', 'on'
    master_url = request.form.get('master_url') if 'master_url' in request.form else None
    device_name = request.form.get('device_name') if 'device_name' in request.form else None
    _apply_sync_settings(tdb, role=role, master_url=master_url,
                         live_stream=live_stream, device_name=device_name)
    interval_raw = (request.form.get('live_sync_interval') or '').strip()
    if interval_raw:
        tdb.setSetting('live_sync_interval', interval_raw)
    flash('Live-sync settings saved.', 'success')
    return redirect(url_for('sync_dashboard'))


@app.route('/sync/status')
def sync_status():
    """JSON snapshot of the slave push worker + device identity.

    Fields consumed by the top comms bar: master_reachable, pending, ping_ms.
    """
    import tablet_sync
    tdb = get_db()
    st = dict(tablet_sync.get_state())
    st.update({
        'mode': tdb.getSetting('live_sync_mode') or 'off',
        'role': tdb.getDeviceRole(),
        'live_stream': tdb.getSetting('live_stream') or 'on',
        'master_url': tdb.getMasterUrl(),
        'device_id': tdb.getDeviceId(),
        'device_name': tdb.getDeviceName(),
        'posse': tdb.getAssignedPosse(),
        'pending': tdb.countPending(),
    })
    return _cors_json(st)


def _normalize_master_url(raw):
    """Normalize user input (ip, ip:port, URL) to scheme://host:port."""
    raw = (raw or '').strip().rstrip('/')
    if not raw:
        return None
    if '://' not in raw:
        raw = 'http://' + raw
    from urllib.parse import urlparse
    p = urlparse(raw)
    if not p.hostname:
        return None
    scheme = p.scheme or 'http'
    try:
        port = p.port or 5000
    except ValueError:
        port = 5000
    return f"{scheme}://{p.hostname}:{port}"


def _apply_sync_settings(db, role=None, posse=None, master_url=None,
                         live_stream=None, device_name=None, master_pin=None):
    """Single writer for role/posse/master_url/live_stream + derived live_sync_mode."""
    import tablet_sync
    if role in ('standalone', 'master', 'slave'):
        db.setDeviceRole(role, posse)
    elif posse:
        db.setDeviceRole(db.getDeviceRole() or 'standalone', posse)
    if master_url is not None:
        url = _normalize_master_url(master_url)
        if url:
            db.setMasterUrl(url)
    if live_stream in ('on', 'off'):
        db.setSetting('live_stream', live_stream)
    if device_name is not None:
        db.setDeviceName((device_name or '').strip())
    if master_pin is not None:
        pin = (master_pin or '').strip()
        if pin == '':
            db.setSetting('master_pin', '')
        elif isValidMatchPin(pin):
            db.setSetting('master_pin', pin)
    role_now = db.getDeviceRole() or 'standalone'
    stream_on = (db.getSetting('live_stream') or 'on') != 'off'
    mode = ('slave' if role_now == 'slave' and stream_on else
            'master' if role_now == 'master' else 'off')
    db.setSetting('live_sync_mode', mode)
    tablet_sync.stop_worker()
    if mode == 'slave':
        try:
            interval = int(db.getSetting('live_sync_interval') or 10)
        except (TypeError, ValueError):
            interval = 10
        tablet_sync.start_worker(get_db, interval=interval)
    return mode


def _cors_json(obj):
    from flask import make_response
    resp = make_response(jsonify(obj))
    resp.headers['Access-Control-Allow-Origin'] = '*'
    return resp


@app.route('/sync/retry', methods=['POST'])
def sync_retry():
    """Force an immediate drain attempt of the local outbox."""
    import tablet_sync
    n = tablet_sync.drain_once(get_db)
    flash(f'Retry: {n} event(s) delivered', 'success' if n else 'warning')
    return redirect(url_for('sync_dashboard'))


@app.route('/sync/ping', methods=['POST'])
def sync_ping():
    """One-shot reachability probe against the master (used by CLI diag)."""
    import tablet_sync
    ok = tablet_sync.ping_once(get_db)
    st = tablet_sync.get_state()
    return jsonify({'reachable': ok, 'ping_ms': st.get('ping_ms'),
                    'error': st.get('last_ping_err')})


@app.route('/sync/backup')
def sync_backup():
    """Download a consistent snapshot of the local DB (emergency backup)."""
    import sqlite3
    tdb = get_db()
    tmp_dir = _app_tmp_dir('live_backup')
    tag = tdb.getAssignedPosse() or 'X'
    stamp = datetime.now().strftime('%Y%m%d_%H%M%S')
    db_name = f'posse_backup_{tag}_{stamp}.db'
    db_path = os.path.join(tmp_dir, db_name)
    dst = sqlite3.connect(db_path)
    tdb.conn.backup(dst)
    dst.close()
    return send_file(db_path, as_attachment=True, download_name=db_name)


@app.route('/diag')
def diag():
    """Comms diagnostic page — works on master and slave."""
    try:
        import sync_diag
        text = sync_diag.run_diag(db_getter=get_db).as_text()
    except Exception as e:
        text = f"diag unavailable: {e}"
    return render_template('diag.html', diag_text=text, state=state)


# Settings a slave must NOT inherit from the master's database when it loads a
# seed, and that a slave SHOULD keep across a seed reload (its own identity and
# live-sync wiring).  The strip logic lives in posse_scoring_db so the CLI and
# the web exporter produce identical seeds.
_SEED_STRIP_KEYS = ('live_sync_mode', 'master_url', 'device_id', 'device_name')
_SEED_PRESERVE_KEYS = ('device_id', 'device_name', 'live_sync_mode', 'master_url',
                       'live_sync_interval', 'assigned_posse', 'live_stream')


def _sanitize_seed(seed_conn):
    """Strip master-owned identity/sync settings from a seed copy.

    Delegates to the shared helper used by the CLI `seed` command.
    """
    sanitizeSeedConnection(seed_conn)


def _capture_preserve_settings(db):
    return {k: db.getSetting(k) for k in _SEED_PRESERVE_KEYS}


def _restore_preserve_settings(db, saved):
    """Re-apply this device's own identity/live-sync settings after a seed load."""
    for k, v in (saved or {}).items():
        if v:
            db.setSetting(k, v)


def _restart_worker_if_slave(db):
    import tablet_sync
    tablet_sync.stop_worker()
    if (db.getSetting('live_sync_mode') or 'off') == 'slave':
        try:
            interval = int(db.getSetting('live_sync_interval') or 10)
        except (TypeError, ValueError):
            interval = 10
        tablet_sync.start_worker(get_db, interval=interval)


@app.route('/sync/export_seed')
def sync_export_seed():
    """Export the current database as a seed file for slave tablets"""
    if not state.current_match_id:
        flash('Please select a match first', 'warning')
        return redirect(url_for('sync_dashboard'))
    
    tdb = get_db()
    match = tdb.get_match(state.current_match_id)
    
    import shutil
    import sqlite3

    safe_name = match['match_name'].replace(' ', '_').replace('/', '-')
    seed_filename = f"seed_{safe_name}.db"
    tmp_dir = _app_tmp_dir('seed_exports')
    seed_path = os.path.join(tmp_dir, seed_filename)

    # Use SQLite backup API - works correctly even with other open connections (CLI)
    seed_conn = sqlite3.connect(seed_path)
    tdb.conn.backup(seed_conn)
    
    # Clear scores from the seed copy so slaves start fresh
    seed_conn.execute("DELETE FROM stage_scores")
    seed_conn.execute("UPDATE match_shooters SET match_total_time=0, match_total_misses=0, match_total_penalties=0")
    _sanitize_seed(seed_conn)
    seed_conn.commit()

    # Verify the seed has match data
    match_count = seed_conn.execute("SELECT COUNT(*) FROM matches").fetchone()[0]
    seed_conn.close()

    if match_count == 0:
        flash('ERROR: Seed file has no match data.', 'error')
        return redirect(url_for('sync_dashboard'))
    
    # Try to save to Downloads
    downloads_dir = _get_downloads_dir()
    if downloads_dir:
        dest = os.path.join(downloads_dir, seed_filename)
        shutil.copy2(seed_path, dest)
        flash(f'Seed DB saved to Downloads/{seed_filename}', 'success')
        return redirect(url_for('sync_dashboard'))
    
    return send_file(seed_path, as_attachment=True, download_name=seed_filename)

@app.route('/sync/upload', methods=['POST', 'OPTIONS'])
def sync_upload():
    """Receive a slave database upload"""
    # Handle CORS preflight for cross-device uploads
    if request.method == 'OPTIONS':
        resp = app.make_default_options_response()
        resp.headers['Access-Control-Allow-Origin'] = '*'
        resp.headers['Access-Control-Allow-Methods'] = 'POST, OPTIONS'
        resp.headers['Access-Control-Allow-Headers'] = 'Content-Type, X-Requested-With, X-Match-Pin'
        return resp

    is_ajax = request.headers.get('X-Requested-With') == 'XMLHttpRequest'

    if 'db_file' not in request.files:
        if is_ajax:
            resp = jsonify({'ok': False, 'error': 'No file in request'})
            resp.headers['Access-Control-Allow-Origin'] = '*'
            return resp, 400
        flash('No file uploaded', 'error')
        return redirect(url_for('sync_dashboard'))
    
    f = request.files['db_file']
    if not f.filename:
        if is_ajax:
            resp = jsonify({'ok': False, 'error': 'No file selected'})
            resp.headers['Access-Control-Allow-Origin'] = '*'
            return resp, 400
        flash('No file selected', 'error')
        return redirect(url_for('sync_dashboard'))
    
    # Save to a temp file first, then extract match/posse info for a meaningful name
    import sqlite3 as _sqlite3
    timestamp = datetime.now().strftime("%H%M%S")
    safe_name = f.filename.replace('/', '_').replace('\\', '_')
    tmp_name = f"tmp_{timestamp}_{safe_name}"
    if not tmp_name.endswith('.db'):
        tmp_name += '.db'
    tmp_path = os.path.join(SYNC_UPLOAD_DIR, tmp_name)
    f.save(tmp_path)

    # Try to build a descriptive name from the slave DB metadata
    try:
        sconn = _sqlite3.connect(tmp_path)
        sconn.row_factory = _sqlite3.Row
        match_row = sconn.execute("SELECT match_name FROM matches LIMIT 1").fetchone()
        posse_val = sconn.execute("SELECT value FROM database_metadata WHERE key='assigned_posse'").fetchone()
        sconn.close()
        match_part = match_row['match_name'].replace(' ', '_').replace('/', '-') if match_row else 'unknown'
        posse_part = f"Posse{posse_val['value']}" if posse_val else 'PosseX'
        unique_ts = datetime.now().strftime("%H%M%S")
        save_name = f"{match_part}_{posse_part}_{unique_ts}.db"
    except Exception:
        save_name = f"slave_{timestamp}_{safe_name}"
        if not save_name.endswith('.db'):
            save_name += '.db'

    save_path = os.path.join(SYNC_UPLOAD_DIR, save_name)
    os.rename(tmp_path, save_path)
    
    size_kb = round(os.path.getsize(save_path) / 1024, 1)
    if is_ajax:
        resp = jsonify({'ok': True, 'filename': save_name, 'size_kb': size_kb})
        resp.headers['Access-Control-Allow-Origin'] = '*'
        return resp
    flash(f'Received {save_name} ({size_kb} KB)', 'success')
    return redirect(url_for('sync_dashboard'))

@app.route('/sync/review')
def sync_review():
    """Review and merge uploaded slave databases"""
    if not state.current_match_id:
        flash('Please select a match first', 'warning')
        return redirect(url_for('sync_dashboard'))
    
    tdb = get_db()
    match = tdb.get_match(state.current_match_id)
    
    # Process each uploaded slave DB
    all_reports = []
    if os.path.isdir(SYNC_UPLOAD_DIR):
        for f in sorted(os.listdir(SYNC_UPLOAD_DIR)):
            if f.endswith('.db'):
                fpath = os.path.join(SYNC_UPLOAD_DIR, f)
                report = tdb.mergeFromSlaveDb(fpath, state.current_match_id)
                report['filename'] = f
                all_reports.append(report)
    
    # Store reports in session for the apply step
    session['sync_reports'] = all_reports
    
    return render_template('sync_review.html',
                          match=match,
                          reports=all_reports,
                          state=state)

@app.route('/sync/apply', methods=['POST'])
def sync_apply():
    """Apply merge decisions from the review page"""
    if not state.current_match_id:
        return redirect(url_for('index'))
    
    tdb = get_db()
    reports = session.pop('sync_reports', [])
    
    # 1. Process walk-on acceptances
    accepted_walkons = request.form.getlist('accept_walkon')
    for walkon_key in accepted_walkons:
        # Format: alias|posse_number
        parts = walkon_key.split('|')
        alias = parts[0]
        posse = int(parts[1]) if len(parts) > 1 else 1
        
        # Find the full shooter info from reports
        for report in reports:
            for ns in report.get('new_shooters', []):
                if ns['alias'] == alias:
                    tdb.acceptWalkonShooter(
                        state.current_match_id, alias,
                        full_name=ns.get('full_name'),
                        sass_number=ns.get('sass_number'),
                        category=ns.get('category'),
                        posse_number=ns.get('posse_number', posse)
                    )
                    break
    
    # 2. Re-run merge now that walk-ons are accepted (scores will merge)
    scores_added = 0
    remaining_conflicts = []
    if os.path.isdir(SYNC_UPLOAD_DIR):
        for f in sorted(os.listdir(SYNC_UPLOAD_DIR)):
            if f.endswith('.db'):
                fpath = os.path.join(SYNC_UPLOAD_DIR, f)
                report = tdb.mergeFromSlaveDb(fpath, state.current_match_id)
                scores_added += report['scores_added']
                remaining_conflicts.extend(report['conflicts'])
    
    # 3. Process conflict resolutions
    conflict_keys = [k for k in request.form.keys() if k.startswith('conflict_')]
    for key in conflict_keys:
        # Format: conflict_ALIAS_STAGENUM
        choice = request.form.get(key)
        _, alias, stage_str = key.split('_', 2)
        stage_num = int(stage_str)
        
        if choice == 'slave':
            # Find slave data from reports
            for report in reports:
                for c in report.get('conflicts', []):
                    if c['alias'] == alias and c['stage_number'] == stage_num:
                        tdb.applyConflictResolution(
                            state.current_match_id, alias, stage_num, c['slave']
                        )
                        break
        # if choice == 'master', we keep existing data (no action needed)
    
    flash(f'Sync complete! {scores_added} scores merged, {len(accepted_walkons)} walk-ons accepted.', 'success')
    
    # Clean up uploaded files
    if os.path.isdir(SYNC_UPLOAD_DIR):
        for f in os.listdir(SYNC_UPLOAD_DIR):
            os.remove(os.path.join(SYNC_UPLOAD_DIR, f))
    
    return redirect(url_for('results'))

@app.route('/sync/download_seed', methods=['GET', 'OPTIONS'])
def sync_download_seed():
    """Serve the seed database file for slave tablets to fetch over the network"""
    # Handle CORS preflight
    if request.method == 'OPTIONS':
        resp = app.make_default_options_response()
        resp.headers['Access-Control-Allow-Origin'] = '*'
        resp.headers['Access-Control-Allow-Methods'] = 'GET, OPTIONS'
        return resp

    tdb = get_db()
    match_id = state.current_match_id
    if not match_id:
        # Remote caller has no session — use most recent match
        matches = tdb.list_matches()
        if matches:
            match_id = matches[0]['match_id']
    if not match_id:
        resp = jsonify({'error': 'No match selected on master'})
        resp.headers['Access-Control-Allow-Origin'] = '*'
        return resp, 400

    match = tdb.get_match(match_id)

    import sqlite3

    safe_name = match['match_name'].replace(' ', '_').replace('/', '-')
    seed_filename = f"seed_{safe_name}.db"
    tmp_dir = _app_tmp_dir('seed_exports')
    seed_path = os.path.join(tmp_dir, seed_filename)

    # Use SQLite backup API - works correctly even with other open connections (CLI)
    seed_conn = sqlite3.connect(seed_path)
    tdb.conn.backup(seed_conn)

    # Clear scores from the seed copy so slaves start fresh
    seed_conn.execute("DELETE FROM stage_scores")
    seed_conn.execute("UPDATE match_shooters SET match_total_time=0, match_total_misses=0, match_total_penalties=0")
    _sanitize_seed(seed_conn)
    seed_conn.commit()

    # Verify the seed has match data
    match_count = seed_conn.execute("SELECT COUNT(*) FROM matches").fetchone()[0]
    shooter_count = seed_conn.execute("SELECT COUNT(*) FROM match_shooters").fetchone()[0]
    seed_conn.close()

    if match_count == 0:
        resp = jsonify({'error': 'Seed file has no match data'})
        resp.headers['Access-Control-Allow-Origin'] = '*'
        return resp, 500

    resp = send_file(seed_path, as_attachment=True, download_name=seed_filename)
    resp.headers['Access-Control-Allow-Origin'] = '*'
    resp.headers['Access-Control-Allow-Headers'] = 'X-Match-Pin'
    resp.headers['X-Match-Count'] = str(match_count)
    resp.headers['X-Shooter-Count'] = str(shooter_count)
    return resp

@app.route('/sync/fetch_seed', methods=['POST'])
def sync_fetch_seed():
    """Fetch seed database from master tablet over the network.

    Uses posted master_ip/master_port if given, otherwise the saved master_url.
    """
    master_ip = request.form.get('master_ip', '').strip()
    master_port = request.form.get('master_port', '5000').strip()
    if not master_ip:
        from urllib.parse import urlparse
        url = request.form.get('master_url') or get_db().getMasterUrl()
        p = urlparse(_normalize_master_url(url) or '')
        master_ip, master_port = p.hostname, p.port or 5000
        if not master_ip:
            flash('Enter the master address first', 'warning')
            return redirect(url_for('sync_dashboard'))

    # Optional master PIN supplied on the form; remembered for later sync calls.
    tdb = get_db()
    form_pin = (request.form.get('master_pin') or '').strip()
    if isValidMatchPin(form_pin):
        tdb.setSetting('master_pin', form_pin)
    pin = _outgoingPin(tdb)

    import http.client
    import shutil
    try:
        conn = http.client.HTTPConnection(master_ip, int(master_port or 5000), timeout=15)
        if pin:
            conn.request('GET', '/sync/download_seed', headers=_pinHeaders(pin))
        else:
            conn.request('GET', '/sync/download_seed')
        resp = conn.getresponse()
        if resp.status == 401:
            flash('Master requires its 4-digit match PIN. Enter it as Master PIN and retry.', 'error')
            conn.close()
            return redirect(url_for('sync_dashboard'))
        if resp.status != 200:
            flash(f'Master returned error {resp.status}: {resp.read().decode("utf-8", errors="replace")}', 'error')
            conn.close()
            return redirect(url_for('sync_dashboard'))

        # Save the seed to a temp file then replace our database
        db_path = os.path.abspath(tdb.db_path)
        tmp_path = db_path + '.seed_tmp'
        with open(tmp_path, 'wb') as out_f:
            while True:
                chunk = resp.read(8192)
                if not chunk:
                    break
                out_f.write(chunk)
        conn.close()

        # Keep this device's own identity + live-sync wiring across the reload
        saved = _capture_preserve_settings(tdb)

        # Close existing connection, replace database, reconnect
        tdb.conn.close()
        shutil.move(tmp_path, db_path)
        tdb.connect()
        _restore_preserve_settings(tdb, saved)
        _restart_worker_if_slave(tdb)

        # Clear thread-local cache so other threads pick up the new DB
        if hasattr(db_local, 'db'):
            del db_local.db

        # Auto-select the match from the seed
        matches = tdb.list_matches()
        if matches:
            session['match_id'] = matches[0]['match_id']

        flash('Seed database loaded from master!', 'success')
    except (ConnectionRefusedError, OSError) as e:
        flash(f'Could not connect to master at {master_ip}:{master_port} — {e}', 'error')
    except Exception as e:
        flash(f'Error fetching seed: {e}', 'error')

    return redirect(url_for('sync_dashboard'))

@app.route('/sync/load_seed', methods=['POST'])
def sync_load_seed():
    """Load a seed database file from a manual upload"""
    is_ajax = request.headers.get('X-Requested-With') == 'XMLHttpRequest'

    if 'seed_file' not in request.files:
        if is_ajax:
            return jsonify({'ok': False, 'error': 'No file uploaded'}), 400
        flash('No file uploaded', 'error')
        return redirect(url_for('sync_dashboard'))

    f = request.files['seed_file']
    if not f.filename:
        if is_ajax:
            return jsonify({'ok': False, 'error': 'No file selected'}), 400
        flash('No file selected', 'error')
        return redirect(url_for('sync_dashboard'))

    import shutil
    import sqlite3
    try:
        # Save uploaded file to temp location first
        tdb = get_db()
        db_path = os.path.abspath(tdb.db_path)
        tmp_path = db_path + '.seed_tmp'
        f.save(tmp_path)

        # Validate the seed file before replacing
        try:
            test_conn = sqlite3.connect(tmp_path)
            test_conn.row_factory = sqlite3.Row
            tables = [r[0] for r in test_conn.execute(
                "SELECT name FROM sqlite_master WHERE type='table'").fetchall()]
            seed_matches = [dict(r) for r in test_conn.execute(
                "SELECT * FROM matches").fetchall()] if 'matches' in tables else []
            test_conn.close()
        except Exception as ve:
            os.remove(tmp_path)
            msg = f'Invalid seed file: {ve}'
            if is_ajax:
                return jsonify({'ok': False, 'error': msg}), 400
            flash(msg, 'error')
            return redirect(url_for('sync_dashboard'))

        if not seed_matches:
            os.remove(tmp_path)
            msg = 'Seed file contains no matches — the master may need to checkpoint its database'
            if is_ajax:
                return jsonify({'ok': False, 'error': msg}), 400
            flash(msg, 'error')
            return redirect(url_for('sync_dashboard'))

        # Keep this device's own identity + live-sync wiring across the reload
        saved = _capture_preserve_settings(tdb)

        # Close existing connection, remove stale WAL/SHM files, replace database
        tdb.conn.close()
        for suffix in ('-wal', '-shm', '-journal'):
            stale = db_path + suffix
            if os.path.exists(stale):
                os.remove(stale)
        shutil.move(tmp_path, db_path)

        # Force all threads to reconnect to the new database
        invalidate_all_db_connections()

        # Reconnect on this thread to verify
        new_db = get_db()
        _restore_preserve_settings(new_db, saved)
        _restart_worker_if_slave(new_db)

        # Auto-select the match from the seed
        matches = new_db.list_matches()
        match_name = None
        if matches:
            session['match_id'] = matches[0]['match_id']
            match_name = matches[0]['match_name']

        if is_ajax:
            return jsonify({'ok': True, 'match': match_name,
                           'match_count': len(matches),
                           'db_path': db_path,
                           'db_size_kb': round(os.path.getsize(db_path) / 1024, 1)})
        flash(f'Seed database loaded from {f.filename}!', 'success')
    except Exception as e:
        if is_ajax:
            return jsonify({'ok': False, 'error': str(e)}), 500
        flash(f'Error loading seed: {e}', 'error')

    return redirect(url_for('sync_dashboard'))

@app.route('/sync/send_to_master')
def sync_send_to_master():
    """Retired standalone send page — the slave controls live on /sync now."""
    return redirect(url_for('sync_dashboard'))


@app.route('/sync/export_db_downloads', methods=['POST'])
def sync_export_db_downloads():
    """Offline/USB path: save a consistent scored-DB snapshot to Downloads."""
    import sqlite3
    tdb = get_db()
    downloads = _get_downloads_dir()
    if not downloads:
        flash('No writable Downloads folder found — use "Download My Scored DB" instead.', 'warning')
        return redirect(url_for('sync_dashboard'))
    match = tdb.get_match(state.current_match_id) if state.current_match_id else None
    safe_name = (match['match_name'].replace(' ', '_').replace('/', '-')
                 if match else 'match')
    posse = tdb.getAssignedPosse()
    stamp = datetime.now().strftime('%Y%m%d_%H%M%S')
    prefix = f"posse{posse}" if posse else "scores"
    filename = f"{prefix}_{safe_name}_{stamp}.db"
    dest = os.path.join(downloads, filename)
    try:
        dst = sqlite3.connect(dest)
        tdb.conn.backup(dst)
        dst.close()
        flash(f'Scored DB saved to Downloads/{filename}', 'success')
    except Exception as e:
        flash(f'Could not export scored DB: {e}', 'error')
    return redirect(url_for('sync_dashboard'))


@app.route('/sync/get_db')
def sync_get_db():
    """Download this device's database file (for manual transfer)"""
    import sqlite3
    tdb = get_db()
    db_path = os.path.abspath(tdb.db_path)

    # Use SQLite backup API - works correctly even with other open connections
    tmp_path = db_path + '.export_tmp'
    dst_conn = sqlite3.connect(tmp_path)
    tdb.conn.backup(dst_conn)

    # Verify the copy has scores
    score_count = dst_conn.execute("SELECT COUNT(*) FROM stage_scores").fetchone()[0]
    dst_conn.close()

    match = tdb.get_match(state.current_match_id) if state.current_match_id else None
    if match:
        safe_name = match['match_name'].replace(' ', '_').replace('/', '-')
        posse = tdb.getAssignedPosse()
        download_name = f"posse{posse}_{safe_name}.db" if posse else f"scores_{safe_name}.db"
    else:
        download_name = "posse_scoring.db"

    resp = send_file(tmp_path, as_attachment=True, download_name=download_name)
    resp.headers['X-Score-Count'] = str(score_count)
    return resp


@app.route('/sync/send_now', methods=['POST'])
def sync_send_now():
    """Push this device's scored DB to the saved master_url (manual fallback)."""
    import sqlite3
    tdb = get_db()
    master_url = tdb.getMasterUrl()
    if not master_url:
        flash('Set the master address first.', 'warning')
        return redirect(url_for('sync_dashboard'))
    try:
        import requests
    except ImportError:
        flash('Cannot send scores: requests library is unavailable.', 'error')
        return redirect(url_for('sync_dashboard'))
    tmp_path = os.path.abspath(tdb.db_path) + '.send_tmp'
    try:
        dst = sqlite3.connect(tmp_path)
        tdb.conn.backup(dst)
        dst.close()
        with open(tmp_path, 'rb') as f:
            headers = {'X-Requested-With': 'XMLHttpRequest'}
            headers.update(_pinHeaders(_outgoingPin(tdb)))
            r = requests.post(master_url + '/sync/upload',
                              files={'db_file': ('posse_scores.db', f)},
                              headers=headers,
                              timeout=30)
        try:
            data = r.json() if r.headers.get('content-type', '').startswith('application/json') else {}
        except ValueError:
            data = {}
        if r.ok and data.get('ok'):
            flash(f"Scores sent to master ({data.get('size_kb', '?')} KB).", 'success')
        else:
            flash(f"Master rejected upload: HTTP {r.status_code} {data.get('error', '')}", 'error')
    except Exception as e:
        flash(f'Could not send scores: {e}', 'error')
    finally:
        try:
            if os.path.exists(tmp_path):
                os.remove(tmp_path)
        except OSError:
            pass
    return redirect(url_for('sync_dashboard'))


# ======================================================================
# Public read-only display (Phase 5)
# ======================================================================
def _resolve_display_match(tdb):
    """Resolve which match the public display should show.

    Prefer the operator's nav selection, but fall back to the most recently
    created match.  Without the fallback a master whose nav_match_id was never
    set (match created via the web UI, or the DB carried over from a previous
    run) renders an empty "No scores yet" board even though ingested scores are
    present in /results.
    """
    nav = tdb.getNavState() or {}
    mid = nav.get('match_id')
    if mid:
        return mid
    try:
        row = tdb.conn.execute(
            "SELECT match_id FROM matches ORDER BY match_id DESC LIMIT 1").fetchone()
    except Exception:
        row = None
    return row[0] if row else None


def _display_context(tdb):
    """Assemble the shared context for the public display pages."""
    mid = _resolve_display_match(tdb)
    match = tdb.get_match(mid) if mid else None
    results = tdb.get_match_results(mid) if mid else []
    show_flags = (tdb.getSetting('display_show_flags') or 'on').lower()
    flagged_aliases = set()
    flag_details = {}
    if show_flags != 'off':
        for f in tdb.getOpenFlags():
            if f['severity'] in ('error', 'warn'):
                flagged_aliases.add(f['shooter_alias'])
                flag_details.setdefault(f['shooter_alias'], []).append(f['message'])
    return match, results, show_flags, flagged_aliases, flag_details


# Stable colour per source device so the feed can be scanned at a glance.
_DISPLAY_DEVICE_PALETTE = [
    '#e94560', '#4CAF50', '#4FC3F7', '#FFB300', '#AB47BC',
    '#26A69A', '#FF7043', '#9CCC65', '#F06292', '#7986CB',
]


@app.route('/display')
def display():
    """Public, unauthenticated LIVE FEED (auto-refreshes).

    Parrots each inbound event exactly as the slave sent it, annotated with the
    source device and the master's receive time, so every entry can be tracked
    back to the device that produced it. No aggregation, no leaderboard.
    """
    tdb = get_db()
    mid = _resolve_display_match(tdb)
    match = tdb.get_match(mid) if mid else None
    feed = tdb.getLiveFeed(match_id=mid, limit=300)
    show_flags = (tdb.getSetting('display_show_flags') or 'on').lower()
    device_color = {}
    for row in feed:
        label = row.get('device_label') or '?'
        if label not in device_color:
            device_color[label] = _DISPLAY_DEVICE_PALETTE[
                len(device_color) % len(_DISPLAY_DEVICE_PALETTE)]
    return render_template('display.html', match=match, feed=feed,
                           show_flags=show_flags, device_color=device_color)


@app.route('/display/shooter/<alias>')
def display_shooter(alias):
    """Per-stage breakdown for a single shooter (public, read-only)."""
    tdb = get_db()
    match, _results, show_flags, _fa, _fd = _display_context(tdb)
    mid = _resolve_display_match(tdb)
    stages = []
    if mid:
        stages = [r for r in tdb.get_stage_results(mid) if r['alias'] == alias]
    flags = [dict(f) for f in tdb.getOpenFlags() if f['shooter_alias'] == alias]
    return render_template('display_shooter.html', match=match, alias=alias,
                           stages=stages, flags=flags, show_flags=show_flags)


@app.route('/display/config', methods=['POST'])
def display_config():
    """Set public-display flag visibility (on / details / off)."""
    tdb = get_db()
    val = (request.form.get('display_show_flags') or 'on').strip().lower()
    if val in ('on', 'details', 'off'):
        tdb.setSetting('display_show_flags', val)
    flash('Display settings saved.', 'success')
    return redirect(url_for('sync_dashboard'))


def get_local_ip():
    """Get the local IP address for display"""
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.connect(("8.8.8.8", 80))
        ip = s.getsockname()[0]
        s.close()
        return ip
    except:
        return "127.0.0.1"


# Server control for threading
_server_thread = None
_server_running = False

def run_server(host='0.0.0.0', port=5000):
    """Run the Flask server (blocking)"""
    global _server_running
    _server_running = True
    
    # Use Werkzeug's simple server in threaded mode
    from werkzeug.serving import make_server
    
    server = make_server(host, port, app, threaded=True)
    server.serve_forever()

def start_server_thread(host='0.0.0.0', port=5000):
    """Start the web server in a background thread"""
    global _server_thread, _server_running
    
    if _server_running:
        return False, "Web server is already running"
    
    def run():
        global _server_running
        try:
            from werkzeug.serving import make_server
            server = make_server(host, port, app, threaded=True)
            _server_running = True
            # Take an initial rotating backup when the web server starts.
            try:
                if backup.isAutoBackupEnabled(get_db()):
                    backup.autoBackup(get_db(), reason='server_start')
            except Exception as _be:
                print(f"startup backup failed: {_be}")
            # Kick off the live-sync push worker if configured as a slave.
            try:
                import tablet_sync
                _mode = get_db().getSetting('live_sync_mode')
                if _mode == 'slave':
                    try:
                        _interval = int(get_db().getSetting('live_sync_interval') or 10)
                    except (TypeError, ValueError):
                        _interval = 10
                    tablet_sync.start_worker(get_db, interval=_interval)
                    print("live-sync slave worker started")
            except Exception as _e:
                print(f"live-sync worker start failed: {_e}")
            server.serve_forever()
        except Exception as e:
            _server_running = False
            print(f"Web server error: {e}")
    
    _server_thread = threading.Thread(target=run, daemon=True)
    _server_thread.start()
    
    # Wait briefly to check if it started
    import time
    time.sleep(0.5)
    
    if _server_running:
        ip = get_local_ip()
        return True, f"http://{ip}:{port}"
    else:
        return False, "Failed to start web server"

def stop_server():
    """Stop the web server (note: daemon thread will exit with main program)"""
    global _server_running
    _server_running = False
    return True

def is_server_running():
    """Check if the web server is running"""
    return _server_running


if __name__ == '__main__':
    # Initialize database if needed
    if not os.path.exists('posse_scoring.db'):
        db.init_database()
    
    ip = get_local_ip()
    print(f"\n{'='*50}")
    print(f"Posse Score Web Server")
    print(f"{'='*50}")
    print(f"Local:   http://localhost:5000")
    print(f"Network: http://{ip}:5000")
    print(f"{'='*50}\n")
    
    # Run on all interfaces so other devices can connect
    app.run(host='0.0.0.0', port=5000, debug=False)
