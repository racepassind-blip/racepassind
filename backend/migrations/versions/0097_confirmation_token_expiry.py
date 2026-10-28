"""Expire private confirmation links after a bounded lifetime."""

from alembic import op
import sqlalchemy as sa


revision = "0097_confirmation_token_expiry"
down_revision = "0096_query_support_indexes"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "registrations",
        sa.Column("confirmation_token_expires_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.execute(
        """
        UPDATE registrations
        SET confirmation_token_expires_at = created_at + INTERVAL '7 days'
        WHERE confirmation_token_hash IS NOT NULL
          AND confirmation_token_expires_at IS NULL
        """
    )


def downgrade() -> None:
    op.drop_column("registrations", "confirmation_token_expires_at")
