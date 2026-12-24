"""The request log's detail view: what a call asked and what it was answered."""
from app import db
from tests.conftest import ADMIN, add_app, add_server

Q = "/routes/search?from=3.158,101.712&to=3.134,101.686&max_routes=1"


def _one_call(c):
    add_server(c, "Mac mini", "mac")
    key = add_app(c)["api_key"]
    assert c.get(Q, headers={"X-Route-Key": key}).status_code == 200
    rows = c.get("/admin/api/logs", headers=ADMIN).json()
    return key, rows[0]


def test_a_call_keeps_what_it_asked_and_answered(env):
    c, _ = env
    key, row = _one_call(c)
    assert row["has_details"] is True
    d = c.get(f"/admin/api/logs/{row['id']}", headers=ADMIN).json()
    assert d["kept"] and d["request"]["path"] == Q
    assert ["from", "3.158,101.712"] in d["request"]["params"] and ["to", "3.134,101.686"] in d["request"]["params"]
    assert d["reply"]["routes"][0]["name"] == "E7" and d["summary"] == "E7: 41.4 km, 48 min, toll 2.47"
    assert d["server"] == "Mac mini" and d["status"] == 200
    # the app's key is never kept, anywhere
    with db.session_scope() as s:
        for t in (db.RequestLog, db.RequestDetail):
            for r in s.query(t):
                assert key not in str(r.__dict__)
    # each look is recorded
    actions = [a["action"] for a in c.get("/admin/api/audit", headers=ADMIN).json()]
    assert "log.view_details" in actions


def test_only_owners_and_admins_open_details(env):
    c, _ = env
    _, row = _one_call(c)
    c.post("/admin/api/admins", json={"username": "dev", "password": "a-long-password-1", "role": "developer"},
           headers=ADMIN)
    c.post("/admin/session/login", json={"username": "dev", "password": "a-long-password-1"})
    assert c.get("/admin/api/logs").status_code == 200  # the list, as before
    assert c.get(f"/admin/api/logs/{row['id']}").status_code == 403


def test_zero_days_keeps_nothing_and_removes_what_was_kept(env):
    c, _ = env
    key, row = _one_call(c)
    assert c.put("/admin/api/settings", json={"details_days": 0}, headers=ADMIN).json()["details_days"] == 0
    d = c.get(f"/admin/api/logs/{row['id']}", headers=ADMIN).json()
    assert d["kept"] is False and "not kept" in d["why"]
    assert c.get(Q, headers={"X-Route-Key": key}).status_code == 200
    assert c.get("/admin/api/logs", headers=ADMIN).json()[0]["has_details"] is False
    with db.session_scope() as s:
        assert s.query(db.RequestDetail).count() == 0


def test_an_app_over_its_limit_keeps_the_refusal(env):
    c, _ = env
    add_server(c, "Mac mini", "mac")
    key = add_app(c, rate_per_minute=1)["api_key"]
    c.get(Q, headers={"X-Route-Key": key})
    assert c.get(Q, headers={"X-Route-Key": key}).status_code == 429
    row = c.get("/admin/api/logs", headers=ADMIN).json()[0]
    d = c.get(f"/admin/api/logs/{row['id']}", headers=ADMIN).json()
    assert d["status"] == 429 and "limit" in d["reply"]["error"]


def test_view_shows_each_trip_points_address_once(env):
    c, fake = env
    handler = fake.handler

    def with_addresses(request):
        if request.url.path.endswith("/geocode/reverse"):
            fake.calls.append(request)
            loc = request.url.params["location"]
            import httpx
            return httpx.Response(200, json={"address": {"address": f"Jalan at {loc}", "street": "Jalan", "city": "KL"},
                                             "timezone": {"id": "Asia/Kuala_Lumpur"}})
        return handler(request)

    from app import proxy
    import httpx
    proxy.transport = httpx.MockTransport(with_addresses)
    proxy.reset_http()
    _, row = _one_call(c)
    d = c.get(f"/admin/api/logs/{row['id']}", headers=ADMIN).json()
    assert d["places"]["from"]["address"] == "Jalan at 3.158,101.712"
    assert d["places"]["to"]["timezone"] == "Asia/Kuala_Lumpur"
    looked = [r for r in fake.calls if r.url.path.endswith("/geocode/reverse")]
    assert len(looked) == 2
    c.get(f"/admin/api/logs/{row['id']}", headers=ADMIN)  # opened again: kept, not looked up again
    assert len([r for r in fake.calls if r.url.path.endswith("/geocode/reverse")]) == 2


def test_an_older_database_gets_the_new_column(tmp_path, monkeypatch):
    import sqlite3
    path = tmp_path / "old.db"
    con = sqlite3.connect(path)
    con.execute("CREATE TABLE request_detail (id INTEGER PRIMARY KEY, at DATETIME, query VARCHAR(4000), "
                "reply_gz BLOB, reply_bytes INTEGER, content_type VARCHAR(100))")
    con.commit(); con.close()
    from app import config
    monkeypatch.setenv("WZ_DATABASE_URL", f"sqlite:///{path}")
    config.get_settings.cache_clear()
    try:
        db.init_db()
        cols = {r[1] for r in sqlite3.connect(path).execute("PRAGMA table_info(request_detail)")}
        assert "places" in cols
    finally:
        monkeypatch.delenv("WZ_DATABASE_URL")
        config.get_settings.cache_clear()
        db.init_db()


def test_view_shows_who_the_call_was_for_as_the_app_sent_it(env):
    c, _ = env
    add_server(c, "Mac mini", "mac")
    key = add_app(c)["api_key"]
    who = {"X-Route-Key": key, "X-Requested-For-User": "5b1f0c2e-1111-2222-3333-444455556666",
           "X-Requested-For-Phone": "+60123456789"}
    assert c.get(Q, headers=who).status_code == 200
    row = c.get("/admin/api/logs", headers=ADMIN).json()[0]
    d = c.get(f"/admin/api/logs/{row['id']}", headers=ADMIN).json()
    assert d["requester"] == {"user": "5b1f0c2e-1111-2222-3333-444455556666", "phone": "+60123456789"}
    # malformed values are dropped, and a call without them says nothing
    c.get(Q, headers={"X-Route-Key": key, "X-Requested-For-User": "x" * 200, "X-Requested-For-Phone": "call me"})
    c.get(Q, headers={"X-Route-Key": key})
    rows = c.get("/admin/api/logs", headers=ADMIN).json()
    assert c.get(f"/admin/api/logs/{rows[1]['id']}", headers=ADMIN).json()["requester"] is None
    assert c.get(f"/admin/api/logs/{rows[0]['id']}", headers=ADMIN).json()["requester"] is None


def test_the_requester_is_not_passed_on_to_the_waze_servers(env):
    c, fake = env
    add_server(c, "Mac mini", "mac")
    key = add_app(c)["api_key"]
    c.get(Q, headers={"X-Route-Key": key, "X-Requested-For-User": "u-1", "X-Requested-For-Phone": "+60123456789"})
    sent = [r for r in fake.calls if r.url.path.endswith("/routes/search")][-1]
    assert "x-requested-for-phone" not in sent.headers and "x-requested-for-user" not in sent.headers
