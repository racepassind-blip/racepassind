"""Add privacy-preserving traffic and security observations."""

from alembic import op
import sqlalchemy as sa


revision = "0101_traffic_observability"
down_revision = "0100_cashfree_recovery_backoff"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "traffic_events",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("event_type", sa.String(length=24), nullable=False),
        sa.Column("method", sa.String(length=10), nullable=False),
        sa.Column("path", sa.String(length=240), nullable=False),
        sa.Column("status_code", sa.Integer(), nullable=True),
        sa.Column("response_time_ms", sa.Integer(), nullable=True),
        sa.Column("visitor_hash", sa.String(length=64), nullable=False),
        sa.Column("network_hash", sa.String(length=64), nullable=True),
        sa.Column("user_agent_family", sa.String(length=80), server_default="Unknown", nullable=False),
        sa.Column("is_bot", sa.Boolean(), server_default=sa.text("false"), nullable=False),
        sa.Column("is_suspicious", sa.Boolean(), server_default=sa.text("false"), nullable=False),
        sa.Column("threat_type", sa.String(length=40), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_traffic_events_created_at", "traffic_events", ["created_at"])
    op.create_index("ix_traffic_events_visitor_created", "traffic_events", ["visitor_hash", "created_at"])
    op.create_index("ix_traffic_events_suspicious_created", "traffic_events", ["is_suspicious", "created_at"])
    op.create_index("ix_traffic_events_visitor_hash", "traffic_events", ["visitor_hash"])


def downgrade() -> None:
    op.drop_index("ix_traffic_events_visitor_hash", table_name="traffic_events")
    op.drop_index("ix_traffic_events_suspicious_created", table_name="traffic_events")
    op.drop_index("ix_traffic_events_visitor_created", table_name="traffic_events")
    op.drop_index("ix_traffic_events_created_at", table_name="traffic_events")
    op.drop_table("traffic_events")
