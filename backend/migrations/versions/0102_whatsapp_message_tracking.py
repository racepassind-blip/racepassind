"""Persist outbound WhatsApp message and delivery tracking."""

from alembic import op
import sqlalchemy as sa


revision = "0102_whatsapp_message_tracking"
down_revision = "0101_traffic_observability"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "whatsapp_messages",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("registration_id", sa.Uuid(), nullable=True),
        sa.Column("event_id", sa.Uuid(), nullable=True),
        sa.Column("triggered_by_user_id", sa.Uuid(), nullable=True),
        sa.Column("message_type", sa.String(length=24), server_default="document", nullable=False),
        sa.Column("recipient_phone", sa.String(length=20), nullable=False),
        sa.Column("status", sa.String(length=24), server_default="queued", nullable=False),
        sa.Column("provider_message_id", sa.String(length=160), nullable=True),
        sa.Column("provider_error_code", sa.String(length=40), nullable=True),
        sa.Column("provider_error_message", sa.String(length=1000), nullable=True),
        sa.Column("failure_stage", sa.String(length=40), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("accepted_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("delivered_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("read_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("failed_at", sa.DateTime(timezone=True), nullable=True),
        sa.ForeignKeyConstraint(["registration_id"], ["registrations.id"]),
        sa.ForeignKeyConstraint(["event_id"], ["events.id"]),
        sa.ForeignKeyConstraint(["triggered_by_user_id"], ["users.id"]),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_whatsapp_messages_registration_id", "whatsapp_messages", ["registration_id"])
    op.create_index("ix_whatsapp_messages_event_created", "whatsapp_messages", ["event_id", "created_at"])
    op.create_index("ix_whatsapp_messages_created_at", "whatsapp_messages", ["created_at"])
    op.create_index("ix_whatsapp_messages_status_created", "whatsapp_messages", ["status", "created_at"])
    op.create_index("ix_whatsapp_messages_provider_id", "whatsapp_messages", ["provider_message_id"])


def downgrade() -> None:
    op.drop_index("ix_whatsapp_messages_provider_id", table_name="whatsapp_messages")
    op.drop_index("ix_whatsapp_messages_status_created", table_name="whatsapp_messages")
    op.drop_index("ix_whatsapp_messages_created_at", table_name="whatsapp_messages")
    op.drop_index("ix_whatsapp_messages_event_created", table_name="whatsapp_messages")
    op.drop_index("ix_whatsapp_messages_registration_id", table_name="whatsapp_messages")
    op.drop_table("whatsapp_messages")
