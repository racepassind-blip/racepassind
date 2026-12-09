from __future__ import annotations

import base64

import pytest

from backend.domain.errors import RegistrationUnavailable
from backend.persistence.keys import issued_ticket_key, order_meta_key, registration_lookup_key, registration_meta_key
from backend.persistence.ticket_service import get_public_ticket_access, get_ticket_access, ticket_access_expires_at, ticket_access_token_hash


def _s(value: str) -> dict[str, str]:
    return {"S": value}


def _n(value: int) -> dict[str, str]:
    return {"N": str(value)}


class FakeDynamo:
    def __init__(self, items):
        self.items = items

    def get_item(self, *, Key, **kwargs):
        key = (Key["PK"]["S"], Key["SK"]["S"])
        item = self.items.get(key)
        return {"Item": item} if item is not None else {}


class FakeS3:
    def __init__(self):
        self.calls = []

    def generate_presigned_url(self, **kwargs):
        self.calls.append(kwargs)
        return "https://signed.example/ticket"


def test_ticket_access_is_owner_scoped_and_returns_short_lived_url():
    org_id = "org-1"
    registration_id = "registration-1"
    order_id = "order-1"
    records = {
        tuple(registration_lookup_key(registration_id).values()): {"participantId": _s("user-1"), "orgId": _s(org_id), "orderId": _s(order_id)},
        tuple(registration_meta_key(org_id, registration_id).values()): {"status": _s("confirmed")},
        tuple(order_meta_key(org_id, order_id).values()): {"orderId": _s(order_id)},
        tuple(issued_ticket_key(org_id, registration_id).values()): {"ticketId": _s("ticket-registration-1"), "status": _s("ready"), "version": _n(1), "objectKey": _s("tickets/org-1/registration-1/ticket-v1.pdf"), "issuedAtEpoch": _n(1_700_000_000)},
    }
    s3 = FakeS3()

    result = get_ticket_access(FakeDynamo(records), s3, core_table_name="core", ticket_bucket="tickets", caller_id="user-1", registration_id=registration_id, ticket_signing_secret="s" * 32)

    assert result["downloadUrl"] == "https://signed.example/ticket"
    assert result["qrDataUrl"].startswith("data:image/png;base64,")
    assert base64.b64decode(result["qrDataUrl"].split(",", 1)[1]).startswith(b"\x89PNG")
    assert result["qrUrl"] == result["qrDataUrl"]
    assert len(s3.calls) == 1
    assert s3.calls[0]["ExpiresIn"] == 300

    with pytest.raises(RegistrationUnavailable):
        get_ticket_access(FakeDynamo(records), s3, core_table_name="core", ticket_bucket="tickets", caller_id="user-2", registration_id=registration_id, ticket_signing_secret="s" * 32)


def test_public_ticket_access_uses_expiring_hashed_email_token():
    org_id = "org-1"
    registration_id = "registration-1"
    access_token = "email-ticket-access-token"
    records = {
        tuple(registration_lookup_key(registration_id).values()): {"participantId": _s("GUEST:owner"), "ownerType": _s("guest"), "orgId": _s(org_id), "orderId": _s("order-1")},
        tuple(registration_meta_key(org_id, registration_id).values()): {"status": _s("confirmed")},
        tuple(order_meta_key(org_id, "order-1").values()): {"orderId": _s("order-1")},
        tuple(issued_ticket_key(org_id, registration_id).values()): {
            "ticketId": _s("ticket-registration-1"),
            "version": _n(1),
            "status": _s("ready"),
            "objectKey": _s("tickets/org-1/registration-1/ticket-v1.pdf"),
            "issuedAtEpoch": _n(1_700_000_000),
            "ticketAccessTokenHash": _s(ticket_access_token_hash(access_token)),
            "ticketAccessTokenExpiresAtEpoch": _n(ticket_access_expires_at(1_700_000_000)),
        },
    }

    result = get_public_ticket_access(
        FakeDynamo(records),
        FakeS3(),
        core_table_name="core",
        ticket_bucket="tickets",
        registration_id=registration_id,
        access_token=access_token,
        ticket_signing_secret="s" * 32,
        now_epoch=1_700_000_001,
    )

    assert result["downloadUrl"] == "https://signed.example/ticket"
    assert result["qrDataUrl"].startswith("data:image/png;base64,")
    with pytest.raises(RegistrationUnavailable):
        get_public_ticket_access(
            FakeDynamo(records),
            FakeS3(),
            core_table_name="core",
            ticket_bucket="tickets",
            registration_id=registration_id,
            access_token="wrong-token",
            ticket_signing_secret="s" * 32,
            now_epoch=1_700_000_001,
        )
