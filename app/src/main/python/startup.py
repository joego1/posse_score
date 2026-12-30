"""
Startup script for Posse Score Android app.
Configures paths for Android environment and starts Flask server.
"""

import os
import sys
import threading
import builtins

def start_server(port=5000):
    """Start the Flask web server on the given port.
    Called from Java/Kotlin via Chaquopy.
    """
    # Set working directory to Android's writable HOME
    home = os.environ.get("HOME", "/data/data/com.joegoforth.posse_score/files")
    os.makedirs(home, exist_ok=True)
    os.chdir(home)

    # Set the database path in the writable directory
    db_path = os.path.join(home, "posse_scoring.db")

    # Set template directory to where Chaquopy extracts our Python files
    script_dir = os.path.dirname(os.path.abspath(__file__))
    template_dir = os.path.join(script_dir, "templates")

    # Patch PosseScoringDB to use the writable db path
    import posse_scoring_db
    _orig_init = posse_scoring_db.PosseScoringDB.__init__

    def _patched_init(self, db_path_arg='posse_scoring.db'):
        _orig_init(self, db_path=db_path)

    posse_scoring_db.PosseScoringDB.__init__ = _patched_init

    # Also patch get_resource_path to find schema in the extracted dir
    _orig_get_resource = posse_scoring_db.get_resource_path

    def _patched_get_resource(filename):
        # First check the script directory (where Chaquopy extracts files)
        path = os.path.join(script_dir, filename)
        if os.path.exists(path):
            return path
        return _orig_get_resource(filename)

    posse_scoring_db.get_resource_path = _patched_get_resource

    # Patch file-loading commands to search Android storage locations
    # User files (CSV etc.) will be in Downloads, USB, or shared storage
    ANDROID_SEARCH_DIRS = [
        '/storage/emulated/0/Download',
        '/storage/emulated/0/Documents',
        '/storage/emulated/0',
        '/sdcard/Download',
        '/sdcard/Documents',
        '/sdcard',
    ]
    # Also add termux-style paths if available
    termux_home = os.path.expanduser('~/storage')
    if os.path.exists(termux_home):
        ANDROID_SEARCH_DIRS.insert(0, os.path.join(termux_home, 'downloads'))
        ANDROID_SEARCH_DIRS.insert(1, os.path.join(termux_home, 'shared'))

    _orig_open = builtins.open
    def _android_open(file, mode='r', *args, **kwargs):
        """Wrapper around open() that searches Android storage for missing files."""
        if isinstance(file, str) and 'r' in mode and not os.path.isabs(file):
            if not os.path.exists(file):
                for search_dir in ANDROID_SEARCH_DIRS:
                    candidate = os.path.join(search_dir, file)
                    if os.path.exists(candidate):
                        file = candidate
                        break
        return _orig_open(file, mode, *args, **kwargs)
    builtins.open = _android_open

    # Add a 'files' command to the CLI to list available CSV files
    import posse_scoring_cmd
    _orig_shell_init = posse_scoring_cmd.PosseScoringShell.__init__

    def _patched_shell_init(self, *args, **kwargs):
        _orig_shell_init(self, *args, **kwargs)

        def do_files(self_inner, arg):
            """List CSV files found on device storage (Downloads, USB, etc.)"""
            import glob as _glob
            found = []
            for search_dir in ANDROID_SEARCH_DIRS:
                if not os.path.exists(search_dir):
                    continue
                for f in sorted(os.listdir(search_dir)):
                    if f.lower().endswith('.csv'):
                        full = os.path.join(search_dir, f)
                        size_kb = os.path.getsize(full) / 1024
                        found.append((f, search_dir, size_kb))
            if found:
                print(f"\n{'File':<35} {'Location':<35} {'Size':>8}")
                print("-" * 80)
                for name, loc, size in found:
                    print(f"{name:<35} {loc:<35} {size:>7.1f}K")
                print(f"\nUse just the filename, e.g.: shadow_load {found[0][0]}")
            else:
                print("No CSV files found in Downloads or USB storage.")
                print("Copy CSV files to your tablet's Downloads folder.")

        # Bind the method to the class
        posse_scoring_cmd.PosseScoringShell.do_files = do_files

    posse_scoring_cmd.PosseScoringShell.__init__ = _patched_shell_init

    # Import and configure Flask app
    import web_server
    web_server.app.template_folder = template_dir

    # Re-set secret key now that CWD is the writable home dir
    # (at import time, CWD may have pointed elsewhere)
    web_server.app.secret_key = web_server._get_stable_secret_key()

    # Set audit log directory to writable location
    web_server.AUDIT_LOG_DIR = os.path.join(home, "audit_logs")
    os.makedirs(web_server.AUDIT_LOG_DIR, exist_ok=True)

    # Remove temp seed file only; leave WAL/SHM/journal for SQLite
    # crash recovery (deleting them causes data loss on power-cycle)
    seed_tmp = db_path + '.seed_tmp'
    if os.path.exists(seed_tmp):
        os.remove(seed_tmp)

    # Validate existing database (let SQLite replay WAL first)
    if os.path.exists(db_path):
        try:
            import sqlite3
            test_conn = sqlite3.connect(db_path, timeout=5)
            test_conn.execute("PRAGMA journal_mode=WAL")
            test_conn.execute("SELECT count(*) FROM sqlite_master")
            test_conn.close()
        except Exception:
            # Truly corrupt — remove db and its WAL/SHM files
            for suffix in ('', '-wal', '-shm', '-journal'):
                f = db_path + suffix
                if os.path.exists(f):
                    os.remove(f)

    # Initialize database if it doesn't exist
    if not os.path.exists(db_path):
        db = posse_scoring_db.PosseScoringDB(db_path)
        db.init_database()
        db.conn.close()

    # Mark server as running so start_web/web_status report correctly
    web_server._server_running = True

    # Start the live-sync drain worker if this tablet is a slave.
    # start_worker() is a no-op unless live_sync_mode == 'slave' (decision #11),
    # so a one-posse tablet starts no thread and behaves exactly as before.
    try:
        import tablet_sync
        tablet_sync.start_worker(lambda: web_server.get_db(), interval=10)
    except Exception:
        pass

    # Run Flask (this blocks, so it's called from a background thread in Java)
    web_server.app.run(host='0.0.0.0', port=port, debug=False, use_reloader=False, threaded=True)
