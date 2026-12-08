"""Explicit, resumable reference migration; dry-run unless --apply is supplied.

Run from sportpass/: python -m backend.persistence.reference_backfill --table
<CoreTable> --registration-id <canonical-id> [--registration-id ...] [--apply].
No scans, email sends, ticket reissues, inventory or financial changes.
"""

from __future__ import annotations

import argparse
import json
from typing import Any

from backend.reference_ids import registration_reference
from .keys import order_meta_key, registration_lookup_key, registration_meta_key, registration_reference_key


def backfill_registration_reference(client: Any, *, table: str, registration_id: str, apply: bool = False) -> dict[str, Any]:
    def get(key: dict[str, str]) -> dict[str, Any]:
        return client.get_item(TableName=table, Key=_typed(key), ConsistentRead=True).get("Item") or {}

    lookup_key = registration_lookup_key(registration_id)
    lookup = get(lookup_key)
    if not lookup or lookup.get("registrationId") != {"S": registration_id}:
        raise ValueError("canonical registration lookup is missing")
    org_id = lookup["orgId"]["S"]
    order_id = lookup["orderId"]["S"]
    reference = lookup.get("registrationReference", {}).get("S") or registration_reference(registration_id)
    alias_key = registration_reference_key(reference)
    alias = get(alias_key)
    if alias and alias.get("registrationId") != {"S": registration_id}:
        raise ValueError("reference already belongs to another registration")
    targets = [lookup_key, registration_meta_key(org_id, registration_id), order_meta_key(org_id, order_id)]
    for key in targets:
        item = get(key)
        if not item or item.get("registrationId") != {"S": registration_id}:
            raise ValueError("registration records are missing or inconsistent")
        if item.get("registrationReference", {"S": reference}) != {"S": reference}:
            raise ValueError("registration already has a different saved reference")
    if apply:
        client.transact_write_items(TransactItems=[
            {"Put": {
                "TableName": table,
                "Item": {**_typed(alias_key), "entityType": {"S": "REGISTRATION_REFERENCE_LOOKUP"}, "schemaVersion": {"N": "1"}, "registrationId": {"S": registration_id}, "registrationReference": {"S": reference}, "orgId": {"S": org_id}, "orderId": {"S": order_id}},
                "ConditionExpression": "attribute_not_exists(PK) OR registrationId = :id",
                "ExpressionAttributeValues": {":id": {"S": registration_id}},
            }},
            *[{"Update": {
                "TableName": table, "Key": _typed(key),
                "UpdateExpression": "SET registrationReference = :reference",
                "ConditionExpression": "registrationId = :id AND (attribute_not_exists(registrationReference) OR registrationReference = :reference)",
                "ExpressionAttributeValues": {":id": {"S": registration_id}, ":reference": {"S": reference}},
            }} for key in targets],
        ])
    return {"registrationId": registration_id, "registrationReference": reference, "applied": apply}


def _typed(key: dict[str, str]) -> dict[str, dict[str, str]]:
    return {name: {"S": value} for name, value in key.items()}


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--table", required=True)
    parser.add_argument("--registration-id", action="append", required=True)
    parser.add_argument("--apply", action="store_true")
    args = parser.parse_args()
    import boto3

    client = boto3.client("dynamodb")
    for registration_id in dict.fromkeys(args.registration_id):
        print(json.dumps(backfill_registration_reference(client, table=args.table, registration_id=registration_id, apply=args.apply)))


if __name__ == "__main__":
    main()
