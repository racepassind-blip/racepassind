"""Allow guest guardian declarations for under-18 registrations."""

from alembic import op
import sqlalchemy as sa


revision = "0099_guest_guardian_declarations"
down_revision = "0098_child_guardian_consent"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.alter_column("guardian_consents", "guardian_user_id", existing_type=sa.Uuid(), nullable=True)
    op.alter_column("guardian_consents", "guardian_email", existing_type=sa.String(length=320), nullable=True)
    op.add_column(
        "guardian_consents",
        sa.Column("guardian_relationship", sa.String(length=80), nullable=True),
    )
    op.add_column(
        "guardian_consents",
        sa.Column("guardian_phone", sa.String(length=32), nullable=True),
    )
    op.add_column(
        "guardian_consents",
        sa.Column("consent_ip_hash", sa.String(length=64), nullable=True),
    )
    # Existing account-based consent records predate the relationship field.
    # Keep them valid while new guest declarations must provide it at runtime.
    op.execute(
        "UPDATE guardian_consents SET guardian_relationship = 'Parent or legal guardian' "
        "WHERE guardian_relationship IS NULL"
    )
    op.alter_column("guardian_consents", "guardian_relationship", nullable=False)


def downgrade() -> None:
    op.drop_column("guardian_consents", "consent_ip_hash")
    op.drop_column("guardian_consents", "guardian_phone")
    op.drop_column("guardian_consents", "guardian_relationship")
    op.alter_column("guardian_consents", "guardian_email", existing_type=sa.String(length=320), nullable=False)
    # A downgrade cannot safely recreate the removed account requirement for
    # guest rows, so deployments should not downgrade after guest records exist.
    op.alter_column("guardian_consents", "guardian_user_id", existing_type=sa.Uuid(), nullable=False)
