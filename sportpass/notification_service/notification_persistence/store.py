"""Idempotent notification job state and delivery evidence."""

from __future__ import annotations

from dataclasses import dataclass
import json
import os
import time
from typing import Any, Protocol

if __package__ and __package__.startswith("notification_service"):
    from notification_service.notification_domain.contracts import SendNotificationCommand, SuppressRecipientCommand
    from notification_service.notification_domain.errors import NotificationConflict
else:
    from notification_domain.contracts import SendNotificationCommand, SuppressRecipientCommand
    from notification_domain.errors import NotificationConflict

from .keys import attempt_key, cancellation_key, job_key, outbox_key, quota_key, suppression_key


class DynamoClient(Protocol):
    def get_item(self, **kwargs: Any) -> dict[str, Any]: ...
    def put_item(self, **kwargs: Any) -> dict[str, Any]: ...
    def update_item(self, **kwargs: Any) -> dict[str, Any]: ...
    def transact_write_items(self, **kwargs: Any) -> dict[str, Any]: ...
    def query(self, **kwargs: Any) -> dict[str, Any]: ...


@dataclass(frozen=True, slots=True)
class JobAcceptance:
    job_id: str
    created: bool
    status: str


@dataclass(frozen=True, slots=True)
class JobClaim:
    job_id: str
    attempt_number: int
    channel: str
    email: str | None
    phone: str | None
    template_id: str
    template_version: int
    locale: str
    variables: dict[str, str]
    expires_at_epoch: int
    product_id: str
    tenant_id: str
    correlation_id: str
    causation_id: str
    dedupe_key_hash: str
    recipient_hash: str
    email_provider_primary: str | None
    email_provider_secondary: str | None
    attachment_bucket: str | None
    attachment_key: str | None
    attachment_filename: str | None
    attachment_content_type: str | None
    whatsapp_template_name: str | None
    whatsapp_template_language: str | None


class NotificationStore:
    def __init__(self, client: DynamoClient, table_name: str) -> None:
        self.client = client
        self.table_name = table_name

    def accept(self, command: SendNotificationCommand, *, now_epoch: int) -> JobAcceptance:
        item = {
            **_key(job_key(command.job_id)),
            "entityType": _s("NOTIFICATION_JOB"),
            "schemaVersion": _n(1),
            "jobId": _s(command.job_id),
            "productId": _s(command.envelope.product_id),
            "tenantId": _s(command.envelope.tenant_id),
            "correlationId": _s(command.envelope.correlation_id),
            "causationId": _s(command.envelope.causation_id),
            "commandId": _s(command.envelope.command_id),
            "payloadDigest": _s(command.payload_digest),
            "channel": _s(command.channel),
            "purpose": _s(command.purpose),
            "templateId": _s(command.template_id),
            "templateVersion": _n(command.template_version),
            "locale": _s(command.locale),
            "recipientRef": _s(command.recipient_ref),
            **_optional_s("recipientEmail", command.email),
            **_optional_s("recipientPhone", command.phone),
            "recipientHash": _s(command.recipient_hash),
            "variablesJson": _s(json.dumps(command.variables, sort_keys=True, separators=(",", ":"))),
            "expiresAtEpoch": _n(command.expires_at_epoch),
            "dedupeKeyHash": _s(command.job_id.removeprefix("notif-")),
            "status": _s("queued"),
            "attemptCount": _n(0),
            "availableAtEpoch": _n(now_epoch),
            "GSI1PK": _s("STATUS#queued"),
            "GSI1SK": _s(_due_sort_key(now_epoch, command.job_id)),
            "createdAtEpoch": _n(now_epoch),
            "updatedAtEpoch": _n(now_epoch),
            "ttlEpoch": _n(max(command.expires_at_epoch, now_epoch) + 2_592_000),
            **_optional_s("emailProviderPrimary", command.email_provider_primary),
            **_optional_s("emailProviderSecondary", command.email_provider_secondary),
            **_optional_s("attachmentBucket", command.attachment.bucket if command.attachment else None),
            **_optional_s("attachmentKey", command.attachment.key if command.attachment else None),
            **_optional_s("attachmentFilename", command.attachment.filename if command.attachment else None),
            **_optional_s("attachmentContentType", command.attachment.content_type if command.attachment else None),
            **_optional_s("whatsappTemplateName", command.whatsapp_template_name),
            **_optional_s("whatsappTemplateLanguage", command.whatsapp_template_language),
        }
        max_messages = _hourly_quota()
        if max_messages is not None:
            return self._accept_with_quota(command, item, now_epoch, max_messages)
        try:
            self.client.put_item(
                TableName=self.table_name,
                Item=item,
                ConditionExpression="attribute_not_exists(PK)",
            )
            return JobAcceptance(command.job_id, True, "queued")
        except Exception as error:
            if not _is_conditional_failure(error):
                raise
        existing = self.get_job(command.job_id)
        if existing is None:
            raise RuntimeError("notification idempotency record disappeared")
        if _text(existing, "payloadDigest") != command.payload_digest:
            raise NotificationConflict("notification dedupe key was reused with a different payload")
        return JobAcceptance(command.job_id, False, _text(existing, "status"))

    def _accept_with_quota(
        self,
        command: SendNotificationCommand,
        item: dict[str, Any],
        now_epoch: int,
        max_messages: int,
    ) -> JobAcceptance:
        window = now_epoch // 3600
        try:
            self.client.transact_write_items(
                TransactItems=[
                    {
                        "Put": {
                            "TableName": self.table_name,
                            "Item": item,
                            "ConditionExpression": "attribute_not_exists(PK)",
                        }
                    },
                    {
                        "Update": {
                            "TableName": self.table_name,
                            "Key": _key(quota_key(command.envelope.product_id, command.envelope.tenant_id, command.channel, window)),
                            "UpdateExpression": "SET #window = :window, expiresAtEpoch = :expires, ttlEpoch = :ttl ADD #count :one",
                            "ConditionExpression": "attribute_not_exists(#count) OR #count < :limit",
                            "ExpressionAttributeNames": {"#window": "windowEpoch", "#count": "messageCount"},
                            "ExpressionAttributeValues": {
                                ":window": _n(window * 3600),
                                ":expires": _n((window + 2) * 3600),
                                ":ttl": _n((window + 2) * 3600 + 2_592_000),
                                ":one": _n(1),
                                ":limit": _n(max_messages),
                            },
                        }
                    },
                ]
            )
            return JobAcceptance(command.job_id, True, "queued")
        except Exception as error:
            if not _is_transaction_conditional_failure(error):
                raise
        existing = self.get_job(command.job_id)
        if existing is not None:
            if _text(existing, "payloadDigest") != command.payload_digest:
                raise NotificationConflict("notification dedupe key was reused with a different payload")
            return JobAcceptance(command.job_id, False, _text(existing, "status"))
        self._record_quota_rejection(command, now_epoch)
        return JobAcceptance(command.job_id, True, "suppressed")

    def _record_quota_rejection(self, command: SendNotificationCommand, now_epoch: int) -> None:
        item = {
            **_key(job_key(command.job_id)),
            "entityType": _s("NOTIFICATION_JOB"),
            "schemaVersion": _n(1),
            "jobId": _s(command.job_id),
            "productId": _s(command.envelope.product_id),
            "tenantId": _s(command.envelope.tenant_id),
            "correlationId": _s(command.envelope.correlation_id),
            "causationId": _s(command.envelope.causation_id),
            "commandId": _s(command.envelope.command_id),
            "payloadDigest": _s(command.payload_digest),
            "channel": _s(command.channel),
            "purpose": _s(command.purpose),
            "templateId": _s(command.template_id),
            "templateVersion": _n(command.template_version),
            "locale": _s(command.locale),
            "recipientRef": _s(command.recipient_ref),
            **_optional_s("recipientEmail", command.email),
            **_optional_s("recipientPhone", command.phone),
            "recipientHash": _s(command.recipient_hash),
            "variablesJson": _s(json.dumps(command.variables, sort_keys=True, separators=(",", ":"))),
            "expiresAtEpoch": _n(command.expires_at_epoch),
            "dedupeKeyHash": _s(command.job_id.removeprefix("notif-")),
            "status": _s("suppressed"),
            "attemptCount": _n(0),
            "GSI1PK": _s("STATUS#suppressed"),
            "GSI1SK": _s(_due_sort_key(now_epoch, command.job_id)),
            "createdAtEpoch": _n(now_epoch),
            "updatedAtEpoch": _n(now_epoch),
            "ttlEpoch": _n(max(command.expires_at_epoch, now_epoch) + 2_592_000),
            "lastError": _s("tenant_channel_hourly_quota_exceeded"),
            **_optional_s("emailProviderPrimary", command.email_provider_primary),
            **_optional_s("emailProviderSecondary", command.email_provider_secondary),
            **_optional_s("whatsappTemplateName", command.whatsapp_template_name),
            **_optional_s("whatsappTemplateLanguage", command.whatsapp_template_language),
        }
        event_type = "NotificationSuppressed"
        outbox = {
            **_key(outbox_key(command.job_id, event_type, 0)),
            "entityType": _s("OUTBOX"),
            "schemaVersion": _n(1),
            "eventType": _s(event_type),
            "jobId": _s(command.job_id),
            "productId": _s(command.envelope.product_id),
            "tenantId": _s(command.envelope.tenant_id),
            "correlationId": _s(command.envelope.correlation_id),
            "causationId": _s(command.envelope.causation_id),
            "channel": _s(command.channel),
            "templateId": _s(command.template_id),
            "reason": _s("tenant_channel_hourly_quota_exceeded"),
            "status": _s("pending"),
            "createdAtEpoch": _n(now_epoch),
        }
        try:
            self.client.transact_write_items(
                TransactItems=[
                    {"Put": {"TableName": self.table_name, "Item": item, "ConditionExpression": "attribute_not_exists(PK)"}},
                    {"Put": {"TableName": self.table_name, "Item": outbox, "ConditionExpression": "attribute_not_exists(PK)"}},
                ]
            )
        except Exception as error:
            if not _is_transaction_conditional_failure(error):
                raise

    def get_job(self, job_id: str) -> dict[str, Any] | None:
        response = self.client.get_item(TableName=self.table_name, Key=_key(job_key(job_id)), ConsistentRead=True)
        item = response.get("Item") if isinstance(response, dict) else None
        return item if isinstance(item, dict) else None

    def claim(self, job_id: str, *, now_epoch: int, lease_seconds: int = 120) -> JobClaim | None:
        try:
            response = self.client.update_item(
                TableName=self.table_name,
                Key=_key(job_key(job_id)),
                UpdateExpression=(
                    "SET #status = :sending, leaseUntilEpoch = :lease, "
                    "attemptCount = attemptCount + :one, updatedAtEpoch = :now, "
                    "GSI1PK = :gsiPk, GSI1SK = :gsiSk"
                ),
                ConditionExpression=(
                    "attribute_exists(PK) AND #status = :queued AND availableAtEpoch <= :now"
                ),
                ExpressionAttributeNames={"#status": "status"},
                ExpressionAttributeValues={
                    ":sending": _s("sending"),
                    ":queued": _s("queued"),
                    ":lease": _n(now_epoch + lease_seconds),
                    ":one": _n(1),
                    ":now": _n(now_epoch),
                    ":gsiPk": _s("STATUS#sending"),
                    ":gsiSk": _s(_due_sort_key(now_epoch + lease_seconds, job_id)),
                },
                ReturnValues="ALL_NEW",
            )
        except Exception as error:
            if _is_conditional_failure(error):
                return None
            raise
        item = response.get("Attributes")
        if not isinstance(item, dict):
            raise RuntimeError("notification claim response is incomplete")
        attempt_number = _number(item, "attemptCount")
        self.client.put_item(
            TableName=self.table_name,
            Item={
                **_key(attempt_key(job_id, attempt_number)),
                "entityType": _s("NOTIFICATION_ATTEMPT"),
                "schemaVersion": _n(1),
                "jobId": _s(job_id),
                "attemptNumber": _n(attempt_number),
                "status": _s("started"),
                "startedAtEpoch": _n(now_epoch),
            },
            ConditionExpression="attribute_not_exists(PK)",
        )
        return _claim_from_item(item, job_id, attempt_number)

    def is_suppressed(self, *, product_id: str, tenant_id: str, recipient_hash: str, now_epoch: int) -> bool:
        response = self.client.get_item(
            TableName=self.table_name,
            Key=_key(suppression_key(product_id, tenant_id, recipient_hash)),
            ConsistentRead=True,
        )
        item = response.get("Item") if isinstance(response, dict) else None
        if not isinstance(item, dict):
            return False
        expires = _number_optional(item, "expiresAtEpoch")
        return expires is None or expires > now_epoch

    def is_cancelled(self, job_id: str) -> bool:
        response = self.client.get_item(TableName=self.table_name, Key=_key(cancellation_key(job_id)), ConsistentRead=True)
        return isinstance(response.get("Item") if isinstance(response, dict) else None, dict)

    def mark_suppressed(self, claim: JobClaim, *, now_epoch: int, reason: str) -> None:
        self._finish(claim, status="suppressed", now_epoch=now_epoch, attempt_status="suppressed", reason=reason, event_type="NotificationSuppressed")

    def mark_cancelled(self, job_id: str, *, now_epoch: int, reason: str) -> None:
        self.client.put_item(
            TableName=self.table_name,
            Item={
                **_key(cancellation_key(job_id)),
                "entityType": _s("NOTIFICATION_CANCEL"),
                "schemaVersion": _n(1),
                "jobId": _s(job_id),
                "reason": _s(reason),
                "createdAtEpoch": _n(now_epoch),
                "ttlEpoch": _n(now_epoch + 2_592_000),
            },
        )
        try:
            self.client.update_item(
                TableName=self.table_name,
                Key=_key(job_key(job_id)),
                UpdateExpression="SET #status = :cancelled, updatedAtEpoch = :now, GSI1PK = :gsiPk, GSI1SK = :gsiSk",
                ConditionExpression="#status IN (:queued, :sending)",
                ExpressionAttributeNames={"#status": "status"},
                ExpressionAttributeValues={
                    ":cancelled": _s("cancelled"),
                    ":queued": _s("queued"),
                    ":sending": _s("sending"),
                    ":now": _n(now_epoch),
                    ":gsiPk": _s("STATUS#cancelled"),
                    ":gsiSk": _s(_due_sort_key(now_epoch, job_id)),
                },
            )
        except Exception as error:
            if not _is_conditional_failure(error):
                raise

    def suppress(self, command: SuppressRecipientCommand, *, now_epoch: int) -> None:
        values: list[tuple[str, str]] = []
        if command.email:
            values.append(("email", command.email))
        if command.phone:
            values.append(("phone", command.phone))
        for kind, value in values:
            recipient_hash = _sha256(value)
            self.client.put_item(
                TableName=self.table_name,
                Item={
                    **_key(suppression_key(command.envelope.product_id, command.envelope.tenant_id, recipient_hash)),
                    "entityType": _s("RECIPIENT_SUPPRESSION"),
                    "schemaVersion": _n(1),
                    "productId": _s(command.envelope.product_id),
                    "tenantId": _s(command.envelope.tenant_id),
                    "recipientRef": _s(command.recipient_ref),
                    "recipientType": _s(kind),
                    "recipientHash": _s(recipient_hash),
                    "reason": _s(command.reason),
                    **_optional_n("expiresAtEpoch", command.expires_at_epoch),
                    "createdAtEpoch": _n(now_epoch),
                    "ttlEpoch": _n((command.expires_at_epoch or now_epoch) + 2_592_000),
                },
            )

    def mark_sent(self, claim: JobClaim, *, now_epoch: int, provider_message_id: str) -> None:
        self._finish(
            claim,
            status="sent",
            now_epoch=now_epoch,
            attempt_status="sent",
            provider_message_id=provider_message_id,
            event_type="NotificationSent",
        )

    def mark_failure(self, claim: JobClaim, *, now_epoch: int, reason: str, retryable: bool, ambiguous: bool, max_attempts: int = 3) -> None:
        if ambiguous:
            status = "unknown"
            event_type = "NotificationNeedsReview"
            attempt_status = "unknown"
        elif retryable and claim.attempt_number < max_attempts:
            delay = min(900, 30 * (2 ** (claim.attempt_number - 1)))
            self.client.update_item(
                TableName=self.table_name,
                Key=_key(job_key(claim.job_id)),
                UpdateExpression=(
                    "SET #status = :queued, availableAtEpoch = :available, updatedAtEpoch = :now, "
                    "GSI1PK = :gsiPk, GSI1SK = :gsiSk REMOVE leaseUntilEpoch"
                ),
                ConditionExpression="#status = :sending",
                ExpressionAttributeNames={"#status": "status"},
                ExpressionAttributeValues={
                    ":queued": _s("queued"),
                    ":sending": _s("sending"),
                    ":available": _n(now_epoch + delay),
                    ":now": _n(now_epoch),
                    ":gsiPk": _s("STATUS#queued"),
                    ":gsiSk": _s(_due_sort_key(now_epoch + delay, claim.job_id)),
                },
            )
            self.client.update_item(
                TableName=self.table_name,
                Key=_key(attempt_key(claim.job_id, claim.attempt_number)),
                UpdateExpression="SET #status = :failed, failureReason = :reason, finishedAtEpoch = :now",
                ExpressionAttributeNames={"#status": "status"},
                ExpressionAttributeValues={":failed": _s("failed"), ":reason": _s(reason), ":now": _n(now_epoch)},
            )
            return
        else:
            status = "failed"
            event_type = "NotificationFailed"
            attempt_status = "failed"
        self._finish(claim, status=status, now_epoch=now_epoch, attempt_status=attempt_status, reason=reason, event_type=event_type)

    def due_jobs(self, *, now_epoch: int, limit: int = 50) -> list[str]:
        response = self.client.query(
            TableName=self.table_name,
            IndexName="StatusDueIndex",
            KeyConditionExpression="#pk = :pk AND #sk <= :sk",
            ExpressionAttributeNames={"#pk": "GSI1PK", "#sk": "GSI1SK"},
            ExpressionAttributeValues={":pk": _s("STATUS#queued"), ":sk": _s(f"{now_epoch:020d}#~")},
            Limit=limit,
        )
        jobs = response.get("Items", []) if isinstance(response, dict) else []
        return [
            _text(item, "jobId")
            for item in jobs
            if isinstance(item, dict) and _text_optional(item, "entityType") == "NOTIFICATION_JOB"
        ][:limit]

    def expired_sending_jobs(self, *, now_epoch: int, limit: int = 50) -> list[str]:
        """Find delivery leases that need reconciliation, never automatic resend."""

        response = self.client.query(
            TableName=self.table_name,
            IndexName="StatusDueIndex",
            KeyConditionExpression="#pk = :pk AND #sk <= :sk",
            ExpressionAttributeNames={"#pk": "GSI1PK", "#sk": "GSI1SK"},
            ExpressionAttributeValues={":pk": _s("STATUS#sending"), ":sk": _s(f"{now_epoch:020d}#~")},
            Limit=limit,
        )
        jobs = response.get("Items", []) if isinstance(response, dict) else []
        return [
            _text(item, "jobId")
            for item in jobs
            if isinstance(item, dict) and _text_optional(item, "entityType") == "NOTIFICATION_JOB"
        ][:limit]

    def mark_expired_sending_unknown(self, job_id: str, *, now_epoch: int) -> bool:
        """Stop an expired lease without making another provider call."""

        item = self.get_job(job_id)
        if item is None or _text_optional(item, "status") != "sending":
            return False
        lease_until = _number_optional(item, "leaseUntilEpoch")
        if lease_until is None or lease_until > now_epoch:
            return False
        claim = _claim_from_item(item, job_id, _number(item, "attemptCount"))
        try:
            self._finish(
                claim,
                status="unknown",
                now_epoch=now_epoch,
                attempt_status="unknown",
                reason="delivery lease expired; provider outcome requires reconciliation",
                event_type="NotificationNeedsReview",
            )
        except Exception as error:
            if not _is_transaction_conditional_failure(error):
                raise
            return False
        return True

    def _finish(self, claim: JobClaim, *, status: str, now_epoch: int, attempt_status: str, event_type: str, provider_message_id: str | None = None, reason: str | None = None) -> None:
        event_id = f"{claim.job_id}-{claim.attempt_number:06d}-{event_type}"
        job_values = {
            ":status": _s(status),
            ":sending": _s("sending"),
            ":now": _n(now_epoch),
            ":gsiPk": _s(f"STATUS#{status}"),
            ":gsiSk": _s(_due_sort_key(now_epoch, claim.job_id)),
        }
        job_assignments = ["#status = :status", "updatedAtEpoch = :now", "GSI1PK = :gsiPk", "GSI1SK = :gsiSk"]
        if provider_message_id is not None:
            job_assignments.append("providerMessageId = :providerMessageId")
            job_values[":providerMessageId"] = _s(provider_message_id)
        if reason is not None:
            job_assignments.append("lastError = :reason")
            job_values[":reason"] = _s(reason)
        outbox = {
            **_key(outbox_key(claim.job_id, event_type, claim.attempt_number)),
            "entityType": _s("OUTBOX"),
            "schemaVersion": _n(1),
            "eventType": _s(event_type),
            "jobId": _s(claim.job_id),
            "productId": _s(claim.product_id),
            "tenantId": _s(claim.tenant_id),
            "correlationId": _s(claim.correlation_id),
            "causationId": _s(claim.causation_id),
            "channel": _s(claim.channel),
            "templateId": _s(claim.template_id),
            "status": _s("pending"),
            "createdAtEpoch": _n(now_epoch),
        }
        if provider_message_id is not None:
            outbox["providerMessageId"] = _s(provider_message_id)
        if reason is not None:
            outbox["reason"] = _s(reason)
        self.client.transact_write_items(
            TransactItems=[
                {
                    "Update": {
                        "TableName": self.table_name,
                        "Key": _key(job_key(claim.job_id)),
                        "UpdateExpression": "SET " + ", ".join(job_assignments) + " REMOVE leaseUntilEpoch",
                        "ConditionExpression": "#status = :sending",
                        "ExpressionAttributeNames": {"#status": "status"},
                        "ExpressionAttributeValues": job_values,
                    }
                },
                {
                    "Update": {
                        "TableName": self.table_name,
                        "Key": _key(attempt_key(claim.job_id, claim.attempt_number)),
                        "UpdateExpression": "SET #status = :attemptStatus, finishedAtEpoch = :now",
                        "ExpressionAttributeNames": {"#status": "status"},
                        "ExpressionAttributeValues": {":attemptStatus": _s(attempt_status), ":now": _n(now_epoch)},
                    }
                },
                {"Put": {"TableName": self.table_name, "Item": outbox, "ConditionExpression": "attribute_not_exists(PK)"}},
            ]
        )


def _claim_from_item(item: dict[str, Any], job_id: str, attempt_number: int) -> JobClaim:
    try:
        variables = json.loads(_text(item, "variablesJson"))
    except json.JSONDecodeError as error:
        raise RuntimeError("notification variables are not valid JSON") from error
    if not isinstance(variables, dict) or not all(isinstance(key, str) and isinstance(value, str) for key, value in variables.items()):
        raise RuntimeError("notification variables are invalid")
    return JobClaim(
        job_id=job_id,
        attempt_number=attempt_number,
        channel=_text(item, "channel"),
        email=_text_optional(item, "recipientEmail"),
        phone=_text_optional(item, "recipientPhone"),
        template_id=_text(item, "templateId"),
        template_version=_number(item, "templateVersion"),
        locale=_text(item, "locale"),
        variables=variables,
        expires_at_epoch=_number(item, "expiresAtEpoch"),
        product_id=_text(item, "productId"),
        tenant_id=_text(item, "tenantId"),
        correlation_id=_text(item, "correlationId"),
        causation_id=_text(item, "causationId"),
        dedupe_key_hash=_text(item, "dedupeKeyHash"),
        recipient_hash=_text(item, "recipientHash"),
        email_provider_primary=_text_optional(item, "emailProviderPrimary"),
        email_provider_secondary=_text_optional(item, "emailProviderSecondary"),
        attachment_bucket=_text_optional(item, "attachmentBucket"),
        attachment_key=_text_optional(item, "attachmentKey"),
        attachment_filename=_text_optional(item, "attachmentFilename"),
        attachment_content_type=_text_optional(item, "attachmentContentType"),
        whatsapp_template_name=_text_optional(item, "whatsappTemplateName"),
        whatsapp_template_language=_text_optional(item, "whatsappTemplateLanguage"),
    )


def _due_sort_key(epoch: int, job_id: str) -> str:
    return f"{epoch:020d}#{job_id}"


def _sha256(value: str) -> str:
    import hashlib

    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def _key(key: dict[str, str]) -> dict[str, dict[str, str]]:
    return {name: _s(value) for name, value in key.items()}


def _s(value: str) -> dict[str, str]:
    return {"S": value}


def _n(value: int) -> dict[str, str]:
    return {"N": str(value)}


def _optional_s(name: str, value: str | None) -> dict[str, dict[str, str]]:
    return {name: _s(value)} if value is not None else {}


def _optional_n(name: str, value: int | None) -> dict[str, dict[str, str]]:
    return {name: _n(value)} if value is not None else {}


def _text(item: dict[str, Any], name: str) -> str:
    value = _text_optional(item, name)
    if value is None:
        raise RuntimeError(f"notification record is missing {name}")
    return value


def _text_optional(item: dict[str, Any], name: str) -> str | None:
    value = item.get(name)
    return value.get("S") if isinstance(value, dict) and isinstance(value.get("S"), str) and value["S"] else None


def _number(item: dict[str, Any], name: str) -> int:
    value = item.get(name)
    try:
        return int(value["N"])
    except (KeyError, TypeError, ValueError) as error:
        raise RuntimeError(f"notification record has invalid {name}") from error


def _number_optional(item: dict[str, Any], name: str) -> int | None:
    value = item.get(name)
    if value is None:
        return None
    return _number(item, name)


def _is_conditional_failure(error: Exception) -> bool:
    response = getattr(error, "response", None)
    return isinstance(response, dict) and response.get("Error", {}).get("Code") == "ConditionalCheckFailedException"


def _is_transaction_conditional_failure(error: Exception) -> bool:
    response = getattr(error, "response", None)
    if not isinstance(response, dict):
        return False
    code = response.get("Error", {}).get("Code")
    return code in {"TransactionCanceledException", "ConditionalCheckFailedException"}


def _hourly_quota() -> int | None:
    value = os.environ.get("NOTIFICATION_MAX_MESSAGES_PER_TENANT_HOUR", "").strip()
    if not value:
        return None
    try:
        parsed = int(value)
    except ValueError as error:
        raise RuntimeError("NOTIFICATION_MAX_MESSAGES_PER_TENANT_HOUR must be an integer") from error
    if parsed < 1 or parsed > 100_000:
        raise RuntimeError("NOTIFICATION_MAX_MESSAGES_PER_TENANT_HOUR is outside the allowed range")
    return parsed
