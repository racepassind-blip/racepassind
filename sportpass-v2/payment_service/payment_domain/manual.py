"""Product-neutral manual payment evidence contract; no provider success implied."""

from dataclasses import dataclass, asdict
import hashlib
import json

from .contracts import _require_text
from .errors import InvalidPaymentCommand


@dataclass(frozen=True, slots=True)
class RecordManualPayment:
    product_id: str
    tenant_id: str
    payment_id: str
    reference_type: str
    reference_id: str
    amount_paise: int
    currency: str
    provider: str
    external_reference: str
    verified_by: str
    evidence_reference: str
    verified_at_epoch: int
    idempotency_key: str

    def __post_init__(self) -> None:
        for name, value in asdict(self).items():
            if name not in ('amount_paise', 'verified_at_epoch'):
                _require_text(name, value, 1, 256)
        if type(self.amount_paise) is not int or self.amount_paise <= 0:
            raise InvalidPaymentCommand('amount must be positive integer paise')
        if type(self.verified_at_epoch) is not int or self.verified_at_epoch < 0:
            raise InvalidPaymentCommand('invalid verification timestamp')
        if self.currency != 'INR':
            raise InvalidPaymentCommand('only INR is currently enabled')
        if not 16 <= len(self.idempotency_key) <= 128:
            raise InvalidPaymentCommand('invalid idempotency key length')

    @property
    def external_claim_key(self) -> str:
        # Intentionally excludes tenant/product: one reference cannot fund two stores.
        encoded = json.dumps([self.provider, self.external_reference], separators=(',', ':'))
        return 'EXTERNAL#' + hashlib.sha256(encoded.encode()).hexdigest()

    @property
    def payload_digest(self) -> str:
        data = asdict(self)
        del data['idempotency_key']
        return hashlib.sha256(json.dumps(data, sort_keys=True, separators=(',', ':')).encode()).hexdigest()


def manual_payment_transaction(command: RecordManualPayment, table_name: str) -> dict:
    """Atomic evidence, global reference claim and outbox; adapter must authorize first.

    No TTL on the claim. Replay must strongly read it and compare its digest.
    Consumers allocate the receipt to invoices/subscriptions in their own domain.
    """
    receipt_key = 'PAYMENT#' + hashlib.sha256(json.dumps([
        command.product_id, command.tenant_id, command.payment_id
    ]).encode()).hexdigest()
    fields = {k: ({'N': str(v)} if type(v) is int else {'S': v})
              for k, v in asdict(command).items() if k != 'idempotency_key'}
    fields['payloadDigest'] = {'S': command.payload_digest}
    actions = []
    for key, kind in ((command.external_claim_key, 'ExternalReferenceClaim'),
                      (receipt_key, 'ManualPaymentVerified'),
                      (receipt_key + '#OUTBOX', 'ManualPaymentVerifiedIntent')):
        actions.append({'Put': {'TableName': table_name,
            'Item': {'PK': {'S': key}, 'SK': {'S': 'META'},
                     'entityType': {'S': kind}, **fields},
            'ConditionExpression': 'attribute_not_exists(PK)'}})
    return {'TransactItems': actions}
