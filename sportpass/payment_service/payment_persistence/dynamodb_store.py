"""Low-level DynamoDB store for the shared Payments service."""

from __future__ import annotations

import hashlib
import time
from dataclasses import dataclass
from typing import Any, Protocol

try:
    from payment_service.payment_domain.contracts import CreatePaymentCommand, RecordManualRefundCommand, RequestRefundCommand, ServiceEnvelope
    from payment_service.payment_domain.errors import InvalidPaymentCommand, PaymentMismatch, PaymentStateConflict
    from payment_service.payment_domain.providers import (
        PaymentFailureEvidence,
        ProviderRefundStatus,
        ProviderTemporaryError,
        RefundEvidence,
    )
    from payment_service.payment_domain.state_machine import (
        CaptureEvidence,
        PaymentAggregate,
        PaymentStatus,
        apply_verified_capture,
    )
except ModuleNotFoundError:  # Serverless packages this directory as the service root.
    from payment_domain.contracts import CreatePaymentCommand, RecordManualRefundCommand, RequestRefundCommand, ServiceEnvelope
    from payment_domain.errors import InvalidPaymentCommand, PaymentMismatch, PaymentStateConflict
    from payment_domain.providers import PaymentFailureEvidence, ProviderRefundStatus, ProviderTemporaryError, RefundEvidence
    from payment_domain.state_machine import CaptureEvidence, PaymentAggregate, PaymentStatus, apply_verified_capture

from .keys import (
    command_key,
    order_lookup_key,
    payment_event_outbox_key,
    payment_key,
    provider_refund_claim_key,
    provider_order_gsi_key,
    refund_key,
    webhook_receipt_key,
)
from .payment_transaction import build_payment_intent_transaction
from .refund_transaction import build_refund_request_transaction


@dataclass(frozen=True, slots=True)
class StoredRefund:
    payment_id: str
    refund_id: str
    product_order_id: str
    amount_paise: int
    currency: str
    status: str
    idempotency_key: str


class DynamoClient(Protocol):
    def get_item(self, **kwargs: Any) -> dict[str, Any]: ...

    def transact_write_items(self, **kwargs: Any) -> dict[str, Any]: ...

    def update_item(self, **kwargs: Any) -> dict[str, Any]: ...

    def query(self, **kwargs: Any) -> dict[str, Any]: ...


class DynamoPaymentStore:
    def __init__(self, client: DynamoClient, table_name: str) -> None:
        self._client = client
        self._table_name = table_name

    def create_intent(
        self,
        envelope: ServiceEnvelope,
        command: CreatePaymentCommand,
        *,
        payment_id: str,
        now_epoch: int,
    ) -> PaymentAggregate:
        transaction = build_payment_intent_transaction(
            envelope,
            command,
            payment_id=payment_id,
            table_name=self._table_name,
            now_epoch=now_epoch,
        )
        self._client.transact_write_items(TransactItems=list(transaction.transact_items))
        return transaction.payment

    def get_command_result(self, envelope: ServiceEnvelope) -> str | None:
        item = self._get(command_key(envelope.product_id, envelope.tenant_id, envelope.idempotency_key))
        if item is None:
            return None
        if _required_text(item, "payloadDigest") != envelope.payload_digest:
            raise InvalidPaymentCommand("idempotency key was reused with a different payload")
        return _required_text(item, "resultId")

    def get_order_claim(self, envelope: ServiceEnvelope, order_id: str) -> str | None:
        item = self._get(order_lookup_key(envelope.product_id, envelope.tenant_id, order_id))
        return None if item is None else _required_text(item, "paymentId")

    def get_payment(self, payment_id: str) -> PaymentAggregate:
        item = self._get(payment_key(payment_id))
        if item is None:
            raise PaymentStateConflict("payment was not found")
        return _payment_from_item(item)

    def get_refund(self, payment_id: str, refund_id: str) -> StoredRefund | None:
        item = self._get(refund_key(payment_id, refund_id))
        if item is None:
            return None
        return StoredRefund(
            payment_id=_required_text(item, "paymentId"),
            refund_id=_required_text(item, "refundId"),
            product_order_id=_required_text(item, "productOrderId"),
            amount_paise=_required_number(item, "amountPaise"),
            currency=_required_text(item, "currency"),
            status=_required_text(item, "status"),
            idempotency_key=_required_text(item, "idempotencyKey"),
        )

    def create_refund_request(
        self,
        envelope: ServiceEnvelope,
        command: RequestRefundCommand,
        *,
        now_epoch: int,
    ) -> str:
        transaction = build_refund_request_transaction(
            envelope,
            command,
            table_name=self._table_name,
            now_epoch=now_epoch,
        )
        self._client.transact_write_items(TransactItems=list(transaction.transact_items))
        return transaction.refund_id

    def record_manual_refund(
        self,
        envelope: ServiceEnvelope,
        command: RecordManualRefundCommand,
        *,
        now_epoch: int,
    ) -> str:
        """Record Dashboard evidence without making a provider request."""

        if command.idempotency_key != envelope.idempotency_key:
            raise InvalidPaymentCommand("envelope and manual refund idempotency keys differ")
        if command.payload_digest != envelope.payload_digest:
            raise InvalidPaymentCommand("envelope and manual refund payload digests differ")
        payment = self.get_payment(command.payment_id)
        if payment.product_order_id != command.product_order_id or payment.currency != command.currency:
            raise PaymentMismatch("manual refund does not match the payment")
        if payment.status.value != "captured":
            raise PaymentStateConflict("manual refund requires a captured payment")

        refund_key_value = refund_key(command.payment_id, command.refund_id)
        existing = self._get(refund_key_value)
        existing_status = _optional_text(existing, "status") if existing else None
        existing_provider_refund_id = _optional_text(existing, "providerRefundId") if existing else None
        provider_claim_key = provider_refund_claim_key("cashfree", command.provider_refund_id)
        provider_claim = self._get(provider_claim_key)
        if provider_claim is not None and (
            _required_text(provider_claim, "paymentId") != command.payment_id
            or _required_text(provider_claim, "refundId") != command.refund_id
        ):
            raise PaymentMismatch("provider refund ID is already associated with another refund")
        if existing is not None:
            if _required_text(existing, "productOrderId") != command.product_order_id:
                raise PaymentMismatch("manual refund does not match the stored order")
            if _required_number(existing, "amountPaise") != command.amount_paise or _required_text(existing, "currency") != command.currency:
                raise PaymentMismatch("manual refund amount does not match the stored reservation")
            if existing_provider_refund_id and existing_provider_refund_id != command.provider_refund_id:
                raise PaymentMismatch("a different provider refund is already associated")
            if existing_status == "confirmed":
                if provider_claim is None:
                    self._client.transact_write_items(
                        TransactItems=[
                            {
                                "Put": {
                                    "TableName": self._table_name,
                                    "Item": _provider_refund_claim_item(
                                        provider_claim_key,
                                        command.payment_id,
                                        command.refund_id,
                                        command.provider_refund_id,
                                        now_epoch,
                                    ),
                                    "ConditionExpression": "attribute_not_exists(PK)",
                                }
                            }
                        ]
                    )
                return command.refund_id
            if existing_status not in {"needs_review", "reserved", "pending"}:
                raise PaymentStateConflict("manual refund is not awaiting evidence")

        needs_balance_debit = not _refund_balance_reserved(existing)
        command_item = {
            **_attribute_key(command_key(envelope.product_id, envelope.tenant_id, envelope.idempotency_key)),
            "entityType": {"S": "COMMAND"},
            "schemaVersion": {"N": "1"},
            "messageId": {"S": envelope.message_id},
            "productId": {"S": envelope.product_id},
            "tenantId": {"S": envelope.tenant_id},
            "payloadDigest": {"S": envelope.payload_digest},
            "resultId": {"S": command.refund_id},
            "resultType": {"S": "manual_refund"},
            "status": {"S": "completed"},
            "createdAtEpoch": {"N": str(now_epoch)},
        }
        refund_item = {
            **_attribute_key(refund_key_value),
            "entityType": {"S": "REFUND"},
            "schemaVersion": {"N": "1"},
            "paymentId": {"S": command.payment_id},
            "refundId": {"S": command.refund_id},
            "productOrderId": {"S": command.product_order_id},
            "amountPaise": {"N": str(command.amount_paise)},
            "currency": {"S": command.currency},
            "reason": {"S": command.reason},
            "status": {"S": "confirmed"},
            "balanceReserved": {"BOOL": True},
            "providerRefundId": {"S": command.provider_refund_id},
            "providerOrderId": {"S": payment.provider_order_id or ""},
            "merchantAccountId": {"S": payment.merchant_account_id},
            "providerEnvironment": {"S": payment.provider_environment},
            "idempotencyKey": {"S": command.idempotency_key},
            "manual": {"BOOL": True},
            "createdAtEpoch": {"N": str(now_epoch)},
        }
        event_key = payment_event_outbox_key(payment.payment_id, f"REFUND_CONFIRMED_{command.refund_id}")
        event_item = {
            **_attribute_key(event_key),
            "entityType": {"S": "OUTBOX"},
            "schemaVersion": {"N": "1"},
            "eventType": {"S": "RefundConfirmed"},
            "status": {"S": "pending"},
            "paymentId": {"S": payment.payment_id},
            "productId": {"S": payment.product_id},
            "tenantId": {"S": payment.tenant_id},
            "productOrderId": {"S": payment.product_order_id},
            "refundId": {"S": command.refund_id},
            "amountPaise": {"N": str(command.amount_paise)},
            "currency": {"S": command.currency},
            "merchantAccountId": {"S": payment.merchant_account_id},
            "providerEnvironment": {"S": payment.provider_environment},
            "providerOrderId": {"S": payment.provider_order_id or ""},
            "providerRefundId": {"S": command.provider_refund_id},
            "createdAtEpoch": {"N": str(now_epoch)},
        }
        transact_items: list[dict[str, Any]] = [
            {
                "Put": {
                    "TableName": self._table_name,
                    "Item": command_item,
                    "ConditionExpression": "attribute_not_exists(PK)",
                }
            }
        ]
        if provider_claim is None:
            transact_items.append(
                {
                    "Put": {
                        "TableName": self._table_name,
                        "Item": _provider_refund_claim_item(
                            provider_claim_key,
                            command.payment_id,
                            command.refund_id,
                            command.provider_refund_id,
                            now_epoch,
                        ),
                        "ConditionExpression": "attribute_not_exists(PK)",
                    }
                }
            )
        if needs_balance_debit:
            transact_items.append(
                {
                    "Update": {
                        "TableName": self._table_name,
                        "Key": _attribute_key(payment_key(payment.payment_id)),
                        "UpdateExpression": (
                            "SET refundAvailablePaise = refundAvailablePaise - :amount, "
                            "version = version + :one"
                        ),
                        "ConditionExpression": (
                            "#status = :captured AND version = :version "
                            "AND refundAvailablePaise >= :amount"
                        ),
                        "ExpressionAttributeNames": {"#status": "status"},
                        "ExpressionAttributeValues": {
                            ":amount": {"N": str(command.amount_paise)},
                            ":one": {"N": "1"},
                            ":captured": {"S": "captured"},
                            ":version": {"N": str(payment.version)},
                        },
                    }
                }
            )
        if existing is None:
            transact_items.append(
                {
                    "Put": {
                        "TableName": self._table_name,
                        "Item": refund_item,
                        "ConditionExpression": "attribute_not_exists(PK)",
                    }
                }
            )
        else:
            transact_items.append(
                {
                    "Update": {
                        "TableName": self._table_name,
                        "Key": _attribute_key(refund_key_value),
                        "UpdateExpression": (
                            "SET #status = :confirmed, providerRefundId = :providerRefundId, "
                            "providerOrderId = :providerOrderId, updatedAtEpoch = :now"
                        ),
                        "ConditionExpression": "#status IN (:needsReview, :reserved, :pending)",
                        "ExpressionAttributeNames": {"#status": "status"},
                        "ExpressionAttributeValues": {
                            ":confirmed": {"S": "confirmed"},
                            ":providerRefundId": {"S": command.provider_refund_id},
                            ":providerOrderId": {"S": payment.provider_order_id or ""},
                            ":now": {"N": str(now_epoch)},
                            ":needsReview": {"S": "needs_review"},
                            ":reserved": {"S": "reserved"},
                            ":pending": {"S": "pending"},
                        },
                    }
                }
            )
        transact_items.append(
            {
                "Put": {
                    "TableName": self._table_name,
                    "Item": event_item,
                    "ConditionExpression": "attribute_not_exists(PK)",
                }
            }
        )
        self._client.transact_write_items(TransactItems=transact_items)
        return command.refund_id

    def save_checkout_session(
        self,
        payment_id: str,
        expected_version: int,
        payment: PaymentAggregate,
        now_epoch: int | None = None,
        attempt_id: str | None = None,
    ) -> None:
        if payment.provider_order_id is None:
            raise PaymentStateConflict("checkout session is missing provider order ID")
        completed_at = int(time.time()) if now_epoch is None else now_epoch
        gsi_key = provider_order_gsi_key(
            payment.merchant_account_id,
            payment.provider_environment,
            payment.provider_order_id,
            payment.payment_id,
        )
        payment_names = {
            "#providerOrderId": "providerOrderId",
            "#checkoutToken": "checkoutToken",
            "#g3pk": "G3PK",
            "#g3sk": "G3SK",
            "#version": "version",
            "#status": "status",
            "#checkoutStatus": "checkoutStatus",
        }
        payment_values = {
            ":providerOrderId": {"S": payment.provider_order_id},
            ":checkoutToken": {"S": payment.checkout_token or ""},
            ":g3pk": {"S": gsi_key["G3PK"]},
            ":g3sk": {"S": gsi_key["G3SK"]},
            ":one": {"N": "1"},
            ":expectedVersion": {"N": str(expected_version)},
            ":pending": {"S": PaymentStatus.PENDING.value},
            ":ready": {"S": "ready"},
        }
        payment_sets = (
            "#providerOrderId = :providerOrderId, #checkoutToken = :checkoutToken, "
            "#g3pk = :g3pk, #g3sk = :g3sk, #checkoutStatus = :ready, "
            "#version = #version + :one"
        )
        if payment.checkout_url is not None:
            payment_names["#checkoutUrl"] = "checkoutUrl"
            payment_values[":checkoutUrl"] = {"S": payment.checkout_url}
            payment_sets += ", #checkoutUrl = :checkoutUrl"
        event_key = payment_event_outbox_key(payment.payment_id, "PAYMENT_SESSION_READY")
        event_item = {
            **_attribute_key(event_key),
            "entityType": {"S": "OUTBOX"},
            "schemaVersion": {"N": "1"},
            "eventType": {"S": "PaymentSessionReady"},
            "status": {"S": "pending"},
            "paymentId": {"S": payment.payment_id},
            "productId": {"S": payment.product_id},
            "tenantId": {"S": payment.tenant_id},
            "productOrderId": {"S": payment.product_order_id},
            "providerOrderId": {"S": payment.provider_order_id},
            "checkoutToken": {"S": payment.checkout_token or ""},
            "amountPaise": {"N": str(payment.amount_paise)},
            "currency": {"S": payment.currency},
            "merchantAccountId": {"S": payment.merchant_account_id},
            "providerEnvironment": {"S": payment.provider_environment},
            "createdAtEpoch": {"N": str(completed_at)},
        }
        if payment.checkout_url is not None:
            event_item["checkoutUrl"] = {"S": payment.checkout_url}
        if attempt_id:
            event_item["checkoutAttemptId"] = {"S": attempt_id}
        self._client.transact_write_items(
            TransactItems=[
                {
                    "Update": {
                        "TableName": self._table_name,
                        "Key": _attribute_key(payment_key(payment_id)),
                        "UpdateExpression": f"SET {payment_sets} REMOVE checkoutFailureCode, checkoutFailureAtEpoch",
                        "ConditionExpression": (
                            "#version = :expectedVersion AND #status = :pending "
                            "AND attribute_not_exists(#providerOrderId)"
                        ),
                        "ExpressionAttributeNames": payment_names,
                        "ExpressionAttributeValues": payment_values,
                    }
                },
                {
                    "Update": {
                        "TableName": self._table_name,
                        "Key": _attribute_key({"PK": f"PAYMENT#{payment_id}", "SK": "OUTBOX#CREATE_CHECKOUT"}),
                        "UpdateExpression": (
                            "SET #status = :completed, providerOrderId = :providerOrderId, "
                            "completedAtEpoch = :completedAt, attempts = attempts + :one"
                        ),
                        "ConditionExpression": "attribute_exists(PK)",
                        "ExpressionAttributeNames": {"#status": "status"},
                        "ExpressionAttributeValues": {
                            ":completed": {"S": "completed"},
                            ":providerOrderId": {"S": payment.provider_order_id},
                            ":completedAt": {"N": str(completed_at)},
                            ":one": {"N": "1"},
                        },
                    }
                },
                {
                    "Put": {
                        "TableName": self._table_name,
                        "Item": event_item,
                        "ConditionExpression": "attribute_not_exists(PK)",
                    }
                },
            ]
        )

    def replay_checkout_session(
        self,
        payment: PaymentAggregate,
        *,
        replay_key: str,
        now_epoch: int | None = None,
    ) -> str:
        """Re-emit a ready result when a duplicate command repairs delivery."""

        if payment.provider_order_id is None or payment.checkout_token is None:
            return "not_ready"
        replay_digest = hashlib.sha256(replay_key.encode("utf-8")).hexdigest()
        event_key = payment_event_outbox_key(payment.payment_id, f"PAYMENT_SESSION_READY_REPLAY_{replay_digest}")
        event_item = {
            **_attribute_key(event_key),
            "entityType": {"S": "OUTBOX"},
            "schemaVersion": {"N": "1"},
            "eventType": {"S": "PaymentSessionReady"},
            "status": {"S": "pending"},
            "paymentId": {"S": payment.payment_id},
            "productId": {"S": payment.product_id},
            "tenantId": {"S": payment.tenant_id},
            "productOrderId": {"S": payment.product_order_id},
            "providerOrderId": {"S": payment.provider_order_id},
            "checkoutToken": {"S": payment.checkout_token},
            "amountPaise": {"N": str(payment.amount_paise)},
            "currency": {"S": payment.currency},
            "merchantAccountId": {"S": payment.merchant_account_id},
            "providerEnvironment": {"S": payment.provider_environment},
            "checkoutAttemptId": {"S": replay_key},
            "createdAtEpoch": {"N": str(int(time.time()) if now_epoch is None else now_epoch)},
        }
        if payment.checkout_url is not None:
            event_item["checkoutUrl"] = {"S": payment.checkout_url}
        try:
            self._client.transact_write_items(
                TransactItems=[
                    {
                        "Put": {
                            "TableName": self._table_name,
                            "Item": event_item,
                            "ConditionExpression": "attribute_not_exists(PK)",
                        }
                    }
                ]
            )
        except Exception as error:
            if _is_conditional_failure(error):
                return "duplicate"
            raise
        return "replayed"

    def replay_capture_event(
        self,
        payment: PaymentAggregate,
        *,
        replay_key: str,
        now_epoch: int | None = None,
    ) -> str:
        """Re-emit a captured result without re-querying or charging Cashfree.

        The payment aggregate is authoritative for the provider evidence. A
        unique replay outbox key makes each bounded reconciliation request a
        durable delivery attempt, while the Core consumer remains idempotent
        for the payment/order. This repairs a published-but-lost or
        dead-lettered capture event safely.
        """

        if (
            payment.status != PaymentStatus.CAPTURED
            or payment.provider_order_id is None
            or payment.provider_payment_id is None
        ):
            return "not_replayable"
        replay_digest = hashlib.sha256(replay_key.encode("utf-8")).hexdigest()
        event_key = payment_event_outbox_key(
            payment.payment_id,
            f"PAYMENT_CAPTURED_REPLAY_{replay_digest}",
        )
        if self._get(event_key) is not None:
            return "duplicate"
        replayed_at = int(time.time()) if now_epoch is None else now_epoch
        event_item = {
            **_attribute_key(event_key),
            "entityType": {"S": "OUTBOX"},
            "schemaVersion": {"N": "1"},
            "eventType": {"S": "PaymentCaptured"},
            "status": {"S": "pending"},
            "paymentId": {"S": payment.payment_id},
            "productId": {"S": payment.product_id},
            "tenantId": {"S": payment.tenant_id},
            "productOrderId": {"S": payment.product_order_id},
            "amountPaise": {"N": str(payment.amount_paise)},
            "currency": {"S": payment.currency},
            "merchantAccountId": {"S": payment.merchant_account_id},
            "providerEnvironment": {"S": payment.provider_environment},
            "providerOrderId": {"S": payment.provider_order_id},
            "providerPaymentId": {"S": payment.provider_payment_id},
            "capturedAtEpoch": {"N": str(payment.captured_at_epoch or replayed_at)},
            "aggregateVersion": {"N": str(payment.version)},
            "createdAtEpoch": {"N": str(replayed_at)},
            "replayKey": {"S": replay_key},
        }
        try:
            self._client.transact_write_items(
                TransactItems=[
                    {
                        "Put": {
                            "TableName": self._table_name,
                            "Item": event_item,
                            "ConditionExpression": "attribute_not_exists(PK)",
                        }
                    }
                ]
            )
        except Exception as error:
            if _is_conditional_failure(error):
                return "duplicate"
            raise
        return "replayed"

    def mark_checkout_failed(
        self,
        payment_id: str,
        *,
        expected_version: int,
        failure_code: str,
        attempt_id: str,
        now_epoch: int | None = None,
    ) -> str:
        """Publish one permanent failure per Core job, not per payment lifetime."""

        payment = self.get_payment(payment_id)
        if payment.provider_order_id is not None or payment.checkout_status == "ready":
            return "already_ready"
        safe_code = failure_code if failure_code in {"provider_configuration", "provider_rejected", "provider_unavailable"} else "provider_rejected"
        event_key = payment_event_outbox_key(
            payment.payment_id, "PAYMENT_SESSION_FAILED_" + hashlib.sha256(attempt_id.encode()).hexdigest()
        )
        if self._get(event_key) is not None:
            return "duplicate"
        failed_at = int(time.time()) if now_epoch is None else now_epoch
        event_item = {
            **_attribute_key(event_key),
            "entityType": {"S": "OUTBOX"},
            "schemaVersion": {"N": "1"},
            "eventType": {"S": "PaymentSessionFailed"},
            "status": {"S": "pending"},
            "paymentId": {"S": payment.payment_id},
            "productId": {"S": payment.product_id},
            "tenantId": {"S": payment.tenant_id},
            "productOrderId": {"S": payment.product_order_id},
            "amountPaise": {"N": str(payment.amount_paise)},
            "currency": {"S": payment.currency},
            "merchantAccountId": {"S": payment.merchant_account_id},
            "providerEnvironment": {"S": payment.provider_environment},
            "checkoutFailureCode": {"S": safe_code},
            "checkoutAttemptId": {"S": attempt_id},
            "checkoutFailureAtEpoch": {"N": str(failed_at)},
            "createdAtEpoch": {"N": str(failed_at)},
        }
        self._client.transact_write_items(
            TransactItems=[
                {
                    "Update": {
                        "TableName": self._table_name,
                        "Key": _attribute_key(payment_key(payment_id)),
                        "UpdateExpression": (
                            "SET checkoutStatus = :failed, checkoutFailureCode = :failureCode, "
                            "checkoutFailureAtEpoch = :now, version = version + :one"
                        ),
                        "ConditionExpression": (
                            "version = :expectedVersion AND #status = :pending "
                            "AND attribute_not_exists(providerOrderId)"
                        ),
                        "ExpressionAttributeNames": {"#status": "status"},
                        "ExpressionAttributeValues": {
                            ":failed": {"S": "failed"},
                            ":failureCode": {"S": safe_code},
                            ":now": {"N": str(failed_at)},
                            ":one": {"N": "1"},
                            ":expectedVersion": {"N": str(expected_version)},
                            ":pending": {"S": PaymentStatus.PENDING.value},
                        },
                    }
                },
                {
                    "Update": {
                        "TableName": self._table_name,
                        "Key": _attribute_key({"PK": f"PAYMENT#{payment_id}", "SK": "OUTBOX#CREATE_CHECKOUT"}),
                        "UpdateExpression": (
                            "SET #status = :failed, failureCode = :failureCode, "
                            "failedAtEpoch = :now, attempts = attempts + :one"
                        ),
                        "ConditionExpression": "attribute_exists(PK)",
                        "ExpressionAttributeNames": {"#status": "status"},
                        "ExpressionAttributeValues": {
                            ":failed": {"S": "failed"},
                            ":failureCode": {"S": safe_code},
                            ":now": {"N": str(failed_at)},
                            ":one": {"N": "1"},
                        },
                    }
                },
                {"Put": {"TableName": self._table_name, "Item": event_item, "ConditionExpression": "attribute_not_exists(PK)"}},
            ]
        )
        return "failed"

    def get_payment_by_provider_order(
        self,
        merchant_account_id: str,
        provider_environment: str,
        provider_order_id: str,
    ) -> PaymentAggregate | None:
        digest_key = provider_order_gsi_key(
            merchant_account_id,
            provider_environment,
            provider_order_id,
            "lookup",
        )
        response = self._client.query(
            TableName=self._table_name,
            IndexName="ProviderOrderIndex",
            KeyConditionExpression="#g3pk = :g3pk",
            ExpressionAttributeNames={"#g3pk": "G3PK"},
            ExpressionAttributeValues={":g3pk": {"S": digest_key["G3PK"]}},
            Limit=10,
        )
        for item in response.get("Items", []):
            if (
                _optional_text(item, "providerOrderId") == provider_order_id
                and _optional_text(item, "merchantAccountId") == merchant_account_id
                and _optional_text(item, "providerEnvironment") == provider_environment
            ):
                return _payment_from_item(item)
        return None

    def apply_capture(self, evidence: CaptureEvidence, *, now_epoch: int | None = None) -> str:
        payment = self.get_payment_by_provider_order(
            evidence.merchant_account_id,
            evidence.provider_environment,
            evidence.provider_order_id or "",
        )
        if payment is None:
            raise ProviderTemporaryError("payment for provider order is not available yet")
        updated = apply_verified_capture(payment, evidence)
        if updated == payment:
            return "duplicate"
        event_name = "PaymentCaptured" if updated.status == PaymentStatus.CAPTURED else "PaymentCaptureNeedsReview"
        now = int(time.time()) if now_epoch is None else now_epoch
        event_key = payment_event_outbox_key(payment.payment_id, event_name.upper())
        event_item = {
            **_attribute_key(event_key),
            "entityType": {"S": "OUTBOX"},
            "schemaVersion": {"N": "1"},
            "eventType": {"S": event_name},
            "status": {"S": "pending"},
            "paymentId": {"S": payment.payment_id},
            "productId": {"S": payment.product_id},
            "tenantId": {"S": payment.tenant_id},
            "productOrderId": {"S": payment.product_order_id},
            "amountPaise": {"N": str(payment.amount_paise)},
            "currency": {"S": payment.currency},
            "merchantAccountId": {"S": payment.merchant_account_id},
            "providerEnvironment": {"S": payment.provider_environment},
            "providerOrderId": {"S": payment.provider_order_id or ""},
            "providerPaymentId": {"S": evidence.provider_payment_id},
            "capturedAtEpoch": {"N": str(evidence.captured_at_epoch)},
            "aggregateVersion": {"N": str(payment.version + 1)},
            "createdAtEpoch": {"N": str(now)},
        }
        self._client.transact_write_items(
            TransactItems=[
                {
                    "Update": {
                        "TableName": self._table_name,
                        "Key": _attribute_key(payment_key(payment.payment_id)),
                        "UpdateExpression": (
                            "SET #status = :status, providerPaymentId = :providerPaymentId, "
                            "capturedAtEpoch = :capturedAt, #version = #version + :one"
                        ),
                        "ConditionExpression": "#version = :expectedVersion",
                        "ExpressionAttributeNames": {"#status": "status", "#version": "version"},
                        "ExpressionAttributeValues": {
                            ":status": {"S": updated.status.value},
                            ":providerPaymentId": {"S": evidence.provider_payment_id},
                            ":capturedAt": {"N": str(evidence.captured_at_epoch)},
                            ":expectedVersion": {"N": str(payment.version)},
                            ":one": {"N": "1"},
                        },
                    }
                },
                {
                    "Put": {
                        "TableName": self._table_name,
                        "Item": event_item,
                        "ConditionExpression": "attribute_not_exists(PK)",
                    }
                },
            ]
        )
        return event_name

    def apply_payment_failure(self, evidence: PaymentFailureEvidence, *, now_epoch: int | None = None) -> str:
        """Record a provider-confirmed failed attempt without closing the order.

        Cashfree orders can be retried after a terminal failed attempt. Keep
        the payment aggregate pending so a later verified success can still
        use the normal capture state machine, while emitting a durable product
        event that enables a safe retry button.
        """

        payment = self.get_payment_by_provider_order(
            evidence.merchant_account_id,
            evidence.provider_environment,
            evidence.provider_order_id,
        )
        if payment is None:
            raise ProviderTemporaryError("payment for provider order is not available yet")
        if payment.status == PaymentStatus.CAPTURED:
            return "duplicate"
        if evidence.provider_payment_id is not None and payment.provider_payment_id == evidence.provider_payment_id:
            return "duplicate"

        attempt_material = "|".join(
            (
                payment.payment_id,
                evidence.provider_order_id,
                evidence.provider_payment_id or "none",
                evidence.failure_code,
                str(evidence.failed_at_epoch),
            )
        )
        event_key = payment_event_outbox_key(
            payment.payment_id,
            "PAYMENT_FAILED_" + hashlib.sha256(attempt_material.encode()).hexdigest(),
        )
        if self._get(event_key) is not None:
            return "duplicate"
        failed_at = int(time.time()) if now_epoch is None else now_epoch
        event_item = {
            **_attribute_key(event_key),
            "entityType": {"S": "OUTBOX"},
            "schemaVersion": {"N": "1"},
            "eventType": {"S": "PaymentFailed"},
            "status": {"S": "pending"},
            "paymentId": {"S": payment.payment_id},
            "productId": {"S": payment.product_id},
            "tenantId": {"S": payment.tenant_id},
            "productOrderId": {"S": payment.product_order_id},
            "amountPaise": {"N": str(payment.amount_paise)},
            "currency": {"S": payment.currency},
            "merchantAccountId": {"S": payment.merchant_account_id},
            "providerEnvironment": {"S": payment.provider_environment},
            "providerOrderId": {"S": evidence.provider_order_id},
            "paymentFailureCode": {"S": evidence.failure_code},
            "paymentFailureAtEpoch": {"N": str(evidence.failed_at_epoch)},
            "createdAtEpoch": {"N": str(failed_at)},
        }
        if evidence.provider_payment_id is not None:
            event_item["providerPaymentId"] = {"S": evidence.provider_payment_id}
        try:
            self._client.transact_write_items(
                TransactItems=[
                    {
                        "Update": {
                            "TableName": self._table_name,
                            "Key": _attribute_key(payment_key(payment.payment_id)),
                            "UpdateExpression": (
                                "SET paymentAttemptStatus = :failed, "
                                "paymentFailureCode = :failureCode, "
                                "paymentFailureAtEpoch = :failureAt, "
                                "version = version + :one"
                            ),
                            "ConditionExpression": (
                                "#status = :pending AND providerOrderId = :providerOrderId "
                                "AND version = :version"
                            ),
                            "ExpressionAttributeNames": {"#status": "status"},
                            "ExpressionAttributeValues": {
                                ":failed": {"S": "failed"},
                                ":failureCode": {"S": evidence.failure_code},
                                ":failureAt": {"N": str(evidence.failed_at_epoch)},
                                ":one": {"N": "1"},
                                ":pending": {"S": PaymentStatus.PENDING.value},
                                ":providerOrderId": {"S": evidence.provider_order_id},
                                ":version": {"N": str(payment.version)},
                            },
                        }
                    },
                    {
                        "Put": {
                            "TableName": self._table_name,
                            "Item": event_item,
                            "ConditionExpression": "attribute_not_exists(PK)",
                        }
                    },
                ]
            )
        except Exception as error:
            if _is_conditional_failure(error) and self._get(event_key) is not None:
                return "duplicate"
            raise
        return "PaymentFailed"

    def apply_refund(self, evidence: RefundEvidence, *, now_epoch: int | None = None) -> str:
        payment = self.get_payment_by_provider_order(
            evidence.merchant_account_id or "",
            evidence.provider_environment or "",
            evidence.provider_order_id or "",
        )
        if payment is None:
            raise ProviderTemporaryError("payment for refund order is not available yet")
        if evidence.currency != payment.currency or evidence.amount_paise > payment.amount_paise:
            raise PaymentMismatch("refund evidence does not match the payment")
        refund_item = self._get(refund_key(payment.payment_id, evidence.refund_id))
        provider_claim_key = None
        provider_claim = None
        if evidence.provider_refund_id:
            provider_claim_key = provider_refund_claim_key("cashfree", evidence.provider_refund_id)
            provider_claim = self._get(provider_claim_key)
            if provider_claim is not None and (
                _required_text(provider_claim, "paymentId") != payment.payment_id
                or _required_text(provider_claim, "refundId") != evidence.refund_id
            ):
                raise PaymentMismatch("provider refund ID is already associated with another refund")
        if refund_item is not None and _optional_text(refund_item, "status") in {
            "confirmed", "failed"
        }:
            return "duplicate"
        if refund_item is not None:
            requested_amount = _optional_number(refund_item, "amountPaise")
            if requested_amount != evidence.amount_paise:
                raise PaymentMismatch("refund evidence amount does not match the requested refund")
        status = {
            ProviderRefundStatus.CONFIRMED: "confirmed",
            ProviderRefundStatus.FAILED: "failed",
            ProviderRefundStatus.PENDING: "pending",
            ProviderRefundStatus.UNKNOWN: "needs_review",
        }[evidence.status]
        if refund_item is None and status in {"confirmed", "pending"}:
            # A refund webhook without a locally reserved refund cannot be
            # treated as an authorized product refund. Preserve the evidence
            # for review without changing the refundable balance.
            status = "needs_review"
        balance_reserved = _refund_balance_reserved(refund_item)
        needs_balance_debit = status == "confirmed" and not balance_reserved
        if needs_balance_debit:
            balance_reserved = True
        now = int(time.time()) if now_epoch is None else now_epoch
        event_name = (
            "RefundConfirmed"
            if status == "confirmed"
            else "RefundFailed"
            if status == "failed"
            else "RefundNeedsReview"
        )
        event_key = payment_event_outbox_key(payment.payment_id, event_name.upper() + "_" + evidence.refund_id)
        item = {
            **_attribute_key(refund_key(payment.payment_id, evidence.refund_id)),
            "entityType": {"S": "REFUND"},
            "schemaVersion": {"N": "1"},
            "paymentId": {"S": payment.payment_id},
            "refundId": {"S": evidence.refund_id},
            "productOrderId": {"S": payment.product_order_id},
            "providerRefundId": {"S": evidence.provider_refund_id or ""},
            "providerOrderId": {"S": evidence.provider_order_id or ""},
            "status": {"S": status},
            "amountPaise": {"N": str(evidence.amount_paise)},
            "currency": {"S": evidence.currency},
            "balanceReserved": {"BOOL": balance_reserved},
            **({"merchantAccountId": {"S": evidence.merchant_account_id}}
               if evidence.merchant_account_id else {}),
            **({"providerEnvironment": {"S": evidence.provider_environment}}
               if evidence.provider_environment else {}),
            "createdAtEpoch": {"N": str(now)},
        }
        event_item = {
            **_attribute_key(event_key),
            "entityType": {"S": "OUTBOX"},
            "schemaVersion": {"N": "1"},
            "eventType": {"S": event_name},
            "status": {"S": "pending"},
            "paymentId": {"S": payment.payment_id},
            "productId": {"S": payment.product_id},
            "tenantId": {"S": payment.tenant_id},
            "productOrderId": {"S": payment.product_order_id},
            "refundId": {"S": evidence.refund_id},
            "amountPaise": {"N": str(evidence.amount_paise)},
            "currency": {"S": evidence.currency},
            "merchantAccountId": {"S": payment.merchant_account_id},
            "providerEnvironment": {"S": payment.provider_environment},
            "providerOrderId": {"S": evidence.provider_order_id or ""},
            "providerRefundId": {"S": evidence.provider_refund_id or ""},
            "createdAtEpoch": {"N": str(now)},
        }
        refund_write = (
            {
                "Put": {
                    "TableName": self._table_name,
                    "Item": item,
                    "ConditionExpression": "attribute_not_exists(PK)",
                }
            }
            if refund_item is None
            else {
                "Update": {
                    "TableName": self._table_name,
                    "Key": _attribute_key(refund_key(payment.payment_id, evidence.refund_id)),
                    "UpdateExpression": (
                        "SET #status = :status, providerRefundId = :providerRefundId, "
                        "amountPaise = :amountPaise, balanceReserved = :balanceReserved, "
                        "updatedAtEpoch = :updatedAt"
                    ),
                    "ConditionExpression": "#status IN (:reserved, :pending, :needsReview)",
                    "ExpressionAttributeNames": {"#status": "status"},
                    "ExpressionAttributeValues": {
                        ":status": {"S": status},
                        ":providerRefundId": {"S": evidence.provider_refund_id or ""},
                        ":amountPaise": {"N": str(evidence.amount_paise)},
                        ":balanceReserved": {"BOOL": balance_reserved},
                        ":updatedAt": {"N": str(now)},
                        ":pending": {"S": "pending"},
                        ":needsReview": {"S": "needs_review"},
                        ":reserved": {"S": "reserved"},
                    },
                }
            }
        )
        transact_items: list[dict[str, Any]] = []
        if status == "confirmed" and needs_balance_debit:
            transact_items.append(
                {
                    "Update": {
                        "TableName": self._table_name,
                        "Key": _attribute_key(payment_key(payment.payment_id)),
                        "UpdateExpression": (
                            "SET refundAvailablePaise = refundAvailablePaise - :amount, "
                            "version = version + :one"
                        ),
                        "ConditionExpression": (
                            "#status = :captured AND version = :version "
                            "AND refundAvailablePaise >= :amount"
                        ),
                        "ExpressionAttributeNames": {"#status": "status"},
                        "ExpressionAttributeValues": {
                            ":amount": {"N": str(evidence.amount_paise)},
                            ":one": {"N": "1"},
                            ":captured": {"S": "captured"},
                            ":version": {"N": str(payment.version)},
                        },
                    }
                }
            )
        if status == "failed" and refund_item is not None and _refund_balance_reserved(refund_item):
            transact_items.append(
                {
                    "Update": {
                        "TableName": self._table_name,
                        "Key": _attribute_key(payment_key(payment.payment_id)),
                        "UpdateExpression": (
                            "SET refundAvailablePaise = refundAvailablePaise + :amount, "
                            "version = version + :one"
                        ),
                        "ConditionExpression": "version = :version AND refundAvailablePaise >= :zero",
                        "ExpressionAttributeValues": {
                            ":amount": {"N": str(evidence.amount_paise)},
                            ":one": {"N": "1"},
                            ":version": {"N": str(payment.version)},
                            ":zero": {"N": "0"},
                        },
                    }
                }
            )
        transact_items.extend(
            [
                refund_write,
                *(
                    [
                        {
                            "Put": {
                                "TableName": self._table_name,
                                "Item": _provider_refund_claim_item(
                                    provider_claim_key,
                                    payment.payment_id,
                                    evidence.refund_id,
                                    evidence.provider_refund_id or "",
                                    now,
                                ),
                                "ConditionExpression": "attribute_not_exists(PK)",
                            }
                        }
                    ]
                    if provider_claim_key is not None and provider_claim is None
                    else []
                ),
                {
                    "Put": {
                        "TableName": self._table_name,
                        "Item": event_item,
                        "ConditionExpression": "attribute_not_exists(PK)",
                    }
                },
            ]
        )
        self._client.transact_write_items(TransactItems=transact_items)
        return event_name

    def mark_refund_failed(
        self,
        payment_id: str,
        refund_id: str,
        *,
        reason: str,
        now_epoch: int | None = None,
    ) -> str:
        """Release a reserved amount when provider submission is rejected."""

        payment = self.get_payment(payment_id)
        refund = self.get_refund(payment_id, refund_id)
        if refund is None:
            raise PaymentStateConflict("refund was not found")
        if refund.status in {"failed", "confirmed", "needs_review"}:
            return "duplicate"
        if refund.status not in {"reserved", "pending"}:
            raise PaymentStateConflict("refund is not releasable")
        now = int(time.time()) if now_epoch is None else now_epoch
        safe_reason = reason[:512]
        event_key = payment_event_outbox_key(payment.payment_id, f"REFUND_FAILED_{refund_id}")
        event_item = {
            **_attribute_key(event_key),
            "entityType": {"S": "OUTBOX"},
            "schemaVersion": {"N": "1"},
            "eventType": {"S": "RefundFailed"},
            "status": {"S": "pending"},
            "paymentId": {"S": payment.payment_id},
            "productId": {"S": payment.product_id},
            "tenantId": {"S": payment.tenant_id},
            "productOrderId": {"S": payment.product_order_id},
            "refundId": {"S": refund.refund_id},
            "amountPaise": {"N": str(refund.amount_paise)},
            "currency": {"S": refund.currency},
            "merchantAccountId": {"S": payment.merchant_account_id},
            "providerEnvironment": {"S": payment.provider_environment},
            "providerOrderId": {"S": payment.provider_order_id or ""},
            "failureReason": {"S": safe_reason},
            "createdAtEpoch": {"N": str(now)},
        }
        self._client.transact_write_items(
            TransactItems=[
                {
                    "Update": {
                        "TableName": self._table_name,
                        "Key": _attribute_key(payment_key(payment.payment_id)),
                        "UpdateExpression": (
                            "SET refundAvailablePaise = refundAvailablePaise + :amount, "
                            "version = version + :one"
                        ),
                        "ConditionExpression": "version = :version AND refundAvailablePaise >= :zero",
                        "ExpressionAttributeValues": {
                            ":amount": {"N": str(refund.amount_paise)},
                            ":one": {"N": "1"},
                            ":version": {"N": str(payment.version)},
                            ":zero": {"N": "0"},
                        },
                    }
                },
                {
                    "Update": {
                        "TableName": self._table_name,
                        "Key": _attribute_key(refund_key(payment.payment_id, refund.refund_id)),
                        "UpdateExpression": (
                            "SET #status = :failed, failureReason = :reason, updatedAtEpoch = :now"
                        ),
                        "ConditionExpression": "#status IN (:reserved, :pending)",
                        "ExpressionAttributeNames": {"#status": "status"},
                        "ExpressionAttributeValues": {
                            ":failed": {"S": "failed"},
                            ":reason": {"S": safe_reason},
                            ":now": {"N": str(now)},
                            ":reserved": {"S": "reserved"},
                            ":pending": {"S": "pending"},
                        },
                    }
                },
                {
                    "Put": {
                        "TableName": self._table_name,
                        "Item": event_item,
                        "ConditionExpression": "attribute_not_exists(PK)",
                    }
                },
            ]
        )
        return "RefundFailed"

    def mark_webhook_processed(self, provider: str, event_id: str, status: str) -> None:
        self._client.update_item(
            TableName=self._table_name,
            Key=_attribute_key(webhook_receipt_key(provider, event_id)),
            UpdateExpression="SET #status = :status, processedAtEpoch = :processedAt",
            ExpressionAttributeNames={"#status": "status"},
            ExpressionAttributeValues={
                ":status": {"S": status},
                ":processedAt": {"N": str(int(time.time()))},
            },
        )

    def _get(self, key: dict[str, str]) -> dict[str, Any] | None:
        response = self._client.get_item(
            TableName=self._table_name,
            Key=_attribute_key(key),
            ConsistentRead=True,
        )
        return response.get("Item")


def _provider_refund_claim_item(
    key: dict[str, str],
    payment_id: str,
    refund_id: str,
    provider_refund_id: str,
    now_epoch: int,
) -> dict[str, Any]:
    return {
        **_attribute_key(key),
        "entityType": {"S": "PROVIDER_REFUND_CLAIM"},
        "schemaVersion": {"N": "1"},
        "provider": {"S": "cashfree"},
        "providerRefundId": {"S": provider_refund_id},
        "paymentId": {"S": payment_id},
        "refundId": {"S": refund_id},
        "createdAtEpoch": {"N": str(now_epoch)},
    }


def _refund_balance_reserved(item: dict[str, Any] | None) -> bool:
    """Return whether a Payments refund item already debited availability."""

    if item is None:
        return False
    value = item.get("balanceReserved")
    if isinstance(value, dict) and isinstance(value.get("BOOL"), bool):
        return value["BOOL"]
    # Backward-compatible inference for records written before the marker.
    return _optional_text(item, "status") in {"reserved", "pending"}


def _payment_from_item(item: dict[str, Any]) -> PaymentAggregate:
    return PaymentAggregate(
        payment_id=_key_text(item, "PK").removeprefix("PAYMENT#"),
        product_id=_required_text(item, "productId"),
        tenant_id=_required_text(item, "tenantId"),
        product_order_id=_required_text(item, "productOrderId"),
        amount_paise=_required_number(item, "amountPaise"),
        currency=_required_text(item, "currency"),
        merchant_account_id=_required_text(item, "merchantAccountId"),
        provider_environment=_required_text(item, "providerEnvironment"),
        merchant_reference=_required_text(item, "merchantReference"),
        version=_required_number(item, "version"),
        status=PaymentStatus(_required_text(item, "status")),
        provider_order_id=_optional_text(item, "providerOrderId"),
        checkout_token=_optional_text(item, "checkoutToken"),
        checkout_url=_optional_text(item, "checkoutUrl"),
        provider_payment_id=_optional_text(item, "providerPaymentId"),
        captured_at_epoch=_optional_number(item, "capturedAtEpoch"),
        customer_id=_optional_text(item, "customerId"),
        customer_phone=_optional_text(item, "customerPhone"),
        customer_email=_optional_text(item, "customerEmail"),
        customer_name=_optional_text(item, "customerName"),
        return_url=_optional_text(item, "returnUrl"),
        refund_available_paise=_optional_number(item, "refundAvailablePaise") or 0,
        checkout_status=_optional_text(item, "checkoutStatus") or "pending",
        checkout_failure_code=_optional_text(item, "checkoutFailureCode"),
    )


def _key_text(item: dict[str, Any], name: str) -> str:
    value = item.get(name)
    if not value or "S" not in value:
        raise PaymentStateConflict("payment record has an invalid key")
    return value["S"]


def _attribute_key(key: dict[str, str]) -> dict[str, dict[str, str]]:
    return {name: {"S": value} for name, value in key.items()}


def _required_text(item: dict[str, Any], name: str) -> str:
    value = item.get(name)
    if not value or "S" not in value or not value["S"]:
        raise PaymentStateConflict(f"payment record is missing {name}")
    return value["S"]


def _optional_text(item: dict[str, Any], name: str) -> str | None:
    value = item.get(name)
    return None if value is None else _required_text(item, name)


def _required_number(item: dict[str, Any], name: str) -> int:
    value = item.get(name)
    if not value or "N" not in value:
        raise PaymentStateConflict(f"payment record is missing {name}")
    try:
        return int(value["N"])
    except (TypeError, ValueError) as error:
        raise PaymentStateConflict(f"payment record has invalid {name}") from error


def _optional_number(item: dict[str, Any], name: str) -> int | None:
    value = item.get(name)
    return None if value is None else _required_number(item, name)
