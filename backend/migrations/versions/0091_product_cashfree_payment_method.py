"""Allow merchandise listings to opt into Cashfree checkout."""
from alembic import op
import sqlalchemy as sa

revision = "0091_product_cashfree_payment_method"
down_revision = "0090_payment_method_requests"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column("product_listings", sa.Column("payment_method", sa.String(length=24), nullable=False, server_default="DIRECT_UPI"))
    op.create_check_constraint("ck_product_listing_payment_method", "product_listings", "payment_method IN ('DIRECT_UPI', 'CASHFREE_PLATFORM')")


def downgrade():
    op.drop_constraint("ck_product_listing_payment_method", "product_listings", type_="check")
    op.drop_column("product_listings", "payment_method")
