"""Integer-paise pricing rules for event checkout.

This module contains no DynamoDB, HTTP or payment-provider code. The resulting
snapshot is stored on an order and must not be recalculated after payment.
"""

from dataclasses import dataclass
from typing import Literal

from .errors import InvalidPricing

FeeBearer = Literal["participant", "organizer"]


@dataclass(frozen=True, slots=True)
class OrderPricingInput:
    """Validated checkout components before the order snapshot is created."""

    ticket_subtotal_paise: int
    addons_subtotal_paise: int = 0
    discount_paise: int = 0
    sportpass_fee_paise: int = 0
    participant_extra_fee_paise: int = 0
    organizer_extra_deduction_paise: int = 0
    fee_bearer: FeeBearer = "participant"
    currency: str = "INR"
    policy_id: str = "default"
    policy_version: int = 1


@dataclass(frozen=True, slots=True)
class OrderPricingSnapshot:
    """Frozen financial allocation persisted with an order."""

    ticket_subtotal_paise: int
    addons_subtotal_paise: int
    discount_paise: int
    sportpass_fee_paise: int
    participant_extra_fee_paise: int
    organizer_extra_deduction_paise: int
    fee_bearer: FeeBearer
    participant_payable_paise: int
    organizer_entitlement_paise: int
    currency: str
    policy_id: str
    policy_version: int

    @property
    def subtotal_after_discount_paise(self) -> int:
        """Ticket and add-on value after discounts, before fee allocation."""
        return self.ticket_subtotal_paise + self.addons_subtotal_paise - self.discount_paise


def _require_non_negative(name: str, value: int) -> None:
    if not isinstance(value, int) or isinstance(value, bool) or value < 0:
        raise InvalidPricing(f"{name} must be a non-negative integer number of paise")


def calculate_order_pricing(values: OrderPricingInput) -> OrderPricingSnapshot:
    """Calculate and freeze the participant and organizer allocation.

    SportPass's fee is charged to the participant or deducted from the organizer
    according to the saved policy. Other components remain explicit so gateway
    charges and taxes cannot accidentally disappear into the SportPass fee.
    """

    monetary_fields = (
        "ticket_subtotal_paise",
        "addons_subtotal_paise",
        "discount_paise",
        "sportpass_fee_paise",
        "participant_extra_fee_paise",
        "organizer_extra_deduction_paise",
    )
    for field_name in monetary_fields:
        _require_non_negative(field_name, getattr(values, field_name))

    if values.discount_paise > values.ticket_subtotal_paise + values.addons_subtotal_paise:
        raise InvalidPricing("discount cannot exceed the ticket and add-on subtotal")
    if values.currency != "INR":
        raise InvalidPricing("SportPass v2 currently supports INR orders only")
    if values.fee_bearer not in ("participant", "organizer"):
        raise InvalidPricing("fee_bearer must be participant or organizer")
    if not values.policy_id or values.policy_version < 1:
        raise InvalidPricing("a versioned pricing policy is required")

    base_paise = values.ticket_subtotal_paise + values.addons_subtotal_paise - values.discount_paise
    participant_fee = values.sportpass_fee_paise if values.fee_bearer == "participant" else 0
    organizer_fee = values.sportpass_fee_paise if values.fee_bearer == "organizer" else 0
    participant_payable = base_paise + participant_fee + values.participant_extra_fee_paise
    organizer_entitlement = base_paise - organizer_fee - values.organizer_extra_deduction_paise

    if organizer_entitlement < 0:
        raise InvalidPricing("organizer entitlement cannot be negative")

    return OrderPricingSnapshot(
        ticket_subtotal_paise=values.ticket_subtotal_paise,
        addons_subtotal_paise=values.addons_subtotal_paise,
        discount_paise=values.discount_paise,
        sportpass_fee_paise=values.sportpass_fee_paise,
        participant_extra_fee_paise=values.participant_extra_fee_paise,
        organizer_extra_deduction_paise=values.organizer_extra_deduction_paise,
        fee_bearer=values.fee_bearer,
        participant_payable_paise=participant_payable,
        organizer_entitlement_paise=organizer_entitlement,
        currency=values.currency,
        policy_id=values.policy_id,
        policy_version=values.policy_version,
    )
