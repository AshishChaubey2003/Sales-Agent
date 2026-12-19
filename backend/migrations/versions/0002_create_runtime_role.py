"""create app_runtime role

Revision ID: 0002
Revises: 0001
"""

from alembic import op

revision = "0002"
down_revision = "0001"
branch_labels = None
depends_on = None

# Role bina password ke banta hai. Password .env/terminal se set hoga, Git me nahi.
CREATE_ROLE = """
DO $$
BEGIN
    IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'app_runtime') THEN
        CREATE ROLE app_runtime LOGIN
            NOSUPERUSER NOCREATEDB NOCREATEROLE NOBYPASSRLS;
    END IF;
END
$$;
"""

GRANT_CONNECT = """
DO $$
BEGIN
    EXECUTE 'GRANT CONNECT ON DATABASE '
        || quote_ident(current_database()) || ' TO app_runtime';
END
$$;
"""

DROP_ROLE = """
DO $$
BEGIN
    IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'app_runtime') THEN
        DROP OWNED BY app_runtime;
        DROP ROLE app_runtime;
    END IF;
END
$$;
"""


def upgrade() -> None:
    op.execute(CREATE_ROLE)
    op.execute(GRANT_CONNECT)
    op.execute("GRANT USAGE ON SCHEMA public TO app_runtime")
    op.execute("GRANT SELECT ON tenants TO app_runtime")


def downgrade() -> None:
    op.execute(DROP_ROLE)
