from __future__ import annotations

from dataclasses import replace

import pytest

from backend.domain.inventory import InventoryState
from backend.domain.pricing import OrderPricingInput, calculate_order_pricing
from backend.domain.registration import RegistrationRequest, prepare_registration
from backend.persistence.registration_transaction import (
    ParticipantSnapshot,
    RegistrationTransactionInput,
    build_batch_registration_transaction,
    build_registration_transaction,
)


def _transaction_input() -> RegistrationTransactionInput:
    reservation = prepare_registration(
        RegistrationRequest(
            event_id="event-1",
            ticket_id="ticket-1",
            participant_count=1,
            pricing=OrderPricingInput(
                ticket_subtotal_paise=50_000,
                sportpass_fee_paise=2_000,
                fee_bearer="participant",
                policy_id="standard",
                policy_version=3,
            ),
            inventory=InventoryState(capacity=500),
            idempotency_key="checkout-key-123456",
            now_epoch=1_700_000_000,
            hold_expires_at_epoch=1_700_000_900,
        )
    )
    return RegistrationTransactionInput(
        org_id="org-1",
        event_id="event-1",
        event_name="Asha 5K",
        ticket_id="ticket-1",
        registration_id="registration-1",
        order_id="order-1",
        command_id="command-1",
        outbox_id="outbox-1",
        caller_id="user-1",
        idempotency_key="checkout-key-123456",
        payload_digest="digest-1",
        event_meta_version=4,
        ticket_meta_version=2,
        event_inventory_version=1,
        ticket_inventory_version=1,
        event_inventory=InventoryState(capacity=500),
        ticket_inventory=InventoryState(capacity=100),
        reservation=reservation,
        participant=ParticipantSnapshot(
            full_name="Asha Rao",
            email="asha@example.com",
            phone="9876543210",
            date_of_birth="1995-06-20",
            consent_version="v1",
        ),
        now_epoch=1_700_000_000,
        refund_policy_enabled=True,
        refund_policy_type="partial_refund",
        refund_cutoff_at_epoch=1_800_000_000,
        refund_percentage=75,
        platform_fee_refundable=False,
    )


def test_registration_transaction_is_bounded_and_atomic() -> None:
    transaction = build_registration_transaction(_transaction_input())

    assert len(transaction.transact_items) == 12
    assert "ConditionCheck" in transaction.transact_items[0]
    assert "ConditionCheck" in transaction.transact_items[1]
    assert transaction.transact_items[2]["Update"]["ConditionExpression"] == (
        "#version = :eventInventoryVersion AND #available >= :participants"
    )
    assert transaction.transact_items[4]["Put"]["Item"]["participantPayablePaise"] == {"N": "52000"}
    assert transaction.transact_items[4]["Put"]["Item"]["refundPercentage"] == {"N": "75"}
    assert transaction.transact_items[7]["Put"]["Item"]["flow"] == {"S": "registration.create"}
    assert transaction.transact_items[8]["Put"]["Item"]["entityType"] == {"S": "REGISTRATION_LOOKUP"}
    assert transaction.transact_items[9]["Put"]["Item"]["jobType"] == {"S": "CREATE_PAYMENT_SESSION"}
    assert transaction.transact_items[10]["Put"]["Item"]["jobType"] == {"S": "EXPIRE_REGISTRATION_HOLD"}
    assert transaction.transact_items[11]["Put"]["Item"]["entityType"] == {"S": "REGISTRATION_REFERENCE_LOOKUP"}


def test_registration_transaction_uses_typed_dynamodb_keys() -> None:
    transaction = build_registration_transaction(_transaction_input())

    for action in transaction.transact_items:
        payload = next(iter(action.values()))
        key = payload.get("Key")
        if key is None:
            continue
        assert all(
            isinstance(key_part, dict) and set(key_part) == {"S"} and isinstance(key_part["S"], str)
            for key_part in (key.get("PK"), key.get("SK"))
        )


def test_last_ticket_and_idempotency_guards_are_atomic_conditions() -> None:
    transaction = build_registration_transaction(_transaction_input())
    event_inventory = transaction.transact_items[2]["Update"]
    ticket_inventory = transaction.transact_items[3]["Update"]
    command = transaction.transact_items[7]["Put"]

    assert "#available >= :participants" in event_inventory["ConditionExpression"]
    assert "#available >= :one" in ticket_inventory["ConditionExpression"]
    assert command["ConditionExpression"] == "attribute_not_exists(PK)"


def test_registration_transaction_uses_server_owned_tenant_keys() -> None:
    transaction = build_registration_transaction(_transaction_input())
    items = transaction.transact_items

    for action in items:
        payload = next(iter(action.values()))
        if "Key" in payload:
            key = payload["Key"]
            partition_key = key["PK"]["S"]
            assert partition_key.startswith("ORG#org-1") or partition_key.startswith("UNIQUE#REGISTRATION#") or partition_key.startswith("UNIQUE#REGISTRATION_REFERENCE#")
        if "Item" in payload:
            assert (
                payload["Item"]["PK"]["S"].startswith("ORG#org-1")
                or payload["Item"]["PK"]["S"].startswith("UNIQUE#REGISTRATION#")
                or payload["Item"]["PK"]["S"].startswith("UNIQUE#REGISTRATION_REFERENCE#")
            )


def test_transaction_does_not_accept_stale_or_unavailable_inventory() -> None:
    values = _transaction_input()
    unavailable = replace(values, event_inventory=InventoryState(capacity=1, confirmed=1))

    with pytest.raises(Exception, match="event inventory"):
        build_registration_transaction(unavailable)


def test_free_registration_confirms_inventory_without_payment_outbox() -> None:
    values = _transaction_input()
    free_reservation = prepare_registration(
        RegistrationRequest(
            event_id="event-1",
            ticket_id="ticket-1",
            participant_count=1,
            pricing=OrderPricingInput(
                ticket_subtotal_paise=0,
                sportpass_fee_paise=0,
                fee_bearer="participant",
                policy_id="standard",
                policy_version=3,
            ),
            inventory=InventoryState(capacity=500),
            idempotency_key="checkout-key-free",
            now_epoch=1_700_000_000,
            hold_expires_at_epoch=1_700_000_900,
        )
    )
    transaction = build_registration_transaction(replace(values, reservation=free_reservation))

    assert len(transaction.transact_items) == 11
    assert "#confirmed = #confirmed + :participants" in transaction.transact_items[2]["Update"]["UpdateExpression"]
    assert transaction.transact_items[4]["Put"]["Item"]["status"] == {"S": "confirmed"}
    assert transaction.transact_items[7]["Put"]["Item"]["paymentStatus"] == {"S": "free"}
    assert transaction.transact_items[9]["Put"]["Item"]["jobType"] == {"S": "ISSUE_TICKET"}
    assert all(
        action[next(iter(action))].get("Item", {}).get("entityType") != {"S": "JOB_INTENT"}
        for action in transaction.transact_items
        if action is not transaction.transact_items[9]
    )


def test_group_registration_writes_all_participant_snapshots_and_counts_inventory() -> None:
    values = _transaction_input()
    second = ParticipantSnapshot(
        full_name="Ravi Rao",
        email="ravi@example.com",
        phone="9876543211",
        consent_version="sportpass-v1-ui",
        responses_json='{"full_name":"Ravi Rao","role":"runner"}',
    )
    reservation = prepare_registration(
        RegistrationRequest(
            event_id="event-1",
            ticket_id="ticket-1",
            participant_count=2,
            pricing=OrderPricingInput(
                ticket_subtotal_paise=50_000,
                sportpass_fee_paise=2_000,
                fee_bearer="participant",
                policy_id="standard",
                policy_version=3,
            ),
            inventory=InventoryState(capacity=500),
            idempotency_key="checkout-key-group",
            now_epoch=1_700_000_000,
            hold_expires_at_epoch=1_700_000_900,
        )
    )
    transaction = build_registration_transaction(
        replace(
            values,
            reservation=reservation,
            participants=(values.participant, second),
        )
    )

    participant_items = [
        action["Put"]["Item"]
        for action in transaction.transact_items
        if "Put" in action and action["Put"]["Item"].get("entityType") == {"S": "PARTICIPANT_SNAPSHOT"}
    ]
    assert [item["SK"] for item in participant_items] == [{"S": "PERSON#PRIMARY"}, {"S": "PERSON#2"}]
    registration_item = next(
        action["Put"]["Item"]
        for action in transaction.transact_items
        if "Put" in action and action["Put"]["Item"].get("entityType") == {"S": "REGISTRATION"}
    )
    assert registration_item["participantCount"] == {"N": "2"}
    assert transaction.transact_items[2]["Update"]["ExpressionAttributeValues"][":participants"] == {"N": "2"}


def test_batch_registration_shares_order_and_aggregates_inventory() -> None:
    first = _transaction_input()
    second = replace(
        first,
        registration_id="registration-2",
        command_id="command-2",
        outbox_id="outbox-2",
    )
    transaction = build_batch_registration_transaction(
        (first, second),
        parent_idempotency_key="checkout-batch-123456",
        parent_payload_digest="batch-digest",
        parent_command_id="parent-command",
    )
    event_update = next(action["Update"] for action in transaction.transact_items if action.get("Update", {}).get("Key", {}).get("SK") == {"S": "INVENTORY#EVENT"})
    ticket_update = next(action["Update"] for action in transaction.transact_items if action.get("Update", {}).get("Key", {}).get("SK") == {"S": "INVENTORY#TICKET#ticket-1"})
    order = next(action["Put"]["Item"] for action in transaction.transact_items if action.get("Put", {}).get("Item", {}).get("entityType") == {"S": "ORDER"})
    registrations = [action["Put"]["Item"] for action in transaction.transact_items if action.get("Put", {}).get("Item", {}).get("entityType") == {"S": "REGISTRATION"}]

    assert event_update["ExpressionAttributeValues"][":participants"] == {"N": "2"}
    assert ticket_update["ExpressionAttributeValues"][":entries"] == {"N": "2"}
    assert order["batchSize"] == {"N": "2"}
    assert order["participantPayablePaise"] == {"N": "104000"}
    assert len(registrations) == 2
    assert all(item["status"] == {"S": "pending_payment"} for item in registrations)


def test_batch_registration_accepts_a_single_entry() -> None:
    transaction = build_batch_registration_transaction(
        (_transaction_input(),),
        parent_idempotency_key="checkout-single-123456",
        parent_payload_digest="single-digest",
        parent_command_id="single-parent-command",
    )

    order = next(
        action["Put"]["Item"]
        for action in transaction.transact_items
        if action.get("Put", {}).get("Item", {}).get("entityType") == {"S": "ORDER"}
    )
    assert order["batchSize"] == {"N": "1"}
