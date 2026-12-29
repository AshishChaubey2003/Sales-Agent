"""Database ka shuruaati setup, superuser ke saath (Compose me `db-bootstrap`).

Chalane ka tareeka: python -m app.database.provision

- Migrations sirf 0012 tak. Uske baad ki migrations `app.database.migrate` se.
- app_runtime, app_platform aur app_owner ke password aur flags.
- `--rollback-owner`: 0012 ko surakshit tareeke se wapas leta hai.

Superuser credentials (POSTGRES_USER/PASSWORD) sirf is process ko milte hain. Koi
bhi password log ya error me print nahi hota.
"""

import sys
import time
from collections.abc import Sequence
from pathlib import Path

from alembic import command
from alembic.config import Config
from alembic.util import CommandError
from psycopg import sql
from pydantic import ValidationError
from sqlalchemy import Connection, Engine, Row, create_engine, pool, text

from app.config import BootstrapSettings
from app.database.migration_guard import LAST_BOOTSTRAP_REVISION
from app.database.ownership import CORE_TABLES, core_tables_owned
from app.database.session import build_database_url

ALEMBIC_INI = Path(__file__).resolve().parents[2] / "alembic.ini"

ROLE_FLAGS = (
    "SELECT rolsuper, rolbypassrls, rolcanlogin FROM pg_roles WHERE rolname = :r"
)
BEFORE_OWNER_REVISION = "0011"
# Paanchon flags aur memberships. app_maintenance ke paas grants (deptype a) aur
# policies (r) ho sakti hain (0014), par wo kisi object ka owner (o) kabhi nahi.
UNSAFE_ROLES = (
    "SELECT r.rolname::text FROM pg_catalog.pg_roles r WHERE r.rolname IN "
    "('app_owner', 'app_maintenance', 'app_runtime', 'app_platform') AND ("
    "r.rolsuper OR r.rolbypassrls OR r.rolcreaterole OR r.rolcreatedb "
    "OR r.rolreplication OR (r.rolname = 'app_maintenance' "
    "AND EXISTS (SELECT 1 FROM pg_catalog.pg_shdepend s WHERE s.refobjid = r.oid "
    "AND s.refclassid = 'pg_catalog.pg_authid'::pg_catalog.regclass "
    "AND s.deptype NOT IN ('a', 'r'))) "
    "OR EXISTS (SELECT 1 FROM pg_catalog.pg_auth_members m "
    "WHERE r.oid IN (m.member, m.roleid))) ORDER BY 1"
)
MAINTENANCE_ROLE = "app_maintenance"
# Naam yahin ke constants hain; har naam ek migration ka pre-check bhi hai.
EXTENSIONS = ("btree_gist",)
END_SESSIONS = (
    "SELECT pg_catalog.pg_terminate_backend(pid) FROM pg_catalog.pg_stat_activity "
    "WHERE usename = 'app_owner'"
)


class ProvisionError(Exception):
    """Provisioning rukne ki wajah. Message me kabhi password nahi hota."""


def check_credentials(settings: BootstrapSettings) -> str:
    """Runtime password laata hai, ya saaf message ke saath ruk jata hai."""
    runtime = settings.app_runtime_password
    if runtime is None or not runtime.get_secret_value():
        raise ProvisionError("APP_RUNTIME_PASSWORD is required")
    owner = settings.postgres_password.get_secret_value()
    if runtime.get_secret_value() == owner:
        raise ProvisionError("APP_RUNTIME_PASSWORD must differ from POSTGRES_PASSWORD")
    return runtime.get_secret_value()


def check_platform_password(settings: BootstrapSettings) -> str | None:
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


def check_owner_password(settings: BootstrapSettings) -> str:
    """app_owner ka password zaroori hai, aur baaki teeno se alag."""
    owner = settings.app_owner_password
    if owner is None or not owner.get_secret_value():
        raise ProvisionError("APP_OWNER_PASSWORD is required")
    others = (
        settings.postgres_password,
        settings.app_runtime_password,
        settings.app_platform_password,
    )
    if owner.get_secret_value() in {o.get_secret_value() for o in others if o}:
        raise ProvisionError("APP_OWNER_PASSWORD must differ from the other passwords")
    return owner.get_secret_value()


def check_maintenance_password(settings: BootstrapSettings) -> str | None:
    """Maintenance password optional hai. Diya ho to baaki chaaron se alag."""
    maintenance = settings.app_maintenance_password
    if maintenance is None or not maintenance.get_secret_value():
        return None
    others = (
        settings.postgres_password,
        settings.app_runtime_password,
        settings.app_platform_password,
        settings.app_owner_password,
    )
    if maintenance.get_secret_value() in {o.get_secret_value() for o in others if o}:
        raise ProvisionError(
            "APP_MAINTENANCE_PASSWORD must differ from the other passwords"
        )
    return maintenance.get_secret_value()


def validate_role_flags(
    flags: Row[tuple[bool, bool, bool]] | None, maintenance: bool = False
) -> None:
    """Role RLS bypass nahi kar sakta, aur login kar sakta hai: check.

    app_maintenance ka login password ke saath aata-jaata hai, isliye uske liye
    login flag yahan nahi dekha jata.
    """
    if flags is None:
        raise ProvisionError("database role does not exist after migrations")
    if flags.rolsuper or flags.rolbypassrls:
        raise ProvisionError("database role must be NOSUPERUSER and NOBYPASSRLS")
    if not flags.rolcanlogin and not maintenance:
        raise ProvisionError("database role cannot log in")


def bootstrap_engine(settings: BootstrapSettings) -> Engine:
    """Superuser engine jo sirf catalog aur roles chhoota hai, app ki tables nahi."""
    return create_engine(
        build_database_url(settings),
        poolclass=pool.NullPool,
        connect_args={"options": "-c search_path=pg_catalog,pg_temp"},
    )


def needs_migrations(connection: Connection) -> bool:
    """0012 lag chuki ho to superuser Alembic dobara kabhi nahi chalata."""
    owned = core_tables_owned(connection)
    if owned not in (0, len(CORE_TABLES)):
        raise ProvisionError(
            f"only {owned} of {len(CORE_TABLES)} tables belong to app_owner"
        )
    return owned == 0


def set_passwords(connection: Connection, passwords: dict[str, str | None]) -> None:
    raw = connection.connection.driver_connection
    if raw is None:
        raise ProvisionError("could not open a database connection")
    for user, password in passwords.items():
        flags = connection.execute(text(ROLE_FLAGS), {"r": user}).one_or_none()
        maintenance = user == MAINTENANCE_ROLE
        validate_role_flags(flags, maintenance)
        # None = password hata do: us role se koi login nahi kar sakta.
        # app_maintenance ka login flag bhi password ke saath aata-jaata hai.
        login = sql.SQL("")
        if maintenance:
            login = sql.SQL(" LOGIN" if password else " NOLOGIN")
        raw.execute(
            sql.SQL("ALTER ROLE {}{} PASSWORD {}").format(
                sql.Identifier(user), login, sql.Literal(password)
            )
        )
    unsafe = list(connection.execute(text(UNSAFE_ROLES)).scalars())
    if unsafe:
        raise ProvisionError(f"roles with unexpected rights: {', '.join(unsafe)}")


def alembic_config() -> Config:
    """Superuser wala Alembic config. Sirf yahi process ise banata hai."""
    config = Config(str(ALEMBIC_INI))
    config.attributes["as"] = "bootstrap"
    return config


def provision(settings: BootstrapSettings) -> None:
    """0012 tak migrations (zaroorat ho to), phir roles ki jaanch aur passwords.

    Repeatable hai. 0012 ke baad app ki tables me kuch nahi padhta, na likhta.
    """
    passwords: dict[str, str | None] = {
        settings.app_runtime_user: check_credentials(settings),
        settings.app_platform_user: check_platform_password(settings),
        "app_owner": check_owner_password(settings),
        MAINTENANCE_ROLE: check_maintenance_password(settings),
    }
    engine = bootstrap_engine(settings)
    try:
        with engine.connect() as conn:
            first_time = needs_migrations(conn)
        if first_time:
            command.upgrade(alembic_config(), LAST_BOOTSTRAP_REVISION)
        with engine.begin() as conn:
            if needs_migrations(conn):
                raise ProvisionError("tables do not belong to app_owner")
            set_passwords(conn, passwords)
            install_extensions(conn)
    finally:
        engine.dispose()


def install_extensions(connection: Connection) -> None:
    """Migrations extensions nahi banatin (sirf superuser bana sakta hai).

    btree_gist: product_prices ki exclusion constraint (0015) ko chahiye.
    Extension superuser ki hoti hai, isliye fingerprint me nahi aati.
    """
    for name in EXTENSIONS:
        connection.execute(text(f"CREATE EXTENSION IF NOT EXISTS {name}"))  # nosec B608


def rollback_owner(settings: BootstrapSettings) -> None:
    """0012 ko 0011 par wapas le jaata hai. Rows ko haath nahi lagta.

    Pehle app_owner ka login band aur uske sessions khatam, taaki jaanch aur
    rollback ke beech wo kuch badal na sake. Fingerprint ki jaanch env.py me,
    Alembic ke kuch bhi karne se pehle hoti hai. Fail ho to login wapas chaalu.
    """
    engine = bootstrap_engine(settings)
    try:
        with engine.connect() as conn:
            if needs_migrations(conn):
                raise ProvisionError("nothing to roll back: 0012 is not applied")
        with engine.begin() as conn:
            conn.execute(text("ALTER ROLE app_owner NOLOGIN"))
        try:
            _end_owner_sessions(engine)
            command.downgrade(alembic_config(), BEFORE_OWNER_REVISION)
        except BaseException:
            with engine.begin() as conn:
                conn.execute(text("ALTER ROLE app_owner LOGIN"))
            raise
    finally:
        engine.dispose()


def _end_owner_sessions(engine: Engine) -> None:
    for _ in range(50):
        with engine.connect() as conn:
            if not conn.execute(text(END_SESSIONS)).all():
                return
        time.sleep(0.1)
    raise ProvisionError("app_owner sessions did not end")


def main(arguments: Sequence[str] = ()) -> int:
    if arguments not in ([], (), ["--rollback-owner"]):
        print("usage: provision [--rollback-owner]", file=sys.stderr)
        return 2
    try:
        settings = BootstrapSettings()  # pyright: ignore[reportCallIssue]
    except ValidationError as exc:
        # exc ko print nahi karte: usme input values (passwords) aa sakti hain.
        missing = ", ".join(str(e["loc"][0]).upper() for e in exc.errors())
        print(f"bootstrap settings invalid: {missing}", file=sys.stderr)
        return 2
    try:
        if arguments:
            rollback_owner(settings)
            print("rolled back to 0011; app_owner removed")
            return 0
        provision(settings)
    except (ProvisionError, CommandError) as exc:
        print(f"provisioning failed: {exc}", file=sys.stderr)
        return 1
    print("bootstrap done; runtime role configured; now run migrate")
    platform = settings.app_platform_password
    if platform is None or not platform.get_secret_value():
        print("APP_PLATFORM_PASSWORD is not set; platform role login is disabled")
    maintenance = settings.app_maintenance_password
    if maintenance is None or not maintenance.get_secret_value():
        print("APP_MAINTENANCE_PASSWORD is not set; audit purge login is disabled")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
