#!/usr/bin/env python3
"""Launch the Posse Score master collector on a laptop.

The master is the single collector for a match: it ingests live events pushed
by slave tablets, runs the audit rules, and serves the public live feed (a raw
parrot of inbound events tagged by source device) plus the audit dashboard.  It
is NOT required for scoring — tablets keep scoring offline if the master goes away.

Usage:
    python run_master.py                       # port 5000
    python run_master.py --port 8080
    python run_master.py --match "State Championship"   # create if DB empty
"""
import os
import sys
import argparse

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))


def _ensure_match(db, name):
    """Create the named match (6 stages) if the DB has no matches yet."""
    if not name:
        return
    existing = db.list_matches()
    if existing:
        print(f"DB already has {len(existing)} match(es); using existing data.")
        return
    from datetime import date
    mid = db.create_match(name, date.today().isoformat(), "Master", 6)
    for n in range(1, 7):
        db.add_stage(mid, n, f"Stage {n}", 24)
    db.setNavState(match_id=mid)
    print(f"Created match '{name}' (id {mid}) with 6 stages.")


def main():
    ap = argparse.ArgumentParser(description="Posse Score master collector")
    ap.add_argument('--port', type=int, default=5000, help="HTTP port (default 5000)")
    ap.add_argument('--host', default='0.0.0.0', help="bind address (default 0.0.0.0)")
    ap.add_argument('--match', help="match name to create if the DB is empty")
    args = ap.parse_args()

    import web_server
    db = web_server.get_db()
    db.ensure_schema_updates()
    db.setDeviceRole('master')
    _ensure_match(db, args.match)

    ip = web_server.get_local_ip()
    print("=" * 52)
    print("  POSSE SCORE — MASTER COLLECTOR")
    print("=" * 52)
    print(f"  Live feed      : http://{ip}:{args.port}/display")
    print(f"  Audit dashboard: http://{ip}:{args.port}/collector")
    print(f"  Sync dashboard : http://{ip}:{args.port}/sync")
    print(f"  Device id      : {db.getDeviceId()}")
    print("=" * 52)
    print("  Point each tablet's Live Sync master URL at this address.")
    print("  Ctrl-C to stop.")
    web_server.app.run(host=args.host, port=args.port, debug=False, threaded=True)


if __name__ == '__main__':
    main()
