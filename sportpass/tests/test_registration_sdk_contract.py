"""Validate the complete creation service against AWS request schemas offline."""
import re
import pytest
from backend.persistence.registration_service import create_registration, ParticipantSnapshot
from backend.persistence.guest_registration_service import guest_owner_id
from tests.test_registration_service import _client

@pytest.mark.parametrize("guest", [False, True])
@pytest.mark.parametrize("free", [False, True])
def test_creation_reads_writes_and_replay_match_sdk(guest, free):
    from botocore.session import Session
    from botocore.validate import validate_parameters
    model = Session().get_service_model("dynamodb")
    fake = _client()
    fake.items[("UNIQUE#EVENT#event-1", "OWNER")] = {"organizationId": {"S": "org-1"}}
    if free:
        fake.items[("ORG#org-1#EVENT#event-1", "META")]["sportpassFeePaise"] = {"N": "0"}
        fake.items[("ORG#org-1#EVENT#event-1", "TICKET#ticket-1")]["unitPricePaise"] = {"N": "0"}
    class Client:
        def get_item(self, **kwargs):
            validate_parameters(kwargs, model.operation_model("GetItem").input_shape)
            return fake.get_item(**kwargs)
        def transact_write_items(self, **kwargs):
            validate_parameters(kwargs, model.operation_model("TransactWriteItems").input_shape)
            for action in kwargs["TransactItems"]:
                payload = next(iter(action.values()))
                expression = " ".join(payload.get(k, "") for k in ("ConditionExpression", "UpdateExpression"))
                assert set(re.findall(r":[A-Za-z0-9_]+", expression)) == set(payload.get("ExpressionAttributeValues", {}))
            return fake.transact_write_items(**kwargs)
    key = "sdk-checkout-123456"
    args = dict(core_table_name="core", event_id="event-1", ticket_id="ticket-1",
                caller_id=guest_owner_id(key) if guest else "user-1", idempotency_key=key,
                payload_digest="digest", participant=ParticipantSnapshot(full_name="Test", email="test@example.com", consent_version="v1"),
                now_epoch=1700000000, owner_type="guest" if guest else "account", guest_credential_secret=b"test-secret")
    first = create_registration(Client(), **args)
    replay = create_registration(Client(), **args)
    assert first.registration_id == replay.registration_id
    assert first.confirmation_token == replay.confirmation_token
    assert first.status == ("confirmed" if free else "pending_payment")
    assert len(fake.transactions) == 1
