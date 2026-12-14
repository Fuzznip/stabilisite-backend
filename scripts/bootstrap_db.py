"""Create the schema in an empty database so `flask db upgrade` can run.

The base tables (users, splits, ...) predate Alembic and have no migration, so
the migration history cannot build a database from nothing: the first revision
fails on its foreign key to public.users. That only matters for databases that
start empty, such as Railway PR environments.

On an empty database this creates every table from the models and stamps the
Alembic head. On a database that already has tables or a migration history it
does nothing, so it is safe to run before every deploy.
"""
import logging
import os
import sys

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), '..')))

from flask_migrate import stamp
from sqlalchemy import inspect, text

from app import app, db

logger = logging.getLogger("bootstrap_db")


def bootstrap():
    with app.app_context():
        inspector = inspect(db.engine)
        if inspector.has_table("alembic_version") or inspector.has_table("users"):
            logger.info("Database already has a schema; nothing to bootstrap")
            return False

        logger.info("Empty database: creating tables from models and stamping head")
        with db.engine.begin() as connection:
            connection.execute(text("CREATE SCHEMA IF NOT EXISTS new_stability"))
        db.create_all()
        stamp(revision="head")
        return True


if __name__ == "__main__":
    bootstrap()
