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
