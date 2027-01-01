# -*- mode: python ; coding: utf-8 -*-


a = Analysis(
    ['scripts/posse_score_master_linux.py'],
    pathex=['app/src/main/python'],
    binaries=[],
    datas=[('app/src/main/python/templates', 'templates'), ('app/src/main/python/posse_scoring_schema.sql', '.')],
    hiddenimports=['run_master', 'web_server', 'collector', 'tablet_sync', 'audit_rules', 'sync_diag', 'requests', 'serial.tools.list_ports', 'segno'],
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=[],
    noarchive=False,
    optimize=0,
)
pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    a.binaries,
    a.datas,
    [],
    name='posse_score_master_linux',
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=True,
    upx_exclude=[],
    runtime_tmpdir=None,
    console=True,
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
)
