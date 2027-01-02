"""Master-side collector blueprint for Posse Score live sync.

Registered onto the main Flask app in web_server.py.  Responsibilities:

  * POST /collect/events     — idempotent batch ingest from slave tablets
  * POST /collect/ping       — liveness heartbeat from a slave (returns pong)
  * POST /collect/heartbeat  — alias heartbeat (device status push)
  * GET  /collect/status     — JSON device/flag snapshot (dashboard + chip)
  * GET  /collector          — master audit dashboard (HTML)
  * POST /collector/resolve  — resolve/dismiss an audit flag

Ingest is append-only and idempotent by event_id: a re-sent event is counted
as a duplicate and never re-applied.  Every newly-accepted event is audited
*before* it is applied so duplicate detection sees the pre-apply state.
"""
from datetime import datetime

from flask import Blueprint, request, jsonify, render_template, redirect

import audit_rules

collector = Blueprint('collector', __name__)


# ----------------------------------------------------------------------
# Context assembly for the pure audit rules
# ----------------------------------------------------------------------
def _ctx(tdb, match_id):
    def find_existing_score(alias, stage):
        sh = tdb.get_shooter_by_alias(alias)
        if not sh:
            return None
        st = tdb.conn.execute(
            "SELECT stage_id FROM stages WHERE match_id=? AND stage_number=?",
            (match_id, stage)).fetchone()
        if not st:
            return None
        sc = tdb.get_shooter_stage_score(match_id, sh['shooter_id'], st['stage_id'])
        return dict(sc) if sc else None

    def roster_aliases():
        return {r[0] for r in tdb.conn.execute("SELECT alias FROM shooters").fetchall()}

    def stage_numbers():
        return {r[0] for r in tdb.conn.execute(
            "SELECT stage_number FROM stages WHERE match_id=?", (match_id,)).fetchall()}

    def recent(alias, stage):
        return tdb.conn.execute(
            "SELECT 1 FROM incoming_events WHERE shooter_alias=? AND stage_number=? "
            "AND received_at > datetime('now','-5 minutes')",
            (alias, stage)).fetchall()

    class C:
        pass
    C.find_existing_score = staticmethod(find_existing_score)
    C.roster_aliases = staticmethod(roster_aliases)
    C.stage_numbers = staticmethod(stage_numbers)
    C.recent_events_by_alias_stage = staticmethod(recent)
    C.max_plausible_time = staticmethod(lambda: audit_rules.PLAUSIBLE_MAX_TIME)
    return C


def _cors(resp):
    resp.headers['Access-Control-Allow-Origin'] = '*'
    resp.headers['Access-Control-Allow-Methods'] = 'GET, POST, OPTIONS'
    resp.headers['Access-Control-Allow-Headers'] = 'Content-Type, X-Requested-With'
    return resp


# ----------------------------------------------------------------------
# Ingest
# ----------------------------------------------------------------------
@collector.route('/collect/events', methods=['POST', 'OPTIONS'])
def collect_events():
    if request.method == 'OPTIONS':
        return _cors(jsonify({}))
    from web_server import get_db
    tdb = get_db()
    data = request.get_json(force=True, silent=True) or {}
    events = data.get('events', [])
    match_id = data.get('match_id') or tdb.getNavState().get('match_id')
    ctx = _ctx(tdb, match_id)
    accepted, duplicate = [], []
    for ev in events:
        eid = ev.get('event_id')
        if not eid:
            continue
        if tdb.recordIncomingEvent(ev):
            tdb.touchDevice(ev, request.remote_addr)
            for fl in audit_rules.evaluate(ev, ctx):
                tdb.createFlag(fl['rule'], fl['severity'], ev, fl['message'])
            _apply_event(tdb, ev, match_id)
            accepted.append(eid)
        else:
            duplicate.append(eid)
    return _cors(jsonify({'accepted': accepted, 'duplicate': duplicate}))


def _apply_event(tdb, ev, match_id):
    """Apply an already-recorded event to the master match DB."""
    etype = ev.get('type')
    if not match_id:
        match_id = ev.get('match_id')
    if not match_id:
        return
    if etype == 'walkon':
        # A slave added a shooter to its roster; provision on the master.
        alias = ev.get('shooter_alias')
        if alias:
            try:
                tdb.registerShooterInMatch(
                    match_id, alias, ev.get('full_name'), ev.get('sass_number'),
                    ev.get('category'), ev.get('email'),
                    ev.get('posse_number') or 1, ev.get('shooting_order') or 0)
            except Exception as e:
                print("walkon apply failed for %s: %s" % (alias, e))
        return
    sh = tdb.get_shooter_by_alias(ev.get('shooter_alias'))
    st = tdb.conn.execute(
        "SELECT stage_id FROM stages WHERE match_id=? AND stage_number=?",
        (match_id, ev.get('stage_number'))).fetchone()
    if etype == 'mdq':
        if sh:
            before = None
            if st:
                before = tdb.get_shooter_stage_score(
                    match_id, sh['shooter_id'], st['stage_id'])
            tdb.set_shooter_mdq(
                match_id, sh['shooter_id'], ev.get('stage_number'),
                reason=ev.get('reason') or 'remote MDQ',
                changed_by='slave:' + (ev.get('device_name') or ev.get('device_id') or '?'))
            # MDQ clears all stage scores and writes a 999/is_sdq sentinel row;
            # log it so the collector shows MDQ (not SDQ) in the entry log.
            after = {'raw_time': 999, 'misses': 0, 'penalties': 0,
                     'bonus': 0, 'is_sdq': True, 'is_dnf': False}
            tdb.logScoreEntry(ev, before, after, match_id=match_id)
        return
    if etype == 'score' and sh and st:
        before = tdb.get_shooter_stage_score(match_id, sh['shooter_id'], st['stage_id'])
        after = {
            'raw_time': ev.get('raw_time') or 0,
            'misses': ev.get('misses') or 0,
            'penalties': ev.get('penalties') or 0,
            'bonus': ev.get('bonus') or 0,
            'is_sdq': bool(ev.get('is_sdq')),
            'is_dnf': bool(ev.get('is_dnf')),
        }
        tdb.score_stage(
            match_id, sh['shooter_id'], st['stage_id'],
            after['raw_time'], after['misses'],
            after['penalties'], after['bonus'],
            is_sdq=after['is_sdq'], is_dnf=after['is_dnf'],
            source_device_id=ev.get('device_id'),
            source='collector',
            device_id=ev.get('device_id'),
            changed_by='slave:' + (ev.get('device_name') or ev.get('device_id') or '?'))
        # Document exactly what this event did to the score (before -> after).
        tdb.logScoreEntry(ev, before, after, match_id=match_id)


# ----------------------------------------------------------------------
# Liveness
# ----------------------------------------------------------------------
def _heartbeat_from(data, ip):
    from web_server import get_db
    tdb = get_db()
    tdb.recordHeartbeat(data.get('device_id'), device_name=data.get('device_name'),
                        posse=data.get('posse'), ping_ms=data.get('ping_ms'), ip=ip)
    return tdb


@collector.route('/collect/ping', methods=['POST', 'OPTIONS'])
def collect_ping():
    if request.method == 'OPTIONS':
        return _cors(jsonify({}))
    data = request.get_json(force=True, silent=True) or {}
    tdb = _heartbeat_from(data, request.remote_addr)
    resp = {'pong': True, 'now': datetime.now().isoformat(timespec='seconds')}
    try:
        match_id = data.get('match_id')
        if match_id and tdb.conn.execute(
                "SELECT 1 FROM matches WHERE match_id=?", (match_id,)).fetchone():
            rev, entries = tdb.getMatchRosterForSync(match_id)
            resp['match_id'] = match_id
            resp['roster_rev'] = rev
            if data.get('roster_rev') != rev:
                resp['roster'] = {'match_id': match_id, 'rev': rev, 'entries': entries}
    except Exception as e:
        print("ping roster build failed: %s" % e)
    return _cors(jsonify(resp))


@collector.route('/collect/heartbeat', methods=['POST', 'OPTIONS'])
def collect_heartbeat():
    if request.method == 'OPTIONS':
        return _cors(jsonify({}))
    data = request.get_json(force=True, silent=True) or {}
    _heartbeat_from(data, request.remote_addr)
    return _cors(jsonify({'ok': True}))


@collector.route('/collect/status', methods=['GET', 'OPTIONS'])
def collect_status():
    if request.method == 'OPTIONS':
        return _cors(jsonify({}))
    from web_server import get_db
    tdb = get_db()
    flags = [dict(r) for r in tdb.getOpenFlags()]
    return _cors(jsonify({
        'devices': [dict(d) for d in tdb.getDevicesWithComms()],
        'flags_open': len(flags),
        'flags_errors': len([f for f in flags if f['severity'] == 'error']),
        'incoming_count': tdb.incomingCount(),
    }))


# ----------------------------------------------------------------------
# Dashboard
# ----------------------------------------------------------------------
@collector.route('/collector')
def collector_dashboard():
    from web_server import get_db, state
    tdb = get_db()
    flags = [dict(r) for r in tdb.getOpenFlags()]
    return render_template('collector.html',
                           devices=[dict(d) for d in tdb.getDevicesWithComms()],
                           flags=flags,
                           score_log=tdb.getScoreEntryLog(limit=100),
                           state=state)


@collector.route('/collector/resolve', methods=['POST'])
def collector_resolve():
    from web_server import get_db
    tdb = get_db()
    flag_id = request.form.get('flag_id', type=int)
    resolution = request.form.get('resolution', 'dismissed')
    if flag_id:
        tdb.resolveFlag(flag_id, resolution)
    return redirect('/collector')
