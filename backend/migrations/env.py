from logging.config import fileConfig

from alembic import context
from sqlalchemy import create_engine, pool

from app.config import BootstrapSettings, OwnerSettings
from app.database import migration_guard
from app.database.session import build_database_url, build_owner_database_url

config = context.config

# alembic.ini ki logging settings load karo.
if config.config_file_name is not None:
    fileConfig(config.config_file_name, disable_existing_loggers=False)

# Abhi hamare paas models nahi hain, isliye autogenerate band hai.
# Migrations hum haath se likhenge.
target_metadata = None


def _as_bootstrap() -> bool:
    """Superuser tabhi jab saaf maanga ho: `alembic -x as=bootstrap ...`."""
    asked = context.get_x_argument(as_dictionary=True).get("as")
    return "bootstrap" in (asked, config.attributes.get("as"))


def run_migrations_offline() -> None:
    """Offline mode: database se connect kiye bina SQL text banata hai."""
    context.configure(
        dialect_name="postgresql",
        target_metadata=target_metadata,
        literal_binds=True,
        dialect_opts={"paramstyle": "named"},
    )
    with context.begin_transaction():
        migration_guard.install(context.get_context(), context.script)
        context.run_migrations()


def run_migrations_online() -> None:
    """Online mode: asli database se connect karke migrations chalata hai."""
    # URL alembic.ini se nahi, Settings se aata hai (password sirf .env me).
    if _as_bootstrap():
        url = build_database_url(BootstrapSettings())  # pyright: ignore[reportCallIssue]
        options = "-c search_path=public"
    else:
        url = build_owner_database_url(OwnerSettings())
        # RLS ki wajah se rows chhup jayein to "UPDATE 0" nahi, saaf error aaye.
        options = "-c search_path=public -c row_security=off"
    engine = create_engine(
        url, poolclass=pool.NullPool, connect_args={"options": options}
    )
    with engine.connect() as connection:
        # Alembic apni table chhoone se PEHLE. Phir transaction band, taaki
        # jaanch wali search_path setting migrations tak na pahunche.
        migration_guard.require_safe_superuser_session(connection)
        connection.rollback()
        context.configure(connection=connection, target_metadata=target_metadata)
        with context.begin_transaction():
            migration_guard.install(context.get_context(), context.script)
            context.run_migrations()


if context.is_offline_mode():
    run_migrations_offline()
else:
    run_migrations_online()
