"""Build Core-owned ticket issuance intents."""

from __future__ import annotations

from typing import Any

from backend.reference_ids import display_registration_reference


def build_ticket_intent(
    *,
    org_id: str,
    event_id: str,
    registration_id: str,
    order_id: str,
    outbox_id: str,
    now_epoch: int,
    registration_reference: str | None = None,
) -> dict[str, Any]:
    item = {
        "PK": {"S": f"ORG#{org_id}#OUTBOX#{outbox_id}"},
        "SK": {"S": "META"},
        "entityType": {"S": "JOB_INTENT"},
        "schemaVersion": {"N": "1"},
        "jobType": {"S": "ISSUE_TICKET"},
        "aggregateType": {"S": "REGISTRATION"},
        "aggregateId": {"S": registration_id},
        "outboxId": {"S": outbox_id},
        "orgId": {"S": org_id},
        "eventId": {"S": event_id},
        "registrationId": {"S": registration_id},
        "registrationReference": {"S": display_registration_reference(registration_id, registration_reference)},
        "orderId": {"S": order_id},
        "status": {"S": "pending"},
        "attempts": {"N": "0"},
        "availableAtEpoch": {"N": str(now_epoch)},
        "createdAtEpoch": {"N": str(now_epoch)},
        "G2PK": {"S": f"ORG#{org_id}#EVENT#{event_id}#JOBS"},
        "G2SK": {"S": f"{now_epoch:013d}#{outbox_id}"},
    }
    return {"Put": {"TableName": "__CORE_TABLE_NAME__", "Item": item, "ConditionExpression": "attribute_not_exists(PK)"}}
