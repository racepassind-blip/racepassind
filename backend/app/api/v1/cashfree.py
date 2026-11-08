"""Cashfree checkout and webhook ingress; browser data is never payment evidence."""
from __future__ import annotations

import json
import hashlib
import logging
import datetime as dt
from urllib.parse import urlencode
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Request, Query
from pydantic import BaseModel, Field, ConfigDict
from sqlalchemy.orm import Session
from sqlalchemy import select, func, or_
from sqlalchemy.exc import IntegrityError
from typing import Literal

from app.api.deps import get_client_ip, require_csrf, require_roles
from app.config import get_settings
from app.schemas.refunds import CashfreeRefundLinkIn
from app.services.cashfree_gateway import CashfreeGateway, ProviderUnavailable
from app.services.cashfree_registration_service import payment_for_token, reconcile_order, start_checkout
from app.services.cashfree_refunds import reconcile_cashfree_refund
from db import get_db
from models import CashfreePaymentResolution, CashfreeWebhookDelivery, CheckoutPayment, CheckoutReceipt, Event, Organization, OrderItem, ProductListing, ProductOrder, Registration, Refund, User, REFUND_STATUS_APPROVED, PAYMENT_PROVIDER_CASHFREE
from app.services.audit_service import audit_history, record_audit
from app.services.rate_limit_service import RateLimitExceeded, enforce_payment_poll_limit

router = APIRouter()
logger = logging.getLogger(__name__)


@router.get("/admin/cashfree/payments/{payment_id}/history")
def payment_history(payment_id: UUID, _=Depends(require_roles("admin")), db: Session = Depends(get_db)):
    if db.get(CheckoutPayment, payment_id) is None:
        raise HTTPException(404, "Payment not found")
    return {"items": audit_history(db, resource_type="checkout_payment", resource_id=payment_id)}


@router.get("/admin/refunds/{refund_id}/history")
def refund_history(refund_id: UUID, _=Depends(require_roles("admin")), db: Session = Depends(get_db)):
    if db.get(Refund, refund_id) is None:
        raise HTTPException(404, "Refund not found")
    return {"items": audit_history(db, resource_type="refund", resource_id=refund_id)}


@router.get("/admin/cashfree/payment-reviews")
def payment_reviews(search: str = Query(default="", max_length=160), page: int = Query(default=1, ge=1),
                    include_resolved: bool = False, _=Depends(require_roles("admin")), db: Session = Depends(get_db)):
    query = (select(CheckoutPayment, Event.name, Organization.name)
        .outerjoin(OrderItem, OrderItem.order_id == CheckoutPayment.event_order_id)
        .outerjoin(Registration, Registration.id == OrderItem.registration_id)
        .outerjoin(Event, Event.id == Registration.event_id)
        .outerjoin(ProductOrder, ProductOrder.id == CheckoutPayment.product_order_id)
        .outerjoin(ProductListing, ProductListing.id == ProductOrder.listing_id)
        .join(Organization, Organization.id == func.coalesce(Event.organization_id, ProductListing.organization_id))
        .outerjoin(CashfreePaymentResolution, CashfreePaymentResolution.checkout_payment_id == CheckoutPayment.id)
        .where(CheckoutPayment.mode == "CASHFREE_PLATFORM"))
    query = query.where(or_(CheckoutPayment.status == "paid_needs_review", CashfreePaymentResolution.id.is_not(None))
                        if include_resolved else CheckoutPayment.status == "paid_needs_review")
    if search.strip():
        term = f"%{search.strip()}%"
        query = query.where(or_(Event.name.ilike(term), ProductListing.name.ilike(term), Organization.name.ilike(term), CheckoutPayment.provider_order_id.ilike(term)))
    query = query.distinct()
    total = db.scalar(select(func.count()).select_from(query.subquery()))
    rows = db.execute(query.order_by(CheckoutPayment.created_at.desc(), CheckoutPayment.id).offset((page - 1) * 20).limit(20)).all()
    items = []
    for payment, event_name, organizer_name in rows:
        resolution = db.scalar(select(CashfreePaymentResolution).where(CashfreePaymentResolution.checkout_payment_id == payment.id))
        actor = db.get(User, resolution.initiated_by) if resolution else None
        items.append({"id": str(payment.id), "orderId": str(payment.event_order_id or payment.product_order_id),
            "kind": "merchandise" if payment.product_order_id else "event",
            "eventName": event_name or "Merchandise order", "organizerName": organizer_name, "amountPaise": payment.amount_paise,
            "providerOrderId": payment.provider_order_id, "environment": payment.provider_environment,
            "status": resolution.status if resolution else "NEEDS_DECISION", "createdAt": payment.created_at,
            "resolution": {"action": resolution.action, "reason": resolution.reason,
                "initiatedBy": actor.name if actor else str(resolution.initiated_by),
                "createdAt": resolution.created_at, "completedAt": resolution.completed_at,
                "providerRefundId": resolution.provider_refund_id, "providerStatus": resolution.provider_status} if resolution else None,
            "history": audit_history(db, resource_type="checkout_payment", resource_id=payment.id)})
    return {"items": items, "total": total, "page": page, "pageSize": 20}


class PaymentResolutionIn(BaseModel):
    action: Literal["FULFILL", "REFUND"]
    reason: str = Field(min_length=5, max_length=1000)


class ProductRefundIn(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True, extra="forbid")
    amount_paise: int = Field(gt=0)
    reason: str = Field(min_length=5, max_length=1000)


@router.post("/admin/cashfree/product-orders/{order_id}/refund")
def create_product_cashfree_refund(order_id: UUID, payload: ProductRefundIn,
                                   user=Depends(require_roles("admin")),
                                   _: None = Depends(require_csrf), db: Session = Depends(get_db)):
    candidate = db.get(ProductOrder, order_id)
    if candidate is not None:
        db.scalar(select(ProductListing).where(ProductListing.id == candidate.listing_id).with_for_update())
    order = db.scalar(select(ProductOrder).where(ProductOrder.id == order_id).with_for_update()
                      .execution_options(populate_existing=True))
    if order is None:
        raise HTTPException(404, "Product order not found")
    payment = db.scalar(select(CheckoutPayment).where(CheckoutPayment.product_order_id == order.id)
                        .with_for_update().execution_options(populate_existing=True))
    listing = db.get(ProductListing, order.listing_id)
    if payment is None or listing is None or payment.mode != "CASHFREE_PLATFORM" or payment.status != "successful":
        raise HTTPException(422, "This order does not have a verified Cashfree payment")
    if payload.amount_paise > payment.amount_paise:
        raise HTTPException(422, "Refund cannot exceed the verified payment amount")
    if db.scalar(select(Refund.id).where(Refund.product_order_id == order.id)):
        raise HTTPException(409, "A refund already exists for this product order")
    refund = Refund(product_order_id=order.id, organizer_id=listing.organization_id,
        payment_provider=PAYMENT_PROVIDER_CASHFREE, payment_method="cashfree", is_manual_refund=False,
        original_total_paid=payment.amount_paise, original_registration_amount=payment.amount_paise,
        original_platform_fee=payment.fee_paise, requested_refund_amount=payload.amount_paise,
        approved_refund_amount=payload.amount_paise, platform_fee_refund_amount=0,
        refund_reason=payload.reason, status=REFUND_STATUS_APPROVED,
        requested_at=dt.datetime.now(dt.timezone.utc), reviewed_at=dt.datetime.now(dt.timezone.utc),
        approved_at=dt.datetime.now(dt.timezone.utc))
    db.add(refund)
    db.flush()
    record_audit(db, actor_user_id=user.id, action="refund_approved",
        resource_type="refund", resource_id=refund.id,
        metadata={"productOrderId": str(order.id), "approvedAmountPaise": payload.amount_paise,
                  "reason": payload.reason, "fromStatus": None, "toStatus": REFUND_STATUS_APPROVED})
    db.commit()
    db.refresh(refund)
    return {"refundId": str(refund.id), "status": refund.status, "amountPaise": refund.approved_refund_amount}


@router.post("/admin/cashfree/payment-reviews/{payment_id}/resolve")
def resolve_payment_review(payment_id: UUID, payload: PaymentResolutionIn, user=Depends(require_roles("admin")),
                           _: None = Depends(require_csrf), db: Session = Depends(get_db)):
    from app.services.cashfree_payment_review import resolve_payment
    try:
        return {"status": resolve_payment(db, payment_id=payment_id, action=payload.action,
                                         reason=payload.reason, actor_user_id=user.id)}
    except ProviderUnavailable as exc:
        db.rollback()
        raise HTTPException(503, "Payment provider is temporarily unavailable") from exc
    except ValueError as exc:
        db.rollback()
        raise HTTPException(422, str(exc)) from exc


@router.post("/admin/cashfree/payment-reviews/{payment_id}/reconcile")
def reconcile_payment_review(payment_id: UUID, user=Depends(require_roles("admin")),
                             _: None = Depends(require_csrf), db: Session = Depends(get_db)):
    from app.services.cashfree_payment_review import reconcile_review_refund
    try:
        return {"status": reconcile_review_refund(db, payment_id=payment_id, actor_user_id=user.id)}
    except ProviderUnavailable as exc:
        db.rollback()
        raise HTTPException(503, "Payment provider is temporarily unavailable") from exc
    except ValueError as exc:
        db.rollback()
        raise HTTPException(422, str(exc)) from exc


@router.post("/admin/refunds/{refund_id}/cashfree/process")
def process_cashfree_refund(refund_id: UUID, user=Depends(require_roles("admin")),
                            _: None = Depends(require_csrf), db: Session = Depends(get_db)):
    try:
        return {"providerStatus": reconcile_cashfree_refund(db, refund_id=refund_id,
                                                               initiate=True, actor_user_id=user.id)}
    except ProviderUnavailable as exc:
        db.rollback()
        raise HTTPException(503, detail="Payment provider is temporarily unavailable") from exc
    except ValueError as exc:
        db.rollback()
        raise HTTPException(422, detail=str(exc)) from exc


@router.post("/admin/refunds/{refund_id}/cashfree/link")
def link_cashfree_refund(refund_id: UUID, payload: CashfreeRefundLinkIn,
                         user=Depends(require_roles("admin")),
                         _: None = Depends(require_csrf), db: Session = Depends(get_db)):
    """Link a refund initiated directly in Cashfree without issuing another refund."""
    refund = db.scalar(select(Refund).where(Refund.id == refund_id).with_for_update())
    if refund is None:
        raise HTTPException(404, "Refund not found")
    if refund.payment_provider != PAYMENT_PROVIDER_CASHFREE or refund.is_manual_refund:
        raise HTTPException(422, "This is not a managed Cashfree refund")
    if refund.status == "REFUNDED" or refund.provider_refund_status == "SUCCESS":
        raise HTTPException(409, "This refund is already completed")
    if refund.status != REFUND_STATUS_APPROVED:
        raise HTTPException(422, "Only an approved refund can be linked")

    previous_provider_refund_id = refund.provider_refund_id
    if previous_provider_refund_id and previous_provider_refund_id != payload.provider_refund_id:
        raise HTTPException(409, "An existing refund reference cannot be replaced here. It requires reconciliation before another reference can be recorded.")
    from app.services.cashfree_refunds import _refund_binding
    from app.services.cashfree_gateway import amount_paise
    try:
        gateway = CashfreeGateway()
        checkout = _refund_binding(db, refund, gateway)
        body = gateway.get_refund(checkout.provider_order_id, payload.provider_refund_id, missing_ok=True)
        if (not isinstance(body, dict) or body.get("refund_id") != payload.provider_refund_id
                or body.get("order_id") != checkout.provider_order_id
                or body.get("refund_currency") != "INR"
                or amount_paise(body.get("refund_amount")) != refund.approved_refund_amount):
            raise ValueError("Cashfree refund must match this order and approved amount")
        if body.get("refund_status") not in {"PENDING", "PENDING_APPROVAL", "ONHOLD", "SUCCESS", "REJECTED", "CANCELLED"}:
            raise ValueError("Cashfree returned an unknown refund status")
        if db.scalar(select(Refund.id).where(Refund.id != refund.id, Refund.provider_refund_id == payload.provider_refund_id)):
            raise ValueError("This Cashfree refund is already linked to another record")
    except ProviderUnavailable as exc:
        db.rollback()
        raise HTTPException(503, "Could not verify the existing Cashfree refund") from exc
    except ValueError as exc:
        db.rollback()
        raise HTTPException(422, str(exc)) from exc
    refund.provider_refund_id = payload.provider_refund_id
    refund.provider_refund_status = body["refund_status"] if body["refund_status"] != "SUCCESS" else "PENDING"
    record_audit(
        db,
        actor_user_id=user.id,
        action="cashfree_refund_linked",
        resource_type="refund",
        resource_id=refund.id,
        metadata={
            "providerRefundId": payload.provider_refund_id,
            "previousProviderRefundId": previous_provider_refund_id,
            "source": "external_cashfree_initiation",
        },
    )
    db.commit()
    try:
        reconcile_cashfree_refund(db, refund_id=refund.id, initiate=False, actor_user_id=user.id)
    except ProviderUnavailable:
        db.rollback()
    return {"providerRefundId": payload.provider_refund_id, "status": refund.status}


@router.post("/admin/refunds/{refund_id}/cashfree/reconcile")
def poll_cashfree_refund(refund_id: UUID, user=Depends(require_roles("admin")),
                         _: None = Depends(require_csrf), db: Session = Depends(get_db)):
    try:
        return {"providerStatus": reconcile_cashfree_refund(db, refund_id=refund_id,
                                                               initiate=False, actor_user_id=user.id)}
    except ProviderUnavailable as exc:
        db.rollback()
        raise HTTPException(503, detail="Payment provider is temporarily unavailable") from exc
    except ValueError as exc:
        db.rollback()
        raise HTTPException(422, detail=str(exc)) from exc


@router.get("/cashfree/availability")
def cashfree_availability():
    settings = get_settings()
    return {"enabled": settings.cashfree_ready}


class CheckoutToken(BaseModel):
    confirmation_token: str = Field(min_length=16, max_length=256)


@router.post("/registrations/cashfree/session")
def cashfree_session(payload: CheckoutToken, request: Request, _: None = Depends(require_csrf), db: Session = Depends(get_db)):
    try:
        enforce_payment_poll_limit(db, token=payload.confirmation_token, client_ip=get_client_ip(request))
        db.commit()
        payment, registration = payment_for_token(db, payload.confirmation_token)
        origin = get_settings().frontend_origins[0]
        return_query = urlencode({"confirmation_token": payload.confirmation_token, "cashfree_return": "1"})
        result = start_checkout(db, token=payload.confirmation_token,
                                return_url=f"{origin}/checkout/{registration.event_id}?{return_query}")
        return result
    except ProviderUnavailable as exc:
        db.rollback()
        raise HTTPException(503, detail="Payment provider is temporarily unavailable") from exc
    except RateLimitExceeded as exc:
        db.rollback()
        raise HTTPException(429, detail=str(exc), headers={"Retry-After": str(exc.retry_after_seconds)}) from exc
    except ValueError as exc:
        db.rollback()
        raise HTTPException(422, detail=str(exc)) from exc


@router.post("/registrations/cashfree/status")
def cashfree_status(payload: CheckoutToken, request: Request, _: None = Depends(require_csrf), db: Session = Depends(get_db)):
    try:
        enforce_payment_poll_limit(db, token=payload.confirmation_token, client_ip=get_client_ip(request))
        db.commit()
        payment, _ = payment_for_token(db, payload.confirmation_token)
        resolution = db.scalar(select(CashfreePaymentResolution).where(CashfreePaymentResolution.checkout_payment_id == payment.id))
        if resolution and resolution.action == "REFUND":
            return {"status": {"PENDING": "refund_pending", "NEEDS_REVIEW": "refund_needs_review", "REFUNDED": "refunded"}[resolution.status]}
        if payment.status == "awaiting" and payment.provider_order_id:
            provider_state = CashfreeGateway().payment_state(payment)
            if provider_state == "successful":
                reconcile_order(db, provider_order_id=payment.provider_order_id)
            else:
                return {"status": provider_state}
        db.refresh(payment)
        return {"status": payment.status}
    except ProviderUnavailable as exc:
        db.rollback()
        logger.warning("cashfree_status_unavailable payment_id=%s reason=%s", payment.id, str(exc))
        # A provider timeout is not evidence of a failed payment. Keep the
        # checkout in an unknown state and let the recovery worker/webhook
        # reconcile it later. Returning a participant-safe state also lets
        # the browser offer a retry without inviting a second charge.
        return {"status": "verification_pending", "retryable": True}
    except RateLimitExceeded as exc:
        db.rollback()
        raise HTTPException(429, detail=str(exc), headers={"Retry-After": str(exc.retry_after_seconds)}) from exc
    except ValueError as exc:
        db.rollback()
        raise HTTPException(422, detail=str(exc)) from exc


@router.post("/webhooks/cashfree")
async def cashfree_webhook(request: Request, db: Session = Depends(get_db)):
    raw = await request.body()
    try:
        CashfreeGateway().verify_webhook(raw, request.headers.get("x-webhook-timestamp"),
                                         request.headers.get("x-webhook-signature"))
    except ProviderUnavailable as exc:
        raise HTTPException(401, detail="Webhook verification failed") from exc
    try:
        body = json.loads(raw)
        if not isinstance(body, dict):
            raise ValueError("Invalid Cashfree webhook body")
        event_type = body.get("type")
        if event_type not in {"PAYMENT_SUCCESS_WEBHOOK", "PAYMENT_FAILED_WEBHOOK", "PAYMENT_USER_DROPPED_WEBHOOK"}:
            return {"accepted": True}
        order_id = body["data"]["order"]["order_id"]
        payment_id = str(body["data"]["payment"]["cf_payment_id"])
        gateway = CashfreeGateway()
        checkout = db.scalar(select(CheckoutPayment).where(
            CheckoutPayment.provider_order_id == order_id,
            CheckoutPayment.provider_account == gateway.account,
            CheckoutPayment.provider_environment == gateway.environment))
        if checkout is None:
            raise ValueError("Unknown provider order")
        delivery_digest = hashlib.sha256(raw).hexdigest()
        existing_delivery = db.get(CashfreeWebhookDelivery, delivery_digest)
        if existing_delivery is not None:
            receipt = db.scalar(select(CheckoutReceipt).where(
                CheckoutReceipt.provider == "cashfree",
                CheckoutReceipt.account == gateway.account,
                CheckoutReceipt.environment == gateway.environment,
                CheckoutReceipt.payment_id == payment_id,
            ))
            if event_type != "PAYMENT_SUCCESS_WEBHOOK" or receipt is not None:
                return {"accepted": True, "duplicate": True, "disposition": receipt.disposition if receipt else None}
        try:
            db.add(CashfreeWebhookDelivery(
                digest=delivery_digest,
                event_type=event_type,
                provider_order_id=order_id,
                provider_payment_id=payment_id,
            ))
            db.flush()
        except IntegrityError:
            db.rollback()
            existing_delivery = db.get(CashfreeWebhookDelivery, delivery_digest)
            if existing_delivery is not None:
                receipt = db.scalar(select(CheckoutReceipt).where(
                    CheckoutReceipt.provider == "cashfree",
                    CheckoutReceipt.account == gateway.account,
                    CheckoutReceipt.environment == gateway.environment,
                    CheckoutReceipt.payment_id == payment_id,
                ))
                if event_type != "PAYMENT_SUCCESS_WEBHOOK" or receipt is not None:
                    return {"accepted": True, "duplicate": True, "disposition": receipt.disposition if receipt else None}
            raise
        # Persist the authenticated delivery before contacting the provider.
        # Keep identifiers only: raw payloads can contain banking/contact data.
        record_audit(db, actor_user_id=None, action="cashfree_webhook_received",
            resource_type="checkout_payment", resource_id=checkout.id,
            metadata={"eventType": event_type, "providerPaymentId": payment_id,
                      "providerStatus": body["data"]["payment"].get("payment_status"),
                      "deliveryDigest": delivery_digest})
        db.commit()
        if event_type != "PAYMENT_SUCCESS_WEBHOOK":
            return {"accepted": True}
        if not order_id or not payment_id or body["data"]["payment"]["payment_status"] != "SUCCESS":
            raise ValueError("Invalid success webhook")
        from app.services.cashfree_registration_service import reconcile_product_order
        product_payment = db.scalar(select(CheckoutPayment.id).where(
            CheckoutPayment.provider_order_id == order_id,
            CheckoutPayment.product_order_id.is_not(None)))
        disposition = (reconcile_product_order(db, provider_order_id=order_id, expected_payment_id=payment_id)
                        if product_payment else reconcile_order(db, provider_order_id=order_id, expected_payment_id=payment_id))
        return {"accepted": True, "disposition": disposition}
    except ProviderUnavailable as exc:
        db.rollback()
        raise HTTPException(503, detail="Payment provider is temporarily unavailable") from exc
    except (KeyError, TypeError, ValueError) as exc:
        db.rollback()
        raise HTTPException(422, detail="Invalid Cashfree payment event") from exc
