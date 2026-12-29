"""Roz ki migrations, app_owner ke saath (Compose me `migrate`).

Chalane ka tareeka: python -m app.database.migrate
Superuser password is process ko nahi milta.
"""

import sys

from alembic import command
from alembic.config import Config
from alembic.util import CommandError
from sqlalchemy import create_engine, pool
from sqlalchemy.exc import OperationalError

from app.config import OwnerSettings
from app.database.ownership import (
    CORE_TABLES,
    core_tables_owned,
    objects_with_another_owner,
)
from app.database.provision import ALEMBIC_INI
from app.database.session import build_owner_database_url


class MigrateError(Exception):
    """Rukne ki wajah. Message me kabhi password nahi hota."""


def migrate(settings: OwnerSettings) -> list[str]:
    """Head tak migrations. Un objects ki list deta hai jo app_owner ke nahi."""
    try:
        url = build_owner_database_url(settings)
    except ValueError as exc:
        raise MigrateError(str(exc)) from None
    engine = create_engine(url, poolclass=pool.NullPool)
    try:
        with engine.connect() as conn:
            if core_tables_owned(conn) != len(CORE_TABLES):
                raise MigrateError("tables do not belong to app_owner yet")
            before = objects_with_another_owner(conn)
        command.upgrade(Config(str(ALEMBIC_INI)), "head")
        with engine.connect() as conn:
            after = objects_with_another_owner(conn)
    except OperationalError:
        # Error ka text nahi dikhate. Sabse aam wajah: bootstrap nahi chala.
        raise MigrateError("app_owner cannot connect") from None
    finally:
        engine.dispose()
    if set(after) - set(before):
        raise MigrateError(f"new objects with another owner: {', '.join(after)}")
    return after


def main() -> int:
    try:
        others = migrate(OwnerSettings())
    except (MigrateError, CommandError) as exc:
        print(f"migration failed: {exc}. Run db-bootstrap first?", file=sys.stderr)
        return 1
    if others:
        print(f"note: not owned by app_owner, left alone: {', '.join(others)}")
    print("migrations applied as app_owner")
    return 0


if __name__ == "__main__":
    sys.exit(main())
