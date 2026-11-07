from __future__ import annotations

import datetime as dt
import hashlib
import hmac
import logging
import re
from collections import Counter, defaultdict
from threading import Event as StopEvent, Thread
from typing import Literal

from sqlalchemy import delete, func, select, text
from sqlalchemy.orm import Session

from app.config import get_settings
from models import TrafficEvent
from app.services.security_signals import alerts, source_label

logger = logging.getLogger(__name__)
RETENTION_DAYS = 30
RETENTION_BATCH_SIZE = 5_000
RETENTION_LOCK_ID = 734021823


_BOT_PATTERN = re.compile(
    r"bot|crawler|spider|slurp|bingpreview|headless|curl|wget|python-requests|scrapy|"
    r"httpclient|go-http-client|libwww|postmanruntime|facebookexternalhit|scan",
    re.IGNORECASE,
)
_SUSPICIOUS_PATH_PATTERN = re.compile(
    r"(?:\.env|\.git|wp-admin|wp-login|phpmyadmin|server-status|actuator|cgi-bin|xmlrpc|"
    r"adminer|/etc/passwd|\.aws|\.ssh|union(?:%20|\s|\+)+select|\.\./|<script)",
    re.IGNORECASE,
)
_AUTH_PATH_PATTERN = re.compile(r"/auth/(?:login|mfa|forgot-password|reset-password)", re.IGNORECASE)


def _hash_value(value: str) -> str:
    settings = get_settings()
    secret = settings.session_secret or settings.csrf_secret or "sportpass-development-observability"
    return hmac.new(secret.encode("utf-8"), value.encode("utf-8"), hashlib.sha256).hexdigest()


def classify_user_agent(user_agent: str | None) -> tuple[str, bool]:
    """Return a coarse label only; never persist the raw user-agent string."""
    value = (user_agent or "").strip()
    if not value:
        return "Unknown", False
    if _BOT_PATTERN.search(value):
        return "Bot / crawler", True
    lowered = value.lower()
    if "mobile" in lowered or "android" in lowered or "iphone" in lowered:
        return "Mobile browser", False
    if "chrome" in lowered or "safari" in lowered or "firefox" in lowered or "edge" in lowered:
        return "Desktop browser", False
    return "Other client", False


def classify_threat(path: str, status_code: int | None, *, rate_limited: bool = False) -> str | None:
    if rate_limited or status_code == 429:
        return "rate_limited"
    if _SUSPICIOUS_PATH_PATTERN.search(path):
        return "suspicious_probe"
    if path.rstrip("/") == "/api/v1/auth/login" and status_code == 401:
        return "auth_failure"
    if status_code in {401, 403}:
        return "access_denied"
    return None


def _event_values(
    *,
    event_type: str,
    method: str,
    path: str,
    status_code: int | None,
    response_time_ms: int | None,
    visitor_token: str | None,
    client_ip: str | None,
    user_agent: str | None,
    is_suspicious: bool | None = None,
    threat_type: str | None = None,
) -> dict:
    family, is_bot = classify_user_agent(user_agent)
    normalized_path = (path.split("?", 1)[0] or "/")[:240]
    threat = threat_type or classify_threat(normalized_path, status_code)
    return {
        "event_type": event_type[:24],
        "method": method[:10].upper(),
        "path": normalized_path,
        "status_code": status_code,
        "response_time_ms": max(0, min(response_time_ms, 2_147_483_647)) if response_time_ms is not None else None,
        "visitor_hash": _hash_value(f"visitor:{visitor_token}") if visitor_token else _hash_value(f"network:{client_ip or 'unknown'}:{user_agent or 'unknown'}"),
        "network_hash": _hash_value(f"network:{client_ip}") if client_ip and client_ip != "unknown" else None,
        "user_agent_family": family,
        "is_bot": is_bot,
        "is_suspicious": threat == "suspicious_probe",
        "threat_type": threat,
        "created_at": dt.datetime.now(dt.timezone.utc),
    }


def record_page_view(
    db: Session,
    *,
    visitor_token: str,
    path: str,
    client_ip: str | None,
    user_agent: str | None,
) -> None:
    db.add(TrafficEvent(**_event_values(
        event_type="page_view",
        method="PAGE",
        path=path,
        status_code=200,
        response_time_ms=None,
        visitor_token=visitor_token,
        client_ip=client_ip,
        user_agent=user_agent,
    )))


def record_request(
    db: Session,
    *,
    method: str,
    path: str,
    status_code: int,
    response_time_ms: int,
    client_ip: str | None,
    user_agent: str | None,
    rate_limited: bool = False,
    request_id: str | None = None,
) -> None:
    threat = classify_threat(path, status_code, rate_limited=rate_limited)
    family, is_bot = classify_user_agent(user_agent)
    public_request = path.startswith("/api/v1/") and not path.startswith("/api/v1/admin/")
    if not public_request and not threat and not is_bot:
        return
    db.add(TrafficEvent(request_id=request_id, **_event_values(
        event_type="request",
        method=method,
        path=path,
        status_code=status_code,
        response_time_ms=response_time_ms,
        visitor_token=None,
        client_ip=client_ip,
        user_agent=user_agent,
        is_suspicious=bool(threat),
        threat_type=threat,
    )))


def _period_bounds(period: Literal["24h", "7d", "30d"]) -> tuple[dt.datetime, dt.datetime, str]:
    now = dt.datetime.now(dt.timezone.utc)
    delta = {"24h": dt.timedelta(hours=24), "7d": dt.timedelta(days=7), "30d": dt.timedelta(days=30)}[period]
    return now - delta, now, {"24h": "Last 24 hours", "7d": "Last 7 days", "30d": "Last 30 days"}[period]


def _day_label(value: dt.datetime) -> str:
    return value.astimezone(dt.timezone.utc).date().isoformat()


def get_observability_snapshot(db: Session, *, period: Literal["24h", "7d", "30d"] = "24h") -> dict:
    start, end, label = _period_bounds(period)
    scoped = TrafficEvent.created_at >= start, TrafficEvent.created_at < end
    page_view_scope = scoped + (TrafficEvent.event_type == "page_view",)
    bot_scope = scoped + (TrafficEvent.is_bot.is_(True), TrafficEvent.event_type == "request")

    page_views = int(db.scalar(select(func.count(TrafficEvent.id)).where(*page_view_scope)) or 0)
    unique_visitors = int(db.scalar(select(func.count(func.distinct(TrafficEvent.visitor_hash))).where(*page_view_scope)) or 0)
    bot_requests = int(db.scalar(select(func.count(TrafficEvent.id)).where(*bot_scope)) or 0)
    suspicious = int(db.scalar(select(func.count(TrafficEvent.id)).where(*scoped, TrafficEvent.threat_type == "suspicious_probe", TrafficEvent.event_type == "request")) or 0)
    rate_limited = int(db.scalar(select(func.count(TrafficEvent.id)).where(*scoped, TrafficEvent.threat_type == "rate_limited")) or 0)
    auth_failures = int(db.scalar(select(func.count(TrafficEvent.id)).where(*scoped, TrafficEvent.threat_type == "auth_failure")) or 0)
    server_requests = int(db.scalar(select(func.count(TrafficEvent.id)).where(*scoped, TrafficEvent.event_type == "request")) or 0)

    daily_rows = db.execute(
        select(TrafficEvent.created_at, TrafficEvent.event_type, TrafficEvent.visitor_hash, TrafficEvent.is_bot, TrafficEvent.threat_type)
        .where(*scoped)
        .order_by(TrafficEvent.created_at)
    ).all()
    daily: dict[str, dict[str, object]] = defaultdict(lambda: {"visitors": set(), "pageViews": 0, "bots": 0, "suspicious": 0})
    for created_at, event_type, visitor_hash, is_bot, threat_type in daily_rows:
        day = _day_label(created_at)
        bucket = daily[day]
        if event_type == "page_view":
            bucket["visitors"].add(visitor_hash)
            bucket["pageViews"] += 1
        if is_bot and event_type == "request":
            bucket["bots"] += 1
        if threat_type == "suspicious_probe" and event_type == "request":
            bucket["suspicious"] += 1
    daily_output = [
        {"date": day, "visitors": len(values["visitors"]), "pageViews": values["pageViews"], "bots": values["bots"], "suspicious": values["suspicious"]}
        for day, values in sorted(daily.items())
    ]

    top_paths = Counter(
        row[0]
        for row in db.execute(
            select(TrafficEvent.path).where(*scoped, TrafficEvent.threat_type == "suspicious_probe", TrafficEvent.event_type == "request").order_by(TrafficEvent.created_at.desc()).limit(5000)
        ).all()
    )
    recent_rows = db.execute(
        select(TrafficEvent)
        .where(*scoped, TrafficEvent.threat_type.is_not(None), TrafficEvent.event_type == "request")
        .order_by(TrafficEvent.created_at.desc(), TrafficEvent.id.desc())
        .limit(100)
    ).scalars().all()
    recent = [
        {
            "id": str(row.id),
            "source": source_label(row.network_hash),
            "createdAt": row.created_at.isoformat(),
            "method": row.method,
            "path": row.path,
            "statusCode": row.status_code,
            "userAgentFamily": row.user_agent_family,
            "isBot": row.is_bot,
            "threatType": row.threat_type,
            "responseTimeMs": row.response_time_ms,
        }
        for row in recent_rows
    ]

    return {
        "alerts": alerts(db, start, end),
        "sourceReliable": bool(get_settings().trusted_proxy_cidrs),
        "generatedAt": dt.datetime.now(dt.timezone.utc).isoformat(),
        "period": {"key": period, "label": label, "start": start.isoformat(), "end": end.isoformat()},
        "metrics": {
            "uniqueVisitors": unique_visitors,
            "pageViews": page_views,
            "serverRequests": server_requests,
            "botRequests": bot_requests,
            "suspiciousEvents": suspicious,
            "rateLimitedRequests": rate_limited,
            "authFailures": auth_failures,
        },
        "daily": daily_output,
        "topThreatPaths": [{"path": path, "count": count} for path, count in top_paths.most_common(8)],
        "recentEvents": recent,
        "privacyNote": "Visitor counts are privacy-preserving estimates based on a first-party random browser ID and server-side hashes; they are not exact people counts.",
    }


def prune_observability_events(
    db: Session,
    *,
    now: dt.datetime | None = None,
    retention_days: int = RETENTION_DAYS,
    batch_size: int = RETENTION_BATCH_SIZE,
) -> int:
    """Delete old traffic records in a bounded transaction."""
    now = now or dt.datetime.now(dt.timezone.utc)
    cutoff = now - dt.timedelta(days=retention_days)
    if db.bind is not None and db.bind.dialect.name == "postgresql":
        acquired = bool(db.connection().scalar(text("SELECT pg_try_advisory_xact_lock(:key)"), {"key": RETENTION_LOCK_ID}))
        if not acquired:
            return 0
    stale_ids = select(TrafficEvent.id).where(TrafficEvent.created_at < cutoff).order_by(TrafficEvent.created_at).limit(batch_size)
    result = db.execute(delete(TrafficEvent).where(TrafficEvent.id.in_(stale_ids)))
    return int(result.rowcount or 0)


def start_observability_retention_worker(session_factory) -> tuple[StopEvent, Thread]:
    stop = StopEvent()

    def run() -> None:
        while not stop.is_set():
            try:
                with session_factory() as db:
                    deleted = prune_observability_events(db)
                    db.commit()
                    if deleted:
                        logger.info("observability_retention_pruned deleted=%s retention_days=%s", deleted, RETENTION_DAYS)
            except Exception as exc:
                logger.warning("observability_retention_failed error=%s", type(exc).__name__)
            stop.wait(24 * 60 * 60)

    worker = Thread(name="observability-retention", target=run, daemon=True)
    worker.start()
    return stop, worker
