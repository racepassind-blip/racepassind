import datetime as dt
import importlib.util
import uuid
from types import SimpleNamespace
from unittest.mock import patch
from pathlib import Path

import pytest
from alembic.migration import MigrationContext
from alembic.operations import Operations
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, inspect, text
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool

from app.api.deps import get_current_user
from app.api.v1.admin import router
from app.services.observability_investigation import event_history, security_health
from app.services.observability_service import record_request
from db import get_db
from models import TrafficEvent


@pytest.fixture
def db():
    engine = create_engine('sqlite://', poolclass=StaticPool, connect_args={'check_same_thread': False})
    TrafficEvent.__table__.create(engine)
    with Session(engine) as session:
        yield session
    engine.dispose()


def add(db, **kwargs):
    row = TrafficEvent(event_type='request', method='GET', path='/.env', visitor_hash='private',
        network_hash='a'*64, status_code=404, threat_type='suspicious_probe',
        created_at=dt.datetime.now(dt.timezone.utc), **kwargs)
    db.add(row)
    db.commit()
    return row


def test_paginated_history_filters_request_ids_and_redaction(db):
    ids = [str(uuid.uuid4()) for _ in range(3)]
    for request_id in ids:
        add(db, request_id=request_id)
    first = event_history(db, limit=2)
    assert len(first['events']) == 2 and first['hasMore']
    second = event_history(db, before=dt.datetime.fromisoformat(first['before']), offset=2, limit=2)
    assert len(second['events']) == 1 and not second['hasMore']
    assert not {e['id'] for e in first['events']} & {e['id'] for e in second['events']}
    result = event_history(db, request_id=ids[0], source='Source aaaaaa', status=404, path='.env', signal='suspicious_probe')
    assert len(result['events']) == 1
    assert 'network_hash' not in str(result) and 'private' not in str(result)
    assert not event_history(db, path='%')['events']  # literal, not SQL wildcard
    assert not event_history(db, status=200)['events']


def test_recorded_request_id_and_old_event(db):
    rid = str(uuid.uuid4())
    record_request(db, method='GET', path='/.git/config', status_code=404,
                   response_time_ms=2, client_ip='unknown', user_agent=None, request_id=rid)
    db.commit()
    assert event_history(db, request_id=rid)['events'][0]['requestId'] == rid
    add(db)
    assert any(e['requestId'] is None for e in event_history(db)['events'])


def test_health_does_not_claim_verification(db):
    with patch('app.services.observability_investigation.get_settings', return_value=SimpleNamespace(trusted_proxy_cidrs=('127.0.0.1/32',), admin_mfa_enabled=True, deployment_version='')):
        result = security_health(db)
    states = {c['key']: c['status'] for c in result['checks']}
    assert states == {'proxy': 'configured_unverified', 'mfa': 'enabled', 'origin': 'unknown', 'telemetry': 'unknown'}


def test_admin_authorization_and_validation(db):
    app = FastAPI()
    app.include_router(router, prefix='/admin')
    app.dependency_overrides[get_db] = lambda: db
    client = TestClient(app)
    for endpoint in ['events', 'health']:
        assert client.get('/admin/observability/' + endpoint).status_code == 401
    for role in ['participant', 'organizer', 'user']:
        app.dependency_overrides[get_current_user] = lambda: SimpleNamespace(role=role, mfa_enabled=True)
        assert client.get('/admin/observability/events').status_code == 403
        assert client.get('/admin/observability/health').status_code == 403
    app.dependency_overrides[get_current_user] = lambda: SimpleNamespace(role='admin', mfa_enabled=True)
    assert client.get('/admin/observability/events').status_code == 200
    assert client.get('/admin/observability/health').status_code == 200
    for query in ['limit=101', 'offset=-1', 'status=999', 'request_id=invalid', 'before=2026-01-01']:
        assert client.get('/admin/observability/events?' + query).status_code == 422
    app.dependency_overrides[get_current_user] = lambda: SimpleNamespace(role='admin', mfa_enabled=False)
    with patch('app.api.deps.get_settings', return_value=SimpleNamespace(admin_mfa_enabled=True)):
        assert client.get('/admin/observability/events').status_code == 403


def test_additive_migration_preserves_existing_rows():
    file = Path(__file__).resolve().parents[1] / 'migrations/versions/0105_observability_request_id.py'
    spec = importlib.util.spec_from_file_location('migration', file)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    engine = create_engine('sqlite://')
    with engine.begin() as conn:
        conn.execute(text('CREATE TABLE traffic_events (id INTEGER PRIMARY KEY)'))
        conn.execute(text('INSERT INTO traffic_events VALUES (1)'))
        with Operations.context(MigrationContext.configure(conn)):
            module.upgrade()
            assert conn.execute(text('SELECT request_id FROM traffic_events WHERE id=1')).scalar() is None
            assert any(i['name'] == 'ix_traffic_events_request_id' for i in inspect(conn).get_indexes('traffic_events'))
            module.downgrade()
            assert conn.execute(text('SELECT id FROM traffic_events')).scalar() == 1
