import datetime as dt
from unittest.mock import Mock, patch

from sqlalchemy import select
from sqlalchemy.orm import sessionmaker

from tests.test_cashfree_integration import CashfreeIntegrationTests, FakeCashfree
from app.services.cashfree_gateway import ProviderUnavailable
from app.services.cashfree_recovery import recover_once, _safe_reason
from app.services.cashfree_registration_service import reconcile_order
from models import CheckoutPayment


def test_persistent_backoff_cutoff_and_late_confirmation():
    fixture = CashfreeIntegrationTests()
    fixture.setUp()
    try:
        factory = sessionmaker(bind=fixture.engine)
        now = dt.datetime.now(dt.timezone.utc)
        gateway = FakeCashfree()
        gateway.recover_session = Mock(side_effect=ProviderUnavailable("Cashfree order response did not match this checkout"))
        with patch("app.services.cashfree_recovery.CashfreeGateway", return_value=gateway), patch("app.services.cashfree_recovery.utc_now") as clock:
            for attempt, delay in enumerate((1, 2, 5, 15, 30, 30), 1):
                clock.return_value = now
                recover_once(factory)
                with factory() as db:
                    payment = db.scalar(select(CheckoutPayment))
                    identifier = payment.id
                    assert payment.status == "awaiting"
                    assert payment.recovery_attempts == attempt
                    assert payment.recovery_next_at.replace(tzinfo=dt.timezone.utc) == now + dt.timedelta(minutes=delay)
                    started = payment.recovery_started_at.replace(tzinfo=dt.timezone.utc)
                recover_once(factory)
                assert gateway.recover_session.call_count == attempt
                now += dt.timedelta(minutes=delay)
            clock.return_value = started + dt.timedelta(hours=24)
            recover_once(factory)
            with factory() as db:
                payment = db.get(CheckoutPayment, identifier)
                assert payment.recovery_stopped_at is not None
                assert payment.status == "awaiting"
            recover_once(factory)
            assert gateway.recover_session.call_count == 6
        # A later verified notification/manual reconciliation must remain possible.
        with factory() as db, patch("app.services.cashfree_registration_service.CashfreeGateway", return_value=FakeCashfree()):
            payment = db.get(CheckoutPayment, identifier)
            reconcile_order(db, provider_order_id=payment.provider_order_id)
            db.refresh(payment)
            assert payment.status == "successful"
    finally:
        fixture.db.close()
        fixture.engine.dispose()


def test_failure_reasons_never_include_untrusted_details():
    assert _safe_reason(Exception("secret token or customer data")) == "recovery_error"
    assert _safe_reason(ProviderUnavailable("Cashfree request failed (401)")) == "Cashfree request failed (401)"
