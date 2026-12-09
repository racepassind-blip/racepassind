from __future__ import annotations

import base64
import hashlib
import hmac
import json
import sys
from types import SimpleNamespace

from payment_service.handlers.webhook import handler


def test_webhook_handler_queues_only_normalized_evidence(monkeypatch) -> None:
    secret = "secret-1"
    monkeypatch.setenv("CASHFREE_ENVIRONMENT", "sandbox")
    monkeypatch.setenv("CASHFREE_CLIENT_ID", "client-1")
    monkeypatch.setenv("CASHFREE_CLIENT_SECRET", secret)
    monkeypatch.setenv("PAYMENTS_TABLE_NAME", "payments")
    monkeypatch.setenv("PAYMENT_WEBHOOK_QUEUE_URL", "https://sqs.example/queue")
    # The deployment workflow supplies a Secrets Manager name globally. This
    # unit test supplies the provider credentials directly and must not call
    # AWS while exercising signature verification.
    monkeypatch.delenv("CASHFREE_SECRET_NAME", raising=False)
    body = json.dumps(
        {
            "type": "PAYMENT_SUCCESS_WEBHOOK",
            "data": {
                "order": {"order_id": "sp_payment-1"},
                "payment": {
                    "cf_payment_id": "cf-1",
                    "order_id": "sp_payment-1",
                    "payment_status": "SUCCESS",
                    "payment_amount": 10,
                    "payment_currency": "INR",
                },
            },
        },
        separators=(",", ":"),
    ).encode()
    timestamp = "1700000000000"
    signature = base64.b64encode(hmac.new(secret.encode(), timestamp.encode() + body, hashlib.sha256).digest()).decode()
    sent = []

    class _SQS:
        def send_message(self, **kwargs):
            sent.append(kwargs)

    class _DynamoDB:
        def put_item(self, **kwargs):
            self.item = kwargs["Item"]

        def update_item(self, **kwargs):
            return {}

    clients = {"sqs": _SQS(), "dynamodb": _DynamoDB()}
    monkeypatch.setitem(sys.modules, "boto3", SimpleNamespace(client=lambda name: clients[name]))
    result = handler(
        {
            "pathParameters": {"provider": "cashfree"},
            "headers": {
                "x-webhook-timestamp": timestamp,
                "x-webhook-signature": signature,
            },
            "body": base64.b64encode(body).decode(),
            "isBase64Encoded": True,
        },
        None,
    )

    assert result["statusCode"] == 200
    queued = json.loads(sent[0]["MessageBody"])
    assert queued["event_type"] == "capture"
    assert "raw_body" not in queued
    assert queued["capture"]["amount_paise"] == 1000
