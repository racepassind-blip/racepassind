from __future__ import annotations

import json

from payment_service.handlers.webhook_consumer import _process_record


class FakeStore:
    def __init__(self):
        self.capture = None
        self.marked = None

    def apply_capture(self, evidence):
        self.capture = evidence
        return "PaymentCaptured"

    def apply_refund(self, evidence):
        raise AssertionError("refund path was not expected")

    def mark_webhook_processed(self, provider, event_id, status):
        self.marked = (provider, event_id, status)


def test_consumer_rehydrates_capture_evidence_without_raw_payload():
    store = FakeStore()
    _process_record(
        store,
        {
            "body": json.dumps(
                {
                    "provider": "cashfree",
                    "event_id": "event-1",
                    "event_type": "capture",
                    "capture": {
                        "provider_payment_id": "cf-payment-1",
                        "amount_paise": 1000,
                        "currency": "INR",
                        "merchant_account_id": "client-1",
                        "provider_environment": "sandbox",
                        "captured_at_epoch": 1_700_000_001,
                        "provider_order_id": "sp_payment-1",
                    },
                }
            )
        },
    )

    assert store.capture.provider_payment_id == "cf-payment-1"
    assert store.capture.provider_order_id == "sp_payment-1"
    assert store.marked == ("cashfree", "event-1", "PaymentCaptured")
