"""Add indexes for reverse membership and settlement lookup paths."""

from alembic import op


revision = "0096_query_support_indexes"
down_revision = "0095_cashfree_webhook_deliveries"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_index("ix_events_public_status_archived_start", "events", ["status", "archived_at", "start_date"])
    op.create_index("ix_product_listings_public_status_created", "product_listings", ["status", "created_at"])
    op.create_index("ix_audit_logs_resource_created", "audit_logs", ["resource_type", "resource_id", "created_at"])
    op.create_index(
        "ix_managed_registration_collections_receipt_id",
        "managed_registration_collections",
        ["receipt_id"],
    )


def downgrade() -> None:
    op.drop_index("ix_audit_logs_resource_created", table_name="audit_logs")
    op.drop_index("ix_product_listings_public_status_created", table_name="product_listings")
    op.drop_index("ix_events_public_status_archived_start", table_name="events")
    op.drop_index("ix_managed_registration_collections_receipt_id", table_name="managed_registration_collections")
