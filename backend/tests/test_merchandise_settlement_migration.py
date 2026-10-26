import importlib.util
from pathlib import Path
from sqlalchemy import create_engine, inspect
from alembic.migration import MigrationContext
from alembic.operations import Operations
from db import Base
from models import MerchandiseSettlement


def test_merchandise_settlement_upgrade_and_empty_downgrade():
    engine = create_engine("sqlite://")
    with engine.begin() as connection:
        Base.metadata.create_all(connection)
        MerchandiseSettlement.__table__.drop(connection)
        spec = importlib.util.spec_from_file_location("merchandise_migration", Path(__file__).parents[1] / "migrations/versions/0093_merchandise_settlements.py")
        migration = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(migration)
        migration.op = Operations(MigrationContext.configure(connection))
        migration.upgrade()
        assert "merchandise_settlements" in inspect(connection).get_table_names()
        names = {c["name"] for c in inspect(connection).get_unique_constraints("merchandise_settlements")}
        assert names == {"uq_merch_settlement_reference", "uq_merch_settlement_request"}
        migration.downgrade()
        assert "merchandise_settlements" not in inspect(connection).get_table_names()
    engine.dispose()
