"""Bounded admin investigation queries; never expose raw network identifiers."""
import datetime as dt
import re

from sqlalchemy import func, select

from app.config import get_settings
from app.services.observability_service import _period_bounds
from app.services.security_signals import source_label
from models import TrafficEvent as E


def safe_path(path):
    # Keep known API route templates and recognizable probe paths. Redact opaque
    # dynamic segments, email addresses, and any accidental query/fragment data.
    return '/'.join('[redacted]' if '@' in part or len(part) > 48 or re.fullmatch(
        r'[0-9a-fA-F]{8}-[0-9a-fA-F-]{27,}', part) else part
        for part in path.split('?', 1)[0].split('#', 1)[0].split('/'))[:240]


def serialize_event(row):
    return {'id': str(row.id), 'requestId': row.request_id,
            'createdAt': row.created_at.isoformat(), 'method': row.method,
            'path': safe_path(row.path), 'statusCode': row.status_code,
            'signal': row.threat_type, 'source': source_label(row.network_hash),
            'responseTimeMs': row.response_time_ms, 'userAgentFamily': row.user_agent_family,
            'reason': 'Sensitive-path response needs investigation; status alone does not prove exposure.'
                if row.threat_type == 'suspicious_probe' and 200 <= (row.status_code or 0) < 300
                else 'Recorded application signal; correlate with server logs using the request ID.'}


def event_history(db, *, period='24h', path='', source='', signal='', status=None,
                  request_id=None, before=None, offset=0, limit=50):
    start, end, _ = _period_bounds(period)
    end = min(end, before) if before else end
    filters = [E.created_at >= start, E.created_at < end, E.event_type == 'request']
    if path:
        filters.append(E.path.contains(path, autoescape=True))
    if source == 'Unknown source':
        filters.append(E.network_hash.is_(None))
    elif source:
        filters.append(E.network_hash.startswith(source.removeprefix('Source ').lower(), autoescape=True))
    if signal:
        filters.append(E.threat_type == signal)
    if status is not None:
        filters.append(E.status_code == status)
    if request_id:
        filters.append(E.request_id == str(request_id))
    rows = db.scalars(select(E).where(*filters).order_by(E.created_at.desc(), E.id.desc())
                      .offset(offset).limit(limit + 1)).all()
    return {'events': [serialize_event(row) for row in rows[:limit]],
            'hasMore': len(rows) > limit, 'offset': offset, 'limit': limit,
            'before': end.isoformat(), 'retentionDays': 30}


def security_health(db):
    settings = get_settings()
    latest = db.scalar(select(func.max(E.created_at)))
    version = settings.deployment_version
    version = version if re.fullmatch(r'[A-Za-z0-9._-]{1,80}', version) else None
    return {'checkedAt': dt.datetime.now(dt.timezone.utc).isoformat(),
            'deploymentVersion': version,
            'checks': [
                {'key': 'proxy', 'label': 'Visitor attribution',
                 'status': 'configured_unverified' if settings.trusted_proxy_cidrs else 'not_configured',
                 'detail': 'Configuration is not proof of trusted forwarding. Verify ingress and two visitor networks.'},
                {'key': 'mfa', 'label': 'Admin MFA enforcement',
                 'status': 'enabled' if settings.admin_mfa_enabled else 'disabled',
                 'detail': 'Runtime enforcement setting; does not report individual enrollment.'},
                {'key': 'origin', 'label': 'Direct-origin protection', 'status': 'unknown',
                 'detail': 'Hosting/CDN ingress controls require external verification.'},
                {'key': 'telemetry', 'label': 'Application telemetry', 'status': 'observed' if latest else 'unknown',
                 'detail': 'Last stored event: ' + (latest.isoformat() if latest else 'none') +
                    '. Does not prove uninterrupted collection; collection failures require server logs.'},
            ]}
