from __future__ import annotations

import datetime as dt
import unittest
import uuid

from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session

from app.services.registration_service import (
    decide_registration_payment,
    list_pending_registrations,
)
from db import Base
from models import (
    Event,
    Order,
    OrderItem,
    Organization,
    OrganizationMember,
    Participant,
    Payment,
    Registration,
    Ticket,
    User,
)


class RegistrationDecisionTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.engine = create_engine("sqlite:///:memory:", connect_args={"check_same_thread": False})
        Base.metadata.create_all(cls.engine)

    def _create_registration(self, db: Session, *, user: User, organization: Organization, expired: bool = False, approval_required: bool = False, price_paise: int = 10000):
        event = Event(
            organization=organization,
            name="Test 10K",
            description="Test event",
            category="running",
            location_name="Bengaluru",
            country="India",
            max_participants=100,
            status="published",
            distance="10 km",
            participants=0,
            rules=[],
            approval_required=approval_required,
        )
        db.add(event)
        db.flush()
        ticket = Ticket(
            event_id=event.id,
            name="Regular",
            description="Race entry",
            price=price_paise,
            currency="INR",
            quantity_total=10,
            quantity_sold=0,
            quantity_reserved=1,
            is_active=True,
        )
        participant = Participant(name="Runner", email="runner@example.test", normalized_email="runner@example.test")
        db.add_all([ticket, participant])
        db.flush()
        registration = Registration(
            event_id=event.id,
            participant_id=participant.id,
            ticket_id=ticket.id,
            status="pending_approval" if approval_required else "pending_verification",
            payment_status="pending" if approval_required else "pending_verification",
            quantity=1,
            unit_price_paise=price_paise,
            total_amount_paise=price_paise,
            registration_reference=f"RP-{uuid.uuid4().hex[:8].upper()}",
            confirmation_token_hash=uuid.uuid4().hex,
            reserved_until=dt.datetime.now(dt.timezone.utc) - dt.timedelta(minutes=1) if expired else dt.datetime.now(dt.timezone.utc) + dt.timedelta(minutes=20),
        )
        db.add(registration)
        db.flush()
        order = Order(total_amount=price_paise / 100, total_amount_paise=price_paise, currency="INR", status="pending")
        db.add(order)
        db.flush()
        db.add(OrderItem(order_id=order.id, registration_id=registration.id, price=price_paise / 100))
        db.add(
            Payment(
                order_id=order.id,
                registration_id=registration.id,
                amount=price_paise / 100,
                expected_amount_paise=price_paise,
                method="free" if price_paise == 0 else "manual_upi",
                currency="INR",
                payment_gateway="free" if price_paise == 0 else "manual_upi",
                status="not_required" if price_paise == 0 else ("pending" if approval_required else "reference_submitted"),
                utr_reference=None if approval_required else "UTR123456",
            )
        )
        db.commit()
        return registration.id, ticket.id, event.id

    def _create_user_and_org(self, db: Session, name: str):
        user = User(
            name=name,
            email=f"{name.lower()}@example.test",
            normalized_email=f"{name.lower()}@example.test",
            password_hash="test-hash",
            role="organizer",
            is_active=True,
        )
        organization = Organization(name=f"{name} Events", status="active")
        db.add_all([user, organization])
        db.flush()
        db.add(OrganizationMember(organization_id=organization.id, user_id=user.id, member_role="organizer"))
        db.commit()
        return user, organization

    def test_organizer_can_list_and_approve_once_without_double_selling(self) -> None:
        with Session(self.engine) as db:
            user, organization = self._create_user_and_org(db, "OrganizerA")
            registration_id, ticket_id, event_id = self._create_registration(db, user=user, organization=organization)

            pending = list_pending_registrations(db, user)
            self.assertEqual(len(pending), 1)
            self.assertEqual(pending[0]["paymentStatus"], "pending_verification")

            decide_registration_payment(db, user, event_id, registration_id, decision="approve")
            ticket = db.get(Ticket, ticket_id)
            self.assertEqual(ticket.quantity_reserved, 0)
            self.assertEqual(ticket.quantity_sold, 1)

            decide_registration_payment(db, user, event_id, registration_id, decision="approve")
            ticket = db.get(Ticket, ticket_id)
            self.assertEqual(ticket.quantity_reserved, 0)
            self.assertEqual(ticket.quantity_sold, 1)
            registration = db.get(Registration, registration_id)
            self.assertEqual(registration.status, "confirmed")

    def test_organizer_cannot_access_another_organizations_registration(self) -> None:
        with Session(self.engine) as db:
            owner, organization = self._create_user_and_org(db, "OwnerA")
            other_user, other_organization = self._create_user_and_org(db, "OwnerB")
            registration_id, ticket_id, event_id = self._create_registration(db, user=owner, organization=organization)

            self.assertEqual(list_pending_registrations(db, other_user), [])
            with self.assertRaises(ValueError):
                decide_registration_payment(db, other_user, event_id, registration_id, decision="approve")
            ticket = db.get(Ticket, ticket_id)
            self.assertEqual(ticket.quantity_reserved, 1)
            self.assertEqual(ticket.quantity_sold, 0)
            self.assertIsNotNone(other_organization)

    def test_event_scope_rejects_registration_from_another_event(self) -> None:
        with Session(self.engine) as db:
            user, organization = self._create_user_and_org(db, "OrganizerEventScope")
            registration_id, ticket_id, event_id = self._create_registration(db, user=user, organization=organization)
            other_event = Event(
                organization=organization,
                name="Other event",
                description="Other event",
                category="running",
                location_name="Bengaluru",
                country="India",
                max_participants=100,
                status="published",
                distance="5 km",
                participants=0,
                rules=[],
            )
            db.add(other_event)
            db.flush()

            with self.assertRaises(ValueError):
                decide_registration_payment(db, user, other_event.id, registration_id, decision="approve")
            ticket = db.get(Ticket, ticket_id)
            self.assertEqual(ticket.quantity_reserved, 1)
            self.assertEqual(ticket.quantity_sold, 0)
            self.assertEqual(db.get(Registration, registration_id).event_id, event_id)

    def test_rejection_releases_reservation_and_requires_reason(self) -> None:
        with Session(self.engine) as db:
            user, organization = self._create_user_and_org(db, "OrganizerC")
            registration_id, ticket_id, event_id = self._create_registration(db, user=user, organization=organization)

            with self.assertRaises(ValueError):
                decide_registration_payment(db, user, event_id, registration_id, decision="reject")
            decide_registration_payment(db, user, event_id, registration_id, decision="reject", reason="UTR could not be verified")
            ticket = db.get(Ticket, ticket_id)
            registration = db.get(Registration, registration_id)
            self.assertEqual(ticket.quantity_reserved, 0)
            self.assertEqual(ticket.quantity_sold, 0)
            self.assertEqual(registration.status, "rejected")

    def test_organizer_can_approve_after_old_reservation_deadline(self) -> None:
        with Session(self.engine) as db:
            user, organization = self._create_user_and_org(db, "OrganizerD")
            registration_id, ticket_id, event_id = self._create_registration(db, user=user, organization=organization, expired=True)

            decide_registration_payment(db, user, event_id, registration_id, decision="approve")
            ticket = db.get(Ticket, ticket_id)
            registration = db.get(Registration, registration_id)
            self.assertEqual(ticket.quantity_reserved, 0)
            self.assertEqual(ticket.quantity_sold, 1)
            self.assertEqual(registration.status, "confirmed")

    def test_approval_mode_confirms_free_registration_and_sells_once(self) -> None:
        with Session(self.engine) as db:
            user, organization = self._create_user_and_org(db, "ApprovalOwner")
            registration_id, ticket_id, event_id = self._create_registration(
                db, user=user, organization=organization, approval_required=True, price_paise=0
            )

            decide_registration_payment(db, user, event_id, registration_id, decision="approve")
            registration = db.get(Registration, registration_id)
            ticket = db.get(Ticket, ticket_id)
            self.assertEqual(registration.status, "confirmed")
            self.assertEqual(registration.payment_status, "not_required")
            self.assertEqual(ticket.quantity_reserved, 0)
            self.assertEqual(ticket.quantity_sold, 1)

    def test_approval_mode_rejection_releases_reserved_inventory(self) -> None:
        with Session(self.engine) as db:
            user, organization = self._create_user_and_org(db, "ApprovalRejectOwner")
            registration_id, ticket_id, event_id = self._create_registration(
                db, user=user, organization=organization, approval_required=True, price_paise=0
            )

            decide_registration_payment(db, user, event_id, registration_id, decision="reject", reason="Not eligible")
            registration = db.get(Registration, registration_id)
            ticket = db.get(Ticket, ticket_id)
            self.assertEqual(registration.status, "rejected")
            self.assertEqual(ticket.quantity_reserved, 0)
            self.assertEqual(ticket.quantity_sold, 0)


if __name__ == "__main__":
    unittest.main()
