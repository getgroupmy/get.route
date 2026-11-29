"""The stress test on the Try it tab: N calls, P at a time, followed and stopped from the console."""
import time
from urllib.parse import parse_qs, urlparse

from app import stress
from tests.conftest import ADMIN, add_server

TRIP = {"from": "3.158,101.712", "to": "3.134,101.686"}


def _wait(c, job_id, seconds=10):
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        x = c.get(f"/admin/api/stress/{job_id}", headers=ADMIN).json()
        if not x["running"]:
            return x
        time.sleep(0.05)
    raise AssertionError("the stress test did not finish")


def _routes(fake):
    return [r for r in fake.calls if r.url.path.endswith("/routes/search")]


def test_a_stress_test_runs_every_call_and_sums_them_up(env):
    c, fake = env
    add_server(c, "Mac mini", "mac")
    r = c.post("/admin/api/stress", json={**TRIP, "calls": 12, "parallel": 4}, headers=ADMIN)
    assert r.status_code == 202, r.text
    x = _wait(c, r.json()["id"])
    assert x["done"] == 12 and x["answered"] == 12 and x["failed"] == 0
    assert x["by_server"] == [{"server": "Mac mini", "calls": 12}]
    assert x["ms"]["median"] is not None and len(x["results"]) == 12
    # different trips: every call's start and end moved a little, so none repeat
    trips = {(q["from"][0], q["to"][0]) for q in (parse_qs(urlparse(str(r.url)).query) for r in _routes(fake))}
    assert len(trips) == 12
    for a, b in trips:
        assert abs(float(a.split(",")[0]) - 3.158) <= stress.JITTER_DEG + 1e-9
    actions = [a["action"] for a in c.get("/admin/api/audit", headers=ADMIN).json()]
    assert "stress.start" in actions and "stress.finish" in actions


def test_the_same_trip_and_one_server_with_failures(env):
    c, fake = env
    add_server(c, "Mac mini", "mac")
    nas = add_server(c, "NAS pool", "nas")
    fake.answers["nas"] = 502
    r = c.post("/admin/api/stress", json={**TRIP, "calls": 5, "parallel": 2, "vary": False, "server_id": nas["id"]},
               headers=ADMIN)
    x = _wait(c, r.json()["id"])
    assert x["server"] == "NAS pool" and x["failed"] == 5 and x["answered"] == 0
    assert x["errors"][0]["calls"] == 5 and "nas says 502" in x["errors"][0]["error"]
    assert {r.url.host for r in _routes(fake)} == {"nas"}
    assert len({str(r.url) for r in _routes(fake)}) == 1  # the same trip every time
    # straight to one server: it isn't put to rest for real traffic
    assert c.post("/admin/api/try", json=TRIP, headers=ADMIN).json()["server"] == "Mac mini"
    srv = {s["name"]: s for s in c.get("/admin/api/backends", headers=ADMIN).json()}
    assert srv["NAS pool"]["resting_seconds"] == 0


def test_limits_one_at_a_time_and_stop(env):
    c, fake = env
    add_server(c, "Mac mini", "mac")
    assert c.post("/admin/api/stress", json={**TRIP, "calls": 101, "parallel": 2}, headers=ADMIN).status_code == 422
    assert c.post("/admin/api/stress", json={**TRIP, "calls": 5, "parallel": 11}, headers=ADMIN).status_code == 422
    slow = fake.handler

    def slower(request):
        time.sleep(0.05)
        return slow(request)

    from app import proxy
    import httpx
    proxy.transport = httpx.MockTransport(slower)
    proxy.reset_http()
    first = c.post("/admin/api/stress", json={**TRIP, "calls": 100, "parallel": 1}, headers=ADMIN).json()
    again = c.post("/admin/api/stress", json={**TRIP, "calls": 5, "parallel": 1}, headers=ADMIN)
    assert again.status_code == 409
    assert c.get("/admin/api/stress", headers=ADMIN).json()["running"]["id"] == first["id"]
    c.post(f"/admin/api/stress/{first['id']}/stop", headers=ADMIN)
    x = _wait(c, first["id"])
    assert x["stopped"] and x["done"] < 100
