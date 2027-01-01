#!/usr/bin/env python3
"""Linux entry point for the Posse Score master collector onefile executable.

Keeps the database and other working files next to the binary (instead of the
PyInstaller temp dir or whatever directory the shell happens to launch from),
then hands off to run_master.main().
"""
import os
import sys

if getattr(sys, 'frozen', False):
    base = os.path.dirname(os.path.abspath(sys.executable))
    try:
        os.chdir(base)
    except OSError:
        pass

for _stream in (sys.stdout, sys.stderr):
    try:
        _stream.reconfigure(encoding='utf-8', errors='replace')
    except Exception:
        pass

from run_master import main  # noqa: E402

if __name__ == '__main__':
    main()
