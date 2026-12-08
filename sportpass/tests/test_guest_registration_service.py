from __future__ import annotations

from dataclasses import replace

import pytest

from backend.domain.errors import RegistrationUnavailable
from backend.persistence.guest_registration_service import (
    claim_guest_registration,
    derive_guest_credentials,
    get_guest_records,
    guest_owner_id,
)
from backend.persistence.keys import issued_ticket_key, order_meta_key, registration_lookup_key, registration_meta_key
from backend.persistence.registration_transaction import build_registration_transaction
from backend.persistence.ticket_service import get_guest_ticket_access

from .test_registration_transaction import _transaction_input


def _s(value: str) -> dict[str, str]:
    return {"S": value}


def _n(value: int) -> dict[str, str]:
    return {"N": str(value)}


class FakeDynamo:
    def __init__(self, items: dict[tuple[str, str], dict[str, object]]) -> None:
        self.items = items
        self.transactions: list[tuple[dict[str, object], ...]] = []

    def get_item(self, *, Key, **kwargs):
        key = (Key["PK"]["S"], Key["SK"]["S"])
        item = self.items.get(key)
        return {"Item": item} if item is not None else {}

    def transact_write_items(self, *, TransactItems, **kwargs):
        self.transactions.append(tuple(TransactItems))
        lookup = self.items[("UNIQUE#REGISTRATION#registration-1", "OWNER")]
        registration = self.items[("ORG#org-1#REG#registration-1", "META")]
        if lookup["ownerType"] != _s("guest"):
            raise RuntimeError("transaction condition failed")
        lookup["participantId"] = _s("user-1")
        lookup["ownerType"] = _s("account")
        registration["participantId"] = _s("user-1")
        registration["ownerType"] = _s("account")
        registration["G1PK"] = _s("USER#user-1")
        registration["G1SK"] = _s("REG#0000001700000000#registration-1")
        lookup.pop("claimCodeHash", None)
        lookup.pop("claimCodeExpiresAtEpoch", None)


class FakeS3:
    def __init__(self):
        self.calls = []

    def generate_presigned_url(self, **kwargs):
        self.calls.append(kwargs)
        return "https://signed.example/guest-ticket"


def _guest_records() -> tuple[FakeDynamo, str]:
    credentials = derive_guest_credentials(
        secret=b"test-guest-key",
        registration_id="registration-1",
        idempotency_key="guest-checkout-123456",
        now_epoch=1_700_000_000,
    )
    records = {
        tuple(registration_lookup_key("registration-1").values()): {
            "registrationId": _s("registration-1"),
            "participantId": _s(guest_owner_id("guest-checkout-123456")),
            "ownerType": _s("guest"),
            "orgId": _s("org-1"),
            "orderId": _s("order-1"),
            "confirmationTokenHash": _s(credentials.confirmation_token_hash),
            "confirmationTokenExpiresAtEpoch": _n(credentials.expires_at_epoch),
            "claimCodeHash": _s(credentials.claim_code_hash),
            "claimCodeExpiresAtEpoch": _n(credentials.expires_at_epoch),
        },
        tuple(registration_meta_key("org-1", "registration-1").values()): {
            "ownerType": _s("guest"),
            "participantId": _s(guest_owner_id("guest-checkout-123456")),
            "status": _s("confirmed"),
            "createdAtEpoch": _n(1_700_000_000),
            "eventId": _s("event-1"),
        },
        tuple(order_meta_key("org-1", "order-1").values()): {"orderId": _s("order-1")},
        tuple(issued_ticket_key("org-1", "registration-1").values()): {
            "ticketId": _s("ticket-1"),
            "status": _s("ready"),
            "version": _n(1),
            "objectKey": _s("tickets/org-1/registration-1/ticket-v1.pdf"),
            "qrObjectKey": _s("tickets/org-1/registration-1/ticket-v1.png"),
            "issuedAtEpoch": _n(1_700_000_000),
        },
    }
    return FakeDynamo(records), credentials.confirmation_token


def test_guest_registration_has_no_account_index_and_only_hashes() -> None:
    values = _transaction_input()
    credentials = derive_guest_credentials(
        secret=b"test-guest-key",
        registration_id="registration-1",
        idempotency_key="guest-checkout-123456",
        now_epoch=values.now_epoch,
    )
    transaction = build_registration_transaction(replace(
        values,
        caller_id=guest_owner_id("guest-checkout-123456"),
        owner_type="guest",
        confirmation_token_hash=credentials.confirmation_token_hash,
        confirmation_token_expires_at_epoch=credentials.expires_at_epoch,
        claim_code_hash=credentials.claim_code_hash,
        claim_code_expires_at_epoch=credentials.expires_at_epoch,
    ))
    registration = next(
        action["Put"]["Item"]
        for action in transaction.transact_items
        if "Put" in action and action["Put"]["Item"].get("entityType") == _s("REGISTRATION")
    )
    assert registration["ownerType"] == _s("guest")
    assert "G1PK" not in registration and "G1SK" not in registration
    assert "confirmationTokenHash" not in registration
    lookup = next(
        action["Put"]["Item"]
        for action in transaction.transact_items
        if "Put" in action and action["Put"]["Item"].get("entityType") == _s("REGISTRATION_LOOKUP")
    )
    assert lookup["confirmationTokenHash"] == _s(credentials.confirmation_token_hash)
    assert lookup["claimCodeHash"] == _s(credentials.claim_code_hash)
    assert credentials.confirmation_token not in str(registration)
    assert credentials.claim_code not in str(registration)


def test_guest_confirmation_rejects_mismatch_and_expiry() -> None:
    client, token = _guest_records()
    with pytest.raises(RegistrationUnavailable):
        get_guest_records(client, core_table_name="core", registration_id="registration-1", confirmation_token="wrong-token", now_epoch=1_700_000_001)
    with pytest.raises(RegistrationUnavailable):
        get_guest_records(client, core_table_name="core", registration_id="registration-1", confirmation_token=token, now_epoch=1_700_000_000 + 7 * 24 * 60 * 60)


def test_guest_ticket_access_uses_confirmation_credential() -> None:
    client, token = _guest_records()
    s3 = FakeS3()
    result = get_guest_ticket_access(
        client,
        s3,
        core_table_name="core",
        ticket_bucket="tickets",
        registration_id="registration-1",
        confirmation_token=token,
        ticket_signing_secret="s" * 32,
        url_expiration_seconds=300,
        now_epoch=1_700_000_001,
    )
    assert result["downloadUrl"] == "https://signed.example/guest-ticket"
    assert result["qrDataUrl"].startswith("data:image/png;base64,")
    assert result["qrUrl"] == result["qrDataUrl"]
    assert len(s3.calls) == 1
    with pytest.raises(RegistrationUnavailable):
        get_guest_ticket_access(
            client,
            FakeS3(),
            core_table_name="core",
            ticket_bucket="tickets",
            registration_id="registration-1",
            confirmation_token="wrong-token",
            ticket_signing_secret="s" * 32,
            now_epoch=1_700_000_001,
        )


def test_guest_claim_is_one_time_and_cross_user_safe() -> None:
    client, _token = _guest_records()
    credentials = derive_guest_credentials(
        secret=b"test-guest-key",
        registration_id="registration-1",
        idempotency_key="guest-checkout-123456",
        now_epoch=1_700_000_000,
    )
    assert claim_guest_registration(
        client,
        core_table_name="core",
        registration_id="registration-1",
        participant_id="user-1",
        claim_code=credentials.claim_code,
        now_epoch=1_700_000_001,
    )["status"] == "claimed"
    assert claim_guest_registration(
        client,
        core_table_name="core",
        registration_id="registration-1",
        participant_id="user-1",
        claim_code="not-needed-after-own-claim",
        now_epoch=1_700_000_002,
    )["status"] == "claimed"
    with pytest.raises(RegistrationUnavailable):
        claim_guest_registration(
            client,
            core_table_name="core",
            registration_id="registration-1",
            participant_id="user-2",
            claim_code=credentials.claim_code,
            now_epoch=1_700_000_003,
        )
