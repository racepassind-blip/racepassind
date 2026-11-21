from __future__ import annotations

from backend.persistence.cancellation_transaction import CancellationTransactionInput, build_cancellation_transaction


def test_payment_review_refund_transaction_cancels_hold_and_captures_refund_balance() -> None:
    transaction = build_cancellation_transaction(
        CancellationTransactionInput(
            org_id="org-1",
            event_id="event-1",
            event_name="Test event",
            ticket_id="ticket-1",
            registration_id="registration-1",
            order_id="order-1",
            command_id="command-1",
            outbox_id="outbox-1",
            notification_outbox_id="notification-1",
            caller_id="participant-1",
            idempotency_key="admin-review-order-1",
            payload_digest="digest-1",
            reason="Cashfree capture could not confirm booking",
            event_version=1,
            registration_version=1,
            order_version=1,
            event_inventory_version=1,
            ticket_inventory_version=1,
            registration_status="pending_payment",
            order_status="payment_review",
            payment_status="needs_review",
            participant_count=1,
            refund_amount_paise=1200,
            refund_status="requested",
            refund_id="review-refund-order-1",
            refund_idempotency_key="review-refund-order-1",
            refund_payload_digest="refund-digest-1",
            payment_id="pay-1",
            participant_name="Participant",
            participant_email="participant@example.com",
            participant_phone=None,
            currency="INR",
            now_epoch=100,
            actor_is_organizer=True,
        )
    )

    order_update = next(action["Update"] for action in transaction.transact_items if "Update" in action and action["Update"]["Key"]["PK"]["S"].endswith("#ORDER#order-1") and "#status = :cancelled" in action["Update"]["UpdateExpression"])
    assert "paymentStatus = :captured" in order_update["UpdateExpression"]
    assert order_update["ExpressionAttributeValues"][":captured"] == {"S": "captured"}
    assert order_update["ConditionExpression"].endswith("paymentStatus = :paymentStatus")
