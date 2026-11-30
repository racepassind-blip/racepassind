"""Persist organizer ordering for event categories and ticket tiers."""

from alembic import op
import sqlalchemy as sa


revision = "0106_order_event_categories_and_tickets"
down_revision = "0105_observability_request_id"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # Add the columns with a usable default immediately. This avoids a second
    # ALTER COLUMN step, which is unsupported by SQLite and unnecessary on
    # PostgreSQL because existing rows receive the default before backfill.
    op.add_column(
        "event_categories",
        sa.Column("sort_order", sa.Integer(), nullable=False, server_default=sa.text("0")),
    )
    op.add_column(
        "tickets",
        sa.Column("sort_order", sa.Integer(), nullable=False, server_default=sa.text("0")),
    )
    connection = op.get_bind()

    # Preserve the existing creation order while introducing explicit ordering.
    # Use SQLAlchemy updates instead of UPDATE ... FROM so the migration also
    # works against SQLite development/test databases.
    categories = sa.table(
        "event_categories",
        sa.column("id"),
        sa.column("event_id"),
        sa.column("created_at"),
        sa.column("sort_order"),
    )
    category_rows = connection.execute(sa.select(
        categories.c.id, categories.c.event_id,
    ).order_by(categories.c.event_id, categories.c.created_at, categories.c.id)).all()
    category_positions: dict[object, int] = {}
    for row in category_rows:
        position = category_positions.get(row.event_id, 0)
        connection.execute(
            categories.update().where(categories.c.id == row.id).values(sort_order=position)
        )
        category_positions[row.event_id] = position + 1

    tickets = sa.table(
        "tickets",
        sa.column("id"),
        sa.column("category_id"),
        sa.column("created_at"),
        sa.column("sort_order"),
    )
    ticket_rows = connection.execute(sa.select(
        tickets.c.id, tickets.c.category_id,
    ).order_by(tickets.c.category_id, tickets.c.created_at, tickets.c.id)).all()
    ticket_positions: dict[object, int] = {}
    for row in ticket_rows:
        position = ticket_positions.get(row.category_id, 0)
        connection.execute(
            tickets.update().where(tickets.c.id == row.id).values(sort_order=position)
        )
        ticket_positions[row.category_id] = position + 1
    op.create_index("ix_event_categories_event_sort_order", "event_categories", ["event_id", "sort_order"])
    op.create_index("ix_tickets_category_sort_order", "tickets", ["category_id", "sort_order"])


def downgrade() -> None:
    op.drop_index("ix_tickets_category_sort_order", table_name="tickets")
    op.drop_index("ix_event_categories_event_sort_order", table_name="event_categories")
    op.drop_column("tickets", "sort_order")
    op.drop_column("event_categories", "sort_order")
