"""Provider-independent cancellation and refund-policy decisions."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal

from .errors import CancellationUnavailable


@dataclass(frozen=True, slots=True)
class CancellationPolicy:
    enabled: bool
    policy_type: str | None
    cutoff_at_epoch: int | None
    percentage: int | None
    platform_fee_refundable: bool


@dataclass(frozen=True, slots=True)
class CancellationDecision:
    refund_amount_paise: int
    refund_status: Literal["not_due", "requested"]


def decide_cancellation_refund(
    policy: CancellationPolicy,
    *,
    payment_status: str,
    participant_payable_paise: int,
    sportpass_fee_paise: int,
    fee_bearer: str,
    now_epoch: int,
) -> CancellationDecision:
    """Calculate one frozen refund amount from the saved policy snapshot."""

    if payment_status != "captured":
        return CancellationDecision(0, "not_due")
    if not policy.enabled or policy.policy_type in {None, "no_refund"}:
        return CancellationDecision(0, "not_due")
    if policy.cutoff_at_epoch is not None and now_epoch >= policy.cutoff_at_epoch:
        return CancellationDecision(0, "not_due")
    if policy.policy_type == "organizer_approval":
        raise CancellationUnavailable("cancellation refund requires organizer approval")
    if policy.policy_type not in {"full_refund", "partial_refund"}:
        raise CancellationUnavailable("event refund policy is invalid")
    percentage = 100 if policy.policy_type == "full_refund" else policy.percentage
    if percentage is None or not 1 <= percentage <= 100:
        raise CancellationUnavailable("event refund percentage is invalid")
    if (
        not isinstance(participant_payable_paise, int)
        or participant_payable_paise < 0
        or not isinstance(sportpass_fee_paise, int)
        or sportpass_fee_paise < 0
    ):
        raise CancellationUnavailable("saved order amount is invalid")
    if fee_bearer not in {"participant", "organizer"}:
        raise CancellationUnavailable("saved fee bearer is invalid")

    refundable_base = participant_payable_paise
    if fee_bearer == "participant" and not policy.platform_fee_refundable:
        refundable_base -= sportpass_fee_paise
    amount = refundable_base * percentage // 100
    if amount <= 0:
        return CancellationDecision(0, "not_due")
    return CancellationDecision(amount, "requested")
