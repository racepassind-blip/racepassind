"""Add explicit under-18 event settings and guardian consent records."""

from alembic import op
import sqlalchemy as sa


revision = "0098_child_guardian_consent"
down_revision = "0097_confirmation_token_expiry"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "events",
        sa.Column("allow_under_18", sa.Boolean(), server_default=sa.false(), nullable=False),
    )
    op.add_column("users", sa.Column("adult_attested_at", sa.DateTime(timezone=True), nullable=True))
    op.add_column("users", sa.Column("adult_attestation_version", sa.String(length=40), nullable=True))
    op.create_table(
        "guardian_consents",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("registration_id", sa.Uuid(), nullable=False),
        sa.Column("participant_id", sa.Uuid(), nullable=False),
        sa.Column("guardian_user_id", sa.Uuid(), nullable=False),
        sa.Column("guardian_name", sa.String(length=160), nullable=False),
        sa.Column("guardian_email", sa.String(length=320), nullable=False),
        sa.Column("consent_version", sa.String(length=40), server_default="guardian-consent-v1", nullable=False),
        sa.Column("consented_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.ForeignKeyConstraint(["registration_id"], ["registrations.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["participant_id"], ["participants.id"]),
        sa.ForeignKeyConstraint(["guardian_user_id"], ["users.id"]),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("registration_id", "participant_id", name="uq_guardian_consents_registration_participant"),
    )
    op.create_index("ix_guardian_consents_registration_id", "guardian_consents", ["registration_id"])
    op.create_index("ix_guardian_consents_participant_id", "guardian_consents", ["participant_id"])
    op.create_index("ix_guardian_consents_guardian_user_id", "guardian_consents", ["guardian_user_id"])


def downgrade() -> None:
    op.drop_index("ix_guardian_consents_guardian_user_id", table_name="guardian_consents")
    op.drop_index("ix_guardian_consents_participant_id", table_name="guardian_consents")
    op.drop_index("ix_guardian_consents_registration_id", table_name="guardian_consents")
    op.drop_table("guardian_consents")
    op.drop_column("users", "adult_attestation_version")
    op.drop_column("users", "adult_attested_at")
    op.drop_column("events", "allow_under_18")
