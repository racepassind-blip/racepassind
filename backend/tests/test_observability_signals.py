import datetime as dt
from unittest.mock import patch

from sqlalchemy import create_engine
from sqlalchemy.orm import Session

from models import TrafficEvent
from app.services.observability_service import classify_threat, record_request
from app.services.security_signals import alerts
from app.services.edge_security import edge_snapshot


def test_group_threshold_separation_and_unknown_source():
    engine = create_engine("sqlite:///:memory:")
    TrafficEvent.__table__.create(engine)
    now = dt.datetime(2026, 11, 3, 12, 0, tzinfo=dt.timezone.utc)
    with Session(engine) as db:
        for source, minute, count in [("a", 0, 5), ("b", 0, 4), ("b", 11, 4), (None, 0, 25)]:
            for _ in range(count):
                db.add(TrafficEvent(event_type="request", method="POST", path="/api/v1/auth/login",
                    visitor_hash="test", network_hash=source, threat_type="auth_failure", created_at=now+dt.timedelta(minutes=minute)))
        db.commit()
        result = alerts(db, now-dt.timedelta(seconds=1), now+dt.timedelta(hours=1))
        assert len(result) == 1
        assert result[0]["count"] == 5
        assert result[0]["severity"] == "medium"


def test_single_denial_and_bot_not_attack():
    assert classify_threat("/api/v1/auth/me", 401) == "access_denied"
    assert classify_threat("/api/v1/auth/login", 403) == "access_denied"
    engine = create_engine("sqlite:///:memory:")
    TrafficEvent.__table__.create(engine)
    with Session(engine) as db:
        record_request(db, method="GET", path="/api/v1/auth/me", status_code=401,
            response_time_ms=1, client_ip="unknown", user_agent="Googlebot")
        db.commit()
        row = db.query(TrafficEvent).one()
        assert not row.is_suspicious
        assert row.network_hash is None


def test_edge_missing_and_failure_are_not_zero_attacks():
    with patch.dict("os.environ", {}, clear=True):
        assert edge_snapshot()["status"] == "not_configured"
    with patch.dict("os.environ", {"CLOUDFLARE_ZONE_ID": "zone", "CLOUDFLARE_ANALYTICS_TOKEN": "secret"}), patch("app.services.edge_security._expires", 0), patch("app.services.edge_security.httpx.post") as post:
        post.return_value.json.return_value = {"errors": [{"message": "denied"}]}
        assert edge_snapshot()["status"] == "unavailable"
