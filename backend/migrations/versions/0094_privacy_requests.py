"""Add privacy-rights request tracking."""

from alembic import op
import sqlalchemy as sa


revision = "0094_privacy_requests"
down_revision = "0093_merchandise_settlements"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "privacy_requests",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("user_id", sa.Uuid(), nullable=True),
        sa.Column("registration_id", sa.Uuid(), nullable=True),
        sa.Column("request_type", sa.String(length=32), nullable=False),
        sa.Column("status", sa.String(length=32), server_default="received", nullable=False),
        sa.Column("requester_email_hash", sa.String(length=64), nullable=True),
        sa.Column("registration_reference", sa.String(length=160), nullable=True),
        sa.Column("verification_method", sa.String(length=40), nullable=True),
        sa.Column("details", sa.Text(), nullable=True),
        sa.Column("requested_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("resolved_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("resolution_note", sa.Text(), nullable=True),
        sa.Column("request_ip_hash", sa.String(length=64), nullable=True),
        sa.ForeignKeyConstraint(["registration_id"], ["registrations.id"]),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"]),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_privacy_requests_status_requested_at", "privacy_requests", ["status", "requested_at"])
    op.create_index("ix_privacy_requests_user_id", "privacy_requests", ["user_id"])
    op.create_index("ix_privacy_requests_registration_id", "privacy_requests", ["registration_id"])
    op.create_index("ix_privacy_requests_requester_email_hash", "privacy_requests", ["requester_email_hash"])
    op.create_index("ix_privacy_requests_registration_reference", "privacy_requests", ["registration_reference"])


def downgrade() -> None:
    op.drop_index("ix_privacy_requests_registration_reference", table_name="privacy_requests")
    op.drop_index("ix_privacy_requests_requester_email_hash", table_name="privacy_requests")
    op.drop_index("ix_privacy_requests_registration_id", table_name="privacy_requests")
    op.drop_index("ix_privacy_requests_user_id", table_name="privacy_requests")
    op.drop_index("ix_privacy_requests_status_requested_at", table_name="privacy_requests")
    op.drop_table("privacy_requests")
