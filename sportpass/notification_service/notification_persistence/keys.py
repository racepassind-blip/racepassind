"""Bounded, non-PII DynamoDB keys for Notifications."""

from __future__ import annotations

import hashlib


def job_key(job_id: str) -> dict[str, str]:
    return {"PK": f"JOB#{job_id}", "SK": "META"}


def attempt_key(job_id: str, attempt_number: int) -> dict[str, str]:
    return {"PK": f"JOB#{job_id}", "SK": f"ATTEMPT#{attempt_number:06d}"}


def suppression_key(product_id: str, tenant_id: str, recipient_hash: str) -> dict[str, str]:
    scope = hashlib.sha256(f"{product_id}|{tenant_id}|{recipient_hash}".encode("utf-8")).hexdigest()
    return {"PK": f"SUPPRESSION#{scope}", "SK": "META"}


def cancellation_key(job_id: str) -> dict[str, str]:
    return {"PK": f"CANCEL#{job_id}", "SK": "META"}


def quota_key(product_id: str, tenant_id: str, channel: str, window: int) -> dict[str, str]:
    return {"PK": f"QUOTA#{product_id}#{tenant_id}#{channel}#{window}", "SK": "META"}


def outbox_key(job_id: str, event_type: str, attempt_number: int) -> dict[str, str]:
    return {"PK": f"OUTBOX#{job_id}#{attempt_number:06d}", "SK": event_type}
