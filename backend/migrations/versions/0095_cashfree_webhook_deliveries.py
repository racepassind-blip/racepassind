"""Deduplicate authenticated Cashfree webhook deliveries."""

from alembic import op
import sqlalchemy as sa


revision = "0095_cashfree_webhook_deliveries"
down_revision = "0094_privacy_requests"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "cashfree_webhook_deliveries",
        sa.Column("digest", sa.String(length=64), nullable=False),
        sa.Column("event_type", sa.String(length=80), nullable=False),
        sa.Column("provider_order_id", sa.String(length=120), nullable=False),
        sa.Column("provider_payment_id", sa.String(length=120), nullable=False),
        sa.Column("received_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.PrimaryKeyConstraint("digest"),
    )
    op.create_index(
        "ix_cashfree_webhook_deliveries_provider_order_id",
        "cashfree_webhook_deliveries",
        ["provider_order_id"],
    )


def downgrade() -> None:
    op.drop_index(
        "ix_cashfree_webhook_deliveries_provider_order_id",
        table_name="cashfree_webhook_deliveries",
    )
    op.drop_table("cashfree_webhook_deliveries")
