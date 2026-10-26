"""Separate, append-only merchandise payout records."""
from alembic import op
import sqlalchemy as sa

revision = "0093_merchandise_settlements"
down_revision = "0092_product_refunds"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table("merchandise_settlements",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("listing_id", sa.Uuid(), sa.ForeignKey("product_listings.id"), nullable=False),
        sa.Column("amount_paise", sa.Integer(), nullable=False),
        sa.Column("reference_number", sa.String(160), nullable=False),
        sa.Column("idempotency_key", sa.String(120), nullable=False),
        sa.Column("created_by", sa.Uuid(), sa.ForeignKey("users.id"), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.CheckConstraint("amount_paise >= 100", name="ck_merch_settlement_amount"),
        sa.UniqueConstraint("reference_number", name="uq_merch_settlement_reference"),
        sa.UniqueConstraint("idempotency_key", name="uq_merch_settlement_request"))
    op.create_index("ix_merchandise_settlements_listing_id", "merchandise_settlements", ["listing_id"])
    if op.get_bind().dialect.name == "postgresql":
        op.execute("""CREATE FUNCTION protect_merchandise_settlement() RETURNS trigger AS $$
        BEGIN RAISE EXCEPTION 'Merchandise settlements are immutable'; END;
        $$ LANGUAGE plpgsql""")
        op.execute("""CREATE TRIGGER merchandise_settlement_immutable BEFORE UPDATE OR DELETE
        ON merchandise_settlements FOR EACH ROW EXECUTE FUNCTION protect_merchandise_settlement()""")


def downgrade():
    if op.get_bind().scalar(sa.text("SELECT count(*) FROM merchandise_settlements")):
        raise RuntimeError("Cannot remove recorded merchandise payouts")
    op.drop_table("merchandise_settlements")
    if op.get_bind().dialect.name == "postgresql":
        op.execute("DROP FUNCTION protect_merchandise_settlement()")
