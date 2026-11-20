"""Low-level DynamoDB store for the shared Payments service."""

from __future__ import annotations

import time
from dataclasses import dataclass
from typing import Any, Protocol

try:
    from payment_service.payment_domain.contracts import CreatePaymentCommand, RequestRefundCommand, ServiceEnvelope
    from payment_service.payment_domain.errors import InvalidPaymentCommand, PaymentMismatch, PaymentStateConflict
    from payment_service.payment_domain.providers import (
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
    from payment_domain.contracts import CreatePaymentCommand, RequestRefundCommand, ServiceEnvelope
    from payment_domain.errors import InvalidPaymentCommand, PaymentMismatch, PaymentStateConflict
    from payment_domain.providers import ProviderRefundStatus, ProviderTemporaryError, RefundEvidence
    from payment_domain.state_machine import CaptureEvidence, PaymentAggregate, PaymentStatus, apply_verified_capture

from .keys import (
    command_key,
    order_lookup_key,
    payment_event_outbox_key,
    payment_key,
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

    def save_checkout_session(
        self,
        payment_id: str,
        expected_version: int,
        payment: PaymentAggregate,
        now_epoch: int | None = None,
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
        }
        payment_values = {
            ":providerOrderId": {"S": payment.provider_order_id},
            ":checkoutToken": {"S": payment.checkout_token or ""},
            ":g3pk": {"S": gsi_key["G3PK"]},
            ":g3sk": {"S": gsi_key["G3SK"]},
            ":one": {"N": "1"},
            ":expectedVersion": {"N": str(expected_version)},
            ":pending": {"S": PaymentStatus.PENDING.value},
        }
        payment_sets = (
            "#providerOrderId = :providerOrderId, #checkoutToken = :checkoutToken, "
            "#g3pk = :g3pk, #g3sk = :g3sk, #version = #version + :one"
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
        self._client.transact_write_items(
            TransactItems=[
                {
                    "Update": {
                        "TableName": self._table_name,
                        "Key": _attribute_key(payment_key(payment_id)),
                        "UpdateExpression": f"SET {payment_sets}",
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
                        "amountPaise = :amountPaise, updatedAtEpoch = :updatedAt"
                    ),
                    "ConditionExpression": "#status IN (:reserved, :pending, :needsReview)",
                    "ExpressionAttributeNames": {"#status": "status"},
                    "ExpressionAttributeValues": {
                        ":status": {"S": status},
                        ":providerRefundId": {"S": evidence.provider_refund_id or ""},
                        ":amountPaise": {"N": str(evidence.amount_paise)},
                        ":updatedAt": {"N": str(now)},
                        ":pending": {"S": "pending"},
                        ":needsReview": {"S": "needs_review"},
                        ":reserved": {"S": "reserved"},
                    },
                }
            }
        )
        transact_items: list[dict[str, Any]] = []
        if status == "failed" and refund_item is not None:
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
            Key=key,
            ConsistentRead=True,
        )
        return response.get("Item")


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
