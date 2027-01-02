"""Safe SQLite backup and restore for Posse Score.

Uses SQLite's online backup API so backups are consistent while the database
is in WAL mode and other connections are open.
"""

import os
import sqlite3
import threading
import time
from datetime import datetime

DEFAULT_BACKUP_KEEP = 10
DEFAULT_INTERVAL_MINUTES = 5
DEFAULT_SCORE_THRESHOLD = 20

_lock = threading.Lock()
_lastBackupTime = 0.0
_scoresSinceBackup = 0


def _timestamp():
    return datetime.now().strftime('%Y%m%d_%H%M%S')


def backupDirFor(dbPath):
    """Default backups directory next to the database file."""
    return os.path.join(os.path.dirname(os.path.abspath(dbPath)), 'backups')


def backupDb(dbPath, destPath):
    """Write a consistent snapshot of dbPath to destPath (WAL-safe)."""
    dbPath = os.path.abspath(dbPath)
    destPath = os.path.abspath(destPath)
    parent = os.path.dirname(destPath)
    if parent:
        os.makedirs(parent, exist_ok=True)
    src = sqlite3.connect(dbPath, timeout=10)
    dst = sqlite3.connect(destPath)
    try:
        src.backup(dst)
    finally:
        dst.close()
        src.close()
    return destPath


def listBackups(backupDir):
    """Return backup files in backupDir, newest first."""
    if not backupDir or not os.path.isdir(backupDir):
        return []
    files = []
    for name in os.listdir(backupDir):
        if name.startswith('posse_scoring_') and name.endswith('.db'):
            path = os.path.join(backupDir, name)
            try:
                mtime = os.path.getmtime(path)
            except OSError:
                continue
            files.append((mtime, name, path))
    files.sort(key=lambda item: (item[0], item[1]), reverse=True)
    return [path for _mtime, _name, path in files]


def rotateBackups(backupDir, keep=DEFAULT_BACKUP_KEEP):
    """Delete oldest backups so at most `keep` remain."""
    try:
        keep = int(keep)
    except (TypeError, ValueError):
        keep = DEFAULT_BACKUP_KEEP
    if keep < 1:
        keep = 1
    files = listBackups(backupDir)
    removed = []
    for path in files[keep:]:
        try:
            os.remove(path)
            removed.append(path)
        except OSError:
            pass
    return removed


def _setting(db, key, default):
    try:
        value = db.getSetting(key) if db is not None and not isinstance(db, str) else None
    except Exception:
        value = None
    if value is None or str(value).strip() == '':
        return default
    return value


def isAutoBackupEnabled(db):
    value = str(_setting(db, 'auto_backup_enabled', 'on')).strip().lower()
    return value not in ('off', '0', 'false', 'no')


def autoBackup(db, reason='auto', keep=None):
    """Create a rotating timestamped backup next to the database file."""
    dbPath = db if isinstance(db, str) else db.db_path
    if keep is None:
        keep = _setting(db, 'auto_backup_keep', DEFAULT_BACKUP_KEEP)
    try:
        keep = int(keep)
    except (TypeError, ValueError):
        keep = DEFAULT_BACKUP_KEEP
    backupDir = backupDirFor(dbPath)
    os.makedirs(backupDir, exist_ok=True)

    safeReason = ''.join(ch if (ch.isalnum() or ch in '-_') else '_'
                         for ch in (reason or 'auto'))
    stamp = _timestamp()
    dest = os.path.join(backupDir, 'posse_scoring_%s_%s.db' % (safeReason, stamp))
    counter = 1
    while os.path.exists(dest):
        dest = os.path.join(backupDir, 'posse_scoring_%s_%s_%d.db'
                            % (safeReason, stamp, counter))
        counter += 1

    backupDb(dbPath, dest)
    rotateBackups(backupDir, keep)
    return dest


def restoreDb(backupPath, dbPath, safetyCopy=True):
    """Replace dbPath with backupPath after verifying integrity.

    Closes its own connections and removes stale -wal/-shm sidecar files.
    Callers must close other open connections to dbPath first.
    Returns the path of the pre-restore safety backup (or None).
    """
    backupPath = os.path.abspath(backupPath)
    dbPath = os.path.abspath(dbPath)
    if not os.path.exists(backupPath):
        raise FileNotFoundError('Backup file not found: %s' % backupPath)

    src = sqlite3.connect(backupPath)
    try:
        try:
            check = src.execute('PRAGMA integrity_check').fetchone()
        except sqlite3.DatabaseError as exc:
            raise ValueError('Backup failed integrity_check: %s' % exc)
        if not check or check[0] != 'ok':
            raise ValueError('Backup failed integrity_check: %s'
                             % (check[0] if check else 'unknown'))

        safetyPath = None
        if safetyCopy and os.path.exists(dbPath):
            safetyPath = '%s.pre_restore_%s.bak' % (dbPath, _timestamp())
            backupDb(dbPath, safetyPath)

        dst = sqlite3.connect(dbPath)
        try:
            src.backup(dst)
            try:
                dst.execute('PRAGMA wal_checkpoint(TRUNCATE)')
            except sqlite3.OperationalError:
                pass
            dst.commit()
        finally:
            dst.close()
    finally:
        src.close()

    for suffix in ('-wal', '-shm'):
        stale = dbPath + suffix
        if os.path.exists(stale):
            try:
                os.remove(stale)
            except OSError:
                pass
    return safetyPath


def backupOnStageChange(db, reason='stage_change'):
    """Backup when moving stage to stage, if enabled.

    Controlled by auto_backup_on_stage (default on) and auto_backup_enabled.
    """
    global _lastBackupTime, _scoresSinceBackup
    if not isAutoBackupEnabled(db):
        return None
    value = str(_setting(db, 'auto_backup_on_stage', 'on')).strip().lower()
    if value in ('off', '0', 'false', 'no'):
        return None
    with _lock:
        try:
            path = autoBackup(db, reason=reason)
        except Exception:
            return None
        _lastBackupTime = time.time()
        _scoresSinceBackup = 0
        return path


def resetAutoBackupState():
    """Reset throttle state (used by tests)."""
    global _lastBackupTime, _scoresSinceBackup
    with _lock:
        _lastBackupTime = 0.0
        _scoresSinceBackup = 0


def maybeAutoBackup(db, reason='auto'):
    """Throttled automatic backup: every N score writes or M minutes."""
    global _lastBackupTime, _scoresSinceBackup
    with _lock:
        if not isAutoBackupEnabled(db):
            return None
        _scoresSinceBackup += 1
        try:
            interval = int(_setting(db, 'auto_backup_interval',
                                    DEFAULT_INTERVAL_MINUTES))
        except (TypeError, ValueError):
            interval = DEFAULT_INTERVAL_MINUTES
        try:
            threshold = int(_setting(db, 'auto_backup_score_threshold',
                                     DEFAULT_SCORE_THRESHOLD))
        except (TypeError, ValueError):
            threshold = DEFAULT_SCORE_THRESHOLD

        now = time.time()
        if _lastBackupTime == 0.0:
            # First call after start: server start already takes an initial
            # backup; begin the timer/counter rather than backing up again.
            _lastBackupTime = now
            return None
        if _scoresSinceBackup >= max(1, threshold) or \
                (now - _lastBackupTime) >= max(1, interval) * 60:
            _scoresSinceBackup = 0
            _lastBackupTime = now
            try:
                return autoBackup(db, reason)
            except Exception:
                return None
        return None
