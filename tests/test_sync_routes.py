"""Sync route render smoke tests.

Regression guard: every GET route the sync UI can reach must render a template
that actually exists.  /sync/send_to_master renders templates/sync_send.html,
which was missing from the repo and the shipped bundle, so hitting the route
returned a 500 Internal Server Error instead of a page.
"""
import sys
import importlib


def _client(db, monkeypatch):
    """Flask test client for the real web_server app, DB swapped to the fixture."""
    sys.modules.pop('web_server', None)
    import web_server
    importlib.reload(web_server)
    monkeypatch.setattr(web_server, 'get_db', lambda: db)
    web_server.app.config['TESTING'] = True
    return web_server.app.test_client()


# GET pages that render without any session/navigation prerequisites.
GET_PAGES = [
    '/sync',
    '/sync/send_to_master',
    '/diag',
    '/qrcode_page',
    '/sync/status',
    '/collect/status',
    '/display',
    '/collector',
]


def test_sync_get_pages_render(seeded_db, monkeypatch):
    db, _ctx = seeded_db
    db.setNavState(match_id=_ctx['match_id'])
    c = _client(db, monkeypatch)
    for path in GET_PAGES:
        r = c.get(path)
        assert r.status_code == 200, f"{path} -> {r.status_code}"


def test_send_to_master_page_renders_with_send_ui(seeded_db, monkeypatch):
    """The route must render the 'send scores to the master' page, not 500."""
    db, _ctx = seeded_db
    db.setDeviceRole('slave')
    c = _client(db, monkeypatch)
    r = c.get('/sync/send_to_master')
    assert r.status_code == 200
    html = r.get_data(as_text=True)
    assert 'Send Scores to Master' in html
    assert '/sync/upload' in html          # the actual upload call
    assert '/sync/get_db' in html          # the local DB download call
