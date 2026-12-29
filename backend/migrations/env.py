from logging.config import fileConfig

from alembic import context
from sqlalchemy import create_engine, pool

from app.config import MigrationSettings
from app.database.session import build_database_url

config = context.config


def load_migration_settings() -> MigrationSettings:
    """Owner credentials sirf migration process me padhe jaate hain, API me nahi."""
    return MigrationSettings()  # pyright: ignore[reportCallIssue]


# alembic.ini ki logging settings load karo.
if config.config_file_name is not None:
    fileConfig(config.config_file_name, disable_existing_loggers=False)

# Abhi hamare paas models nahi hain, isliye autogenerate band hai.
# Migrations hum haath se likhenge.
target_metadata = None


def run_migrations_offline() -> None:
    """Offline mode: database se connect kiye bina SQL text banata hai."""
    url = build_database_url(load_migration_settings())
    context.configure(
        url=url,
        target_metadata=target_metadata,
        literal_binds=True,
        dialect_opts={"paramstyle": "named"},
    )
    with context.begin_transaction():
        context.run_migrations()


def run_migrations_online() -> None:
    """Online mode: asli database se connect karke migrations chalata hai."""
    # URL alembic.ini se nahi, Settings se aata hai (password sirf .env me).
    url = build_database_url(load_migration_settings())
    engine = create_engine(url, poolclass=pool.NullPool)
    with engine.connect() as connection:
        context.configure(connection=connection, target_metadata=target_metadata)
        with context.begin_transaction():
            context.run_migrations()


if context.is_offline_mode():
    run_migrations_offline()
else:
    run_migrations_online()
