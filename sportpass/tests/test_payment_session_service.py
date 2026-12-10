from __future__ import annotations

import pytest

from backend.domain.errors import RegistrationUnavailable
from backend.persistence.payment_session_service import recover_stale_payment_session, queue_payment_reconciliation, queue_payment_session_retry


def _s(value: str) -> dict[str, str]:
    return {"S": value}


def _n(value: int) -> dict[str, str]:
    return {"N": str(value)}


def _key(pk: str, sk: str) -> tuple[tuple[str, str], ...]:
    return (("PK", pk), ("SK", sk))


class FakeDynamo:
    def __init__(self, items: dict[tuple[tuple[str, str], ...], dict[str, dict[str, str]]]) -> None:
        self.items = items
        self.transactions: list[list[dict[str, object]]] = []

    def get_item(self, **kwargs):
        key = kwargs["Key"]
        logical = _key(key["PK"]["S"], key["SK"]["S"])
        return {"Item": self.items[logical]} if logical in self.items else {}

    def transact_write_items(self, **kwargs):
        self.transactions.append(kwargs["TransactItems"])


def _client(*, owner: str = "user-1", **order_values: dict[str, dict[str, str]]) -> FakeDynamo:
    items = {
        _key("UNIQUE#REGISTRATION#registration-1", "OWNER"): {
            "participantId": _s(owner), "ownerType": _s("account"), "orgId": _s("org-1"), "orderId": _s("order-1"),
        },
        _key("ORG#org-1#REG#registration-1", "META"): {"eventId": _s("event-1"), "ticketId": _s("ticket-1")},
        _key("ORG#org-1#ORDER#order-1", "META"): {
            "orgId": _s("org-1"), "eventId": _s("event-1"), "ticketId": _s("ticket-1"),
            "status": _s("awaiting_payment"), "paymentStatus": _s("pending"),
            "participantPayablePaise": _n(2000), "currency": _s("INR"), "version": _n(3), **order_values,
        },
    }
    return FakeDynamo(items)


def test_retry_reconstructs_a_pending_core_job_without_client_amounts() -> None:
    client = _client()

    result = queue_payment_session_retry(
        client,
        core_table_name="core",
        registration_id="registration-1",
        owner_type="account",
        owner_id="user-1",
        now_epoch=1_700_000_000,
    )

    assert result["retryQueued"] is True
    assert result["retryAfterSeconds"] == 15
    assert len(client.transactions) == 1
    guard, update, outbox = client.transactions[0]
    assert guard["ConditionCheck"]["ConditionExpression"] == "attribute_not_exists(PK)"
    assert update["Update"]["ExpressionAttributeValues"][":retryCount"] == {"N": "1"}
    assert outbox["Put"]["Item"]["jobType"] == {"S": "CREATE_PAYMENT_SESSION"}
    assert outbox["Put"]["Item"]["aggregateId"] == {"S": "order-1"}


def test_reconciliation_queues_provider_lookup_for_existing_payment_only() -> None:
    client = _client(paymentId=_s("payment-1"), providerOrderId=_s("sp-payment-1"))

    result = queue_payment_reconciliation(
        client,
        core_table_name="core",
        registration_id="registration-1",
        owner_type="account",
        owner_id="user-1",
        now_epoch=1_700_000_000,
    )

    assert result["reconcileQueued"] is True
    assert result["reconcileAfterSeconds"] == 10
    guard, update, outbox = client.transactions[0]
    assert guard["ConditionCheck"]["Key"]["PK"] == {"S": "EVENT_DELETE#event-1"}
    assert update["Update"]["ExpressionAttributeValues"][":paymentId"] == {"S": "payment-1"}
    assert outbox["Put"]["Item"]["jobType"] == {"S": "RECONCILE_PAYMENT_STATUS"}
    assert outbox["Put"]["Item"]["providerOrderId"] == {"S": "sp-payment-1"}


def test_reconciliation_respects_cooldown_and_does_not_create_another_payment() -> None:
    client = _client(
        paymentId=_s("payment-1"),
        providerOrderId=_s("sp-payment-1"),
        paymentReconciliationAtEpoch=_n(1_700_000_000),
    )
    result = queue_payment_reconciliation(
        client,
        core_table_name="core",
        registration_id="registration-1",
        owner_type="account",
        owner_id="user-1",
        now_epoch=1_700_000_005,
    )
    assert result["reconcileState"] == "cooldown"
    assert client.transactions == []


def test_retry_requires_the_registered_owner() -> None:
    client = _client(owner="another-user")

    with pytest.raises(RegistrationUnavailable):
        queue_payment_session_retry(
            client,
            core_table_name="core",
            registration_id="registration-1",
            owner_type="account",
            owner_id="user-1",
            now_epoch=1_700_000_000,
        )


def test_retry_enforces_cooldown_and_window_limit() -> None:
    cooldown = _client(paymentSessionRetryAtEpoch=_n(1_700_000_000))
    result = queue_payment_session_retry(
        cooldown,
        core_table_name="core",
        registration_id="registration-1",
        owner_type="account",
        owner_id="user-1",
        now_epoch=1_700_000_010,
    )
    assert result["retryState"] == "cooldown"
    assert cooldown.transactions == []

    limited = _client(
        paymentSessionRetryAtEpoch=_n(1_699_999_900),
        paymentSessionRetryWindowStartEpoch=_n(1_699_999_500),
        paymentSessionRetryCount=_n(5),
    )
    result = queue_payment_session_retry(
        limited,
        core_table_name="core",
        registration_id="registration-1",
        owner_type="account",
        owner_id="user-1",
        now_epoch=1_700_000_000,
    )
    assert result["retryState"] == "limited"
    assert limited.transactions == []


def test_stale_outbox_job_is_recovered_server_side() -> None:
    client = _client()
    result = recover_stale_payment_session(
        client,
        core_table_name="core",
        job={
            "jobType": _s("CREATE_PAYMENT_SESSION"),
            "status": _s("dispatched"),
            "createdAtEpoch": _n(1_700_000_000),
            "registrationId": _s("registration-1"),
        },
        now_epoch=1_700_000_031,
    )

    assert result["retryQueued"] is True
    assert result["registrationId"] == "registration-1"
    assert len(client.transactions) == 1


def test_fresh_or_unrelated_outbox_job_is_not_requeued() -> None:
    client = _client()
    fresh = recover_stale_payment_session(
        client,
        core_table_name="core",
        job={
            "jobType": _s("CREATE_PAYMENT_SESSION"),
            "status": _s("pending"),
            "createdAtEpoch": _n(1_700_000_010),
            "registrationId": _s("registration-1"),
        },
        now_epoch=1_700_000_031,
    )
    ignored = recover_stale_payment_session(
        client,
        core_table_name="core",
        job={"jobType": _s("REQUEST_REFUND"), "status": _s("pending")},
        now_epoch=1_700_000_031,
    )

    assert fresh["retryState"] == "fresh"
    assert ignored["retryState"] == "ignored"
    assert client.transactions == []
