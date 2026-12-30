#!/usr/bin/env python3
"""Comms diagnostic for Posse Score sync.

Run from command mode (``diag``) or ``python sync_diag.py``.  Works on both a
slave tablet (checks the master link end-to-end) and a master (reports the
devices it has heard from plus open audit flags).  Pure read-only: it never
enqueues, mutates, or blocks scoring.
"""
import http.client
import json
import os
import socket
import time
from datetime import datetime
from urllib.parse import urlparse

# Master /collect/ping returns {"pong": true, "now": "<iso>"}; the field name
# below must match collector.collect_ping().
_PING_PATH = '/collect/ping'
_SERVER_TIME_KEY = 'now'


class Report:
    """Ordered list of (ok, label, detail) check rows with a text renderer."""

    def __init__(self):
        self.rows = []

    def add(self, ok, label, detail=''):
        self.rows.append((ok, label, detail))
        return ok

    def ok(self, label, detail=''):
        return self.add(True, label, detail)

    def bad(self, label, detail=''):
        return self.add(False, label, detail)

    def as_text(self):
        lines = ["Posse Score - sync diagnostics  " + datetime.now().isoformat(timespec='seconds'),
                 "-" * 60]
        for ok, label, detail in self.rows:
            lines.append("  [%s] %s" % ('OK ' if ok else 'FAIL', label) +
                         (("  (%s)" % detail) if detail else ""))
        fails = sum(1 for ok, _, _ in self.rows if not ok)
        lines.append("-" * 60)
        lines.append("  %d/%d checks passed" % (len(self.rows) - fails, len(self.rows)))
        return "\n".join(lines)


def run_diag(db_getter, timeout=3):
    """Build a diagnostic Report.  Never raises; failures become FAIL rows."""
    r = Report()
    try:
        db = db_getter()
    except Exception as e:
        r.bad("open local DB", str(e))
        return r

    role = db.getDeviceRole() or '(none)'
    mode = db.getSetting('live_sync_mode') or 'off'
    url = db.getMasterUrl()
    r.ok("local DB open", "role=%s, live_sync_mode=%s" % (role, mode))

    # 1. outbox backlog (informational)
    try:
        pend = db.countPending()
        r.ok("outbox backlog", "%d pending" % pend)
    except Exception as e:
        r.bad("outbox backlog", str(e))

    # 2. is this device actually syncing?
    if mode != 'slave' and role != 'master':
        r.ok("sync not active (mode off)", "mode off - nothing to check")
        return r

    if role == 'master':
        # master: report the slaves it has heard from + open flags
        try:
            devices = db.getDevicesWithComms()
            if not devices:
                r.ok("slaves seen", "none yet")
            for d in devices:
                r.ok("slave %s" % (d.get('device_name') or d.get('device_id')),
                     "posse=%s state=%s age=%ss" % (d.get('posse'),
                                                    d.get('comms_state'),
                                                    d.get('age_sec')))
            flags = db.getOpenFlags()
            r.ok("open audit flags", str(len(flags)))
        except Exception as e:
            r.bad("master device/flag query", str(e))
        return r

    # --- slave checks ---
    if not url:
        r.bad("master_url configured", "empty - set with `master <url>` or in the sync UI")
        return r
    u = urlparse(url)
    r.ok("master_url", url)
    if not u.hostname:
        r.bad("master_url parse", "no host")
        return r

    # host resolves
    try:
        ip = socket.gethostbyname(u.hostname)
        r.ok("host resolves", "%s -> %s" % (u.hostname, ip))
    except Exception as e:
        r.bad("host resolves", str(e))

    # TCP connect
    port = u.port or 80
    try:
        s = socket.create_connection((u.hostname, port), timeout=timeout)
        s.close()
        r.ok("TCP connect", "%s:%s" % (u.hostname, port))
    except Exception as e:
        r.bad("TCP connect", str(e))
        return r

    # HTTP ping + RTT + clock skew
    try:
        t0 = time.time()
        conn = http.client.HTTPConnection(u.hostname, port, timeout=timeout)
        body = json.dumps({'device_id': db.getDeviceId(),
                           'device_name': db.getDeviceName(),
                           'posse': db.getAssignedPosse()})
        conn.request('POST', _PING_PATH, body=body,
                     headers={'Content-Type': 'application/json',
                              'X-Requested-With': 'XMLHttpRequest'})
        resp = conn.getresponse()
        payload = resp.read()
        conn.close()
        rtt = round((time.time() - t0) * 1000)
        if resp.status == 200:
            srv = json.loads(payload).get(_SERVER_TIME_KEY)
            r.ok("HTTP %s" % _PING_PATH,
                 "HTTP 200, rtt %dms, master_time=%s" % (rtt, srv))
            try:
                skew = (datetime.fromisoformat(srv) - datetime.now()).total_seconds()
                r.add(abs(skew) < 120, "clock skew vs master",
                      "%+.1fs" % skew + ("" if abs(skew) < 120 else "  <-- large; fix device clocks"))
            except Exception:
                pass
        else:
            r.bad("HTTP %s" % _PING_PATH,
                  "HTTP %s: %r" % (resp.status, payload[:120]))
    except Exception as e:
        r.bad("HTTP %s" % _PING_PATH, str(e))

    # backup dir writable
    bdir = os.path.join(os.environ.get('HOME', '.'), 'Downloads')
    if not os.path.isdir(bdir):
        bdir = os.path.abspath('.')
    try:
        t = os.path.join(bdir, '.posse_diag.tmp')
        open(t, 'w').close()
        os.remove(t)
        r.ok("backup dir writable", bdir)
    except Exception as e:
        r.bad("backup dir writable", "%s: %s" % (bdir, e))

    return r


if __name__ == '__main__':
    import posse_scoring_db

    path = os.environ.get('POSSE_DB', 'posse_scoring.db')
    print(run_diag(lambda: posse_scoring_db.PosseScoringDB(path)).as_text())
