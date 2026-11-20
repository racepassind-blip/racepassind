from __future__ import annotations

import pytest

from backend.domain.errors import InvalidPricing, InventoryUnavailable
from backend.domain.inventory import InventoryState
from backend.domain.pricing import OrderPricingInput, calculate_order_pricing
from backend.domain.registration import RegistrationRequest, prepare_registration


def test_participant_bears_sportpass_fee() -> None:
    snapshot = calculate_order_pricing(
        OrderPricingInput(
            ticket_subtotal_paise=50_000,
            sportpass_fee_paise=2_000,
            fee_bearer="participant",
            policy_id="standard",
            policy_version=3,
        )
    )

    assert snapshot.participant_payable_paise == 52_000
    assert snapshot.organizer_entitlement_paise == 50_000
    assert snapshot.sportpass_fee_paise == 2_000


def test_organizer_bears_sportpass_fee() -> None:
    snapshot = calculate_order_pricing(
        OrderPricingInput(
            ticket_subtotal_paise=50_000,
            sportpass_fee_paise=2_000,
            fee_bearer="organizer",
        )
    )

    assert snapshot.participant_payable_paise == 50_000
    assert snapshot.organizer_entitlement_paise == 48_000


def test_pricing_rejects_discount_above_subtotal() -> None:
    with pytest.raises(InvalidPricing):
        calculate_order_pricing(
            OrderPricingInput(ticket_subtotal_paise=10_000, discount_paise=10_001)
        )


def test_inventory_transitions_preserve_capacity() -> None:
    inventory = InventoryState(capacity=2).reserve()
    inventory = inventory.confirm_hold()
    inventory = inventory.reserve()
    inventory = inventory.release_hold()

    assert inventory == InventoryState(capacity=2, confirmed=1)
    assert inventory.available == 1


def test_inventory_rejects_oversell_and_duplicate_release() -> None:
    inventory = InventoryState(capacity=1).reserve()
    with pytest.raises(InventoryUnavailable):
        inventory.reserve()
    with pytest.raises(InventoryUnavailable):
        inventory.release_hold(2)


def test_registration_prepares_fee_snapshot_and_inventory_hold() -> None:
    reservation = prepare_registration(
        RegistrationRequest(
            event_id="event-1",
            ticket_id="ticket-1",
            participant_count=2,
            pricing=OrderPricingInput(
                ticket_subtotal_paise=100_000,
                sportpass_fee_paise=2_000,
                policy_id="standard",
                policy_version=3,
            ),
            inventory=InventoryState(capacity=3),
            idempotency_key="checkout-key-123456",
            now_epoch=1_700_000_000,
            hold_expires_at_epoch=1_700_000_900,
        )
    )

    assert reservation.inventory_after_reservation == InventoryState(capacity=3, held=2)
    assert reservation.pricing.participant_payable_paise == 102_000
    assert reservation.hold_expires_at_epoch == 1_700_000_900


def test_registration_rejects_expired_hold_and_short_idempotency_key() -> None:
    request = RegistrationRequest(
        event_id="event-1",
        ticket_id="ticket-1",
        participant_count=1,
        pricing=OrderPricingInput(ticket_subtotal_paise=1_000),
        inventory=InventoryState(capacity=1),
        idempotency_key="too-short",
        now_epoch=100,
        hold_expires_at_epoch=99,
    )

    with pytest.raises(ValueError):
        prepare_registration(request)
