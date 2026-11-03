"""Bind registration retries to requests and guard inventory counters.

Legacy orders have no fingerprint: retry with their old key is rejected rather
than returning an unverified payload. Negative existing inventory aborts upgrade;
repair it explicitly, never silently rewrite inventory during migration.
"""
from alembic import op
import sqlalchemy as sa

revision = "0103_registration_guards"
down_revision = "0102_whatsapp_message_tracking"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column("orders", sa.Column("request_fingerprint", sa.String(64), nullable=True))
    with op.batch_alter_table("tickets") as batch:
        batch.create_check_constraint("ck_ticket_inventory_nonnegative",
                                      "quantity_total >= 0 AND quantity_sold >= 0 AND quantity_reserved >= 0")


def downgrade():
    with op.batch_alter_table("tickets") as batch:
        batch.drop_constraint("ck_ticket_inventory_nonnegative", type_="check")
    op.drop_column("orders", "request_fingerprint")
