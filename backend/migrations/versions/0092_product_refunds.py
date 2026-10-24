"""Allow refunds to be linked to merchandise orders."""
from alembic import op
import sqlalchemy as sa

revision = "0092_product_refunds"
down_revision = "0091_product_cashfree_payment_method"
branch_labels = None
depends_on = None


def upgrade():
    with op.batch_alter_table("refunds") as batch:
        batch.alter_column("event_id", existing_type=sa.Uuid(), nullable=True)
        batch.add_column(sa.Column("product_order_id", sa.Uuid(), nullable=True))
        batch.create_unique_constraint("uq_refunds_product_order", ["product_order_id"])
        batch.create_foreign_key("fk_refunds_product_order", "product_orders", ["product_order_id"], ["id"])


def downgrade():
    with op.batch_alter_table("refunds") as batch:
        batch.drop_constraint("fk_refunds_product_order", type_="foreignkey")
        batch.drop_constraint("uq_refunds_product_order", type_="unique")
        batch.drop_column("product_order_id")
        batch.alter_column("event_id", existing_type=sa.Uuid(), nullable=False)
