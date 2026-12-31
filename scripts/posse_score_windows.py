#!/usr/bin/env python3
"""Windows entry point for the Posse Score onefile executable.

Keeps the database and other working files next to the .exe (instead of the
PyInstaller temp dir or whatever directory Explorer happens to launch from)
and makes console output UTF-8 safe on legacy Windows code pages.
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

from posse_scoring_cmd import main  # noqa: E402

if __name__ == '__main__':
    main()
