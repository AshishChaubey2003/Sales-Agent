"""Migrations chalata hai aur API ke dono roles ke password set karta hai.

Chalane ka tareeka (Compose me `migrate` service): python -m app.database.provision

Owner credentials (POSTGRES_USER/PASSWORD) sirf is process ko milte hain.
Runtime aur platform password alag secrets (APP_RUNTIME_PASSWORD,
APP_PLATFORM_PASSWORD) se aate hain, kabhi owner password nahi. Koi
bhi password log ya error me print nahi hota.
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


def check_platform_password(settings: MigrationSettings) -> str | None:
    """Platform password optional hai. Diya ho to baaki dono se alag hona chahiye."""
    platform = settings.app_platform_password
    if platform is None or not platform.get_secret_value():
        return None
    runtime = settings.app_runtime_password
    others = {settings.postgres_password.get_secret_value()}
    if runtime is not None:
        others.add(runtime.get_secret_value())
    if platform.get_secret_value() in others:
        raise ProvisionError(
            "APP_PLATFORM_PASSWORD must differ from POSTGRES_PASSWORD "
            "and APP_RUNTIME_PASSWORD"
        )
    return platform.get_secret_value()


def validate_role_flags(flags: Row[tuple[bool, bool, bool]] | None) -> None:
    """Role RLS bypass nahi kar sakta, aur login kar sakta hai: check."""
    if flags is None:
        raise ProvisionError("database role does not exist after migrations")
    if flags.rolsuper or flags.rolbypassrls:
        raise ProvisionError("database role must be NOSUPERUSER and NOBYPASSRLS")
    if not flags.rolcanlogin:
        raise ProvisionError("database role cannot log in")


def provision(settings: MigrationSettings) -> None:
    """Migrations, dono passwords, phir roles ki safety check. Repeatable hai."""
    # None = password hata do: us role se koi login nahi kar sakta.
    passwords: dict[str, str | None] = {
        settings.app_runtime_user: check_credentials(settings),
        settings.app_platform_user: check_platform_password(settings),
    }

    command.upgrade(Config(str(ALEMBIC_INI)), "head")

    engine = create_engine(build_database_url(settings), poolclass=pool.NullPool)
    try:
        with engine.begin() as conn:
            raw = conn.connection.driver_connection
            if raw is None:
                raise ProvisionError("could not open a database connection")
            all_flags = []
            for user, password in passwords.items():
                raw.execute(
                    sql.SQL("ALTER ROLE {} PASSWORD {}").format(
                        sql.Identifier(user), sql.Literal(password)
                    )
                )
                all_flags.append(
                    conn.execute(text(ROLE_FLAGS), {"r": user}).one_or_none()
                )
    finally:
        engine.dispose()

    for flags in all_flags:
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
    platform = settings.app_platform_password
    if platform is None or not platform.get_secret_value():
        print("APP_PLATFORM_PASSWORD is not set; platform role login is disabled")
    return 0


if __name__ == "__main__":
    sys.exit(main())
