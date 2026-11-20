"""Stable notification-domain errors."""


class NotificationCommandError(ValueError):
    """The producer supplied an invalid or unauthorized command."""


class NotificationConflict(NotificationCommandError):
    """The idempotency key was reused with a different payload."""


class NotificationUnavailable(RuntimeError):
    """A notification cannot be delivered or safely inspected."""


class ProviderDeliveryError(RuntimeError):
    """A provider call failed with an explicit retry/ambiguity classification."""

    def __init__(self, message: str, *, retryable: bool, ambiguous: bool = False) -> None:
        super().__init__(message)
        self.retryable = retryable
        self.ambiguous = ambiguous
