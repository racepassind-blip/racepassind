"""Merchandise collections and recorded transfers, separate from event balances."""
from sqlalchemy import select
from models import CheckoutPayment, CheckoutReceipt, ProductOrder, ProductListing, Refund, MerchandiseSettlement, CashfreePaymentResolution


def report(db, *, organization_ids, environment="production", listing_id=None):
    listings = db.scalars(select(ProductListing).where(ProductListing.organization_id.in_(organization_ids))).all()
    selected = [row for row in listings if listing_id is None or row.id == listing_id]
    ids = [row.id for row in selected]
    names = {row.id: row.name for row in selected}
    orders = db.execute(select(ProductOrder, CheckoutPayment).join(CheckoutPayment,
        CheckoutPayment.product_order_id == ProductOrder.id).where(ProductOrder.listing_id.in_(ids),
        CheckoutPayment.mode == "CASHFREE_PLATFORM", CheckoutPayment.currency == "INR", CheckoutPayment.provider_environment == environment)).all()
    items = []
    payable = reserved = 0
    for order, payment in orders:
        receipt = db.scalar(select(CheckoutReceipt).where(CheckoutReceipt.checkout_payment_id == payment.id,
            CheckoutReceipt.disposition == "confirmed", CheckoutReceipt.provider == "cashfree",
            CheckoutReceipt.account == payment.provider_account, CheckoutReceipt.environment == environment,
            CheckoutReceipt.amount_paise == payment.amount_paise))
        refunds = db.scalars(select(Refund).where(Refund.product_order_id == order.id,
            Refund.payment_provider == "CASHFREE", Refund.is_manual_refund.is_(False))).all()
        completed = sum(int(r.approved_refund_amount or 0) for r in refunds if r.status == "REFUNDED")
        fee_returned = sum(int(r.platform_fee_refund_amount or 0) for r in refunds if r.status == "REFUNDED")
        pending = sum(int(r.approved_refund_amount or r.requested_refund_amount or 0) for r in refunds
                      if r.status in {"REQUESTED", "APPROVED", "PROCESSING", "REFUND_SENT"})
        resolution = db.scalar(select(CashfreePaymentResolution).where(CashfreePaymentResolution.checkout_payment_id == payment.id))
        if resolution and resolution.status == "REFUNDED":
            completed = resolution.amount_paise
        if receipt:
            payable += payment.amount_paise - payment.fee_paise - completed + fee_returned
            reserved += pending
        items.append({"id": str(order.id), "storefront": names[order.listing_id], "buyer": order.buyer_name,
            "status": "refund_in_progress" if pending or (resolution and resolution.status == "PENDING") else "refunded" if completed >= payment.amount_paise else "partially_refunded" if completed else payment.status,
            "amountPaise": payment.amount_paise, "feePaise": payment.fee_paise,
            "refundPaise": completed, "verified": receipt is not None, "createdAt": order.created_at})
    payouts = db.scalars(select(MerchandiseSettlement).where(MerchandiseSettlement.listing_id.in_(ids))
                         .order_by(MerchandiseSettlement.created_at.desc())).all() if environment == "production" else []
    paid = sum(row.amount_paise for row in payouts)
    return {"stores": [{"id": str(row.id), "name": row.name} for row in listings], "items": items,
        "summary": {"payablePaise": payable if environment == "production" else 0, "paidPaise": paid,
                    "outstandingPaise": payable - paid if environment == "production" else 0,
                    "availablePaise": max(0, payable - paid - reserved) if environment == "production" else 0},
        "payouts": [{"id": str(row.id), "storefront": names[row.listing_id], "amountPaise": row.amount_paise,
                     "reference": row.reference_number, "createdAt": row.created_at} for row in payouts]}
