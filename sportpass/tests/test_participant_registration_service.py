import json

from backend.persistence.participant_registration_service import list_participant_registrations
from backend.persistence.keys import event_meta_key, event_operations_state_key, order_meta_key, registration_meta_key, ticket_meta_key


class FakeDynamo:
    def __init__(self, items):
        self.items = items
        self.query_kwargs = None

    def query(self, **kwargs):
        self.query_kwargs = kwargs
        return {"Items": [self.items["registration"]]}

    def get_item(self, **kwargs):
        key = tuple(sorted((name, value["S"]) for name, value in kwargs["Key"].items()))
        return {"Item": self.items.get(key)} if key in self.items else {}


def test_participant_registration_history_is_owner_scoped_and_enriched():
    registration_id = "reg-1"
    org_id = "org-1"
    event_id = "event-1"
    ticket_id = "ticket-1"
    order_id = "order-1"
    participant_id = "user-1"
    registration = {
        "PK": {"S": f"ORG#{org_id}#REG#{registration_id}"},
        "SK": {"S": "META"},
        "registrationId": {"S": registration_id},
        "orgId": {"S": org_id},
        "eventId": {"S": event_id},
        "ticketId": {"S": ticket_id},
        "orderId": {"S": order_id},
        "participantId": {"S": participant_id},
        "status": {"S": "confirmed"},
        "paymentStatus": {"S": "free"},
        "participantCount": {"N": "1"},
    }
    items = {
        "registration": registration,
        tuple(sorted((registration_meta_key(org_id, registration_id) | {"SK": "PERSON#PRIMARY"}).items())): {
            "fullName": {"S": "Asha Rao"},
            "email": {"S": "asha@example.com"},
            "phone": {"S": "9876543210"},
        },
        tuple(sorted(event_meta_key(org_id, event_id).items())): {
            "name": {"S": "Asha 5K"},
            "startsAtEpoch": {"N": "1893456000"},
        },
        tuple(sorted(ticket_meta_key(org_id, event_id, ticket_id).items())): {
            "name": {"S": "5K Entry"},
            "unitPricePaise": {"N": "0"},
        },
        tuple(sorted(order_meta_key(org_id, order_id).items())): {
            "participantPayablePaise": {"N": "0"},
            "currency": {"S": "INR"},
            "paymentStatus": {"S": "free"},
        },
    }
    client = FakeDynamo(items)

    result = list_participant_registrations(
        client,
        core_table_name="core",
        participant_id=participant_id,
    )

    assert client.query_kwargs["IndexName"] == "OwnerIndex"
    assert client.query_kwargs["ExpressionAttributeValues"][":g1pk"] == {"S": "USER#user-1"}
    assert result[0]["participantName"] == "Asha Rao"
    assert result[0]["event"]["name"] == "Asha 5K"
    assert result[0]["paymentStatus"] == "free"

    items[tuple(sorted(event_meta_key(org_id, event_id).items()))]["operationsStorageVersion"] = {"N": "2"}
    items[tuple(sorted(event_operations_state_key(org_id, event_id, "allocations").items()))] = {
        "version": {"N": "1"},
        "stateJson": {"S": json.dumps({"items": {registration_id: {"allocationNumber": 42, "status": "published"}}})},
    }
    normalized_result = list_participant_registrations(
        client,
        core_table_name="core",
        participant_id=participant_id,
    )
    assert normalized_result[0]["allocationNumber"] == 42
