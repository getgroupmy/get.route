"""Stress test for the Try it tab: N route calls, P at a time, run in the
background so the console page can follow it and stop it.

Each call is a real /routes/search. The Waze servers keep a route they
answered for 5 minutes, so with "different trips" every call's start and end
are moved by up to about 500 m (random, the same distance class as the trip
given): every call is then a fresh Waze lookup, not a copy from memory. Only
one test runs at a time, and its size is capped, because every call is a real
Waze call from the office's address.

"Through the service" calls go exactly as an app's do (servers in order,
failover, rests), so a server that fails during the test rests for real
traffic too. "One server" calls go straight to that server with its own time
limit and never put it to rest.
"""
from __future__ import annotations

import random
import re
import secrets
import threading
import time
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from urllib.parse import urlencode

from sqlalchemy import select

from . import proxy
from .db import Backend, audit, session_scope

MAX_CALLS = 100
MAX_PARALLEL = 10
JITTER_DEG = 0.0045  # about 500 m
KEEP_SECONDS = 3600  # a finished test's result is kept this long

_LATLNG = re.compile(r"^\s*(-?\d+(?:\.\d+)?)\s*,\s*(-?\d+(?:\.\d+)?)\s*$")


@dataclass
class Call:
    n: int
    status: int | None
    ms: int
    server: str | None
    error: str | None


@dataclass
class Job:
    id: str
    calls: int
    parallel: int
    vary: bool
    server_id: str | None
    server_name: str
    started_by: str
    started: float = field(default_factory=time.monotonic)
    started_at: float = field(default_factory=time.time)
    finished: float | None = None
    stop: bool = False
    results: list[Call] = field(default_factory=list)
    lock: threading.Lock = field(default_factory=threading.Lock)


_jobs: dict[str, Job] = {}
_running: Job | None = None
_guard = threading.Lock()


def _jitter(point: str, rng: random.Random) -> str:
    m = _LATLNG.match(point)
    if not m:
        return point
    lat, lng = float(m.group(1)), float(m.group(2))
    return f"{lat + rng.uniform(-JITTER_DEG, JITTER_DEG):.6f},{lng + rng.uniform(-JITTER_DEG, JITTER_DEG):.6f}"


def can_vary(origin: str, to: str) -> bool:
    return bool(_LATLNG.match(origin) and _LATLNG.match(to))


def running() -> Job | None:
    return _running if _running and _running.finished is None else None


def start(origin: str, to: str, calls: int, parallel: int, vary: bool, server_id: str | None,
          actor: str) -> Job:
    """Start a test in the background; ValueError if one is already running or the server is unknown."""
    global _running
    calls = max(1, min(MAX_CALLS, int(calls)))
    parallel = max(1, min(MAX_PARALLEL, int(parallel), calls))
    vary = vary and can_vary(origin, to)
    target: proxy.Target | None = None
    if server_id:
        with session_scope() as db:
            b = db.get(Backend, server_id)
            if b is None:
                raise ValueError("unknown server")
            target = proxy.Target(b.id, b.name, b.url.rstrip("/"), b.key, b.timeout_ms, b.rest_seconds)
    with _guard:
        if running():
            raise ValueError("a stress test is already running")
        job = Job(secrets.token_hex(6), calls, parallel, vary, server_id,
                  target.name if target else "through the service (servers in order)", actor)
        _jobs[job.id] = job
        _running = job
    _forget_old()
    threading.Thread(target=_run, args=(job, origin, to, target), daemon=True, name=f"stress-{job.id}").start()
    return job


def _run(job: Job, origin: str, to: str, target: proxy.Target | None) -> None:
    rng = random.Random()
    names = _server_names()

    def one(n: int) -> None:
        if job.stop:
            return
        a, b = (_jitter(origin, rng), _jitter(to, rng)) if job.vary else (origin, to)
        path = "/routes/search?" + urlencode({"from": a, "to": b, "max_routes": 1})
        t0 = time.monotonic()
        if target is None:
            r = proxy.forward(path)
            call = Call(n, r.status, int((time.monotonic() - t0) * 1000), names.get(r.backend_id or ""),
                        None if r.status == 200 else (r.error or f"HTTP {r.status}"))
        else:
            call = _direct(n, target, path, t0)
        with job.lock:
            job.results.append(call)

    try:
        with ThreadPoolExecutor(max_workers=job.parallel, thread_name_prefix=f"stress-{job.id}") as pool:
            list(pool.map(one, range(1, job.calls + 1)))
    finally:
        job.finished = time.monotonic()
        x = summary(job)
        try:
            with session_scope() as db:
                audit(db, job.started_by, "stress.finish", job.id,
                      f"{x['done']}/{x['calls']} calls, {x['answered']} answered, {x['failed']} failed, "
                      f"median {x['ms']['median']} ms, {x['per_minute']}/min" + (" (stopped)" if job.stop else ""))
        except Exception:  # noqa: BLE001  (the result is still shown in the console)
            pass


def _direct(n: int, t: proxy.Target, path: str, t0: float) -> Call:
    headers = {"accept": "application/json"}
    if t.key:
        headers["X-Route-Key"] = t.key
    try:
        r = proxy.http().get(t.url + path, headers=headers, timeout=t.timeout_ms / 1000)
    except Exception as e:  # noqa: BLE001
        kind = "no answer within %.1f s" % (t.timeout_ms / 1000) if "Timeout" in type(e).__name__ else type(e).__name__
        return Call(n, None, int((time.monotonic() - t0) * 1000), t.name, kind)
    err = None if r.status_code == 200 else (proxy._short(r) or f"HTTP {r.status_code}")
    return Call(n, r.status_code, int((time.monotonic() - t0) * 1000), t.name, err)


def _server_names() -> dict[str, str]:
    with session_scope() as db:
        return {b.id: b.name for b in db.scalars(select(Backend))}


def _forget_old() -> None:
    now = time.monotonic()
    for k in [k for k, j in _jobs.items() if j.finished and now - j.finished > KEEP_SECONDS]:
        _jobs.pop(k, None)


def get(job_id: str) -> Job | None:
    return _jobs.get(job_id)


def stop(job_id: str) -> bool:
    j = _jobs.get(job_id)
    if j is None:
        return False
    j.stop = True
    return True


def _pct(values: list[int], p: float) -> int | None:
    if not values:
        return None
    v = sorted(values)
    return v[min(len(v) - 1, int(round(p * (len(v) - 1))))]


def summary(job: Job) -> dict:
    with job.lock:
        res = list(job.results)
    ok = [c for c in res if c.status == 200]
    no_route = [c for c in res if c.status in (400, 404)]
    failed = [c for c in res if c.status not in (200, 400, 404)]
    ms_ok = [c.ms for c in ok]
    end = job.finished or time.monotonic()
    elapsed = max(0.001, end - job.started)
    errors = Counter((c.error or "failed") for c in failed).most_common(5)
    by_server = Counter(c.server or "no server answered" for c in res)
    return {
        "id": job.id, "calls": job.calls, "parallel": job.parallel, "vary": job.vary,
        "server": job.server_name, "started_by": job.started_by,
        "done": len(res), "running": job.finished is None, "stopped": job.stop,
        "answered": len(ok), "no_route": len(no_route), "failed": len(failed),
        "seconds": round(elapsed, 1),
        "per_minute": round(len(res) / elapsed * 60, 1),
        "ms": {"min": min(ms_ok) if ms_ok else None, "median": _pct(ms_ok, 0.5), "p90": _pct(ms_ok, 0.9),
               "max": max(ms_ok) if ms_ok else None},
        "by_server": [{"server": k, "calls": v} for k, v in by_server.most_common()],
        "errors": [{"error": k, "calls": v} for k, v in errors],
        "results": [c.__dict__ for c in sorted(res, key=lambda c: c.n)],
    }
