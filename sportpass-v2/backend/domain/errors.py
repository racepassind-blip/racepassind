"""Stable domain errors used by API adapters and tests."""


class DomainError(Exception):
    """Base class for expected business-rule failures."""


class InvalidPricing(DomainError):
    """The supplied pricing components cannot form a valid order."""


class InventoryUnavailable(DomainError):
    """The requested inventory cannot be reserved or transitioned."""


class InvalidRegistrationCommand(DomainError):
    """The server-side registration transaction inputs are inconsistent."""


class RegistrationUnavailable(DomainError):
    """The event or ticket cannot accept a new registration."""


class CancellationUnavailable(DomainError):
    """The registration cannot be cancelled under its current state/policy."""


class IdempotencyConflict(DomainError):
    """An idempotency key was reused with a different request digest."""


class OrganizationUnavailable(DomainError):
    """An organization or membership cannot be created or accessed."""


class OrganizationConflict(DomainError):
    """An organization or membership command conflicts with existing state."""


class EventUnavailable(DomainError):
    """An event cannot be read or changed in its current state."""


class EventConflict(DomainError):
    """An event command conflicts with its canonical version or uniqueness rule."""
