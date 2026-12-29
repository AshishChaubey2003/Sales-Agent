"""Migrations chalata hai aur runtime role ka password set karta hai.

Chalane ka tareeka (Compose me `migrate` service): python -m app.database.provision

Owner credentials (POSTGRES_USER/PASSWORD) sirf is process ko milte hain.
Runtime password alag secret (APP_RUNTIME_PASSWORD) se aata hai, kabhi owner
password nahi. Koi bhi password log ya error me print nahi hota.
"""

import sys
from pathlib import Path

from alembic import command
from alembic.config import Config
from psycopg import sql
from pydantic import ValidationError
from sqlalchemy import Row, create_engine, pool, text

from app.config import MigrationSettings
from app.database.session import build_database_url

ALEMBIC_INI = Path(__file__).resolve().parents[2] / "alembic.ini"

ROLE_FLAGS = (
    "SELECT rolsuper, rolbypassrls, rolcanlogin FROM pg_roles WHERE rolname = :r"
)


class ProvisionError(Exception):
    """Provisioning rukne ki wajah. Message me kabhi password nahi hota."""


def check_credentials(settings: MigrationSettings) -> str:
    """Runtime password laata hai, ya saaf message ke saath ruk jata hai."""
    runtime = settings.app_runtime_password
    if runtime is None or not runtime.get_secret_value():
        raise ProvisionError("APP_RUNTIME_PASSWORD is required")
    owner = settings.postgres_password.get_secret_value()
    if runtime.get_secret_value() == owner:
        raise ProvisionError("APP_RUNTIME_PASSWORD must differ from POSTGRES_PASSWORD")
    return runtime.get_secret_value()


def validate_role_flags(flags: Row[tuple[bool, bool, bool]] | None) -> None:
    """Runtime role RLS bypass nahi kar sakta, aur login kar sakta hai: check."""
    if flags is None:
        raise ProvisionError("runtime role does not exist after migrations")
    if flags.rolsuper or flags.rolbypassrls:
        raise ProvisionError("runtime role must be NOSUPERUSER and NOBYPASSRLS")
    if not flags.rolcanlogin:
        raise ProvisionError("runtime role cannot log in")


def provision(settings: MigrationSettings) -> None:
    """Migrations, runtime password, phir role ki safety check. Repeatable hai."""
    runtime_password = check_credentials(settings)

    command.upgrade(Config(str(ALEMBIC_INI)), "head")

    engine = create_engine(build_database_url(settings), poolclass=pool.NullPool)
    try:
        with engine.begin() as conn:
            raw = conn.connection.driver_connection
            if raw is None:
                raise ProvisionError("could not open a database connection")
            raw.execute(
                sql.SQL("ALTER ROLE {} PASSWORD {}").format(
                    sql.Identifier(settings.app_runtime_user),
                    sql.Literal(runtime_password),
                )
            )
            flags = conn.execute(
                text(ROLE_FLAGS), {"r": settings.app_runtime_user}
            ).one_or_none()
    finally:
        engine.dispose()

    validate_role_flags(flags)


def main() -> int:
    try:
        settings = MigrationSettings()  # pyright: ignore[reportCallIssue]
    except ValidationError as exc:
        # exc ko print nahi karte: usme input values (passwords) aa sakti hain.
        missing = ", ".join(str(e["loc"][0]).upper() for e in exc.errors())
        print(f"migration settings invalid: {missing}", file=sys.stderr)
        return 2
    try:
        provision(settings)
    except ProvisionError as exc:
        print(f"provisioning failed: {exc}", file=sys.stderr)
        return 1
    print("migrations applied; runtime role configured")
    return 0


if __name__ == "__main__":
    sys.exit(main())
