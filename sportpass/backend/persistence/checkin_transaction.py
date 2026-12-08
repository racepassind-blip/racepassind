"""Atomic event-day admission transition for one registration/checkpoint."""

from __future__ import annotations

from typing import Any

from .keys import checkin_key, event_meta_key, registration_meta_key
from backend.reference_ids import display_registration_reference


def build_checkin_transaction(
    *,
    core_table_name: str,
    org_id: str,
    event_id: str,
    registration_id: str,
    ticket_id: str,
    checkpoint_id: str,
    actor_id: str,
    device_id: str | None,
    event_version: int,
    registration_version: int,
    now_epoch: int,
    registration_already_checked_in: bool = False,
    registration_reference: str | None = None,
) -> list[dict[str, Any]]:
    """Build a bounded, conditional check-in transaction.

    The registration version is guarded so cancellation and check-in cannot both
    win. The unique check-in item is guarded separately so duplicate scans are
    harmless and visible to the caller.
    """

    registration_key = registration_meta_key(org_id, registration_id)
    admission_key = checkin_key(org_id, registration_id, checkpoint_id)
    names = {"#status": "status", "#version": "version"}
    event_values = {
        ":published": {"S": "published"},
        ":eventVersion": {"N": str(event_version)},
        ":now": {"N": str(now_epoch)},
    }
    registration_values = {
        ":confirmed": {"S": "confirmed"},
        ":checkedIn": {"S": "checked_in"},
        ":registrationVersion": {"N": str(registration_version)},
        ":now": {"N": str(now_epoch)},
        ":one": {"N": "1"},
        ":actor": {"S": actor_id},
        ":checkpoint": {"S": checkpoint_id},
    }
    registration_update_values = {
        **registration_values,
        ":notCheckedIn": {"S": "not_checked_in"},
    }
    registration_update = (
        {
            "ConditionCheck": {
                "TableName": core_table_name,
                "Key": _item_key(registration_key),
                "ConditionExpression": "#version = :registrationVersion AND #status = :confirmed AND checkInStatus = :checkedIn",
                "ExpressionAttributeNames": names,
                "ExpressionAttributeValues": {**registration_update_values, ":checkedIn": {"S": "checked_in"}},
            }
        }
        if registration_already_checked_in
        else {
            "Update": {
                "TableName": core_table_name,
                "Key": _item_key(registration_key),
                "UpdateExpression": (
                    "SET checkInStatus = :checkedIn, checkInAtEpoch = :now, "
                    "checkInActorId = :actor, checkInCheckpointId = :checkpoint, "
                    "#version = #version + :one"
                ),
                "ConditionExpression": (
                    "#version = :registrationVersion AND #status = :confirmed "
                    "AND (attribute_not_exists(checkInStatus) OR checkInStatus = :notCheckedIn)"
                ),
                "ExpressionAttributeNames": names,
                "ExpressionAttributeValues": registration_update_values,
            }
        }
    )
    checkin_item: dict[str, Any] = {
        **_item_key(admission_key),
        "entityType": {"S": "CHECKIN"},
        "schemaVersion": {"N": "1"},
        "orgId": {"S": org_id},
        "eventId": {"S": event_id},
        "registrationId": {"S": registration_id},
        "registrationReference": {"S": display_registration_reference(registration_id, registration_reference)},
        "ticketId": {"S": ticket_id},
        "checkpointId": {"S": checkpoint_id},
        "status": {"S": "checked_in"},
        "checkedInAtEpoch": {"N": str(now_epoch)},
        "checkedInBy": {"S": actor_id},
        "G2PK": {"S": f"ORG#{org_id}#EVENT#{event_id}#CHECKINS"},
        "G2SK": {"S": f"{now_epoch:013d}#{registration_id}"},
    }
    if device_id is not None:
        checkin_item["deviceId"] = {"S": device_id}

    return [
        {
            "ConditionCheck": {
                "TableName": core_table_name,
                "Key": _item_key(event_meta_key(org_id, event_id)),
                "ConditionExpression": (
                    "#status = :published AND #version = :eventVersion "
                    "AND endsAtEpoch >= :now"
                ),
                "ExpressionAttributeNames": {"#status": "status", "#version": "version"},
                "ExpressionAttributeValues": event_values,
            }
        },
        registration_update,
        {
            "Put": {
                "TableName": core_table_name,
                "Item": checkin_item,
                "ConditionExpression": "attribute_not_exists(PK)",
            }
        },
    ]


def _item_key(key: dict[str, str]) -> dict[str, dict[str, str]]:
    return {name: {"S": value} for name, value in key.items()}
