from __future__ import annotations

import pytest
from botocore.session import get_session
from botocore.validate import validate_parameters

from payment_service.payment_domain.providers import PaymentFailureEvidence, ProviderRefundStatus, RefundEvidence
from payment_service.payment_domain.errors import InvalidPaymentCommand, PaymentMismatch
from payment_service.payment_domain.contracts import RecordManualRefundCommand, ServiceEnvelope
from payment_service.payment_domain.state_machine import CaptureEvidence
from payment_service.payment_domain.state_machine import PaymentAggregate
from payment_service.payment_persistence.dynamodb_store import DynamoPaymentStore
from payment_service.payment_persistence.keys import provider_refund_claim_key

_DYNAMO_MODEL = get_session().get_service_model("dynamodb")


class FakeClient:
    def __init__(self, item, refund_item=None, claim_item=None):
        self.item = item
        self.refund_item = refund_item
        self.claim_item = claim_item
        self.updates = []
        self.transactions = []
        self.events = {}

    def get_item(self, **kwargs):
        validate_parameters(kwargs, _DYNAMO_MODEL.operation_model("GetItem").input_shape)
        self.last_get = kwargs
        key = kwargs.get("Key", {})
        sk = key["SK"]["S"]
        if sk.startswith("OUTBOX#"):
            return {"Item": self.events[sk]} if sk in self.events else {}
        if sk == "CLAIM":
            return {"Item": self.claim_item} if self.claim_item is not None else {}
        if sk == "REFUND#refund-1":
            return {"Item": self.refund_item} if self.refund_item is not None else {}
        return {"Item": self.item} if self.item is not None else {}

    def update_item(self, **kwargs):
        self.updates.append(kwargs)
        return {}

    def transact_write_items(self, **kwargs):
        validate_parameters(kwargs, _DYNAMO_MODEL.operation_model("TransactWriteItems").input_shape)
        self.transactions.append(kwargs)
        for action in kwargs["TransactItems"]:
            item = action.get("Put", {}).get("Item", {})
            if item.get("entityType") == {"S": "OUTBOX"}:
                self.events[item["SK"]["S"]] = item
        return {}

    def query(self, **kwargs):
        return {"Items": [self.item]}


def _item():
    return {
        "PK": {"S": "PAYMENT#payment-1"},
        "SK": {"S": "META"},
        "productId": {"S": "sportpass"},
        "tenantId": {"S": "org-1"},
        "productOrderId": {"S": "order-1"},
        "amountPaise": {"N": "100"},
        "currency": {"S": "INR"},
        "merchantAccountId": {"S": "account"},
        "providerEnvironment": {"S": "sandbox"},
        "merchantReference": {"S": "sportpass-payment-1"},
        "status": {"S": "pending"},
        "version": {"N": "1"},
    }


def test_store_reads_payment_and_writes_conditional_checkout_update():
    client = FakeClient(_item())
    store = DynamoPaymentStore(client, "payments")
    payment = store.get_payment("payment-1")

    # Slots make the production aggregate immutable; construct the expected
    # updated value explicitly so the test also checks the public contract.
    updated = PaymentAggregate(
        payment_id=payment.payment_id,
        product_id=payment.product_id,
        tenant_id=payment.tenant_id,
        product_order_id=payment.product_order_id,
        amount_paise=payment.amount_paise,
        currency=payment.currency,
        merchant_account_id=payment.merchant_account_id,
        provider_environment=payment.provider_environment,
        merchant_reference=payment.merchant_reference,
        provider_order_id="provider-order-1",
        checkout_token="session-1",
    )
    store.save_checkout_session("payment-1", 1, updated)

    assert payment.amount_paise == 100
    transaction = client.transactions[0]["TransactItems"]
    assert transaction[0]["Update"]["ConditionExpression"].startswith("#version = :expectedVersion")
    assert transaction[0]["Update"]["ExpressionAttributeValues"][":providerOrderId"] == {"S": "provider-order-1"}
    assert transaction[2]["Put"]["Item"]["eventType"] == {"S": "PaymentSessionReady"}


def test_store_carries_checkout_attempt_id_on_ready_event():
    client = FakeClient(_item())
    store = DynamoPaymentStore(client, "payments")
    updated = PaymentAggregate(
        payment_id="payment-1", product_id="sportpass", tenant_id="org-1", product_order_id="order-1",
        amount_paise=100, currency="INR", merchant_account_id="account", provider_environment="sandbox",
        merchant_reference="sportpass-payment-1", provider_order_id="provider-order-1", checkout_token="session-1",
    )
    store.save_checkout_session("payment-1", 1, updated, attempt_id="attempt-1")
    assert client.transactions[0]["TransactItems"][2]["Put"]["Item"]["checkoutAttemptId"] == {"S": "attempt-1"}


def test_store_persists_sanitized_checkout_failure_and_event():
    client = FakeClient(_item())
    store = DynamoPaymentStore(client, "payments")

    result = store.mark_checkout_failed(
        "payment-1",
        expected_version=1,
        failure_code="provider_configuration",
        attempt_id="retry-1",
        now_epoch=1_700_000_010,
    )

    assert result == "failed"
    transaction = client.transactions[0]["TransactItems"]
    payment_update = transaction[0]["Update"]
    assert payment_update["ExpressionAttributeValues"][":failureCode"] == {"S": "provider_configuration"}
    assert transaction[2]["Put"]["Item"]["eventType"] == {"S": "PaymentSessionFailed"}
    assert transaction[2]["Put"]["Item"]["checkoutFailureAtEpoch"] == {"N": "1700000010"}


def test_store_accepts_provider_unavailable_failure_code():
    client = FakeClient(_item())
    result = DynamoPaymentStore(client, "payments").mark_checkout_failed(
        "payment-1",
        expected_version=1,
        failure_code="provider_unavailable",
        attempt_id="retry-1",
        now_epoch=1_700_000_010,
    )
    assert result == "failed"
    assert client.transactions[0]["TransactItems"][0]["Update"]["ExpressionAttributeValues"][":failureCode"] == {"S": "provider_unavailable"}


def test_store_replays_an_existing_ready_checkout_session():
    client = FakeClient(_item() | {"providerOrderId": {"S": "provider-order-1"}, "checkoutToken": {"S": "session-1"}})
    payment = DynamoPaymentStore(client, "payments").get_payment("payment-1")
    result = DynamoPaymentStore(client, "payments").replay_checkout_session(payment, replay_key="outbox-1", now_epoch=1_700_000_020)
    assert result == "replayed"
    event = client.transactions[0]["TransactItems"][0]["Put"]["Item"]
    assert event["eventType"] == {"S": "PaymentSessionReady"}
    assert event["checkoutToken"] == {"S": "session-1"}


def test_store_replays_capture_event_without_changing_payment_state():
    item = _item() | {
        "providerOrderId": {"S": "provider-order-1"},
        "providerPaymentId": {"S": "provider-payment-1"},
        "capturedAtEpoch": {"N": "1700000001"},
        "status": {"S": "captured"},
        "version": {"N": "2"},
    }
    client = FakeClient(item)
    store = DynamoPaymentStore(client, "payments")
    payment = store.get_payment("payment-1")

    result = store.replay_capture_event(
        payment,
        replay_key="reconcile:payment-1:order-1",
        now_epoch=1_700_000_020,
    )

    assert result == "replayed"
    event = client.transactions[0]["TransactItems"][0]["Put"]["Item"]
    assert event["eventType"] == {"S": "PaymentCaptured"}
    assert event["providerPaymentId"] == {"S": "provider-payment-1"}
    assert event["capturedAtEpoch"] == {"N": "1700000001"}
    assert event["aggregateVersion"] == {"N": "2"}


def test_repeated_failure_has_one_event_per_attempt_even_when_code_changes():
    client = FakeClient(_item())
    store = DynamoPaymentStore(client, "payments")
    assert store.mark_checkout_failed("payment-1", expected_version=1, failure_code="provider_configuration", attempt_id="retry-1") == "failed"
    client.item.update({"version": {"N": "2"}, "checkoutStatus": {"S": "failed"}, "checkoutFailureCode": {"S": "provider_configuration"}})
    assert store.mark_checkout_failed("payment-1", expected_version=2, failure_code="provider_configuration", attempt_id="retry-1") == "duplicate"
    assert store.mark_checkout_failed("payment-1", expected_version=2, failure_code="provider_configuration", attempt_id="retry-2") == "failed"
    client.item["version"] = {"N": "3"}
    assert store.mark_checkout_failed("payment-1", expected_version=3, failure_code="provider_rejected", attempt_id="retry-3") == "failed"
    assert len(client.events) == 3
    assert {item["checkoutAttemptId"]["S"] for item in client.events.values()} == {"retry-1", "retry-2", "retry-3"}
    assert all("attribute_not_exists(checkoutFailureCode)" not in tx["TransactItems"][0]["Update"]["ConditionExpression"] for tx in client.transactions)


def test_delayed_failure_cannot_overwrite_ready_payment():
    client = FakeClient(_item() | {"providerOrderId": {"S": "provider-1"}, "checkoutStatus": {"S": "ready"}})
    assert DynamoPaymentStore(client, "payments").mark_checkout_failed("payment-1", expected_version=1, failure_code="provider_rejected", attempt_id="retry-1") == "already_ready"
    assert client.transactions == []


def test_store_rejects_reused_idempotency_key_with_changed_digest():
    envelope = ServiceEnvelope(
        schema_version=1,
        message_id="message-1",
        product_id="sportpass",
        tenant_id="org-1",
        correlation_id="correlation-1",
        causation_id="causation-1",
        occurred_at_epoch=1_700_000_000,
        idempotency_key="payment-key-123456",
        payload_digest="changed-digest",
        payload={},
    )
    item = _item()
    client = FakeClient(item)
    store = DynamoPaymentStore(client, "payments")

    # The fake returns a payment item for arbitrary reads, so replace the
    # command lookup response for this focused idempotency check.
    command_item = {
        "payloadDigest": {"S": "original-digest"},
        "resultId": {"S": "payment-1"},
    }
    client.item = command_item
    with pytest.raises(InvalidPaymentCommand):
        store.get_command_result(envelope)


def test_store_applies_capture_and_writes_payment_event_atomically():
    item = _item() | {
        "providerOrderId": {"S": "provider-order-1"},
        "checkoutToken": {"S": "session-1"},
    }
    client = FakeClient(item)
    store = DynamoPaymentStore(client, "payments")
    result = store.apply_capture(
        CaptureEvidence(
            provider_payment_id="provider-payment-1",
            amount_paise=100,
            currency="INR",
            merchant_account_id="account",
            provider_environment="sandbox",
            captured_at_epoch=1_700_000_001,
            provider_order_id="provider-order-1",
        ),
        now_epoch=1_700_000_002,
    )

    assert result == "PaymentCaptured"
    transaction = client.transactions[0]["TransactItems"]
    assert transaction[0]["Update"]["ExpressionAttributeValues"][":status"] == {"S": "captured"}
    assert transaction[1]["Put"]["Item"]["eventType"] == {"S": "PaymentCaptured"}


def test_store_records_failed_attempt_without_closing_payment_intent():
    item = _item() | {
        "providerOrderId": {"S": "provider-order-1"},
        "checkoutToken": {"S": "session-1"},
    }
    client = FakeClient(item)
    result = DynamoPaymentStore(client, "payments").apply_payment_failure(
        PaymentFailureEvidence(
            failure_code="user_dropped",
            failed_at_epoch=1_700_000_001,
            provider_order_id="provider-order-1",
            merchant_account_id="account",
            provider_environment="sandbox",
            provider_payment_id="provider-payment-1",
        ),
        now_epoch=1_700_000_002,
    )

    assert result == "PaymentFailed"
    transaction = client.transactions[0]["TransactItems"]
    assert transaction[0]["Update"]["ExpressionAttributeValues"][":failed"] == {"S": "failed"}
    assert transaction[0]["Update"]["ExpressionAttributeValues"][":failureCode"] == {"S": "user_dropped"}
    assert transaction[1]["Put"]["Item"]["eventType"] == {"S": "PaymentFailed"}


def test_store_persists_refund_evidence_and_event():
    item = _item() | {"providerOrderId": {"S": "provider-order-1"}}
    client = FakeClient(
        item,
        {
            "PK": {"S": "PAYMENT#payment-1"},
            "SK": {"S": "REFUND#refund-1"},
            "paymentId": {"S": "payment-1"},
            "refundId": {"S": "refund-1"},
            "productOrderId": {"S": "order-1"},
            "amountPaise": {"N": "50"},
            "currency": {"S": "INR"},
            "status": {"S": "reserved"},
            "idempotencyKey": {"S": "refund-key-123456"},
        },
    )
    store = DynamoPaymentStore(client, "payments")
    result = store.apply_refund(
        RefundEvidence(
            refund_id="refund-1",
            provider_refund_id="provider-refund-1",
            status=ProviderRefundStatus.CONFIRMED,
            amount_paise=50,
            currency="INR",
            provider_order_id="provider-order-1",
            merchant_account_id="account",
            provider_environment="sandbox",
        ),
        now_epoch=1_700_000_002,
    )

    assert result == "RefundConfirmed"
    transaction = client.transactions[0]["TransactItems"]
    assert transaction[0]["Update"]["ExpressionAttributeValues"][":status"] == {"S": "confirmed"}
    assert transaction[2]["Put"]["Item"]["eventType"] == {"S": "RefundConfirmed"}


def test_store_releases_reserved_balance_when_provider_reports_refund_failure():
    item = _item() | {
        "providerOrderId": {"S": "provider-order-1"},
        "refundAvailablePaise": {"N": "50"},
    }
    refund_item = {
        "PK": {"S": "PAYMENT#payment-1"},
        "SK": {"S": "REFUND#refund-1"},
        "paymentId": {"S": "payment-1"},
        "refundId": {"S": "refund-1"},
        "productOrderId": {"S": "order-1"},
        "amountPaise": {"N": "50"},
        "currency": {"S": "INR"},
        "status": {"S": "reserved"},
        "idempotencyKey": {"S": "refund-key-123456"},
    }
    client = FakeClient(item, refund_item)
    store = DynamoPaymentStore(client, "payments")

    result = store.apply_refund(
        RefundEvidence(
            refund_id="refund-1",
            provider_refund_id=None,
            status=ProviderRefundStatus.FAILED,
            amount_paise=50,
            currency="INR",
            provider_order_id="provider-order-1",
            merchant_account_id="account",
            provider_environment="sandbox",
        ),
        now_epoch=1_700_000_002,
    )

    assert result == "RefundFailed"
    transaction = client.transactions[0]["TransactItems"]
    assert transaction[0]["Update"]["ExpressionAttributeValues"][":amount"] == {"N": "50"}
    assert transaction[1]["Update"]["ExpressionAttributeValues"][":status"] == {"S": "failed"}
    assert transaction[2]["Put"]["Item"]["merchantAccountId"] == {"S": "account"}


def test_store_does_not_confirm_unreserved_refund_webhook():
    item = _item() | {"providerOrderId": {"S": "provider-order-1"}}
    client = FakeClient(item)
    store = DynamoPaymentStore(client, "payments")

    result = store.apply_refund(
        RefundEvidence(
            refund_id="refund-1",
            provider_refund_id="provider-refund-1",
            status=ProviderRefundStatus.CONFIRMED,
            amount_paise=50,
            currency="INR",
            provider_order_id="provider-order-1",
            merchant_account_id="account",
            provider_environment="sandbox",
        ),
        now_epoch=1_700_000_002,
    )

    assert result == "RefundNeedsReview"
    assert client.transactions[0]["TransactItems"][0]["Put"]["Item"]["status"] == {"S": "needs_review"}


def test_store_debits_balance_when_confirming_an_unbound_reviewed_webhook():
    item = _item() | {
        "status": {"S": "captured"},
        "providerOrderId": {"S": "provider-order-1"},
        "refundAvailablePaise": {"N": "50"},
    }
    refund_item = {
        "PK": {"S": "PAYMENT#payment-1"},
        "SK": {"S": "REFUND#refund-1"},
        "paymentId": {"S": "payment-1"},
        "refundId": {"S": "refund-1"},
        "productOrderId": {"S": "order-1"},
        "amountPaise": {"N": "50"},
        "currency": {"S": "INR"},
        "status": {"S": "needs_review"},
        "balanceReserved": {"BOOL": False},
    }
    client = FakeClient(item, refund_item)
    store = DynamoPaymentStore(client, "payments")

    result = store.apply_refund(
        RefundEvidence(
            refund_id="refund-1",
            provider_refund_id="provider-refund-1",
            status=ProviderRefundStatus.CONFIRMED,
            amount_paise=50,
            currency="INR",
            provider_order_id="provider-order-1",
            merchant_account_id="account",
            provider_environment="sandbox",
        ),
        now_epoch=1_700_000_002,
    )

    assert result == "RefundConfirmed"
    assert any(
        "refundAvailablePaise = refundAvailablePaise - :amount" in action["Update"]["UpdateExpression"]
        for action in client.transactions[0]["TransactItems"]
        if "Update" in action
    )


def _manual_envelope() -> ServiceEnvelope:
    return ServiceEnvelope(
        schema_version=1,
        message_id="manual-message-1",
        product_id="sportpass",
        tenant_id="org-1",
        correlation_id="order-1",
        causation_id="manual-outbox-1",
        occurred_at_epoch=1_700_000_000,
        idempotency_key="manual-refund-key-1234",
        payload_digest="manual-refund-digest-1",
        payload={},
    )


def _manual_command(**overrides):
    values = {
        "payment_id": "payment-1",
        "product_order_id": "order-1",
        "refund_id": "refund-1",
        "amount_paise": 50,
        "currency": "INR",
        "provider_refund_id": "cashfree-refund-1",
        "idempotency_key": "manual-refund-key-1234",
        "payload_digest": "manual-refund-digest-1",
        "reason": "manual dashboard refund",
    }
    values.update(overrides)
    return RecordManualRefundCommand(**values)


def test_store_records_manual_refund_and_debits_balance_once():
    item = _item() | {
        "status": {"S": "captured"},
        "providerOrderId": {"S": "provider-order-1"},
        "refundAvailablePaise": {"N": "100"},
    }
    client = FakeClient(item)
    store = DynamoPaymentStore(client, "payments")

    result = store.record_manual_refund(_manual_envelope(), _manual_command(), now_epoch=1_700_000_002)

    assert result == "refund-1"
    actions = client.transactions[0]["TransactItems"]
    assert any("refundAvailablePaise = refundAvailablePaise - :amount" in action["Update"]["UpdateExpression"] for action in actions if "Update" in action)
    assert any(action.get("Put", {}).get("Item", {}).get("entityType") == {"S": "PROVIDER_REFUND_CLAIM"} for action in actions)
    assert actions[-1]["Put"]["Item"]["eventType"] == {"S": "RefundConfirmed"}


def test_store_manual_evidence_promotes_unbound_webhook_review_once():
    item = _item() | {
        "status": {"S": "captured"},
        "providerOrderId": {"S": "provider-order-1"},
        "refundAvailablePaise": {"N": "100"},
    }
    refund_item = {
        "PK": {"S": "PAYMENT#payment-1"},
        "SK": {"S": "REFUND#refund-1"},
        "paymentId": {"S": "payment-1"},
        "refundId": {"S": "refund-1"},
        "productOrderId": {"S": "order-1"},
        "amountPaise": {"N": "50"},
        "currency": {"S": "INR"},
        "status": {"S": "needs_review"},
        "idempotencyKey": {"S": "webhook-evidence-key"},
        "providerRefundId": {"S": "cashfree-refund-1"},
    }
    claim_key = provider_refund_claim_key("cashfree", "cashfree-refund-1")
    claim = {
        **{name: {"S": value} for name, value in claim_key.items()},
        "paymentId": {"S": "payment-1"},
        "refundId": {"S": "refund-1"},
    }
    client = FakeClient(item, refund_item, claim)
    store = DynamoPaymentStore(client, "payments")

    result = store.record_manual_refund(_manual_envelope(), _manual_command(), now_epoch=1_700_000_002)

    assert result == "refund-1"
    actions = client.transactions[0]["TransactItems"]
    assert any("refundAvailablePaise = refundAvailablePaise - :amount" in action["Update"]["UpdateExpression"] for action in actions if "Update" in action)
    assert actions[-1]["Put"]["Item"]["eventType"] == {"S": "RefundConfirmed"}


def test_store_rejects_manual_refund_provider_id_claimed_by_another_refund():
    item = _item() | {"status": {"S": "captured"}, "providerOrderId": {"S": "provider-order-1"}}
    claim_key = provider_refund_claim_key("cashfree", "cashfree-refund-1")
    claim = {
        **{name: {"S": value} for name, value in claim_key.items()},
        "paymentId": {"S": "payment-2"},
        "refundId": {"S": "refund-2"},
    }
    store = DynamoPaymentStore(FakeClient(item, claim_item=claim), "payments")

    with pytest.raises(PaymentMismatch, match="already associated"):
        store.record_manual_refund(_manual_envelope(), _manual_command(), now_epoch=1_700_000_002)
