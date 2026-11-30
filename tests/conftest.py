from pathlib import Path
from uuid import uuid4

import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy import create_engine
from sqlalchemy.pool import NullPool

from app.config import Settings


@pytest.fixture(scope="session")
def test_database_engine():
    database_url = Settings().database_url
    test_database = f"dispute_test_{uuid4().hex}"
    admin_engine = create_engine(
        database_url.set(database="postgres"),
        isolation_level="AUTOCOMMIT",
        poolclass=NullPool,
    )
    test_engine = create_engine(database_url.set(database=test_database), poolclass=NullPool)

    with admin_engine.connect() as admin:
        admin.exec_driver_sql(f'CREATE DATABASE "{test_database}"')
        try:
            migration_config = Config(str(Path(__file__).resolve().parents[1] / "alembic.ini"))
            with test_engine.connect() as connection:
                migration_config.attributes["connection"] = connection
                command.upgrade(migration_config, "head")
            yield test_engine
        finally:
            test_engine.dispose()
            admin.exec_driver_sql(f'DROP DATABASE "{test_database}"')
