from __future__ import annotations

import logging
import ipaddress
import secrets
import time
import uuid
from collections import deque
from pathlib import Path

from fastapi import Depends, FastAPI, HTTPException, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from sqlalchemy import inspect, select, text
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session, selectinload
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from app.api.deps import CSRF_COOKIE, get_client_ip
from app.api.v1.admin import router as admin_router
from app.api.v1.allocations import router as allocations_router
from app.api.v1.auth import router as auth_router
from app.api.v1.checkins import router as checkins_router
from app.api.v1.courts import router as courts_router
from app.api.v1.events import router as events_router
from app.api.v1.matches import router as matches_router
from app.api.v1.organizer import router as organizer_router
from app.api.v1.public_events import _fee_config_values, _public_event, router as public_events_router
from app.api.v1.storage import router as storage_router
from app.api.v1.tournament_rounds import router as tournament_rounds_router
from app.api.v1.registrations import router as registrations_router
from app.api.v1.cashfree import router as cashfree_router
from app.api.v1.refunds import router as refunds_router
from app.api.v1.race_results import router as race_results_router
from app.api.v1.announcements import router as announcements_router
from app.api.v1.push_notifications import router as push_notifications_router
from app.api.v1.privacy import router as privacy_router
from app.api.v1.telemetry import router as telemetry_router
from app.api.v1.whatsapp import router as whatsapp_router
from app.config import get_settings
from app.infrastructure.storage.factory import get_storage_service
from app.services.rate_limit_service import RateLimitExceeded, enforce_public_read_limit, prune_rate_limit_buckets
from app.services.observability_service import record_request
from db import SessionLocal, engine, get_db
from models import Event, EventCategory
from schemas import EventOut

settings = get_settings()
logger = logging.getLogger("sportpass.api")


class RequestBodyLimitMiddleware:
    """Bound a selected request body before multipart parsing starts."""

    def __init__(self, app: ASGIApp, *, exact_paths: tuple[str, ...], suffixes: tuple[str, ...], max_bytes: int) -> None:
        self.app = app
        self.exact_paths = exact_paths
        self.suffixes = suffixes
        self.max_bytes = max_bytes

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        path = scope.get("path", "")
        limited_path = path in self.exact_paths or any(path.endswith(suffix) for suffix in self.suffixes)
        if scope.get("type") != "http" or scope.get("method") != "POST" or not limited_path:
            await self.app(scope, receive, send)
            return

        headers = {key.lower(): value for key, value in scope.get("headers", [])}
        content_length = headers.get(b"content-length")
        if content_length:
            try:
                if int(content_length) > self.max_bytes:
                    await self._reject(send)
                    return
            except ValueError:
                await self._reject(send, status_code=400, detail="Invalid Content-Length")
                return

        messages = deque[Message]()
        total = 0
        while True:
            message = await receive()
            if message["type"] == "http.disconnect":
                return
            messages.append(message)
            total += len(message.get("body", b""))
            if total > self.max_bytes:
                await self._reject(send)
                return
            if not message.get("more_body", False):
                break

        async def replay_receive() -> Message:
            if messages:
                return messages.popleft()
            return {"type": "http.disconnect"}

        await self.app(scope, replay_receive, send)

    async def _reject(self, send: Send, *, status_code: int = 413, detail: str = "Request body is too large") -> None:
        body = (f'{{"detail":"{detail}"}}').encode("utf-8")
        await send({"type": "http.response.start", "status": status_code, "headers": [(b"content-type", b"application/json"), (b"content-length", str(len(body)).encode())]})
        await send({"type": "http.response.body", "body": body})

app = FastAPI(
    title="Sport Pass API",
    version="0.1.0",
    docs_url=None if settings.is_production else "/docs",
    redoc_url=None if settings.is_production else "/redoc",
    openapi_url=None if settings.is_production else "/openapi.json",
)
app.include_router(auth_router, prefix="/api/v1/auth", tags=["auth"])
app.include_router(admin_router, prefix="/api/v1/admin", tags=["admin"])
app.include_router(public_events_router, prefix="/api/v1", tags=["public-events"])
app.include_router(storage_router, prefix="/api/v1/storage", tags=["storage"])
app.include_router(registrations_router, prefix="/api/v1", tags=["registrations"])
app.include_router(cashfree_router, prefix="/api/v1", tags=["cashfree"])
app.include_router(checkins_router, prefix="/api/v1/organizer/checkins", tags=["organizer-checkins"])
app.include_router(courts_router, prefix="/api/v1/organizer", tags=["organizer-courts"])
app.include_router(matches_router, prefix="/api/v1/organizer", tags=["organizer-matches"])
app.include_router(tournament_rounds_router, prefix="/api/v1/organizer", tags=["organizer-tournament-rounds"])
app.include_router(organizer_router, prefix="/api/v1/organizer", tags=["organizer"])
app.include_router(events_router, prefix="/api/v1/organizer", tags=["organizer-events"])
app.include_router(allocations_router, prefix="/api/v1/organizer", tags=["organizer-allocation"])
app.include_router(refunds_router, prefix="/api/v1", tags=["refunds"])
app.include_router(race_results_router, prefix="/api/v1", tags=["organizer-race-results", "public-race-results"])
app.include_router(announcements_router, prefix="/api/v1", tags=["announcements"])
app.include_router(push_notifications_router, prefix="/api/v1", tags=["push-notifications"])
app.include_router(privacy_router, prefix="/api/v1")
app.include_router(telemetry_router, prefix="/api/v1/telemetry", tags=["telemetry"])
app.include_router(whatsapp_router, prefix="/api/v1", tags=["whatsapp"])

app.add_middleware(
    CORSMiddleware,
    allow_origins=list(settings.frontend_origins),
    allow_credentials=True,
    allow_methods=["GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"],
    allow_headers=["Accept", "Authorization", "Content-Type", "X-CSRF-Token", "X-Request-ID", "Idempotency-Key", "X-Order-Token"],
)
app.add_middleware(
    RequestBodyLimitMiddleware,
    exact_paths=("/api/v1/auth/organizer-signup",),
    suffixes=(
        "/paid-verification/documents",
        "/logo",
        "/payment-settings/qr",
        "/banner",
        "/images",
    ),
    max_bytes=settings.storage_max_upload_bytes + 256_000,
)

# Cloudflare should still enforce a broader distributed WAF limit at the edge.
# This application-level limit uses the shared database bucket table so it
# remains effective across multiple workers and instances.


def _public_client_ip(request: Request) -> str:
    return get_client_ip(request)


@app.middleware("http")
async def public_read_rate_limit(request: Request, call_next):
    is_public_read = request.method == "GET" and (
        request.url.path.startswith("/api/v1/") or request.url.path in {"/events"} or request.url.path.startswith("/events/")
    ) and not request.url.path.startswith("/api/v1/admin/")
    if is_public_read:
        client_ip = _public_client_ip(request)
        # Use the test application's database override when one is installed;
        # production uses the normal shared SessionLocal pool.
        db_override = app.dependency_overrides.get(get_db)
        override_generator = db_override() if db_override else None
        db = next(override_generator) if override_generator else SessionLocal()
        try:
            enforce_public_read_limit(db, client_ip=client_ip)
            db.commit()
        except RateLimitExceeded as exc:
            db.rollback()
            response = JSONResponse(status_code=429, content={"detail": str(exc)})
            response.headers["Retry-After"] = str(exc.retry_after_seconds)
            return response
        finally:
            if override_generator is not None:
                override_generator.close()
            else:
                db.close()
    return await call_next(request)


def _safe_request_id(value: str | None) -> str:
    if value:
        try:
            return str(uuid.UUID(value))
        except ValueError:
            pass
    return str(uuid.uuid4())


def _apply_security_headers(response: JSONResponse) -> None:
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["X-Frame-Options"] = "DENY"
    response.headers["Referrer-Policy"] = "strict-origin-when-cross-origin"
    response.headers["Permissions-Policy"] = "camera=(), microphone=(), geolocation=()"
    response.headers["Cross-Origin-Opener-Policy"] = "same-origin"
    response.headers["Cross-Origin-Resource-Policy"] = "same-site"
    response.headers["X-Permitted-Cross-Domain-Policies"] = "none"
    response.headers["Content-Security-Policy"] = "default-src 'none'; frame-ancestors 'none'; base-uri 'none'"
    if settings.is_production:
        response.headers["Strict-Transport-Security"] = "max-age=31536000; includeSubDomains"


@app.middleware("http")
async def security_and_observability_middleware(request: Request, call_next):
    # Production ingress terminates TLS. Keep generated redirects on HTTPS
    # without enabling Uvicorn client-address rewriting or trusting headers.
    if settings.is_production:
        request.scope["scheme"] = "https"
    request_id = _safe_request_id(request.headers.get("X-Request-ID"))
    request.state.request_id = request_id
    started = time.perf_counter()
    try:
        response = await call_next(request)
    except Exception as exc:
        logger.exception("request_failed", extra={"request_id": request_id, "method": request.method})
        detail = "Internal server error"
        if settings.environment != "production":
            detail = f"{type(exc).__name__}: {exc}"
        response = JSONResponse(status_code=500, content={"detail": detail})

    # Only issue an ambient CSRF cookie when:
    #   1. The incoming request has no CSRF cookie yet (first visit / cleared cookies).
    #   2. The outgoing response is not already setting the CSRF cookie — prevents
    #      producing two conflicting Set-Cookie headers for the same cookie name,
    #      which would cause the stored cookie and the in-header token to diverge
    #      and CSRF validation to fail intermittently.
    #   3. This is not the /auth/csrf endpoint itself — that endpoint is the single
    #      authoritative setter for a fresh token, and letting the middleware also
    #      set a *different* random value on the same response would create a race
    #      between which Set-Cookie the browser honours.
    #
    # Note: response.raw_headers is populated for both Starlette Response objects
    # and for the JSONResponse we construct in the except-branch above, so the
    # guard is reliable regardless of which code path produced the response.
    is_csrf_endpoint = request.url.path.rstrip("/").endswith("/auth/csrf")
    response_sets_csrf = any(
        key.decode("latin-1").lower() == "set-cookie"
        and value.decode("latin-1").startswith(f"{CSRF_COOKIE}=")
        for key, value in response.raw_headers
    )
    if not request.cookies.get(CSRF_COOKIE) and not response_sets_csrf and not is_csrf_endpoint:
        response.set_cookie(
            CSRF_COOKIE,
            secrets.token_urlsafe(32),
            httponly=False,
            secure=settings.is_production,
            samesite="none" if settings.is_production else "lax",
            max_age=7 * 24 * 60 * 60,
            path="/",
        )
    _apply_security_headers(response)
    # Prevent browser and intermediary caches from retaining account, payment,
    # organizer, or administrative responses containing personal data.
    if request.url.path.startswith(("/api/v1/auth/", "/api/v1/admin/", "/api/v1/organizer/")):
        response.headers["Cache-Control"] = "no-store"
        response.headers["Pragma"] = "no-cache"
    route = request.scope.get("route")
    route_path = getattr(route, "path", request.url.path.split("?", 1)[0])
    logger.info(
        "request_completed",
        extra={
            "request_id": request_id,
            "method": request.method,
            "route": route_path,
            "status_code": response.status_code,
            "duration_ms": round((time.perf_counter() - started) * 1000, 2),
        },
    )
    response.headers["X-Request-ID"] = request_id
    try:
        db_override = app.dependency_overrides.get(get_db)
        override_result = db_override() if db_override else None
        override_generator = override_result if hasattr(override_result, "__next__") else None
        db = next(override_generator) if override_generator is not None else (override_result or SessionLocal())
        try:
            record_request(
                db,
                method=request.method,
                path=request.url.path,
                status_code=response.status_code,
                response_time_ms=round((time.perf_counter() - started) * 1000),
                client_ip=_public_client_ip(request),
                user_agent=request.headers.get("user-agent"),
                rate_limited=response.status_code == 429,
                request_id=request_id,
            )
            db.commit()
        finally:
            if override_generator is not None:
                override_generator.close()
            else:
                db.close()
    except (SQLAlchemyError, TypeError, StopIteration):
        logger.warning("traffic_observation_failed", extra={"request_id": request_id}, exc_info=True)
    return response


def _run_migrations() -> None:
    if not settings.auto_migrate:
        return

    # Local SQLite is an isolated development/test database. Several historical
    # PostgreSQL migrations use ALTER CONSTRAINT operations SQLite cannot run;
    # create the current metadata directly instead of leaving local tests unable
    # to start. Production is already required to use PostgreSQL.
    if settings.database_url.startswith("sqlite") and not settings.is_production:
        from db import Base

        Base.metadata.create_all(bind=engine)
        return

    from alembic import command
    from alembic.config import Config

    base_dir = Path(__file__).resolve().parent
    cfg = Config(str(base_dir / "alembic.ini"))
    cfg.set_main_option("script_location", str(base_dir / "migrations"))
    cfg.set_main_option("prepend_sys_path", str(base_dir))
    cfg.set_main_option("sqlalchemy.url", settings.database_url)

    with engine.connect() as conn:
        inspector = inspect(conn)
        if not inspector.has_table("alembic_version"):
            tables = set(inspector.get_table_names())
            if {"events", "ticket_tiers"}.issubset(tables):
                command.stamp(cfg, "0001_initial")

    command.upgrade(cfg, "head")


@app.on_event("startup")
def on_startup() -> None:
    try:
        _run_migrations()
    except ModuleNotFoundError:
        if settings.is_production:
            raise
        from db import Base

        Base.metadata.create_all(bind=engine)

    from db import SessionLocal
    try:
        with SessionLocal() as db:
            prune_rate_limit_buckets(db)
            db.commit()
    except SQLAlchemyError:
        logger.warning("rate_limit_bucket_prune_failed", exc_info=True)
    from app.services.cashfree_recovery import start_recovery_worker
    from app.services.announcement_service import start_announcement_worker
    app.state.cashfree_recovery = start_recovery_worker(SessionLocal, engine)
    app.state.announcement_worker = start_announcement_worker(SessionLocal, engine)
    from app.services.waitlist_service import start_worker
    app.state.waitlist_worker = start_worker(SessionLocal, engine)
    from app.services.privacy_retention import start_privacy_retention_worker
    app.state.privacy_retention_worker = start_privacy_retention_worker(SessionLocal, engine)
    from app.services.observability_service import start_observability_retention_worker
    app.state.observability_retention_worker = start_observability_retention_worker(SessionLocal)


@app.on_event("shutdown")
def stop_cashfree_recovery() -> None:
    waitlist = getattr(app.state, "waitlist_worker", None)
    if waitlist:
        waitlist[0].set()
        waitlist[2].set()
        waitlist[1].join(timeout=2)
    recovery = getattr(app.state, "cashfree_recovery", None)
    if recovery:
        stop, worker = recovery
        stop.set()
        if worker.is_alive():
            worker.join(timeout=2)
    announcement = getattr(app.state, "announcement_worker", None)
    if announcement:
        stop, worker = announcement
        stop.set()
        if worker.is_alive():
            worker.join(timeout=2)
    privacy_retention = getattr(app.state, "privacy_retention_worker", None)
    if privacy_retention:
        stop, worker = privacy_retention
        stop.set()
        if worker.is_alive():
            worker.join(timeout=2)
    observability_retention = getattr(app.state, "observability_retention_worker", None)
    if observability_retention:
        stop, worker = observability_retention
        stop.set()
        if worker.is_alive():
            worker.join(timeout=2)


@app.api_route("/health", methods=["GET", "HEAD"])
def health() -> dict[str, str]:
    return {"status": "ok"}


@app.get("/ready")
def readiness(db: Session = Depends(get_db)) -> dict[str, str]:
    try:
        db.execute(text("SELECT 1"))
    except SQLAlchemyError as exc:
        logger.warning("readiness_failed", extra={"error_type": type(exc).__name__})
        raise HTTPException(status_code=503, detail="Service not ready") from exc
    return {"status": "ready"}


@app.get("/events", response_model=list[EventOut])
def list_events(
    db: Session = Depends(get_db),
    storage=Depends(get_storage_service),
) -> list[dict]:
    events = db.scalars(
        select(Event)
        .options(
            selectinload(Event.organization),
            selectinload(Event.tickets),
            selectinload(Event.categories).selectinload(EventCategory.tickets),
        )
        .where(Event.status == "published", Event.archived_at.is_(None))
        .order_by(Event.start_date)
    ).unique().all()
    fee_bps, fee_min, fee_max, fee_fixed = _fee_config_values(db)
    return [_public_event(event, storage, fee_percentage_basis_points=fee_bps, fee_minimum_paise=fee_min, fee_maximum_paise=fee_max, fee_fixed_paise=fee_fixed) for event in events]


@app.get("/events/{event_id}", response_model=EventOut)
def get_event(
    event_id: str,
    db: Session = Depends(get_db),
    storage=Depends(get_storage_service),
) -> dict:
    try:
        event_uuid = uuid.UUID(event_id)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail="Invalid event id") from exc
    event = db.scalar(
        select(Event)
        .options(
            selectinload(Event.organization),
            selectinload(Event.tickets),
            selectinload(Event.categories).selectinload(EventCategory.tickets),
        )
        .where(Event.id == event_uuid, Event.status == "published", Event.archived_at.is_(None))
    )
    if event is None:
        raise HTTPException(status_code=404, detail="Event not found")
    fee_bps, fee_min, fee_max, fee_fixed = _fee_config_values(db)
    return _public_event(event, storage, fee_percentage_basis_points=fee_bps, fee_minimum_paise=fee_min, fee_maximum_paise=fee_max, fee_fixed_paise=fee_fixed)

from app.api.v1.products import router as products_router
app.include_router(products_router, prefix="/api/v1", tags=["product-sales"])
