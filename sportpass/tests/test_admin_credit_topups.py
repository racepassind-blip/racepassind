from __future__ import annotations

from backend.api.admin import _admin_credit_topups


def _s(value: str) -> dict[str, str]:
    return {"S": value}


def _n(value: int) -> dict[str, str]:
    return {"N": str(value)}


class FakeDynamo:
    def __init__(self) -> None:
        self.query_calls: list[dict[str, object]] = []

    def query(self, **kwargs: object) -> dict[str, object]:
        self.query_calls.append(kwargs)
        values = kwargs["ExpressionAttributeValues"]
        assert isinstance(values, dict)
        partition_key = values[":g1pk"]
        assert isinstance(partition_key, dict)
        if partition_key["S"] != "CREDIT#TOPUPS":
            raise AssertionError("unexpected OwnerIndex partition key")
        return {
            "Items": [
                {
                    "topupId": _s("topup-1"),
                    "organizationId": _s("org-1"),
                    "amountPaise": _n(125000),
                    "creditsPaise": _n(125000),
                    "utrReference": _s("UTR-1"),
                    "status": _s("PENDING"),
                    "requestedAtEpoch": _n(1763985600),
                    "G1PK": _s("CREDIT#TOPUPS"),
                    "G1SK": _s("1763985600000#topup-1"),
                }
            ]
        }

    def scan(self, **_: object) -> dict[str, object]:
        return {
            "Items": [
                {
                    "PK": _s("ORG#org-1"),
                    "SK": _s("PROFILE"),
                    "entityType": _s("ORGANIZATION"),
                    "organizationId": _s("org-1"),
                    "name": _s("Sportpass Events"),
                }
            ]
        }


def test_admin_pending_topups_report_formats_dynamodb_rows() -> None:
    client = FakeDynamo()

    report = _admin_credit_topups(client, "sportpass-dev-core", {"status": "PENDING", "page_size": "1"})

    assert report["total"] == 1
    assert report["page"] == 1
    assert report["pageSize"] == 1
    assert report["summary"] == {"total": 1, "pending": 1, "approvedCreditsPaise": 0}
    assert report["items"] == [
        {
            "id": "topup-1",
            "organizationId": "org-1",
            "amountPaise": 125000,
            "creditsPaise": 125000,
            "utrReference": "UTR-1",
            "status": "PENDING",
            "requestedAt": "2025-11-24T12:00:00+00:00",
            "rejectionReason": None,
            "organizationName": "Sportpass Events",
        }
    ]
    assert len(client.query_calls) == 2
