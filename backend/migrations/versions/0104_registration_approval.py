"""Add organizer approval mode for event registrations."""

from alembic import op
import sqlalchemy as sa


revision = "0104_registration_approval"
down_revision = "0103_registration_guards"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "events",
        sa.Column("approval_required", sa.Boolean(), server_default=sa.text("false"), nullable=False),
    )


def downgrade() -> None:
    op.drop_column("events", "approval_required")
