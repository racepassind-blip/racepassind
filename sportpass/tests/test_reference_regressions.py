"""Cross-flow checks for display references versus canonical storage identity."""

import json
from dataclasses import replace
from types import SimpleNamespace

import pytest

from backend.api import event as event_api, privacy as privacy_api
from backend.domain.errors import RegistrationUnavailable
from backend.persistence.reference_backfill import backfill_registration_reference
from backend.persistence.registration_status_service import get_registration_status
from backend.persistence.registration_transaction import build_registration_transaction
from backend.persistence.guest_registration_service import claim_guest_registration, derive_guest_credentials
from backend.reference_ids import registration_reference, resolve_registration_lookup
from .test_guest_registration_service import _guest_records
from .test_registration_transaction import _transaction_input


class Records:
    def __init__(self, items):
        self.items = items
        self.transactions = []

    def get_item(self, *, Key, **kwargs):
        return {"Item": self.items.get((Key["PK"]["S"], Key["SK"]["S"]))}

    def transact_write_items(self, *, TransactItems, **kwargs):
        self.transactions.append(TransactItems)

    def query(self, **kwargs):
        return {"Items": []}


def new_registration_records():
    actions = build_registration_transaction(_transaction_input()).transact_items
    items = [action["Put"]["Item"] for action in actions if "Put" in action]
    return Records({(item["PK"]["S"], item["SK"]["S"]): item for item in items})


def test_created_reference_resolves_and_does_not_grant_another_user_access():
    client = new_registration_records()
    reference = registration_reference("registration-1")
    result = get_registration_status(client, core_table_name="core", caller_id="user-1", registration_id=reference.lower())
    assert result["registrationId"] == "registration-1"
    assert result["registrationReference"] == reference
    with pytest.raises(RegistrationUnavailable):
        get_registration_status(client, core_table_name="core", caller_id="other-user", registration_id=reference)


def test_guest_claim_alias_updates_canonical_keys_and_has_reference_for_gsi_lag():
    client, _ = _guest_records()
    reference = registration_reference("registration-1")
    client.items[(f"UNIQUE#REGISTRATION_REFERENCE#{reference}", "OWNER")] = {"registrationId": {"S": "registration-1"}}
    client.items[("UNIQUE#REGISTRATION#registration-1", "OWNER")]["registrationReference"] = {"S": reference}
    code = derive_guest_credentials(secret=b"test-guest-key", registration_id="registration-1", idempotency_key="guest-checkout-123456", now_epoch=1_700_000_000).claim_code
    with pytest.raises(RegistrationUnavailable):
        claim_guest_registration(client, core_table_name="core", registration_id=reference, participant_id="user-1", claim_code="wrong-code", now_epoch=1_700_000_001)
    assert client.transactions == []
    result = claim_guest_registration(client, core_table_name="core", registration_id=reference.lower(), participant_id="user-1", claim_code=code, now_epoch=1_700_000_001)
    assert result["registrationReference"] == reference
    assert result["id"] == "registration-1"
    assert client.transactions[0][0]["Update"]["Key"]["PK"]["S"] == "UNIQUE#REGISTRATION#registration-1"


def test_guest_erasure_with_compact_reference_targets_canonical_records(monkeypatch):
    guest, token = _guest_records()
    client = Records(guest.items)
    reference = registration_reference("registration-1")
    client.items[(f"UNIQUE#REGISTRATION_REFERENCE#{reference}", "OWNER")] = {"registrationId": {"S": "registration-1"}}
    client.items[("UNIQUE#REGISTRATION#registration-1", "OWNER")]["registrationReference"] = {"S": reference}
    client.items[("ORG#org-1#REG#registration-1", "PERSON#PRIMARY")] = {"email": {"S": "asha@example.com"}}
    monkeypatch.setenv("CORE_TABLE_NAME", "core")
    monkeypatch.setattr("boto3.client", lambda *_args, **_kwargs: client)
    monkeypatch.setattr("time.time", lambda: 1_700_000_001)
    response = privacy_api.handler({
        "routeKey": "POST /privacy/guest/erase",
        "body": json.dumps({"registration_reference": reference, "confirmation_token": token, "email": "asha@example.com", "confirmation": "DELETE", "acknowledge": True}),
    }, SimpleNamespace(aws_request_id="test"))
    assert response["statusCode"] == 200
    keys = [action["Update"]["Key"] for action in client.transactions[0]]
    assert keys[0]["PK"]["S"] == "UNIQUE#REGISTRATION#registration-1"
    assert keys[1]["PK"]["S"] == keys[2]["PK"]["S"] == "ORG#org-1#REG#registration-1"


def test_backfill_is_dry_run_by_default_and_guards_each_write():
    client = new_registration_records()
    reference = registration_reference("registration-1")
    del client.items[(f"UNIQUE#REGISTRATION_REFERENCE#{reference}", "OWNER")]
    for item in client.items.values():
        item.pop("registrationReference", None)
    plan = backfill_registration_reference(client, table="core", registration_id="registration-1")
    assert plan == {"registrationId": "registration-1", "registrationReference": reference, "applied": False}
    assert client.transactions == []
    backfill_registration_reference(client, table="core", registration_id="registration-1", apply=True)
    assert len(client.transactions[0]) == 4
    assert all("ConditionExpression" in next(iter(action.values())) for action in client.transactions[0])
    client.items[(f"UNIQUE#REGISTRATION_REFERENCE#{reference}", "OWNER")] = {"registrationId": {"S": "other-registration"}}
    with pytest.raises(ValueError, match="another registration"):
        backfill_registration_reference(client, table="core", registration_id="registration-1", apply=True)
    assert len(client.transactions) == 1


def test_event_projections_keep_reference_but_use_canonical_entry_identity(monkeypatch):
    monkeypatch.setenv("CORE_TABLE_NAME", "core")
    reference = registration_reference("registration-1")
    row = {"registrationId": "registration-1", "registrationReference": reference, "status": "confirmed", "ticketId": "ticket-1", "participant": {"fullName": "Asha"}}
    monkeypatch.setattr(event_api, "list_event_registrations", lambda *_args, **_kwargs: {"registrations": [row]})
    monkeypatch.setattr(event_api, "list_event_checkpoints", lambda *_args, **_kwargs: {"checkpoints": []})
    monkeypatch.setattr(event_api, "_competition_category", lambda *_args: {"name": "Singles"})
    matrix = event_api._checkin_matrix(Records({}), organization_id="org-1", event_id="event-1")["items"][0]
    entry = event_api._competition_entries(Records({}), organization_id="org-1", event_id="event-1", category_id="cat-1", compatibility={})[0]
    race = event_api._race_registration_view(row, {})
    for view in (matrix, entry, race):
        assert view["registrationReference"] == reference
    assert matrix["registrationId"] == entry["registrationId"] == "registration-1"


def test_admin_reconciliation_does_not_replace_canonical_id_with_display_reference(monkeypatch):
    from backend.api import admin

    client = new_registration_records()
    monkeypatch.setattr(admin, "_records", lambda *_args: list(client.items.values()))
    rows = admin._transactions(client, "core", {"search": "registration-1"})["items"]
    assert len(rows) == 1
    entry = admin._ledger_entry(rows[0])
    assert entry["registration_id"] == "registration-1"
    assert entry["registration_reference"] == registration_reference("registration-1")


def test_reference_helper_is_explicitly_packaged_for_lambda():
    from pathlib import Path
    from toolkit.package_audit import _is_packaged, _package_patterns

    root = Path(__file__).resolve().parents[1]
    patterns = _package_patterns((root / "serverless.yml").read_text())
    assert _is_packaged(root, root / "backend/reference_ids.py", patterns)


def test_atomic_transaction_budget_includes_reference_alias():
    from backend.domain.errors import InvalidRegistrationCommand

    values = _transaction_input()
    values = replace(values, participants=(values.participant,) * 90, reservation=replace(values.reservation, participant_count=90))
    assert len(build_registration_transaction(values).transact_items) == 100
    values = replace(values, participants=(values.participant,) * 91, reservation=replace(values.reservation, participant_count=91))
    with pytest.raises(InvalidRegistrationCommand, match="item limit"):
        build_registration_transaction(values)
