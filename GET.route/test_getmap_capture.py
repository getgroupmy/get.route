"""The pool sends each answer to get.map (getmap_capture.py) without changing it."""
import io
import json
import wsgiref.util

import getmap_capture
import pool_server


def call(path, headers=None):
    path, _, qs = path.partition("?")
    env = {"PATH_INFO": path, "QUERY_STRING": qs, "REQUEST_METHOD": "GET", "wsgi.input": io.BytesIO()}
    wsgiref.util.setup_testing_defaults(env)
    for k, v in (headers or {}).items():
        env["HTTP_" + k.upper().replace("-", "_")] = v
    out = {}
    body = b"".join(pool_server.app(env, lambda status, h, *a: out.update(status=status)))
    return out["status"], body.decode()


def test_pool_answers_are_captured_unchanged(monkeypatch):
    sent = []
    answer = json.dumps({"routes": [{"duration_seconds": 600, "distance_meters": 9000}]})
    monkeypatch.setattr(pool_server, "KEY", "k")
    monkeypatch.setattr(pool_server, "_forward", lambda path: (200, answer.encode()))   # as urllib gives it
    monkeypatch.setattr(getmap_capture, "submit", sent.append)

    status, body = call("/waze/routes/search?from=3.15,101.71&to=3.07,101.52",
                        {"X-Route-Key": "k", "X-Client-Ref": "rider-hash"})
    assert status.startswith("200") and body == answer
    assert len(sent) == 1
    ev = sent[0]
    assert ev["source"] == "get_route" and ev["endpoint"] == "routes_search"
    assert ev["request"] == {"from": "3.15,101.71", "to": "3.07,101.52"}
    assert ev["response"]["routes"][0]["duration_seconds"] == 600 and ev["client_ref"] == "rider-hash"


def test_refused_and_health_calls_are_not_captured(monkeypatch):
    sent = []
    monkeypatch.setattr(pool_server, "KEY", "k")
    monkeypatch.setattr(getmap_capture, "submit", sent.append)
    assert call("/routes/search?from=1,2&to=3,4", {"X-Route-Key": "wrong"})[0].startswith("401")
    status, body = call("/health", {"X-Route-Key": "k"})
    assert status.startswith("200") and json.loads(body)["getmap"]["enabled"] in (True, False)
    assert sent == []


def test_capture_is_off_without_getmap_url(monkeypatch):
    monkeypatch.delenv("GETMAP_URL", raising=False)
    getmap_capture.submit({"source": "get_route"})
    assert getmap_capture.stats["queued"] == 0
