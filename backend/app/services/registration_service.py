from __future__ import annotations

from app.sports import get_adapter

import base64
import csv
import datetime as dt
import hmac
import hashlib
import io
import json
import secrets
from decimal import Decimal
from uuid import UUID

from sqlalchemy import and_, func, or_, select
from sqlalchemy.orm import Session, joinedload, selectinload

from app.services.auth_service import hash_ip, hash_opaque_token, normalize_email, normalize_phone, utc_now
from app.services.checkpoint_service import ensure_default_checkpoint
from app.services.audit_service import record_audit
from app.services.payment_service import normalize_payment_reference, validate_manual_upi_settings
from app.services.checkout_payments import PaymentMode, PaymentPlan, ensure_payment, sync_event_payment
from app.config import get_settings
from app.services.organizer_payment_security import assert_paid_event_available
from app.services.event_availability import event_has_ended, registration_is_closed
from app.services.registration_config_service import calculate_registration_total, normalize_event_configs, waiver_acceptance_field, pickup_point_field, PICKUP_POINT_FIELD_ID
from app.services.age_category_service import validate_category_members
from app.services.platform_fee_service import compute_participant_pricing
from app.services.credit_service import CREDIT_CHARGEABLE_PAYMENT_GATEWAYS, CreditValidationError, debit_credits, CREDIT_REGISTRATION_DEBIT
from app.services.ticket_service import serialize_ticket, ticket_token_for_registration
from app.services.organizer_visibility_service import _authorized_event_ids, get_visibility_for_events, serialize_visibility, visibility_filter_for_events
from models import Checkin, Event, EventCheckpoint, EventPaymentSettings, GuardianConsent, Order, OrderItem, Organization, OrganizationMember, Participant, Payment, Registration, RegistrationParticipant, Refund, Ticket, User, WaitlistEntry, REFUND_ACTIVE_STATUSES, REFUND_STATUS_REFUNDED

GUARDIAN_CONSENT_VERSION = "guardian-declaration-v1"

def waitlist_enabled(event: Event) -> bool:
    # Waiting lists are an organizer-controlled event feature. The event-level
    # waitlist_enabled flag is the sole switch; sport type does not restrict it.
    return True


def _capacity_used(db: Session, event_id) -> int:
    registrations = int(db.scalar(select(func.coalesce(func.sum(Registration.participant_count), 0)).where(
        Registration.event_id == event_id,
        Registration.status.in_(("pending_approval", "awaiting_payment", "pending_verification", "AWAITING_SPORTPASS_CREDITS", "confirmed", "checked_in")),
    )) or 0)
    offers = int(db.scalar(select(func.count()).select_from(WaitlistEntry).where(WaitlistEntry.event_id == event_id, WaitlistEntry.status == "offered")) or 0)
    return registrations + offers


def join_waitlist(db: Session, payload):
    from app.services.waitlist_service import join
    return join(db, payload)


def list_waitlist(db: Session, user, event_id):
    from app.api.deps import get_authorized_event
    get_authorized_event(db, user, event_id)
    return list(db.scalars(select(WaitlistEntry).where(WaitlistEntry.event_id == event_id).order_by(WaitlistEntry.position)).all())


def promote_waitlist_entry(db: Session, user, entry_id, *, waive_payment=False):
    from app.services.waitlist_service import promote
    return promote(db, user, entry_id, waive_payment=waive_payment)


def _event_waiver_config(event: Event) -> dict:
    """The event's stored waiver config, if any (sibling key in field_config)."""
    return dict((event.field_config or {}).get("waiver") or {})


def _waiver_extra_fields(event: Event) -> list[dict] | None:
    """Require waiver acceptance for the primary registrant when enabled.

    Capability-gated: an event whose sport adapter does not support waivers never
    enforces one, even if stale config is present.
    """
    waiver = _event_waiver_config(event)
    if not waiver.get("enabled"):
        return None
    if not get_adapter(event.category).supports_waiver:
        return None
    return [waiver_acceptance_field()]


def _event_pickup_config(event: Event) -> dict:
    """The event's stored pickup-points config, if any (sibling key in field_config)."""
    return dict((event.field_config or {}).get("pickup_points") or {})


def _pickup_extra_fields(event: Event) -> list[dict] | None:
    """Inject the per-participant pickup select field when pickup points are enabled.

    Capability-gated: an event whose sport adapter does not support pickup points
    never enforces one, even if stale config is present. Unlike the waiver (which
    applies to the primary registrant only), the pickup selection is per
    participant, so this is applied to every participant row.
    """
    pickup = _event_pickup_config(event)
    if not pickup.get("enabled"):
        return None
    if not get_adapter(event.category).supports_pickup_points:
        return None
    point_ids = [point["id"] for point in pickup.get("points", []) if isinstance(point, dict) and point.get("id")]
    if not point_ids:
        return None
    label = get_adapter(event.category).pickup_point_label
    return [pickup_point_field(point_ids, bool(pickup.get("required", False)), label=label)]


def _minor_extra_fields(event: Event) -> list[dict] | None:
    """Make DOB and guardian declaration fields available to the server validator.

    DOB is required for every participant in an event that allows under-18s so
    the backend can determine who needs consent. The consent field remains
    optional here because adults in the same event do not need guardian consent;
    ``_validate_minor_requirements`` makes it mandatory for actual minors.
    """
    if not event.allow_under_18:
        return None
    config = event.field_config or {}
    configured_ids = {
        str(field.get("id"))
        for key in ("fields", "main_registrant_fields", "participant_fields")
        for field in (config.get(key) or [])
        if isinstance(field, dict) and field.get("id")
    }
    fields: list[dict] = []
    if "date_of_birth" not in configured_ids:
        fields.append({"id": "date_of_birth", "label": "Date of birth", "type": "date", "required": True, "predefined": True, "order": 9998})
    if "guardian_consent_accepted" not in configured_ids:
        fields.append({"id": "guardian_consent_accepted", "label": "Parent or guardian consent", "type": "yes_no", "required": False, "predefined": True, "order": 9999})
    guardian_fields = [
        {"id": "guardian_name", "label": "Parent or guardian full name", "type": "text", "required": False, "predefined": True, "order": 10000},
        {"id": "guardian_relationship", "label": "Relationship to participant", "type": "text", "required": False, "predefined": True, "order": 10001},
        {"id": "guardian_email", "label": "Parent or guardian email", "type": "email", "required": False, "predefined": True, "order": 10002},
        {"id": "guardian_phone", "label": "Parent or guardian phone", "type": "phone", "required": False, "predefined": True, "order": 10003},
    ]
    fields.extend(field for field in guardian_fields if field["id"] not in configured_ids)
    return fields or None


def _age_on_event_date(event: Event, date_of_birth: dt.date) -> int:
    event_date = event.start_date.date() if event.start_date else utc_now().date()
    return event_date.year - date_of_birth.year - ((event_date.month, event_date.day) < (date_of_birth.month, date_of_birth.day))


def _validate_minor_requirements(event: Event, member_responses: list[dict], *, user_id=None) -> list[int]:
    """Return minor indexes and enforce event-level child registration rules."""
    minor_indexes: list[int] = []
    for index, responses in enumerate(member_responses):
        raw_dob = responses.get("date_of_birth")
        if not raw_dob:
            if event.allow_under_18:
                raise ValueError("Date of birth is required for this event")
            continue
        try:
            date_of_birth = raw_dob if isinstance(raw_dob, dt.date) else dt.date.fromisoformat(str(raw_dob))
        except (TypeError, ValueError) as exc:
            raise ValueError("Enter a valid date of birth") from exc
        if date_of_birth > utc_now().date():
            raise ValueError("Date of birth cannot be in the future")
        age = _age_on_event_date(event, date_of_birth)
        if age < 18:
            if not event.allow_under_18:
                raise ValueError("This event is only open to participants aged 18 or older")
            minor_indexes.append(index)

    if not minor_indexes:
        return minor_indexes
    for index in minor_indexes:
        responses = member_responses[index]
        if responses.get("guardian_consent_accepted") is not True:
            raise ValueError("Parent or guardian consent is required for every participant under 18")
        if not str(responses.get("guardian_name") or "").strip():
            raise ValueError("Parent or guardian full name is required for every participant under 18")
        if not str(responses.get("guardian_relationship") or "").strip():
            raise ValueError("Parent or guardian relationship is required for every participant under 18")
        if not str(responses.get("guardian_email") or "").strip() and not str(responses.get("guardian_phone") or "").strip():
            raise ValueError("Parent or guardian email or phone is required for every participant under 18")
    return minor_indexes


def _record_guardian_consents(
    db: Session,
    registration: Registration,
    participants: list[Participant],
    member_responses: list[dict],
    minor_indexes: list[int],
    *,
    user_id=None,
    request_ip: str | None = None,
) -> None:
    if not minor_indexes:
        return
    now = utc_now()
    guardian = db.scalar(select(User).where(User.id == user_id)) if user_id else None
    if guardian is not None and guardian.is_active and guardian.role in {"participant", "user"}:
        guardian.adult_attested_at = now
        guardian.adult_attestation_version = GUARDIAN_CONSENT_VERSION
    for index in minor_indexes:
        responses = member_responses[index]
        db.add(GuardianConsent(
            registration_id=registration.id,
            participant_id=participants[index].id,
            guardian_user_id=guardian.id if guardian is not None and guardian.is_active else None,
            guardian_name=str(responses["guardian_name"]).strip(),
            guardian_relationship=str(responses["guardian_relationship"]).strip(),
            guardian_email=normalize_email(str(responses["guardian_email"])) if responses.get("guardian_email") else None,
            guardian_phone=normalize_phone(str(responses["guardian_phone"])) if responses.get("guardian_phone") else None,
            consent_version=GUARDIAN_CONSENT_VERSION,
            consented_at=now,
            consent_ip_hash=hash_ip(request_ip),
        ))
    db.flush()


def _snapshot_registration_terms(computed_total: dict, event: Event) -> None:
    waiver = _event_waiver_config(event)
    if waiver.get("enabled") and get_adapter(event.category).supports_waiver:
        computed_total["eventWaiver"] = {**waiver, "accepted": True, "acceptedAt": utc_now().isoformat()}
    pickup = _event_pickup_config(event)
    if pickup.get("enabled") and get_adapter(event.category).supports_pickup_points:
        computed_total["pickupPoints"] = pickup


def _human_reference() -> str:
    return f"SPE-{secrets.token_hex(5).upper()}"


def _claim_code() -> str:
    return secrets.token_urlsafe(8).replace("-", "").replace("_", "")[:10].upper()


def _confirmation_token() -> str:
    return secrets.token_urlsafe(40)


CONFIRMATION_TOKEN_TTL = dt.timedelta(days=7)


def confirmation_token_expires_at(now: dt.datetime | None = None) -> dt.datetime:
    return (now or utc_now()) + CONFIRMATION_TOKEN_TTL


def _participant_payload(participant: Participant) -> dict:
    return {
        "name": participant.name,
        "email": participant.email,
        "phone": participant.phone,
        "dateOfBirth": participant.date_of_birth,
        "gender": participant.gender,
        "jerseySize": participant.jersey_size,
        "emergencyContact": participant.emergency_contact,
        "teamName": participant.team_name,
    }


def _member_payload(membership: RegistrationParticipant) -> dict:
    return {
        "index": membership.participant_index,
        "participant": _participant_payload(membership.participant),
        "responses": membership.responses or {},
    }


def _contact_value(value) -> str | None:
    if isinstance(value, str) and value.strip():
        return value.strip()
    return None


def _resolve_shared_contact(entry_email, entry_phone, first_responses: dict) -> tuple[str | None, str | None]:
    email = (
        _contact_value(entry_email)
        or _contact_value(first_responses.get("email"))
        or _contact_value(first_responses.get("captain_email"))
        or _contact_value(first_responses.get("guardian_email"))
    )
    phone = (
        _contact_value(entry_phone)
        or _contact_value(first_responses.get("phone"))
        or _contact_value(first_responses.get("captain_phone"))
        or _contact_value(first_responses.get("guardian_phone"))
    )
    if not email and not phone:
        raise ValueError("At least one of email or phone is required for the entry")
    return email, phone


def _merge_shared_contact(responses: dict, email: str | None, phone: str | None) -> dict:
    merged = dict(responses)
    if email:
        merged["email"] = email
    else:
        merged.pop("email", None)
    if phone:
        merged["phone"] = phone
    else:
        merged.pop("phone", None)
    return merged


def _participant_from_responses(responses: dict) -> Participant:
    email_value = responses.get("email")
    phone_value = responses.get("phone")
    emergency_name = responses.get("emergency_contact_name")
    emergency_phone = responses.get("emergency_contact_phone")
    emergency_contact = " / ".join(str(value) for value in (emergency_name, emergency_phone) if value) or None
    date_of_birth = dt.date.fromisoformat(str(responses["date_of_birth"])) if responses.get("date_of_birth") else None
    return Participant(
        name=str(responses["full_name"]),
        email=normalize_email(str(email_value)) if email_value else None,
        normalized_email=normalize_email(str(email_value)) if email_value else None,
        phone=str(phone_value).strip() if phone_value else None,
        normalized_phone=normalize_phone(str(phone_value)) if phone_value else None,
        date_of_birth=date_of_birth,
        gender=str(responses["gender"]) if responses.get("gender") else None,
        jersey_size=str(responses["jersey_size"]) if responses.get("jersey_size") else None,
        emergency_contact=emergency_contact,
        team_name=str(responses["team_name"]) if responses.get("team_name") else None,
    )


def _create_participant_members(db: Session, member_responses: list[dict]) -> list[Participant]:
    participants: list[Participant] = []
    for responses in member_responses:
        participant = _participant_from_responses(responses)
        db.add(participant)
        db.flush()
        participants.append(participant)
    return participants


def _attach_registration_members(db: Session, registration: Registration, participants: list[Participant], member_responses: list[dict]) -> None:
    registration.participant_count = len(participants)
    for index, (participant, responses) in enumerate(zip(participants, member_responses, strict=True), start=1):
        db.add(RegistrationParticipant(
            registration_id=registration.id,
            participant_id=participant.id,
            participant_index=index,
            responses=responses,
        ))
    db.flush()


def registration_query():
    return select(Registration).options(
        selectinload(Registration.participant),
        selectinload(Registration.participant_memberships).selectinload(RegistrationParticipant.participant),
        selectinload(Registration.ticket).selectinload(Ticket.category),
        selectinload(Registration.payment),
        selectinload(Registration.user),
    )


def serialize_registration(registration: Registration, *, confirmation_token: str | None = None, claim_code: str | None = None) -> dict:
    payment = registration.payment
    return {
        "id": str(registration.id),
        "registrationReference": registration.registration_reference,
        "eventId": str(registration.event_id),
        "ticketId": str(registration.ticket_id),
        "participant": _participant_payload(registration.participant),
        "participants": [_member_payload(member) for member in registration.participant_memberships],
        "participantCount": registration.participant_count,
        "quantity": registration.quantity,
        "amountPaise": registration.total_amount_paise,
        "baseAmountPaise": registration.total_amount_paise,
        "platformFeePaise": registration.platform_fee_paise,
        "platformFeeBearer": registration.platform_fee_bearer,
        "participantTotalPaise": registration.participant_total_paise if registration.participant_total_paise is not None else registration.total_amount_paise,
        "responses": registration.responses or {},
        "selections": registration.selections or {},
        "computedTotal": registration.computed_total or {},
        "currency": "INR",
        "status": registration.status,
        "checkInStatus": "checked_in" if registration.checked_in or registration.status == "checked_in" else "not_checked_in",
        "checkedInAt": registration.checked_in_at,
        "paymentStatus": registration.payment_status,
        "source": registration.source,
        "isManualEntry": registration.source == "manual",
        "participantAccountLinked": registration.user_id is not None,
        "receivedAmountPaise": payment.received_amount_paise if payment else None,
        "utrReference": payment.utr_reference if payment else None,
        "reservedUntil": registration.reserved_until,
        "ticketToken": None,
        "confirmationToken": confirmation_token,
        "confirmationTokenExpiresAt": registration.confirmation_token_expires_at,
        "claimCode": claim_code,
    }


def _registration_fingerprint(payload, *, actor_id, flow: str) -> str:
    material = json.dumps({"payload": payload.model_dump(mode="json"),
                           "actor": str(actor_id) if actor_id else None, "flow": flow},
                          sort_keys=True, separators=(",", ":"))
    return hash_opaque_token(material)


def _load_idempotent_registration(db: Session, idempotency_key: str | None, fingerprint: str) -> Registration | None:
    if not idempotency_key:
        return None
    existing_order = db.scalar(select(Order).where(Order.idempotency_key == idempotency_key))
    if not existing_order:
        return None
    if not existing_order.request_fingerprint or not hmac.compare_digest(existing_order.request_fingerprint, fingerprint):
        raise ValueError("Idempotency key does not match this registration request; use a new key")
    if not existing_order.items:
        raise ValueError("Registration request is incomplete; please retry later")
    return db.scalar(registration_query().where(Registration.id == existing_order.items[0].registration_id))


def _registration_responses(payload) -> dict:
    responses = dict(payload.responses or {})
    legacy_values = {
        "full_name": payload.full_name,
        "email": payload.email,
        "phone": payload.phone,
        "date_of_birth": payload.date_of_birth.isoformat() if payload.date_of_birth else None,
        "gender": payload.gender,
        "jersey_size": payload.jersey_size,
        "emergency_contact_name": payload.emergency_contact,
        "team_name": payload.team_name,
    }
    for field_id, value in legacy_values.items():
        if field_id not in responses and value not in (None, ""):
            responses[field_id] = value
    # A guest child may not have a personal email or phone. Use the guardian's
    # supplied contact as the entry contact while preserving the declaration
    # fields separately for the consent snapshot.
    if not responses.get("email") and responses.get("guardian_email"):
        responses["email"] = responses["guardian_email"]
    if not responses.get("phone") and responses.get("guardian_phone"):
        responses["phone"] = responses["guardian_phone"]
    return responses


def create_guest_registration(db: Session, payload, *, idempotency_key: str | None, user_id=None, request_ip: str | None = None) -> tuple[Registration, str, str | None]:
    fingerprint = _registration_fingerprint(payload, actor_id=user_id, flow="single")
    existing = _load_idempotent_registration(db, idempotency_key, fingerprint)
    if existing is not None:
        return existing, "", ""

    event = db.scalar(
        select(Event)
        # Registration pricing reads organizer-level fee settings below. Load
        # the relationship with the event while the transaction is active so
        # this path does not depend on a late lazy-load after a flush/commit.
        .options(selectinload(Event.payment_settings), selectinload(Event.organization))
        .where(Event.id == payload.event_id)
        .with_for_update()
    )
    ticket = db.scalar(select(Ticket).where(Ticket.id == payload.ticket_id).with_for_update())
    # The first lookup can race with another transaction. Once the inventory row
    # is locked, a committed request with this key must be replayed rather than
    # attempting a second insert into the unique orders.idempotency_key index.
    existing = _load_idempotent_registration(db, idempotency_key, fingerprint)
    if existing is not None:
        return existing, "", ""
    if event is None or ticket is None or ticket.event_id != payload.event_id:
        raise ValueError("Event or ticket not found")
    if event.status != "published" or event.archived_at is not None:
        raise ValueError("Event is not available for registration")
    if event_has_ended(event):
        raise ValueError("This event has ended and is no longer accepting registrations")
    if registration_is_closed(event):
        raise ValueError("Registration is closed")
    if _capacity_used(db, event.id) >= event.max_participants:
        raise ValueError("Event is full; join the waiting list")
    if not ticket.is_active:
        raise ValueError("Ticket is not available")
    now = utc_now()
    for value, label in ((ticket.sale_start, "Ticket sales have not opened"), (ticket.sale_end, "Ticket sales have closed")):
        if value is None:
            continue
        aware_value = value if value.tzinfo else value.replace(tzinfo=dt.timezone.utc)
        if label.endswith("opened") and now < aware_value:
            raise ValueError(label)
        if label.endswith("closed") and now > aware_value:
            raise ValueError(label)
    if ticket.available < 1:
        raise ValueError("Ticket is sold out")

    get_adapter(event.category).validate_registration(ticket.category, 1)
    field_config, addon_config = normalize_event_configs(event.field_config, event.addon_config)
    if event.approval_required and not any(field["id"] == "email" for field in field_config.get("fields", [])):
        field_config["fields"].append({"id": "email", "label": "Email", "type": "email", "required": True, "predefined": True, "order": 10000})
    minor_fields = _minor_extra_fields(event)
    try:
        responses, selections, computed_total = calculate_registration_total(
            field_config,
            addon_config,
            _registration_responses(payload),
            payload.selections,
            base_fee_paise=ticket.price,
            extra_required_fields=_waiver_extra_fields(event),
            per_participant_fields=[*(_pickup_extra_fields(event) or []), *(minor_fields or [])],
        )
    except ValueError:
        raise
    minor_indexes = _validate_minor_requirements(event, [responses], user_id=user_id)
    validate_category_members(ticket.category, event.start_date.date() if event.start_date else utc_now().date(), [responses])
    amount_paise = computed_total["totalPaise"]
    if event.approval_required and not responses.get("email"):
        raise ValueError("Email is required for organizer approval and ticket notifications")
    if event.approval_required:
        computed_total["organizerApprovalRequired"] = True
    if event.approval_required and amount_paise > 0:
        raise ValueError("Organizer approval is currently available only for fully free events")
    managed_payment = event.payment_collection_method == "CASHFREE_MANAGED" and amount_paise > 0
    if managed_payment and not get_settings().cashfree_ready:
        raise ValueError("Online payments are not available yet")
    if managed_payment and (not str(responses.get("phone") or "").isdigit() or len(str(responses.get("phone") or "")) != 10):
        raise ValueError("A 10-digit phone number is required for online payment")
    if amount_paise > 0:
        assert_paid_event_available(db, event)
        if not managed_payment and event.payment_settings is None:
            raise ValueError("Manual UPI payment settings are not configured")
        if not managed_payment:
            validate_manual_upi_settings(event.payment_settings)
    computed_total["fieldConfig"] = field_config
    computed_total["addonConfig"] = addon_config
    _snapshot_registration_terms(computed_total, event)
    is_free = amount_paise == 0
    # Snapshot the SportPass platform-fee pricing for this registration.
    pricing = compute_participant_pricing(db, base_amount_paise=amount_paise, fee_bearer=event.platform_fee_bearer, organization=event.organization)
    platform_fee_paise = pricing["platformFeePaise"]
    participant_total_paise = pricing["participantTotalPaise"]
    if event.approval_required and participant_total_paise > 0:
        raise ValueError("Organizer approval is currently available only for fully free events")
    computed_total["platformFeePaise"] = platform_fee_paise
    computed_total["platformFeeBearer"] = pricing["platformFeeBearer"]
    computed_total["participantTotalPaise"] = participant_total_paise
    confirmation_token = _confirmation_token()
    claim_code = _claim_code() if user_id is None else None
    reservation_until = None
    participant_name = str(responses["full_name"])
    email_value = responses.get("email")
    phone_value = responses.get("phone")
    emergency_name = responses.get("emergency_contact_name")
    emergency_phone = responses.get("emergency_contact_phone")
    emergency_contact = " / ".join(str(value) for value in (emergency_name, emergency_phone) if value) or None
    date_of_birth = None
    if responses.get("date_of_birth"):
        date_of_birth = dt.date.fromisoformat(str(responses["date_of_birth"]))
    participant = Participant(
        name=participant_name,
        email=normalize_email(str(email_value)) if email_value else None,
        normalized_email=normalize_email(str(email_value)) if email_value else None,
        phone=str(phone_value).strip() if phone_value else None,
        normalized_phone=normalize_phone(str(phone_value)) if phone_value else None,
        date_of_birth=date_of_birth,
        gender=str(responses["gender"]) if responses.get("gender") else None,
        jersey_size=str(responses["jersey_size"]) if responses.get("jersey_size") else None,
        emergency_contact=emergency_contact,
        team_name=str(responses["team_name"]) if responses.get("team_name") else None,
    )
    db.add(participant)
    db.flush()
    registration = Registration(
        event_id=event.id,
        participant_id=participant.id,
        user_id=user_id,
        ticket_id=ticket.id,
        category_id=ticket.category_id,
        status="pending_approval" if event.approval_required else ("confirmed" if is_free else "awaiting_payment"),
        payment_status="not_required" if is_free else "pending",
        quantity=1,
        unit_price_paise=amount_paise,
        total_amount_paise=amount_paise,
        platform_fee_bearer=pricing["platformFeeBearer"],
        platform_fee_paise=platform_fee_paise,
        participant_total_paise=participant_total_paise,
        responses=responses,
        selections=selections,
        computed_total=computed_total,
        registration_reference=_human_reference(),
        confirmation_token_hash=hash_opaque_token(confirmation_token),
        confirmation_token_expires_at=confirmation_token_expires_at(now),
        claim_code_hash=hash_opaque_token(claim_code) if claim_code else None,
        claim_code_expires_at=now + dt.timedelta(days=7) if claim_code else None,
        reserved_until=reservation_until,
    )
    ticket.quantity_reserved += 1
    db.add(registration)
    db.flush()
    db.add(RegistrationParticipant(
        registration_id=registration.id,
        participant_id=participant.id,
        participant_index=1,
        responses=responses,
    ))
    db.flush()
    _record_guardian_consents(db, registration, [participant], [responses], minor_indexes, user_id=user_id, request_ip=request_ip)
    if is_free and not event.approval_required:
        _release_reservation(ticket, 1)
        ticket.quantity_sold += registration.quantity
        event.participants += registration.quantity
        registration.ticket_token_hash = hash_opaque_token(ticket_token_for_registration(registration))
    # The participant pays participant_total_paise (base + fee when they bear it).
    order = Order(
        user_id=user_id,
        total_amount=Decimal(participant_total_paise) / Decimal(100),
        total_amount_paise=participant_total_paise,
        currency="INR",
        status="paid" if is_free and not event.approval_required else "pending",
        idempotency_key=idempotency_key,
        request_fingerprint=fingerprint,
    )
    db.add(order)
    db.flush()
    db.add(OrderItem(order_id=order.id, registration_id=registration.id, price=Decimal(participant_total_paise) / Decimal(100)))
    db.add(
        Payment(
            order_id=order.id,
            registration_id=registration.id,
            amount=Decimal(participant_total_paise) / Decimal(100),
            expected_amount_paise=participant_total_paise,
            currency="INR",
            payment_gateway="free" if is_free else ("cashfree" if managed_payment else "manual_upi"),
            method="free" if is_free else ("cashfree" if managed_payment else "manual_upi"),
            status="not_required" if is_free else "pending",
            paid_at=now if is_free and not event.approval_required else None,
        )
    )
    record_audit(db, actor_user_id=user_id, action="registration_created", resource_type="registration", resource_id=registration.id)
    if event.approval_required:
        from app.services.approval_notifications import queue_notification
        queue_notification(db, registration)
    if managed_payment:
        if not event.approval_required:
            ensure_payment(db, plan=PaymentPlan(PaymentMode.CASHFREE_PLATFORM, participant_total_paise, platform_fee_paise), event_order_id=order.id)
    else:
        sync_event_payment(db, order)
    db.commit()
    saved = db.scalar(registration_query().where(Registration.id == registration.id))
    return saved, confirmation_token, claim_code


def update_payment_reference(db: Session, confirmation_token: str, utr_reference: str | None) -> Registration:
    event_id = db.scalar(select(Registration.event_id).where(
        Registration.confirmation_token_hash == hash_opaque_token(confirmation_token)))
    if event_id is None:
        raise ValueError("Registration not found")
    # Use the same event-first gate as payment review and cancellation.
    db.scalar(select(Event).where(Event.id == event_id).with_for_update()
              .execution_options(populate_existing=True))
    registration = db.scalar(
        registration_query().where(
            Registration.confirmation_token_hash == hash_opaque_token(confirmation_token),
            Registration.confirmation_token_expires_at.is_not(None),
            Registration.confirmation_token_expires_at > utc_now(),
        ).with_for_update(of=Registration).execution_options(populate_existing=True)
    )
    if registration is None:
        raise ValueError("Registration not found")
    if registration.payment is not None and registration.payment.payment_gateway == "cashfree":
        raise ValueError("Gateway payments cannot use a manual payment reference")
    now = utc_now()
    if registration.status not in {"awaiting_payment", "pending_verification"}:
        raise ValueError("Registration is no longer awaiting payment")
    payment = registration.payment
    if payment is None:
        raise ValueError("Payment record not found")

    normalized_reference = normalize_payment_reference(utr_reference)
    existing_reference = normalize_payment_reference(payment.utr_reference)
    if existing_reference:
        if normalized_reference == existing_reference:
            return registration
        if normalized_reference is not None:
            raise ValueError("A payment reference is already submitted for this registration")
        return registration
    if normalized_reference is None:
        return registration

    order = _lock_order_for_registration(db, registration.id)
    all_batch = _registrations_for_order(db, order.id, locked=True) if order is not None else [registration]
    batch = [child for child in all_batch if child.status in {"awaiting_payment", "pending_verification"}]
    if not batch:
        return registration
    for child in batch:
        if child.payment is None:
            raise ValueError("A registration in this order has no payment record")
    for child in batch:
        child.payment.utr_reference = normalized_reference
        child.payment.submitted_at = now
        child.payment.status = "reference_submitted"
        child.payment_status = "pending_verification"
        child.status = "pending_verification"
        record_audit(
            db,
            actor_user_id=None,
            action="utr_submitted",
            resource_type="registration",
            resource_id=child.id,
            metadata={"submission_mode": "confirmation_token", "reference_present": True},
        )
    if order is not None:
        sync_event_payment(db, order)
    db.commit()
    return db.scalar(registration_query().where(Registration.id == registration.id))


_REVIEWABLE_REGISTRATION_STATES = {"pending_approval", "awaiting_payment", "pending_verification", "AWAITING_SPORTPASS_CREDITS"}
_REVIEWABLE_PAYMENT_STATES = {"pending", "reference_submitted"}
_LISTABLE_STATES = _REVIEWABLE_REGISTRATION_STATES | {"confirmed", "rejected", "expired", "checked_in"}
_PAYMENT_STATUS_FILTERS = _REVIEWABLE_PAYMENT_STATES | {"approved", "not_required", "rejected", "expired"}
_CHECK_IN_STATUS_FILTERS = {"all", "checked_in", "not_checked_in"}
_MAX_CSV_EXPORT_ROWS = 5000
_CSV_HEADERS = [
    "Registration reference",
    "Participant name",
    "Email",
    "Phone",
    "Race category",
    "Ticket",
    "Amount",
    "Payment status",
    "Registration status",
    "UTR",
    "Registration date",
    "Check-in status",
]


def _active_organization_ids_for_user(user):
    return select(OrganizationMember.organization_id).join(
        Organization, Organization.id == OrganizationMember.organization_id
    ).where(
        OrganizationMember.user_id == user.id,
        OrganizationMember.member_role == "organizer",
        Organization.status == "active",
    )


def _scoped_registration_query(user):
    query = (
        select(Registration)
        .join(Event, Event.id == Registration.event_id)
        .join(Organization, Organization.id == Event.organization_id)
        .where(Organization.status == "active")
    )
    if user.role != "admin":
        query = query.where(Event.organization_id.in_(_active_organization_ids_for_user(user)))
    return query


def serialize_organizer_registration(registration: Registration, event: Event) -> dict:
    payment = registration.payment
    ticket = registration.ticket
    is_checked_in = registration.checked_in or registration.status == "checked_in"
    return {
        "id": str(registration.id),
        "registrationReference": registration.registration_reference,
        "event": {"id": str(event.id), "name": event.name},
        "participant": _participant_payload(registration.participant),
        "participants": [_member_payload(member) for member in registration.participant_memberships],
        "participantCount": registration.participant_count,
        "ticket": {
            "id": str(ticket.id),
            "name": ticket.name,
            "category": ticket.category.name if ticket.category else None,
            "categoryId": str(ticket.category.id) if ticket.category else None,
        },
        "amountPaise": registration.total_amount_paise,
        "baseAmountPaise": registration.total_amount_paise,
        "platformFeePaise": registration.platform_fee_paise,
        "platformFeeBearer": registration.platform_fee_bearer,
        "participantTotalPaise": registration.participant_total_paise if registration.participant_total_paise is not None else registration.total_amount_paise,
        "responses": registration.responses or {},
        "selections": registration.selections or {},
        "computedTotal": registration.computed_total or {},
        "currency": "INR",
        "status": registration.status,
        "paymentStatus": registration.payment_status,
        "paymentProvider": "CASHFREE" if payment and (payment.payment_gateway or "").lower() == "cashfree" else "DIRECT_UPI",
        "emailStatus": registration.email_status,
        "source": registration.source,
        "isManualEntry": registration.source == "manual",
        "receivedAmountPaise": payment.received_amount_paise if payment else None,
        "checkInStatus": "checked_in" if is_checked_in else "not_checked_in",
        "checkedInAt": registration.checked_in_at,
        "checkpointScans": [
            {
                "checkpointId": str(scan.checkpoint_id) if scan.checkpoint_id else None,
                "checkpointName": scan.checkpoint.name if scan.checkpoint else "Check-In",
                "scannedAt": scan.checked_in_at,
                "scannedBy": str(scan.checked_in_by) if scan.checked_in_by else None,
            }
            for scan in sorted(registration.checkins, key=lambda item: item.checked_in_at)
        ],
        "utrReference": payment.utr_reference if payment else None,
        "reservedUntil": registration.reserved_until,
        "createdAt": registration.created_at,
        "submittedAt": payment.submitted_at if payment else None,
        "decisionReason": payment.decision_reason if payment else None,
        "reviewedAt": payment.reviewed_at if payment else None,
        # Refund info (if any active refund for this registration)
        "refundStatus": None,
        "refundAmount": None,
        "refundUtr": None,
    }


def _normalize_filter(value: str | None) -> str | None:
    normalized = value.strip() if value else ""
    return normalized or None


def _organizer_registration_query(
    db: Session,
    user,
    *,
    event_id: UUID | None = None,
    category_id: UUID | None = None,
    ticket_id: UUID | None = None,
    status_filter: str | None = None,
    search: str | None = None,
    participant_search: str | None = None,
    email_search: str | None = None,
    phone_search: str | None = None,
    registration_reference: str | None = None,
    payment_status: str | None = None,
    check_in_status: str | None = None,
    pickup_point_id: str | None = None,
    visibility_by_event: dict[UUID, dict] | None = None,
    visibility_event_ids: list[UUID] | None = None,
):
    query = _scoped_registration_query(user).add_columns(Event).options(
        joinedload(Registration.participant),
        joinedload(Registration.participant_memberships).joinedload(RegistrationParticipant.participant),
        joinedload(Registration.ticket).joinedload(Ticket.category),
        joinedload(Registration.payment),
        selectinload(Registration.checkins).joinedload(Checkin.checkpoint),
    ).join(Participant, Participant.id == Registration.participant_id)

    if visibility_event_ids is None:
        visibility_event_ids = _authorized_event_ids(db, user, event_id)
    if visibility_by_event is None:
        visibility_by_event = get_visibility_for_events(db, user, visibility_event_ids)
    visibility_filter = visibility_filter_for_events(
        db,
        user,
        visibility_event_ids,
        visibility_by_event=visibility_by_event,
    )
    if visibility_filter is not None:
        ranked_registrations, visibility_condition = visibility_filter
        query = query.outerjoin(ranked_registrations, ranked_registrations.c.registration_id == Registration.id).where(visibility_condition)

    if event_id is not None:
        query = query.where(Registration.event_id == event_id)
    if category_id is not None:
        query = query.where(Registration.category_id == category_id)
    if ticket_id is not None:
        query = query.where(Registration.ticket_id == ticket_id)
    selected_pickup = _normalize_filter(pickup_point_id)
    if selected_pickup:
        member_pickup = select(RegistrationParticipant.registration_id).where(
            RegistrationParticipant.registration_id == Registration.id,
            RegistrationParticipant.responses[PICKUP_POINT_FIELD_ID].as_string() == selected_pickup,
        ).exists()
        query = query.where(or_(
            Registration.responses[PICKUP_POINT_FIELD_ID].as_string() == selected_pickup,
            member_pickup,
        ))

    normalized_status = _normalize_filter(status_filter)
    if normalized_status in {None, "pending"}:
        query = query.where(Registration.status.in_(_REVIEWABLE_REGISTRATION_STATES))
    elif normalized_status == "all":
        query = query.where(Registration.status.in_(_LISTABLE_STATES))
    elif normalized_status in _LISTABLE_STATES:
        query = query.where(Registration.status == normalized_status)
    else:
        raise ValueError("Unsupported registration status filter")

    normalized_payment_status = _normalize_filter(payment_status)
    if normalized_payment_status is not None:
        if normalized_payment_status not in _PAYMENT_STATUS_FILTERS:
            raise ValueError("Unsupported payment status filter")
        query = query.where(Registration.payment_status == normalized_payment_status)

    normalized_check_in_status = _normalize_filter(check_in_status) or "all"
    if normalized_check_in_status not in _CHECK_IN_STATUS_FILTERS:
        raise ValueError("Unsupported check-in status filter")
    if normalized_check_in_status == "checked_in":
        query = query.where(or_(Registration.checked_in.is_(True), Registration.status == "checked_in"))
    elif normalized_check_in_status == "not_checked_in":
        query = query.where(and_(Registration.checked_in.is_(False), Registration.status != "checked_in"))

    for value, column in (
        (search, None),
        (participant_search, Participant.name),
        (email_search, Participant.email),
        (phone_search, Participant.phone),
        (registration_reference, Registration.registration_reference),
    ):
        normalized_value = _normalize_filter(value)
        if not normalized_value:
            continue
        pattern = f"%{normalized_value}%"
        if column is None:
            query = query.where(
                or_(
                    Participant.name.ilike(pattern),
                    Participant.email.ilike(pattern),
                    Participant.phone.ilike(pattern),
                    Registration.registration_reference.ilike(pattern),
                )
            )
        elif column is Participant.name:
            matching_member = select(RegistrationParticipant.registration_id).join(
                Participant, Participant.id == RegistrationParticipant.participant_id
            ).where(
                RegistrationParticipant.registration_id == Registration.id,
                Participant.name.ilike(pattern),
            ).exists()
            query = query.where(or_(Participant.name.ilike(pattern), matching_member))
        else:
            query = query.where(column.ilike(pattern))
    return query


def _encode_registration_cursor(created_at: dt.datetime, registration_id: UUID) -> str:
    payload = json.dumps({"createdAt": created_at.isoformat(), "id": str(registration_id)}, separators=(",", ":")).encode()
    return base64.urlsafe_b64encode(payload).rstrip(b"=").decode("ascii")


def _decode_registration_cursor(cursor: str) -> tuple[dt.datetime, UUID]:
    try:
        padded = cursor + "=" * (-len(cursor) % 4)
        payload = json.loads(base64.urlsafe_b64decode(padded.encode("ascii")))
        created_at = dt.datetime.fromisoformat(payload["createdAt"])
        registration_id = UUID(payload["id"])
    except (ValueError, KeyError, TypeError, json.JSONDecodeError, UnicodeError) as exc:
        raise ValueError("Invalid registration cursor") from exc
    if created_at.tzinfo is None:
        created_at = created_at.replace(tzinfo=dt.timezone.utc)
    return created_at, registration_id


def list_organizer_registrations(
    db: Session,
    user,
    *,
    event_id: UUID | None = None,
    category_id: UUID | None = None,
    ticket_id: UUID | None = None,
    status_filter: str | None = None,
    search: str | None = None,
    participant_search: str | None = None,
    email_search: str | None = None,
    phone_search: str | None = None,
    registration_reference: str | None = None,
    payment_status: str | None = None,
    check_in_status: str | None = None,
    pickup_point_id: str | None = None,
    page_size: int = 50,
    cursor: str | None = None,
    visibility_by_event: dict[UUID, dict] | None = None,
    visibility_event_ids: list[UUID] | None = None,
) -> dict:
    authorized_event_ids = visibility_event_ids if visibility_event_ids is not None else _authorized_event_ids(db, user, event_id)
    if visibility_by_event is None:
        visibility_by_event = get_visibility_for_events(db, user, authorized_event_ids)
    query = _organizer_registration_query(
        db,
        user,
        event_id=event_id,
        category_id=category_id,
        ticket_id=ticket_id,
        status_filter=status_filter,
        search=search,
        participant_search=participant_search,
        email_search=email_search,
        phone_search=phone_search,
        registration_reference=registration_reference,
        payment_status=payment_status,
        check_in_status=check_in_status,
        pickup_point_id=pickup_point_id,
        visibility_by_event=visibility_by_event,
        visibility_event_ids=authorized_event_ids,
    )
    if cursor:
        cursor_created_at, cursor_id = _decode_registration_cursor(cursor)
        query = query.where(
            or_(
                Registration.created_at < cursor_created_at,
                and_(Registration.created_at == cursor_created_at, Registration.id < cursor_id),
            )
        )

    rows = db.execute(
        query.order_by(Registration.created_at.desc(), Registration.id.desc()).limit(page_size + 1)
    ).unique().all()
    has_more = len(rows) > page_size
    page_rows = rows[:page_size]
    items = []
    
    # Fetch all refund statuses for the registrations on this page
    reg_ids = [reg.id for reg, _ in page_rows]
    refunds = {}
    if reg_ids:
        refund_rows = db.execute(
            select(Refund.registration_id, Refund.status, Refund.approved_refund_amount, Refund.refund_utr)
            .where(Refund.registration_id.in_(reg_ids), Refund.status.in_(["REQUESTED", "APPROVED", "REFUND_SENT"]))
        ).all()
        refunds = {str(reg_id): {"status": status, "amount": approved, "utr": utr} 
                   for reg_id, status, approved, utr in refund_rows}
    
    for registration, event in page_rows:
        item = serialize_organizer_registration(registration, event)
        # Add refund info if exists
        reg_id_str = str(registration.id)
        if reg_id_str in refunds:
            item["refundStatus"] = refunds[reg_id_str]["status"]
            item["refundAmount"] = refunds[reg_id_str]["amount"]
            item["refundUtr"] = refunds[reg_id_str]["utr"]
        items.append(item)
    next_cursor = None
    if has_more and page_rows:
        last_registration = page_rows[-1][0]
        next_cursor = _encode_registration_cursor(last_registration.created_at, last_registration.id)
    if event_id is not None and event_id in visibility_by_event:
        visibility_response = serialize_visibility(visibility_by_event[event_id])
    else:
        visibility_response = {
            "plan": None,
            "upgradePlan": None,
            "planLimit": None,
            "effectiveLimit": None,
            "totalConfirmedQuantity": sum(item["totalConfirmedQuantity"] for item in visibility_by_event.values()),
            "visibleConfirmedQuantity": sum(item["visibleConfirmedQuantity"] for item in visibility_by_event.values()),
            "lockedConfirmedQuantity": sum(item["lockedConfirmedQuantity"] for item in visibility_by_event.values()),
            "lockedConfirmedRecords": sum(item["lockedConfirmedRecords"] for item in visibility_by_event.values()),
            "visibleConfirmedRecords": sum(item["visibleConfirmedRecords"] for item in visibility_by_event.values()),
            "visibleCheckedInQuantity": sum(item["visibleCheckedInQuantity"] for item in visibility_by_event.values()),
            "visibleCheckedInRecords": sum(item["visibleCheckedInRecords"] for item in visibility_by_event.values()),
            "visibleApprovedAmountPaise": sum(item["visibleApprovedAmountPaise"] for item in visibility_by_event.values()),
            "graceActive": any(item["graceActive"] for item in visibility_by_event.values()),
            "graceEndsAt": next((item["graceEndsAt"] for item in visibility_by_event.values() if item["graceEndsAt"]), None),
            "lockedSummary": next((item["lockedSummary"] for item in visibility_by_event.values() if item["lockedSummary"]), None),
            "isLocked": any(item["isLocked"] for item in visibility_by_event.values()),
        }
    return {"items": items, "nextCursor": next_cursor, "hasMore": has_more, "visibility": visibility_response}


def list_pending_registrations(
    db: Session,
    user,
    *,
    event_id=None,
    status_filter: str | None = None,
    search: str | None = None,
    limit: int = 50,
) -> list[dict]:
    # Backward-compatible service shape for existing payment-decision callers/tests.
    return list_organizer_registrations(
        db,
        user,
        event_id=event_id,
        status_filter=status_filter,
        search=search,
        page_size=limit,
    )["items"]


class CsvExportTooLargeError(ValueError):
    pass


def _authorized_event_for_organizer(db: Session, user, event_id: UUID) -> Event | None:
    query = (
        select(Event)
        .join(Organization, Organization.id == Event.organization_id)
        .where(Event.id == event_id, Organization.status == "active")
    )
    if user.role != "admin":
        query = query.where(Event.organization_id.in_(_active_organization_ids_for_user(user)))
    return db.scalar(query)


def pickup_point_summary(db: Session, user, event_id: UUID, *, status_filter="all", payment_status=None, check_in_status="all") -> dict:
    """Participant-correct pickup counts across ALL of an event's registrations.

    Counts PER PARTICIPANT (not per registration), so a multi-participant
    registration contributes each member's own selection. Only the event's own
    configured points are returned, preserving event isolation. Returns an empty
    summary when pickup points are not enabled for the event.
    """
    event = _authorized_event_for_organizer(db, user, event_id)
    if event is None:
        raise ValueError("Event not found")
    pickup = dict((event.field_config or {}).get("pickup_points") or {})
    points = pickup.get("points") or []
    counts: dict[str, int] = {str(point["id"]): 0 for point in points if isinstance(point, dict) and point.get("id")}
    if not pickup.get("enabled") or not counts:
        return {
            "enabled": bool(pickup.get("enabled")),
            "required": bool(pickup.get("required", False)),
            "points": [{"id": pid, "name": _pickup_name(points, pid), "count": 0} for pid in counts],
            "unassignedParticipants": 0,
        }
    registrations = db.execute(_organizer_registration_query(
        db, user, event_id=event_id, status_filter=status_filter,
        payment_status=payment_status, check_in_status=check_in_status,
    ).order_by(None)).unique().all()
    unassigned = 0
    for registration, _event in registrations:
        memberships = registration.participant_memberships or []
        member_responses = (
            [member.responses or {} for member in memberships]
            if memberships
            else [registration.responses or {}]
        )
        for responses in member_responses:
            selected = responses.get(PICKUP_POINT_FIELD_ID)
            key = str(selected) if selected not in (None, "") else None
            if key is not None and key in counts:
                counts[key] += 1
            else:
                unassigned += 1
    return {
        "enabled": True,
        "required": bool(pickup.get("required", False)),
        "points": [{"id": pid, "name": _pickup_name(points, pid), "count": count} for pid, count in counts.items()],
        "unassignedParticipants": unassigned,
    }


def _pickup_name(points: list, point_id: str) -> str:
    for point in points:
        if isinstance(point, dict) and str(point.get("id")) == str(point_id):
            return str(point.get("name") or point_id)
    return str(point_id)


def _csv_cell(value) -> str:
    if value is None:
        return ""
    if isinstance(value, (dt.datetime, dt.date)):
        text = value.isoformat()
    else:
        text = str(value)
    if text.startswith(("=", "+", "-", "@")):
        return f"'{text}"
    return text


def _csv_amount(amount_paise: int | None) -> str:
    if amount_paise is None:
        return ""
    return f"INR {amount_paise / 100:.2f}"


def _export_config_definitions(event: Event, rows: list[tuple[Registration, Event]]) -> tuple[list[dict], list[dict]]:
    field_definitions: dict[str, dict] = {}
    addon_definitions: dict[str, dict] = {}
    current_field_config = event.field_config or {}
    current_addon_config = event.addon_config or {}
    def configured_fields(config):
        if not isinstance(config, dict):
            return []
        return [field for section in ("fields", "main_registrant_fields", "participant_fields")
                for field in config.get(section, [])]

    for field in configured_fields(current_field_config):
        if isinstance(field, dict) and field.get("id"):
            field_definitions[field["id"]] = field
    for addon in current_addon_config.get("addons", []) if isinstance(current_addon_config, dict) else []:
        if isinstance(addon, dict) and addon.get("id"):
            addon_definitions[addon["id"]] = addon
    for registration, _ in rows:
        snapshot = registration.computed_total or {}
        for field in configured_fields(snapshot.get("fieldConfig", {})):
            if isinstance(field, dict) and field.get("id"):
                field_definitions.setdefault(field["id"], field)
        for addon in snapshot.get("addonConfig", {}).get("addons", []) if isinstance(snapshot, dict) else []:
            if isinstance(addon, dict) and addon.get("id"):
                addon_definitions.setdefault(addon["id"], addon)
        if snapshot.get("eventWaiver"):
            field_definitions.setdefault("waiver_accepted", {"id": "waiver_accepted", "label": "Waiver accepted"})
        if snapshot.get("pickupPoints", {}).get("enabled"):
            label = get_adapter(event.category).pickup_point_label
            field_definitions.setdefault(PICKUP_POINT_FIELD_ID, {"id": PICKUP_POINT_FIELD_ID, "label": label})
    return list(field_definitions.values()), list(addon_definitions.values())


def _legacy_response_value(registration: Registration, field_id: str):
    responses = registration.responses or {}
    if field_id == "waiver_accepted":
        waiver = (registration.computed_total or {}).get("eventWaiver", {})
        accepted = responses.get(field_id) is True or waiver.get("accepted") is True
        return "Accepted" if accepted else "Not accepted"
    if field_id == PICKUP_POINT_FIELD_ID:
        config = (registration.computed_total or {}).get("pickupPoints", {})
        names = {str(point.get("id")): point.get("name", point.get("id"))
                 for point in config.get("points", []) if isinstance(point, dict)}
        members = registration.participant_memberships or []
        member_responses = [member.responses or {} for member in members] if members else [responses]
        values = []
        for index, member_response in enumerate(member_responses):
            value = member_response.get(field_id)
            if value:
                name = names.get(str(value), str(value))
                participant = members[index].participant.name if members else registration.participant.name
                values.append(f"{participant}: {name}")
        return " / ".join(values)
    # Preserve every rider's answer in one registration row for team entries.
    # Single-participant and legacy exports keep their existing cell format.
    members = registration.participant_memberships or []
    if len(members) > 1 and field_id.startswith("custom_"):
        values = [f"{member.participant.name}: {member.responses[field_id]}"
                  for member in members if field_id in (member.responses or {})]
        if values:
            return " / ".join(values)
    if field_id in responses:
        return responses[field_id]
    participant = registration.participant
    return {
        "full_name": participant.name,
        "email": participant.email,
        "phone": participant.phone,
        "date_of_birth": participant.date_of_birth,
        "gender": participant.gender,
        "jersey_size": participant.jersey_size,
        "emergency_contact_name": participant.emergency_contact,
        "team_name": participant.team_name,
    }.get(field_id)


def _addon_export_value(registration: Registration, addon_id: str) -> str:
    selection = (registration.selections or {}).get(addon_id)
    if not isinstance(selection, dict):
        return ""
    if "selected" in selection:
        return str(selection["selected"])
    if "qty" in selection:
        return str(selection["qty"])
    return ""


def export_organizer_registrations_csv(
    db: Session,
    user,
    *,
    event_id: UUID,
    category_id: UUID | None = None,
    ticket_id: UUID | None = None,
    status_filter: str | None = None,
    search: str | None = None,
    participant_search: str | None = None,
    email_search: str | None = None,
    phone_search: str | None = None,
    registration_reference: str | None = None,
    payment_status: str | None = None,
    check_in_status: str | None = None,
    pickup_point_id: str | None = None,
) -> str:
    event = _authorized_event_for_organizer(db, user, event_id)
    if event is None:
        raise ValueError("Event not found")

    checkpoints = db.scalars(
        select(EventCheckpoint).where(EventCheckpoint.event_id == event_id).order_by(EventCheckpoint.position, EventCheckpoint.created_at)
    ).all()
    if not checkpoints:
        checkpoints = [ensure_default_checkpoint(db, event_id)]
    rows = db.execute(
        _organizer_registration_query(
            db,
            user,
            event_id=event_id,
            category_id=category_id,
            ticket_id=ticket_id,
            status_filter=status_filter,
            search=search,
            participant_search=participant_search,
            email_search=email_search,
            phone_search=phone_search,
            registration_reference=registration_reference,
            payment_status=payment_status,
            check_in_status=check_in_status,
            pickup_point_id=pickup_point_id,
            visibility_event_ids=[event_id],
        ).order_by(Registration.created_at.desc(), Registration.id.desc()).limit(_MAX_CSV_EXPORT_ROWS + 1)
    ).unique().all()
    if len(rows) > _MAX_CSV_EXPORT_ROWS:
        record_audit(
            db,
            actor_user_id=user.id,
            action="organizer_registration_export_rejected",
            resource_type="event",
            resource_id=event_id,
            metadata={"reason": "row_limit", "max_rows": _MAX_CSV_EXPORT_ROWS},
        )
        db.commit()
        raise CsvExportTooLargeError(f"Export exceeds the {_MAX_CSV_EXPORT_ROWS}-row limit")

    field_definitions, addon_definitions = _export_config_definitions(event, rows)
    dynamic_headers = [_csv_cell(f"Checkpoint: {checkpoint.name}") for checkpoint in checkpoints]
    dynamic_headers += [field.get("label", field.get("id", "")) for field in field_definitions]
    dynamic_headers += [f"Add-on: {addon.get('name', addon.get('id', ''))}" for addon in addon_definitions]
    if field_definitions or addon_definitions or any(registration.computed_total for registration, _ in rows):
        dynamic_headers.append("Computed total")

    output = io.StringIO(newline="")
    writer = csv.writer(output, lineterminator="\r\n")
    member_headers = ["Participant count", "Participant names", "Entry format"] if any(
        registration.participant_count > 1 for registration, _ in rows
    ) else []
    writer.writerow(_CSV_HEADERS + member_headers + dynamic_headers)
    for registration, _ in rows:
        ticket = registration.ticket
        payment = registration.payment
        is_checked_in = registration.checked_in or registration.status == "checked_in"
        checkpoint_scans = {scan.checkpoint_id: scan for scan in registration.checkins if scan.checkpoint_id is not None}
        legacy_scan = next((scan for scan in registration.checkins if scan.checkpoint_id is None), None)
        checkpoint_values = [
            _csv_cell(
                (checkpoint_scans.get(checkpoint.id) or (legacy_scan if checkpoint.position == 1 else None)).checked_in_at
                if (checkpoint_scans.get(checkpoint.id) or (legacy_scan if checkpoint.position == 1 else None))
                else registration.checked_in_at if checkpoint.position == 1 and registration.checked_in else None
            )
            for checkpoint in checkpoints
        ]
        dynamic_values = checkpoint_values + [
            _csv_cell(_legacy_response_value(registration, field.get("id", "")))
            for field in field_definitions
        ]
        dynamic_values.extend(
            _csv_cell(_addon_export_value(registration, addon.get("id", "")))
            for addon in addon_definitions
        )
        if field_definitions or addon_definitions or registration.computed_total:
            dynamic_values.append(_csv_cell(_csv_amount(registration.total_amount_paise)))
        member_values = [
            _csv_cell(registration.participant_count),
            _csv_cell(" / ".join(member.participant.name for member in registration.participant_memberships) or registration.participant.name),
            _csv_cell(ticket.category.entry_type if ticket.category else "singles"),
        ] if member_headers else []
        writer.writerow([
            _csv_cell(registration.registration_reference),
            _csv_cell(registration.participant.name),
            _csv_cell(registration.participant.email),
            _csv_cell(registration.participant.phone),
            _csv_cell(ticket.category.name if ticket.category else None),
            _csv_cell(ticket.name),
            _csv_cell(_csv_amount(registration.total_amount_paise)),
            _csv_cell(registration.payment_status),
            _csv_cell(registration.status),
            _csv_cell(payment.utr_reference if payment else None),
            _csv_cell(registration.created_at),
            _csv_cell("checked_in" if is_checked_in else "not_checked_in"),
            *member_values,
            *dynamic_values,
        ])
    record_audit(
        db,
        actor_user_id=user.id,
        action="organizer_registrations_exported",
        resource_type="event",
        resource_id=event_id,
        metadata={"row_count": len(rows), "filter_count": sum(value is not None for value in (
            category_id, ticket_id, status_filter, search, participant_search, email_search,
            phone_search, registration_reference, payment_status, check_in_status,
        ))},
    )
    db.commit()
    return output.getvalue()


def export_organizer_addons_csv(db: Session, user, *, event_id: UUID) -> str:
    """Export one operational row per selected add-on on confirmed entries."""
    event = _authorized_event_for_organizer(db, user, event_id)
    if event is None:
        raise ValueError("Event not found")
    addon_definitions = [a for a in (event.addon_config or {}).get("addons", []) if isinstance(a, dict) and a.get("id")]
    rows = db.execute(_organizer_registration_query(db, user, event_id=event_id, status_filter="confirmed", visibility_event_ids=[event_id]).order_by(Registration.created_at.desc(), Registration.id.desc()).limit(_MAX_CSV_EXPORT_ROWS + 1)).unique().all()
    if len(rows) > _MAX_CSV_EXPORT_ROWS:
        raise CsvExportTooLargeError(f"Export exceeds the {_MAX_CSV_EXPORT_ROWS}-row limit")
    output = io.StringIO(newline="")
    writer = csv.writer(output, lineterminator="\r\n")
    writer.writerow(["Add-on", "Option", "Quantity", "Amount", "Registration reference", "Participant", "Email", "Phone", "Ticket", "Checked in", "Registered at"])
    row_count = 0
    for registration, _ in rows:
        computed = {a.get("id"): a for a in (registration.computed_total or {}).get("addons", []) if isinstance(a, dict) and a.get("id")}
        for addon in addon_definitions:
            selection = (registration.selections or {}).get(addon["id"])
            if not isinstance(selection, dict):
                continue
            option = selection.get("selected", "")
            quantity = 1 if "selected" in selection else selection.get("qty", 0)
            try: quantity = int(quantity)
            except (TypeError, ValueError): quantity = 0
            if quantity <= 0: continue
            writer.writerow([_csv_cell(addon.get("name", addon["id"])), _csv_cell(option), _csv_cell(quantity), _csv_cell(_csv_amount(computed.get(addon["id"], {}).get("amount_paise", 0))), _csv_cell(registration.registration_reference), _csv_cell(registration.participant.name), _csv_cell(registration.participant.email), _csv_cell(registration.participant.phone), _csv_cell(registration.ticket.name), _csv_cell("checked_in" if registration.checked_in or registration.status == "checked_in" else "not_checked_in"), _csv_cell(registration.created_at)])
            row_count += 1
    record_audit(db, actor_user_id=user.id, action="organizer_addon_exported", resource_type="event", resource_id=event_id, metadata={"row_count": row_count})
    db.commit()
    return output.getvalue()


def _reload_organizer_registration(db: Session, registration_id):
    registration = db.scalar(registration_query().where(Registration.id == registration_id))
    if registration is None:
        raise ValueError("Registration not found")
    event = db.get(Event, registration.event_id)
    return registration, event


def _lock_order_for_registration(db: Session, registration_id):
    return db.scalar(
        select(Order)
        .join(OrderItem, OrderItem.order_id == Order.id)
        .where(OrderItem.registration_id == registration_id)
        .with_for_update(of=Order).execution_options(populate_existing=True)
    )


def _release_reservation(ticket: Ticket, quantity: int) -> None:
    ticket.quantity_reserved = max(0, ticket.quantity_reserved - quantity)


def decide_registration_payment(
    db: Session,
    user,
    event_id,
    registration_id,
    *,
    decision: str,
    reason: str | None = None,
    send_confirmation_emails: bool = True,
    confirmation_registration_ids: list[UUID] | None = None,
):
    if decision not in {"approve", "reject"}:
        raise ValueError("Unsupported payment decision")
    if decision == "reject" and not reason:
        raise ValueError("A rejection reason is required")

    db.scalar(select(Event).where(Event.id == event_id).with_for_update().execution_options(populate_existing=True))
    registration = db.scalar(
        _scoped_registration_query(user).where(
            Registration.id == registration_id,
            Registration.event_id == event_id,
        ).with_for_update(of=Registration).execution_options(populate_existing=True)
    )
    if registration is None:
        raise ValueError("Registration not found")
    if registration.payment is not None and registration.payment.payment_gateway == "cashfree":
        raise ValueError("Cashfree payments are confirmed only by provider verification")
    order = _lock_order_for_registration(db, registration.id)
    all_batch = _registrations_for_order(db, order.id, locked=True) if order is not None else [registration]
    batch = [child for child in all_batch if child.status in _REVIEWABLE_REGISTRATION_STATES]
    if not batch:
        return _reload_organizer_registration(db, registration.id)
    payments: dict[UUID, Payment] = {}
    tickets: dict[UUID, Ticket] = {}
    for child in batch:
        payment = db.scalar(select(Payment).where(Payment.registration_id == child.id).with_for_update().execution_options(populate_existing=True))
        ticket = db.scalar(select(Ticket).where(Ticket.id == child.ticket_id).with_for_update().execution_options(populate_existing=True))
        if payment is None or ticket is None:
            raise ValueError("Registration payment data is incomplete")
        payments[child.id] = payment
        tickets[child.id] = ticket
    now = utc_now()

    # Approval mode is currently limited to fully free events. Keep the
    # reservation while the organizer reviews the submitted details.
    if any(child.status == "pending_approval" for child in batch):
        if any(child.status != "pending_approval" for child in batch):
            raise ValueError("A registration in this order is in a different review state")
        event = db.get(Event, event_id)
        if event is None:
            raise ValueError("Registration not found")
        if any((child.total_amount_paise or 0) > 0 or (child.participant_total_paise or 0) > 0 for child in batch):
            raise ValueError("Organizer approval is currently available only for fully free events")
        required_by_ticket = {}
        for child in batch:
            required_by_ticket[child.ticket_id] = required_by_ticket.get(child.ticket_id, 0) + child.quantity
        if any(tickets[child.id].quantity_reserved < required_by_ticket[child.ticket_id] for child in batch):
            raise ValueError("A registration reservation is no longer available")
        if decision == "reject":
            for child in batch:
                payment = payments[child.id]
                ticket = tickets[child.id]
                _release_reservation(ticket, child.quantity)
                child.reserved_until = None
                child.status = "rejected"
                child.payment_status = "rejected"
                payment.status = "rejected"
                payment.reviewed_by = user.id
                payment.reviewed_at = now
                payment.decision_reason = reason
                record_audit(
                    db,
                    actor_user_id=user.id,
                    action="registration_rejected",
                    resource_type="registration",
                    resource_id=child.id,
                    metadata={"decision": decision, "approvalMode": True, "batchSize": len(batch)},
                )
            order.status = "cancelled"
            if not any(payment.payment_gateway == "cashfree" for payment in payments.values()):
                sync_event_payment(db, order)
            db.commit()
            return _reload_organizer_registration(db, registration.id)

        for child in batch:
            payment = payments[child.id]
            child.reserved_until = None
            payment.reviewed_by = user.id
            payment.reviewed_at = now
            payment.decision_reason = reason
            ticket = tickets[child.id]
            _release_reservation(ticket, child.quantity)
            ticket.quantity_sold += child.quantity
            event.participants += child.quantity
            child.status = "confirmed"
            child.payment_status = "not_required"
            payment.status = "not_required"
            payment.paid_at = now
            child.ticket_token_hash = hash_opaque_token(ticket_token_for_registration(child))
            from app.services.approval_notifications import queue_notification
            queue_notification(db, child, approved=True)
            record_audit(
                db,
                actor_user_id=user.id,
                action="registration_approved",
                resource_type="registration",
                resource_id=child.id,
                metadata={"decision": decision, "approvalMode": True, "paymentRequired": False, "batchSize": len(batch)},
            )
        order.status = "paid"
        sync_event_payment(db, order)
        db.commit()
        reloaded = _reload_organizer_registration(db, registration.id)
        if send_confirmation_emails:
            from app.services.email_service import send_registration_confirmation
            for child in batch:
                try:
                    child_reg = db.scalar(registration_query().where(Registration.id == child.id))
                    if child_reg is not None:
                        send_registration_confirmation(db, child_reg)
                except Exception:
                    pass
        if confirmation_registration_ids is not None:
            confirmation_registration_ids.extend(child.id for child in batch)
        return reloaded

    if all(
        (child.status == "confirmed" and payments[child.id].status == "approved")
        if decision == "approve"
        else (child.status == "rejected" and payments[child.id].status == "rejected")
        for child in batch
    ):
        record_audit(
            db,
            actor_user_id=user.id,
            action="payment_approval_idempotent" if decision == "approve" else "payment_rejection_idempotent",
            resource_type="registration",
            resource_id=registration.id,
            metadata={"decision": decision, "alreadyFinalized": True, "batchSize": len(batch)},
        )
        db.commit()
        return _reload_organizer_registration(db, registration.id)

    if any(
        child.status not in _REVIEWABLE_REGISTRATION_STATES
        or (
            payments[child.id].status not in _REVIEWABLE_PAYMENT_STATES
            and not (child.status == "AWAITING_SPORTPASS_CREDITS" and payments[child.id].status == "approved")
        )
        for child in batch
    ):
        raise ValueError("A registration in this order is no longer awaiting payment review")
    if any(tickets[child.id].quantity_reserved < child.quantity for child in batch):
        raise ValueError("A registration reservation is no longer available")

    event = db.get(Event, event_id)
    if decision == "approve" and event is not None:
        try:
            # The savepoint makes a multi-registration order all-or-nothing:
            # no earlier debit survives when a later registration is short.
            with db.begin_nested():
                for child in batch:
                    payment = payments[child.id]
                    # Cashfree collects the platform fee in the payment flow; only Direct UPI/manual payments consume Credits.
                    if payment.payment_gateway not in CREDIT_CHARGEABLE_PAYMENT_GATEWAYS or not (child.platform_fee_paise or 0):
                        continue
                    debit_credits(db, organization_id=event.organization_id, amount=child.platform_fee_paise, transaction_type=CREDIT_REGISTRATION_DEBIT, description="SportPass fee for confirmed registration", source_type="REGISTRATION", source_id=str(child.id), event_id=child.event_id, registration_id=child.id, created_by=user.id)
        except CreditValidationError:
            for blocked in batch:
                blocked.status = "AWAITING_SPORTPASS_CREDITS"
            db.commit()
            return _reload_organizer_registration(db, registration.id)
    for child in batch:
        payment = payments[child.id]
        ticket = tickets[child.id]
        payment.reviewed_by = user.id
        payment.reviewed_at = now
        payment.decision_reason = reason
        child.reserved_until = None
        _release_reservation(ticket, child.quantity)
        if decision == "approve":
            ticket.quantity_sold += child.quantity
            if event is not None:
                event.participants += child.quantity
            child.status = "confirmed"
            child.payment_status = "approved"
            payment.status = "approved"
            payment.paid_at = now
            if not child.confirmation_token_hash:
                child.confirmation_token_hash = hash_opaque_token(_confirmation_token())
                child.confirmation_token_expires_at = confirmation_token_expires_at(now)
            child.ticket_token_hash = hash_opaque_token(ticket_token_for_registration(child))
        else:
            child.status = "rejected"
            child.payment_status = "rejected"
            payment.status = "rejected"
        record_audit(
            db,
            actor_user_id=user.id,
            action="payment_approved" if decision == "approve" else "payment_rejected",
            resource_type="registration",
            resource_id=child.id,
            metadata={"decision": decision, "hasUtr": bool(payment.utr_reference), "batchSize": len(batch)},
        )
    if order is not None:
        order.status = "paid" if decision == "approve" else "cancelled"
        sync_event_payment(db, order)
    db.commit()
    reloaded = _reload_organizer_registration(db, registration.id)

    # Send confirmation email with PDF ticket to all approved registrations in the batch.
    # Organizer HTTP requests pass send_confirmation_emails=False and dispatch
    # this work after the response; direct service callers retain the legacy
    # synchronous behavior by default.
    if decision == "approve" and confirmation_registration_ids is not None:
        confirmation_registration_ids.extend(child.id for child in batch)
    if decision == "approve" and send_confirmation_emails:
        from app.services.email_service import send_registration_confirmation
        for child in batch:
            try:
                child_reg = db.scalar(
                    registration_query().where(Registration.id == child.id)
                )
                if child_reg is not None:
                    send_registration_confirmation(db, child_reg)
            except Exception:
                # Email must never block or fail the approval.
                pass

    return reloaded


def load_confirmation_registration(db: Session, confirmation_token: str) -> Registration | None:
    registration = db.scalar(
        registration_query()
        .where(
            Registration.confirmation_token_hash == hash_opaque_token(confirmation_token),
            Registration.confirmation_token_expires_at.is_not(None),
            Registration.confirmation_token_expires_at > utc_now(),
        )
        .with_for_update()
    )
    if registration is None:
        return None

    return registration


def serialize_participant_registration(registration: Registration, event: Event, *, db: "Session | None" = None) -> dict:
    ticket = registration.ticket
    serialized_ticket = serialize_ticket(registration)
    result = {
        "id": str(registration.id),
        "registrationReference": registration.registration_reference,
        "allocationNumber": registration.allocation_number if registration.allocation_status == "published" else None,
        "raceResult": None,
        "event": {
            "id": str(event.id),
            "name": event.name,
            "date": event.date,
            "location": event.location,
            "whatsappGroupUrl": event.whatsapp_group_url if serialized_ticket is not None else None,
        },
        "participantName": registration.participant.name,
        "participants": [_member_payload(member) for member in registration.participant_memberships],
        "participantCount": registration.participant_count,
        "ticketType": {
            "name": ticket.name,
            "category": ticket.category.name if ticket.category else None,
        },
        "amountPaise": registration.total_amount_paise,
        "baseAmountPaise": registration.total_amount_paise,
        "platformFeePaise": registration.platform_fee_paise,
        "platformFeeBearer": registration.platform_fee_bearer,
        "participantTotalPaise": registration.participant_total_paise if registration.participant_total_paise is not None else registration.total_amount_paise,
        "responses": registration.responses or {},
        "selections": registration.selections or {},
        "computedTotal": registration.computed_total or {},
        "currency": "INR",
        "status": registration.status,
        "checkInStatus": "checked_in" if registration.checked_in or registration.status == "checked_in" else "not_checked_in",
        "checkedInAt": registration.checked_in_at,
        "paymentStatus": registration.payment_status,
        "ticket": serialized_ticket,
        "refund": None,
        "refundEligible": False,
        "refundIneligibleReason": None,
    }

    # Populate refund info when a db session is available
    if db is not None:
        from models import RaceResult
        published_result = db.scalar(select(RaceResult).where(
            RaceResult.registration_id == registration.id,
            RaceResult.event_id == event.id,
            RaceResult.result_set_status == "published",
        ))
        if published_result is not None:
            result["raceResult"] = {
                "status": published_result.result_status,
                "rank": published_result.rank,
                "finishTime": str(published_result.finish_time) if published_result.finish_time is not None else None,
            }
        refund = db.scalar(
            select(Refund)
            .where(Refund.registration_id == registration.id)
            .order_by(Refund.created_at.desc())
        )
        if refund:
            result["refund"] = {
                "id": str(refund.id),
                "status": refund.status,
                "requestedRefundAmount": refund.requested_refund_amount,
                "approvedRefundAmount": refund.approved_refund_amount,
                "refundUtr": refund.refund_utr,
                "refundedAt": refund.refunded_at.isoformat() if refund.refunded_at else None,
                "confirmedAt": refund.confirmed_at.isoformat() if refund.confirmed_at else None,
            }
        else:
            # Check eligibility inline (avoids circular import with refund_service)
            eligible = False
            reason = "This event does not have a refund policy"
            if registration.status in ("confirmed", "checked_in") and registration.payment_status in ("approved", "not_required"):
                event_obj = db.get(Event, registration.event_id)
                if event_obj and event_obj.refund_policy_enabled and event_obj.refund_policy_type != "no_refund":
                    import datetime as _dt
                    if event_obj.refund_cutoff_at is not None:
                        cutoff = event_obj.refund_cutoff_at
                        if cutoff.tzinfo is None:
                            cutoff = cutoff.replace(tzinfo=_dt.timezone.utc)
                        if _dt.datetime.now(_dt.timezone.utc) > cutoff:
                            reason = "The refund cutoff date has passed"
                        else:
                            eligible = True
                            reason = None
                    else:
                        eligible = True
                        reason = None
                elif event_obj and event_obj.refund_policy_type == "no_refund":
                    reason = "This event does not allow refunds after registration"
            else:
                reason = "Registration is not confirmed or payment not approved"
            result["refundEligible"] = eligible
            result["refundIneligibleReason"] = reason

    return result


def _owned_participant_registration_query(user_id):
    return (
        select(Registration, Event)
        .join(Event, Event.id == Registration.event_id)
        .options(
            selectinload(Registration.participant),
            selectinload(Registration.participant_memberships).selectinload(RegistrationParticipant.participant),
            selectinload(Registration.ticket).selectinload(Ticket.category),
            selectinload(Registration.payment),
        )
        .where(Registration.user_id == user_id)
    )


def link_verified_contact_registrations(db: Session, user: User) -> int:
    conditions = []
    if user.email_verified_at is not None and user.normalized_email:
        conditions.append(Participant.normalized_email == user.normalized_email)
    if user.phone_verified_at is not None and user.normalized_phone:
        conditions.append(Participant.normalized_phone == user.normalized_phone)
    if not conditions:
        return 0

    candidates = db.scalars(
        select(Registration)
        .join(Participant, Participant.id == Registration.participant_id)
        .where(Registration.user_id.is_(None), or_(*conditions))
        .with_for_update()
    ).all()
    linked = 0
    for registration in candidates:
        if registration.user_id is not None:
            continue
        registration.user_id = user.id
        linked += 1
        record_audit(
            db,
            actor_user_id=user.id,
            action="registration_auto_linked",
            resource_type="registration",
            resource_id=registration.id,
            metadata={"match": "verified_contact"},
        )
    if linked:
        db.commit()
    return linked


def list_my_registrations(db: Session, user: User) -> list[dict]:
    link_verified_contact_registrations(db, user)
    rows = db.execute(
        _owned_participant_registration_query(user.id)
        .order_by(Registration.created_at.desc())
        .limit(100)
    ).all()
    return [serialize_participant_registration(registration, event, db=db) for registration, event in rows]


def _load_claim_registration(db: Session, registration_reference: str):
    return db.scalar(
        registration_query()
        .where(Registration.registration_reference == registration_reference)
        .with_for_update()
    )


def claim_registration(db: Session, user: User, *, registration_reference: str, claim_code: str) -> dict:
    registration = _load_claim_registration(db, registration_reference)
    if registration is None:
        raise ValueError("Registration not found or claim failed")
    if registration.user_id == user.id:
        registration_result, event = _reload_organizer_registration(db, registration.id)
        return serialize_participant_registration(registration_result, event)
    if registration.user_id is not None:
        raise ValueError("Registration not found or claim failed")

    now = utc_now()
    expires_at = registration.claim_code_expires_at
    if registration.claim_code_claimed_at is not None or not registration.claim_code_hash or expires_at is None:
        record_audit(
            db,
            actor_user_id=user.id,
            action="registration_claim_failed",
            resource_type="registration",
            resource_id=None,
            metadata={"reason": "expired_or_consumed"},
        )
        db.commit()
        raise ValueError("Registration not found or claim failed")
    if expires_at.tzinfo is None:
        expires_at = expires_at.replace(tzinfo=dt.timezone.utc)
    if now >= expires_at or not hmac.compare_digest(registration.claim_code_hash, hash_opaque_token(claim_code)):
        record_audit(
            db,
            actor_user_id=user.id,
            action="registration_claim_failed",
            resource_type="registration",
            resource_id=None,
            metadata={"reason": "invalid_claim"},
        )
        db.commit()
        raise ValueError("Registration not found or claim failed")

    registration.user_id = user.id
    registration.claim_code_claimed_at = now
    registration.claim_code_hash = None
    record_audit(
        db,
        actor_user_id=user.id,
        action="registration_claimed",
        resource_type="registration",
        resource_id=registration.id,
        metadata={"match": "claim_code"},
    )
    db.commit()
    registration_result, event = _reload_organizer_registration(db, registration.id)
    return serialize_participant_registration(registration_result, event)


def _lock_event_order(db: Session, order_id):
    """Lifecycle entry gate: event inventory first, then the fresh order.

    Call before making local mutations; refreshing must not discard pending work.
    """
    event_ids = db.scalars(select(Registration.event_id).join(
        OrderItem, OrderItem.registration_id == Registration.id
    ).where(OrderItem.order_id == order_id).distinct()).all()
    for event_id in sorted(event_ids, key=str):
        db.scalar(select(Event).where(Event.id == event_id).with_for_update()
                  .execution_options(populate_existing=True))
    return db.scalar(select(Order).where(Order.id == order_id).with_for_update()
                     .execution_options(populate_existing=True))


def _registrations_for_order(db: Session, order_id, *, locked: bool = False) -> list[Registration]:
    statement = (
        select(Registration)
        .join(OrderItem, OrderItem.registration_id == Registration.id)
        .where(OrderItem.order_id == order_id)
        .options(
            selectinload(Registration.participant),
            selectinload(Registration.participant_memberships).selectinload(RegistrationParticipant.participant),
            selectinload(Registration.ticket).selectinload(Ticket.category),
            selectinload(Registration.payment),
            selectinload(Registration.user),
        )
        .order_by(Registration.created_at, Registration.id)
    )
    if locked:
        statement = statement.with_for_update(of=Registration).execution_options(populate_existing=True)
    return list(db.scalars(statement).all())


def create_guest_batch_registration(db: Session, payload, *, idempotency_key: str | None, user_id=None, request_ip: str | None = None) -> tuple[list[Registration], list[str], list[str | None]]:
    fingerprint = _registration_fingerprint(payload, actor_id=user_id, flow="batch")
    # Acquire the common event gate before looking up a completed request.
    # This makes concurrent identical submissions replay instead of conflicting.
    db.scalar(select(Event).where(Event.id == payload.event_id).with_for_update()
              .execution_options(populate_existing=True))
    existing = _load_idempotent_registration(db, idempotency_key, fingerprint)
    if existing is not None:
        order = _lock_order_for_registration(db, existing.id)
        if payload.waitlist_token:
            from app.services.waitlist_service import resolve
            entry = resolve(db, payload.waitlist_token)
            if entry.registration_id != existing.id or entry.event_id != payload.event_id:
                raise ValueError("Invitation does not match this checkout")
            return [existing], [hashlib.sha256(f"waitlist-confirmation:{payload.waitlist_token}".encode()).hexdigest()], []
        return _registrations_for_order(db, order.id) if order is not None else [existing], [], []

    event = db.scalar(
        select(Event)
        # Fee calculation uses the organizer pricing profile. Eagerly load it
        # with the locked event so batch checkout cannot fail on a late lazy
        # load after participant rows have already been flushed.
        .options(selectinload(Event.payment_settings), selectinload(Event.organization))
        .where(Event.id == payload.event_id)
        .with_for_update()
    )
    if event is None:
        raise ValueError("Event or ticket not found")
    if event.status != "published" or event.archived_at is not None:
        raise ValueError("Event is not available for registration")
    if event_has_ended(event):
        raise ValueError("This event has ended and is no longer accepting registrations")
    if registration_is_closed(event):
        raise ValueError("Registration is closed")

    entries = payload.effective_entries
    from app.services.waitlist_service import consume_offer
    invitation = consume_offer(db, event, payload)
    requested_participants = sum(len(entry.participants) for entry in entries)
    if _capacity_used(db, event.id) + requested_participants > event.max_participants:
        raise ValueError("Event is full; join the waiting list")
    ticket_ids = {entry.ticket_id for entry in entries}
    tickets = {
        ticket.id: ticket
        for ticket in db.scalars(
            select(Ticket).options(selectinload(Ticket.category)).where(Ticket.id.in_(ticket_ids)).with_for_update()
        ).all()
    }
    if len(tickets) != len(ticket_ids) or any(ticket.event_id != payload.event_id for ticket in tickets.values()):
        raise ValueError("Event or ticket not found")

    now = utc_now()
    for ticket in tickets.values():
        if not ticket.is_active:
            raise ValueError("Ticket is not available")
        for value, label in ((ticket.sale_start, "Ticket sales have not opened"), (ticket.sale_end, "Ticket sales have closed")):
            if value is None:
                continue
            aware_value = value if value.tzinfo else value.replace(tzinfo=dt.timezone.utc)
            if label.endswith("opened") and now < aware_value:
                raise ValueError(label)
            if label.endswith("closed") and now > aware_value:
                raise ValueError(label)
    requested_by_ticket: dict[UUID, int] = {}
    for entry in entries:
        requested_by_ticket[entry.ticket_id] = requested_by_ticket.get(entry.ticket_id, 0) + 1
    for ticket_id, requested in requested_by_ticket.items():
        if tickets[ticket_id].available < requested:
            raise ValueError(f"Not enough spots left for {tickets[ticket_id].name}")
        # Team categories: only one team entry may be registered per order.
        ticket = tickets[ticket_id]
        is_team_ticket = ticket.category is not None and ticket.category.entry_type == "team"
        if is_team_ticket and requested > 1:
            raise ValueError("Only one team can be registered per order")

    field_config, addon_config = normalize_event_configs(event.field_config, event.addon_config)
    if event.approval_required and not any(field["id"] == "email" for field in field_config.get("fields", [])):
        field_config["fields"].append({"id": "email", "label": "Email", "type": "email", "required": True, "predefined": True, "order": 10000})
    waiver_extra_fields = _waiver_extra_fields(event)
    pickup_extra_fields = _pickup_extra_fields(event)
    minor_extra_fields = _minor_extra_fields(event)
    prepared: list[dict] = []
    for entry in entries:
        ticket = tickets[entry.ticket_id]
        get_adapter(event.category).validate_registration(ticket.category, len(entry.participants))
        first_responses = dict(entry.participants[0].responses or {})
        shared_email, shared_phone = _resolve_shared_contact(
            getattr(entry, "email", None),
            getattr(entry, "phone", None),
            first_responses,
        )
        member_responses: list[dict] = []
        normalized_selections: dict = {}
        computed_total: dict | None = None
        is_team = ticket.category is not None and ticket.category.entry_type == "team"
        for index, member in enumerate(entry.participants):
            responses, selections, member_total = calculate_registration_total(
                field_config,
                addon_config,
                _merge_shared_contact(dict(member.responses or {}), shared_email, shared_phone),
                entry.selections,
                base_fee_paise=ticket.price,
                is_team_member=(is_team and index > 0),
                # The waiver applies to the primary registrant only; pickup
                # selection is per participant, so it is validated/stored for
                # every row (including non-primary team members).
                extra_required_fields=waiver_extra_fields if index == 0 else None,
                per_participant_fields=[*(pickup_extra_fields or []), *(minor_extra_fields or [])],
            )
            member_responses.append(responses)
            if index == 0:
                normalized_selections = selections
                computed_total = member_total
        assert computed_total is not None
        minor_indexes = _validate_minor_requirements(event, member_responses, user_id=user_id)
        validate_category_members(ticket.category, event.start_date.date() if event.start_date else utc_now().date(), member_responses)
        computed_total["fieldConfig"] = field_config
        computed_total["addonConfig"] = addon_config
        _snapshot_registration_terms(computed_total, event)
        amount_paise = computed_total["totalPaise"]
        if event.approval_required and not member_responses[0].get("email"):
            raise ValueError("Email is required for organizer approval and ticket notifications")
        if event.approval_required:
            computed_total["organizerApprovalRequired"] = True
        if invitation is not None and invitation.waive_payment:
            computed_total["waivedOriginalTotalPaise"] = amount_paise
            computed_total["totalPaise"] = 0
            computed_total["waitlistPaymentWaived"] = True
            amount_paise = 0
        if event.approval_required and amount_paise > 0:
            raise ValueError("Organizer approval is currently available only for fully free events")
        if amount_paise > 0 and event.payment_collection_method == "DIRECT_UPI" and event.payment_settings is None:
            raise ValueError("Manual UPI payment settings are not configured")
        pricing = compute_participant_pricing(db, base_amount_paise=amount_paise, fee_bearer=event.platform_fee_bearer, organization=event.organization, participant_count=len(member_responses))
        computed_total["platformFeePaise"] = pricing["platformFeePaise"]
        computed_total["platformFeeBearer"] = pricing["platformFeeBearer"]
        computed_total["participantTotalPaise"] = pricing["participantTotalPaise"]
        if event.approval_required and pricing["participantTotalPaise"] > 0:
            raise ValueError("Organizer approval is currently available only for fully free events")
        prepared.append({
            "entry": entry,
            "member_responses": member_responses,
            "responses": member_responses[0],
            "selections": normalized_selections,
            "computed_total": computed_total,
            "amount_paise": amount_paise,
            "pricing": pricing,
            "minor_indexes": minor_indexes,
        })

    # Participant pays the sum of participant totals (base + fee when they bear it).
    total_amount_paise = sum(item["pricing"]["participantTotalPaise"] for item in prepared)
    managed_payment = event.payment_collection_method == "CASHFREE_MANAGED" and total_amount_paise > 0
    if managed_payment and not get_settings().cashfree_ready:
        raise ValueError("Online payments are not available yet")
    if managed_payment and any(not str(item["responses"].get("phone") or "").isdigit()
                               or len(str(item["responses"].get("phone") or "")) != 10 for item in prepared):
        raise ValueError("A 10-digit phone number is required for online payment")
    if total_amount_paise > 0:
        assert_paid_event_available(db, event)
        if not managed_payment:
            validate_manual_upi_settings(event.payment_settings)
    confirmation_tokens: list[str] = []
    claim_codes: list[str | None] = []
    registrations: list[Registration] = []
    for item in prepared:
        entry = item["entry"]
        responses = item["responses"]
        amount_paise = item["amount_paise"]
        pricing = item["pricing"]
        is_free = amount_paise == 0
        confirmation_token = hashlib.sha256(f"waitlist-confirmation:{payload.waitlist_token}".encode()).hexdigest() if invitation is not None else _confirmation_token()
        claim_code = _claim_code() if user_id is None else None
        confirmation_tokens.append(confirmation_token)
        claim_codes.append(claim_code)
        participants = _create_participant_members(db, item["member_responses"])
        ticket = tickets[entry.ticket_id]
        registration = Registration(
            event_id=event.id,
            participant_id=participants[0].id,
            participant_count=len(participants),
            user_id=user_id,
            ticket_id=ticket.id,
            category_id=ticket.category_id,
            status="pending_approval" if event.approval_required else ("confirmed" if is_free else "awaiting_payment"),
            payment_status="not_required" if is_free else "pending",
            quantity=1,
            unit_price_paise=amount_paise,
            total_amount_paise=amount_paise,
            platform_fee_bearer=pricing["platformFeeBearer"],
            platform_fee_paise=pricing["platformFeePaise"],
            participant_total_paise=pricing["participantTotalPaise"],
            responses=responses,
            selections=item["selections"],
            computed_total=item["computed_total"],
            registration_reference=_human_reference(),
            confirmation_token_hash=hash_opaque_token(confirmation_token),
            confirmation_token_expires_at=confirmation_token_expires_at(now),
            claim_code_hash=hash_opaque_token(claim_code) if claim_code else None,
            claim_code_expires_at=now + dt.timedelta(days=7) if claim_code else None,
            utm_source=payload.attribution.utm_source if payload.attribution else None,
            utm_medium=payload.attribution.utm_medium if payload.attribution else None,
            utm_campaign=payload.attribution.utm_campaign if payload.attribution else None,
            utm_term=payload.attribution.utm_term if payload.attribution else None,
            utm_content=payload.attribution.utm_content if payload.attribution else None,
            attribution_captured_at=payload.attribution.captured_at if payload.attribution else None,
        )
        ticket.quantity_reserved += 1
        db.add(registration)
        db.flush()
        _attach_registration_members(db, registration, participants, item["member_responses"])
        _record_guardian_consents(db, registration, participants, item["member_responses"], item["minor_indexes"], user_id=user_id, request_ip=request_ip)
        if is_free and not event.approval_required:
            _release_reservation(ticket, 1)
            ticket.quantity_sold += 1
            event.participants += 1
            registration.ticket_token_hash = hash_opaque_token(ticket_token_for_registration(registration))
        registrations.append(registration)

    order = Order(
        user_id=user_id,
        total_amount=Decimal(total_amount_paise) / Decimal(100),
        total_amount_paise=total_amount_paise,
        currency="INR",
        status="paid" if total_amount_paise == 0 and not event.approval_required else "pending",
        idempotency_key=idempotency_key,
        request_fingerprint=fingerprint,
    )
    db.add(order)
    db.flush()
    for registration in registrations:
        payable_paise = registration.participant_total_paise or 0
        base_paise = registration.total_amount_paise or 0
        amount = Decimal(payable_paise) / Decimal(100)
        db.add(OrderItem(order_id=order.id, registration_id=registration.id, price=amount))
        db.add(Payment(
            order_id=order.id,
            registration_id=registration.id,
            amount=amount,
            expected_amount_paise=payable_paise,
            currency="INR",
            payment_gateway="free" if base_paise == 0 else ("cashfree" if managed_payment else "manual_upi"),
            method="free" if base_paise == 0 else ("cashfree" if managed_payment else "manual_upi"),
            status="not_required" if base_paise == 0 else "pending",
            paid_at=now if base_paise == 0 and not event.approval_required else None,
        ))
        record_audit(db, actor_user_id=user_id, action="registration_created", resource_type="registration", resource_id=registration.id)
        if event.approval_required:
            from app.services.approval_notifications import queue_notification
            queue_notification(db, registration)
    if managed_payment:
        if not event.approval_required:
            ensure_payment(db, plan=PaymentPlan(PaymentMode.CASHFREE_PLATFORM, total_amount_paise,
                sum(reg.platform_fee_paise or 0 for reg in registrations)), event_order_id=order.id)
    else:
        sync_event_payment(db, order)
    if invitation is not None:
        invitation.registration_id = registrations[0].id
        invitation.status = "confirmed" if registrations[0].status == "confirmed" else "booked"
        invitation.payment_due_at = None
        record_audit(db, actor_user_id=user_id, action="waitlist_redeemed", resource_type="waitlist_entry", resource_id=invitation.id,
                     metadata={"registrationId": str(registrations[0].id), "waivePayment": invitation.waive_payment})
    db.commit()
    saved = _registrations_for_order(db, order.id)
    return saved, confirmation_tokens, claim_codes


def create_manual_registration(db: Session, user, payload, *, idempotency_key: str | None):
    fingerprint = _registration_fingerprint(payload, actor_id=user.id, flow="manual")
    existing = _load_idempotent_registration(db, idempotency_key, fingerprint)
    if existing is not None:
        event = db.get(Event, existing.event_id)
        return existing, event

    event = db.scalar(
        select(Event)
        .options(selectinload(Event.payment_settings))
        .where(Event.id == payload.event_id)
        .with_for_update()
    )
    ticket = db.scalar(select(Ticket).options(selectinload(Ticket.category)).where(Ticket.id == payload.ticket_id).with_for_update())
    existing = _load_idempotent_registration(db, idempotency_key, fingerprint)
    if existing is not None:
        return existing, event
    if event is None or ticket is None or ticket.event_id != payload.event_id:
        raise ValueError("Event or ticket not found")
    if event.status != "published" or event.archived_at is not None:
        raise ValueError("Event is not available for registration")
    if not ticket.is_active:
        raise ValueError("Ticket is not available")
    if ticket.available < 1:
        raise ValueError("Ticket is sold out")

    field_config, addon_config = normalize_event_configs(
        event.field_config,
        event.addon_config,
        category_options=sorted({category.distance for category in event.categories if category.distance}),
    )
    waiver_fields = _waiver_extra_fields(event)
    pickup_fields = _pickup_extra_fields(event)
    minor_fields = _minor_extra_fields(event)
    raw_member_responses = [member.responses for member in payload.participants] if payload.participants else [payload.responses]
    if _capacity_used(db, event.id) + len(raw_member_responses) > event.max_participants:
        raise ValueError("Event participant capacity is full")
    get_adapter(event.category).validate_registration(ticket.category, len(raw_member_responses))
    shared_email, shared_phone = _resolve_shared_contact(
        getattr(payload, "email", None),
        getattr(payload, "phone", None),
        dict(raw_member_responses[0] or {}),
    )
    member_responses: list[dict] = []
    selections: dict = {}
    computed_total: dict | None = None
    is_team = ticket.category is not None and ticket.category.entry_type == "team"
    for index, raw_responses in enumerate(raw_member_responses):
        normalized_responses, normalized_selections, member_total = calculate_registration_total(
            field_config,
            addon_config,
            _merge_shared_contact(dict(raw_responses or {}), shared_email, shared_phone),
            payload.selections,
            base_fee_paise=ticket.price,
            is_team_member=(is_team and index > 0),
            extra_required_fields=waiver_fields if index == 0 else None,
            per_participant_fields=[*(pickup_fields or []), *(minor_fields or [])],
        )
        member_responses.append(normalized_responses)
        if index == 0:
            selections = normalized_selections
            computed_total = member_total
    assert computed_total is not None
    # Manual organizer entry cannot establish a guardian declaration from the
    # parent. Keep minor registrations on the public checkout flow so the
    # guardian is the person who makes the declaration.
    minor_indexes = _validate_minor_requirements(event, member_responses, user_id=None)
    validate_category_members(ticket.category, event.start_date.date() if event.start_date else utc_now().date(), member_responses)
    if minor_indexes:
        raise ValueError("Under-18 registrations must be completed by a parent or legal guardian through public checkout")
    responses = member_responses[0]
    computed_total["fieldConfig"] = field_config
    computed_total["addonConfig"] = addon_config
    _snapshot_registration_terms(computed_total, event)
    amount_paise = computed_total["totalPaise"]
    is_free = amount_paise == 0
    # Snapshot the SportPass platform-fee pricing for this manual registration.
    pricing = compute_participant_pricing(db, base_amount_paise=amount_paise, fee_bearer=event.platform_fee_bearer, organization=event.organization, participant_count=len(member_responses))
    platform_fee_paise = pricing["platformFeePaise"]
    participant_total_paise = pricing["participantTotalPaise"]
    computed_total["platformFeePaise"] = platform_fee_paise
    computed_total["platformFeeBearer"] = pricing["platformFeeBearer"]
    computed_total["participantTotalPaise"] = participant_total_paise
    if payload.payment_received and not is_free and payload.received_amount_paise is None:
        raise ValueError("Received payment amount is required for a paid registration")
    if payload.payment_received and not is_free and payload.received_amount_paise <= 0:
        raise ValueError("Received payment amount must be positive")

    now = utc_now()
    confirmation_token = _confirmation_token()
    claim_code = _claim_code()
    participants = _create_participant_members(db, member_responses)

    confirmed = is_free or payload.payment_received
    registration = Registration(
        event_id=event.id,
        participant_id=participants[0].id,
        participant_count=len(participants),
        user_id=None,
        ticket_id=ticket.id,
        category_id=ticket.category_id,
        status="confirmed" if confirmed else "awaiting_payment",
        payment_status="not_required" if is_free else "approved" if payload.payment_received else "pending",
        source="manual",
        quantity=1,
        unit_price_paise=amount_paise,
        total_amount_paise=amount_paise,
        platform_fee_bearer=pricing["platformFeeBearer"],
        platform_fee_paise=platform_fee_paise,
        participant_total_paise=participant_total_paise,
        responses=responses,
        selections=selections,
        computed_total=computed_total,
        registration_reference=_human_reference(),
        confirmation_token_hash=hash_opaque_token(confirmation_token),
        confirmation_token_expires_at=confirmation_token_expires_at(now),
        claim_code_hash=hash_opaque_token(claim_code),
        claim_code_expires_at=now + dt.timedelta(days=7),
    )
    ticket.quantity_reserved += 1
    db.add(registration)
    db.flush()
    _attach_registration_members(db, registration, participants, member_responses)
    if confirmed and not is_free and registration.platform_fee_paise > 0:
        try:
            debit_credits(db, organization_id=event.organization_id, amount=registration.platform_fee_paise, transaction_type=CREDIT_REGISTRATION_DEBIT, description="SportPass fee for confirmed manual registration", source_type="REGISTRATION", source_id=str(registration.id), event_id=registration.event_id, registration_id=registration.id, created_by=user.id)
        except CreditValidationError:
            confirmed = False
            registration.status = "AWAITING_SPORTPASS_CREDITS"
    if confirmed:
        _release_reservation(ticket, 1)
        ticket.quantity_sold += 1
        event.participants += 1
        registration.ticket_token_hash = hash_opaque_token(ticket_token_for_registration(registration))

    received_amount_paise = payload.received_amount_paise if payload.payment_received and not is_free else None
    # What the participant owes (base + fee when they bear it) drives the order/payment.
    payment_amount_paise = received_amount_paise if received_amount_paise is not None else participant_total_paise
    order = Order(
        user_id=None,
        total_amount=Decimal(participant_total_paise) / Decimal(100),
        total_amount_paise=participant_total_paise,
        currency="INR",
        status="paid" if is_free or payload.payment_received else "pending",
        idempotency_key=idempotency_key,
        request_fingerprint=fingerprint,
    )
    db.add(order)
    db.flush()
    db.add(OrderItem(order_id=order.id, registration_id=registration.id, price=Decimal(participant_total_paise) / Decimal(100)))
    db.add(Payment(
        order_id=order.id,
        registration_id=registration.id,
        amount=Decimal(payment_amount_paise) / Decimal(100),
        received_amount_paise=received_amount_paise,
        expected_amount_paise=participant_total_paise,
        currency="INR",
        payment_gateway="manual_offline",
        method="manual_offline",
        status="not_required" if is_free else "approved" if payload.payment_received else "pending",
        paid_at=now if is_free or payload.payment_received else None,
        reviewed_by=user.id if payload.payment_received and not is_free else None,
        reviewed_at=now if payload.payment_received and not is_free else None,
    ))
    record_audit(
        db,
        actor_user_id=user.id,
        action="manual_registration_created",
        resource_type="registration",
        resource_id=registration.id,
        metadata={
            "payment_received": bool(payload.payment_received),
            "received_amount_paise": received_amount_paise,
            "expected_amount_paise": amount_paise,
        },
    )
    sync_event_payment(db, order)
    db.commit()
    return _reload_organizer_registration(db, registration.id)


def cancel_organizer_registration(db: Session, user, event_id, registration_id, *, reason: str) -> tuple[Registration, Refund | None, WaitlistEntry | None]:
    """Cancel a registration and atomically free its place.

    A cancellation is always allowed before check-in.  A refund request is
    added only when the event's own policy is currently eligible; a passed
    cutoff controls the refund, never whether an organizer can release a
    participant's place.
    """
    event = db.scalar(select(Event).where(Event.id == event_id).with_for_update().execution_options(populate_existing=True))
    registration = db.scalar(select(Registration).where(Registration.id == registration_id, Registration.event_id == event_id).with_for_update().execution_options(populate_existing=True))
    if event is None or registration is None:
        raise ValueError("Registration not found")
    if registration.status == "cancelled":
        existing_refund = db.scalar(select(Refund).where(
            Refund.registration_id == registration.id,
            Refund.status.in_((*REFUND_ACTIVE_STATUSES, REFUND_STATUS_REFUNDED)),
        ).order_by(Refund.created_at.desc()))
        return registration, existing_refund, None
    if registration.status == "checked_in" or registration.checked_in:
        raise ValueError("Checked-in registrations require admin review before cancellation")
    if registration.status not in {"confirmed", "awaiting_payment", "pending_verification", "AWAITING_SPORTPASS_CREDITS"}:
        raise ValueError("This registration cannot be cancelled in its current state")
    refund = db.scalar(select(Refund).where(
        Refund.registration_id == registration.id,
        Refund.status.in_((*REFUND_ACTIVE_STATUSES, REFUND_STATUS_REFUNDED)),
    ).order_by(Refund.created_at.desc()))
    paid = (
        registration.status == "confirmed"
        and registration.payment_status == "approved"
        and (registration.participant_total_paise or registration.total_amount_paise or 0) > 0
    )
    cutoff_open = True
    if event.refund_cutoff_at is not None:
        cutoff = event.refund_cutoff_at
        cutoff = cutoff.replace(tzinfo=dt.timezone.utc) if cutoff.tzinfo is None else cutoff
        cutoff_open = utc_now() <= cutoff
    refund_percentage = event.refund_percentage if event.refund_percentage is not None else 100
    refund_has_value = (
        ((registration.total_amount_paise or 0) * max(0, min(100, refund_percentage))) // 100 > 0
        or bool(event.platform_fee_refundable and registration.platform_fee_bearer == "PARTICIPANT" and registration.platform_fee_paise)
    )
    if (
        refund is None
        and paid
        and event.refund_policy_enabled
        and event.refund_policy_type != "no_refund"
        and cutoff_open
        and refund_has_value
    ):
        from app.services.refund_service import request_refund
        refund = request_refund(
            db,
            registration_id=registration.id,
            actor_user_id=user.id,
            refund_reason=reason[:120],
            participant_comments="Organizer cancelled registration",
            commit=False,
            for_participant=False,
        )
    ticket = db.scalar(select(Ticket).where(Ticket.id == registration.ticket_id).with_for_update().execution_options(populate_existing=True))
    if ticket is None:
        raise ValueError("Ticket not found")
    if registration.status == "confirmed":
        ticket.quantity_sold = max(0, ticket.quantity_sold - registration.quantity)
        event.participants = max(0, event.participants - registration.quantity)
    else:
        _release_reservation(ticket, registration.quantity)
    registration.status = "cancelled"
    registration.reserved_until = None
    # Preserve settled payment history for paid registrations.  Pending and
    # free holds can be marked cancelled because no money has been collected.
    if registration.payment and not paid:
        registration.payment.status = "cancelled"
    # Invitations after cancellation are explicitly controlled by the organizer.
    offered_entry = None
    for entry in db.scalars(select(WaitlistEntry).where(WaitlistEntry.registration_id == registration.id)).all():
        entry.status = "cancelled"
    from app.services.cancellation_notifications import queue_notifications
    queue_notifications(db, registration, refund)
    record_audit(db, actor_user_id=user.id, action="registration_cancelled_by_organizer", resource_type="registration", resource_id=registration.id, metadata={"reason": reason, "refundId": str(refund.id) if refund else None, "waitlistEntryId": str(offered_entry.id) if offered_entry else None})
    db.commit()
    return db.get(Registration, registration.id), refund, offered_entry


def load_registration_batch(db: Session, registration: Registration) -> list[Registration]:
    order = db.scalar(
        select(Order)
        .join(OrderItem, OrderItem.order_id == Order.id)
        .where(OrderItem.registration_id == registration.id)
    )
    return _registrations_for_order(db, order.id) if order is not None else [registration]


# ---------------------------------------------------------------------------
# Category transfer
# ---------------------------------------------------------------------------

def transfer_registration_category(
    db: Session,
    user,
    event_id: UUID,
    registration_id: UUID,
    *,
    target_ticket_id: UUID,
    reason: str | None = None,
) -> tuple[Registration, Event]:
    """Move a registration to a different ticket / category within the same event.

    Business rules
    ──────────────
    • All registration statuses are eligible.
    • Entry-type mismatches (e.g. singles → team) are blocked.
    • Sold-out target tickets are allowed but a warning is appended to the
      audit metadata so the caller can surface it to the organiser.
    • The base and participant totals follow the new ticket price while the
      snapshotted SportPass fee and fee bearer remain unchanged.
    • The old ticket's quantity_sold is decremented; the new ticket's
      quantity_sold is incremented.
    • Bib / allocation number is cleared (reset to unassigned) because
      number ranges differ per category.
    • An audit record is written with before/after snapshot.
    • The payment record (if any) has expected_amount_paise updated to the
      new participant total so the organiser sees the right "expected" amount.
    • A human-readable transfer note is appended to registration.responses
      under "__transfer_notes" so the organiser history is preserved.
    """
    from models import EventCategory  # local import to avoid circular at module level

    # ── load + lock registration ────────────────────────────────────────────
    db.scalar(select(Event).where(Event.id == event_id).with_for_update().execution_options(populate_existing=True))
    registration = db.scalar(
        _scoped_registration_query(user)
        .where(
            Registration.id == registration_id,
            Registration.event_id == event_id,
        )
        .with_for_update(of=Registration).execution_options(populate_existing=True)
    )
    if registration is None:
        raise ValueError("Registration not found")

    event = db.scalar(select(Event).where(Event.id == event_id))
    if event is None:
        raise ValueError("Event not found")

    # ── load target ticket ──────────────────────────────────────────────────
    target_ticket = db.scalar(
        select(Ticket).where(Ticket.id == target_ticket_id).with_for_update().execution_options(populate_existing=True)
    )
    if target_ticket is None or target_ticket.event_id != event_id:
        raise ValueError("Target ticket not found for this event")

    if target_ticket.id == registration.ticket_id:
        raise ValueError("Participant is already in this category")

    # ── load old ticket ─────────────────────────────────────────────────────
    old_ticket = db.scalar(
        select(Ticket).where(Ticket.id == registration.ticket_id).with_for_update().execution_options(populate_existing=True)
    )
    if old_ticket is None:
        raise ValueError("Original ticket not found")

    # ── entry-type compatibility ─────────────────────────────────────────────
    old_category = db.scalar(
        select(EventCategory).where(EventCategory.id == old_ticket.category_id)
    ) if old_ticket.category_id else None

    target_category = db.scalar(
        select(EventCategory).where(EventCategory.id == target_ticket.category_id)
    ) if target_ticket.category_id else None

    old_entry_type = old_category.entry_type if old_category else "singles"
    new_entry_type = target_category.entry_type if target_category else "singles"

    if old_entry_type != new_entry_type:
        raise ValueError(
            f"Cannot transfer: entry type mismatch "
            f"('{old_entry_type}' → '{new_entry_type}'). "
            f"Please remove and re-register with the correct entry format."
        )

    # ── sold-out warning (non-blocking) ─────────────────────────────────────
    sold_out = target_ticket.available <= 0
    now = utc_now()

    # ── update the base without recalculating the registration fee snapshot ─
    new_base_paise = (target_ticket.price or 0) * (registration.quantity or 1)
    snapshotted_fee_paise = registration.platform_fee_paise or 0
    snapshotted_bearer = registration.platform_fee_bearer or "ORGANIZER"
    new_participant_total_paise = new_base_paise + (snapshotted_fee_paise if snapshotted_bearer == "PARTICIPANT" else 0)
    old_base_paise = registration.total_amount_paise or 0
    price_diff_paise = new_base_paise - old_base_paise

    # ── snapshot for audit ───────────────────────────────────────────────────
    old_snapshot = {
        "ticketId": str(old_ticket.id),
        "ticketName": old_ticket.name,
        "categoryName": old_category.name if old_category else None,
        "totalAmountPaise": old_base_paise,
        "platformFeePaise": registration.platform_fee_paise,
        "allocationNumber": registration.allocation_number,
    }
    new_snapshot = {
        "ticketId": str(target_ticket.id),
        "ticketName": target_ticket.name,
        "categoryName": target_category.name if target_category else None,
        "totalAmountPaise": new_base_paise,
        "platformFeePaise": snapshotted_fee_paise,
    }

    # ── update ticket inventory ──────────────────────────────────────────────
    old_ticket.quantity_sold = max(0, (old_ticket.quantity_sold or 0) - (registration.quantity or 1))
    target_ticket.quantity_sold = (target_ticket.quantity_sold or 0) + (registration.quantity or 1)

    # ── update registration ──────────────────────────────────────────────────
    registration.ticket_id = target_ticket.id
    registration.category_id = target_ticket.category_id
    registration.total_amount_paise = new_base_paise
    registration.unit_price_paise = target_ticket.price or 0
    registration.participant_total_paise = new_participant_total_paise

    # clear allocation — number ranges differ per category
    registration.allocation_number = None
    registration.allocation_status = "unassigned"
    registration.allocation_assigned_at = None
    registration.allocation_updated_at = None

    # ── update payment expected amount ───────────────────────────────────────
    payment = db.scalar(
        select(Payment).where(Payment.registration_id == registration.id).with_for_update().execution_options(populate_existing=True)
    )
    if payment is not None:
        payment.expected_amount_paise = new_participant_total_paise

    # ── append transfer note to responses ────────────────────────────────────
    transfer_note = (
        f"[{now.strftime('%Y-%m-%d %H:%M')} UTC] Transferred from "
        f"'{old_category.name if old_category else old_ticket.name}' → "
        f"'{target_category.name if target_category else target_ticket.name}'."
    )
    if price_diff_paise > 0:
        transfer_note += (
            f" Additional amount owed: ₹{price_diff_paise / 100:.2f}. "
            "Please collect from the participant directly."
        )
    elif price_diff_paise < 0:
        transfer_note += (
            f" Refund applicable: ₹{abs(price_diff_paise) / 100:.2f}. "
            "Issue refund to the participant directly."
        )
    if reason:
        transfer_note += f" Reason: {reason}"
    if sold_out:
        transfer_note += " ⚠ Target category was at capacity at the time of transfer."

    existing_notes: list = list(registration.responses.get("__transfer_notes", []))
    existing_notes.append(transfer_note)
    registration.responses = {**registration.responses, "__transfer_notes": existing_notes}

    # ── audit ────────────────────────────────────────────────────────────────
    record_audit(
        db,
        actor_user_id=user.id,
        action="registration_category_transferred",
        resource_type="registration",
        resource_id=registration.id,
        metadata={
            "eventId": str(event_id),
            "reason": reason,
            "priceDiffPaise": price_diff_paise,
            "soldOutWarning": sold_out,
            "before": old_snapshot,
            "after": new_snapshot,
        },
    )
    db.commit()
    return _reload_organizer_registration(db, registration.id)
