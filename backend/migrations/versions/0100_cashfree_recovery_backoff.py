"""Persist bounded Cashfree payment recovery scheduling."""
from alembic import op
import sqlalchemy as sa

revision = "0100_cashfree_recovery_backoff"
down_revision = "0099_guest_guardian_declarations"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column("checkout_payments", sa.Column("recovery_attempts", sa.Integer(), nullable=False, server_default="0"))
    for name in ("recovery_started_at", "recovery_next_at", "recovery_stopped_at"):
        op.add_column("checkout_payments", sa.Column(name, sa.DateTime(timezone=True), nullable=True))
    op.add_column("checkout_payments", sa.Column("recovery_reason", sa.String(120), nullable=True))


def downgrade():
    for name in ("recovery_reason", "recovery_stopped_at", "recovery_next_at", "recovery_started_at", "recovery_attempts"):
        op.drop_column("checkout_payments", name)
