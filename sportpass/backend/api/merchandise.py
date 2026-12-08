"""V1-compatible merchandise storefront and order APIs on CoreTable.

Listings and orders are stored as independent aggregates.  Catalog stock is
updated with a version condition in the same transaction as an order, so two
buyers cannot both reserve the last item.
"""

from __future__ import annotations

import base64
from copy import deepcopy
from datetime import datetime, timezone
from email.parser import BytesParser
from email.policy import default as email_default
from hashlib import sha256
import json
import os
import time
import uuid
from io import BytesIO
from typing import Any
from urllib.parse import urlencode

# Serverless v4 packages these pinned dependencies in a zip for Lambda. The
# helper is absent in local tests, where dependencies are installed normally.
try:
    import unzip_requirements  # type: ignore[import-not-found,unused-ignore]
except ModuleNotFoundError:
    pass

import qrcode

from backend.api.auth import require_organization_membership, require_privileged_admin, resolve_authenticated
from backend.domain.errors import DomainError, EventUnavailable, RegistrationUnavailable
from backend.persistence.keys import organization_profile_key
from backend.persistence.organization_service import list_user_organizations


def handler(event: dict[str, Any], context: Any) -> dict[str, Any]:
    request_id = _request_id(event, context)
    try:
        route = _route(event)
        import boto3

        dynamodb = boto3.client("dynamodb")
        table = _required_environment("CORE_TABLE_NAME")

        if route == "GET /products":
            return _response(200, _public_list(dynamodb, table), request_id)
        if route == "GET /products/{listingId}":
            return _response(200, _public_listing(dynamodb, table, _path(event, "listingId")), request_id)
        if route == "POST /products/{listingId}/quote":
            listing = _required_listing(dynamodb, table, _path(event, "listingId"))
            return _response(200, _quote(listing, _json_body(event).get("lines")), request_id)
        if route == "POST /products/{listingId}/orders":
            return _response(201, _create_order(dynamodb, table, _path(event, "listingId"), _json_body(event)), request_id)
        if route == "POST /product-orders/{orderId}/reference":
            return _response(200, _submit_reference(dynamodb, table, event), request_id)
        if route == "POST /product-orders/{orderId}/cashfree/session":
            return _response(200, _cashfree_session(dynamodb, table, event), request_id)
        if route == "POST /product-orders/{orderId}/cashfree/status":
            # The status endpoint is also the durable retry point for the
            # asynchronous payment-service command. It returns the same order
            # shape as the V1 storefront expects.
            _cashfree_session(dynamodb, table, event)
            return _response(200, _order_view(_required_order(dynamodb, table, _path(event, "orderId"))), request_id)

        if route == "POST /admin/product-listings/{listingId}/payouts":
            require_privileged_admin(event)
            return _response(200, _record_payout(dynamodb, table, _path(event, "listingId"), _json_body(event)), request_id)

        auth = resolve_authenticated(event)
        if route == "GET /organizer/organizations":
            return _response(200, _organizer_organizations(dynamodb, table, auth.subject, is_admin=auth.has_at_least("admin")), request_id)
        if route == "GET /organizer/credits":
            return _response(200, _credit_wallet(dynamodb, table, auth.subject, _query(event)), request_id)
        if route == "GET /organizer/credits/transactions":
            return _response(200, _credit_transactions(dynamodb, table, auth.subject, _query(event)), request_id)
        if route == "GET /organizer/credits/topups":
            return _response(200, _credit_topups(dynamodb, table, auth.subject, _query(event)), request_id)
        if route == "POST /organizer/credits/topups":
            body = _json_body(event)
            organization_id = _bounded(body.get("organization_id"), "organization_id", 1, 160)
            require_organization_membership(
                dynamodb,
                identity_table_name=_required_environment("IDENTITY_TABLE_NAME"),
                auth=auth,
                organization_id=organization_id,
            )
            return _response(201, _request_credit_topup(dynamodb, table, organization_id, body), request_id)
        if route == "GET /organizer/merchandise-payments":
            return _response(200, _merchandise_payments(dynamodb, table, auth.subject, _query(event)), request_id)
        if route == "POST /organizer/product-listings":
            body = _json_body(event)
            organization_id = _bounded(body.get("organization_id"), "organization_id", 1, 160)
            require_organization_membership(dynamodb, identity_table_name=_required_environment("IDENTITY_TABLE_NAME"), auth=auth, organization_id=organization_id)
            return _response(201, _create_listing(dynamodb, table, organization_id, body), request_id)
        if route == "GET /organizer/product-listings":
            return _response(200, _organizer_list(dynamodb, table, auth.subject), request_id)
        if route == "GET /organizer/product-listings/{listingId}":
            listing = _required_listing(dynamodb, table, _path(event, "listingId"))
            _require_listing_membership(dynamodb, auth, listing)
            return _response(200, _listing_view(listing, client=dynamodb), request_id)
        if route == "PUT /organizer/product-listings/{listingId}":
            listing = _required_listing(dynamodb, table, _path(event, "listingId"))
            _require_listing_membership(dynamodb, auth, listing)
            return _response(200, _update_listing(dynamodb, table, listing, _json_body(event)), request_id)
        if route == "POST /organizer/product-listings/{listingId}/images":
            listing = _required_listing(dynamodb, table, _path(event, "listingId"))
            _require_listing_membership(dynamodb, auth, listing)
            return _response(201, _upload_image(dynamodb, table, listing, _query(event), event), request_id)
        if route == "POST /organizer/product-listings/{listingId}/status":
            listing = _required_listing(dynamodb, table, _path(event, "listingId"))
            _require_listing_membership(dynamodb, auth, listing)
            return _response(200, _change_status(dynamodb, table, listing, _json_body(event).get("status")), request_id)
        if route == "GET /organizer/product-listings/{listingId}/orders":
            listing = _required_listing(dynamodb, table, _path(event, "listingId"))
            _require_listing_membership(dynamodb, auth, listing)
            return _response(200, _list_orders(dynamodb, table, listing["listingId"]), request_id)
        if route == "GET /organizer/product-listings/{listingId}/inventory-summary":
            listing = _required_listing(dynamodb, table, _path(event, "listingId"))
            _require_listing_membership(dynamodb, auth, listing)
            return _response(200, _inventory_summary(dynamodb, table, listing), request_id)
        if route == "POST /organizer/product-listings/{listingId}/orders/{orderId}":
            listing = _required_listing(dynamodb, table, _path(event, "listingId"))
            _require_listing_membership(dynamodb, auth, listing)
            return _response(200, _decide_order(dynamodb, table, listing, _path(event, "orderId"), _json_body(event).get("decision")), request_id)
        if route == "DELETE /organizer/product-listings/{listingId}/orders/{orderId}":
            listing = _required_listing(dynamodb, table, _path(event, "listingId"))
            _require_listing_membership(dynamodb, auth, listing)
            _archive_order(dynamodb, table, _path(event, "orderId"), listing["listingId"])
            return _response(204, {}, request_id)
        if route == "POST /organizer/product-listings/{listingId}/orders/{orderId}/cancellation-email":
            listing = _required_listing(dynamodb, table, _path(event, "listingId"))
            _require_listing_membership(dynamodb, auth, listing)
            return _response(200, {"email_status": "QUEUED"}, request_id)
        if route == "POST /organizer/product-fee-preview":
            body = _json_body(event)
            amount = _integer(body.get("amount_paise"), "amount_paise", 0)
            bearer = body.get("fee_bearer", "ORGANIZER")
            if bearer not in {"ORGANIZER", "PARTICIPANT"}:
                raise ValueError("fee_bearer is invalid")
            fee = _platform_fee(amount) if bearer == "PARTICIPANT" else 0
            return _response(200, {"amountPaise": amount, "platformFeePaise": fee, "customerPaysPaise": amount + fee, "organizerNetPaise": amount, "feeBearer": bearer, "percentageBasisPoints": 400, "minimumFeePaise": 2000, "maximumFeePaise": None}, request_id)
        raise ValueError("route is not supported")
    except (ValueError, DomainError, PermissionError) as error:
        return _domain_error(error, request_id)
    except Exception as error:  # pragma: no cover - provider/runtime boundary
        print(json.dumps({"event": "merchandise_unexpected_error", "requestId": request_id, "errorType": type(error).__name__}))
        return _response(500, {"code": "internal_error", "message": "Unable to process merchandise request"}, request_id)


def _route(event: dict[str, Any]) -> str:
    route = event.get("routeKey")
    if isinstance(route, str):
        return route
    context = event.get("requestContext")
    http = context.get("http") if isinstance(context, dict) else None
    method = http.get("method") if isinstance(http, dict) else event.get("httpMethod")
    path = http.get("path") if isinstance(http, dict) else event.get("path")
    if method == "GET" and path == "/products":
        return "GET /products"
    if method == "GET" and isinstance(path, str) and path.startswith("/products/"):
        return "GET /products/{listingId}"
    if method == "POST" and isinstance(path, str) and path.startswith("/products/") and path.endswith("/quote"):
        return "POST /products/{listingId}/quote"
    if method == "POST" and isinstance(path, str) and path.startswith("/products/") and path.endswith("/orders"):
        return "POST /products/{listingId}/orders"
    if method == "POST" and isinstance(path, str) and path.startswith("/product-orders/") and path.endswith("/reference"):
        return "POST /product-orders/{orderId}/reference"
    if method == "POST" and isinstance(path, str) and path.startswith("/product-orders/") and path.endswith("/cashfree/session"):
        return "POST /product-orders/{orderId}/cashfree/session"
    if method == "POST" and isinstance(path, str) and path.startswith("/product-orders/") and path.endswith("/cashfree/status"):
        return "POST /product-orders/{orderId}/cashfree/status"
    if method == "POST" and isinstance(path, str) and path.startswith("/admin/product-listings/") and path.endswith("/payouts"):
        return "POST /admin/product-listings/{listingId}/payouts"
    if method == "GET" and path == "/organizer/organizations":
        return "GET /organizer/organizations"
    if method == "GET" and path == "/organizer/credits":
        return "GET /organizer/credits"
    if method == "GET" and path == "/organizer/credits/transactions":
        return "GET /organizer/credits/transactions"
    if method == "GET" and path == "/organizer/credits/topups":
        return "GET /organizer/credits/topups"
    if method == "POST" and path == "/organizer/credits/topups":
        return "POST /organizer/credits/topups"
    if method == "GET" and path == "/organizer/merchandise-payments":
        return "GET /organizer/merchandise-payments"
    if method == "GET" and path == "/organizer/product-listings":
        return "GET /organizer/product-listings"
    if method == "POST" and path == "/organizer/product-listings":
        return "POST /organizer/product-listings"
    if method == "POST" and path == "/organizer/product-fee-preview":
        return "POST /organizer/product-fee-preview"
    if isinstance(path, str) and path.startswith("/organizer/product-listings/"):
        suffix = path[len("/organizer/product-listings/"):]
        if method == "GET" and "/" not in suffix:
            return "GET /organizer/product-listings/{listingId}"
        if method == "PUT" and "/" not in suffix:
            return "PUT /organizer/product-listings/{listingId}"
        if method == "POST" and suffix.endswith("/images"):
            return "POST /organizer/product-listings/{listingId}/images"
        if method == "POST" and suffix.endswith("/status"):
            return "POST /organizer/product-listings/{listingId}/status"
        if method == "GET" and suffix.endswith("/orders"):
            return "GET /organizer/product-listings/{listingId}/orders"
        if method == "GET" and suffix.endswith("/inventory-summary"):
            return "GET /organizer/product-listings/{listingId}/inventory-summary"
        if method == "POST" and "/orders/" in suffix and not suffix.endswith("/cancellation-email"):
            return "POST /organizer/product-listings/{listingId}/orders/{orderId}"
        if method == "DELETE" and "/orders/" in suffix:
            return "DELETE /organizer/product-listings/{listingId}/orders/{orderId}"
        if method == "POST" and suffix.endswith("/cancellation-email"):
            return "POST /organizer/product-listings/{listingId}/orders/{orderId}/cancellation-email"
    raise ValueError("request route is not supported")


def _create_listing(client: Any, table: str, organization_id: str, body: dict[str, Any]) -> dict[str, Any]:
    listing_id = uuid.uuid4().hex
    now = int(time.time())
    catalog = _catalog(body.get("catalog"))
    item = _listing_item(
        listing_id=listing_id,
        organization_id=organization_id,
        name=_bounded(body.get("name"), "name", 2, 160),
        description=_bounded(body.get("description", ""), "description", 0, 4000),
        status="draft",
        fee_bearer=_fee_bearer(body.get("fee_bearer", "ORGANIZER")),
        payment_method=_payment_method(body.get("payment_method", "DIRECT_UPI")),
        upi_id=_bounded(body.get("upi_id", ""), "upi_id", 0, 240),
        payee_name=_bounded(body.get("payee_name", ""), "payee_name", 0, 160),
        catalog=catalog,
        now=now,
        version=1,
    )
    client.put_item(TableName=table, Item=item, ConditionExpression="attribute_not_exists(PK)")
    return _listing_view(item, client=client)


def _update_listing(client: Any, table: str, listing: dict[str, Any], body: dict[str, Any]) -> dict[str, Any]:
    catalog = _catalog(body.get("catalog"))
    item = dict(listing)
    item["name"] = {"S": _bounded(body.get("name"), "name", 2, 160)}
    item["description"] = {"S": _bounded(body.get("description", ""), "description", 0, 4000)}
    item["feeBearer"] = {"S": _fee_bearer(body.get("fee_bearer", _text(listing, "feeBearer")))}
    item["paymentMethod"] = {"S": _payment_method(body.get("payment_method", _text(listing, "paymentMethod")))}
    item["upiId"] = {"S": _bounded(body.get("upi_id", ""), "upi_id", 0, 240)}
    item["payeeName"] = {"S": _bounded(body.get("payee_name", ""), "payee_name", 0, 160)}
    item["catalogJson"] = {"S": json.dumps(catalog, separators=(",", ":"))}
    version = _number(listing, "version")
    item["version"] = {"N": str(version + 1)}
    item["updatedAtEpoch"] = {"N": str(int(time.time()))}
    client.put_item(TableName=table, Item=item, ConditionExpression="#version = :version", ExpressionAttributeNames={"#version": "version"}, ExpressionAttributeValues={":version": {"N": str(version)}})
    if _text(listing, "status") == "published":
        _put_public_projection(client, table, item)
    return _listing_view(item, client=client)


def _change_status(client: Any, table: str, listing: dict[str, Any], status: Any) -> dict[str, Any]:
    if status not in {"draft", "published", "closed"}:
        raise ValueError("status is invalid")
    version = _number(listing, "version")
    item = dict(listing)
    item["status"] = {"S": status}
    item["version"] = {"N": str(version + 1)}
    item["updatedAtEpoch"] = {"N": str(int(time.time()))}
    if status == "published":
        client.transact_write_items(TransactItems=[{"Put": {"TableName": table, "Item": item, "ConditionExpression": "#version = :version", "ExpressionAttributeNames": {"#version": "version"}, "ExpressionAttributeValues": {":version": {"N": str(version)}}}}, {"Put": {"TableName": table, "Item": _projection(item), "ConditionExpression": "attribute_not_exists(PK) OR #listingId = :listingId", "ExpressionAttributeNames": {"#listingId": "listingId"}, "ExpressionAttributeValues": {":listingId": {"S": _text(item, "listingId")}}}}])
    else:
        client.put_item(TableName=table, Item=item, ConditionExpression="#version = :version", ExpressionAttributeNames={"#version": "version"}, ExpressionAttributeValues={":version": {"N": str(version)}})
        client.delete_item(TableName=table, Key=_typed_key(_public_key(_text(item, "listingId"))))
    return _listing_view(item, client=client)


def _create_order(client: Any, table: str, listing_id: str, body: dict[str, Any]) -> dict[str, Any]:
    listing = _required_listing(client, table, listing_id)
    if _text(listing, "status") != "published":
        raise RegistrationUnavailable("storefront is not accepting orders")
    buyer_name = _bounded(body.get("buyer_name"), "buyer_name", 2, 160)
    buyer_email = _bounded(body.get("buyer_email", ""), "buyer_email", 0, 240)
    buyer_phone = _bounded(body.get("buyer_phone"), "buyer_phone", 10, 20)
    access_token = _bounded(body.get("access_token"), "access_token", 32, 256)
    request_key = _bounded(body.get("request_key"), "request_key", 8, 200)
    command_key = {"PK": f"MERCH#REQUEST#{_digest(request_key)}", "SK": "META"}
    existing_command = _get(client, table, command_key)
    if existing_command is not None:
        if _text(existing_command, "accessTokenDigest") != _digest(access_token):
            raise PermissionError("request key has already been used")
        return _order_view(_required_order(client, table, _text(existing_command, "orderId")))
    lines = body.get("lines")
    quote = _quote(listing, lines)
    catalog = _catalog_from_item(listing)
    normalized_lines, updated_catalog = _reserve_lines(catalog, lines)
    order_id = uuid.uuid4().hex
    snapshot = {
        **quote,
        "payment_method": _text(listing, "paymentMethod"),
        "pickup_instructions": _catalog_value(catalog, "pickup_instructions", "Follow the organizer's pickup instructions."),
        "lines": normalized_lines,
    }
    payment = _payment_snapshot(listing, quote["total_paise"])
    if payment:
        snapshot["payment"] = payment
    status = "confirmed" if quote["total_paise"] == 0 else "awaiting_payment"
    now = int(time.time())
    listing_version = _number(listing, "version")
    updated_listing = dict(listing)
    updated_listing["catalogJson"] = {"S": json.dumps(updated_catalog, separators=(",", ":"))}
    updated_listing["version"] = {"N": str(listing_version + 1)}
    updated_listing["updatedAtEpoch"] = {"N": str(now)}
    order = _order_item(order_id, listing_id, buyer_name, buyer_email, buyer_phone, snapshot, status, access_token, now)
    command = {**_typed_key(command_key), "entityType": {"S": "MERCH_REQUEST"}, "orderId": {"S": order_id}, "listingId": {"S": listing_id}, "accessTokenDigest": {"S": _digest(access_token)}}
    client.transact_write_items(TransactItems=[
        {"Put": {"TableName": table, "Item": updated_listing, "ConditionExpression": "#version = :version", "ExpressionAttributeNames": {"#version": "version"}, "ExpressionAttributeValues": {":version": {"N": str(listing_version)}}}},
        {"Put": {"TableName": table, "Item": _projection(updated_listing)}},
        {"Put": {"TableName": table, "Item": order, "ConditionExpression": "attribute_not_exists(PK)"}},
        {"Put": {"TableName": table, "Item": command, "ConditionExpression": "attribute_not_exists(PK)"}},
    ])
    return _order_view(order)


def _submit_reference(client: Any, table: str, event: dict[str, Any]) -> dict[str, Any]:
    order = _required_order(client, table, _path(event, "orderId"))
    _verify_order_token(event, order)
    reference = _bounded(_json_body(event).get("reference"), "reference", 4, 120)
    updated = dict(order)
    updated["paymentReference"] = {"S": reference}
    updated["status"] = {"S": "under_review"}
    updated["updatedAtEpoch"] = {"N": str(int(time.time()))}
    client.put_item(TableName=table, Item=updated, ConditionExpression="#token = :token", ExpressionAttributeNames={"#token": "accessTokenDigest"}, ExpressionAttributeValues={":token": order["accessTokenDigest"]})
    return _order_view(updated)


def _cashfree_session(client: Any, table: str, event: dict[str, Any]) -> dict[str, Any]:
    order = _required_order(client, table, _path(event, "orderId"))
    _verify_order_token(event, order)
    snapshot = _json(order, "snapshotJson", {})
    if snapshot.get("payment_method") != "CASHFREE_PLATFORM":
        raise RegistrationUnavailable("this order uses direct organizer payment")
    if _text(order, "status") == "confirmed":
        return {"status": "confirmed"}
    checkout_token = _optional_text(order, "checkoutToken")
    if checkout_token:
        return {
            "status": "ready",
            "paymentSessionId": checkout_token,
            "environment": _optional_text(order, "paymentProviderEnvironment") or _payment_environment(),
        }
    if _optional_number(order, "cashfreeCommandSentAtEpoch") is None:
        listing = _required_listing(client, table, _text(order, "listingId"))
        _publish_cashfree_command(client, table, order, listing, snapshot)
    return {"status": "pending"}


def _publish_cashfree_command(client: Any, table: str, order: dict[str, Any], listing: dict[str, Any], snapshot: dict[str, Any]) -> None:
    import boto3

    order_id = _text(order, "orderId")
    organization_id = _text(listing, "organizationId")
    amount_paise = _integer(snapshot.get("total_paise"), "total_paise", 1)
    phone = _cashfree_phone(_text(order, "buyerPhone"))
    merchant_account_id = _payment_setting("PAYMENT_MERCHANT_ACCOUNT_ID")
    provider_environment = _payment_environment()
    return_url = _payment_setting("PAYMENT_RETURN_URL")
    idempotency_key = f"merch-payment-{order_id}"
    payload = {
        "orderId": order_id,
        "listingId": _text(order, "listingId"),
        "amountPaise": amount_paise,
        "currency": "INR",
        "merchantAccountId": merchant_account_id,
        "providerEnvironment": provider_environment,
    }
    digest = sha256(
        json.dumps(
            [payload, _optional_text(order, "buyerEmail") or "", phone, _text(order, "buyerName"), return_url],
            sort_keys=True,
            separators=(",", ":"),
        ).encode("utf-8")
    ).hexdigest()
    envelope = {
        "schema_version": 1,
        "message_id": f"sportpass-merchandise-payment-{order_id}",
        "product_id": "sportpass-merchandise",
        "tenant_id": organization_id,
        "correlation_id": order_id,
        "causation_id": f"merchandise-payment-{order_id}",
        "occurred_at_epoch": int(time.time()),
        "idempotency_key": idempotency_key,
        "payload_digest": digest,
        "payload": payload,
    }
    command = {
        "product_order_id": order_id,
        "amount_paise": amount_paise,
        "currency": "INR",
        "merchant_account_id": merchant_account_id,
        "provider_environment": provider_environment,
        "idempotency_key": idempotency_key,
        "payload_digest": digest,
        "customer_id": order_id,
        "customer_phone": phone,
        "customer_email": _optional_text(order, "buyerEmail"),
        "customer_name": _text(order, "buyerName"),
        "return_url": return_url,
    }
    boto3.client("sqs").send_message(
        QueueUrl=_payment_setting("PAYMENT_COMMAND_QUEUE_URL"),
        MessageBody=json.dumps({"envelope": envelope, "command": command}, separators=(",", ":")),
    )
    client.update_item(
        TableName=table,
        Key={"PK": order["PK"], "SK": order["SK"]},
        UpdateExpression="SET cashfreeCommandSentAtEpoch = :now, updatedAtEpoch = :now",
        ConditionExpression="attribute_not_exists(cashfreeCommandSentAtEpoch)",
        ExpressionAttributeValues={":now": {"N": str(int(time.time()))}},
    )


def _cashfree_phone(value: str) -> str:
    digits = "".join(character for character in value if character.isdigit())
    if len(digits) == 12 and digits.startswith("91"):
        digits = digits[2:]
    if len(digits) != 10 or digits[0] not in "6789":
        raise ValueError("buyer_phone must be a valid Indian mobile number")
    return digits


def _payment_setting(name: str) -> str:
    value = os.environ.get(name)
    if not value:
        raise RegistrationUnavailable("Cashfree product payments are not configured")
    return value


def _payment_environment() -> str:
    value = _payment_setting("PAYMENT_PROVIDER_ENVIRONMENT").lower()
    if value not in {"sandbox", "production"}:
        raise RegistrationUnavailable("Cashfree product payment environment is invalid")
    return value


def _decide_order(client: Any, table: str, listing: dict[str, Any], order_id: str, decision: Any) -> dict[str, Any]:
    if decision not in {"approve", "reject", "fulfilled", "cancel"}:
        raise ValueError("decision is invalid")
    order = _required_order(client, table, order_id)
    if _text(order, "listingId") != _text(listing, "listingId"):
        raise RegistrationUnavailable("order is not available")
    current = _text(order, "status")
    next_status = {"approve": "confirmed", "reject": "rejected", "fulfilled": "fulfilled", "cancel": "cancelled"}[decision]
    if decision == "approve" and current != "under_review":
        raise RegistrationUnavailable("order is not awaiting payment review")
    if decision == "fulfilled" and current != "confirmed":
        raise RegistrationUnavailable("order is not ready for pickup")
    if decision in {"reject", "cancel"} and current not in {"awaiting_payment", "under_review", "confirmed"}:
        raise RegistrationUnavailable("order cannot be changed")
    updated = dict(order)
    updated["status"] = {"S": next_status}
    updated["updatedAtEpoch"] = {"N": str(int(time.time()))}
    if decision in {"reject", "cancel"}:
        snapshot = _json(order, "snapshotJson", {})
        restored_catalog = _restore_reserved_lines(_catalog_from_item(listing), snapshot.get("lines"))
        listing_version = _number(listing, "version")
        updated_listing = dict(listing)
        updated_listing["catalogJson"] = {"S": json.dumps(restored_catalog, separators=(",", ":"))}
        updated_listing["version"] = {"N": str(listing_version + 1)}
        updated_listing["updatedAtEpoch"] = {"N": str(int(time.time()))}
        client.transact_write_items(
            TransactItems=[
                {
                    "Put": {
                        "TableName": table,
                        "Item": updated_listing,
                        "ConditionExpression": "#version = :version",
                        "ExpressionAttributeNames": {"#version": "version"},
                        "ExpressionAttributeValues": {":version": {"N": str(listing_version)}},
                    }
                },
                {"Put": {"TableName": table, "Item": _projection(updated_listing)}},
                {
                    "Put": {
                        "TableName": table,
                        "Item": updated,
                        "ConditionExpression": "#status = :status",
                        "ExpressionAttributeNames": {"#status": "status"},
                        "ExpressionAttributeValues": {":status": {"S": current}},
                    }
                },
            ]
        )
        return _order_view(updated)
    client.put_item(TableName=table, Item=updated, ConditionExpression="#status = :status", ExpressionAttributeNames={"#status": "status"}, ExpressionAttributeValues={":status": {"S": current}})
    return _order_view(updated)


def _restore_reserved_lines(catalog: dict[str, Any], lines: Any) -> dict[str, Any]:
    if not isinstance(lines, list) or not lines:
        raise RegistrationUnavailable("order inventory snapshot is invalid")
    restored = deepcopy(catalog)
    for line in lines:
        if not isinstance(line, dict):
            raise RegistrationUnavailable("order inventory snapshot is invalid")
        product_id = line.get("product_id")
        variant_id = line.get("variant_id")
        product = next((item for item in restored.get("products", []) if isinstance(item, dict) and item.get("id") == product_id), None)
        variant = next((item for item in product.get("variants", []) if isinstance(item, dict) and item.get("id") == variant_id), None) if product else None
        if product is None or variant is None:
            raise RegistrationUnavailable("order inventory snapshot no longer matches the catalog")
        quantity = _integer(line.get("quantity"), "quantity", 1)
        variant["stock"] = _integer(variant.get("stock"), "stock", 0) + quantity
    return restored


def _list_orders(client: Any, table: str, listing_id: str) -> list[dict[str, Any]]:
    response = client.query(TableName=table, IndexName="OwnerIndex", KeyConditionExpression="#g1pk = :g1pk", ExpressionAttributeNames={"#g1pk": "G1PK"}, ExpressionAttributeValues={":g1pk": {"S": f"MERCH#LISTING#{listing_id}#ORDERS"}}, ScanIndexForward=False, Limit=500)
    return [_order_view(item) for item in response.get("Items", []) if isinstance(item, dict)]


def _archive_order(client: Any, table: str, order_id: str, listing_id: str) -> None:
    order = _required_order(client, table, order_id)
    if _text(order, "listingId") != listing_id:
        raise RegistrationUnavailable("order is not available")
    client.update_item(TableName=table, Key=_typed_key({"PK": f"MERCH#ORDER#{order_id}", "SK": "META"}), UpdateExpression="SET archivedAtEpoch = :now", ExpressionAttributeValues={":now": {"N": str(int(time.time()))}})


def _quote(listing: dict[str, Any], raw_lines: Any) -> dict[str, Any]:
    if not isinstance(raw_lines, list) or not raw_lines:
        raise ValueError("cart is empty")
    catalog = _catalog_from_item(listing)
    units = 0
    subtotal = 0
    for line in raw_lines:
        if not isinstance(line, dict):
            raise ValueError("cart line is invalid")
        product, variant = _find_variant(catalog, line.get("product_id"), line.get("variant_id"))
        quantity = _integer(line.get("quantity"), "quantity", 1)
        if quantity > _integer(variant.get("stock"), "stock", 0):
            raise RegistrationUnavailable("not enough stock")
        units += quantity
        subtotal += quantity * _integer(variant.get("price_paise"), "price_paise", 0)
    max_units = _integer(catalog.get("max_units_per_order"), "max_units_per_order", 1)
    if units > max_units:
        raise ValueError("cart exceeds the maximum units per order")
    bearer = "buyer" if _text(listing, "feeBearer") == "PARTICIPANT" else "organizer"
    fee = _platform_fee(subtotal) if bearer == "buyer" else 0
    return {"subtotal_paise": subtotal, "platform_fee_paise": fee, "total_paise": subtotal + fee, "fee_bearer": bearer}


def _reserve_lines(catalog: dict[str, Any], raw_lines: Any) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    updated = deepcopy(catalog)
    normalized: list[dict[str, Any]] = []
    for line in raw_lines:
        product, variant = _find_variant(updated, line.get("product_id"), line.get("variant_id"))
        quantity = _integer(line.get("quantity"), "quantity", 1)
        variant["stock"] = _integer(variant.get("stock"), "stock", 0) - quantity
        normalized.append({"product_id": product["id"], "variant_id": variant["id"], "product_name": product["name"], "variant_label": variant["label"], "quantity": quantity, "unit_price_paise": _integer(variant.get("price_paise"), "price_paise", 0), "customization": line.get("customization") if isinstance(line.get("customization"), str) else None, "customization_label": product.get("customization_label")})
    return normalized, updated


def _find_variant(catalog: dict[str, Any], product_id: Any, variant_id: Any) -> tuple[dict[str, Any], dict[str, Any]]:
    product = next((item for item in catalog.get("products", []) if isinstance(item, dict) and item.get("id") == product_id and item.get("active", True) is not False), None)
    if product is None:
        raise ValueError("product is not available")
    variant = next((item for item in product.get("variants", []) if isinstance(item, dict) and item.get("id") == variant_id), None)
    if variant is None:
        raise ValueError("product option is not available")
    return product, variant


def _inventory_summary(client: Any, table: str, listing: dict[str, Any]) -> dict[str, Any]:
    catalog = _catalog_from_item(listing)
    sold: dict[str, int] = {}
    for order in _list_orders(client, table, _text(listing, "listingId")):
        if order.get("status") in {"rejected", "cancelled"}:
            continue
        snapshot = order.get("snapshot") if isinstance(order.get("snapshot"), dict) else {}
        lines = snapshot.get("lines") if isinstance(snapshot.get("lines"), list) else []
        for line in lines:
            if not isinstance(line, dict) or not isinstance(line.get("variant_id"), str):
                continue
            quantity = line.get("quantity")
            if isinstance(quantity, int) and quantity > 0:
                sold[line["variant_id"]] = sold.get(line["variant_id"], 0) + quantity
    return {"products": [{"productId": product.get("id"), "productName": product.get("name"), "variants": [{"variantId": variant.get("id"), "label": variant.get("label"), "stock": _integer(variant.get("stock"), "stock", 0), "sold": sold.get(variant.get("id"), 0)} for variant in product.get("variants", [])]} for product in catalog.get("products", [])]}


def _organizer_organizations(
    client: Any,
    table: str,
    user_id: str,
    *,
    is_admin: bool = False,
) -> list[dict[str, Any]]:
    if is_admin:
        profiles = _scan_organization_profiles(client, table)
    else:
        memberships = list_user_organizations(client, identity_table_name=_required_environment("IDENTITY_TABLE_NAME"), user_id=user_id)
        profiles = []
        for membership in memberships:
            organization_id = membership["organizationId"]
            profile = _get(client, table, organization_profile_key(organization_id)) or {}
            profile.setdefault("organizationId", {"S": organization_id})
            profiles.append(profile)
    media_client = None
    if os.environ.get("ORGANIZATION_MEDIA_BUCKET") and any(_optional_text(profile, "logoKey") for profile in profiles):
        media_client = _organization_media_s3_client()
    return [
        _organizer_organization_view(profile, s3_client=media_client)
        for profile in profiles
        if _optional_text(profile, "organizationId")
    ]


def _scan_organization_profiles(client: Any, table: str) -> list[dict[str, Any]]:
    profiles: list[dict[str, Any]] = []
    last_key = None
    while len(profiles) < 5000:
        kwargs: dict[str, Any] = {
            "TableName": table,
            "FilterExpression": "#entityType = :organization",
            "ExpressionAttributeNames": {"#entityType": "entityType"},
            "ExpressionAttributeValues": {":organization": {"S": "ORGANIZATION"}},
            "Limit": min(1000, 5000 - len(profiles)),
        }
        if last_key:
            kwargs["ExclusiveStartKey"] = last_key
        response = client.scan(**kwargs)
        items = response.get("Items") if isinstance(response, dict) else None
        if isinstance(items, list):
            profiles.extend(item for item in items if isinstance(item, dict) and _optional_text(item, "status") == "active")
        last_key = response.get("LastEvaluatedKey") if isinstance(response, dict) else None
        if not last_key:
            break
    return profiles


def _organizer_organization_view(profile: dict[str, Any], *, s3_client: Any | None = None) -> dict[str, Any]:
    organization_id = _optional_text(profile, "organizationId") or ""
    has_setup = all(_optional_text(profile, field) for field in ("organizationType", "city", "state"))
    return {
        "id": organization_id,
        "name": _optional_text(profile, "name") or organization_id,
        "organizationType": _optional_text(profile, "organizationType"),
        "city": _optional_text(profile, "city"),
        "state": _optional_text(profile, "state"),
        "description": _optional_text(profile, "description"),
        "website": _optional_text(profile, "website"),
        "logoUrl": _organization_logo_url(profile, s3_client=s3_client),
        "status": _optional_text(profile, "status") or "active",
        "onboardingStatus": "completed" if has_setup else "pending",
        "allowDirectUpi": profile.get("allowDirectUpi", {}).get("BOOL") is True,
        "allowCashfree": profile.get("allowCashfree", {}).get("BOOL") is True,
        "paidVerificationStatus": _optional_text(profile, "paidVerificationStatus") or "NOT_SUBMITTED",
    }


def _organization_logo_url(profile: dict[str, Any], *, s3_client: Any | None = None) -> str | None:
    object_key = _optional_text(profile, "logoKey")
    bucket = os.environ.get("ORGANIZATION_MEDIA_BUCKET")
    if object_key and bucket and s3_client is not None:
        ttl = int(os.environ.get("ORGANIZATION_MEDIA_SIGNED_URL_TTL_SECONDS", "900"))
        return s3_client.generate_presigned_url(
            "get_object",
            Params={"Bucket": bucket, "Key": object_key},
            ExpiresIn=ttl,
        )
    return _optional_text(profile, "logoUrl")


def _organization_media_s3_client() -> Any:
    import boto3
    from botocore.config import Config

    region = os.environ.get("AWS_REGION") or os.environ.get("AWS_DEFAULT_REGION")
    return boto3.client(
        "s3",
        region_name=region,
        config=Config(signature_version="s3v4", s3={"addressing_style": "virtual"}),
    )


def _organizer_list(client: Any, table: str, user_id: str) -> list[dict[str, Any]]:
    memberships = list_user_organizations(client, identity_table_name=_required_environment("IDENTITY_TABLE_NAME"), user_id=user_id)
    result: list[dict[str, Any]] = []
    for membership in memberships:
        response = client.query(TableName=table, IndexName="OwnerIndex", KeyConditionExpression="#g1pk = :g1pk", ExpressionAttributeNames={"#g1pk": "G1PK"}, ExpressionAttributeValues={":g1pk": {"S": f"ORG#{membership['organizationId']}#PRODUCTS"}}, Limit=100)
        result.extend(_listing_view(item, client=client) for item in response.get("Items", []) if isinstance(item, dict))
    return result


def _merchandise_payments(client: Any, table: str, user_id: str, query: dict[str, str]) -> dict[str, Any]:
    listings = _organizer_list(client, table, user_id)
    selected_listing = query.get("listing_id")
    stores = [{"id": item["id"], "name": item["name"]} for item in listings]
    items: list[dict[str, Any]] = []
    for listing in listings:
        if selected_listing and listing["id"] != selected_listing:
            continue
        for order in _list_orders(client, table, listing["id"]):
            snapshot = order.get("snapshot") if isinstance(order.get("snapshot"), dict) else {}
            amount = _integer(snapshot.get("total_paise"), "total_paise", 0)
            fee = _integer(snapshot.get("platform_fee_paise"), "platform_fee_paise", 0)
            items.append({
                "id": order["id"],
                "storefront": listing["name"],
                "buyer": order["buyer_name"],
                "status": order["status"],
                "amountPaise": amount,
                "feePaise": fee,
                "refundPaise": 0,
                "verified": order["status"] in {"confirmed", "fulfilled"},
            })
    payable = sum(item["amountPaise"] - item["feePaise"] for item in items if item["verified"])
    payouts = []
    for listing in listings:
        if selected_listing and listing["id"] != selected_listing:
            continue
        payouts.extend(_list_payouts(client, table, listing["id"], listing["name"]))
    paid = sum(item["amountPaise"] for item in payouts)
    outstanding = max(0, payable - paid)
    return {
        "stores": stores,
        "summary": {"payablePaise": payable, "paidPaise": paid, "outstandingPaise": outstanding, "availablePaise": outstanding},
        "items": items,
        "payouts": payouts,
    }


def _list_payouts(client: Any, table: str, listing_id: str, storefront: str) -> list[dict[str, Any]]:
    response = client.query(
        TableName=table,
        IndexName="OwnerIndex",
        KeyConditionExpression="#g1pk = :g1pk",
        ExpressionAttributeNames={"#g1pk": "G1PK"},
        ExpressionAttributeValues={":g1pk": {"S": f"MERCH#LISTING#{listing_id}#PAYOUTS"}},
        ScanIndexForward=False,
        Limit=500,
    )
    result = []
    for item in response.get("Items", []) if isinstance(response, dict) else []:
        if not isinstance(item, dict):
            continue
        result.append({
            "id": _text(item, "payoutId"),
            "storefront": storefront,
            "amountPaise": _number(item, "amountPaise"),
            "reference": _text(item, "reference"),
            "createdAt": datetime.fromtimestamp(_number(item, "createdAtEpoch"), timezone.utc).isoformat(),
        })
    return result


def _record_payout(client: Any, table: str, listing_id: str, body: dict[str, Any]) -> dict[str, Any]:
    listing = _required_listing(client, table, listing_id)
    amount = _integer(body.get("amount_paise"), "amount_paise", 100)
    reference = _bounded(body.get("reference"), "reference", 3, 160).upper()
    request_key = _bounded(body.get("request_key"), "request_key", 8, 200)
    request_digest = _digest(request_key)
    request_key_record = _get(client, table, {"PK": f"MERCH#PAYOUT_REQUEST#{request_digest}", "SK": "META"})
    if request_key_record is not None:
        if _text(request_key_record, "listingId") != listing_id or _number(request_key_record, "amountPaise") != amount or _text(request_key_record, "reference") != reference:
            raise RegistrationUnavailable("request key has already been used for a different payout")
        return {"id": _text(request_key_record, "payoutId")}
    orders = _list_orders(client, table, listing_id)
    payable = 0
    for order in orders:
        snapshot = order.get("snapshot") if isinstance(order.get("snapshot"), dict) else {}
        if order.get("status") in {"confirmed", "fulfilled"}:
            payable += _integer(snapshot.get("total_paise"), "total_paise", 0) - _integer(snapshot.get("platform_fee_paise", 0), "platform_fee_paise", 0)
    paid = sum(item["amountPaise"] for item in _list_payouts(client, table, listing_id, _text(listing, "name")))
    if amount > max(0, payable - paid):
        raise RegistrationUnavailable("payout exceeds the available merchandise balance")
    payout_id = uuid.uuid4().hex
    now = int(time.time())
    payout = {
        **_typed_key({"PK": f"MERCH#PAYOUT_REQUEST#{request_digest}", "SK": "META"}),
        "entityType": {"S": "MERCH_PAYOUT"},
        "payoutId": {"S": payout_id},
        "listingId": {"S": listing_id},
        "amountPaise": {"N": str(amount)},
        "reference": {"S": reference},
        "requestKeyDigest": {"S": request_digest},
        "createdAtEpoch": {"N": str(now)},
        "G1PK": {"S": f"MERCH#LISTING#{listing_id}#PAYOUTS"},
        "G1SK": {"S": f"{now:013d}#{payout_id}"},
    }
    reference_lock = _typed_key({"PK": f"MERCH#PAYOUT_REFERENCE#{reference}", "SK": "META"})
    reference_lock.update({"entityType": {"S": "MERCH_PAYOUT_REFERENCE"}, "payoutId": {"S": payout_id}})
    try:
        client.transact_write_items(TransactItems=[
            {"Put": {"TableName": table, "Item": payout, "ConditionExpression": "attribute_not_exists(PK)"}},
            {"Put": {"TableName": table, "Item": reference_lock, "ConditionExpression": "attribute_not_exists(PK)"}},
        ])
    except Exception as error:
        if type(error).__name__ == "TransactionCanceledException":
            raise RegistrationUnavailable("transfer reference or request key is already recorded") from error
        raise
    return {"id": payout_id}


def _credit_wallet(client: Any, table: str, user_id: str, query: dict[str, str]) -> dict[str, Any]:
    organizations = _organizer_organizations(client, table, user_id)
    accounts = []
    for organization in organizations:
        account = _get(client, table, _credit_account_key(organization["id"]))
        accounts.append({"organizationId": organization["id"], "balancePaise": _number_or_default(account, "balancePaise") if account else 0})
    settings = _get(client, table, {"PK": "ADMIN#SETTINGS", "SK": "CREDITS"}) or {}
    upi_id = _optional_text(settings, "upiId")
    payee_name = _optional_text(settings, "payeeName") or "SportPass India"
    amount = _query_integer(query, "amount_paise", 0)
    qr_data_url = _credit_qr(upi_id, payee_name, amount) if upi_id and amount > 0 else None
    return {"accounts": accounts, "paymentSettings": {"method": "UPI", "upiId": upi_id, "payeeName": payee_name, "qrDataUrl": qr_data_url, "configured": bool(upi_id)}}


def _credit_transactions(client: Any, table: str, user_id: str, query: dict[str, str]) -> dict[str, Any]:
    organization_ids = {item["id"] for item in _organizer_organizations(client, table, user_id)}
    rows = _credit_rows(client, table, organization_ids)
    scope = query.get("scope", "all")
    if scope == "merchandise":
        rows = [row for row in rows if _optional_text(row, "sourceType") == "PRODUCT_ORDER"]
    elif scope == "events":
        rows = [row for row in rows if _optional_text(row, "eventId")]
    if query.get("event_id"):
        rows = [row for row in rows if _optional_text(row, "eventId") == query["event_id"]]
    if query.get("direction") in {"CREDIT", "DEBIT"}:
        rows = [row for row in rows if _optional_text(row, "direction") == query["direction"]]
    rows = _filter_epoch_month(rows, query.get("month"))
    rows.sort(key=lambda row: _number_or_default(row, "createdAtEpoch"), reverse=True)
    page = max(1, _query_integer(query, "page", 1))
    page_size = min(100, max(1, _query_integer(query, "page_size", 25)))
    events = _event_options(client, table, organization_ids)
    start = (page - 1) * page_size
    return {"items": [_credit_transaction_view(row) for row in rows[start:start + page_size]], "page": page, "pageSize": page_size, "total": len(rows), "eventOptions": events}


def _credit_topups(client: Any, table: str, user_id: str, query: dict[str, str]) -> dict[str, Any]:
    organization_ids = {item["id"] for item in _organizer_organizations(client, table, user_id)}
    rows = [row for row in _all_topups(client, table) if _optional_text(row, "organizationId") in organization_ids]
    rows = _filter_epoch_month(rows, query.get("month"))
    if query.get("topup_status"):
        rows = [row for row in rows if _optional_text(row, "status") == query["topup_status"]]
    rows.sort(key=lambda row: _number_or_default(row, "requestedAtEpoch"), reverse=True)
    page = max(1, _query_integer(query, "page", 1))
    page_size = min(100, max(1, _query_integer(query, "page_size", 25)))
    start = (page - 1) * page_size
    pending = sum(1 for row in _all_topups(client, table) if _optional_text(row, "organizationId") in organization_ids and _optional_text(row, "status") == "PENDING")
    return {"items": [_credit_topup_view(row) for row in rows[start:start + page_size]], "page": page, "pageSize": page_size, "total": len(rows), "pending": pending}


def _request_credit_topup(client: Any, table: str, organization_id: str, body: dict[str, Any]) -> dict[str, Any]:
    amount = _integer(body.get("amount_paise"), "amount_paise", 1)
    utr = _bounded(body.get("utr_reference"), "utr_reference", 3, 160).upper()
    digest = _digest(utr)
    topup_id = uuid.uuid4().hex
    now = int(time.time())
    topup = {**_typed_key({"PK": f"CREDIT#TOPUP#{topup_id}", "SK": "META"}), "entityType": {"S": "CREDIT_TOPUP"}, "topupId": {"S": topup_id}, "organizationId": {"S": organization_id}, "amountPaise": {"N": str(amount)}, "creditsPaise": {"N": str(amount)}, "paymentMethod": {"S": "UPI"}, "utrReference": {"S": utr}, "status": {"S": "PENDING"}, "requestedAtEpoch": {"N": str(now)}, "G1PK": {"S": "CREDIT#TOPUPS"}, "G1SK": {"S": f"{now:013d}#{topup_id}"}}
    utr_lock = {**_typed_key({"PK": f"CREDIT#TOPUP_UTR#{digest}", "SK": "META"}), "entityType": {"S": "CREDIT_TOPUP_UTR"}, "topupId": {"S": topup_id}}
    try:
        client.transact_write_items(TransactItems=[
            {"Put": {"TableName": table, "Item": topup, "ConditionExpression": "attribute_not_exists(PK)"}},
            {"Put": {"TableName": table, "Item": utr_lock, "ConditionExpression": "attribute_not_exists(PK)"}},
        ])
    except Exception as error:
        if type(error).__name__ == "TransactionCanceledException":
            raise RegistrationUnavailable("This UTR reference has already been submitted") from error
        raise
    return {"id": topup_id, "status": "PENDING", "amountPaise": amount, "creditsPaise": amount}


def _credit_account_key(organization_id: str) -> dict[str, str]:
    return {"PK": f"ORG#{organization_id}#CREDITS", "SK": "ACCOUNT"}


def _credit_rows(client: Any, table: str, organization_ids: set[str]) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    for organization_id in organization_ids:
        response = client.query(TableName=table, IndexName="OwnerIndex", KeyConditionExpression="#g1pk = :g1pk", ExpressionAttributeNames={"#g1pk": "G1PK"}, ExpressionAttributeValues={":g1pk": {"S": f"ORG#{organization_id}#CREDIT_LEDGER"}}, ScanIndexForward=False, Limit=500)
        rows.extend(item for item in response.get("Items", []) if isinstance(item, dict))
    return rows


def _all_topups(client: Any, table: str) -> list[dict[str, Any]]:
    response = client.query(TableName=table, IndexName="OwnerIndex", KeyConditionExpression="#g1pk = :g1pk", ExpressionAttributeNames={"#g1pk": "G1PK"}, ExpressionAttributeValues={":g1pk": {"S": "CREDIT#TOPUPS"}}, ScanIndexForward=False, Limit=1000)
    return [item for item in response.get("Items", []) if isinstance(item, dict)]


def _credit_transaction_view(row: dict[str, Any]) -> dict[str, Any]:
    direction = _optional_text(row, "direction") or "CREDIT"
    amount = _number_or_default(row, "amountPaise") * (-1 if direction == "DEBIT" else 1)
    return {"id": _text(row, "transactionId"), "organizationId": _text(row, "organizationId"), "type": _optional_text(row, "type") or "CREDIT", "activityKind": "merchandise" if _optional_text(row, "sourceType") == "PRODUCT_ORDER" else "event" if _optional_text(row, "eventId") else "account", "productOrderId": _optional_text(row, "sourceId") if _optional_text(row, "sourceType") == "PRODUCT_ORDER" else None, "amountPaise": amount, "balanceBeforePaise": _number_or_default(row, "balanceBeforePaise"), "balanceAfterPaise": _number_or_default(row, "balanceAfterPaise"), "eventId": _optional_text(row, "eventId"), "eventName": _optional_text(row, "eventName"), "registrationId": _optional_text(row, "registrationId"), "registrationReference": _optional_text(row, "registrationReference"), "description": _optional_text(row, "description") or "Credit activity", "reason": _optional_text(row, "reason"), "createdAt": datetime.fromtimestamp(_number_or_default(row, "createdAtEpoch"), timezone.utc).isoformat()}


def _credit_topup_view(row: dict[str, Any]) -> dict[str, Any]:
    return {"id": _text(row, "topupId"), "organizationId": _text(row, "organizationId"), "amountPaise": _number_or_default(row, "amountPaise"), "creditsPaise": _number_or_default(row, "creditsPaise"), "utrReference": _text(row, "utrReference"), "status": _text(row, "status"), "requestedAt": datetime.fromtimestamp(_number_or_default(row, "requestedAtEpoch"), timezone.utc).isoformat(), "rejectionReason": _optional_text(row, "rejectionReason")}


def _event_options(client: Any, table: str, organization_ids: set[str]) -> list[dict[str, str]]:
    result: list[dict[str, str]] = []
    for organization_id in organization_ids:
        response = client.query(
            TableName=table,
            IndexName="OwnerIndex",
            KeyConditionExpression="#g1pk = :g1pk",
            ExpressionAttributeNames={"#g1pk": "G1PK"},
            ExpressionAttributeValues={":g1pk": {"S": f"ORG#{organization_id}#EVENTS"}},
            Limit=200,
        )
        result.extend(
            {"id": _text(item, "eventId"), "name": _optional_text(item, "name") or "Event"}
            for item in response.get("Items", [])
            if isinstance(item, dict) and _optional_text(item, "eventId")
        )
    return result


def _filter_epoch_month(rows: list[dict[str, Any]], month: str | None) -> list[dict[str, Any]]:
    if not month:
        return rows
    if len(month) != 7 or month[4] != "-" or not month[:4].isdigit() or not month[5:].isdigit():
        raise ValueError("month must be a valid YYYY-MM value")
    year, month_number = int(month[:4]), int(month[5:])
    if not 1 <= month_number <= 12:
        raise ValueError("month must be a valid YYYY-MM value")
    start = datetime(year, month_number, 1, tzinfo=timezone.utc).timestamp()
    end = datetime(year + (month_number == 12), month_number % 12 + 1, 1, tzinfo=timezone.utc).timestamp()
    return [row for row in rows if start <= _number_or_default(row, "createdAtEpoch", _number_or_default(row, "requestedAtEpoch")) < end]


def _credit_qr(upi_id: str, payee_name: str, amount_paise: int) -> str:
    uri = "upi://pay?" + urlencode({"pa": upi_id, "pn": payee_name, "am": f"{amount_paise / 100:.2f}", "cu": "INR"})
    qr = qrcode.make(uri)
    output = BytesIO()
    qr.save(output, format="PNG")
    return "data:image/png;base64," + base64.b64encode(output.getvalue()).decode("ascii")


def _public_list(client: Any, table: str) -> list[dict[str, Any]]:
    response = client.query(TableName=table, IndexName="OwnerIndex", KeyConditionExpression="#g1pk = :g1pk", ExpressionAttributeNames={"#g1pk": "G1PK"}, ExpressionAttributeValues={":g1pk": {"S": "MERCH#PUBLIC"}}, ScanIndexForward=False, Limit=100)
    return [_listing_view(item, public=True, client=client) for item in response.get("Items", []) if isinstance(item, dict)]


def _public_listing(client: Any, table: str, listing_id: str) -> dict[str, Any]:
    listing = _required_listing(client, table, listing_id)
    if _text(listing, "status") != "published":
        raise EventUnavailable("storefront is not available")
    return _listing_view(listing, public=True, client=client)


def _require_listing_membership(client: Any, auth: Any, listing: dict[str, Any]) -> None:
    require_organization_membership(client, identity_table_name=_required_environment("IDENTITY_TABLE_NAME"), auth=auth, organization_id=_text(listing, "organizationId"))


def _required_listing(client: Any, table: str, listing_id: str) -> dict[str, Any]:
    listing = _get(client, table, {"PK": f"MERCH#LISTING#{listing_id}", "SK": "META"})
    if listing is None:
        raise EventUnavailable("storefront is not available")
    listing["listingId"] = listing_id
    return listing


def _required_order(client: Any, table: str, order_id: str) -> dict[str, Any]:
    order = _get(client, table, {"PK": f"MERCH#ORDER#{order_id}", "SK": "META"})
    if order is None:
        raise RegistrationUnavailable("order is not available")
    return order


def _verify_order_token(event: dict[str, Any], order: dict[str, Any]) -> None:
    headers = event.get("headers") or {}
    token = next((value for key, value in headers.items() if isinstance(key, str) and key.lower() == "x-order-token"), None)
    if not isinstance(token, str) or _digest(token) != _text(order, "accessTokenDigest"):
        raise PermissionError("order access token is invalid")


def _listing_item(*, listing_id: str, organization_id: str, name: str, description: str, status: str, fee_bearer: str, payment_method: str, upi_id: str, payee_name: str, catalog: dict[str, Any], now: int, version: int) -> dict[str, Any]:
    return {**_typed_key({"PK": f"MERCH#LISTING#{listing_id}", "SK": "META"}), "entityType": {"S": "MERCH_LISTING"}, "listingId": {"S": listing_id}, "organizationId": {"S": organization_id}, "name": {"S": name}, "description": {"S": description}, "status": {"S": status}, "feeBearer": {"S": fee_bearer}, "paymentMethod": {"S": payment_method}, "upiId": {"S": upi_id}, "payeeName": {"S": payee_name}, "catalogJson": {"S": json.dumps(catalog, separators=(",", ":"))}, "imagesJson": {"S": "{}"}, "version": {"N": str(version)}, "createdAtEpoch": {"N": str(now)}, "updatedAtEpoch": {"N": str(now)}, "G1PK": {"S": f"ORG#{organization_id}#PRODUCTS"}, "G1SK": {"S": f"{now:013d}#{listing_id}"}}


def _projection(item: dict[str, Any]) -> dict[str, Any]:
    projection = dict(item)
    projection["PK"] = {"S": f"MERCH#PUBLIC#LISTING#{_text(item, 'listingId')}"}
    projection["SK"] = {"S": "META"}
    projection["G1PK"] = {"S": "MERCH#PUBLIC"}
    projection["G1SK"] = {"S": f"{_number(item, 'updatedAtEpoch'):013d}#{_text(item, 'listingId')}"}
    return projection


def _put_public_projection(client: Any, table: str, item: dict[str, Any]) -> None:
    client.put_item(TableName=table, Item=_projection(item))


def _public_key(listing_id: str) -> dict[str, str]:
    return {"PK": f"MERCH#PUBLIC#LISTING#{listing_id}", "SK": "META"}


def _order_item(order_id: str, listing_id: str, buyer_name: str, buyer_email: str, buyer_phone: str, snapshot: dict[str, Any], status: str, access_token: str, now: int) -> dict[str, Any]:
    return {**_typed_key({"PK": f"MERCH#ORDER#{order_id}", "SK": "META"}), "entityType": {"S": "MERCH_ORDER"}, "orderId": {"S": order_id}, "listingId": {"S": listing_id}, "buyerName": {"S": buyer_name}, "buyerEmail": {"S": buyer_email}, "buyerPhone": {"S": buyer_phone}, "status": {"S": status}, "snapshotJson": {"S": json.dumps(snapshot, separators=(",", ":"))}, "paymentReference": {"S": ""}, "accessTokenDigest": {"S": _digest(access_token)}, "createdAtEpoch": {"N": str(now)}, "updatedAtEpoch": {"N": str(now)}, "G1PK": {"S": f"MERCH#LISTING#{listing_id}#ORDERS"}, "G1SK": {"S": f"{now:013d}#{order_id}"}}


def _payment_snapshot(listing: dict[str, Any], amount: int) -> dict[str, Any] | None:
    if amount <= 0 or _text(listing, "paymentMethod") != "DIRECT_UPI":
        return None
    upi = _optional_text(listing, "upiId")
    if not upi:
        raise RegistrationUnavailable("organizer payment details are not configured")
    uri = f"upi://pay?pa={upi}&pn={_optional_text(listing, 'payeeName') or 'SportPass organizer'}&am={amount / 100:.2f}&cu=INR"
    qr = qrcode.make(uri)
    output = BytesIO()
    qr.save(output, format="PNG")
    return {"upiUri": uri, "qrDataUrl": "data:image/png;base64," + base64.b64encode(output.getvalue()).decode("ascii"), "amountPaise": amount}


def _upload_image(client: Any, table: str, listing: dict[str, Any], query: dict[str, str], event: dict[str, Any]) -> dict[str, Any]:
    product_id = query.get("product_id") or None
    kind = query.get("kind", "product")
    if kind not in {"product", "size"}:
        raise ValueError("kind is invalid")
    content_type, filename, payload = _multipart_file(event)
    image_id = uuid.uuid4().hex
    catalog = _catalog_from_item(listing)
    product = next((candidate for candidate in catalog["products"] if candidate.get("id") == product_id), None) if product_id else None
    if product_id and product is None:
        raise ValueError("Save this product before uploading images")
    if product is not None and kind == "product" and len(product.get("image_ids", [])) >= 8:
        raise ValueError("A product can have up to 8 photos")
    if product is not None:
        if kind == "size":
            product["size_chart_image_id"] = image_id
        else:
            product.setdefault("image_ids", []).append(image_id)
    images = _json(listing, "imagesJson", {})
    images[image_id] = {"key": f"{_text(listing, 'organizationId')}/{_text(listing, 'listingId')}/{image_id}-{filename}", "contentType": content_type}
    bucket = _required_environment("MERCHANDISE_BUCKET")
    import boto3
    s3 = boto3.client("s3")
    key = images[image_id]["key"]
    try:
        s3.put_object(Bucket=bucket, Key=key, Body=payload, ContentType=content_type, ServerSideEncryption="AES256")
        version = _number(listing, "version")
        client.update_item(
            TableName=table,
            Key={"PK": listing["PK"], "SK": listing["SK"]},
            UpdateExpression="SET imagesJson = :images, catalogJson = :catalog, #version = :next, updatedAtEpoch = :now",
            ConditionExpression="#version = :version",
            ExpressionAttributeNames={"#version": "version"},
            ExpressionAttributeValues={":images": {"S": json.dumps(images, separators=(",", ":"))}, ":catalog": {"S": json.dumps(catalog, separators=(",", ":"))}, ":next": {"N": str(version + 1)}, ":version": {"N": str(version)}, ":now": {"N": str(int(time.time()))}},
        )
        updated = _required_listing(client, table, _text(listing, "listingId"))
        if _text(updated, "status") == "published":
            _put_public_projection(client, table, updated)
        return {"id": image_id, "url": _image_url(s3, bucket, images[image_id])}
    except Exception:
        try:
            s3.delete_object(Bucket=bucket, Key=key)
        except Exception:
            pass
        raise


def _multipart_file(event: dict[str, Any]) -> tuple[str, str, bytes]:
    headers = event.get("headers") if isinstance(event.get("headers"), dict) else {}
    content_type = next((str(value) for key, value in headers.items() if isinstance(key, str) and key.lower() == "content-type" and value), "")
    if not content_type.lower().startswith("multipart/form-data"):
        raise ValueError("multipart image upload is required")
    raw = event.get("body")
    if not isinstance(raw, str) or not raw:
        raise ValueError("image upload is empty")
    try:
        payload = base64.b64decode(raw, validate=True) if event.get("isBase64Encoded") is True else raw.encode("utf-8")
        message = BytesParser(policy=email_default).parsebytes((f"Content-Type: {content_type}\r\nMIME-Version: 1.0\r\n\r\n").encode("utf-8") + payload)
    except (ValueError, TypeError) as error:
        raise ValueError("image upload is invalid") from error
    for part in message.iter_attachments():
        filename = part.get_filename()
        body = part.get_payload(decode=True)
        part_type = part.get_content_type()
        if not filename or not isinstance(body, bytes):
            continue
        if part_type not in {"image/jpeg", "image/png", "image/webp"}:
            raise ValueError("Only JPEG, PNG, and WebP images are supported")
        if len(body) > 5 * 1024 * 1024:
            raise ValueError("Image must be 5 MB or smaller")
        if not ((part_type == "image/jpeg" and body.startswith(b"\xff\xd8\xff")) or (part_type == "image/png" and body.startswith(b"\x89PNG\r\n\x1a\n")) or (part_type == "image/webp" and body.startswith(b"RIFF") and body[8:12] == b"WEBP")):
            raise ValueError("Image content does not match its declared type")
        safe_name = "".join(character for character in filename if character.isalnum() or character in {".", "-", "_"})[:120] or "image"
        return part_type, safe_name, body
    raise ValueError("An image file is required")


def _image_url(client: Any, bucket: str, image: Any) -> str:
    if isinstance(image, dict):
        key = image.get("key")
    else:
        key = image
    if not isinstance(key, str) or not key:
        return ""
    return client.generate_presigned_url("get_object", Params={"Bucket": bucket, "Key": key}, ExpiresIn=3600)


def _listing_view(item: dict[str, Any], public: bool = False, client: Any | None = None) -> dict[str, Any]:
    catalog = _catalog_from_item(item)
    images = _json(item, "imagesJson", {})
    if client is not None and images:
        bucket = os.environ.get("MERCHANDISE_BUCKET")
        if bucket:
            images = {image_id: _image_url(client, bucket, image) for image_id, image in images.items()}
    has_orders = False
    if client is not None:
        try:
            response = client.query(
                TableName=os.environ.get("CORE_TABLE_NAME", ""),
                IndexName="OwnerIndex",
                KeyConditionExpression="#g1pk = :g1pk",
                ExpressionAttributeNames={"#g1pk": "G1PK", "#pk": "PK"},
                ExpressionAttributeValues={":g1pk": {"S": f"MERCH#LISTING#{_text(item, 'listingId')}#ORDERS"}},
                Limit=1,
                ProjectionExpression="#pk",
            )
            has_orders = bool(response.get("Items")) if isinstance(response, dict) else False
        except Exception:
            # Listing reads must remain available if a legacy table lacks the
            # optional order index. The order list remains authoritative.
            has_orders = False
    view = {"id": _text(item, "listingId"), "organization_id": _text(item, "organizationId"), "name": _text(item, "name"), "description": _optional_text(item, "description") or "", "status": _text(item, "status"), "payment_method": _text(item, "paymentMethod"), "fee_bearer": _text(item, "feeBearer"), "upi_id": _optional_text(item, "upiId") or "", "payee_name": _optional_text(item, "payeeName") or "", "catalog": catalog, "images": images, "has_orders": has_orders}
    profile = None
    # Public and organizer views share the same response contract. The caller
    # can still render the storefront without requiring a second profile read.
    return view


def _order_view(item: dict[str, Any]) -> dict[str, Any]:
    snapshot = _json(item, "snapshotJson", {})
    return {"id": _text(item, "orderId"), "buyer_name": _text(item, "buyerName"), "buyer_email": _optional_text(item, "buyerEmail") or "", "buyer_phone": _text(item, "buyerPhone"), "status": _text(item, "status"), "payment_reference": _optional_text(item, "paymentReference") or None, "snapshot": snapshot}


def _catalog(value: Any) -> dict[str, Any]:
    if not isinstance(value, dict):
        raise ValueError("catalog is required")
    products = value.get("products")
    if not isinstance(products, list) or len(products) > 100:
        raise ValueError("catalog products are invalid")
    normalized = deepcopy(value)
    normalized["listing_type"] = "products"
    normalized["max_units_per_order"] = max(1, min(100, _integer(value.get("max_units_per_order", 10), "max_units_per_order", 1)))
    normalized["fulfillment"] = value.get("fulfillment", "pickup") if value.get("fulfillment", "pickup") in {"pickup", "home_delivery"} else "pickup"
    normalized["delivery_address_required"] = bool(value.get("delivery_address_required", False))
    normalized["pickup_instructions"] = value.get("pickup_instructions", "") if isinstance(value.get("pickup_instructions", ""), str) else ""
    for product in normalized["products"]:
        if not isinstance(product, dict) or not isinstance(product.get("id"), str) or not isinstance(product.get("name"), str) or not isinstance(product.get("variants"), list):
            raise ValueError("product is invalid")
        product.setdefault("active", True)
        product.setdefault("image_ids", [])
        product.setdefault("size_chart_image_id", None)
        product.setdefault("customization_label", None)
        for variant in product["variants"]:
            if not isinstance(variant, dict) or not isinstance(variant.get("id"), str) or not isinstance(variant.get("label"), str):
                raise ValueError("product option is invalid")
            variant["price_paise"] = _integer(variant.get("price_paise", 0), "price_paise", 0)
            variant["stock"] = _integer(variant.get("stock", 0), "stock", 0)
            variant.setdefault("options", {})
    return normalized


def _catalog_from_item(item: dict[str, Any]) -> dict[str, Any]:
    return _json(item, "catalogJson", {"products": [], "max_units_per_order": 10, "fulfillment": "pickup", "pickup_instructions": ""})


def _json(item: dict[str, Any], name: str, default: Any) -> Any:
    value = item.get(name)
    raw = value.get("S") if isinstance(value, dict) else None
    if not isinstance(raw, str):
        return deepcopy(default)
    try:
        return json.loads(raw)
    except json.JSONDecodeError:
        return deepcopy(default)


def _get(client: Any, table: str, key: dict[str, str]) -> dict[str, Any] | None:
    response = client.get_item(TableName=table, Key=_typed_key(key), ConsistentRead=True)
    item = response.get("Item") if isinstance(response, dict) else None
    return item if isinstance(item, dict) else None


def _typed_key(key: dict[str, str]) -> dict[str, dict[str, str]]:
    return {name: {"S": value} for name, value in key.items()}


def _text(item: dict[str, Any], name: str) -> str:
    value = _optional_text(item, name)
    if value is None:
        raise RegistrationUnavailable(f"record is missing {name}")
    return value


def _optional_text(item: dict[str, Any], name: str) -> str | None:
    value = item.get(name)
    return value.get("S") if isinstance(value, dict) and isinstance(value.get("S"), str) and value["S"] else None


def _optional_number(item: dict[str, Any], name: str) -> int | None:
    value = item.get(name)
    if not isinstance(value, dict) or value.get("N") is None:
        return None
    try:
        return int(value["N"])
    except (TypeError, ValueError) as error:
        raise RegistrationUnavailable(f"record has invalid {name}") from error


def _number(item: dict[str, Any], name: str) -> int:
    value = item.get(name)
    try:
        return int(value["N"])
    except (KeyError, TypeError, ValueError) as error:
        raise RegistrationUnavailable(f"record is missing {name}") from error


def _number_or_default(item: dict[str, Any] | None, name: str, default: int = 0) -> int:
    if not item:
        return default
    value = _optional_number(item, name)
    return default if value is None else value


def _integer(value: Any, name: str, minimum: int) -> int:
    if isinstance(value, bool):
        raise ValueError(f"{name} is invalid")
    try:
        parsed = int(value)
    except (TypeError, ValueError) as error:
        raise ValueError(f"{name} is invalid") from error
    if parsed < minimum:
        raise ValueError(f"{name} is invalid")
    return parsed


def _bounded(value: Any, name: str, minimum: int, maximum: int) -> str:
    if not isinstance(value, str):
        raise ValueError(f"{name} is invalid")
    value = value.strip()
    if not minimum <= len(value) <= maximum:
        raise ValueError(f"{name} is invalid")
    return value


def _fee_bearer(value: Any) -> str:
    if value not in {"ORGANIZER", "PARTICIPANT"}:
        raise ValueError("fee_bearer is invalid")
    return value


def _payment_method(value: Any) -> str:
    if value not in {"DIRECT_UPI", "CASHFREE_PLATFORM"}:
        raise ValueError("payment_method is invalid")
    return value


def _platform_fee(amount: int) -> int:
    return max(2000, (amount * 400 + 9999) // 10000) if amount else 0


def _catalog_value(catalog: dict[str, Any], name: str, default: str) -> str:
    value = catalog.get(name)
    return value if isinstance(value, str) and value else default


def _digest(value: str) -> str:
    return sha256(value.encode("utf-8")).hexdigest()


def _json_body(event: dict[str, Any]) -> dict[str, Any]:
    raw = event.get("body")
    if not isinstance(raw, str) or not raw:
        raise ValueError("request body is required")
    if event.get("isBase64Encoded") is True:
        raw = base64.b64decode(raw).decode("utf-8")
    body = json.loads(raw)
    if not isinstance(body, dict):
        raise ValueError("request body must be an object")
    return body


def _query(event: dict[str, Any]) -> dict[str, str]:
    raw = event.get("queryStringParameters")
    return {str(key): str(value) for key, value in raw.items() if value is not None} if isinstance(raw, dict) else {}


def _query_integer(query: dict[str, str], name: str, minimum: int) -> int:
    raw = query.get(name)
    if raw is None:
        return minimum
    return _integer(raw, name, minimum)


def _path(event: dict[str, Any], name: str) -> str:
    parameters = event.get("pathParameters")
    if not isinstance(parameters, dict):
        raise ValueError("request path is required")
    return _bounded(parameters.get(name), name, 1, 160)


def _required_environment(name: str) -> str:
    value = os.environ.get(name)
    if not value:
        raise RuntimeError(f"missing required environment setting: {name}")
    return value


def _domain_error(error: Exception, request_id: str) -> dict[str, Any]:
    if isinstance(error, PermissionError):
        if str(error) in {"authentication required", "authenticated subject is invalid"}:
            return _response(401, {"code": "authentication_required", "message": "Authentication required"}, request_id)
        return _response(403, {"code": "access_denied", "message": str(error)}, request_id)
    return _response(422, {"code": "invalid_request", "message": str(error)}, request_id)


def _response(status_code: int, body: dict[str, Any], request_id: str) -> dict[str, Any]:
    return {"statusCode": status_code, "headers": {"content-type": "application/json", "cache-control": "private, no-store", "x-request-id": request_id}, "body": json.dumps(body, separators=(",", ":"))}


def _request_id(event: dict[str, Any], context: Any) -> str:
    request_context = event.get("requestContext")
    if isinstance(request_context, dict) and isinstance(request_context.get("requestId"), str):
        return request_context["requestId"]
    request_id = getattr(context, "aws_request_id", None)
    return request_id if isinstance(request_id, str) else uuid.uuid4().hex
