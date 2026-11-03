import unittest
import io
from urllib.parse import parse_qs, urlparse
from unittest.mock import Mock, patch
from PIL import Image
from fastapi import UploadFile, HTTPException
from starlette.datastructures import Headers
from uuid import UUID, uuid4

from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from db import Base, get_db
from models import Organization, OrganizationPaymentDestination, ProductListing, ProductOrder, ProductImage
from app.api.v1.products import upload_image, serialize_listing, list_listings, update_listing, set_status, ListingInput, StatusInput, inventory_summary, product_fee_preview, ProductFeePreview
from app.api.v1.products import review, DecisionInput
from app.api.deps import require_csrf
from app.infrastructure.storage.factory import get_storage_service
from main import app


LISTING_ID = UUID("33333333-3333-3333-3333-333333333333")
PRODUCT_ID = UUID("11111111-1111-1111-1111-111111111111")
VARIANT_ID = UUID("22222222-2222-2222-2222-222222222222")


class ProductSalesE2ETests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
        Base.metadata.create_all(cls.engine)
        cls.Session = sessionmaker(bind=cls.engine)

        def db_override():
            db = cls.Session()
            try:
                yield db
            finally:
                db.close()

        app.dependency_overrides[get_db] = db_override
        app.dependency_overrides[require_csrf] = lambda: None
        app.dependency_overrides[get_storage_service] = lambda: None
        cls.client = TestClient(app)

    @classmethod
    def tearDownClass(cls):
        app.dependency_overrides.clear()
        Base.metadata.drop_all(cls.engine)

    def setUp(self):
        db = self.Session()
        db.query(ProductImage).delete()
        db.query(ProductOrder).delete()
        db.query(ProductListing).delete()
        db.query(OrganizationPaymentDestination).delete()
        db.query(Organization).delete()
        organization = Organization(name="E2E Sports", status="active", allow_direct_upi=True, paid_verification_status="VERIFIED")
        db.add(organization)
        db.flush()
        destination = OrganizationPaymentDestination(
            organization_id=organization.id,
            upi_id="seller@upi",
            payee_name="E2E Sports",
            status="APPROVED",
        )
        db.add(destination)
        db.flush()
        db.add(ProductListing(
            id=LISTING_ID,
            organization_id=organization.id,
            name="Race Day Store",
            description="Breakfast for pickup",
            catalog={
                "listing_type": "products",
                "products": [{
                    "id": str(PRODUCT_ID), "name": "Breakfast", "description": "Fresh box",
                    "image_ids": [], "size_chart_image_id": None, "customization_label": None,
                    "active": True,
                    "variants": [{"id": str(VARIANT_ID), "label": "Vegetarian", "price_paise": 15000, "stock": 10, "options": {}}],
                }],
                "max_units_per_order": 3, "fulfillment": "pickup", "pickup_instructions": "Collect at Gate 1",
            },
            status="published", fee_bearer="PARTICIPANT", upi_id="seller@upi", payee_name="E2E Sports",
            payment_destination_id=destination.id,
        ))
        db.commit()
        db.close()

    def test_uploaded_chart_and_gallery_survive_new_session(self):
        self.place_test_order()
        storage = Mock()
        storage.put_private.side_effect = ["front.png", "back.png", "chart.png"]
        storage.get_read_url.side_effect = lambda key, ttl: f"https://media.test/{key}?signed=fresh"
        payload = io.BytesIO()
        Image.new("RGB", (100, 100), "white").save(payload, format="PNG")
        db = self.Session()
        for kind in ["product", "product", "size"]:
            file = UploadFile(io.BytesIO(payload.getvalue()), filename="image.png", headers=Headers({"content-type": "image/png"}))
            with patch("app.api.v1.products.get_authorized_organization"), patch("app.services.media_service.record_audit"):
                upload_image(LISTING_ID, product_id=PRODUCT_ID, kind=kind, file=file, db=db, user=Mock(id=None), storage=storage)
        db.close()
        with self.Session() as fresh:
            item = fresh.get(ProductListing, LISTING_ID)
            for private in [True, False]:
                result = serialize_listing(fresh, item, storage, private=private)
                product = result["catalog"]["products"][0]
                self.assertEqual(len(product["image_ids"]), 2)
                self.assertEqual(result["images"][product["size_chart_image_id"]], "https://media.test/chart.png?signed=fresh")
                self.assertTrue(all(result["images"][image_id] for image_id in product["image_ids"]))

    def test_draft_can_have_no_products_but_cannot_be_published(self):
        with self.Session() as db, patch("app.api.v1.products.get_authorized_organization"):
            item = db.get(ProductListing, LISTING_ID)
            item.catalog = {**item.catalog, "products": []}
            item.status = "draft"
            db.commit()
            self.assertEqual(serialize_listing(db, item, None, private=True)["catalog"]["products"], [])
            with self.assertRaises(HTTPException) as error:
                set_status(LISTING_ID, StatusInput(status="published"), db=db, user=Mock(id=None))
            self.assertEqual(error.exception.status_code, 422)

    def test_published_store_cannot_remove_every_product(self):
        with self.Session() as db, patch("app.api.v1.products.get_authorized_organization"):
            payload = self.editor_payload(db)
            payload.catalog.products = []
            with self.assertRaises(HTTPException) as error:
                update_listing(LISTING_ID, payload, db=db, user=Mock(id=None), storage=None)
            self.assertEqual(error.exception.status_code, 422)

    def test_directory_reports_actionable_order_counts(self):
        order = self.place_test_order()
        with self.Session() as db:
            db.get(ProductOrder, UUID(order["id"])).status = "under_review"
            db.commit()
            listings = list_listings(db=db, user=Mock(role="admin"), storage=None)
            self.assertEqual(listings[0]["order_summary"], {"payment_review": 1, "ready_for_pickup": 0})

    def place_test_order(self):
        response = self.client.post(f"/api/v1/products/{LISTING_ID}/orders", json={
            **self.cart(2), "buyer_name": "Test Buyer", "buyer_email": "buyer@example.com",
            "buyer_phone": "+919999999999", "request_key": str(uuid4()), "access_token": "a" * 64,
        })
        self.assertEqual(response.status_code, 200)
        return response.json()

    def test_reference_reloads_cancelled_order_after_listing_lock(self):
        from sqlalchemy import update
        from app.api.v1 import products
        order_id = UUID(self.place_test_order()["id"])
        original_listing = products.listing
        with self.Session() as db:
            cached = db.get(ProductOrder, order_id)

            def cancel_before_lock(*args, **kwargs):
                # Simulate another transaction committing while the reader waits.
                db.execute(update(ProductOrder).where(ProductOrder.id == order_id)
                           .values(status="cancelled", reserved_until=None)
                           .execution_options(synchronize_session=False))
                return original_listing(*args, **kwargs)

            with patch.object(products, "listing", side_effect=cancel_before_lock):
                with self.assertRaises(HTTPException) as caught:
                    products.submit_reference(order_id, products.ReferenceInput(reference="123456789012"),
                                              x_order_token="a" * 64, db=db)
            self.assertEqual(caught.exception.status_code, 409)
            self.assertEqual(cached.status, "cancelled")
            self.assertIsNone(cached.payment_reference)

    def test_cashfree_success_does_not_confirm_stale_cancelled_order(self):
        from dataclasses import replace
        from sqlalchemy import update
        from models import CheckoutPayment
        from app.services.cashfree_registration_service import reconcile_product_order
        from tests.test_cashfree_payment_review import ReviewGateway
        order_id = UUID(self.place_test_order()["id"])
        gateway = ReviewGateway()
        verify = gateway.verify_payment
        gateway.verify_payment = lambda payment, **kwargs: replace(
            verify(payment, **kwargs), payment_id="stale-cancelled-payment")
        with self.Session() as db, patch("app.services.cashfree_registration_service.CashfreeGateway", return_value=gateway):
            payment = db.query(CheckoutPayment).filter_by(product_order_id=order_id).one()
            payment.mode, payment.fee_funding = "CASHFREE_PLATFORM", "WITHHOLD"
            payment.provider_account = gateway.account
            payment.provider_environment = gateway.environment
            payment.provider_order_id = "product_stale_cancelled"
            db.commit()
            cached = db.get(ProductOrder, order_id)
            self.assertEqual(cached.status, "awaiting_payment")
            db.execute(update(ProductOrder).where(ProductOrder.id == order_id)
                       .values(status="cancelled", reserved_until=None)
                       .execution_options(synchronize_session=False))
            self.assertEqual(cached.status, "awaiting_payment")
            self.assertEqual(reconcile_product_order(db, provider_order_id="product_stale_cancelled"),
                             "paid_needs_review")
            self.assertEqual(cached.status, "cancelled")

    def test_publish_and_close_keep_saved_payment_method(self):
        with self.Session() as db, patch("app.api.v1.products.get_authorized_organization"):
            item = db.get(ProductListing, LISTING_ID)
            self.assertEqual(set_status(LISTING_ID, StatusInput(status="published"), db=db, user=Mock(id=None))["status"], "published")
            self.assertEqual(set_status(LISTING_ID, StatusInput(status="closed"), db=db, user=Mock(id=None))["status"], "closed")
            self.assertEqual(item.payment_method, "DIRECT_UPI")

    def test_cashfree_local_timeout_keeps_stock_reserved(self):
        import datetime as dt
        from app.api.v1.products import expire_orders
        from app.services.auth_service import utc_now
        order_id = UUID(self.place_test_order()["id"])
        with self.Session() as db:
            order = db.get(ProductOrder, order_id)
            order.snapshot = {**order.snapshot, "payment_method": "CASHFREE_PLATFORM"}
            order.reserved_until = utc_now() - dt.timedelta(minutes=1)
            db.commit()
            item = db.get(ProductListing, LISTING_ID)
            expire_orders(db, item)
            self.assertEqual(order.status, "awaiting_payment")
            self.assertEqual(item.catalog["products"][0]["variants"][0]["stock"], 8)

    def test_cashfree_status_uses_order_method_after_storefront_switch(self):
        from models import CheckoutPayment
        order_id = UUID(self.place_test_order()["id"])
        with self.Session() as db:
            order = db.get(ProductOrder, order_id)
            order.snapshot = {**order.snapshot, "payment_method": "CASHFREE_PLATFORM"}
            payment = db.query(CheckoutPayment).filter_by(product_order_id=order_id).one()
            payment.mode, payment.fee_funding = "CASHFREE_PLATFORM", "WITHHOLD"
            db.get(ProductListing, LISTING_ID).payment_method = "DIRECT_UPI"
            db.commit()
        response = self.client.post(f"/api/v1/product-orders/{order_id}/cashfree/status", headers={"X-Order-Token": "a" * 64})
        self.assertEqual(response.status_code, 200, response.text)

    def test_provider_expiry_releases_stock_once_but_success_does_not(self):
        import datetime as dt
        from models import CheckoutPayment
        from app.services.auth_service import utc_now
        from app.services.cashfree_registration_service import expire_cashfree_order
        order_id = UUID(self.place_test_order()["id"])
        gateway = Mock(account="merchant", environment="production")
        gateway.recover_session.return_value = {"orderId": "expiry_test"}
        gateway.payment_state.return_value = "successful"
        with self.Session() as db, patch("app.services.cashfree_registration_service.CashfreeGateway", return_value=gateway):
            order = db.get(ProductOrder, order_id)
            order.snapshot = {**order.snapshot, "payment_method": "CASHFREE_PLATFORM"}
            payment = db.query(CheckoutPayment).filter_by(product_order_id=order_id).one()
            payment.mode, payment.provider_account, payment.provider_environment = "CASHFREE_PLATFORM", "merchant", "production"
            payment.provider_order_id = "expiry_test"
            payment.created_at = utc_now() - dt.timedelta(minutes=31)
            db.commit()
            self.assertFalse(expire_cashfree_order(db, payment.id))
            self.assertEqual(db.get(ProductListing, LISTING_ID).catalog["products"][0]["variants"][0]["stock"], 8)
            gateway.payment_state.return_value = "expired"
            self.assertTrue(expire_cashfree_order(db, payment.id))
            self.assertFalse(expire_cashfree_order(db, payment.id))
            self.assertEqual(db.get(ProductListing, LISTING_ID).catalog["products"][0]["variants"][0]["stock"], 10)

    def test_late_cashfree_payment_can_be_refunded_once(self):
        from models import CheckoutPayment, User
        from app.services.cashfree_registration_service import reconcile_product_order
        from app.services.cashfree_payment_review import resolve_payment, reconcile_review_refund
        from tests.test_cashfree_payment_review import ReviewGateway
        order_id = UUID(self.place_test_order()["id"])
        gateway = ReviewGateway()
        with self.Session() as db, patch("app.services.cashfree_registration_service.CashfreeGateway", return_value=gateway), patch("app.services.cashfree_payment_review.CashfreeGateway", return_value=gateway):
            order = db.get(ProductOrder, order_id)
            order.snapshot = {**order.snapshot, "payment_method": "CASHFREE_PLATFORM"}
            order.status = "cancelled"
            payment = db.query(CheckoutPayment).filter_by(product_order_id=order_id).one()
            payment.mode, payment.fee_funding = "CASHFREE_PLATFORM", "WITHHOLD"
            payment.provider_account, payment.provider_environment, payment.provider_order_id = gateway.account, gateway.environment, "product_late"
            admin = User(name="Refund admin", email=f"{uuid4()}@example.test", password_hash="test", role="admin", is_active=True)
            db.add(admin)
            db.commit()
            self.assertEqual(reconcile_product_order(db, provider_order_id="product_late"), "paid_needs_review")
            self.assertEqual(resolve_payment(db, payment_id=payment.id, action="REFUND", reason="Expired merchandise purchase", actor_user_id=admin.id), "PENDING")
            gateway.refund_status = "SUCCESS"
            self.assertEqual(reconcile_review_refund(db, payment_id=payment.id), "REFUNDED")
            self.assertEqual(reconcile_review_refund(db, payment_id=payment.id), "REFUNDED")
            self.assertEqual(order.status, "refunded")
            self.assertEqual(gateway.calls, 1)

    def test_full_product_refund_blocks_pickup_and_restocks_once(self):
        from models import Refund
        from app.services.refund_service import apply_completed_refund
        order_id = UUID(self.place_test_order()["id"])
        with self.Session() as db, patch("app.api.v1.products.get_authorized_organization"):
            order = db.get(ProductOrder, order_id)
            order.status = "confirmed"
            db.commit()
            refund = Refund(id=uuid4(), product_order_id=order_id, is_manual_refund=False,
                            status="REFUNDED", approved_refund_amount=order.snapshot["total_paise"])
            apply_completed_refund(db, refund)
            db.flush()
            apply_completed_refund(db, refund)
            self.assertEqual(order.status, "refunded")
            self.assertEqual(db.get(ProductListing, LISTING_ID).catalog["products"][0]["variants"][0]["stock"], 10)
            with self.assertRaises(HTTPException):
                review(LISTING_ID, order_id, DecisionInput(decision="fulfilled"), db=db, user=Mock(id=None))

    def test_merchandise_finance_isolates_environment_and_reserves_refunds(self):
        from models import CheckoutPayment, CheckoutReceipt, Refund
        from app.services.merchandise_finance import report
        order_id = UUID(self.place_test_order()["id"])
        with self.Session() as db:
            item = db.get(ProductListing, LISTING_ID)
            payment = db.query(CheckoutPayment).filter_by(product_order_id=order_id).one()
            payment.mode, payment.status = "CASHFREE_PLATFORM", "successful"
            payment.provider_account, payment.provider_environment = "merchant", "production"
            db.add(CheckoutReceipt(checkout_payment_id=payment.id, provider="cashfree", account="merchant",
                environment="production", payment_id=str(uuid4()), amount_paise=payment.amount_paise, disposition="confirmed"))
            db.commit()
            result = report(db, organization_ids=[item.organization_id])
            self.assertEqual(result["summary"]["availablePaise"], payment.amount_paise - payment.fee_paise)
            self.assertEqual(report(db, organization_ids=[uuid4()])["items"], [])
            self.assertEqual(report(db, organization_ids=[item.organization_id], environment="sandbox")["summary"]["availablePaise"], 0)
            db.add(Refund(product_order_id=order_id, organizer_id=item.organization_id, payment_provider="CASHFREE",
                payment_method="cashfree", is_manual_refund=False, original_total_paid=payment.amount_paise,
                original_registration_amount=payment.amount_paise, original_platform_fee=payment.fee_paise,
                requested_refund_amount=100, approved_refund_amount=100, refund_reason="Return", status="APPROVED"))
            db.commit()
            self.assertEqual(report(db, organization_ids=[item.organization_id])["summary"]["availablePaise"], payment.amount_paise - payment.fee_paise - 100)

    def test_merchandise_payout_is_idempotent_and_cannot_overpay(self):
        from models import CheckoutPayment, CheckoutReceipt, User, MerchandiseSettlement
        from app.api.v1.products import record_merchandise_payout, MerchandisePayoutInput
        order_id = UUID(self.place_test_order()["id"])
        with self.Session() as db, patch("app.api.v1.products.get_authorized_organization"):
            payment = db.query(CheckoutPayment).filter_by(product_order_id=order_id).one()
            payment.mode, payment.status = "CASHFREE_PLATFORM", "successful"
            payment.provider_account, payment.provider_environment = "merchant", "production"
            admin = User(name="Payout admin", email=f"{uuid4()}@example.test", password_hash="test", role="admin", is_active=True)
            db.add(admin)
            db.add(CheckoutReceipt(checkout_payment_id=payment.id, provider="cashfree", account="merchant",
                environment="production", payment_id=str(uuid4()), amount_paise=payment.amount_paise, disposition="confirmed"))
            db.commit()
            amount = payment.amount_paise - payment.fee_paise
            payload = MerchandisePayoutInput(amount_paise=amount, reference=str(uuid4()), request_key=uuid4())
            first = record_merchandise_payout(LISTING_ID, payload, db=db, user=admin)
            self.assertEqual(record_merchandise_payout(LISTING_ID, payload, db=db, user=admin), first)
            self.assertEqual(db.query(MerchandiseSettlement).filter_by(listing_id=LISTING_ID).count(), 1)
            with self.assertRaises(HTTPException) as error:
                record_merchandise_payout(LISTING_ID, MerchandisePayoutInput(amount_paise=100, reference=str(uuid4()), request_key=uuid4()), db=db, user=admin)
            self.assertEqual(error.exception.status_code, 422)

    def editor_payload(self, db):
        item = db.get(ProductListing, LISTING_ID)
        return ListingInput.model_validate({
            "organization_id": item.organization_id, "name": item.name,
            "description": item.description, "catalog": item.catalog,
            "upi_id": item.upi_id, "payee_name": item.payee_name,
            "fee_bearer": item.fee_bearer,
            "stock_baseline": {str(VARIANT_ID): item.catalog["products"][0]["variants"][0]["stock"]},
        })

    def test_cancel_active_order_restores_stock_once(self):
        for status in ("awaiting_payment", "under_review", "confirmed"):
            with self.subTest(status=status):
                order_id = UUID(self.place_test_order()["id"])
                with self.Session() as db, patch("app.api.v1.products.get_authorized_organization"):
                    db.get(ProductOrder, order_id).status = status
                    db.commit()
                    result = review(LISTING_ID, order_id, DecisionInput(decision="cancel"), db=db, user=Mock(id=None))
                    self.assertEqual(result["status"], "cancelled")
                    review(LISTING_ID, order_id, DecisionInput(decision="cancel"), db=db, user=Mock(id=None))
                    self.assertEqual(db.get(ProductListing, LISTING_ID).catalog["products"][0]["variants"][0]["stock"], 10)
                    with self.assertRaises(HTTPException):
                        review(LISTING_ID, order_id, DecisionInput(decision="approve"), db=db, user=Mock(id=None))

    def test_collected_order_cannot_be_cancelled(self):
        order_id = UUID(self.place_test_order()["id"])
        with self.Session() as db, patch("app.api.v1.products.get_authorized_organization"):
            db.get(ProductOrder, order_id).status = "fulfilled"
            db.commit()
            with self.assertRaises(HTTPException) as error:
                review(LISTING_ID, order_id, DecisionInput(decision="cancel"), db=db, user=Mock(id=None))
            self.assertEqual(error.exception.status_code, 409)
            self.assertEqual(db.get(ProductListing, LISTING_ID).catalog["products"][0]["variants"][0]["stock"], 8)

    def test_only_terminal_orders_can_be_deleted(self):
        from app.api.v1.products import delete_order
        order_id = UUID(self.place_test_order()["id"])
        with self.Session() as db, patch("app.api.v1.products.get_authorized_organization"):
            with self.assertRaises(HTTPException) as error:
                delete_order(LISTING_ID, order_id, db=db, user=Mock(id=None))
            self.assertEqual(error.exception.status_code, 409)
            db.get(ProductOrder, order_id).status = "expired"
            db.commit()
            result = delete_order(LISTING_ID, order_id, db=db, user=Mock(id=None))
            self.assertTrue(result["deleted"])
            self.assertTrue(result["archived"])
            archived = db.get(ProductOrder, order_id)
            self.assertIsNotNone(archived)
            self.assertIsNotNone(archived.archived_at)

    def test_payment_reference_is_required_before_review(self):
        order = self.place_test_order()
        url = f"/api/v1/product-orders/{order['id']}/reference"
        for body in ({}, {"reference": ""}, {"reference": "    "}, {"reference": " 12 "}):
            with self.subTest(body=body):
                response = self.client.post(url, headers={"X-Order-Token": "a" * 64}, json=body)
                self.assertEqual(response.status_code, 422)
        with self.Session() as db:
            stored = db.get(ProductOrder, UUID(order["id"]))
            self.assertEqual(stored.status, "awaiting_payment")
            self.assertIsNone(stored.payment_reference)
        response = self.client.post(url, headers={"X-Order-Token": "a" * 64}, json={"reference": "  UTR12345678  "})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["status"], "under_review")
        self.assertEqual(response.json()["payment_reference"], "UTR12345678")

    def test_payment_approval_does_not_send_confirmation(self):
        order_id = UUID(self.place_test_order()["id"])
        with self.Session() as db, patch("app.api.v1.products.get_authorized_organization"), patch("app.api.v1.products.debit_credits"), patch("app.services.product_order_email.send_email", return_value=Mock(status="SENT")) as send:
            db.get(ProductOrder, order_id).status = "under_review"
            db.commit()
            result = review(LISTING_ID, order_id, DecisionInput(decision="approve"), db=db, user=Mock(id=None))
            self.assertEqual(result["status"], "confirmed")
            self.assertNotIn("email_status", result)
            review(LISTING_ID, order_id, DecisionInput(decision="approve"), db=db, user=Mock(id=None))
            review(LISTING_ID, order_id, DecisionInput(decision="fulfilled"), db=db, user=Mock(id=None))
            send.assert_not_called()

    def test_cashfree_cannot_use_manual_payment_review(self):
        from models import CheckoutPayment
        order_id = UUID(self.place_test_order()["id"])
        with self.Session() as db:
            order = db.get(ProductOrder, order_id)
            order.snapshot = {**order.snapshot, "payment_method": "CASHFREE_PLATFORM"}
            payment = db.query(CheckoutPayment).filter_by(product_order_id=order_id).one()
            payment.mode, payment.fee_funding = "CASHFREE_PLATFORM", "WITHHOLD"
            db.commit()
        response = self.client.post(f"/api/v1/product-orders/{order_id}/reference",
            headers={"X-Order-Token": "a" * 64}, json={"reference": "UTR12345678"})
        self.assertEqual(response.status_code, 409)
        with self.Session() as db, patch("app.api.v1.products.get_authorized_organization"):
            db.get(ProductOrder, order_id).status = "under_review"
            db.commit()
            with self.assertRaises(HTTPException) as error:
                review(LISTING_ID, order_id, DecisionInput(decision="approve"), db=db, user=Mock(id=None))
            self.assertEqual(error.exception.status_code, 409)
            self.assertNotEqual(db.query(CheckoutPayment).filter_by(product_order_id=order_id).one().status, "successful")

    def test_product_refund_persists_method_and_approval_audit(self):
        from models import CheckoutPayment, Refund, AuditLog
        from app.api.v1.cashfree import create_product_cashfree_refund, ProductRefundIn
        order_id = UUID(self.place_test_order()["id"])
        with self.Session() as db:
            payment = db.query(CheckoutPayment).filter_by(product_order_id=order_id).one()
            payment.mode, payment.status = "CASHFREE_PLATFORM", "successful"
            db.commit()
            result = create_product_cashfree_refund(order_id, ProductRefundIn(amount_paise=100, reason="Return requested"), user=Mock(id=None), db=db)
            refund = db.get(Refund, UUID(result["refundId"]))
            self.assertEqual(refund.payment_method, "cashfree")
            audit = db.query(AuditLog).filter_by(resource_id=str(refund.id), action="refund_approved").one()
            self.assertEqual(audit.metadata_json["approvedAmountPaise"], 100)
            with self.assertRaises(HTTPException) as error:
                create_product_cashfree_refund(order_id, ProductRefundIn(amount_paise=100, reason="Return requested"), user=Mock(id=None), db=db)
            self.assertEqual(error.exception.status_code, 409)

    def test_rejection_does_not_send_confirmation(self):
        order_id = UUID(self.place_test_order()["id"])
        with self.Session() as db, patch("app.api.v1.products.get_authorized_organization"), patch("app.services.product_order_email.send_email") as send:
            db.get(ProductOrder, order_id).status = "under_review"
            db.commit()
            review(LISTING_ID, order_id, DecisionInput(decision="reject"), db=db, user=Mock(id=None))
            send.assert_not_called()

    def test_edit_after_order_preserves_reservations_and_order_snapshot(self):
        with self.Session() as db:
            payload = self.editor_payload(db)
        order = self.place_test_order()
        payload.catalog.products[0].name = "Updated jersey"
        payload.catalog.products[0].variants[0].stock = 15  # Add five to the original ten.
        with self.Session() as db, patch("app.api.v1.products.get_authorized_organization"):
            result = update_listing(LISTING_ID, payload, db=db, user=Mock(id=None), storage=None)
            self.assertEqual(result["catalog"]["products"][0]["variants"][0]["stock"], 13)
            stored_order = db.get(ProductOrder, UUID(order["id"]))
            self.assertEqual(stored_order.snapshot["lines"][0]["product_name"], "Breakfast")
        with self.Session() as db:
            payload = self.editor_payload(db)
        payload.catalog.products[0].name = "Another name"
        self.place_test_order()
        with self.Session() as db, patch("app.api.v1.products.get_authorized_organization"):
            result = update_listing(LISTING_ID, payload, db=db, user=Mock(id=None), storage=None)
            self.assertEqual(result["catalog"]["products"][0]["variants"][0]["stock"], 11)

    def test_reject_unsafe_stock_reduction_and_variant_removal(self):
        with self.Session() as db:
            payload = self.editor_payload(db)
        self.place_test_order()
        payload.catalog.products[0].variants[0].stock = 0
        with self.Session() as db, patch("app.api.v1.products.get_authorized_organization"):
            with self.assertRaises(HTTPException) as caught:
                update_listing(LISTING_ID, payload, db=db, user=Mock(), storage=None)
            self.assertEqual(caught.exception.status_code, 409)
        with self.Session() as db:
            payload = self.editor_payload(db)
        payload.catalog.products[0].variants[0].id = uuid4()
        with self.Session() as db, patch("app.api.v1.products.get_authorized_organization"):
            with self.assertRaises(HTTPException) as caught:
                update_listing(LISTING_ID, payload, db=db, user=Mock(), storage=None)
            self.assertEqual(caught.exception.status_code, 409)

    def test_size_summary_counts_units_by_id_and_excludes_inactive_orders(self):
        order = self.place_test_order()
        with self.Session() as db:
            original = db.get(ProductOrder, UUID(order["id"]))
            original.status = "confirmed"
            for index, status in enumerate(["under_review", "fulfilled", "rejected", "expired"]):
                db.add(ProductOrder(listing_id=LISTING_ID, request_key=str(uuid4()), access_hash="test",
                    buyer_name="Buyer", buyer_email="test@example.com", buyer_phone="1234567890",
                    status=status, snapshot=original.snapshot))
            item = db.get(ProductListing, LISTING_ID)
            catalog = {**item.catalog, "products": [{**item.catalog["products"][0], "name": "Renamed jersey"}]}
            item.catalog = catalog
            db.commit()
            with patch("app.api.v1.products.get_authorized_organization"):
                result = inventory_summary(LISTING_ID, db=db, user=Mock(id=None))
            product = result["products"][0]
            self.assertEqual(product["name"], "Renamed jersey")
            row = product["variants"][0]
            self.assertEqual(row["available"], 8)
            self.assertEqual(row["confirmed"], 2)
            self.assertEqual(row["under_review"], 2)
            self.assertEqual(row["fulfilled"], 2)
            self.assertEqual(row["awaiting_payment"], 0)

    def cart(self, quantity):
        return {"lines": [{"product_id": str(PRODUCT_ID), "variant_id": str(VARIANT_ID), "quantity": quantity, "customization": None}]}

    def test_browser_preflight_allows_order_token_for_payment_reference(self):
        response = self.client.options(
            f"/api/v1/product-orders/{uuid4()}/reference",
            headers={
                "Origin": "http://localhost:8080",
                "Access-Control-Request-Method": "POST",
                "Access-Control-Request-Headers": "content-type,x-csrf-token,x-order-token,x-request-id",
            },
        )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.headers["access-control-allow-origin"], "http://localhost:8080")
        self.assertIn("x-order-token", response.headers["access-control-allow-headers"].lower())

    def test_pricing_preview_shows_actual_organizer_net(self):
        with self.Session() as db, patch("app.api.v1.products.get_authorized_organization"):
            organization_id = db.get(ProductListing, LISTING_ID).organization_id
            for bearer, paid, net in [("ORGANIZER", 150000, 144000), ("PARTICIPANT", 156000, 150000)]:
                result = product_fee_preview(ProductFeePreview(organization_id=organization_id, amount_paise=150000, fee_bearer=bearer), db=db, user=Mock(id=None))
                self.assertEqual(result["platformFeePaise"], 6000)
                self.assertEqual(result["customerPaysPaise"], paid)
                self.assertEqual(result["organizerNetPaise"], net)

    def test_fee_bearer_matches_product_preview_cart_and_upi_qr(self):
        from app.services.payment_service import generate_qr_data_url
        for bearer, expected_total in [("PARTICIPANT", 312000), ("ORGANIZER", 300000)]:
            with self.subTest(bearer=bearer):
                with self.Session() as db:
                    item = db.get(ProductListing, LISTING_ID)
                    item.fee_bearer = bearer
                    catalog = dict(item.catalog)
                    catalog["products"] = [{**catalog["products"][0], "variants": [{"id": str(VARIANT_ID), "label": "M", "price_paise": 150000, "stock": 10, "options": {}}]}]
                    item.catalog = catalog
                    db.commit()
                store = self.client.get(f"/api/v1/products/{LISTING_ID}").json()
                preview = store["price_previews"][str(VARIANT_ID)]
                self.assertEqual(preview["participantTotalPaise"], 156000 if bearer == "PARTICIPANT" else 150000)
                quote = self.client.post(f"/api/v1/products/{LISTING_ID}/quote", json=self.cart(2)).json()
                self.assertEqual(quote["total_paise"], expected_total)
                order = self.place_test_order()
                payment = order["snapshot"]["payment"]
                self.assertEqual(order["snapshot"]["platform_fee_paise"], 12000)
                self.assertEqual(payment["amountPaise"], expected_total)
                self.assertEqual(parse_qs(urlparse(payment["upiUri"]).query)["am"], [f"{expected_total / 100:.2f}"])
                self.assertEqual(payment["qrDataUrl"], generate_qr_data_url(payment["upiUri"]))

    def test_public_store_quote_order_and_payment_reference(self):
        discovery = self.client.get("/api/v1/products")
        self.assertEqual(discovery.status_code, 200)
        self.assertEqual(discovery.json()[0]["id"], str(LISTING_ID))

        storefront = self.client.get(f"/api/v1/products/{LISTING_ID}")
        self.assertEqual(storefront.status_code, 200)
        self.assertEqual(storefront.json()["catalog"]["max_units_per_order"], 3)

        quote = self.client.post(f"/api/v1/products/{LISTING_ID}/quote", json=self.cart(2))
        self.assertEqual(quote.status_code, 200)
        self.assertEqual(quote.json()["subtotal_paise"], 30000)
        self.assertGreater(quote.json()["platform_fee_paise"], 0)

        too_many = self.client.post(f"/api/v1/products/{LISTING_ID}/quote", json=self.cart(4))
        self.assertEqual(too_many.status_code, 422)
        self.assertIn("Maximum 3", too_many.json()["detail"])

        token = "a" * 64
        body = {
            **self.cart(2), "buyer_name": "Test Buyer", "buyer_email": "buyer@example.com",
            "buyer_phone": "+919999999999", "request_key": str(uuid4()), "access_token": token,
        }
        placed = self.client.post(f"/api/v1/products/{LISTING_ID}/orders", json=body)
        self.assertEqual(placed.status_code, 200)
        order = placed.json()
        self.assertEqual(order["status"], "awaiting_payment")
        self.assertTrue(order["snapshot"]["payment"]["upiUri"].startswith("upi://pay?"))
        self.assertIn(f"SportPass%20Order%20{order['id']}", order["snapshot"]["payment"]["upiUri"])

        repeated = self.client.post(f"/api/v1/products/{LISTING_ID}/orders", json=body)
        self.assertEqual(repeated.json()["id"], order["id"])

        submitted = self.client.post(
            f"/api/v1/product-orders/{order['id']}/reference",
            headers={"X-Order-Token": token}, json={"reference": "UTR12345678"},
        )
        self.assertEqual(submitted.status_code, 200)
        self.assertEqual(submitted.json()["status"], "under_review")

        db = self.Session()
        listing = db.get(ProductListing, LISTING_ID)
        self.assertEqual(listing.catalog["products"][0]["variants"][0]["stock"], 8)
        db.close()


if __name__ == "__main__":
    unittest.main()
