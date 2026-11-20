"""Provider-independent registration reservation contract.

The persistence adapter will turn this reservation into one bounded DynamoDB
transaction. It must condition event/ticket versions, reserve inventory, save
the pricing snapshot and persist the caller-scoped idempotency result together.
"""

from dataclasses import dataclass

from .inventory import InventoryState
from .pricing import OrderPricingInput, OrderPricingSnapshot, calculate_order_pricing


@dataclass(frozen=True, slots=True)
class RegistrationRequest:
    """Validated inputs needed to prepare an individual-entry reservation."""

    event_id: str
    ticket_id: str
    participant_count: int
    pricing: OrderPricingInput
    inventory: InventoryState
    idempotency_key: str
    now_epoch: int
    hold_expires_at_epoch: int


@dataclass(frozen=True, slots=True)
class RegistrationReservation:
    """Pure result consumed by the DynamoDB transaction adapter."""

    event_id: str
    ticket_id: str
    participant_count: int
    inventory_after_reservation: InventoryState
    pricing: OrderPricingSnapshot
    idempotency_key: str
    hold_expires_at_epoch: int


def prepare_registration(request: RegistrationRequest) -> RegistrationReservation:
    """Validate and calculate a reservation without performing I/O.

    No payment provider, email service or database call belongs here. The
    adapter must persist the returned result atomically with the stock hold and
    command record, then perform external payment work after that transaction.
    """

    _require_identifier("event_id", request.event_id)
    _require_identifier("ticket_id", request.ticket_id)
    if (
        not isinstance(request.participant_count, int)
        or isinstance(request.participant_count, bool)
        or request.participant_count < 1
    ):
        raise ValueError("participant_count must be a positive integer")
    if not isinstance(request.idempotency_key, str) or not 16 <= len(request.idempotency_key) <= 128:
        raise ValueError("idempotency_key must contain 16 to 128 characters")
    if not isinstance(request.now_epoch, int) or isinstance(request.now_epoch, bool):
        raise ValueError("now_epoch must be an integer")
    if not isinstance(request.hold_expires_at_epoch, int) or isinstance(request.hold_expires_at_epoch, bool):
        raise ValueError("hold_expires_at_epoch must be an integer")
    if request.hold_expires_at_epoch <= request.now_epoch:
        raise ValueError("hold_expires_at_epoch must be in the future")

    return RegistrationReservation(
        event_id=request.event_id,
        ticket_id=request.ticket_id,
        participant_count=request.participant_count,
        inventory_after_reservation=request.inventory.reserve(request.participant_count),
        pricing=calculate_order_pricing(request.pricing),
        idempotency_key=request.idempotency_key,
        hold_expires_at_epoch=request.hold_expires_at_epoch,
    )


def _require_identifier(name: str, value: str) -> None:
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{name} must be a non-empty string")
