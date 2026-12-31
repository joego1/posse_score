"""Phase 1: DB core for live sync (outbox, identity, ingest, flags, heartbeat)."""


def test_device_id_stable(db):
    did1 = db.getDeviceId()
    did2 = db.getDeviceId()
    assert did1 == did2
    assert did1.startswith("dev-")


def test_device_name_defaults_to_id(db):
    assert db.getDeviceName() == db.getDeviceId()
    db.setDeviceName("Posse 3 Tablet")
    assert db.getDeviceName() == "Posse 3 Tablet"


def test_device_name_defaults_by_role_and_posse(db):
    db.setDeviceRole("master")
    assert db.getDeviceName() == "m1"
    db.setDeviceRole("slave", 1)
    assert db.getDeviceName() == "p1"
    db.setDeviceRole("slave", 4)
    assert db.getDeviceName() == "p4"
    # explicit name wins, clearing reverts to the derived default
    db.setDeviceName("Front Table")
    assert db.getDeviceName() == "Front Table"
    db.setDeviceName("")
    assert db.getDeviceName() == "p4"


def test_master_url_roundtrip(db):
    assert db.getMasterUrl() is None
    db.setMasterUrl("http://192.168.0.200:5000/")
    assert db.getMasterUrl() == "http://192.168.0.200:5000"
    db.setMasterUrl("")
    assert db.getMasterUrl() is None


def test_enqueue_and_pending(db):
    eid = db.enqueueEvent("score", {"shooter_alias": "DUSTY", "raw_time": 30.5})
    assert eid is not None
    assert db.countPending() == 1
    rows = db.getPendingEvents()
    assert len(rows) == 1
    assert rows[0]["event_type"] == "score"

    db.markDelivered([eid])
    assert db.countPending() == 0
    assert db.getPendingEvents() == []


def test_enqueue_idempotent(db):
    eid1 = db.enqueueEvent("score", {"a": 1}, event_id="fixed-id")
    eid2 = db.enqueueEvent("score", {"a": 1}, event_id="fixed-id")
    assert eid1 == eid2 == "fixed-id"
    assert db.countPending() == 1


def test_mark_failed_records_error(db):
    eid = db.enqueueEvent("score", {"a": 1})
    db.markFailed([eid], "connection refused")
    row = db.getPendingEvents()[0]
    assert row["attempts"] == 1
    assert "connection refused" in row["last_error"]
    assert db.countPending() == 1


def test_score_stage_writes_source_device_id(seeded_db):
    db, ctx = seeded_db
    db.score_stage(ctx["match_id"], ctx["shooter_a_id"], ctx["stage_id"],
                   raw_time=30.0, misses=1, source_device_id="dev-abc")
    score = db.get_shooter_stage_score(ctx["match_id"], ctx["shooter_a_id"], ctx["stage_id"])
    assert score["source_device_id"] == "dev-abc"


def test_record_incoming_event_dedupe(db):
    ev = {"event_id": "e1", "device_id": "dev-1", "type": "score",
          "shooter_alias": "DUSTY", "stage_number": 1}
    assert db.recordIncomingEvent(ev) is True
    assert db.recordIncomingEvent(ev) is False


def test_touch_device_and_heartbeat(db):
    db.touchDevice({"device_id": "dev-1", "device_name": "T1", "posse": 2})
    db.recordHeartbeat("dev-1", device_name="T1", posse=2, ping_ms=12, ip="10.0.0.5")
    devs = db.getDevices()
    assert len(devs) == 1
    assert devs[0]["device_id"] == "dev-1"
    assert devs[0]["last_ping_ms"] == 12

    comms = db.getDevicesWithComms()
    assert comms[0]["comms_state"] == "up"


def test_device_comms_down_when_stale(db):
    db.recordHeartbeat("dev-9", device_name="old", ping_ms=5)
    # backdate the ping well beyond the stale window
    db.conn.execute(
        "UPDATE sync_devices SET last_ping_at=datetime('now','-600 seconds'), "
        "last_seen=datetime('now','-600 seconds') WHERE device_id='dev-9'")
    db.conn.commit()
    comms = db.getDevicesWithComms()
    assert comms[0]["comms_state"] == "down"


def test_audit_flags(db):
    ev = {"event_id": "e2", "device_id": "dev-1", "device_name": "T1",
          "shooter_alias": "DUSTY", "stage_number": 1}
    db.createFlag("duplicate_score", "warn", ev, "duplicate", {"n": 2})
    flags = db.getOpenFlags()
    assert len(flags) == 1
    assert flags[0]["rule"] == "duplicate_score"
    fid = flags[0]["flag_id"]
    db.resolveFlag(fid, "acknowledged")
    assert db.getOpenFlags() == []
    assert db.getFlag(fid)["resolution"] == "acknowledged"
