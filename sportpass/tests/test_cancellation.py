from __future__ import annotations

import pytest

from backend.domain.cancellation import CancellationPolicy, decide_cancellation_refund
from backend.domain.errors import CancellationUnavailable
from backend.persistence.cancellation_transaction import (
    CancellationTransactionInput,
    build_cancellation_transaction,
)


def _values(**overrides):
    values = dict(
        org_id="org-1",
        event_id="event-1",
        event_name="Asha 5K",
        ticket_id="ticket-1",
        registration_id="registration-1",
        order_id="order-1",
        command_id="command-1",
        outbox_id="outbox-1",
        notification_outbox_id="notification-outbox-1",
        caller_id="user-1",
        idempotency_key="cancel-key-123456",
        payload_digest="cancel-digest-1",
        reason="cannot attend",
        event_version=2,
        registration_version=3,
        order_version=4,
        event_inventory_version=5,
        ticket_inventory_version=6,
        registration_status="confirmed",
        order_status="confirmed",
        payment_status="captured",
        participant_count=1,
        refund_amount_paise=50_000,
        refund_status="requested",
        refund_id="refund-order-1",
        refund_idempotency_key="refund-order-1",
        refund_payload_digest="refund-digest-1",
        payment_id="payment-1",
        participant_name="Asha Rao",
        participant_email="asha@example.com",
        participant_phone="9876543210",
        currency="INR",
        now_epoch=1_700_000_000,
    )
    values.update(overrides)
    return CancellationTransactionInput(**values)


def test_full_refund_excludes_non_refundable_participant_fee() -> None:
    result = decide_cancellation_refund(
        CancellationPolicy(True, "full_refund", 1_800_000_000, None, False),
        payment_status="captured",
        participant_payable_paise=52_000,
        sportpass_fee_paise=2_000,
        fee_bearer="participant",
        now_epoch=1_700_000_000,
    )

    assert result.refund_amount_paise == 50_000
    assert result.refund_status == "requested"


def test_organizer_approval_does_not_implicitly_execute_refund() -> None:
    result = decide_cancellation_refund(
            CancellationPolicy(True, "organizer_approval", 1_800_000_000, None, True),
            payment_status="captured",
            participant_payable_paise=52_000,
            sportpass_fee_paise=2_000,
            fee_bearer="participant",
            now_epoch=1_700_000_000,
        )
    assert result.refund_status == "requested"
    assert result.refund_amount_paise == 52_000


def test_cancellation_transaction_releases_confirmed_inventory_and_enqueues_refund() -> None:
    transaction = build_cancellation_transaction(_values())

    assert len(transaction.transact_items) == 9
    assert transaction.transact_items[1]["Update"]["ExpressionAttributeNames"]["#confirmed"] == "confirmed"
    assert "refundReservedPaise = refundReservedPaise + :refundAmount" in transaction.transact_items[4]["Update"]["UpdateExpression"]
    assert transaction.transact_items[6]["Put"]["Item"]["entityType"] == {"S": "JOB_INTENT"}
    assert transaction.transact_items[6]["Put"]["Item"]["jobType"] == {"S": "SEND_NOTIFICATION"}
    assert transaction.transact_items[7]["Put"]["Item"]["entityType"] == {"S": "REFUND"}
    assert transaction.transact_items[8]["Put"]["Item"]["jobType"] == {"S": "REQUEST_REFUND"}
    assert "cancel-key-123456" not in transaction.transact_items[5]["Put"]["Item"]["PK"]["S"]


def test_pending_payment_cancellation_releases_hold_without_refund_job() -> None:
    transaction = build_cancellation_transaction(
        _values(
            registration_status="pending_payment",
            order_status="awaiting_payment",
            payment_status="pending",
            refund_amount_paise=0,
            refund_status="not_due",
            payment_id=None,
        )
    )

    assert len(transaction.transact_items) == 7
    assert transaction.transact_items[1]["Update"]["ExpressionAttributeNames"]["#held"] == "held"


def test_manual_payment_refund_is_recorded_without_provider_refund_job() -> None:
    transaction = build_cancellation_transaction(
        _values(manual_payment=True, payment_id=None)
    )

    assert len(transaction.transact_items) == 8
    refund_item = transaction.transact_items[7]["Put"]["Item"]
    assert refund_item["manual"] == {"BOOL": True}
    assert "paymentId" not in refund_item
    assert all(
        action.get("Put", {}).get("Item", {}).get("jobType") != {"S": "REQUEST_REFUND"}
        for action in transaction.transact_items
    )
