from uuid import UUID

from fastapi import HTTPException
from sqlalchemy import delete, select, update
from sqlalchemy.orm import Session

from app.services.audit_service import record_audit
from app.services.media_service import object_key_from_reference
from app.services.storage_service import StorageService
from models import (
    AdminBill,
    AllocationHistory,
    BadmintonCategoryScoring,
    Checkin,
    Court,
    CreditTransaction,
    DiscountCode,
    EmailLog,
    Event,
    EventAnnouncement,
    EventCategory,
    EventCheckpoint,
    EventDocument,
    EventPaymentSettings,
    GuardianConsent,
    Match,
    MatchBout,
    OrderItem,
    Payment,
    PrivacyRequest,
    PushSubscription,
    RaceResult,
    Registration,
    RegistrationParticipant,
    Refund,
    TeamMatchScoring,
    Ticket,
    TournamentRound,
    WaitlistEntry,
    WhatsAppMessage,
)


def restore_event_record(db: Session, event: Event, actor_user_id: UUID) -> None:
    event.archived_at = None
    record_audit(
        db,
        actor_user_id=actor_user_id,
        action="event_restored",
        resource_type="event",
        resource_id=event.id,
        metadata={"status": event.status},
    )


def _event_storage_keys(db: Session, event: Event) -> set[str]:
    """Return only storage references owned by this event."""
    keys = {
        key
        for key in (object_key_from_reference(event.banner_url),)
        if key
    }
    keys.update(
        key
        for reference in db.scalars(
            select(EventDocument.file_url).where(EventDocument.event_id == event.id)
        ).all()
        if (key := object_key_from_reference(reference))
    )
    keys.update(
        key
        for key in db.scalars(
            select(EventPaymentSettings.qr_image_object_key).where(
                EventPaymentSettings.event_id == event.id
            )
        ).all()
        if key
    )
    return keys


def _financial_blocker(db: Session, event: Event, registration_ids) -> str | None:
    """Return a stable blocker reason before any deletion side effect."""
    from models import (
        CheckoutPayment,
        ManagedRegistrationCollection,
        OrganizerPayableAdjustment,
        OrganizerEventBilling,
        OrganizerPlatformFeeBilling,
        OrganizerSettlement,
    )

    managed = db.scalar(
        select(Payment.id)
        .join(Registration, Registration.id == Payment.registration_id)
        .where(
            Registration.event_id == event.id,
            Payment.payment_gateway.notin_(
                [
                    "manual",
                    "manual_upi",
                    "free",
                    "manual_offline",
                    "DIRECT_UPI",
                    "direct_upi",
                ]
            ),
        )
        .limit(1)
    )
    if managed:
        return "managed_payment"

    checkout = db.scalar(
        select(CheckoutPayment.id)
        .join(Payment, Payment.order_id == CheckoutPayment.event_order_id)
        .join(Registration, Registration.id == Payment.registration_id)
        .where(
            Registration.event_id == event.id,
            CheckoutPayment.mode.in_(["CASHFREE_PLATFORM", "CASHFREE_SPLIT"]),
        )
        .limit(1)
    )
    if checkout:
        return "provider_payment"

    if db.scalar(
        select(Refund.id)
        .where(
            (Refund.event_id == event.id)
            | Refund.registration_id.in_(registration_ids)
        )
        .limit(1)
    ):
        return "refund_evidence"

    if db.scalar(
        select(ManagedRegistrationCollection.id)
        .where(ManagedRegistrationCollection.event_id == event.id)
        .limit(1)
    ):
        return "managed_collection"
    if db.scalar(
        select(OrganizerSettlement.id)
        .where(OrganizerSettlement.event_id == event.id)
        .limit(1)
    ):
        return "settlement"
    if db.scalar(
        select(OrganizerPayableAdjustment.id)
        .where(OrganizerPayableAdjustment.event_id == event.id)
        .limit(1)
    ):
        return "settlement_adjustment"
    if db.scalar(
        select(OrganizerEventBilling.id)
        .where(OrganizerEventBilling.event_id == event.id)
        .limit(1)
    ) or db.scalar(
        select(OrganizerPlatformFeeBilling.id)
        .where(OrganizerPlatformFeeBilling.event_id == event.id)
        .limit(1)
    ):
        return "organizer_billing"
    if db.scalar(
        select(AdminBill.id)
        .where(AdminBill.event_id == event.id, AdminBill.status != "CANCELLED")
        .limit(1)
    ):
        return "admin_bill"
    return None


def delete_archived_event(
    db: Session,
    event: Event,
    actor_user_id: UUID,
    storage: StorageService | None = None,
) -> None:
    """Permanently delete an archived event without erasing shared evidence."""
    db.scalar(select(Event).where(Event.id == event.id).with_for_update())
    registration_ids = select(Registration.id).where(Registration.event_id == event.id)
    blocker = _financial_blocker(db, event, registration_ids)
    if blocker:
        raise HTTPException(
            status_code=409,
            detail={
                "code": "EVENT_DELETION_FINANCIAL_BLOCKED",
                "reason": blocker,
                "message": "Financial or provider history must be retained. Keep this event archived.",
            },
        )

    # Storage is cleaned before database rows. Missing objects are idempotently
    # safe; adapter errors fail closed so the admin can retry.
    if storage is not None:
        try:
            for object_key in sorted(_event_storage_keys(db, event)):
                storage.remove(object_key)
        except Exception as exc:
            raise HTTPException(
                status_code=503,
                detail={
                    "code": "EVENT_DELETION_STORAGE_UNAVAILABLE",
                    "message": "Event media could not be removed; the event was not deleted.",
                },
            ) from exc

    record_audit(
        db,
        actor_user_id=actor_user_id,
        action="event_permanently_deleted",
        resource_type="event",
        resource_id=event.id,
        metadata={"archived_at": event.archived_at.isoformat() if event.archived_at else None},
    )

    # Match layer.
    db.execute(delete(MatchBout).where(MatchBout.event_id == event.id))
    db.execute(delete(Match).where(Match.event_id == event.id))

    # Orders and payment rows remain as financial evidence. Detach the local
    # payment from the deleted registration instead of erasing the accounting
    # fact; an order can be a shared financial envelope and payment history is
    # required for reconciliation/audit even when event ownership is removed.
    db.execute(
        update(Payment)
        .where(Payment.registration_id.in_(registration_ids))
        .values(registration_id=None)
    )
    db.execute(delete(OrderItem).where(OrderItem.registration_id.in_(registration_ids)))
    db.execute(
        update(CreditTransaction)
        .where(CreditTransaction.registration_id.in_(registration_ids))
        .values(registration_id=None)
    )
    db.execute(
        update(CreditTransaction)
        .where(CreditTransaction.event_id == event.id)
        .values(event_id=None)
    )

    # Registration children.
    db.execute(delete(GuardianConsent).where(GuardianConsent.registration_id.in_(registration_ids)))
    db.execute(delete(Checkin).where(Checkin.registration_id.in_(registration_ids)))
    db.execute(delete(AllocationHistory).where(AllocationHistory.event_id == event.id))
    db.execute(delete(RegistrationParticipant).where(RegistrationParticipant.registration_id.in_(registration_ids)))
    db.execute(delete(RaceResult).where(RaceResult.event_id == event.id))
    db.execute(delete(WaitlistEntry).where(WaitlistEntry.event_id == event.id))

    # Privacy and delivery history remains as an operational fact, with event,
    # participant, and direct contact content removed. Sent provider messages
    # and inboxes are outside this database.
    db.execute(
        update(PrivacyRequest)
        .where(PrivacyRequest.registration_id.in_(registration_ids))
        .values(
            registration_id=None,
            registration_reference=None,
            details=None,
            resolution_note=None,
        )
    )
    db.execute(
        update(WhatsAppMessage)
        .where(
            (WhatsAppMessage.event_id == event.id)
            | WhatsAppMessage.registration_id.in_(registration_ids)
        )
        .values(
            event_id=None,
            registration_id=None,
            recipient_phone="redacted",
            provider_error_message=None,
        )
    )
    db.execute(delete(Registration).where(Registration.event_id == event.id))

    # Event configuration and operational data.
    db.execute(delete(BadmintonCategoryScoring).where(BadmintonCategoryScoring.event_id == event.id))
    db.execute(delete(TeamMatchScoring).where(TeamMatchScoring.event_id == event.id))
    db.execute(delete(TournamentRound).where(TournamentRound.event_id == event.id))
    db.execute(delete(Ticket).where(Ticket.event_id == event.id))
    db.execute(delete(EventCategory).where(EventCategory.event_id == event.id))
    db.execute(delete(Court).where(Court.event_id == event.id))
    db.execute(delete(EventAnnouncement).where(EventAnnouncement.event_id == event.id))
    db.execute(delete(PushSubscription).where(PushSubscription.event_id == event.id))
    db.execute(delete(EventCheckpoint).where(EventCheckpoint.event_id == event.id))
    db.execute(delete(EventPaymentSettings).where(EventPaymentSettings.event_id == event.id))
    db.execute(delete(DiscountCode).where(DiscountCode.event_id == event.id))
    db.execute(delete(EventDocument).where(EventDocument.event_id == event.id))
    # Canceled admin bills are retained as accounting evidence but detached.
    db.execute(
        update(AdminBill)
        .where(AdminBill.event_id == event.id)
        .values(event_id=None)
    )

    # Keep delivery history but remove event and participant identifiers and
    # direct contact content.
    db.execute(
        update(EmailLog)
        .where(EmailLog.event_id == event.id)
        .values(
            event_id=None,
            reference_type=None,
            reference_id=None,
            recipient="redacted",
            subject="Event communication",
            failure_reason=None,
        )
    )

    db.execute(delete(Event).where(Event.id == event.id))
