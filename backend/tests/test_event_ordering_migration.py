import importlib

from alembic.migration import MigrationContext
from alembic.operations import Operations
from sqlalchemy import create_engine, inspect, text


def test_event_ordering_migration_backfills_and_downgrades_on_sqlite():
    engine = create_engine("sqlite:///:memory:")
    migration = importlib.import_module("migrations.versions.0106_order_event_categories_and_tickets")
    with engine.begin() as connection:
        connection.execute(text("CREATE TABLE event_categories (id INTEGER PRIMARY KEY, event_id INTEGER NOT NULL, created_at INTEGER NOT NULL)"))
        connection.execute(text("CREATE TABLE tickets (id INTEGER PRIMARY KEY, category_id INTEGER, created_at INTEGER NOT NULL)"))
        connection.execute(text("INSERT INTO event_categories (id, event_id, created_at) VALUES (2, 10, 20), (1, 10, 10), (3, 11, 5)"))
        connection.execute(text("INSERT INTO tickets (id, category_id, created_at) VALUES (4, 2, 20), (5, 2, 10), (6, NULL, 30)"))

        migration.op = Operations(MigrationContext.configure(connection))
        migration.upgrade()

        category_order = connection.execute(text("SELECT id, sort_order FROM event_categories ORDER BY event_id, sort_order, id")).all()
        ticket_order = connection.execute(text("SELECT id, sort_order FROM tickets ORDER BY category_id, sort_order, id")).all()
        assert category_order == [(1, 0), (2, 1), (3, 0)]
        assert ticket_order == [(6, 0), (5, 0), (4, 1)]
        assert {index["name"] for index in inspect(connection).get_indexes("event_categories")} >= {"ix_event_categories_event_sort_order"}
        assert {index["name"] for index in inspect(connection).get_indexes("tickets")} >= {"ix_tickets_category_sort_order"}

        migration.downgrade()
        assert "sort_order" not in {column["name"] for column in inspect(connection).get_columns("event_categories")}
        assert "sort_order" not in {column["name"] for column in inspect(connection).get_columns("tickets")}
    engine.dispose()
