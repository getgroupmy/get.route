"""The API your apps call: GET.route's own paths and answers, so an app that
already talks to a Waze server (GET.ride's Fare AI) only needs this address and
its key. Every path also answers under /waze, as GET.route does."""
from __future__ import annotations

import gzip
import json
import re
import time

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse, Response
from sqlalchemy import select

from .. import proxy
from ..auth import client_for_key, key_from
from ..db import (MAX_DETAIL_BYTES, ApiClient, Backend, RequestDetail, RequestLog, get_setting, iso,
                  session_scope, utcnow)

router = APIRouter(tags=["waze"])

ENDPOINTS = ["routes/search", "jams/search", "alerts/search", "places/search", "places/details", "geocode/reverse"]


def _refuse(status: int, error: str, **headers: str) -> JSONResponse:
    return JSONResponse({"error": error}, status_code=status, headers=headers or None)


def _serve(request: Request, endpoint: str) -> Response:
    started = time.monotonic()
    client = client_for_key(key_from(request))
    if client is None:
        return _refuse(401, "missing or wrong X-Route-Key")
    wait = proxy.take(client.id, client.rate_per_minute)
    if wait:
        msg = f"over this app's limit of {client.rate_per_minute} calls a minute"
        _log(client.id, endpoint, 429, started, None, 0, "over the app's limit per minute",
             request.url.query, json.dumps({"error": msg}).encode(), requester=_requester(request))
        return _refuse(429, msg, **{"Retry-After": str(wait)})
    qs = request.url.query
    r = proxy.forward("/" + endpoint + ("?" + qs if qs else ""))
    _log(client.id, endpoint, r.status, started, r.backend_id, r.attempts, r.error, qs, r.content, r.content_type,
         requester=_requester(request))
    return Response(r.content, status_code=r.status, media_type=r.content_type.split(";")[0] or "application/json")


_USER = re.compile(r"^[A-Za-z0-9._:-]{1,64}$")
_PHONE = re.compile(r"^\+?[0-9]{7,15}$")


def _requester(request: Request) -> tuple[str | None, str | None]:
    """Who the app says the call is for (X-Requested-For-User / -Phone, GET.ride's signed-in
    rider). Kept only with the call's details; anything malformed is dropped, not stored."""
    user = (request.headers.get("x-requested-for-user") or "").strip()
    phone = (request.headers.get("x-requested-for-phone") or "").replace(" ", "").strip()
    return (user if _USER.match(user) else None), (phone if _PHONE.match(phone) else None)


def _log(client_id: str, endpoint: str, status: int, started: float, backend_id: str | None, attempts: int,
         error: str | None, query: str = "", reply: bytes = b"", content_type: str = "application/json",
         requester: tuple[str | None, str | None] = (None, None)) -> None:
    with session_scope() as db:
        row = RequestLog(client_id=client_id, endpoint=endpoint, status=status, ok=status == 200,
                         latency_ms=int((time.monotonic() - started) * 1000), backend_id=backend_id,
                         attempts=attempts, error=(error or None) and error[:300])
        db.add(row)
        if get_setting(db, "details_days") > 0:  # what was asked and answered, for the detail view
            db.flush()
            db.add(RequestDetail(id=row.id, at=row.at, query=query[:4000],
                                 reply_gz=gzip.compress((reply or b"")[:MAX_DETAIL_BYTES]),
                                 reply_bytes=len(reply or b""), content_type=(content_type or "")[:100],
                                 requester_user=requester[0], requester_phone=requester[1]))
        c = db.get(ApiClient, client_id)
        if c is not None:
            c.last_used_at = utcnow()


def _make(endpoint: str):
    def handler(request: Request) -> Response:
        return _serve(request, endpoint)
    handler.__name__ = "get_" + endpoint.replace("/", "_")
    return handler


for _ep in ENDPOINTS:
    for _prefix in ("", "/waze"):
        router.add_api_route(f"{_prefix}/{_ep}", _make(_ep), methods=["GET"], name=f"{_prefix}/{_ep}",
                             include_in_schema=_prefix == "")


@router.post("/warm")
@router.post("/waze/warm", include_in_schema=False)
def warm(request: Request) -> Response:
    """Ask every server to open Chrome ahead of traffic (no Waze call)."""
    if client_for_key(key_from(request)) is None:
        return _refuse(401, "missing or wrong X-Route-Key")
    return JSONResponse({"warmed": proxy.warm_all()})


@router.get("/health")
def health(request: Request) -> Response:
    """Always open. With an app's key it also says when the service last answered
    and last failed (`waze`, as GET.route's /health does, which GET.ride's
    minute-by-minute check reads) and each server's state."""
    with session_scope() as db:
        servers = list(db.scalars(select(Backend).where(Backend.enabled.is_(True)).order_by(Backend.position)))
        n_online = sum(1 for b in servers if b.health_state != "offline")
    out: dict = {"status": "ok" if n_online else "degraded", "service": "get.route", "role": "console",
                 "servers": len(servers), "servers_online": n_online}
    if client_for_key(key_from(request)) is not None:
        st = dict(proxy.status)
        out["waze"] = {"last_ok_at": iso(st["last_ok_at"]), "last_error_at": iso(st["last_error_at"]),
                       "last_error": st["last_error"]}
        out["backends"] = [{"name": b.name, "state": b.health_state or "unchecked",
                            "resting_seconds": proxy.resting_seconds(b.id)} for b in servers]
    return JSONResponse(out)
