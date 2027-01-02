#!/usr/bin/env python3
"""
tablet_sync.py — slave-side live-sync worker for Posse Score.

A tablet in "slave" live-sync mode scores shooters locally as usual and, in the
background, drains its local outbox (sync_outbox) to the designated master
collector over HTTP.  Delivery is best-effort and never blocks scoring:

  * enqueue is a local SQLite INSERT (see posse_scoring_db.enqueueEvent)
  * a background thread POSTs batches to <master_url>/api/collect/batch
  * on failure, events stay queued (attempts++, last_error) and a JSONL tail +
    full DB snapshot are written to a backup dir for manual recovery

Nothing here runs unless the operator turns live_sync_mode on (see
start_worker / maybe_enqueue), so a single-tablet match behaves exactly as
before.
"""
import json
import os
import threading
import time
from datetime import datetime

_LOCK = threading.RLock()
_STOP = threading.Event()
_STATE = {
    'running': False,
    'last_ok': None,
    'last_err': None,
    'pending': 0,
    'sent_total': 0,
    'backup_err': None,
    'ping_ms': None,
    'last_ping_err': None,
    'master_reachable': None,
}


def get_state():
    """Snapshot of worker status for the /sync/status endpoint and UI chip."""
    with _LOCK:
        return dict(_STATE)


def _set(**kw):
    with _LOCK:
        _STATE.update(kw)


# ----------------------------------------------------------------------
# Event shaping
# ----------------------------------------------------------------------
def _events_from_rows(rows):
    """Turn outbox rows into event dicts (payload JSON + event_id/type)."""
    events = []
    for r in rows:
        try:
            ev = json.loads(r['payload'])
            if not isinstance(ev, dict):
                ev = {'value': ev}
        except Exception:
            ev = {}
        ev.setdefault('event_id', r['event_id'])
        ev.setdefault('type', r['event_type'])
        events.append(ev)
    return events


# ----------------------------------------------------------------------
# Transport (monkeypatched in tests)
# ----------------------------------------------------------------------
def _outgoing_pin(db):
    """4-digit PIN to present to the master (master_pin overrides seed pin)."""
    try:
        for key in ('master_pin', 'match_pin'):
            v = db.getSetting(key)
            if isinstance(v, str) and len(v) == 4 and v.isdigit():
                return v
    except Exception:
        pass
    return None


def _pin_headers(pin):
    return {'X-Match-Pin': pin} if pin else {}


def _post_batch(url, batch, timeout=8, match_id=None, pin=None):
    import requests
    body = {'events': batch}
    if match_id is not None:
        body['match_id'] = match_id
    kwargs = {'json': body, 'timeout': timeout}
    if pin:
        kwargs['headers'] = _pin_headers(pin)
    r = requests.post(url.rstrip('/') + '/collect/events', **kwargs)
    r.raise_for_status()
    return r.json()


def ping_master(db_getter, timeout=5):
    """POST a heartbeat to the master; returns round-trip ms or None.

    Also piggybacks the match roster: the master includes it in the response
    when its revision differs from the one this tablet last saw, and we merge
    it add-only (new shooters added on the master show up here).
    """
    db = db_getter()
    master = db.getMasterUrl()
    if not master:
        _set(master_reachable=None, ping_ms=None, last_ping_err='no master_url configured')
        return None
    match_id = db.getNavState().get('match_id')
    roster_rev = None
    try:
        cached = db.getSetting('roster_rev') or ''
        if match_id and cached.startswith('%s:' % match_id):
            roster_rev = cached.split(':', 1)[1]
    except Exception:
        roster_rev = None
    t0 = time.time()
    try:
        # Imported here (not module level) so a platform whose Python lacks
        # `requests` degrades to a reported error instead of raising at import
        # time — the APK once shipped without `requests`, which made the idle
        # drain raise ModuleNotFoundError and /sync/retry served a 500.
        import requests
        ping_kwargs = {'json': {
            'device_id': db.getDeviceId(),
            'device_name': db.getDeviceName(),
            'posse': db.getAssignedPosse(),
            'match_id': match_id,
            'roster_rev': roster_rev,
        }, 'timeout': timeout}
        pin = _outgoing_pin(db)
        if pin:
            ping_kwargs['headers'] = _pin_headers(pin)
        r = requests.post(master + '/collect/ping', **ping_kwargs)
        r.raise_for_status()
        ms = int((time.time() - t0) * 1000)
        _set(last_err=None, last_ping_err=None, ping_ms=ms, master_reachable=True)
        _apply_ping_roster(db, match_id, r)
        return ms
    except Exception as e:
        _set(last_err=str(e), last_ping_err=str(e), ping_ms=None, master_reachable=False)
        return None


def _apply_ping_roster(db, match_id, response):
    """Merge a roster carried in the ping response. Never raises."""
    try:
        data = response.json() if callable(getattr(response, 'json', None)) else {}
        roster = (data or {}).get('roster')
        if not roster or not match_id:
            return
        if roster.get('match_id') != match_id or roster.get('entries') is None:
            return
        db.applyRosterDelta(match_id, roster['entries'])
        db.setSetting('roster_rev', '%s:%s' % (match_id, roster.get('rev')))
    except Exception:
        pass


def ping_once(db_getter, timeout=5):
    """One-shot reachability probe. Returns True if the master answered."""
    return ping_master(db_getter, timeout=timeout) is not None


# ----------------------------------------------------------------------
# Drain
# ----------------------------------------------------------------------
def drain_once(db_getter, backup_dir=None, timeout=8):
    """Send all pending outbox events to the master. Returns count accepted.

    Safe to call when there is no master configured (returns 0, no error).
    """
    db = db_getter()
    master = db.getMasterUrl()
    if not master:
        _set(pending=db.countPending(), last_err='no master_url configured')
        return 0
    rows = db.getPendingEvents(limit=200)
    if not rows:
        # Nothing to send: still refresh the heartbeat so master_reachable and
        # last_err reflect the CURRENT state instead of a stale value from an
        # earlier drain (e.g. "no master_url configured" before the URL was
        # saved).  This also keeps this tablet visible on the master's comms view.
        # Wrapped so a broken transport (e.g. a platform without `requests`)
        # records the error instead of 500-ing the /sync/retry route.
        try:
            ping_master(db_getter)
        except Exception as e:
            _set(last_ping_err=str(e), master_reachable=False)
        _set(pending=0)
        return 0

    events = _events_from_rows(rows)
    ids = [e['event_id'] for e in events]
    try:
        match_id = db.getNavState().get('match_id')
        pin = _outgoing_pin(db)
        if pin:
            data = _post_batch(master, events, timeout=timeout,
                               match_id=match_id, pin=pin) or {}
        else:
            # Preserve the historical call shape (monkeypatched in tests) when
            # no PIN is configured.
            data = _post_batch(master, events, timeout=timeout,
                               match_id=match_id) or {}
        accepted = set(data.get('accepted', ids))
        ok = [i for i in ids if i in accepted]
        db.markDelivered(ok)
        _set(last_ok=datetime.now().isoformat(timespec='seconds'),
             last_err=None, pending=db.countPending(),
             sent_total=_STATE.get('sent_total', 0) + len(ok))
        return len(ok)
    except Exception as e:
        db.markFailed(ids, e)
        _set(last_err=str(e), pending=db.countPending())
        _backup_on_failure(db, backup_dir)
        return 0


def _backup_on_failure(db, backup_dir):
    """Throttled manual-recovery backup: JSONL tail + full DB snapshot.

    Must never raise — backup is a safety net, not a scoring dependency.
    """
    try:
        import sqlite3
        out_dir = backup_dir or os.path.join(os.environ.get('HOME', '.'), 'Downloads')
        if not os.path.isdir(out_dir):
            out_dir = os.path.abspath('.')
        stamp = datetime.now().strftime('%H%M%S')
        tag = "posse%s" % (db.getAssignedPosse() or 'X')
        jsonl = os.path.join(out_dir, "posse_backup_%s_%s.jsonl" % (tag, stamp))
        with open(jsonl, 'w') as f:
            for ev in _events_from_rows(db.getPendingEvents(limit=1000)):
                f.write(json.dumps(ev) + '\n')
        snap = os.path.join(out_dir, "posse_backup_%s_%s.db" % (tag, stamp))
        dst = sqlite3.connect(snap)
        db.conn.backup(dst)
        dst.close()
        _set(backup_err=None)
        return (jsonl, snap)
    except Exception as e:  # pragma: no cover - defensive
        _set(backup_err=str(e))
        return None


# ----------------------------------------------------------------------
# Enqueue hook (called from the scoring UI when in slave mode)
# ----------------------------------------------------------------------
def maybe_enqueue(db, event_type, event):
    """Enqueue an event only when this tablet is a live-sync slave."""
    try:
        if db.getSetting('live_sync_mode') != 'slave':
            return None
        event.setdefault('device_id', db.getDeviceId())
        event.setdefault('device_name', db.getDeviceName())
        event.setdefault('posse', db.getAssignedPosse())
        return db.enqueueEvent(event_type, event)
    except Exception as e:  # never break scoring
        print("maybe_enqueue failed: %s" % e)
        return None


def maybe_enqueue_roster(db, match_id, alias, full_name=None, sass_number=None,
                         category=None, email=None, posse_number=1,
                         shooting_order=0):
    """Queue a walk-on roster event so the master auto-adds the shooter.

    No-op unless live_sync_mode == 'slave'.  Ordered in the outbox ahead of
    any score events entered for this shooter afterwards.
    """
    event = {
        'type': 'walkon',
        'match_id': match_id,
        'shooter_alias': alias,
        'full_name': full_name,
        'sass_number': sass_number,
        'category': category,
        'email': email,
        'posse_number': posse_number,
        'shooting_order': shooting_order,
    }
    return maybe_enqueue(db, 'walkon', event)


# ----------------------------------------------------------------------
# Background worker
# ----------------------------------------------------------------------
def start_worker(db_getter, interval=10, backup_dir=None):
    """Start the background drain loop. No-op unless live_sync_mode=='slave'."""
    try:
        mode = db_getter().getSetting('live_sync_mode')
    except Exception:
        mode = None
    if _STATE.get('running') or mode != 'slave':
        return
    _STOP.clear()
    _STATE['running'] = True

    def _loop():
        while not _STOP.is_set():
            try:
                drain_once(db_getter, backup_dir)
            except Exception:
                pass
            _STOP.wait(interval)

    threading.Thread(target=_loop, name='tablet-sync', daemon=True).start()


def stop_worker():
    _STOP.set()
    _STATE['running'] = False
