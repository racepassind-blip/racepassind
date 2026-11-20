from dataclasses import replace
import pytest
from payment_service.payment_domain.manual import RecordManualPayment, manual_payment_transaction
from payment_service.payment_domain.errors import InvalidPaymentCommand


def command():
    return RecordManualPayment('servicehub', 'store-1', 'pay-1', 'invoice',
        'invoice-1', 10000, 'INR', 'bank-transfer', 'utr-1', 'admin-1',
        'evidence-1', 1700000000, 'manual-key-123456')


def test_reference_claim_spans_products_and_stores():
    first = command()
    other = replace(first, product_id='another-product', tenant_id='store-2')
    assert first.external_claim_key == other.external_claim_key
    assert first.payload_digest != other.payload_digest
    tx = manual_payment_transaction(first, 'payments')
    assert len(tx['TransactItems']) == 3
    assert all(a['Put']['ConditionExpression'] for a in tx['TransactItems'])


@pytest.mark.parametrize('amount', [True, 1.5, 0, -1])
def test_manual_money_is_strict(amount):
    with pytest.raises(InvalidPaymentCommand):
        replace(command(), amount_paise=amount)
