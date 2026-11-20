"""Race-safe inventory state transitions.

The DynamoDB repository will apply the same transitions with conditional writes
inside a transaction. Keeping the invariant here makes the rules testable without
AWS and prevents handlers from inventing their own arithmetic.
"""

from dataclasses import dataclass

from .errors import InventoryUnavailable


@dataclass(frozen=True, slots=True)
class InventoryState:
    """Capacity counters for one event or ticket inventory unit."""

    capacity: int | None
    held: int = 0
    confirmed: int = 0

    def __post_init__(self) -> None:
        for field_name in ("held", "confirmed"):
            value = getattr(self, field_name)
            if not isinstance(value, int) or isinstance(value, bool) or value < 0:
                raise ValueError(f"{field_name} must be a non-negative integer")
        if self.capacity is not None:
            if not isinstance(self.capacity, int) or isinstance(self.capacity, bool) or self.capacity < 0:
                raise ValueError("capacity must be null or a non-negative integer")
            if self.held + self.confirmed > self.capacity:
                raise ValueError("held plus confirmed cannot exceed capacity")

    @property
    def available(self) -> int | None:
        """Remaining places; null means explicitly unlimited inventory."""
        if self.capacity is None:
            return None
        return self.capacity - self.held - self.confirmed

    def reserve(self, units: int = 1) -> "InventoryState":
        """Move available units into a temporary hold."""
        _require_units(units)
        if self.available is not None and self.available < units:
            raise InventoryUnavailable("not enough inventory is available")
        return InventoryState(self.capacity, self.held + units, self.confirmed)

    def release_hold(self, units: int = 1) -> "InventoryState":
        """Release a hold exactly once."""
        _require_units(units)
        if self.held < units:
            raise InventoryUnavailable("cannot release more held inventory than exists")
        return InventoryState(self.capacity, self.held - units, self.confirmed)

    def confirm_hold(self, units: int = 1) -> "InventoryState":
        """Move held units to confirmed inventory."""
        _require_units(units)
        if self.held < units:
            raise InventoryUnavailable("cannot confirm more held inventory than exists")
        return InventoryState(self.capacity, self.held - units, self.confirmed + units)

    def cancel_confirmed(self, units: int = 1) -> "InventoryState":
        """Release confirmed units once after cancellation."""
        _require_units(units)
        if self.confirmed < units:
            raise InventoryUnavailable("cannot cancel more confirmed inventory than exists")
        return InventoryState(self.capacity, self.held, self.confirmed - units)


def _require_units(units: int) -> None:
    if not isinstance(units, int) or isinstance(units, bool) or units < 1:
        raise ValueError("units must be a positive integer")
