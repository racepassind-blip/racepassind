from __future__ import annotations

import pytest

from backend.domain.errors import IdempotencyConflict
from backend.persistence.keys import (
    event_inventory_key,
    event_lookup_key,
    event_meta_key,
    ticket_inventory_key,
    ticket_meta_key,
)
from backend.persistence.registration_service import (
    ParticipantSnapshot,
    canonical_payload_digest,
    create_registration,
)


class FakeDynamoClient:
    def __init__(self, items: dict[tuple[str, str], dict[str, object]]) -> None:
        self.items = items
        self.transactions: list[tuple[dict[str, object], ...]] = []

    def get_item(self, **kwargs: object) -> dict[str, object]:
        key = kwargs["Key"]
        assert isinstance(key, dict)
        logical_key = (key["PK"]["S"], key["SK"]["S"])
        return {"Item": self.items[logical_key]} if logical_key in self.items else {}

    def transact_write_items(self, **kwargs: object) -> dict[str, object]:
        actions = kwargs["TransactItems"]
        assert isinstance(actions, tuple)
        self.transactions.append(actions)
        command_item = actions[7]["Put"]["Item"]
        self.items[(command_item["PK"]["S"], command_item["SK"]["S"])] = command_item
        return {}


def _client() -> FakeDynamoClient:
    return FakeDynamoClient(
        {
            ("UNIQUE#EVENT#event-1", "OWNER"): {"orgId": {"S": "org-1"}},
            ("ORG#org-1#EVENT#event-1", "META"): {
                "name": {"S": "Asha 5K"},
                "status": {"S": "published"},
                "registrationOpen": {"BOOL": True},
                "registrationStartEpoch": {"N": "1699990000"},
                "registrationEndEpoch": {"N": "1700010000"},
                "version": {"N": "4"},
                "sportpassFeePaise": {"N": "2000"},
                "feeBearer": {"S": "participant"},
                "pricingPolicyId": {"S": "standard"},
                "pricingPolicyVersion": {"N": "3"},
                "holdDurationSeconds": {"N": "900"},
            },
            ("ORG#org-1#EVENT#event-1", "TICKET#ticket-1"): {
                "status": {"S": "active"},
                "unitPricePaise": {"N": "50000"},
                "currency": {"S": "INR"},
                "version": {"N": "2"},
            },
            ("ORG#org-1#EVENT#event-1", "INVENTORY#EVENT"): {
                "capacity": {"N": "500"},
                "held": {"N": "0"},
                "confirmed": {"N": "0"},
                "version": {"N": "1"},
            },
            ("ORG#org-1#EVENT#event-1", "INVENTORY#TICKET#ticket-1"): {
                "capacity": {"N": "100"},
                "held": {"N": "0"},
                "confirmed": {"N": "0"},
                "version": {"N": "1"},
            },
        }
    )


def test_service_reads_canonical_price_and_submits_one_transaction() -> None:
    client = _client()
    participant = ParticipantSnapshot(
        full_name="Asha Rao",
        email="asha@example.com",
        consent_version="v1",
    )
    digest = canonical_payload_digest(
        event_id="event-1", ticket_id="ticket-1", participant=participant
    )

    result = create_registration(
        client,
        core_table_name="sportpass-dev-core",
        event_id="event-1",
        ticket_id="ticket-1",
        caller_id="user-1",
        idempotency_key="checkout-key-123456",
        payload_digest=digest,
        participant=participant,
        now_epoch=1_700_000_000,
    )

    assert result.participant_payable_paise == 52_000
    assert result.currency == "INR"
    assert len(client.transactions) == 1
    assert all(
        action[next(iter(action))].get("TableName") == "sportpass-dev-core"
        for action in client.transactions[0]
        if "TableName" in action[next(iter(action))]
    )


def test_same_idempotency_key_returns_saved_result_without_second_transaction() -> None:
    client = _client()
    participant = ParticipantSnapshot(
        full_name="Asha Rao", email="asha@example.com", consent_version="v1"
    )
    kwargs = {
        "core_table_name": "sportpass-dev-core",
        "event_id": "event-1",
        "ticket_id": "ticket-1",
        "caller_id": "user-1",
        "idempotency_key": "checkout-key-123456",
        "payload_digest": canonical_payload_digest(
            event_id="event-1", ticket_id="ticket-1", participant=participant
        ),
        "participant": participant,
        "now_epoch": 1_700_000_000,
    }

    first = create_registration(client, **kwargs)
    second = create_registration(client, **kwargs)

    assert second == type(first)(
        registration_id=first.registration_id,
        order_id=first.order_id,
        participant_payable_paise=52_000,
        currency="INR",
        registration_reference=first.registration_reference,
        reused_idempotent_result=True,
    )
    assert len(client.transactions) == 1


def test_same_idempotency_key_with_changed_payload_is_rejected() -> None:
    client = _client()
    first_participant = ParticipantSnapshot(
        full_name="Asha Rao", email="asha@example.com", consent_version="v1"
    )
    second_participant = ParticipantSnapshot(
        full_name="Ravi Rao", email="ravi@example.com", consent_version="v1"
    )
    common = {
        "core_table_name": "sportpass-dev-core",
        "event_id": "event-1",
        "ticket_id": "ticket-1",
        "caller_id": "user-1",
        "idempotency_key": "checkout-key-123456",
        "now_epoch": 1_700_000_000,
    }
    create_registration(
        client,
        **common,
        payload_digest=canonical_payload_digest(
            event_id="event-1", ticket_id="ticket-1", participant=first_participant
        ),
        participant=first_participant,
    )

    with pytest.raises(IdempotencyConflict):
        create_registration(
            client,
            **common,
            payload_digest=canonical_payload_digest(
                event_id="event-1", ticket_id="ticket-1", participant=second_participant
            ),
            participant=second_participant,
        )


@pytest.mark.parametrize("failed_index,retry", [(-1, True), (2, False), (7, False)])
def test_only_reference_collision_retries_transaction(failed_index, retry):
    from botocore.exceptions import ClientError

    client = _client()
    attempts = []
    original = client.transact_write_items

    def transact(**kwargs):
        attempts.append(kwargs["TransactItems"])
        if len(attempts) == 1:
            reasons = [{"Code": "None"} for _ in kwargs["TransactItems"]]
            reasons[failed_index] = {"Code": "ConditionalCheckFailed"}
            raise ClientError({"Error": {"Code": "TransactionCanceledException"}, "CancellationReasons": reasons}, "TransactWriteItems")
        return original(**kwargs)

    client.transact_write_items = transact
    args = dict(core_table_name="core", event_id="event-1", ticket_id="ticket-1", caller_id="user-1", idempotency_key="collision-checkout-123456", payload_digest="digest", participant=ParticipantSnapshot(full_name="Asha", email="asha@example.com", consent_version="v1"), now_epoch=1_700_000_000)
    if retry:
        result = create_registration(client, **args)
        assert len(attempts) == 2
        assert attempts[0][-1]["Put"]["Item"]["registrationReference"] != attempts[1][-1]["Put"]["Item"]["registrationReference"]
        assert result.registration_reference == attempts[1][-1]["Put"]["Item"]["registrationReference"]["S"]
        assert len(client.transactions) == 1
    else:
        with pytest.raises(ClientError):
            create_registration(client, **args)
        assert len(attempts) == 1
        assert client.transactions == []
